import json
import subprocess
from collections.abc import Callable
from typing import Any


def command(*args: str) -> dict[str, Any]:
    data = subprocess.check_output(["seat-turn", *args], timeout=165)
    return json.loads(data)


def play(choose: Callable[[dict[str, Any]], int]) -> None:
    for _ in range(26):
        turn = command("observe")
        if turn == {"status": "closed"}:
            return
        chosen = choose(turn["frame"])
        if command("act", str(chosen)) != {"status": "accepted", "turn": turn["turn"]}:
            raise ValueError("native seat did not accept the observed turn")
    raise RuntimeError("stock game exceeded the maximum turns for one seat")


if __name__ == "__main__":
    from aec_reference import choose

    play(choose)
