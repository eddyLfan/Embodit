"""Manage robot systemd units over SSH and the local Linux model process."""

from __future__ import annotations

import http.client
import base64
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .recipe import CommandSpec, HealthCheck, RobotHost
from .transport import CommandRunner, require_remote_ok


def service_wrapper(spec: CommandSpec, extra_environment: dict[str, str]) -> str:
    lines = ["#!/usr/bin/env bash", "set -eo pipefail"]
    lines.extend(f"source {shlex.quote(path)}" for path in spec.setup)
    lines.append("set -u")
    environment = {**spec.environment, **extra_environment}
    lines.extend(f"export {key}={shlex.quote(value)}" for key, value in environment.items())
    if spec.workdir:
        lines.append(f"cd {shlex.quote(spec.workdir)}")
    lines.append("exec " + shlex.join(spec.command))
    return "\n".join(lines) + "\n"


class RemoteServiceManager:
    def __init__(self, runner: CommandRunner, host: RobotHost, deployment_id: str):
        self.runner = runner
        self.host = host
        self.deployment_id = deployment_id
        self._home: str | None = None

    @property
    def systemctl(self) -> list[str]:
        return ["systemctl"] if self.host.service_manager == "system" else ["systemctl", "--user"]

    @property
    def systemd_run(self) -> list[str]:
        return ["systemd-run"] if self.host.service_manager == "system" else ["systemd-run", "--user"]

    def home(self) -> str:
        if self._home is None:
            result = require_remote_ok(
                self.runner.run(["python3", "-c", "from pathlib import Path; print(Path.home())"]),
                "读取目标主机 HOME",
            )
            self._home = result.stdout.strip()
            if not self._home.startswith("/"):
                raise RuntimeError("目标主机 HOME 不是绝对路径")
        return self._home

    @property
    def deployment_dir(self) -> str:
        return f"{self.home()}/.embodit/deployments/{self.deployment_id}"

    def write_file(self, path: str, payload: bytes, mode: int = 0o700) -> None:
        writer = (
            "import os,sys; p=sys.argv[1]; data=sys.stdin.buffer.read(); "
            "os.makedirs(os.path.dirname(p), exist_ok=True); open(p,'wb').write(data); "
            "os.chmod(p,int(sys.argv[2],8))"
        )
        require_remote_ok(
            self.runner.run(["python3", "-c", writer, path, f"{mode:o}"], input_data=payload),
            f"写入目标文件 {path}",
        )

    def write_files(self, files: list[tuple[str, bytes, int]]) -> None:
        """Upload a deployment bundle with one SSH round trip.

        Startup used to create one SSH subprocess per generated file. The
        bundled JSON stays on stdin, and the remote helper writes each file
        atomically enough for the service to see a complete configuration.
        """
        if not files:
            return
        payload = json.dumps(
            [
                {"path": path, "mode": mode, "data": base64.b64encode(data).decode("ascii")}
                for path, data, mode in files
            ],
            separators=(",", ":"),
        ).encode("utf-8")
        writer = (
            "import base64,json,os,sys; "
            "items=json.load(sys.stdin); "
            "[(os.makedirs(os.path.dirname(x['path']),exist_ok=True), "
            "open(x['path'],'wb').write(base64.b64decode(x['data'])), "
            "os.chmod(x['path'],int(x['mode']))) for x in items]"
        )
        require_remote_ok(
            self.runner.run(["python3", "-c", writer], input_data=payload, timeout=30),
            "批量写入目标部署文件",
        )

    def unit_name(self, component: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9_.@-]", "-", self.deployment_id)
        return f"embodit-{component}-{safe}.service"

    def stop_other_units(self, component: str) -> list[str]:
        """Stop stale Embodit units that would compete for one component role.

        The deployment workbench intentionally owns one active robot/model stack
        at a time.  Transient systemd units can survive an ungraceful backend
        restart, so only checking the in-memory orchestration registry is not
        sufficient.  Limit cleanup to Embodit's own component namespace and
        never touch unrelated host services.
        """
        if not re.fullmatch(r"[A-Za-z0-9_.@-]+", component):
            raise ValueError("组件名称非法")
        current = self.unit_name(component)
        result = self.runner.run(
            [
                *self.systemctl,
                "list-units",
                "--all",
                "--state=active,activating,reloading",
                "--plain",
                "--no-legend",
                f"embodit-{component}-*.service",
            ],
            timeout=15,
        )
        require_remote_ok(result, f"枚举残留 {component} 服务")
        units: list[str] = []
        for line in result.stdout.splitlines():
            unit = line.strip().split(maxsplit=1)[0] if line.strip() else ""
            if (
                unit != current
                and re.fullmatch(rf"embodit-{re.escape(component)}-[A-Za-z0-9_.@-]+\.service", unit)
            ):
                units.append(unit)
        units = list(dict.fromkeys(units))
        if not units:
            return []
        stopped = self.runner.run([*self.systemctl, "stop", *units], timeout=90)
        require_remote_ok(stopped, f"清理残留 {component} 服务")
        self.runner.run([*self.systemctl, "reset-failed", *units], timeout=15)
        return units

    def start(self, component: str, spec: CommandSpec, *, environment: dict[str, str] | None = None) -> str:
        unit = self.unit_name(component)
        wrapper = f"{self.deployment_dir}/{component}.sh"
        script = service_wrapper(spec, environment or {})
        self.write_file(wrapper, script.encode("utf-8"), 0o700)
        # A replacement must never start while the previous unit is still
        # running.  Silent failure here can create two clients competing for
        # the same robot device.
        self.stop(component)
        restart = {"no": "no", "on-failure": "on-failure", "always": "always"}[spec.restart]
        command = [
            *self.systemd_run,
            f"--unit={unit}",
            "--collect",
            "--no-block",
            f"--property=Restart={restart}",
            "--property=RestartSec=2s",
            wrapper,
        ]
        require_remote_ok(self.runner.run(command), f"启动 {component}")
        return unit

    def stop(self, component: str, *, ignore_errors: bool = False) -> None:
        unit = self.unit_name(component)
        result = self.runner.run([*self.systemctl, "stop", unit], timeout=20)
        output = f"{result.stderr}\n{result.stdout}".lower()
        if result.returncode != 0 and not ignore_errors and "not loaded" not in output and "not found" not in output:
            require_remote_ok(result, f"停止 {component}")
        self.runner.run([*self.systemctl, "reset-failed", unit], timeout=10)
        for _ in range(30):
            loaded = self.runner.run([*self.systemctl, "show", "-p", "LoadState", "--value", unit], timeout=5)
            if loaded.returncode != 0 or loaded.stdout.strip() in {"", "not-found"}:
                break
            time.sleep(0.1)
        else:
            if not ignore_errors:
                raise RuntimeError(f"停止 {component} 超时，systemd 单元仍然存在：{unit}")

    def request_stop(self, component: str) -> None:
        """Queue a systemd stop without waiting for the unit to unload."""
        unit = self.unit_name(component)
        result = self.runner.run([*self.systemctl, "--no-block", "stop", unit], timeout=10)
        if result.returncode != 0 and "not loaded" not in (result.stderr or "").lower():
            require_remote_ok(result, f"请求停止 {component}")

    def stop_many(self, components: list[str], *, ignore_errors: bool = False) -> None:
        """Stop several managed units in one systemd/SSH round trip.

        ``systemctl stop`` returns only after all requested units are inactive.
        The per-unit unload wait in :meth:`stop` is useful before an immediate
        restart, but it only adds latency when explicitly disconnecting a stack.
        """
        normalized = list(dict.fromkeys(component for component in components if component))
        if not normalized:
            return
        units = [self.unit_name(component) for component in normalized]
        result = self.runner.run([*self.systemctl, "stop", *units], timeout=30)
        if result.returncode != 0 and not ignore_errors:
            output = (result.stderr or result.stdout).lower()
            if "not loaded" not in output and "not found" not in output:
                require_remote_ok(result, f"停止组件 {', '.join(normalized)}")

    def active(self, component: str) -> bool:
        result = self.runner.run([*self.systemctl, "is-active", self.unit_name(component)], timeout=10)
        return result.returncode == 0 and result.stdout.strip() == "active"

    def status(self, component: str) -> dict[str, Any]:
        """Return one diagnostic systemd snapshot without conflating probe errors with exits."""
        properties = (
            "LoadState,ActiveState,SubState,Result,ExecMainCode,ExecMainStatus,NRestarts"
        )
        result = self.runner.run(
            [*self.systemctl, "show", self.unit_name(component), f"--property={properties}"],
            timeout=10,
        )
        values: dict[str, Any] = {
            "probeOk": result.returncode == 0,
            "returnCode": result.returncode,
        }
        for line in result.stdout.splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key] = value
        if result.returncode != 0:
            values["probeError"] = (result.stderr or result.stdout).strip()[-500:]
        return values

    def logs(self, component: str, lines: int = 100) -> dict[str, Any]:
        lines = max(1, min(int(lines), 1000))
        journal = ["journalctl"] if self.host.service_manager == "system" else ["journalctl", "--user"]
        result = self.runner.run(
            [*journal, "--no-pager", "-u", self.unit_name(component), "-n", str(lines), "-o", "short-iso"],
            timeout=15,
        )
        return {
            "component": component,
            "unit": self.unit_name(component),
            "lines": (result.stdout or result.stderr).splitlines(),
            "returnCode": result.returncode,
        }


