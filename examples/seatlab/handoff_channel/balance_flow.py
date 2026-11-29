from collections import Counter
from heapq import heappop, heappush

from .limits import MAX_ROWS, Case, Panel

UNREACHED = 1 << 60


class _Network:
    def __init__(self, nodes: int):
        if nodes < 2:
            raise ValueError("network needs at least two nodes")
        self.nodes = nodes
        self.head: list[list[int]] = [[] for _ in range(nodes)]
        self.to: list[int] = []
        self.cap: list[int] = []
        self.cost: list[int] = []
        self.excess: list[int] = [0] * nodes

    def arc(self, u: int, v: int, low: int, high: int, cost: int) -> int:
        if not (0 <= low <= high and 0 <= u < self.nodes and 0 <= v < self.nodes):
            raise ValueError("invalid arc")
        if cost < 0:
            raise ValueError("initial residual arcs must have nonnegative cost")
        self.excess[v] += low
        self.excess[u] -= low
        return self._residual(u, v, high - low, cost)

    def _residual(self, u: int, v: int, cap: int, cost: int) -> int:
        index = len(self.to)
        self.head[u].append(index)
        self.to.append(v)
        self.cap.append(cap)
        self.cost.append(cost)
        self.head[v].append(index + 1)
        self.to.append(u)
        self.cap.append(0)
        self.cost.append(-cost)
        return index

    def flow(self, index: int) -> int:
        return self.cap[index ^ 1]

    def circulate(self) -> None:
        source, sink = self.nodes, self.nodes + 1
        self.nodes += 2
        self.head += [[], []]
        demand = 0
        for node in range(source):
            amount = self.excess[node]
            if amount > 0:
                self._residual(source, node, amount, 0)
                demand += amount
            elif amount < 0:
                self._residual(node, sink, -amount, 0)
        potential = [0] * self.nodes
        sent = 0
        for _ in range(demand):
            previous = self._shortest(source, potential)
            if previous[sink] < 0:
                break
            sent += self._augment(source, sink, previous)
            if sent == demand:
                break
        if sent != demand:
            raise RuntimeError(
                "no balanced split exists, which contradicts the half-integral witness"
            )

    def _shortest(self, source: int, potential: list[int]) -> list[int]:
        dist = [UNREACHED] * self.nodes
        previous = [-1] * self.nodes
        dist[source] = 0
        heap = [(0, source)]
        for _ in range(len(self.to) + 2):
            if not heap:
                break
            d, u = heappop(heap)
            if d != dist[u]:
                continue
            for e in self.head[u]:
                if self.cap[e] == 0:
                    continue
                v = self.to[e]
                reduced = self.cost[e] + potential[u] - potential[v]
                if reduced < 0:
                    raise RuntimeError("negative reduced cost")
                if d + reduced < dist[v]:
                    dist[v] = d + reduced
                    previous[v] = e
                    heappush(heap, (dist[v], v))
        else:
            raise RuntimeError("shortest path search did not terminate")
        for node in range(self.nodes):
            if dist[node] < UNREACHED:
                potential[node] += dist[node]
        return previous

    def _augment(self, source: int, sink: int, previous: list[int]) -> int:
        path: list[int] = []
        node = sink
        for _ in range(self.nodes):
            if node == source:
                break
            edge = previous[node]
            path.append(edge)
            node = self.to[edge ^ 1]
        else:
            raise RuntimeError("augmenting path is cyclic")
        amount = min(self.cap[edge] for edge in path)
        if amount < 1:
            raise RuntimeError("empty augmenting path")
        for edge in path:
            self.cap[edge] -= amount
            self.cap[edge ^ 1] += amount
        return amount


def _checked(panel: Panel, before: frozenset[str]) -> tuple[Case, ...]:
    cases = panel.cases
    total = len(cases)
    if total % 2 or not 2 <= total <= MAX_ROWS:
        raise ValueError(
            f"balanced repair needs an even number of worlds from 2 to {MAX_ROWS}"
        )
    if any(c.weight != 1 for c in cases):
        raise ValueError("balanced repair does not support weighted worlds")
    if len({(c.sender, c.receiver) for c in cases}) != total:
        raise ValueError("balanced repair needs unique sender and receiver pairs")
    if type(before) is not frozenset:
        raise ValueError("original train must be a frozenset")
    labels = {c.label for c in cases}
    if not before or not before <= labels:
        raise ValueError("original train is empty or names unknown worlds")
    if before == labels:
        raise ValueError("original train contains every world")
    return tuple(sorted(cases, key=lambda c: c.label))


def _bounds(total: int) -> tuple[int, int]:
    return total // 2, (total + 1) // 2


def repair(panel: Panel, before: frozenset[str]) -> frozenset[str]:
    cases = _checked(panel, before)
    senders = sorted({c.sender for c in cases})
    strata = sorted({(c.receiver, c.wins) for c in cases})
    receivers = sorted({c.receiver for c in cases})
    sender_total = Counter(c.sender for c in cases)
    stratum_total = Counter((c.receiver, c.wins) for c in cases)
    receiver_total = Counter(c.receiver for c in cases)

    source, sink = 0, 1
    sender_node = {s: 2 + i for i, s in enumerate(senders)}
    base = 2 + len(senders)
    stratum_node = {k: base + i for i, k in enumerate(strata)}
    base += len(strata)
    receiver_node = {r: base + i for i, r in enumerate(receivers)}
    network = _Network(base + len(receivers))

    for s in senders:
        low, high = _bounds(sender_total[s])
        network.arc(source, sender_node[s], low, high, 0)
    world_arc = [
        network.arc(
            sender_node[c.sender],
            stratum_node[c.receiver, c.wins],
            0,
            1,
            0 if c.label in before else 1,
        )
        for c in cases
    ]
    for key in strata:
        low, high = _bounds(stratum_total[key])
        network.arc(stratum_node[key], receiver_node[key[0]], low, high, 0)
    for r in receivers:
        low, high = _bounds(receiver_total[r])
        network.arc(receiver_node[r], sink, low, high, 0)
    network.arc(sink, source, len(cases) // 2, len(cases) // 2, 0)

    network.circulate()
    chosen = frozenset(
        c.label for c, edge in zip(cases, world_arc, strict=True) if network.flow(edge)
    )
    _verify(cases, chosen)
    return chosen


def _verify(cases: tuple[Case, ...], chosen: frozenset[str]) -> None:
    if len(chosen) != len(cases) // 2:
        raise RuntimeError("repair has the wrong train size")
    for values in (
        [c.sender for c in cases],
        [c.receiver for c in cases],
        [(c.receiver, c.wins) for c in cases],
    ):
        totals = Counter(values)
        picked = Counter(
            v for c, v in zip(cases, values, strict=True) if c.label in chosen
        )
        if any(
            not total // 2 <= picked[name] <= (total + 1) // 2
            for name, total in totals.items()
        ):
            raise RuntimeError("repair violates a balance bound")
