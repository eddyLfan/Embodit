"""Forward the robot loopback endpoint to the local model over the robot SSH connection."""

from __future__ import annotations

import shlex
import subprocess
import threading
from pathlib import Path
from collections import deque
from contextlib import suppress
from typing import Any

from .recipe import TunnelSpec
from .transport import RecipeSshRunner


_READY = "EMBODIT_RELAY_READY"
_GUARD = Path(__file__).with_name("assets").joinpath("forward_guard.py").read_text(encoding="utf-8")


class RobotForward:
    def __init__(self, robot: RecipeSshRunner, tunnel: TunnelSpec):
        self.robot, self.tunnel = robot, tunnel
        self._changed = threading.Condition()
        self._process: subprocess.Popen[bytes] | None = None
        self._state = "inactive"
        self._return_code: int | None = 0
        self._probe_error: str | None = None
        self._lines: deque[str] = deque(maxlen=1000)
        self._stderr_lines: deque[str] = deque(maxlen=1000)

    def start(self) -> None:
        t = self.tunnel
        if t.local_bind != "127.0.0.1" or t.remote_bind != "127.0.0.1":
            raise ValueError("推理转发只允许 127.0.0.1")
        base, env = self.robot.base_command(multiplex=False)
        command = [
            base[0], "-T", "-o", "ExitOnForwardFailure=yes",
            "-o", f"ServerAliveInterval={t.server_alive_interval_s}",
            "-o", f"ServerAliveCountMax={t.server_alive_count_max}", *base[1:],
            "-R", f"127.0.0.1:{t.local_port}:127.0.0.1:{t.remote_port}", "--", self.robot.target,
            shlex.join(["python3", "-u", "-c", _GUARD, str(t.local_port)]),
        ]
        with self._changed:
            if self._process is not None:
                raise RuntimeError("推理转发已启动")
            process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=env, start_new_session=True,
            )
            self._process = process
            self._state = "activating"
            self._return_code = None
            self._probe_error = None
            try:
                threading.Thread(target=self._watch, args=(process,), daemon=True).start()
                threading.Thread(target=self._watch_stderr, args=(process,), daemon=True).start()
                if not self._changed.wait_for(
                    lambda: self._state != "activating" or self._process is not process,
                    timeout=t.startup_timeout_s,
                ):
                    raise TimeoutError("本体推理转发启动超时")
                if self._process is not process or process.poll() is not None:
                    raise RuntimeError("推理转发启动中断，请检查隧道日志")
            except BaseException:
                if self._process is process:
                    self._close("failed")
                raise

    def _watch(self, process: subprocess.Popen[bytes]) -> None:
        try:
            with process.stdout as stream:
                while raw := stream.readline(4096):
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    with self._changed:
                        if process is not self._process:
                            return
                        if line == _READY:
                            self._state = "active"
                            self._changed.notify_all()
                            line = "已就绪"
                        self._lines.append(f"-R {line}")
        finally:
            with self._changed:
                if process is self._process:
                    self._lines.append("本体 SSH 转发已中断")
                    self._close("failed")

    def _watch_stderr(self, process: subprocess.Popen[bytes]) -> None:
        stream = getattr(process, "stderr", None)
        if stream is None:
            return
        try:
            while raw := stream.readline(4096):
                line = raw.decode("utf-8", errors="replace").rstrip()
                if not line:
                    continue
                with self._changed:
                    if process is not self._process:
                        return
                    self._stderr_lines.append(line)
        except (OSError, ValueError):
            return

    def _close(self, state: str) -> None:
        process, self._process = self._process, None
        self._state = state
        self._changed.notify_all()
        if process is not None:
            with suppress(OSError):
                process.stdin.close()
            with suppress(OSError, AttributeError):
                process.stderr.close()
            try:
                self._return_code = process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                self._return_code = process.wait()
        elif state == "inactive":
            self._return_code = 0
            self._probe_error = None
        elif self._return_code is None:
            self._return_code = 1
        if state == "failed" and not self._probe_error:
            self._probe_error = (
                self._stderr_lines[-1][-500:]
                if self._stderr_lines
                else "SSH 转发进程已退出"
            )

    def stop(self) -> None:
        with self._changed:
            self._close("inactive")

    def status(self) -> dict[str, Any]:
        with self._changed:
            sub = {"active": "running", "inactive": "dead", "failed": "failed", "activating": "start"}
            state = self._state
            return {
                "probeOk": state in {"active", "inactive"},
                "returnCode": self._return_code,
                "ActiveState": state,
                "SubState": sub[state],
                **({"probeError": self._probe_error} if self._probe_error else {}),
            }

    def logs(self, lines: int = 100) -> dict[str, Any]:
        with self._changed:
            tail = list(self._lines)[-max(1, min(int(lines), 1000)):]
            return {"component": "tunnel", "unit": "robot-forward", "returnCode": self._return_code,
                    "stdout": "\n".join(tail),
                    "stderr": "\n".join(list(self._stderr_lines)[-max(1, min(int(lines), 1000)):]),
                    "lines": tail}
