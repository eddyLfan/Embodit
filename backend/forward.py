"""Print the single Windows OpenSSH command for this Linux checkout."""

import argparse
import os
from pathlib import Path
import re
import shlex
from urllib.parse import urlsplit


def port(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("expected a port between 1 and 65535")
    return number


def main() -> None:
    parser = argparse.ArgumentParser(prog="bash embodit.sh forward-command")
    parser.add_argument("--state", type=Path, required=True, help=argparse.SUPPRESS)
    parser.add_argument("target", nargs="?", default=os.getenv("EMBODIT_SSH_TARGET", "workspace"),
                        help="Windows SSH alias or user@host (default: workspace)")
    parser.add_argument("local_port", type=port, nargs="?", default=os.getenv("EMBODIT_FORWARD_PORT", "8765"))
    parser.add_argument("--robot", help="Robot IP or hostname as seen from Windows (omit for Web only)")
    parser.add_argument("--robot-port", type=port, help="Robot SSH port on the Windows network (default: 22)")
    parser.add_argument("--bridge-port", type=port, help="Linux port matching robot host.port (default: 2222)")
    args = parser.parse_args()
    host = r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*"
    if not re.fullmatch(rf"(?:{host}@)?{host}", args.target):
        parser.error("expected a Windows SSH alias or user@host")
    if args.robot is not None and not re.fullmatch(host, args.robot):
        parser.error("--robot requires an IPv4 address or hostname, without user or port")
    if not args.robot and (args.bridge_port or args.robot_port):
        parser.error("--robot-port and --bridge-port require --robot")

    url_file = args.state / "service.url"
    try:
        service = urlsplit(url_file.read_text().strip()) if url_file.is_file() else None
        remote_port = service.port if service else port(os.getenv("EMBODY_PORT", "8765"))
        if not remote_port:
            parser.error("missing Linux Web port in service.url")
    except (ValueError, argparse.ArgumentTypeError) as error:
        parser.error(str(error))
    options = [
        "ssh", "-T", "-S", "none", "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
        "-L", f"127.0.0.1:{args.local_port}:127.0.0.1:{remote_port}",
    ]
    if args.robot:
        bridge_port = args.bridge_port or 2222
        if bridge_port == remote_port:
            parser.error("the Linux Web and robot SSH ports must be different")
        guard = Path(__file__).resolve().parent / "deploy/assets/forward_guard.py"
        # Quote the remote argv for Bash, then quote the whole command for PowerShell.
        command = shlex.join(["python3", "-u", str(guard), str(bridge_port)])
        options.extend(["-R", f"127.0.0.1:{bridge_port}:{args.robot}:{args.robot_port or 22}",
                        "--", args.target, "'" + command.replace("'", "''") + "'"])
    else:
        options.extend(["-N", "--", args.target])
    print("Run in Windows PowerShell and keep the window open:")
    print(" ".join(options))
    if service and service.query:
        print(f"Private browser URL (open once): http://127.0.0.1:{args.local_port}/?{service.query}")
    else:
        print("Start Embodit on Linux and rerun this command for the private browser URL.")


if __name__ == "__main__":
    main()
