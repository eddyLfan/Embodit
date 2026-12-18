"""OpenSSH transport for Recipe deployments, including non-interactive password auth."""

from __future__ import annotations

import hashlib
import os
import shlex
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from private_paths import private_file

from .recipe import RecipeHost, RobotHost


def validate_transport(host: RecipeHost) -> None:
    if host.connection == "local":
        return
    if host.address != "127.0.0.1" or host.auth is None:
        raise ValueError("本体 SSH 必须通过 Windows 转发到 127.0.0.1")
    if host.auth.type == "key":
        identity = Path(host.auth.identity_file or "").expanduser()
        if not identity.is_absolute() or not identity.is_file():
            raise ValueError(f"请检查 Linux 上的本体 SSH 私钥路径：{identity}")
    else:
        host.auth.resolved_password()


@dataclass(frozen=True)
class RemoteResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False


class CommandRunner(Protocol):
    def run(
        self,
        args: list[str],
        *,
        timeout: float = 30,
        input_data: bytes | None = None,
    ) -> RemoteResult: ...


class LocalCommandRunner:
    """Run target-host commands directly on the Embodit machine."""

    def run(
        self,
        args: list[str],
        *,
        timeout: float = 30,
        input_data: bytes | None = None,
    ) -> RemoteResult:
        try:
            completed = subprocess.run(
                args,
                input=input_data,
                capture_output=True,
                check=False,
                timeout=timeout,
            )
            return RemoteResult(
                completed.returncode,
                completed.stdout.decode("utf-8", errors="replace"),
                completed.stderr.decode("utf-8", errors="replace"),
            )
        except subprocess.TimeoutExpired as error:
            return RemoteResult(124, _decode(error.stdout), _decode(error.stderr), timed_out=True)
        except OSError as error:
            return RemoteResult(127, "", str(error))


class RecipeSshRunner:
    """Execute argv-based commands without placing passwords in argv or logs."""

    def __init__(self, host: RobotHost, known_hosts: Path, askpass_root: Path):
        if host.connection != "ssh":
            raise ValueError("本地主机应使用 LocalCommandRunner")
        self.host = host
        self.known_hosts = known_hosts.expanduser().absolute()
        self.known_hosts.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.known_hosts.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            pass
        private_file(self.known_hosts)
        self.askpass_root = askpass_root.expanduser().resolve()
        self.askpass_root.mkdir(parents=True, exist_ok=True)

    @property
    def target(self) -> str:
        return f"{self.host.user}@{self.host.address}"

    def _askpass_helper(self) -> Path:
        helper = self.askpass_root / "ssh-askpass"
        if not helper.exists():
            fd, temporary = tempfile.mkstemp(prefix=".askpass-", dir=self.askpass_root)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write('#!/bin/sh\nprintf "%s\\n" "$EMBODIT_RECIPE_SSH_PASSWORD"\n')
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(temporary, 0o700)
                os.replace(temporary, helper)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        helper.chmod(0o700)
        return helper

    def base_command(self, *, multiplex: bool = True) -> tuple[list[str], dict[str, str]]:
        validate_transport(self.host)
        policy = self.host.host_key_policy
        # Use the user's existing OpenSSH pins without modifying that file.
        pins = Path.home() / ".ssh" / "known_hosts" if policy == "openssh" else self.known_hosts
        host_key_check = "accept-new" if policy == "accept-new" else "yes"
        known_hosts = pins.as_posix().replace('"', '\\"')
        command = [
            "ssh", "-F", "none",
            "-p",
            str(self.host.port),
            "-o",
            f"ConnectTimeout={self.host.connect_timeout_s}",
            "-o",
            f"StrictHostKeyChecking={host_key_check}",
            "-o",
            f'UserKnownHostsFile="{known_hosts}"',
            "-o",
            f"GlobalKnownHostsFile={os.devnull}",
            "-o",
            "ServerAliveInterval=10",
            "-o",
            "ServerAliveCountMax=3",
        ]
        if policy == "openssh":
            command.extend(["-o", "UpdateHostKeys=no"])
        if not multiplex:
            # The session's lifetime must follow this SSH process, even if
            # the user's SSH config enables a persistent master connection.
            command.extend(["-S", "none"])
        else:
            control_root = Path(tempfile.gettempdir()) / f"embodit-ssh-{os.getuid()}"
            control_root.mkdir(mode=0o700, exist_ok=True)
            control_root.chmod(0o700)
            digest = hashlib.sha256(
                f"{self.target}:{self.host.port}:{pins}:{policy}:{self.host.auth.identity_file}".encode("utf-8")
            ).hexdigest()[:24]
            command.extend([
                "-o", "ControlMaster=auto",
                "-o", "ControlPersist=15",
                "-o", f"ControlPath={control_root / digest}",
            ])
        environment = os.environ.copy()
        auth = self.host.auth
        if auth is None:
            raise ValueError("SSH 主机缺少 auth")
        if auth.type == "key":
            identity = Path(auth.identity_file or "").expanduser().resolve()
            command.extend(
                [
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "IdentitiesOnly=yes",
                    "-i",
                    str(identity),
                ]
            )
        else:
            password = auth.resolved_password()
            environment.update(
                {
                    "SSH_ASKPASS": str(self._askpass_helper()),
                    "SSH_ASKPASS_REQUIRE": "force",
                    "DISPLAY": environment.get("DISPLAY") or "embodit:0",
                    "EMBODIT_RECIPE_SSH_PASSWORD": password or "",
                }
            )
            command.extend(
                [
                    "-o",
                    "BatchMode=no",
                    "-o",
                    "NumberOfPasswordPrompts=1",
                    "-o",
                    "PreferredAuthentications=publickey,password,keyboard-interactive",
                ]
            )
        return command, environment

    def run(
        self,
        args: list[str],
        *,
        timeout: float = 30,
        input_data: bytes | None = None,
    ) -> RemoteResult:
        auth = self.host.auth
        if auth is None:
            raise ValueError("SSH 主机缺少 auth")
        base, environment = self.base_command()
        remote_command = shlex.join(args)
        try:
            completed = subprocess.run(
                [*base, "--", self.target, remote_command],
                # Never inherit the workbench console or its launcher pipe.
                stdin=subprocess.DEVNULL if input_data is None else None,
                input=input_data,
                capture_output=True,
                check=False,
                timeout=timeout,
                env=environment,
                start_new_session=auth.type != "key",
            )
            return RemoteResult(
                completed.returncode,
                completed.stdout.decode("utf-8", errors="replace"),
                completed.stderr.decode("utf-8", errors="replace"),
            )
        except subprocess.TimeoutExpired as error:
            return RemoteResult(
                124,
                _decode(error.stdout),
                _decode(error.stderr),
                timed_out=True,
            )


def _decode(value: str | bytes | None) -> str:
    if value is None:
        return ""
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value


def require_remote_ok(result: RemoteResult, action: str) -> RemoteResult:
    if result.timed_out:
        raise TimeoutError(f"{action}超时")
    if result.returncode != 0:
        output = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"{action}失败：{output[-2000:] or 'remote command failed'}")
    return result
