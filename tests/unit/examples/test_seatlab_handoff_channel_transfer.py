import json
from itertools import product
from random import Random

import pytest

from examples.seatlab.handoff_channel import splits
from examples.seatlab.handoff_channel.__main__ import main
from examples.seatlab.handoff_channel.holdout import bounds
from examples.seatlab.handoff_channel.limits import Case, Panel
from examples.seatlab.handoff_channel.native import dispatch_study, supply_study
from examples.seatlab.handoff_channel.panel import SCHEMA, Study


def _literal(cases, training, k):
    scores = set()
    for enc in product(range(k), repeat=3):
        for dec in product(range(2), repeat=2 * k):
            a = b = 0
            for c in cases:
                score = c.weight * c.wins[dec[c.receiver[0] * k + enc[c.sender[0]]]]
                if c.label in training:
                    a += score
                else:
                    b += score
            scores.add((a, b))
    top = max(i for i, _ in scores)
    test = [j for i, j in scores if i == top]
    return top, min(test), max(test)


def test_all_training_optima_match_literal_joint_policies_including_unseen_observations():
    for seed in range(64):
        rng = Random(seed)
        cases = [
            Case(
                str(i),
                bytes([rng.randrange(3)]),
                bytes([rng.randrange(2)]),
                tuple(rng.choices([0, 1], k=2)),
                rng.randint(1, 4),
            )
            for i in range(8)
        ]
        training = frozenset(c.label for c in cases[::2])
        panel = Panel(cases)
        study = Study(panel, ("a", "b"), {})
        for k in (1, 2, 3):
            fit = bounds(panel, training, k)
            assert (
                fit.train,
                fit.low.score - fit.train,
                fit.high.score - fit.train,
            ) == _literal(cases, training, k)
            for witness in (fit.low, fit.high):
                study.check(witness)
                assert len(set(witness.send.values())) <= k


def test_a_perfect_no_message_policy_can_fail_every_new_world_without_a_change_in_role_frequencies():
    for task, study, half in (
        ("dispatch", dispatch_study(), 72),
        ("supply", supply_study(True), 18),
    ):
        out = splits.diagnose(study, splits.native(study, task, "shortcut"), (1, 2))
        assert out["train"]["receiver_only"] == half
        assert out["by_symbols"]["1"]["holdout_at_best_train"] == [0, 0]
        assert not out["both_halves_require_communication"]
        for role in ("sender", "receiver"):
            assert out["overlap"][role]["same_weight_distribution"]
        assert out["overlap"]["pair"]["shared_views"] == 0
        assert out["native_witness_rewards_checked"]
        if task == "supply":
            assert out["by_symbols"]["2"]["holdout_at_best_train"] == [0, half]


def test_balanced_train_and_holdout_both_need_a_teammate_on_stock_worlds():
    for task, study, half in (
        ("dispatch", dispatch_study(), 72),
        ("supply", supply_study(True), 18),
    ):
        k = 6 if task == "dispatch" else 2
        out = splits.diagnose(study, splits.native(study, task, "balanced"), (1, k))
        assert out["both_halves_require_communication"]
        assert (
            out["train"]["receiver_only"]
            == out["holdout"]["receiver_only"]
            == half // 2
        )
        assert out["train"]["both_views"] == out["holdout"]["both_views"] == half
        assert out["native_witness_rewards_checked"]
        assert (
            out["by_symbols"][str(k)]["best_train"]
            == out["by_symbols"][str(k)]["best_holdout_if_refit"]
            == half
        )
        assert out["overlap"]["receiver"]["same_weight_distribution"] == (
            task == "dispatch"
        )


def test_seen_local_views_do_not_determine_actions_on_unseen_pairs_even_with_a_full_alphabet():
    cases = [
        Case("first", b"a", b"x", (1, 0)),
        Case("second", b"b", b"y", (0, 1)),
        Case("third", b"b", b"x", (1, 0)),
        Case("fourth", b"a", b"y", (0, 1)),
    ]
    fit = bounds(Panel(cases), frozenset({"first", "second"}), 2)
    assert (fit.train, fit.low.score - fit.train, fit.high.score - fit.train) == (
        2,
        0,
        2,
    )


def test_split_cli_rejects_partial_overlapping_and_duplicate_assignments(
    tmp_path, capsys
):
    panel_path, split_path = tmp_path / "worlds.json", tmp_path / "split.json"
    worlds = [
        {
            "id": f"w{i}",
            "sender": i % 2,
            "receiver": 0,
            "wins": [int(i % 2 == 0), i % 2],
            "weight": 1,
            "channels": {},
        }
        for i in range(4)
    ]
    panel_path.write_text(
        json.dumps({"schema": SCHEMA, "actions": ["left", "right"], "worlds": worlds})
    )

    def run(a, b):
        split_path.write_text(
            json.dumps({"schema": splits.SCHEMA, "train": a, "holdout": b})
        )
        return main(
            [
                "--split-file",
                str(split_path),
                "--symbols",
                "1,2",
                "--require-communication",
                "file",
                str(panel_path),
            ]
        )

    assert run(["w0", "w1"], ["w2", "w3"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["by_symbols"]["2"]["holdout_at_best_train"] == [2, 2]
    assert report["overlap"]["pair"]["shared_views"] == 2
    assert run(["w0", "w2"], ["w1", "w3"]) == 1
    for a, b in [
        (["w0"], ["w1", "w2"]),
        (["w0", "w1"], ["w1", "w2", "w3"]),
        (["w0", "w0", "w1"], ["w2", "w3"]),
        (["missing", "w1"], ["w2", "w3"]),
        ([], ["w0", "w1", "w2", "w3"]),
    ]:
        assert run(a, b) == 2


def test_holdout_only_components_and_hidden_native_score_cancellation():
    study = Study(
        Panel([Case("train", b"a", b"x", (1, 0)), Case("holdout", b"b", b"y", (0, 1))]),
        ("left", "right"),
        {},
        lambda _: (0, 1),
    )
    fit = bounds(study.panel, frozenset({"train"}), 1)
    assert (fit.train, fit.low.score, fit.high.score) == (1, 1, 2)
    with pytest.raises(ValueError, match="native world reward"):
        study.check(fit.low)


def test_oversized_exact_transfer_never_reports_an_approximation():
    rows = [
        Case(str(i), str(i).encode(), b"constant", (i % 2, 1 - i % 2))
        for i in range(22)
    ]
    with pytest.raises(ValueError, match="work limit"):
        bounds(Panel(rows), frozenset({"0"}), 2)
