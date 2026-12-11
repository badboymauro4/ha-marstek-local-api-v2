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


def build_test_schedule() -> dict:
    """Build a full 10-slot Manual config: slot 0 charges at night, slot 1 discharges in the evening."""
    slots = [
        {"time_num": 0, "start_time": "01:00", "end_time": "05:00", "week_set": 127, "power": -1000, "enable": 1},
        {"time_num": 1, "start_time": "17:00", "end_time": "21:00", "week_set": 127, "power": 1500, "enable": 1},
    ]
    for time_num in range(2, 10):
        slots.append(
            {"time_num": time_num, "start_time": "00:00", "end_time": "00:00", "week_set": 0, "power": 0, "enable": 0}
        )
    return {"mode": "Manual", "manual_cfg": slots}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ip", required=True)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--send", help="Raw JSON config to send as ES.SetMode")
    parser.add_argument("--send-test-schedule", action="store_true",
                        help="Send a built-in full 10-slot Manual test schedule")
    parser.add_argument("methods", nargs="*", help="Methods to query (GET-style)")
    args = parser.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(TIMEOUT)

    req_id = 0
    for method in args.methods:
        req_id += 1
        payload = {"id": req_id, "method": method, "params": {"id": 0}}
        resp = send(sock, args.ip, args.port, payload)
        print(f"=== {method} ===")
        print(json.dumps(resp, indent=2) if resp is not None else "(no response)")
        print()

    send_config = None
    if args.send:
        send_config = json.loads(args.send)
    elif args.send_test_schedule:
        send_config = build_test_schedule()

    if send_config is not None:
        req_id += 1
        payload = {"id": req_id, "method": "ES.SetMode", "params": {"id": 0, "config": send_config}}
        resp = send(sock, args.ip, args.port, payload)
        print("=== ES.SetMode ===")
        print(f"sent config: {json.dumps(send_config)}")
        print(json.dumps(resp, indent=2) if resp is not None else "(no response)")
        print()

    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
