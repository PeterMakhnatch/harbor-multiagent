import hashlib
import json
import runpy
import sys
from collections.abc import Callable
from typing import Any


def play(
    role: str,
    moves: list[list[Any]],
    observe: Callable[[], dict[str, Any]],
    act: Callable[[dict[str, Any], int], None],
) -> dict[str, Any]:
    if not 1 <= len(moves) <= 25:
        raise ValueError("invalid single-seat tape length")
    for n, (pin, action) in enumerate(moves):
        frame = observe()
        if (
            frame.get("status") != "your_turn"
            or type(frame.get("turn")) is not int
            or frame["turn"] != n
        ):
            raise ValueError("seat closed early or native turn changed")
        raw = frame["prompt"].encode("ascii")
        actual = "sha256:" + hashlib.sha256(raw).hexdigest()
        payload = json.loads(raw)
        if (
            actual != pin
            or payload["seat"] != role
            or type(action) is not int
            or action not in payload["legal_actions"]
        ):
            raise ValueError("tape differs from current private actor input")
        act(frame, action)
    if observe() != {"status": "closed"}:
        raise ValueError("seat tape ended before the game")
    return {"role": role, "submitted": len(moves), "closed": True}


if __name__ == "__main__":
    seat = runpy.run_path("/usr/local/bin/seat-turn")
    print(
        json.dumps(
            play(sys.argv[1], json.loads(sys.argv[2]), seat["observe"], seat["act"])
        )
    )
