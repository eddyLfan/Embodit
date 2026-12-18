"""No network or real SSH processes are used in relay tests."""

import io
import queue
import shlex
import subprocess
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
            base_command=Mock(return_value=(["ssh", "-F", "none", "-S", "none", "-o", "BatchMode=yes"], {"role": role})),
        )

    tunnel = TunnelSpec(source_host="robot", destination_host="model", local_port=8001, remote_port=8002)
    instance = relay.RobotForward(runner("robot"), tunnel)
    popen = Mock()
    monkeypatch.setattr(relay.subprocess, "Popen", popen)
    try:
        yield instance, popen
    finally:
        instance.stop()


def test_only_one_dedicated_robot_forward_and_stop(bridge):
    instance, popen = bridge
    session = Session()
    popen.return_value = session
    instance.start()
    assert instance.status()["ActiveState"] == "active"
    assert instance.logs(1)["lines"] == ["-R 已就绪"]
    popen.assert_called_once()
    instance.robot.base_command.assert_called_once_with(multiplex=False)
    cmd, = popen.call_args.args
    assert cmd[-5:-1] == ["-R", "127.0.0.1:8001:127.0.0.1:8002", "--", instance.robot.target]
    assert {"-T", "ExitOnForwardFailure=yes", "BatchMode=yes"} <= set(cmd)
    assert cmd[cmd.index("-S") + 1] == "none"
    assert not {"-L", "-f", "-n", "-N"} & set(cmd)
    args = shlex.split(cmd[-1])
    assert args[:3] == ["python3", "-u", "-c"] and args[4:] == ["8001"]
    assert "GatewayPorts" in args[3]
    assert popen.call_args.kwargs["stdin"] == popen.call_args.kwargs["stdout"] == subprocess.PIPE
    instance.stop()
    instance.stop()
    assert instance.status()["ActiveState"] == "inactive"
    session.stdin.close.assert_called_once()
    assert session.reaped.is_set()


@pytest.mark.parametrize("side", ["local_bind", "remote_bind"])
def test_reject_unsafe_config_before_auth_or_spawn(bridge, side):
    instance, popen = bridge
    setattr(instance.tunnel, side, "0.0.0.0")
    with pytest.raises(ValueError):
        instance.start()
    instance.robot.base_command.assert_not_called()
    popen.assert_not_called()


def test_disconnect_reaps_session_and_allows_restart(bridge):
    instance, popen = bridge
    first = Session()
    popen.side_effect = [first, Session()]
    instance.start()
    first.exit()
    assert first.reaped.wait(2)
    assert instance.status()["ActiveState"] == "failed"
    instance.start()
    assert instance.status()["ActiveState"] == "active"


def test_failure_before_ready_keeps_diagnostics(bridge):
    instance, popen = bridge
    second = Session(ready=False)
    second.output.put(b"Unsafe listener; check GatewayPorts\n")
    second.exit()
    popen.return_value = second
    with pytest.raises(RuntimeError, match="启动中断"):
        instance.start()
    assert second.reaped.is_set()
    assert "GatewayPorts" in str(instance.logs()["lines"])


def test_timeout_force_closes_forward(bridge):
    instance, popen = bridge
    instance.tunnel.startup_timeout_s = 0.1
    second = Session(ready=False, stubborn=True)
    popen.return_value = second
    with pytest.raises(TimeoutError):
        instance.start()
    assert second.reaped.is_set() and second.code == -9


def test_stop_interrupts_pending_startup(bridge):
    instance, popen = bridge
    second = Session(ready=False)
    opening = threading.Event()

    def launch(cmd, **kwargs):
        if "-R" in cmd:
            opening.set()
            return second

    popen.side_effect = launch
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(instance.start)
        assert opening.wait(2)
        instance.stop()
        with pytest.raises(RuntimeError, match="启动中断"):
            pending.result(timeout=2)
    assert second.reaped.is_set()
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
        address = {"/proc/net/tcp": v4, "/proc/net/tcp6": v6}[str(path)]
        rows = "header\n0: 00000000:1F41 other 01\n1: 00000000:1F42 other 0A\n"
        return io.StringIO(rows + (f"2: {address}:1F41 other 0A\n" if address else ""))

    from deploy.assets.forward_guard import verify
    monkeypatch.setattr("pathlib.Path.open", table)
    if safe:
        verify(8001)
    else:
        with pytest.raises(SystemExit, match="GatewayPorts"):
            verify(8001)
