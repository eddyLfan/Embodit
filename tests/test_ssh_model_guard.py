"""Local pipes and short-lived shell fixtures only. No SSH or model required."""

import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux remote process guard")
GUARD = Path(__file__).resolve().parents[1] / "backend/deploy/assets/ssh_model_guard.py"


@pytest.mark.parametrize("end", ["eof", "hup", "term", "wrapper"])
def test_guard_bounds_own_group_lifetime(tmp_path, end):
    script = tmp_path / "example wrapper.sh"
    # The TERM-resistant descendant holds the stdout pipe open. communicate()
    # cannot finish until the entire group has actually been cleaned up.
    script.write_text(
        "test /dev/null -ef /dev/stdin || exit 70\n"
        "trap '' TERM\n"
        "sleep 12 &\n"
        "echo ready\n"
        "echo model-stderr >&2\n"
        + ("exit 23\n" if end == "wrapper" else "wait\n"),
        encoding="utf-8",
    )
    with subprocess.Popen(
        [sys.executable, "-c", GUARD.read_text(encoding="utf-8"), str(script)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as process:
        assert process.stdout.readline().strip() == "ready"
        process.stdin.write("keepalive\n")
        process.stdin.flush()
        time.sleep(0.15)
        assert process.poll() is None
        if end == "eof":
            process.stdin.close()
            process.stdin = None
        elif end in {"term", "hup"}:
            process.send_signal(signal.SIGTERM if end == "term" else signal.SIGHUP)
        # Keep the input open during the wrapper-exit and signal tests.
        assert process.wait(timeout=7) == (23 if end == "wrapper" else 0)
        _, stderr = process.communicate(timeout=1)
        assert stderr.strip() == "model-stderr"
