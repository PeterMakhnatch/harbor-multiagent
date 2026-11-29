from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from hashlib import sha256

MAX_ROWS = 1024
MAX_ACTIONS = 16
MAX_SYMBOLS = 16
MAX_PACKET = 8192
MAX_WORK = 8_000_000


@dataclass(frozen=True, slots=True)
class Case:
    label: str
    sender: bytes
    receiver: bytes
    wins: tuple[int, ...]
    weight: int = 1


@dataclass(frozen=True, slots=True)
class Policy:
    score: int
    send: dict[bytes, int]
    act: dict[tuple[bytes, int], int]

    def choose(self, receiver: bytes, symbol: int) -> int:
        return self.act[receiver, symbol]


class Panel:
    def __init__(self, cases: Sequence[Case]):
        if not 1 <= len(cases) <= MAX_ROWS:
            raise ValueError("invalid number of worlds")
        width = len(cases[0].wins)
        if not 1 <= width <= MAX_ACTIONS:
            raise ValueError("invalid number of actions")
        self.cases = tuple(cases)
        self.senders: dict[bytes, list[Case]] = defaultdict(list)
        self.receivers: dict[bytes, list[Case]] = defaultdict(list)
        seen: set[str] = set()
        for c in self.cases:
            if (
                type(c.label) is not str
                or not 1 <= len(c.label) <= 128
                or c.label in seen
            ):
                raise ValueError("invalid or duplicate world label")
            if any(
                type(v) is not bytes or len(v) > MAX_PACKET
                for v in (c.sender, c.receiver)
            ):
                raise ValueError("invalid observation bytes")
            if type(c.weight) is not int or not 1 <= c.weight <= 1_000_000:
                raise ValueError("invalid world weight")
            if len(c.wins) != width or any(
                type(v) is not int or v not in (0, 1) for v in c.wins
            ):
                raise ValueError("invalid binary action outcomes")
            seen.add(c.label)
            self.senders[c.sender].append(c)
            self.receivers[c.receiver].append(c)
        self.width = width
        self.weight = sum(c.weight for c in cases)
        self.world_optimal = sum(c.weight * max(c.wins) for c in cases)

    def components(self) -> Iterator[tuple[list[bytes], list[Case]]]:
        seen_s: set[bytes] = set()
        seen_r: set[bytes] = set()
        for origin in sorted(self.senders):
            if origin in seen_s:
                continue
            stack, senders, rows = [origin], [], []
            seen_s.add(origin)
            while stack:
                sender = stack.pop()
                senders.append(sender)
                for c in self.senders[sender]:
                    rows.append(c)
                    if c.receiver in seen_r:
                        continue
                    seen_r.add(c.receiver)
                    for other in self.receivers[c.receiver]:
                        if other.sender not in seen_s:
                            seen_s.add(other.sender)
                            stack.append(other.sender)
            yield sorted(senders), rows

    def fixed(self, symbols: Sequence[int]) -> Policy:
        if len(symbols) != len(self.cases):
            raise ValueError("missing or extra transmitted symbols")
        encoder: dict[bytes, int] = {}
        for c, m in zip(self.cases, symbols, strict=True):
            if type(m) is not int or not 0 <= m < MAX_SYMBOLS:
                raise ValueError("invalid transmitted symbol")
            if encoder.setdefault(c.sender, m) != m:
                raise ValueError("channel distinguishes identical sender observations")
        return _response(self.cases, encoder, self.width)

    def joint(self) -> Policy:
        return _response(
            self.cases, {s: i for i, s in enumerate(sorted(self.senders))}, self.width
        )

    def best(self, symbols: int) -> Policy:
        if type(symbols) is not int or not 1 <= symbols <= MAX_SYMBOLS:
            raise ValueError("invalid channel alphabet size")
        encoder: dict[bytes, int] = {}
        work = 0
        for senders, rows in self.components():
            n = len(senders)
            if symbols == 1 or n <= symbols:
                encoder.update(
                    (s, 0 if symbols == 1 else i) for i, s in enumerate(senders)
                )
                continue
            count = _partition_count(n, symbols)
            work += count * len(rows) * self.width
            if work > MAX_WORK:
                raise ValueError(
                    "exact channel search exceeds its work limit; reduce the connected panel"
                )
            score, winner = -1, ()
            for code in _partitions(n, symbols):
                rule = dict(zip(senders, code, strict=True))
                result = _response(rows, rule, self.width)
                if result.score > score:
                    score, winner = result.score, code
            encoder.update(zip(senders, winner, strict=True))
        return _response(self.cases, encoder, self.width)

    def conflict(self, policy: Policy) -> dict[str, object] | None:
        if policy.score == self.world_optimal:
            return None
        previous: dict[tuple[bytes, int], dict[int, Case]] = defaultdict(dict)
        for c in self.cases:
            key = c.receiver, policy.send[c.sender]
            mask = sum(v << i for i, v in enumerate(c.wins))
            if not mask or mask in previous[key]:
                continue
            for other, a in previous[key].items():
                if mask & other:
                    continue
                return {
                    "worlds": [a.label, c.label],
                    "receiver_sha256": sha256(c.receiver).hexdigest(),
                    "symbol": key[1],
                    "winning_actions": [
                        [i for i, v in enumerate(row.wins) if v] for row in (a, c)
                    ],
                }
            previous[key][mask] = c
        return None


def _response(rows: Sequence[Case], encoder: dict[bytes, int], width: int) -> Policy:
    totals: dict[tuple[bytes, int], list[int]] = {}
    for c in rows:
        key = c.receiver, encoder[c.sender]
        values = totals.get(key)
        if values is None:
            values = [0] * width
            totals[key] = values
        for i, v in enumerate(c.wins):
            values[i] += v * c.weight
    act = {
        key: max(range(width), key=values.__getitem__) for key, values in totals.items()
    }
    return Policy(sum(values[act[key]] for key, values in totals.items()), encoder, act)


def _partition_count(n: int, k: int) -> int:
    counts = [0, 1] + [0] * (k - 1)
    for _ in range(1, n):
        for j in range(k, 0, -1):
            counts[j] = j * counts[j] + counts[j - 1]
        if sum(counts) > MAX_WORK:
            return MAX_WORK + 1
    return sum(counts)


def _partitions(n: int, k: int) -> Iterator[tuple[int, ...]]:
    digits = [0] * n
    while True:
        yield tuple(digits)
        for i in range(n - 1, 0, -1):
            if digits[i] < min(k - 1, 1 + max(digits[:i])):
                digits[i] += 1
                digits[i + 1 :] = [0] * (n - i - 1)
                break
        else:
            return
