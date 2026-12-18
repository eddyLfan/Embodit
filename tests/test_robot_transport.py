"""Robot SSH transport. All process launches are mocked."""

import os
import shlex
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import transport
from deploy.recipe import RobotHost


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
    host = RobotHost(
        port=2222, user="robot",
        host_key_policy="strict",
        auth={"type": "key", "identity_file": str(identity)},
    )
    runner = transport.RecipeSshRunner(host, tmp_path / "known hosts", tmp_path / "askpass")
    return runner, popen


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
