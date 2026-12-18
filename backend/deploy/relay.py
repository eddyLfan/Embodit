"""Two foreground SSH forwards owned by the workbench process."""

from __future__ import annotations

import shlex
import socket
import subprocess
import threading
import time
from collections import deque
from contextlib import suppress
from typing import Any

from compat import subprocess_options

from .recipe import TunnelSpec
from .transport import RecipeSshRunner


_READY = "EMBODIT_RELAY_READY"
_HOLD = f"import sys\nprint({_READY!r})\nsys.stdin.buffer.read(1)\n"
# GatewayPorts on the robot can override the address requested with -R.
# Linux reports each 32-bit address word in native byte order.
_CHECK_BIND = """
import ipaddress, struct, sys
listeners = set()
for path in ('/proc/net/tcp', '/proc/net/tcp6'):
    with open(path, encoding='ascii') as table:
        next(table)
        for line in table:
            _, local, _, state, *_ = line.split()
            addr, port = local.split(':')
            if state == '0A' and int(port, 16) == int(sys.argv[1]):
                packed = b''.join(struct.pack('=I', int(addr[i:i+8], 16)) for i in range(0, len(addr), 8))
                listeners.add(str(ipaddress.ip_address(packed)))
if '127.0.0.1' not in listeners or listeners - {'127.0.0.1', '::1'}:
    raise SystemExit('Unsafe or missing robot loopback listener; check GatewayPorts')
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class WorkbenchRelay:
    def __init__(self, robot: RecipeSshRunner, model: RecipeSshRunner, tunnel: TunnelSpec):
        self.robot, self.model, self.tunnel = robot, model, tunnel
        self._changed = threading.Condition()
        self._sessions: list[subprocess.Popen[bytes]] = []
        self._ready: subprocess.Popen[bytes] | None = None
        self._state = "inactive"
        self._lines: deque[str] = deque(maxlen=1000)

    def start(self) -> None:
        t = self.tunnel
        for host in (self.robot.host, self.model.host):
            if host.connection != "ssh" or not host.auth or host.auth.type != "key":
                raise ValueError("工作台中转要求两端均使用 SSH 密钥认证 (auth.type=key)")
        if t.local_bind != "127.0.0.1" or t.remote_bind != "127.0.0.1":
            raise ValueError("工作台中转只允许 127.0.0.1")

        with self._changed:
            if self._sessions:
                raise RuntimeError("工作台中转已启动")
            sessions = self._sessions
            self._state = "activating"
            deadline = time.monotonic() + t.startup_timeout_s
            try:
                port = _free_port()
                for runner, flag, listen, target, script in (
                    (self.model, "-L", port, t.remote_port, [_HOLD]),
                    (self.robot, "-R", t.local_port, port, [_CHECK_BIND + _HOLD, str(t.local_port)]),
                ):
                    base, env = runner.base_command(multiplex=False)
                    # First occurrence wins in OpenSSH. Ignore inherited forwards and masters.
                    command = [
                        base[0], "-F", "none", "-T", "-o", "ExitOnForwardFailure=yes",
                        "-o", f"ServerAliveInterval={t.server_alive_interval_s}",
                        "-o", f"ServerAliveCountMax={t.server_alive_count_max}", *base[1:],
                        flag, f"127.0.0.1:{listen}:127.0.0.1:{target}", "--", runner.target,
                        shlex.join(["python3", "-u", "-c", *script]),
                    ]
                    process = subprocess.Popen(
                        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, env=env, **subprocess_options(),
                    )
                    sessions.append(process)
                    threading.Thread(target=self._watch, args=(process, flag), daemon=True).start()
                    if not self._changed.wait_for(
                        lambda: self._ready is process or self._sessions is not sessions,
                        timeout=deadline - time.monotonic(),
                    ):
                        raise TimeoutError(f"工作台中转 {flag} 启动超时")
                    if self._sessions is not sessions or any(p.poll() is not None for p in sessions):
                        raise RuntimeError(f"工作台中转 {flag} 启动中断，请检查隧道日志")
                self._state = "active"
            except BaseException:
                if sessions is self._sessions:
                    self._close("failed")
                raise

    def _watch(self, process: subprocess.Popen[bytes], flag: str) -> None:
        try:
            with process.stdout as stream:
                while raw := stream.readline(4096):
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    with self._changed:
                        if process not in self._sessions:
                            return
                        if line == _READY:
                            self._ready = process
                            self._changed.notify_all()
                            line = "已就绪"
                        self._lines.append(f"{flag} {line}")
        finally:
            with self._changed:
                if process in self._sessions:
                    self._lines.append(f"{flag} SSH 连接中断")
                    self._close("failed")

    def _close(self, state: str) -> None:
        sessions, self._sessions = self._sessions, []
        self._state, self._ready = state, None
        self._changed.notify_all()
        for process in reversed(sessions):
            with suppress(OSError):
                process.stdin.close()
        for process in reversed(sessions):
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                with suppress(OSError):
                    process.kill()
                process.wait()

    def stop(self) -> None:
        with self._changed:
            self._close("inactive")

    def status(self) -> dict[str, Any]:
        with self._changed:
            sub = {"active": "running", "inactive": "dead", "failed": "failed", "activating": "start"}
            return {"probeOk": True, "returnCode": 0, "ActiveState": self._state,
                    "SubState": sub[self._state]}

    def logs(self, lines: int = 100) -> dict[str, Any]:
        with self._changed:
            tail = list(self._lines)[-max(1, min(int(lines), 1000)):]
            return {"component": "tunnel", "unit": "workbench-relay", "returnCode": 0,
                    "stdout": "\n".join(tail), "stderr": "", "lines": tail}
