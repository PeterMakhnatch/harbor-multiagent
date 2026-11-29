import json
from itertools import product
from random import Random

import pytest

from examples.seatlab.handoff_channel.__main__ import main
from examples.seatlab.handoff_channel.limits import MAX_WORK, Case, Panel
from examples.seatlab.handoff_channel.native import dispatch_study, supply_study
from examples.seatlab.handoff_channel.panel import SCHEMA, analyze


def test_same_bit_budget_can_preserve_all_revised_orders_or_none_of_the_gain():
    row = analyze(supply_study(True), (1, 2, 3))
    assert (row["worlds"], row["receiver_only"], row["both_views"]) == (36, 18, 36)
    assert (
        row["native_policy_scores_checked"]
        and row["communication_required_and_sufficient"]
    )
    assert row["fixed_channels"]["changed"]["best_score"] == 18
    actual = row["fixed_channels"]["which_alternative"]
    assert actual == {"symbols_used": 2, "best_score": 36, "conflict": None}
    collision = row["fixed_channels"]["changed"]["conflict"]
    assert collision["winning_actions"][0] != collision["winning_actions"][1]
    assert analyze(supply_study(False), (1, 2, 3))["best_by_symbols"] == {
        "1": 18,
        "2": 36,
        "3": 54,
    }


def test_dispatch_ceilings_hold_under_stock_reward_for_every_rank_and_availability_pair():
    row = analyze(dispatch_study(), (1, 2, 3, 4, 5, 6))
    assert (row["worlds"], row["receiver_views"], row["sender_views"]) == (144, 24, 6)
    assert row["best_by_symbols"] == {
        "1": 72,
        "2": 90,
        "3": 104,
        "4": 120,
        "5": 128,
        "6": 144,
    }
    assert row["native_policy_scores_checked"] and row["both_views"] == 144
    assert row["fixed_channels"]["bay_A_available"]["best_score"] == 90


def _brute(cases, nsend, nrecv, symbols):
    top = 0
    for enc in product(range(symbols), repeat=nsend):
        for dec in product(range(2), repeat=nrecv * symbols):
            top = max(
                top,
                sum(
                    c.weight * c.wins[dec[c.receiver[0] * symbols + enc[c.sender[0]]]]
                    for c in cases
                ),
            )
    return top


def test_bounded_partition_search_matches_exhaustive_independent_sender_and_receiver_policies():
    for seed in range(64):
        rng = Random(seed)
        rows = [
            Case(
                str(i),
                bytes([rng.randrange(3)]),
                bytes([rng.randrange(2)]),
                tuple(rng.choices((0, 1), k=2)),
                rng.randint(1, 4),
            )
            for i in range(9)
        ]
        panel = Panel(rows)
        for k in (1, 2):
            policy = panel.best(k)
            assert len(set(policy.send.values())) <= k
            assert policy.score == _brute(rows, 3, 2, k)
            assert (
                sum(
                    c.weight * c.wins[policy.choose(c.receiver, policy.send[c.sender])]
                    for c in rows
                )
                == policy.score
            )


def test_channel_cannot_distinguish_worlds_that_look_identical_to_the_sender():
    rows = (
        Case("first", b"shared", b"x", (1, 0)),
        Case("second", b"shared", b"x", (0, 1)),
    )
    p = Panel(rows)
    with pytest.raises(ValueError, match="identical sender"):
        p.fixed((0, 1))
    assert (p.world_optimal, p.joint().score, p.best(2).score) == (2, 1, 1)


def test_author_gate_separates_impossible_cooperation_and_no_cooperation_needed(
    tmp_path,
):
    path = tmp_path / "worlds.json"
    left = {
        "id": "first",
        "sender": "A",
        "receiver": "x",
        "weight": 1,
        "wins": [1, 0],
        "channels": {},
    }
    right = {**left, "id": "second", "sender": "B", "wins": [0, 1]}

    def run(other):
        path.write_text(
            json.dumps(
                {
                    "schema": SCHEMA,
                    "actions": ["left", "right"],
                    "worlds": [left, other],
                }
            )
        )
        return main(["--symbols", "1,2", "--require-communication", "file", str(path)])

    assert run(right) == 0
    assert run({**right, "sender": "A"}) == 1
    assert run({**right, "receiver": "y"}) == 1
    assert run({**right, "wins": [True, False]}) == 2


def test_oversized_connected_search_never_reports_an_approximate_optimum():
    rows = [
        Case(str(i), str(i).encode(), b"constant", (int(i % 2 == 0), int(i % 2 == 1)))
        for i in range(24)
    ]
    assert (2 ** (len(rows) - 1)) * len(rows) > MAX_WORK
    panel = Panel(rows)
    with pytest.raises(ValueError, match="work limit"):
        panel.best(2)
    assert panel.best(1).score == 12 and panel.joint().score == 24
