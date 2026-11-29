#!/usr/bin/env python3
import argparse
import hashlib
import json
import socket
import sys
import time
from pathlib import Path
from typing import Any

SOCKET = Path("/run/seat/turn.sock")


def exchange(request: dict[str, Any]) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(10.0)
        s.connect(str(SOCKET))
        s.sendall(json.dumps(request, separators=(",", ":")).encode("utf8") + b"\n")
        with s.makefile("rb") as f:
            line = f.readline(8193)
    if len(line) > 8192 or not line.endswith(b"\n"):
        raise ValueError("invalid native role reply")
    reply = json.loads(line)
    if type(reply) is not dict:
        raise ValueError("invalid native role reply")
    return reply


def observe() -> dict[str, Any]:
    deadline = time.monotonic() + 150
    for _ in range(54):
        reply = exchange({"op": "observe"})
        if reply.get("status") in ("your_turn", "closed"):
            return reply
        if reply.get("status") != "waiting" or time.monotonic() >= deadline:
            break
    raise RuntimeError("no native turn became available")


def act(turn: dict[str, Any], action: int) -> None:
    if turn.get("status") != "your_turn":
        raise ValueError("observe a live turn first")
    pin = "sha256:" + hashlib.sha256(turn["prompt"].encode("utf8")).hexdigest()
    reply = exchange(
        {"op": "act", "turn": turn["turn"], "input_sha256": pin, "action": action}
    )
    if reply != {"status": "accepted", "turn": turn["turn"]}:
        raise ValueError("action not accepted for this turn")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Speak to your private PettingZoo seat. Observe before acting."
    )
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("observe")
    sub.add_parser("act").add_argument("action", type=int)
    a = parser.parse_args()
    saved = Path.home() / ".farama-turn.json"
    try:
        if a.op == "observe":
            t = observe()
            saved.write_text(json.dumps(t), encoding="utf8")
            visible = (
                {"status": "closed"}
                if t["status"] == "closed"
                else {"turn": t["turn"], "frame": json.loads(t["prompt"])}
            )
            print(json.dumps(visible))
            return 0
        t = json.loads(saved.read_bytes())
        act(t, a.action)
        print(json.dumps({"status": "accepted", "turn": t["turn"]}))
        return 0
    except (OSError, KeyError, ValueError, TypeError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
