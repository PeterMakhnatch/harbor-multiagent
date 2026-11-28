import hashlib
import json
import stat
from copy import deepcopy
from itertools import product
from pathlib import Path
from uuid import UUID

import pytest

from examples.native_evidence import Record
from examples.seatlab.supply_partners import panel, replay

REGISTRATION = "sha256:" + "a" * 64
TASK_FILES = "sha256:" + "b" * 64
PROVENANCE = {
    "registration_sha256": REGISTRATION,
    "task_files_sha256": TASK_FILES,
}


def _row(
    case: int, wave: int, orders: int, routes: int, *, win: bool = False
) -> Record:
    identifier = case * 8 + wave * 4 + orders * 2 + routes
    lane = 0 if win else -1
    counts = [1, 0, 0] if win else [0, 0, 0]
    return {
        "wave": wave,
        "orders": orders,
        "routes": routes,
        "receipt": {
            "schema": "mindustry.supply-run/v1",
            "run": str(UUID(int=identifier, version=4)),
            "case": case,
            "engine_sha256": panel.ENGINE_SHA256,
            "request": [case % 6, lane, 0],
            "engine": {
                "deadline_tick": 180,
                "end_tick": 360,
                "at_deadline": counts.copy(),
                "at_end": counts.copy(),
            },
            "reward": int(win),
        },
    }


def _packet(cases: list[int], rows: list[Record]) -> Record:
    return {
        "schema": "seatlab.supply-outcomes/v1",
        **PROVENANCE,
        "cases": cases,
        "rows": rows,
    }


def _freeze(path: Path, payload: bytes) -> str:
    path.write_bytes(payload)
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def test_incomplete_replay_preserves_denominator_and_contrasts(tmp_path: Path) -> None:
    cases = [7, 0]
    rows = [_row(7, 1, 1, 1), _row(0, 0, 0, 1), _row(0, 1, 0, 0, win=True)]
    before = deepcopy((cases, rows))
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    pin = replay.dump(first, REGISTRATION, TASK_FILES, cases, rows)
    assert (cases, rows) == before
    assert pin == "sha256:" + hashlib.sha256(first.read_bytes()).hexdigest()
    assert stat.S_IMODE(first.stat().st_mode) == 0o600
    assert replay.dump(second, REGISTRATION, TASK_FILES, cases, rows[::-1]) == pin
    assert second.read_bytes() == first.read_bytes()
    packet = json.loads(first.read_bytes())
    assert packet == _packet(cases, [rows[1], rows[2], rows[0]])
    report = replay.load(first, pin)
    assert report == {
        **panel.summarize(cases, rows, source="published_native_outcomes"),
        "provenance": PROVENANCE,
    }
    assert report["coverage"] == {
        "requested": 16,
        "observed": 3,
        "unknown": 13,
        "complete": False,
    }
    assert report["pairings"]["00"] == {
        "requested": 4,
        "observed": 1,
        "wins": 1,
        "losses": 0,
        "unknown": 3,
    }
    assert len(report["contrasts"]) == 4
    assert "rows" not in report
    assert all(row["receipt"]["run"] not in json.dumps(report) for row in rows)


@pytest.mark.parametrize("complete", [False, True])
def test_full_case_registration(tmp_path: Path, complete: bool) -> None:
    cases = list(range(54))
    rows = (
        [
            _row(case, wave, orders, routes)
            for case, wave, orders, routes in product(cases, (0, 1), (0, 1), (0, 1))
        ]
        if complete
        else []
    )
    path = tmp_path / "outcomes.json"
    pin = replay.dump(path, REGISTRATION, TASK_FILES, cases, rows)
    report = replay.load(path, pin)
    assert report["coverage"] == {
        "requested": 432,
        "observed": len(rows),
        "unknown": 432 - len(rows),
        "complete": complete,
    }
    assert report["pairings"]["home"]["losses"] == (216 if complete else 0)
    assert all(
        contrast["metrics"]["complete_cases"] == (54 if complete else 0)
        for contrast in report["contrasts"]
    )


