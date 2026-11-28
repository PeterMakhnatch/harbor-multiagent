from itertools import permutations
from typing import Any

ITEMS = ("copper", "lead", "graphite")
LAYOUTS = tuple(permutations(ITEMS))
CASE_COUNT = 54
DEADLINE_TICK = 180
END_TICK = 360
MAX_MESSAGE_LENGTH = 160
_NATIVE_FIELDS = {"deadline_tick", "end_tick", "at_deadline", "at_end"}


class NativeObservationError(ValueError):
    pass


def _bounded_int(value: Any, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _counts(value: Any) -> list[int]:
    if (
        type(value) is not list
        or len(value) != len(ITEMS)
        or not all(_bounded_int(count, 0, 2**31 - 1) for count in value)
    ):
        raise NativeObservationError("invalid native inventory counts")
    return value.copy()


class Round:
    def __init__(self, case: int):
        if not _bounded_int(case, 0, CASE_COUNT - 1):
            raise ValueError("case must be an integer from 0 to 53")
        self._initial = ITEMS[case // 18]
        self._latest = ITEMS[(case // 6) % 3]
        self._layout = case % 6
        self._message: str | None = None
        self._route: tuple[int, int] | None = None

    def view(self, role: str) -> dict[str, Any]:
        common = {"deadline_tick": DEADLINE_TICK, "initial": self._initial}
        if role == "orders":
            return {**common, "latest": self._latest}
        if role == "routes":
            return {
                **common,
                "lanes": list(LAYOUTS[self._layout]),
                "message": self._message,
            }
        raise ValueError("unknown role")

    def send(self, message: str) -> None:
        if self._route is not None:
            raise ValueError("route already committed")
        if self._message is not None:
            raise ValueError("message already sent")
        if (
            type(message) is not str
            or not 1 <= len(message) <= MAX_MESSAGE_LENGTH
            or not message.strip()
            or not message.isprintable()
        ):
            raise ValueError("message must be 1 to 160 printable characters")
        self._message = message

    def route(self, lane: int, release_tick: int) -> None:
        if self._route is not None:
            raise ValueError("route already committed")
        if not _bounded_int(lane, 0, len(ITEMS) - 1):
            raise ValueError("lane must be an integer from 0 to 2")
        if not _bounded_int(release_tick, 0, DEADLINE_TICK):
            raise ValueError("release tick must be an integer from 0 to 180")
        self._route = (lane, release_tick)

    def request(self) -> tuple[int, int, int]:
        lane, release_tick = self._route if self._route is not None else (-1, 0)
        return self._layout, lane, release_tick

    def outcome(self, observation: dict[str, Any]) -> dict[str, Any]:
        if type(observation) is not dict or observation.keys() != _NATIVE_FIELDS:
            raise NativeObservationError("missing or malformed native observation")
        if not _bounded_int(observation["deadline_tick"], DEADLINE_TICK, DEADLINE_TICK):
            raise NativeObservationError("incorrect native deadline tick")
        if not _bounded_int(observation["end_tick"], END_TICK, END_TICK):
            raise NativeObservationError("incorrect native end tick")
        at_deadline = _counts(observation["at_deadline"])
        at_end = _counts(observation["at_end"])
        if any(early > end for early, end in zip(at_deadline, at_end, strict=True)):
            raise NativeObservationError("native inventory decreased")

        layout, lane, release_tick = self.request()
        selected = ITEMS.index(LAYOUTS[layout][lane]) if lane != -1 else -1
        if any(count and index != selected for index, count in enumerate(at_end)):
            raise NativeObservationError("native inventory contradicts selected lane")
        if release_tick == DEADLINE_TICK and any(at_deadline):
            raise NativeObservationError("native inventory precedes possible delivery")

        target = ITEMS.index(self._latest)
        if at_deadline[target] and not any(
            count for index, count in enumerate(at_deadline) if index != target
        ):
            reward, reason = 1, "delivered"
        elif lane == -1:
            reward, reason = 0, "idle"
        elif any(count for index, count in enumerate(at_end) if index != target):
            reward, reason = 0, "wrong_material"
        elif at_end[target]:
            reward, reason = 0, "late_material"
        else:
            reward, reason = 0, "no_delivery"
        return {
            "deadline_tick": DEADLINE_TICK,
            "end_tick": END_TICK,
            "at_deadline": at_deadline,
            "at_end": at_end,
            "reward": reward,
            "status": "success" if reward else "failure",
            "reason": reason,
        }


def score_request(case: int, request: Any, inventory: dict[str, Any]) -> int:
    if (
        type(request) is not list
        or len(request) != 3
        or any(type(v) is not int for v in request)
    ):
        raise ValueError("expected three integers in the native request")
    round_ = Round(case)
    _, lane, tick = request
    if lane != -1:
        round_.route(lane, tick)
    if round_.request() != tuple(request):
        raise ValueError("native request does not match the case or route")
    return round_.outcome(inventory)["reward"]
