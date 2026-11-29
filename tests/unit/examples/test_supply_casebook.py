import hashlib
import json
from pathlib import Path
from uuid import UUID

import pytest

from examples.native_evidence import Record
from examples.seatlab.supply_partners import casebook, panel, replay
from examples.seatlab.supply_partners.tasklib import supply

SAMPLES = Path(replay.__file__).with_name("samples")
CASES = [1, 11, 16, 21, 25, 30, 38, 42, 53]
REGISTRATION = "sha256:" + "a" * 64
TASK_FILES = "sha256:" + "b" * 64


@pytest.mark.parametrize(
    ("name", "pin", "mixed_reward"),
    [
        ("same", "c960bb3e9cb719b84cf8260cbb4c7351801cf783d9818b1a2a19db3d6b0f8f94", 1),
        (
            "different",
            "7c496430f0152d82752959b0ad4302d62fe22bbc9dcfe0a9d3d849a5cb32b931",
            0,
        ),
    ],
)
@pytest.mark.parametrize("receiver", [0, 1])
def test_casebook_retained_native_outcomes(
    name: str, pin: str, mixed_reward: int, receiver: int
) -> None:
    path = SAMPLES / f"{name}.outcomes.json"
    report = casebook.read(path, f"sha256:{pin}", receiver=receiver)
    assert report["schema"] == "seatlab.supply-casebook/v1"
    assert report["source"] == replay.SOURCE
    assert report["provenance"] == replay.load(path, f"sha256:{pin}")["provenance"]
    assert report["receiver"] == receiver
    assert report["coverage"] == {
        "requested": 4,
        "observed": 4,
        "unknown": 0,
        "complete": True,
    }
    (case,) = report["cases"]
    assert (case["case"], case["initial"], case["latest"]) == (6, "copper", "lead")
    for index, row in enumerate(case["rows"]):
        wave, sender = divmod(index, 2)
        reward = 1 if sender == receiver else mixed_reward
        lane = 1 if reward else (2 if receiver == 0 else 0)
        material = supply.ITEMS[lane]
        assert row == {
            "wave": wave,
            "sender": sender,
            "reward": reward,
            "lane": lane,
            "material": material,
            "release_tick": 0,
            "at_deadline": {
                item: 8 if item == material else 0 for item in supply.ITEMS
            },
            "at_end": {item: 23 if item == material else 0 for item in supply.ITEMS},
            "reason": "delivered" if reward else "wrong_material",
        }
    assert len(case["rows"]) == 4


def _row(
    wave: int,
    sender: int,
    receiver: int,
    *,
    lane: int,
    tick: int,
    deadline: int,
    end: int,
) -> Record:
    return {
        "wave": wave,
        "orders": sender,
        "routes": receiver,
        "receipt": {
            "case": 1,
            "run": str(UUID(int=wave * 4 + sender * 2 + receiver, version=4)),
            "schema": "mindustry.supply-run/v1",
            "engine_sha256": panel.ENGINE_SHA256,
            "request": [1, lane, tick],
            "engine": {
                "deadline_tick": 180,
                "end_tick": 360,
                "at_deadline": [deadline, 0, 0],
                "at_end": [end, 0, 0],
            },
            "reward": int(deadline > 0),
        },
    }


def test_casebook_partial_primary_coverage(tmp_path: Path) -> None:
    rows = [
        _row(0, 0, 0, lane=-1, tick=0, deadline=0, end=0),
        _row(0, 1, 0, lane=0, tick=180, deadline=0, end=8),
        _row(1, 0, 0, lane=0, tick=0, deadline=0, end=0),
        _row(1, 1, 1, lane=0, tick=0, deadline=8, end=23),
    ]
    path = tmp_path / "partial.json"
    pin = replay.dump(path, REGISTRATION, TASK_FILES, CASES, rows)
    report = casebook.read(path, pin)
    assert report["coverage"] == {
        "requested": 36,
        "observed": 3,
        "unknown": 33,
        "complete": False,
    }
    assert [case["case"] for case in report["cases"]] == CASES
    idle, late, empty, unknown = report["cases"][0]["rows"]
    assert (idle["reward"], idle["reason"], idle["lane"], idle["material"]) == (
        0,
        "idle",
        -1,
        None,
    )
    zero = {"copper": 0, "lead": 0, "graphite": 0}
    assert idle["at_deadline"] == idle["at_end"] == zero
    assert late["reward"] == 0 and late["reason"] == "late_material"
    assert late["release_tick"] == 180
    assert late["at_deadline"] == zero
    assert late["at_end"] == {**zero, "copper": 8}
    assert empty["reason"] == "no_delivery" and empty["reward"] == 0
    assert unknown == {
        "wave": 1,
        "sender": 1,
        "reward": None,
        "reason": None,
        "lane": None,
        "material": None,
        "release_tick": None,
        "at_deadline": None,
        "at_end": None,
    }
    assert all(
        row["reward"] is None for case in report["cases"][1:] for row in case["rows"]
    )
    alternate = casebook.read(path, pin, receiver=1)
    assert alternate["coverage"]["observed"] == 1
    assert alternate["cases"][0]["rows"][3]["reward"] == 1


def test_casebook_rejects_invalid_off_scope_row(tmp_path: Path) -> None:
    path = tmp_path / "invalid.json"
    row = _row(1, 1, 1, lane=0, tick=0, deadline=8, end=23)
    row["receipt"]["reward"] = 0
    packet = {
        "schema": replay.SCHEMA,
        "registration_sha256": REGISTRATION,
        "task_files_sha256": TASK_FILES,
        "cases": CASES,
        "rows": [row],
    }
    payload = json.dumps(packet).encode()
    path.write_bytes(payload)
    pin = "sha256:" + hashlib.sha256(payload).hexdigest()
    with pytest.raises(ValueError, match="reported reward contradicts"):
        casebook.read(path, pin)
    with pytest.raises(ValueError, match="pin mismatch"):
        casebook.read(path, REGISTRATION)


@pytest.mark.parametrize("receiver", [True, -1, 2])
def test_casebook_rejects_invalid_receiver(receiver: int) -> None:
    with pytest.raises(ValueError, match="receiver must be 0 or 1"):
        casebook.read(SAMPLES / "same.outcomes.json", REGISTRATION, receiver=receiver)
