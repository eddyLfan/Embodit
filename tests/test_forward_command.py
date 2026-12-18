"""Exercise the public Linux launcher without connecting to a host."""

import os
from pathlib import Path
import subprocess

import pytest


@pytest.fixture
def forward(tmp_path):
    launcher = Path(__file__).resolve().parents[1] / "embodit.sh"
    (tmp_path / "service.url").write_text("http://127.0.0.1:9988/?token=test%26secret\n")
    env = dict(os.environ, EMBODIT_STATE_DIR=str(tmp_path), EMBODY_PORT="9999",
               EMBODIT_FORWARD_PORT="8765", EMBODIT_SSH_TARGET="workspace")

    def run(*args):
        return subprocess.run(
            ["bash", str(launcher), "forward-command", *args], env=env,
            cwd=tmp_path, text=True, capture_output=True, timeout=10,
        )

    return run


def test_one_powershell_command_for_browser_and_robot(forward):
    result = forward("--robot", "192.0.2.20")
    assert result.returncode == 0, result.stderr
    _, command, url = result.stdout.splitlines()
    assert command.startswith("ssh -T ") and "ExitOnForwardFailure=yes" in command
    assert "-L 127.0.0.1:8765:127.0.0.1:9988" in command
    assert "-R 127.0.0.1:2222:192.0.2.20:22 -- workspace " in command
    assert "forward_guard.py" in command and "secret" not in command
    assert url.endswith("http://127.0.0.1:8765/?token=test%26secret")


def test_custom_ports_belong_to_the_correct_machine(forward):
    result = forward("alice@linux", "9876", "--robot", "robot.local",
                     "--robot-port", "2200", "--bridge-port", "2345")
    assert result.returncode == 0, result.stderr
    _, command, url = result.stdout.splitlines()
    assert "-L 127.0.0.1:9876:127.0.0.1:9988" in command
    assert "-R 127.0.0.1:2345:robot.local:2200 -- alice@linux " in command
    assert command.endswith("2345'")
    assert "127.0.0.1:9876/" in url


def test_browser_only_has_no_robot_listener(forward):
    result = forward()
    assert result.returncode == 0, result.stderr
    assert "-N -- workspace" in result.stdout
    assert "-R " not in result.stdout
    assert "forward_guard" not in result.stdout


@pytest.mark.parametrize("args", [
    ("--robot", "robot", "--bridge-port", "9988"),
    ("--robot", "robot", "--robot-port", "65536"),
    ("--bridge-port", "2222"),
    ("--robot", "robot;whoami"),
    ("workspace$(whoami)",),
    ("workspace", "0"),
])
def test_invalid_forward_fails_without_printing_login_link(forward, args):
    result = forward(*args)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "secret" not in result.stderr