def test_pin_and_exclusive_output(tmp_path: Path) -> None:
    path = tmp_path / "outcomes.json"
    pin = replay.dump(path, REGISTRATION, TASK_FILES, [0], [])
    payload = path.read_bytes()
    with pytest.raises(FileExistsError):
        replay.dump(path, REGISTRATION, TASK_FILES, [1], [])
    assert path.read_bytes() == payload
    path.write_bytes(payload + b" ")
    with pytest.raises(ValueError, match="pin mismatch"):
        replay.load(path, pin)
    for invalid in (pin.upper(), pin[7:], pin + "\n", "sha256:" + "g" * 64):
        with pytest.raises(ValueError):
            replay.load(path, invalid)


@pytest.mark.parametrize(
    "payload",
    [
        b'{"schema":"x","schema":"x"}',
        b'{"x":{"wave":0,"wave":0}}',
        b'{"schema":NaN}',
        b'{"schema":Infinity}',
        b"\xff",
        b"\xef\xbb\xbf{}",
        b"[]",
        b" " * (replay.MAX_PACKET_BYTES + 1),
    ],
)
def test_strict_bounded_json(tmp_path: Path, payload: bytes) -> None:
    path = tmp_path / "invalid.json"
    with pytest.raises(ValueError):
        replay.load(path, _freeze(path, payload))


def test_duplicate_json_keys_in_valid_packet(tmp_path: Path) -> None:
    path = tmp_path / "outcomes.json"
    packet = _packet([0], [_row(0, 0, 0, 0, win=True)])
    payload = json.dumps(packet).encode()
    for repeated in (b'"wave": 0', b'"reward": 1', b'"at_deadline": [1, 0, 0]'):
        duplicate = payload.replace(repeated, repeated + b", " + repeated)
        with pytest.raises(ValueError, match="strict JSON"):
            replay.load(path, _freeze(path, duplicate))


@pytest.mark.parametrize("field", ["registration_sha256", "task_files_sha256"])
def test_invalid_provenance(tmp_path: Path, field: str) -> None:
    path = tmp_path / "outcomes.json"
    packet = _packet([0], [])
    packet[field] = "a" * 64
    with pytest.raises(ValueError):
        replay.dump(
            path, packet["registration_sha256"], packet["task_files_sha256"], [0], []
        )
    assert not path.exists()
    with pytest.raises(ValueError):
        replay.load(path, _freeze(path, json.dumps(packet).encode()))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cases", []),
        ("cases", [True]),
        ("cases", [0, 0]),
        ("cases", [54]),
        ("schema", "seatlab.supply-outcomes/v2"),
        ("ticket", "not portable"),
    ],
)
def test_invalid_packet_fields(tmp_path: Path, field: str, value: object) -> None:
    path = tmp_path / "outcomes.json"
    packet = _packet([0], [])
    packet[field] = value
    with pytest.raises(ValueError):
        replay.load(path, _freeze(path, json.dumps(packet).encode()))


@pytest.mark.parametrize(
    "defect",
    [
        "coordinate",
        "world",
        "reward",
        "uuid",
        "chat",
        "ticket",
        "engine",
        "unregistered",
    ],
)
def test_reject_invalid_receipts_before_creation(tmp_path: Path, defect: str) -> None:
    path = tmp_path / "outcomes.json"
    row = _row(0, 0, 0, 0, win=True)
    another = _row(0, 1, 0, 0)
    if defect == "coordinate":
        another["wave"] = 0
    elif defect == "world":
        another["receipt"]["run"] = row["receipt"]["run"]
    elif defect == "reward":
        row["receipt"]["reward"] = 0
    elif defect == "uuid":
        row["receipt"]["run"] = "12345678-1234-1234-8123-123456789abc"
    elif defect == "chat":
        row["chat"] = "not portable"
    elif defect == "ticket":
        row["receipt"]["ticket"] = "not portable"
    elif defect == "engine":
        row["receipt"]["engine"]["extra"] = "not portable"
    else:
        another = _row(1, 1, 0, 0)
    rows = [row, another]
    with pytest.raises(ValueError):
        replay.dump(path, REGISTRATION, TASK_FILES, [0], rows)
    assert not path.exists()
    with pytest.raises(ValueError):
        replay.load(path, _freeze(path, json.dumps(_packet([0], rows)).encode()))
