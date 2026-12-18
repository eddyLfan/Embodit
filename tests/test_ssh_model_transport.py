"""Foreground SSH model sessions. All process launches are mocked."""

import os
import shlex
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import transport
from deploy.recipe import RecipeHost


@pytest.fixture
def session(tmp_path, monkeypatch):
    popen = Mock()
    monkeypatch.setattr(transport.subprocess, "Popen", popen)
    monkeypatch.setattr(transport, "private_file", Mock())
    monkeypatch.setattr(
        transport,
        "os",
        SimpleNamespace(environ={"SYNTHETIC": "1"}, devnull=os.devnull, getuid=lambda: 0),
    )
    identity = tmp_path / "test identity"
    identity.touch()
    host = RecipeHost(
        address="example.invalid", port=2222, user="model",
        service_manager="ssh", host_key_policy="strict",
        auth={"type": "key", "identity_file": str(identity)},
    )
    runner = transport.RecipeSshRunner(host, tmp_path / "known hosts", tmp_path / "askpass")
    return runner, popen


def test_model_session_uses_dedicated_binary_pipes_and_exact_remote_argv(session):
    runner, popen = session
    args = ["python3", "-c", "import sys\nprint('ready')\nprint(sys.argv[1])", "path with 'quotes' and $vars"]
    assert runner.open_session(args) is popen.return_value
    popen.assert_called_once()
    command, = popen.call_args.args
    options = popen.call_args.kwargs
    assert command[-4:-1] == ["-T", "--", "model@example.invalid"]
    assert shlex.split(command[-1]) == args
    assert "-f" not in command
    assert command[command.index("-S") + 1] == "none"
    assert not any(part.startswith(("ControlMaster=", "ControlPath=", "ControlPersist=")) for part in command)
    assert command[command.index("-p") + 1] == "2222"
    assert "StrictHostKeyChecking=yes" in command
    assert f'UserKnownHostsFile="{runner.known_hosts.as_posix()}"' in command
    assert "IdentitiesOnly=yes" in command and "BatchMode=yes" in command
    assert options["stdin"] == options["stdout"] == subprocess.PIPE
    assert options["stderr"] == subprocess.STDOUT
    assert not options.get("text") and not options.get("shell")
    assert options["env"] == {"SYNTHETIC": "1"}
    if os.name == "nt":
        assert options["creationflags"] & subprocess.CREATE_NO_WINDOW


@pytest.mark.parametrize("manager", ["system", "user"])
def test_non_ssh_managers_never_launch_foreground_session(session, manager):
    runner, popen = session
    runner.host = runner.host.model_copy(update={"service_manager": manager})
    with pytest.raises(ValueError, match="service_manager=ssh"):
        runner.open_session(["python3"])
    popen.assert_not_called()


def test_empty_model_session_never_starts_interactive_shell(session):
    runner, popen = session
    with pytest.raises(ValueError, match="远程命令"):
        runner.open_session([])
    popen.assert_not_called()


def test_use_existing_openssh_pins_read_only(session, tmp_path, monkeypatch):
    runner, _ = session
    monkeypatch.setattr(transport.Path, 'home', lambda: tmp_path)
    runner.host.host_key_policy = 'openssh'
    command, _ = runner.base_command(multiplex=False)
    assert 'StrictHostKeyChecking=yes' in command and 'UpdateHostKeys=no' in command
    assert f'UserKnownHostsFile="{tmp_path.as_posix()}/.ssh/known_hosts"' in command


@pytest.mark.parametrize('data', [None, b'config'])
def test_commands_do_not_read_workbench_stdin(session, monkeypatch, data):
    runner, _ = session
    run = Mock(return_value=subprocess.CompletedProcess([], 0, b'', b''))
    monkeypatch.setattr(transport.subprocess, "run", run)
    runner.run(['python3', '-V'], input_data=data)
    assert run.call_args.kwargs['stdin'] == (subprocess.DEVNULL if data is None else None)
    assert run.call_args.kwargs['input'] == data
