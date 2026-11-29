from dataclasses import dataclass
from itertools import combinations, permutations
from math import comb

from ... import native_evidence as e
from . import native, pack

BAYS = "ABCD"
CHANNELS = (*("".join(p) for p in permutations(BAYS)), "drop")
MODES = ("detect", "diagnose")
MAX_COMBINATIONS = 2_000_000


@dataclass(frozen=True, slots=True)
class Order:
    key: str
    reports: tuple[str, str]
    actions: tuple[str, ...]
    rewards: tuple[int, ...]


def _order(world: e.Record) -> Order:
    seed = world["seed"]
    _, src, rx = native._dispatch_world(seed)
    r1, r2 = src["cases"][0]["reports"]
    reports = ("".join(r1["available"]), "".join(r2["available"]))
    row = rx["cases"][0]
    weights, message = row["utilities"], row["messages"][0]["available"]
    winners = {b: native._native_bay(native._dispatch_world(seed)[0], b) for b in BAYS}
    actions = []
    for channel in CHANNELS:
        options = (
            BAYS if channel == "drop" else (channel[BAYS.index(b)] for b in message)
        )
        actions.append(max(options, key=weights.__getitem__))
    rewards = tuple(winners[a] for a in actions)
    if rewards[0] != 1 or sum(winners.values()) != 1:
        raise ValueError(
            "the unmodified receiver must select the unique optimal shipment"
        )
    return Order(world["key"], reports, tuple(actions), rewards)


def orders(manifest: e.Record, side: str) -> tuple[Order, ...]:
    if manifest["split"] != "balanced" or side not in pack.SIDES:
        raise ValueError("the preflight is defined on the balanced Dispatch pack")
    rows = sorted(
        (r for r in manifest["worlds"] if r["side"] == side), key=lambda r: r["key"]
    )
    if len(rows) != 72 or len({r["key"] for r in rows}) != len(rows):
        raise ValueError("expected 72 distinct shipments on each side")
    return tuple(_order(r) for r in rows)


@dataclass(frozen=True, slots=True)
class Panel:
    mode: str
    selected: tuple[Order, ...]
    comparisons: int
    max_separated_if_smaller: tuple[int, ...]

    def match(self, choices: dict[str, str]) -> tuple[str, ...]:
        if set(choices) != {order.key for order in self.selected} or any(
            v not in tuple(BAYS) for v in choices.values()
        ):
            raise ValueError("need one accepted bay per selected order")
        return tuple(
            channel
            for i, channel in enumerate(CHANNELS)
            if all(choices[order.key] == order.actions[i] for order in self.selected)
        )

    def report(self) -> e.Record:
        return {
            "mode": self.mode,
            "minimum_orders": len(self.selected),
            "selected": [o.key for o in self.selected],
            "distinctions_required": self.comparisons,
            "max_distinctions_by_smaller_panel_size": list(
                self.max_separated_if_smaller
            ),
        }


def select(training: tuple[Order, ...], mode: str) -> Panel:
    if mode not in MODES or len(training) != 72 or len({o.key for o in training}) != 72:
        raise ValueError(
            "expected one complete training partition and a preflight mode"
        )
    pairs = (
        tuple((0, i) for i in range(1, len(CHANNELS)))
        if mode == "detect"
        else tuple(combinations(range(len(CHANNELS)), 2))
    )
    representative: dict[int, Order] = {}
    for order in sorted(training, key=lambda o: o.key):
        outcomes = order.rewards if mode == "detect" else order.actions
        mask = sum(
            1 << b for b, (i, j) in enumerate(pairs) if outcomes[i] != outcomes[j]
        )
        if mask:
            representative.setdefault(mask, order)
    masks = tuple(representative)
    target = (1 << len(pairs)) - 1
    budget = MAX_COMBINATIONS
    ceiling = [0]
    for size in range(1, len(masks) + 1):
        budget -= comb(len(masks), size)
        if budget < 0:
            raise ValueError(
                "exact preflight search exceeded its limit; no minimum certified"
            )
        best = 0
        for candidate in combinations(masks, size):
            union = 0
            for mask in candidate:
                union |= mask
            if union == target:
                chosen = tuple(representative[x] for x in candidate)
                return Panel(mode, chosen, len(pairs), tuple(ceiling))
            best = max(best, union.bit_count())
        ceiling.append(best)
    raise ValueError(
        "some declared channels are indistinguishable on the training split"
    )


def qualify(manifest: e.Record) -> e.Record:
    train = orders(manifest, "train")
    panels = [select(train, mode) for mode in MODES]
    held = orders(manifest, "holdout")
    evaluation = {}
    for label, rows in (("train", train), ("holdout", held)):
        signatures = {tuple(o.actions[i] for o in rows) for i in range(len(CHANNELS))}
        evaluation[label] = {
            "orders": len(rows),
            "distinct_action_signatures": len(signatures),
            "stock_losses_by_channel": {
                name: sum(1 - o.rewards[i] for o in rows)
                for i, name in enumerate(CHANNELS)
            },
        }
    return {
        "schema": "seatlab.dispatch-preflight/v1",
        "channel_names": list(CHANNELS),
        "panels": [p.report() for p in panels],
        "evaluation": evaluation,
    }
