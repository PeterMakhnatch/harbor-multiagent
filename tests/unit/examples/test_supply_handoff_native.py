import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from examples.seatlab.supply_partners import (
    handoff_edges,
    handoff_native,
    handoff_native_archive,
    handoff_native_run,
    handoff_physics,
    handoff_tape,
)
from examples.seatlab.supply_partners.handoff_cli import _record
from examples.seatlab.supply_partners.tasklib import supply

SAMPLES = handoff_physics.TABLE.parent
ARCHIVE_PIN = "sha256:905b969476c1e70b66a1ba0fe05620e8ca6c7149f71e1b77de7aa95d4f4d1abe"


def artifacts():
    return tuple(
        _record(SAMPLES / ("mimo-handoff." + name + ".json"))
        for name in ("tape", "grade", "native")
    )


def test_saved_native_stocks_distinguish_a_late_correct_lane_from_a_delivery():
    tape, packet, archive = artifacts()
    result = handoff_native_archive.verify(tape, packet, archive, ARCHIVE_PIN)
    assert result == {
        "verified": True,
        "full_trials": 72,
        "native_score": {"baseline": 35, "candidate": 36},
        "distinct_physical_requests": 23,
    }
    incident = {
        row["arm"]: json.loads(row["receipt_utf8"])
        for row in archive["rows"]
        if row["id"] == "c01-w1-ordinary"
    }
    assert incident["baseline"]["engine"]["at_deadline"] == [0, 0, 0]
    assert incident["baseline"]["engine"]["at_end"][0] == 11
    assert incident["candidate"]["engine"]["at_deadline"][0] == 3
    assert incident["baseline"]["reward"] == 0 and incident["candidate"]["reward"] == 1


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "same_trial",
        "same_world",
        "wrong_stock",
        "wrong_reward",
        "swapped_receipt",
    ],
)
def test_rehashed_archive_does_not_accept_a_missing_or_inconsistent_trial(fault):
    tape, packet, archive = artifacts()
    first, second = archive["rows"][:2]
    if fault == "missing":
        archive["rows"].pop()
    elif fault == "same_trial":
        second["trial_id"] = first["trial_id"]
    elif fault == "same_world":
        second["world_id"] = first["world_id"]
    elif fault == "wrong_stock":
        receipt = json.loads(first["receipt_utf8"])
        receipt["engine"]["at_end"][0] += 1
        first["receipt_utf8"] = json.dumps(receipt)
        first["source_sha256"]["supply"] = (
            "sha256:" + hashlib.sha256(first["receipt_utf8"].encode()).hexdigest()
        )
    elif fault == "wrong_reward":
        first["native_reward"] = 1 - first["native_reward"]
    else:
        first["receipt_utf8"], second["receipt_utf8"] = (
            second["receipt_utf8"],
            first["receipt_utf8"],
        )
        a, b = first["source_sha256"], second["source_sha256"]
        a["supply"], b["supply"] = b["supply"], a["supply"]
    with pytest.raises(ValueError):
        handoff_native_archive.verify(tape, packet, archive, handoff_tape.pin(archive))


def test_native_registration_partitions_work_but_unstarted_is_never_a_loss(tmp_path):
    tape, packet, _ = artifacts()
    study = tmp_path / "study"
    result = handoff_native.emit(
        tape, packet, handoff_tape.pin(packet), study, ["c01-w1-ordinary"], None
    )
    pin = result["registration_pin"]
    assert result["launched_trials"] == 0
    chunks = [handoff_native_run.worklist(study, pin, (w, 2)) for w in range(2)]
    assert [[c["arm"] for c in chunk] for chunk in chunks] == [
        ["baseline"],
        ["candidate"],
    ]
    report, code = handoff_native.collect(study, pin)
    assert (report["counts"], code) == ({"missing": 2}, 3)
    assert all("native_reward" not in r for r in report["rows"])
    ticket = chunks[0][0]["ticket"]
    barrier = Barrier(2)

    def attempt():
        barrier.wait(timeout=5)
        try:
            handoff_native_run.claim(study, pin, ticket)
        except handoff_native_run.AlreadyClaimed:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(attempt) for _ in range(2)]
        assert sorted(f.result(timeout=8) for f in futures) == [False, True]
    assert handoff_native_run.attempted(study, ticket)
    assert not handoff_native_run.attempted(study, chunks[1][0]["ticket"])
    assert handoff_native.collect(study, pin)[0]["counts"] == {"missing": 2}
    (study / "trials" / "unregistered-attempt").mkdir()
    with pytest.raises(ValueError, match="unregistered entry"):
        handoff_native.collect(study, pin)


def test_edge_matrix_exercises_both_sides_for_every_lane_instead_of_one_nominal_release():
    tape, packet, matrix = handoff_edges.create()
    assert len(tape["rows"]) * 2 == matrix["registered_native_trials"] == 648
    physical = {tuple(row["request"]): row["engine"] for row in packet["rows"]}
    table = handoff_physics.StockTable(
        _record(handoff_physics.TABLE), handoff_physics.TABLE_PIN
    )
    transitions = 0
    for layout in range(len(supply.LAYOUTS)):
        for lane in range(len(supply.ITEMS)):
            moves = [(layout, lane, tick) for tick in range(supply.DEADLINE_TICK + 1)]
            full = table.batch(moves)
            for i in range(1, len(moves)):
                if full[i] != full[i - 1]:
                    transitions += 1
                    assert (
                        physical[moves[i]] == full[i]
                        and physical[moves[i - 1]] == full[i - 1]
                    )
    assert transitions == matrix["two_sided_stock_transitions"] == 270
