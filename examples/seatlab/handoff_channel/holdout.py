from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from .limits import (
    MAX_SYMBOLS,
    MAX_WORK,
    Case,
    Panel,
    Policy,
    _partition_count,
    _partitions,
)


@dataclass(slots=True)
class Fit:
    train: int
    low: Policy
    high: Policy


@dataclass(slots=True)
class _Outcome:
    train: int
    low: int
    high: int
    low_act: dict[tuple[bytes, int], int]
    high_act: dict[tuple[bytes, int], int]


def _fit(
    rows: Sequence[Case],
    training: frozenset[str],
    encoder: dict[bytes, int],
    width: int,
    keep: bool,
) -> _Outcome:
    totals: dict[tuple[bytes, int], tuple[list[int], list[int]]] = {}
    for c in rows:
        key = c.receiver, encoder[c.sender]
        cell = totals.get(key)
        if cell is None:
            cell = ([0] * width, [0] * width)
            totals[key] = cell
        values = cell[0 if c.label in training else 1]
        for i, v in enumerate(c.wins):
            values[i] += c.weight * v
    out = _Outcome(0, 0, 0, {}, {})
    for key, (train, test) in totals.items():
        best = max(train)
        lo = hi = train.index(best)
        for i in range(lo + 1, width):
            if train[i] != best:
                continue
            if test[i] < test[lo]:
                lo = i
            if test[i] > test[hi]:
                hi = i
        out.train += best
        out.low += test[lo]
        out.high += test[hi]
        if keep:
            out.low_act[key] = lo
            out.high_act[key] = hi
    return out


def _choices(n: int, k: int) -> Iterator[tuple[int, ...]]:
    if k == 1:
        yield (0,) * n
    elif k == n:
        yield tuple(range(n))
    else:
        yield from _partitions(n, k)


def _component(
    senders: list[bytes], rows: list[Case], training: frozenset[str], width: int, k: int
) -> Fit:
    best_train, least, most = -1, 0, 0
    low_code: tuple[int, ...] = ()
    high_code: tuple[int, ...] = ()
    for code in _choices(len(senders), k):
        encoder = dict(zip(senders, code, strict=True))
        fit = _fit(rows, training, encoder, width, False)
        if fit.train > best_train:
            best_train, least, most = fit.train, fit.low, fit.high
            low_code = high_code = code
        elif fit.train == best_train:
            if fit.low < least:
                least, low_code = fit.low, code
            if fit.high > most:
                most, high_code = fit.high, code
    left = dict(zip(senders, low_code, strict=True))
    right = dict(zip(senders, high_code, strict=True))
    low = _fit(rows, training, left, width, True)
    high = low if left == right else _fit(rows, training, right, width, True)
    return Fit(
        best_train,
        Policy(best_train + least, left, low.low_act),
        Policy(best_train + most, right, high.high_act),
    )


def bounds(panel: Panel, training: frozenset[str], k: int) -> Fit:
    labels = {c.label for c in panel.cases}
    if not training or not training < labels:
        raise ValueError("training must be a nonempty strict subset of panel worlds")
    if type(k) is not int or not 1 <= k <= MAX_SYMBOLS:
        raise ValueError("invalid channel alphabet size")
    low_send: dict[bytes, int] = {}
    high_send: dict[bytes, int] = {}
    low_act: dict[tuple[bytes, int], int] = {}
    high_act: dict[tuple[bytes, int], int] = {}
    trained = least = most = work = 0
    for senders, rows in panel.components():
        size = min(len(senders), k)
        choices = (
            1 if size in (1, len(senders)) else _partition_count(len(senders), size)
        )
        work += choices * len(rows) * panel.width
        if work > MAX_WORK:
            raise ValueError(
                "exact split search exceeds its work limit; reduce the connected panel"
            )
        part = _component(senders, rows, training, panel.width, size)
        trained += part.train
        least += part.low.score
        most += part.high.score
        low_send.update(part.low.send)
        high_send.update(part.high.send)
        low_act.update(part.low.act)
        high_act.update(part.high.act)
    return Fit(
        trained, Policy(least, low_send, low_act), Policy(most, high_send, high_act)
    )
