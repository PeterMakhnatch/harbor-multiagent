import json
from pathlib import Path

import pytest

from examples import native_evidence as evidence
from examples.seatlab.handoff_channel import pack, pack_proof, pack_results
from examples.seatlab.handoff_channel.panel import packet

FIXTURE = Path(pack.__file__).parent / "fixtures/dispatch-native-smoke.json"


def recorded():
    return json.loads(FIXTURE.read_bytes())


def test_native_smoke_is_portable_and_counts_world_pairs_not_seats():
    result = pack_results.summary(recorded(), True)
    assert result["jobs"] == 4 and result["trials"] == 8
    assert result["observations_acknowledged"] == {"inventory": 8, "dispatch": 8}
    for table in result["results"].values():
        assert (table["orders"], table["fresh_optimal"], table["silent_optimal"]) == (
            2,
            2,
            1,
        )
        assert table["paired"] == {
            "both_optimal": 1,
            "only_fresh": 1,
            "only_silent": 0,
            "neither_optimal": 0,
        }
    assert (
        result["receipt_sha256"]
        == "sha256:fbcf931d14bf1abe13baa60a21883b0061739b7ce2c0a3f3c2aca5db97e7502d"
    )


@pytest.mark.parametrize(
    "field,change",
    [
        ("reward", lambda r: 1 - r["reward"]),
        ("task_digest", lambda r: "sha256:" + "0" * 64),
        ("world_sha256", lambda r: "sha256:" + "0" * 64),
        ("ack_mask", lambda r: 0),
        ("trial_id", lambda r: r["job_id"]),
        ("chosen", lambda r: next(k for k in "ABCD" if k != r["chosen"])),
    ],
)
def test_changed_action_world_or_runtime_binding_is_not_another_valid_outcome(
    field, change
):
    a = recorded()
    row = a["rows"][0]
    row[field] = change(row)
    with pytest.raises((ValueError, evidence.Invalid)):
        pack_results.summary(a, False)


def test_missing_or_reused_trial_prevents_a_success_report():
    a = recorded()
    a["rows"][1]["trial_id"] = a["rows"][0]["trial_id"]
    with pytest.raises(evidence.Invalid, match="identity"):
        pack_results.summary(a, True)
    a = recorded()
    a["rows"].pop()
    with pytest.raises(ValueError, match="public trials"):
        pack_results.summary(a, True)


def test_scoring_can_represent_an_incorrect_report_from_a_non_reference_team():
    a = recorded()
    a["scripted_reference"] = False
    r = next(r for r in a["rows"] if r["arm"] == "fresh")
    m = pack.manifest(a["split"], pack.template())
    world = next(w for w in m["worlds"] if w["key"] == r["key"])
    complement = "".join(s for s in "ABCD" if s not in r["reports"][1])
    r["reports"][1] = complement
    r["chosen"] = complement[0]
    r["ack_mask"] = 0
    reports = [
        {"revision": n, "available": list(s)} for n, s in enumerate(r["reports"], 1)
    ]
    dossier, reward, _, reference = pack_proof.played(
        world["seed"], "fresh", reports, r["chosen"]
    )
    assert not reference and reward == 0
    dossier["observation_receipts"] = {}
    r["world_sha256"] = pack._digest(packet(dossier) + b"\n")
    r["reward"] = reward
    result = pack_results.summary(a, False)
    assert result["results"][world["side"]]["fresh_optimal"] == 1
    assert result["observations_acknowledged"] == {"inventory": 7, "dispatch": 7}
    with pytest.raises(evidence.Invalid, match="not the scripted reference"):
        pack_results.summary(a, True)


def test_dataset_must_cover_one_full_split_without_a_task_filter():
    m = pack.manifest("balanced", pack.template())
    worlds = pack_results.selected(m, "both", "full")
    cfg = {"tasks": [], "datasets": [{"path": "/machine/pack/holdout/silent"}]}
    assert len(pack_results._registered(cfg, worlds)) == 72
    with pytest.raises(evidence.Invalid, match="smoke"):
        pack_results._registered(cfg, pack_results.selected(m, "holdout", "smoke"))
    cfg["datasets"][0]["n_tasks"] = 2
    with pytest.raises(evidence.Invalid, match="not a complete"):
        pack_results._registered(cfg, worlds)
