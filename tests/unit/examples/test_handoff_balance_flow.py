import random
from itertools import combinations

import pytest

from examples.seatlab.handoff_channel.balance_flow import repair
from examples.seatlab.handoff_channel.limits import Case, Panel

SEEDS = range(150)
MAX_WORLDS = 12


def _random_cases(rng: random.Random) -> list[Case]:
    n = 2 * rng.randint(1, MAX_WORLDS // 2)
    width = rng.randint(1, 4)
    senders = rng.randint(1, n)
    receivers = rng.randint((n + senders - 1) // senders, n)
    pairs = rng.sample([(s, r) for s in range(senders) for r in range(receivers)], n)
    bias = rng.choice((0.25, 0.5, 0.75))
    cases = []
    for i, (s, r) in enumerate(pairs):
        wins = tuple(int(rng.random() < bias) for _ in range(width))
        cases.append(Case(f"w{i}", b"s%d" % s, b"r%d" % r, wins))
    return cases


def _groups(cases: list[Case]) -> list[list[str]]:
    keyed: dict[tuple[str, bytes] | tuple[str, bytes, tuple[int, ...]], list[str]] = {}
    for c in cases:
        for key in (("s", c.sender), ("r", c.receiver), ("v", c.receiver, c.wins)):
            keyed.setdefault(key, []).append(c.label)
    return list(keyed.values())


def _is_valid(cases: list[Case], train: frozenset[str]) -> bool:
    if 2 * len(train) != len(cases):
        return False
    return all(
        len(group) // 2 <= len(train & set(group)) <= (len(group) + 1) // 2
        for group in _groups(cases)
    )


def _all_valid(cases: list[Case]) -> list[frozenset[str]]:
    labels = [c.label for c in cases]
    return [
        frozenset(chosen)
        for chosen in combinations(labels, len(labels) // 2)
        if _is_valid(cases, frozenset(chosen))
    ]


def _befores(
    rng: random.Random, cases: list[Case], valid: list[frozenset[str]]
) -> list[frozenset[str]]:
    labels = [c.label for c in cases]
    n = len(labels)
    result = [frozenset(rng.sample(labels, rng.randint(1, n - 1))) for _ in range(4)]
    result.append(frozenset(labels[:1]))
    result.append(frozenset(labels[:-1]))
    picked = rng.choice(valid)
    result.append(picked)
    result.append(frozenset(labels) - picked)
    return result


def _cost(before: frozenset[str], after: frozenset[str]) -> int:
    return len(before ^ after)


@pytest.mark.parametrize("seed", SEEDS)
def test_repair_matches_exhaustive_minimum(seed: int):
    rng = random.Random(seed)
    cases = _random_cases(rng)
    panel = Panel(cases)
    valid = _all_valid(cases)
    assert valid
    shuffled = list(cases)
    rng.shuffle(shuffled)
    for before in _befores(rng, cases, valid):
        after = repair(panel, before)
        assert after in valid
        assert _cost(before, after) == min(
            _cost(before, candidate) for candidate in valid
        )
        assert repair(Panel(shuffled), before) == after
        assert repair(panel, after) == after


def _square_cases() -> list[Case]:
    return [
        Case("a", b"s1", b"r1", (1, 0)),
        Case("b", b"s1", b"r2", (0, 1)),
        Case("c", b"s2", b"r1", (1, 1)),
        Case("d", b"s2", b"r2", (0, 0)),
    ]


def test_square_valid_trains_are_exactly_the_two_diagonals():
    assert set(_all_valid(_square_cases())) == {
        frozenset("ad"),
        frozenset("bc"),
    }


def test_local_fix_of_one_over_full_sender_is_not_minimal():
    panel = Panel(_square_cases())
    before = frozenset("ab")
    after = repair(panel, before)
    assert after in (frozenset("ad"), frozenset("bc"))
    assert after != frozenset("ac")
    assert _cost(before, after) == 2


def test_unbalanced_originals_move_to_nearest_diagonal():
    panel = Panel(_square_cases())
    assert repair(panel, frozenset("a")) == frozenset("ad")
    assert repair(panel, frozenset("abc")) == frozenset("bc")


def _expect_rejected(cases: list[Case], before: frozenset[str]):
    with pytest.raises(ValueError):
        repair(Panel(cases), before)


def test_rejects_weighted_worlds():
    cases = _square_cases()
    cases[2] = Case("c", b"s2", b"r1", (1, 1), weight=2)
    _expect_rejected(cases, frozenset("ad"))


def test_rejects_odd_world_count():
    cases = _square_cases()[:3]
    _expect_rejected(cases, frozenset("a"))


def test_rejects_duplicate_sender_receiver_pair():
    cases = _square_cases()
    cases[3] = Case("d", b"s1", b"r1", (0, 0))
    _expect_rejected(cases, frozenset("ad"))


def test_rejects_empty_full_and_unknown_original_train():
    cases = _square_cases()
    _expect_rejected(cases, frozenset())
    _expect_rejected(cases, frozenset("abcd"))
    _expect_rejected(cases, frozenset({"a", "zzz"}))
