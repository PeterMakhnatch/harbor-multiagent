import json
import sys
from pathlib import Path
from typing import Any


def decide(frame: dict[str, Any]) -> dict[str, str]:
    if (
        frame.keys() != {"schema", "prompt"}
        or frame["schema"] != "seatlab.seat-turn/v1"
    ):
        raise ValueError("expected a stock command-seat prompt")
    view = json.loads(frame["prompt"].split("\n", 1)[1])
    if view["role"] == "inventory":
        decision = {"rows": view["cases"]}
    elif view["role"] == "dispatch":
        decision = {
            "rows": [
                {
                    "id": r["id"],
                    "bay": max(r["utilities"], key=r["utilities"].__getitem__),
                }
                for r in view["cases"]
            ]
        }
    else:
        raise ValueError("unexpected native seat")
    return {"text": json.dumps(decision, separators=(",", ":"))}


def main() -> int:
    if sys.argv[1:] == ["commands"]:
        argv = [sys.executable, "-I", "-B", str(Path(__file__).resolve())]
        result = {role: {"argv": argv, "env": []} for role in ("inventory", "dispatch")}
    elif not sys.argv[1:]:
        raw = sys.stdin.buffer.read(512 * 1024 + 1)
        if len(raw) > 512 * 1024:
            raise ValueError("seat turn exceeds reference command limit")
        result = decide(json.loads(raw))
    else:
        print("usage: reference_command.py [commands]", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
