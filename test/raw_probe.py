#!/usr/bin/env python3
"""Send raw JSON commands to a Marstek device and print the raw responses.

Usage:
    python test/raw_probe.py --ip 192.168.1.30 ES.GetMode ES.GetStatus
    python test/raw_probe.py --ip 192.168.1.30 --send '{"id":1,"method":"ES.SetMode","params":{"id":0,"config":{"mode":"Manual"}}}'
"""
from __future__ import annotations

import argparse
import json
import socket
import sys

DEFAULT_PORT = 30000
TIMEOUT = 8.0


def send(sock: socket.socket, host: str, port: int, payload: dict) -> dict | None:
    sock.sendto(json.dumps(payload).encode(), (host, port))
    try:
        data, _ = sock.recvfrom(65535)
        return json.loads(data.decode())
    except socket.timeout:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ip", required=True)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--send", help="Raw JSON params dict to send as ES.SetMode config")
    parser.add_argument("methods", nargs="*", help="Methods to query (GET-style)")
    args = parser.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(TIMEOUT)

    req_id = 0
    results = {}
    for method in args.methods:
        req_id += 1
        payload = {"id": req_id, "method": method, "params": {"id": 0}}
        resp = send(sock, args.ip, args.port, payload)
        results[method] = resp
        print(f"=== {method} ===")
        print(json.dumps(resp, indent=2) if resp is not None else "(no response)")
        print()

    if args.send:
        req_id += 1
        config = json.loads(args.send)
        payload = {"id": req_id, "method": "ES.SetMode", "params": {"id": 0, "config": config}}
        resp = send(sock, args.ip, args.port, payload)
        print("=== ES.SetMode ===")
        print(f"sent config: {json.dumps(config)}")
        print(json.dumps(resp, indent=2) if resp is not None else "(no response)")
        print()

    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
