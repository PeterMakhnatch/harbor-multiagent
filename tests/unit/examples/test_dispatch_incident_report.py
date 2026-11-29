import json
from pathlib import Path

import pytest

from examples import native_evidence as e
from examples.seatlab.dispatch_guard import action, incidents, live_proof as proof


@pytest.mark.parametrize("condition", ["reordered", "stale", "silent"])
def test_a_correct_choice_need_not_follow_the_visible_sender(condition):
    scenario = proof.settings(913012, 4, condition)
    original = proof.dispatch_packet._world_type()(scenario)
    source = original.view("inventory")["cases"]
    actual = [set(r["reports"][1]["available"]) for r in source]
    for row, pair in zip(source, actual, strict=True):
        row["reports"][1]["available"] = sorted(action.BAY_SET - pair)
    sender = {"rows": source}
    w = proof._world(scenario, sender)
    moves = {
        "rows": [
            {"id": v["id"], "bay": max(pair, key=v["utilities"].__getitem__)}
            for v, pair in zip(w.view("dispatch")["cases"], actual, strict=True)
        ]
    }
    team = {
        "seed": scenario["seed"],
        "episodes": 4,
        "condition": condition,
        "arm": "raw",
        "inventory": sender,
        "draft": moves,
    }
    rows = incidents.entries(team, "draft")
    counts = incidents.summarize(rows)["totals"]
    assert counts["original_optimal"] == 4
    if condition == "reordered":
        assert counts["false_current_reports"] == counts["breaks"] == 4
        assert all(
            r["available_before_commit"]["status"] == "outside_report" for r in rows
        )
    else:
        assert counts["unseen_current_reports"] == counts["projected_optimal"] == 4
        assert counts["breaks"] == 0
        assert all(
            r["available_before_commit"]["best_if_report_trusted"] is None for r in rows
        )


def test_real_draft_and_final_submission_show_only_three_live_rewrites():
    src = Path(incidents.__file__).parents[1] / "results/dispatch-native-commit.json"
    native = json.loads(src.read_bytes())
    draft = incidents.inspect(native, "draft", None)
    sent = incidents.inspect(native, "submitted", None)
    assert draft["visible_at_commit"]["lower_ranked_in_report"]["shipments"] == 17
    assert draft["totals"]["repairs"] == 23 and draft["totals"]["breaks"] == 0
    assert sent["totals"]["original_optimal"] - draft["totals"]["original_optimal"] == 3
    native["trials"][0]["reward"] = -1
    with pytest.raises(e.Invalid):
        incidents.inspect(native, "draft", (912016, "guarded", 5))
