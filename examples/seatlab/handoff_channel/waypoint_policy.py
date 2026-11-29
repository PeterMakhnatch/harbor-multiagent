import json
import math
from collections.abc import Callable
from typing import Any

from . import aec_reference

SPEAKER = "speaker_0"
LISTENER = "listener_0"
SCHEMA = "seatlab.waypoint-request/v1"
SPEAK = "Send one landmark index to your teammate. Red, green and blue name landmarks 0, 1 and 2, respectively. The private RGB vector identifies the target color."
LISTEN = "Select one waypoint for your motion controller. Your teammate sends the index of the target landmark using 0, 1 or 2. You see only that message. The motion controller, not you, chooses movements."


def query(frame: dict[str, Any]) -> str | None:
    if (
        set(frame) != {"schema", "game", "seat", "observation", "legal_actions"}
        or frame["schema"] != "seatlab.aec-actor/v1"
        or frame["game"] != "simple_speaker_listener_v4"
    ):
        raise ValueError("expected stock native navigation actor input")
    seat = frame["seat"]
    obs = frame["observation"]
    opts = frame["legal_actions"]
    if seat == SPEAKER and opts == [0, 1, 2] and set(obs) == {"landmark_color"}:
        rgb = obs["landmark_color"]
        if (
            type(rgb) is not list
            or len(rgb) != 3
            or any(type(x) not in (int, float) or not math.isfinite(x) for x in rgb)
        ):
            raise ValueError("invalid speaker color")
        instruction = SPEAK
        fields = {"landmark_color": rgb}
    elif seat == LISTENER and opts == [0, 1, 2, 3, 4]:
        if type(obs) is not dict or type(obs.get("first_turn")) is not bool:
            raise ValueError("invalid listener turn")
        first = obs["first_turn"]
        keys = (
            {"motion_and_landmarks", "first_turn"}
            if first
            else {"motion_and_landmarks", "first_turn", "delivered_symbol"}
        )
        motion = obs.get("motion_and_landmarks")
        if (
            set(obs) != keys
            or type(motion) is not list
            or len(motion) != 8
            or any(type(x) not in (int, float) or not math.isfinite(x) for x in motion)
        ):
            raise ValueError("need message-only listener with valid private motion")
        if first:
            return None
        sig = obs["delivered_symbol"]
        index(sig)
        instruction = LISTEN
        fields = {"delivered_symbol": sig}
    else:
        raise ValueError("wrong action set, seat or information boundary")
    payload = {
        "schema": SCHEMA,
        "seat": seat,
        "observation": fields,
        "waypoints": [0, 1, 2],
    }
    return (
        instruction
        + '\nReturn only JSON: {"action": N}.\n'
        + json.dumps(
            payload,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    )


def index(value: Any) -> int:
    if type(value) is not int or not 0 <= value < 3:
        raise ValueError("waypoint must be one integer from 0 to 2")
    return value


def move(frame: dict[str, Any], lookup: Callable[[str], int]) -> int:
    prompt = query(frame)
    if prompt is None:
        return 0
    point = index(lookup(prompt))
    if frame["seat"] == SPEAKER:
        return point
    return aec_reference.choose(
        {**frame, "observation": {**frame["observation"], "delivered_symbol": point}}
    )
