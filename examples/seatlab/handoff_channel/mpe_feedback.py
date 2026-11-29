import math
import struct
from dataclasses import dataclass
from fractions import Fraction

from . import mpe_panel

MODES = ("message", "reward", "neither")
CYCLES = 25
SEEDS = tuple(range(1000, 1032))
SCHEMA = "seatlab.mpe-actor-feedback/v1"
VIEW = struct.Struct("<11f")
AMOUNT = struct.Struct("<d")


@dataclass(frozen=True, slots=True)
class Frame:
    motion: tuple[float, ...]
    symbol: int | None
    previous_reward: float | None
    first_turn: bool

    def fields(self) -> dict[str, bool | float | list[float]]:
        out: dict[str, bool | float | list[float]] = {
            "motion_and_landmarks": list(self.motion),
            "first_turn": self.first_turn,
        }
        if self.symbol is not None:
            out["delivered_symbol"] = self.symbol
        if self.previous_reward is not None:
            out["previous_reward"] = self.previous_reward
        return out


def seat_frame(
    view: bytes, previous_reward: float, mode: str, *, first_turn: bool
) -> Frame:
    if mode not in MODES or len(view) != VIEW.size or type(first_turn) is not bool:
        raise ValueError("invalid listener interface")
    numbers = VIEW.unpack(view)
    if (
        not all(math.isfinite(x) for x in numbers)
        or not math.isfinite(previous_reward)
        or previous_reward > 0
    ):
        raise ValueError("invalid native transition")
    symbol = None
    if mode == "message" and not first_turn:
        try:
            symbol = mpe_panel.SIGNALS.index(view[32:])
        except ValueError as exc:
            raise ValueError("no legal speaker symbol on an informed turn") from exc
    return Frame(
        numbers[:8],
        symbol,
        previous_reward if mode == "reward" and not first_turn else None,
        first_turn,
    )


def speaker_action(view: bytes, mode: str) -> int:
    if mode not in MODES:
        raise ValueError("invalid speaker interface")
    color = mpe_panel.COLORS.index(view.hex())
    return color if mode == "message" else 0


def target(f: Frame) -> int | None:
    if f.symbol is not None:
        return f.symbol
    if f.previous_reward is None:
        return None
    r = f.previous_reward
    distances = [f.motion[i] ** 2 + f.motion[i + 1] ** 2 for i in (2, 4, 6)]
    return min(range(3), key=lambda i: abs(distances[i] + r))


def move(f: Frame) -> int:
    if f.first_turn:
        return 0
    g = target(f)
    if g is None:
        dx = sum(f.motion[2::2]) / 3
        dy = sum(f.motion[3::2]) / 3
    else:
        dx, dy = f.motion[2 + 2 * g : 4 + 2 * g]
    vx, vy = f.motion[:2]
    x, y = dx - 0.30 * vx, dy - 0.30 * vy
    return max(
        range(5),
        key=lambda i: (
            -((x - mpe_panel.OFFSETS[i][0]) ** 2 + (y - mpe_panel.OFFSETS[i][1]) ** 2)
        ),
    )


def blind_distance_bound(view: bytes) -> float:
    if len(view) != VIEW.size:
        raise ValueError("wrong native observation length")
    offsets = VIEW.unpack(view)[2:8]
    if not all(abs(x) <= 2 for x in offsets):
        raise ValueError("initial layout is outside the stock map")
    points = [(Fraction(offsets[i]), Fraction(offsets[i + 1])) for i in (0, 2, 4)]
    pair_error = Fraction(1, 2**22)
    squared = sum(
        max(abs(points[i][axis] - points[j][axis]) - pair_error, 0) ** 2
        for i, j in ((0, 1), (0, 2), (1, 2))
        for axis in (0, 1)
    )
    return max(0.0, math.nextafter(float(squared / 9), 0.0))
