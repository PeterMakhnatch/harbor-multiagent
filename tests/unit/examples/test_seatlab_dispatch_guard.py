import json
from copy import deepcopy

import pytest

from examples.seatlab import dispatch_peer_case as native
from examples.seatlab.dispatch_guard import action, audit, packets
from examples.seatlab.dispatch_guard.__main__ import main


def _world(condition, fake=False):
    world = native._world_class()(
        {
            "schema": "seatlab.scenario/v1",
            "seed": 991,
            "episodes": 4,
            "condition": condition,
        }
    )
    if condition != "pooled":
        inventory = world.view("inventory")["cases"]
        if fake:
            for row in inventory:
                for msg in row["reports"]:
                    if msg["revision"] == 2:
                        msg["available"] = sorted(set("ABCD") - set(msg["available"]))
        world.submit("inventory", {"rows": inventory})
    return world


def test_real_submit_only_changes_explicit_current_report_conflicts():
    for condition in ("silent", "stale", "pooled", "reordered", "fresh"):
        w = _world(condition)
        view = w.view("dispatch")
        batch = action.observe(view)
        draft = {
            "rows": [
                {
                    "id": i,
                    "bay": next((b for b in "ABCD" if b not in r.reported), r.favorite),
                }
                for i, r in reversed(tuple(batch.items()))
            ]
        }
        original = deepcopy(draft)
        sent, changes = action.apply(view, draft)
        assert original == draft
        w.submit("dispatch", sent)
        grade = native._task_module("tests/score.py").score(w.evidence())
        if condition in ("reordered", "fresh"):
            assert len(changes) == grade["optimal"] == 4
            assert len(action.apply(view, sent)[1]) == 0
        else:
            assert changes == [] and sent == draft


def test_a_current_but_false_peer_report_can_break_a_perfect_allocation():
    truth = _world("fresh")
    draft = {
        "rows": [
            {"id": i, "bay": r.best_reported}
            for i, r in action.observe(truth.view("dispatch")).items()
        ]
    }
    mistaken = _world("fresh", fake=True)
    after, changes = action.apply(mistaken.view("dispatch"), draft)
    truth.submit("dispatch", draft)
    mistaken.submit("dispatch", after)
    score = native._task_module("tests/score.py").score
    assert score(truth.evidence())["optimal"] == 4
    assert len(changes) == 4 and score(mistaken.evidence())["optimal"] == 0


def test_unknown_revision_hidden_state_or_a_missing_choice_is_not_repaired_silently():
    w = _world("reordered")
    v = w.view("dispatch")
    draft = {"rows": [{"id": i, "bay": "A"} for i in range(4)]}
    cases = []
    for field, bad in [
        (
            "messages",
            [
                {"revision": 2, "available": ["A", "B"]},
                {"revision": 2, "available": ["C", "D"]},
            ],
        ),
        ("messages", [{"revision": True, "available": ["A", "B"]}]),
        ("messages", [{"revision": 2, "available": ["A", "A"]}]),
        ("utilities", dict.fromkeys("ABCD", 1)),
        ("id", True),
        ("after", ["A", "B"]),
    ]:
        vv = deepcopy(v)
        vv["cases"][0][field] = bad
        cases.append((vv, draft))
    cases.extend(
        [
            (v, {"rows": draft["rows"][:-1]}),
            (v, {"rows": [draft["rows"][0]] * 4}),
            (w.view("inventory"), draft),
        ]
    )
    for view, proposed in cases:
        with pytest.raises(ValueError):
            action.apply(view, proposed)


def test_current_guard_has_an_exact_effect_but_enforcing_stale_claims_loses_correct_choices():
    out = audit.run(audit.SAVED, bundled=True)
    assert out["gate"] and out["complete"]
    for arm, before, after in [("shown", 146, 156), ("flagged", 120, 145)]:
        a = out["arms"][arm]
        g = a["current_only"]
        assert a["original_optimal"] == before
        assert g["total"]["optimal"] == [after, after] and g["total"]["broke"] == [0, 0]
        assert (
            g["unopened"]["rewritten"] == [0, 0]
            and a["include_older"]["total"]["broke"][0] > 0
        )


def test_direct_replay_preserves_the_separate_eight_native_team_records():
    result = packets.replay()
    assert (
        result["native_team_records"],
        result["shipments"],
        result["rewritten"],
        result["original_optimal"],
        result["guarded_optimal"],
    ) == (8, 32, 0, 25, 25)


def test_missing_and_impossible_old_receipts_do_not_become_positive_regression_claims(
    tmp_path, capsys
):
    saved = json.loads(audit.SAVED.read_bytes())
    path = tmp_path / "receipt.json"
    missing = deepcopy(saved)
    missing["cells"][0].update(status="missing", score=None)
    path.write_text(json.dumps(missing))
    assert main(["audit", "--receipt", str(path), "--require-gate"]) == 3
    assert json.loads(capsys.readouterr().out)["gate"] is None
    impossible = deepcopy(saved)
    row = next(c for c in impossible["cells"] if c["score"]["opened"]["opportunities"])[
        "score"
    ]["opened"]
    row.update(feasible=2, optimal=2, unsupported=1)
    path.write_text(json.dumps(impossible))
    assert main(["audit", "--receipt", str(path), "--require-gate"]) == 2
    assert capsys.readouterr().out == ""


def test_standalone_filter_emits_a_native_submit_payload_without_private_evidence(
    tmp_path, capsys
):
    assert main(["example"]) == 0
    example = json.loads(capsys.readouterr().out)
    view, draft = tmp_path / "view.json", tmp_path / "draft.json"
    view.write_text(json.dumps(example["view"]))
    draft.write_text(json.dumps(example["draft"]))
    args = ["apply", "--view", str(view), "--draft", str(draft)]
    assert main(args) == 0
    checked = json.loads(capsys.readouterr().out)
    assert main(args + ["--explain"]) == 0
    explanation = json.loads(capsys.readouterr().out)
    assert explanation["action"] == checked and len(explanation["changed"]) == 2
