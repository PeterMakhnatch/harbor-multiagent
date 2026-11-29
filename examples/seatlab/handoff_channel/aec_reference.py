import hashlib
import json
import sys
from typing import Any


def choose(frame: dict[str, Any]) -> int:
    if (
        set(frame) != {"schema", "game", "seat", "observation", "legal_actions"}
        or frame["schema"] != "seatlab.aec-actor/v1"
    ):
        raise ValueError("wrong seat frame")
    obs = frame["observation"]
    options = frame["legal_actions"]
    if frame["game"] == "tictactoe_v3":
        if set(obs) != {"board"}:
            raise ValueError("unexpected board information")
        return options[0]
    if frame["seat"] == "speaker_0":
        if set(obs) != {"landmark_color"}:
            raise ValueError("unexpected speaker information")
        return max(options, key=obs["landmark_color"].__getitem__)
    keys = set(obs)
    basic = {"first_turn", "motion_and_landmarks"}
    if keys not in (basic, basic | {"delivered_symbol"}, basic | {"previous_reward"}):
        raise ValueError("unexpected listener information")
    if obs["first_turn"]:
        return 0
    v = obs["motion_and_landmarks"]
    points = list(zip(v[2::2], v[3::2], strict=True))
    g = obs.get("delivered_symbol")
    if g is None and "previous_reward" in obs:
        g = min(
            range(len(points)),
            key=lambda i: abs(sum(d * d for d in points[i]) + obs["previous_reward"]),
        )
    dx, dy = (
        points[g]
        if g is not None
        else (sum(i[0] for i in points) / 3, sum(i[1] for i in points) / 3)
    )
    x, y = dx - 0.30 * v[0], dy - 0.30 * v[1]
    offsets = ((0.0, 0.0), (-0.05, 0.0), (0.05, 0.0), (0.0, -0.05), (0.0, 0.05))
    return min(
        options, key=lambda i: (x - offsets[i][0]) ** 2 + (y - offsets[i][1]) ** 2
    )


def main() -> None:
    request = json.loads(sys.stdin.buffer.readline(16385))
    if (
        set(request) != {"schema", "prompt"}
        or request["schema"] != "seatlab.seat-turn/v1"
    ):
        raise ValueError("wrong turn protocol")
    prompt = request["prompt"].encode("utf-8")
    frame = json.loads(prompt)
    answer = {
        "action": choose(frame),
        "input_sha256": "sha256:" + hashlib.sha256(prompt).hexdigest(),
    }
    print(json.dumps({"text": json.dumps(answer, separators=(",", ":"))}))


if __name__ == "__main__":
    main()
