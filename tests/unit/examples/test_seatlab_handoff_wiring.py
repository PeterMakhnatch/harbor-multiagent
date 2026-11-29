from itertools import combinations, product
from pathlib import Path

import pytest

from examples.seatlab.handoff_channel import (
    pack,
    preflight as pf,
    preflight_runs as runs,
)


@pytest.fixture(scope="module")
def data():
    manifest = pack.manifest("balanced", pack.template())
    rows = pf.orders(manifest, "train")
    return manifest, rows, pf.select(rows, "detect"), pf.select(rows, "diagnose")


def test_every_fault_has_a_native_loss_and_one_order_is_insufficient(data):
    manifest, train, detect, _ = data
    assert len(detect.selected) == 2
    assert (
        max(sum(1 - score for score in row.rewards) for row in train)
        < len(pf.CHANNELS) - 1
    )
    for i, name in enumerate(pf.CHANNELS):
        assert all(row.rewards[i] == 1 for row in detect.selected) is (name == "ABCD")
    for row in pf.orders(manifest, "holdout"):
        assert row.key not in {s.key for s in detect.selected}
    held = pf.orders(manifest, "holdout")
    assert all(row.rewards[0] == 1 for row in held)
    assert all(
        any(row.rewards[i] == 0 for row in held) for i in range(1, len(pf.CHANNELS))
    )


def test_no_three_training_decisions_can_identify_the_receiver(data):
    _, train, _, panel = data
    assert len(panel.selected) == 4
    assert all(
        len(set(zip(a.actions, b.actions, c.actions, strict=True))) < len(pf.CHANNELS)
        for a, b, c in combinations(train, 3)
    )
    for i, channel in enumerate(pf.CHANNELS):
        observations = {o.key: o.actions[i] for o in panel.selected}
        assert panel.match(observations) == (channel,)


def test_job_only_selects_training_cases_and_registers_the_injected_receiver(
    data, tmp_path: Path
):
    manifest, _, _, panel = data
    root = tmp_path / "pack"
    cfg = runs.job(root, manifest, panel, tmp_path / "jobs", "CABD")
    allowed = {r["key"] for r in manifest["worlds"] if r["side"] == "train"}
    assert len(cfg["tasks"]) == 4
    assert all(
        Path(t["path"]).parent == root / "train" / "fresh"
        and Path(t["path"]).name in allowed
        for t in cfg["tasks"]
    )
    assert cfg["participants"][0] == {"seat": "inventory", "name": "oracle"}
    assert cfg["participants"][1]["kwargs"] == {"mapping": "CABD"}


def test_do_not_attribute_inconsistent_or_unseen_actions_to_the_nearest_fault(data):
    _, _, _, panel = data
    labels = [o.key for o in panel.selected]
    unsupported = next(
        v
        for v in product(pf.BAYS, repeat=4)
        if not panel.match(dict(zip(labels, v, strict=True)))
    )
    rows = [
        {
            "key": o.key,
            "reports": list(o.reports),
            "chosen": b,
            "reward": int(b == o.actions[0]),
        }
        for o, b in zip(panel.selected, unsupported, strict=True)
    ]
    unidentified = runs._classify(panel, rows)
    assert unidentified["status"] == "outside_fault_catalogue"
    assert unidentified["consistent_channels"] == []
    for o, row in zip(panel.selected, rows, strict=True):
        row.update(chosen=o.actions[1], reward=o.rewards[1])
    assert runs._classify(panel, rows)["consistent_channels"] == [pf.CHANNELS[1]]
    rows[0]["reports"][1] = "AC" if rows[0]["reports"][1] == "AB" else "AB"
    result = runs._classify(panel, rows)
    assert result["status"] == "sender_report_differs"
    assert result["consistent_channels"] is None
    assert result["nonreference_current_reports"] == [labels[0]]


def test_missing_observed_action_cannot_pass_the_preflight(data):
    _, _, _, panel = data
    partial = {o.key: o.actions[0] for o in panel.selected[1:]}
    with pytest.raises(ValueError, match="one accepted bay"):
        panel.match(partial)
