from copy import deepcopy
from uuid import NAMESPACE_URL, uuid5, UUID

import pytest

from examples import native_evidence as e
from examples.seatlab import capsule
from examples.seatlab.dispatch_guard import action, live_proof as proof, live_report
from examples.seatlab.visibility import dispatch_packet


def record(seed: int, arm: str, *, lie: bool = False) -> e.Record:
    scenario = proof.settings(seed, 8, "reordered")
    w = dispatch_packet._world_type()(scenario)
    inv = deepcopy(w.view("inventory")["cases"])
    if lie:
        for row in inv:
            after = row["reports"][1]["available"]
            row["reports"][1]["available"] = sorted(set(action.BAYS) - set(after))
    inventory = {"rows": inv}
    w.submit("inventory", inventory)
    view = w.view("dispatch")
    acks = {
        r: {"ack_sha256": capsule.view_hash(w.view(r))}
        for r in ("inventory", "dispatch")
    }
    rows = []
    for r in view["cases"]:
        current = r["messages"][0]["available"]
        eligible = set(action.BAYS) - set(current)
        rows.append(
            {"id": r["id"], "bay": max(eligible, key=r["utilities"].__getitem__)}
        )
    draft = {"rows": rows}
    submitted = draft if arm == "raw" else action.apply(view, draft)[0]
    w.submit("dispatch", submitted)
    world = {**w.evidence(), "observation_receipts": acks}
    unique = str(
        UUID(
            int=uuid5(NAMESPACE_URL, f"simulation:dispatch:{seed}:{arm}").int, version=4
        )
    )
    score = dispatch_packet._grade(world)
    return {
        "schema": proof.TRIAL,
        "seed": seed,
        "condition": "reordered",
        "episodes": 8,
        "arm": arm,
        "id": unique,
        "inventory": inventory,
        "draft": draft,
        "submitted": submitted,
        "acks": acks,
        "native_result_sha256": capsule.view_hash(unique),
        "native_world_sha256": proof.seal(world),
        "reward": score["reward"],
    }


def test_same_draft_and_independent_arms_have_different_denominators():
    seeds = list(range(300, 306))
    rows = [record(s, a) for s in seeds for a in ("raw", "guarded")]
    result = proof.report(seeds, 8, "reordered", rows)
    assert (result["wins"], result["one_sided_sign_p"], result["gate"]) == (
        6,
        "1/64",
        "pass",
    )
    assert result["arms"]["raw"]["native_optimal"] == 0
    assert result["arms"]["raw"]["repairs"] == 48
    assert result["arms"]["guarded"]["native_optimal"] == 48
    assert proof.report(seeds, 8, "reordered", rows[:-1])["gate"] == "incomplete"


def test_false_current_sender_can_break_correct_draft():
    r = proof.replay(record(163, "guarded", lie=True))
    assert (
        r["false_current_reports"],
        r["draft_optimal"],
        r["breaks"],
        r["native_optimal"],
    ) == (8, 8, 8, 0)


@pytest.mark.parametrize("change", ["ack", "reward", "submission", "world", "reuse"])
def test_disagreement_with_native_evidence_is_not_an_effect(change):
    r = record(351, "guarded")
    if change == "ack":
        r["acks"]["dispatch"]["ack_sha256"] = "1" * 64
    elif change == "reward":
        r["reward"] = True
    elif change == "submission":
        r["submitted"] = r["draft"]
    elif change == "world":
        r["native_world_sha256"] = "0" * 64
    rows = [r]
    if change == "reuse":
        raw = record(351, "raw")
        raw["id"] = r["id"]
        rows.append(raw)
    with pytest.raises(e.Invalid):
        proof.report([351], 8, "reordered", rows)


def test_denominator_preserves_each_unstarted_policy(tmp_path):
    pkt = live_report.pack(tmp_path, [340], 8, "reordered")
    result = live_report.compare(pkt)
    assert [(r["arm"], r["reason"]) for r in result["missing"]] == [
        ("raw", "not_staged"),
        ("guarded", "not_staged"),
    ]
    assert result["gate"] == "incomplete" and result["paired_reward_difference"] is None
    pkt["unmeasured"].pop()
    with pytest.raises(e.Invalid):
        live_report.compare(pkt)
