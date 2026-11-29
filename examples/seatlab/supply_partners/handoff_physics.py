import hashlib
from itertools import product
from pathlib import Path
from random import Random

from . import handoff_tape
from .tasklib import TASK_DIR, runtime, supply

SCHEMA = "seatlab.supply-stock-table/v1"
WIDTH = supply.DEADLINE_TICK + 1
SLOT_COUNT = len(supply.LAYOUTS) * len(supply.ITEMS)
TABLE = Path(__file__).with_name("samples") / "conveyor-stock.json"
TABLE_PIN = "sha256:f40ee85818942e06fb0bc44ba949c06037e565fbcc114c5a8bc5eeb36da1f96b"


def _binding() -> dict:
    directory = TASK_DIR / "environment"
    return {
        "jar_sha256": runtime.ENGINE_SHA256,
        "files": {
            name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
            for name in ("SupplyLine.java", "supply.py", "runtime.py")
        },
    }


def coordinates() -> list[tuple[int, int, int]]:
    moves = [(-1, 0), *product(range(len(supply.ITEMS)), range(WIDTH))]
    return [
        (layout, lane, tick)
        for layout in range(len(supply.LAYOUTS))
        for lane, tick in moves
    ]


def pack(actions: list[tuple[int, int, int]], observations: list[dict]) -> dict:
    expected = coordinates()
    if (
        len(actions) != len(expected)
        or len(observations) != len(expected)
        or set(actions) != set(expected)
    ):
        raise ValueError(
            "stock table does not cover every legal native request exactly once"
        )
    stock = dict(zip(actions, observations, strict=True))
    profiles = []
    slots = []
    for layout in range(len(supply.LAYOUTS)):
        supply.score_request(layout, [layout, -1, 0], stock[layout, -1, 0])
        for lane, material in enumerate(supply.LAYOUTS[layout]):
            index = supply.ITEMS.index(material)
            profile = []
            for tick in range(WIDTH):
                obs = stock[layout, lane, tick]
                supply.score_request(layout, [layout, lane, tick], obs)
                profile.append([obs["at_deadline"][index], obs["at_end"][index]])
            if profile not in profiles:
                profiles.append(profile)
            slots.append(profiles.index(profile))
    result = {
        "schema": SCHEMA,
        "source": _binding(),
        "profiles": profiles,
        "slots": slots,
    }
    return result


def capture(*, run_batch, seed: int | None = None) -> dict:
    actions = coordinates()
    if seed is not None:
        Random(seed).shuffle(actions)
    return pack(actions, run_batch(actions))


class StockTable:
    def __init__(self, packet: dict, expected_pin: str):
        if type(packet) is not dict or packet.keys() != {
            "schema",
            "source",
            "slots",
            "profiles",
        }:
            raise ValueError("invalid stock table fields")
        if (
            handoff_tape.pin(packet) != expected_pin
            or packet["schema"] != SCHEMA
            or packet["source"] != _binding()
        ):
            raise ValueError("stock table pin or physical source mismatch")
        profiles = packet["profiles"]
        slots = packet["slots"]
        if type(profiles) is not list or not 1 <= len(profiles) <= SLOT_COUNT:
            raise ValueError("invalid stock profiles")
        if (
            type(slots) is not list
            or len(slots) != SLOT_COUNT
            or any(type(i) is not int or not 0 <= i < len(profiles) for i in slots)
            or set(slots) != set(range(len(profiles)))
        ):
            raise ValueError("invalid stock slots")
        for profile in profiles:
            if type(profile) is not list or len(profile) != WIDTH:
                raise ValueError("invalid stock profile length")
            for pair in profile:
                if (
                    type(pair) is not list
                    or len(pair) != 2
                    or any(type(n) is not int for n in pair)
                    or not 0 <= pair[0] <= pair[1] < 2**31
                ):
                    raise ValueError("invalid measured stock")
            if profile[-1][0] != 0:
                raise ValueError("deadline release already has stock at the deadline")
        self._profiles = tuple(tuple(tuple(pair) for pair in p) for p in profiles)
        self._slots = tuple(slots)

    def batch(self, actions: list[tuple[int, int, int]]) -> list[dict]:
        if type(actions) is not list or len(actions) > runtime.MAX_WORLDS:
            raise ValueError("invalid stock lookup batch")
        observations = []
        for action in actions:
            if (
                type(action) is not tuple
                or len(action) != 3
                or any(type(v) is not int for v in action)
            ):
                raise ValueError("expected (layout, lane, tick) integer tuple")
            layout, lane, tick = action
            if not (
                0 <= layout < len(supply.LAYOUTS)
                and -1 <= lane < len(supply.ITEMS)
                and 0 <= tick < WIDTH
            ) or (lane == -1 and tick != 0):
                raise ValueError("unregistered native request")
            early = [0] * len(supply.ITEMS)
            late = early.copy()
            if lane != -1:
                pos = layout * len(supply.ITEMS) + lane
                material = supply.ITEMS.index(supply.LAYOUTS[layout][lane])
                early[material], late[material] = self._profiles[self._slots[pos]][tick]
            observations.append(
                {
                    "deadline_tick": supply.DEADLINE_TICK,
                    "end_tick": supply.END_TICK,
                    "at_deadline": early,
                    "at_end": late,
                }
            )
        return observations
