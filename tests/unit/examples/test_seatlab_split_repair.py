import json

import pytest

from examples import native_evidence as e
from examples.seatlab.handoff_channel import pack, pack_results, repair_split, splits
from examples.seatlab.handoff_channel.panel import SCHEMA, load, packet


def test_external_task_can_reuse_its_own_split_and_reward_table(tmp_path, capsys):
    rows: list[e.Record] = []
    for packing in range(4):
        for station in range(2):
            action = (packing // 2) ^ station
            rows.append(
                {
                    "id": f"{packing}.{station}",
                    "sender": packing,
                    "receiver": station,
                    "wins": [int(i == action) for i in range(2)],
                    "weight": 1,
                    "channels": {"packing": packing // 2},
                }
            )
    source, old, new = (
        tmp_path / name for name in ("worlds.json", "old.json", "new.json")
    )
    source.write_bytes(
        packet({"schema": SCHEMA, "actions": ["left", "right"], "worlds": rows})
    )
    old.write_bytes(
        packet(
            {
                "schema": splits.SCHEMA,
                "train": [r["id"] for r in rows if r["wins"][0]],
                "holdout": [r["id"] for r in rows if r["wins"][1]],
            }
        )
    )
    args = [
        "--split-file",
        str(old),
        "--max-silent",
        "2",
        "--out",
        str(new),
        "file",
        str(source),
    ]
    assert repair_split.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["moved_worlds"] == report["silent_gate_move_lower_bound"] == 4
    assert report["fewest_moves_even_without_balance_constraints"]
    assert report["one_policy_on_all_worlds_by_channel"] == {"packing": 8}
    s = load(source)
    checked = splits.diagnose(s, splits.load(new, s.panel), (1,))
    assert (
        checked["both_halves_require_communication"]
        and checked["split_sha256"] == report["split_sha256"]
    )
    assert checked["train"]["receiver_only"] == checked["holdout"]["receiver_only"] == 2
    new.write_bytes(b"user output")
    assert repair_split.main(args) == 2 and new.read_bytes() == b"user output"


def test_distinct_cases_do_not_guarantee_a_message_can_be_required(tmp_path, capsys):
    target = tmp_path / "must-not-exist"
    assert (
        repair_split.main(
            [
                "--split",
                "shortcut",
                "--max-silent",
                "17",
                "--out",
                str(target),
                "supply",
                "--revised-only",
            ]
        )
        == 1
    )
    r = json.loads(capsys.readouterr().out)
    assert not target.exists() and not r["accepted"]
    assert (
        r["after"]["train"]["receiver_only"]
        == r["after"]["holdout"]["receiver_only"]
        == 18
    )
    assert r["one_policy_on_all_worlds_by_channel"]["which_alternative"] == 36


def test_reassignment_refuses_to_treat_a_smoke_cohort_as_full():
    from pathlib import Path

    fixture = Path(pack.__file__).parent / "fixtures" / "dispatch-native-smoke.json"
    with pytest.raises(e.Invalid, match="full native splits"):
        pack_results.reassign(json.loads(fixture.read_bytes()), frozenset())