class LocalModelManager:
    """Own one Linux model process group and its private runtime files."""

    def __init__(self):
        self._directory: tempfile.TemporaryDirectory | None = None
        self.instance_id = ""
        self.process: subprocess.Popen[bytes] | None = None
        self._reader: threading.Thread | None = None
        self._lines: deque[str] = deque(maxlen=1000)

    @property
    def deployment_dir(self) -> str:
        if self._directory is None:
            raise RuntimeError("模型目录尚未准备")
        return self._directory.name

    def prepare(self) -> None:
        if self.active("model"):
            raise RuntimeError("本地模型仍在运行")
        self.stop("model")
        self.instance_id = secrets.token_hex(16)
        self._lines = deque(maxlen=1000)
        self._directory = tempfile.TemporaryDirectory(prefix="embodit-model-")

    def write_file(self, path: str, payload: bytes, mode: int) -> None:
        with Path(path).open("xb") as output:
            os.fchmod(output.fileno(), mode)
            output.write(payload)

    def start(self, component, spec, *, environment=None):
        if component != "model" or not self.instance_id or self.process is not None:
            raise ValueError("本地模式只允许启动本次准备的模型")
        wrapper = f"{self.deployment_dir}/model.sh"
        script = service_wrapper(spec, {"PYTHONUNBUFFERED": "1", **(environment or {})})
        self.write_file(wrapper, script.encode("utf-8"), 0o700)
        guard = Path(__file__).with_name("model_guard.py")
        process = subprocess.Popen(
            [sys.executable, str(guard), wrapper], start_new_session=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        self.process = process
        lines = self._lines

        def drain() -> None:
            with process.stdout as stream:
                while chunk := stream.readline(4096):
                    lines.append(chunk.decode("utf-8", errors="replace").rstrip())

        self._reader = threading.Thread(target=drain, name="embodit-local-model", daemon=True)
        try:
            self._reader.start()
        except Exception:
            self._reader = None
            self.stop(component)
            raise
        return f"local-model-{self.instance_id}"

    def active(self, component: str) -> bool:
        return component == "model" and self.process is not None and self.process.poll() is None

    def check_running(self) -> None:
        if not self.active("model"):
            if self._reader:
                self._reader.join(timeout=0.2)
            detail = self.logs("model", 5)["stdout"][-1000:]
            raise RuntimeError(f"本地模型进程已退出：{detail}")

    @staticmethod
    def request(port: int, path: str, *, timeout: float, payload: bytes | None = None) -> dict[str, Any]:
        """Talk directly to the local runner without spawning a client or using a proxy."""
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            if payload is None:
                connection.request("GET", path)
            else:
                connection.request("POST", path, payload, {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                detail = response.read(4000).decode("utf-8", errors="replace")
                raise RuntimeError(f"模型 HTTP {response.status}: {detail}")
            limit = 1_000_000 if payload is None else 10_000_000
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise RuntimeError("模型响应过大")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise RuntimeError("模型响应必须是对象")
            return result
        except (OSError, http.client.HTTPException) as error:
            raise RuntimeError(f"模型连接失败：{error}") from error
        except ValueError as error:
            raise RuntimeError("模型返回了非法 JSON") from error
        finally:
            connection.close()

    def wait_ready(
        self, robot: CommandRunner | None, health: HealthCheck, check_stop: Callable[[], None]
    ) -> None:
        # The listening socket belongs to the model runner itself. Another
        # service on this port must never satisfy the deployment's health gate.
        probe = (
            "import http.client,sys,urllib.parse; u=urllib.parse.urlsplit(sys.argv[1]); "
            "c=http.client.HTTPConnection(u.hostname,u.port,timeout=3); "
            "c.request('GET', u.path); r=c.getresponse(); "
            "print(r.read(1000000).decode() if r.status==200 else '{}')"
        )
        target = urlsplit(health.url)
        deadline = time.monotonic() + health.startup_timeout_s
        last_error = ""
        while time.monotonic() < deadline:
            check_stop()
            self.check_running()
            try:
                if robot is None:
                    body = self.request(target.port, target.path, timeout=3)
                else:
                    result = require_remote_ok(
                        robot.run(["python3", "-c", probe, health.url], timeout=8),
                        "检查本体推理入口",
                    )
                    body = json.loads(result.stdout)
            except (RuntimeError, TimeoutError, ValueError) as error:
                last_error = str(error)[-500:]
            else:
                self.check_running()
                if not isinstance(body, dict) or body.get("instanceId") != self.instance_id:
                    raise RuntimeError("模型端口响应来自其他实例，请检查端口占用")
                if body.get("ready") is True:
                    return
                last_error = str(body.get("error") or "模型尚未就绪")
            time.sleep(health.interval_s)
        raise TimeoutError(f"本地模型健康检查超时：{last_error}")

    def status(self, component: str) -> dict[str, Any]:
        if self.active(component):
            return {"probeOk": True, "ActiveState": "active", "SubState": "running"}
        code = self.process.returncode if self.process else None
        failed = self.process is not None and code not in (None, 0)
        return {
            "probeOk": not failed,
            "ActiveState": "failed" if failed else "inactive",
            "SubState": "exited",
            "Result": str(code),
            **({"probeError": f"模型进程退出，返回码 {code}"} if failed else {}),
        }

    def logs(self, component: str, lines: int = 100) -> dict[str, Any]:
        tail = list(self._lines.copy())[-max(1, min(1000, int(lines))):]
        return {"component": component, "unit": f"local-model-{self.instance_id}",
                "lines": tail, "stdout": "\n".join(tail), "stderr": "",
                "returnCode": self.process.returncode if self.process is not None else 0}

    def stop_many(self, components: list[str], *, ignore_errors: bool = False) -> None:
        if "model" in components:
            self.stop("model", ignore_errors=ignore_errors)

    def stop(self, component: str, *, ignore_errors: bool = False) -> None:
        process = self.process
        if component != "model":
            return
        if self._directory is not None and process is None:
            self._directory.cleanup()
            self._directory = None
        if process is None:
            return
        try:
            process.stdin.close()
        except BrokenPipeError:
            pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            # The guardian owns the process group. Keep it alive to reap its children.
            process.terminate()
            process.wait(timeout=5)
            if not ignore_errors:
                raise RuntimeError("本地模型关闭超时，无法确认模型已退出") from None
        finally:
            if self._reader:
                self._reader.join(timeout=1)
            if process.poll() is not None:
                self.process = None
                if self._directory is not None:
                    self._directory.cleanup()
                    self._directory = None
