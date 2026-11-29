import copy
from pathlib import Path

import pytest

from examples import native_evidence as e
from examples.seatlab.handoff_channel import (
    aec_branch as branch,
    navigation_panel as panel,
    navigation_world as world,
)

ROOT = Path(panel.__file__).parent / "fixtures" / "role-replication"


def test_missing_world_does_not_turn_into_a_loss_or_a_passing_panel():
    row: e.Record = {
        "original": {"goal": False},
        "replaced": {
            world.LISTENER: {"goal": True, "identical_held_inputs": 25},
            world.SPEAKER: {
                "goal": False,
                "actions_different_from_source": 0,
                "status": "complete",
            },
        },
        "paid": {
            "calls": 50,
            "input_tokens": 100,
            "cached_tokens": 20,
            "output_tokens": 25,
            "usd": "0.001",
        },
        "original_agreement_with_reference": {world.SPEAKER: 25},
        "native_seat_decisions": {world.SPEAKER: 25},
    }
    rows = [copy.deepcopy(row) for _ in range(7)]
    partial = panel.summarize(rows, 8, 4)
    assert (
        not partial["gate"]
        and partial["new_goals"] == 7
        and partial["net_goals_range_if_missing"] == [6, 8]
    )
    rows.append(copy.deepcopy(row))
    rows[-1]["original"]["goal"] = True
    rows[-1]["replaced"][world.LISTENER]["goal"] = False
    lost = panel.summarize(rows, 8, 4)
    assert not lost["gate"] and (lost["new_goals"], lost["lost_goals"]) == (7, 1)


def test_another_teams_real_confirmed_receiver_does_not_count_as_this_teams_intervention():
    import json

    plan = json.loads((ROOT / "panel.json").read_bytes())
    first, second = list(sorted(plan["files"]))[:2]
    a = branch.load(ROOT / (first + ".json"), plan["files"][first])
    b = branch.load(ROOT / (second + ".json"), plan["files"][second])
    a["native"][world.LISTENER] = b["native"][world.LISTENER]
    with pytest.raises(e.Invalid, match="not the separate native playback"):
        world.world(
            a,
            plan["registration"]["cells"][first],
            plan["registration"],
            set(),
            set(),
            set(),
            set(),
        )
