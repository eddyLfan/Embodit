"""Verify a Linux sshd reverse listener and keep it alive until the client disconnects."""

import ipaddress
from pathlib import Path
import struct
import sys


def verify(port):
    listeners = set()
    for path in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        if not path.exists() and path.name == "tcp6":
            continue
        with path.open(encoding="ascii") as table:
            next(table)
            for line in table:
                _, local, _, state, *_ = line.split()
                addr, local_port = local.split(":")
                if state == "0A" and int(local_port, 16) == port:
                    # Linux reports each 32-bit word in native byte order.
                    packed = b"".join(struct.pack("=I", int(addr[i:i+8], 16)) for i in range(0, len(addr), 8))
                    listeners.add(str(ipaddress.ip_address(packed)))
    if "127.0.0.1" not in listeners or listeners - {"127.0.0.1", "::1"}:
        raise SystemExit("Unsafe or missing loopback listener. Check sshd GatewayPorts.")


if __name__ == "__main__":
    verify(int(sys.argv[1]))
    print("EMBODIT_RELAY_READY", flush=True)
    while sys.stdin.buffer.read(1):
        pass
