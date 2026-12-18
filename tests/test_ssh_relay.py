"""No network or real SSH processes are used in relay tests."""

import io
import os
import queue
import shlex
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import relay
from deploy.recipe import TunnelSpec


class Session:
    def __init__(self, ready=True, stubborn=False):
        self.output = queue.Queue()
        self.stdout = io.BytesIO()
        self.stdout.readline = lambda size: self.output.get(timeout=3)
        self.stdin = Mock(close=Mock(side_effect=None if stubborn else self.exit))
        self.reaped = threading.Event()
        self.code = None
        if ready:
            self.output.put(b"EMBODIT_RELAY_READY\n")

    def poll(self):
        return self.code

    def exit(self):
        if self.code is None:
            self.code = 0
            self.output.put(b"")

    def kill(self):
        self.exit()
        self.code = -9

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired("ssh", timeout)
        self.reaped.set()
        return self.code


@pytest.fixture
def bridge(monkeypatch):
    def runner(role):
        return SimpleNamespace(
            host=SimpleNamespace(connection="ssh", auth=SimpleNamespace(type="key")),
            target=f"{role}@host.invalid",
            base_command=Mock(return_value=(["ssh", "-S", "none", "-o", "BatchMode=yes"], {"role": role})),
        )

    tunnel = TunnelSpec(source_host="robot", destination_host="model", local_port=8001, remote_port=8002)
    instance = relay.WorkbenchRelay(runner("robot"), runner("model"), tunnel)
    popen = Mock()
    monkeypatch.setattr(relay.subprocess, "Popen", popen)
    monkeypatch.setattr(relay, "_free_port", lambda: 54321)
    try:
        yield instance, popen
    finally:
        instance.stop()


def test_dedicated_forwards_and_stop(bridge):
    instance, popen = bridge
    sessions = [Session(), Session()]
    popen.side_effect = sessions
    assert instance.start() is None
    assert instance.status()["ActiveState"] == "active"
    assert instance.logs(1)["lines"] == ["-R 已就绪"]
    assert popen.call_count == 2
    for call, runner, flag, binding in (
        (popen.call_args_list[0], instance.model, "-L", "127.0.0.1:54321:127.0.0.1:8002"),
        (popen.call_args_list[1], instance.robot, "-R", "127.0.0.1:8001:127.0.0.1:54321"),
    ):
        runner.base_command.assert_called_once_with(multiplex=False)
        cmd, = call.args
        assert cmd[-5:-1] == [flag, binding, "--", runner.target]
        assert {"-T", "ExitOnForwardFailure=yes", "BatchMode=yes"} <= set(cmd)
        assert cmd[cmd.index("-F") + 1] == cmd[cmd.index("-S") + 1] == "none"
        assert not {"-f", "-n", "-N"} & set(cmd)
        args = shlex.split(cmd[-1])
        assert args[:3] == ["python3", "-u", "-c"] and args[3].endswith(relay._HOLD)
        if flag == "-R":
            assert args[3].startswith(relay._CHECK_BIND) and args[4:] == ["8001"]
        assert call.kwargs["env"] == runner.base_command.return_value[1]
        assert call.kwargs["stdin"] == call.kwargs["stdout"] == subprocess.PIPE
        assert call.kwargs["stderr"] == subprocess.STDOUT
        if os.name == "nt":
            assert call.kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
    instance.stop()
    instance.stop()
    assert instance.status()["ActiveState"] == "inactive"
    for session in sessions:
        session.stdin.close.assert_called_once()
        assert session.reaped.is_set()


@pytest.mark.parametrize("side", ["robot", "model", "local_bind", "remote_bind"])
def test_reject_unsafe_config_before_auth_or_spawn(bridge, side):
    instance, popen = bridge
    if side.endswith("bind"):
        setattr(instance.tunnel, side, "0.0.0.0")
    else:
        getattr(instance, side).host.auth.type = "password"
    with pytest.raises(ValueError):
        instance.start()
    instance.model.base_command.assert_not_called()
    instance.robot.base_command.assert_not_called()
    popen.assert_not_called()


@pytest.mark.parametrize("lost", [0, 1])
def test_either_disconnect_reaps_both_and_allows_restart(bridge, lost):
    instance, popen = bridge
    sessions = [Session(), Session()]
    popen.side_effect = sessions + [Session(), Session()]
    instance.start()
    sessions[lost].exit()
    assert all(s.reaped.wait(2) for s in sessions)
    assert instance.status()["ActiveState"] == "failed"
    instance.start()
    assert instance.status()["ActiveState"] == "active"


def test_second_process_spawn_failure_reaps_first(bridge):
    instance, popen = bridge
    first = Session()
    popen.side_effect = [first, OSError("spawn failed")]
    with pytest.raises(OSError, match="spawn failed"):
        instance.start()
    assert first.reaped.is_set()


def test_failure_before_ready_keeps_diagnostics(bridge):
    instance, popen = bridge
    first, second = Session(), Session(ready=False)
    second.output.put(b"Unsafe listener; check GatewayPorts\n")
    second.exit()
    popen.side_effect = [first, second]
    with pytest.raises(RuntimeError, match="启动中断"):
        instance.start()
    assert first.reaped.is_set() and second.reaped.is_set()
    assert "GatewayPorts" in str(instance.logs()["lines"])


def test_timeout_force_closes_both(bridge):
    instance, popen = bridge
    instance.tunnel.startup_timeout_s = 0.1
    first, second = Session(), Session(ready=False, stubborn=True)
    popen.side_effect = [first, second]
    with pytest.raises(TimeoutError):
        instance.start()
    assert first.reaped.is_set() and second.reaped.is_set() and second.code == -9


def test_stop_interrupts_pending_startup(bridge):
    instance, popen = bridge
    first, second = Session(), Session(ready=False)
    opening = threading.Event()

    def launch(cmd, **kwargs):
        if "-R" in cmd:
            opening.set()
            return second
        return first

    popen.side_effect = launch
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(instance.start)
        assert opening.wait(2)
        instance.stop()
        with pytest.raises(RuntimeError, match="启动中断"):
            pending.result(timeout=2)
    assert first.reaped.is_set() and second.reaped.is_set()
    assert instance.status()["ActiveState"] == "inactive"


@pytest.mark.parametrize("v4,v6,safe", [
    ("0100007F", "", True),
    ("0100007F", "00000000000000000000000001000000", True),
    ("00000000", "", False),
    ("0100007F", "0" * 32, False),
    ("", "", False),
])
def test_remote_guard_with_synthetic_proc_tables(monkeypatch, v4, v6, safe):
    def table(path, encoding):
        address = {"/proc/net/tcp": v4, "/proc/net/tcp6": v6}[path]
        rows = "header\n0: 00000000:1F41 other 01\n1: 00000000:1F42 other 0A\n"
        return io.StringIO(rows + (f"2: {address}:1F41 other 0A\n" if address else ""))

    monkeypatch.setattr(sys, "argv", ["-c", "8001"])
    if safe:
        exec(relay._CHECK_BIND, {"open": table})
    else:
        with pytest.raises(SystemExit, match="GatewayPorts"):
            exec(relay._CHECK_BIND, {"open": table})
