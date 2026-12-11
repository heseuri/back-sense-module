"""Send sample radar UDP data for a bench test of the Pi and wrist."""

import argparse
import json
import socket
from time import monotonic, sleep


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5005)
    parser.add_argument("--side", choices=("left", "right"), default="left")
    parser.add_argument("--seconds", type=int, default=7)
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("--seconds must be positive")
    target = args.host, args.port
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(1)
        sock.sendto(b"PING:1", target)
        reply, _ = sock.recvfrom(1024)
        if reply != b"PONG:1":
            raise RuntimeError(f"Unexpected response: {reply!r}")
        print("PONG:1 OK")
        started = monotonic()
        for seq in range(args.seconds * 10 + 1):
            detected = seq < args.seconds * 10
            sample = {
                "module": args.side,
                "seq": seq,
                "timestamp_ms": int((monotonic() - started) * 1000),
                "valid": True,
                "detected": detected,
                "distance_m": 1.8 if detected else 0,
                "speed_mps": -2.0 if detected else 0,
                "energy": 500 if detected else 0,
            }
            sock.sendto(json.dumps(sample).encode("utf-8"), target)
            sleep(.1)


if __name__ == "__main__":
    main()
