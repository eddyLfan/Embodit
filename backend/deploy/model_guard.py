"""Run a Linux model wrapper for the lifetime of its parent workbench pipe."""

import os
import select
import signal
import subprocess
import sys
import time


def main():
    if len(sys.argv) != 2:
        raise SystemExit("expected one model wrapper path")
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    pipe = select.poll()
    pipe.register(0, select.POLLIN | select.POLLHUP | select.POLLERR)
    child = subprocess.Popen(
        ["bash", "--", sys.argv[1]], stdin=subprocess.DEVNULL, start_new_session=True,
    )
    try:
        while not stopping:
            # Leave the leader unreaped until cleanup is over. This pins the
            # process-group ID even if bash exits before its descendants.
            if os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                break
            for _, events in pipe.poll(100):
                if events & (select.POLLHUP | select.POLLERR | select.POLLNVAL) or not os.read(0, 4096):
                    stopping = True
                    break
    finally:
        try:
            os.killpg(child.pid, signal.SIGTERM)
            time.sleep(3.5)
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        finally:
            code = child.wait()
    return 0 if stopping else (code if code >= 0 else 128 - code)


if __name__ == "__main__":
    raise SystemExit(main())
