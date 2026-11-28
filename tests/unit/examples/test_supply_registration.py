import hashlib
import json
import re
import shutil
from itertools import product
from pathlib import Path

import pytest
from harbor.models.trial.config import TrialConfig

from examples.native_evidence import Record
from examples.seatlab.supply_partners import registration


def _write(path: Path, participants: list[Record]) -> Path:
    path.write_text(json.dumps({"participants": participants}))
    return path


def _oracle(path: Path) -> Path:
    return _write(
        path, [{"seat": role, "name": "oracle"} for role in registration.ROLES]
    )


def test_registration_binds_every_crossed_seat_and_fresh_start(tmp_path):
    first = _oracle(tmp_path / "first.json")
    second = _write(
        tmp_path / "second.json",
        [
            {
                "seat": "routes",
                "name": "terminus-2",
                "model_name": "openai/gpt-5",
                "model_api_key_name": "OPENAI_API_KEY",
                "model_api_format": "openai_responses",
                "skip_model_parsing": True,
                "env": {"OPENAI_API_KEY": "${OPENAI_API_KEY}"},
            },
            {"seat": "orders", "name": "nop", "override_setup_timeout_sec": 90},
        ],
    )
    out = tmp_path / "study"
    summary = registration.emit([53, 2], first, second, out)
    assert summary["registered_trials"] == 16
    assert summary["launched_trials"] == 0
    assert list((out / "trials").iterdir()) == []
    raw = (out / "registration.json").read_bytes()
    assert summary["registration_sha256"] == "sha256:" + hashlib.sha256(raw).hexdigest()
    record = registration.load(out, summary["registration_sha256"])
    assert record["cases"] == [53, 2]
    assert record["task"]["name"] == "harbor/mindustry-supply"
    assert record["teams"][1][0]["override_setup_timeout_sec"] == 90.0
    assert record["teams"][1][1]["model_name"] == "openai/gpt-5"
    assert record["teams"][1][1]["model_api_format"] == "openai_responses"
    assert record["teams"][1][1]["env"] == {"OPENAI_API_KEY": "${OPENAI_API_KEY}"}
    observed = set()
    tickets = set()
    for cell in record["cells"]:
        ticket = cell["ticket"]
        assert re.fullmatch(r"ms-[0-9a-f]{24}", ticket)
        assert ticket not in tickets
        tickets.add(ticket)
        observed.add((cell["case"], cell["wave"], cell["orders"], cell["routes"]))
        path = out / "configs" / f"{ticket}.json"
        config = TrialConfig.model_validate_json(path.read_bytes())
        assert config.trial_name == ticket
        assert config.trials_dir == out / "trials"
        assert config.task.path == registration.TASK_DIR.resolve()
        assert config.environment.env == {
            "SUPPLY_CASE": str(cell["case"]),
            "SUPPLY_TICKET": ticket,
        }
        assert [
            p.model_dump(mode="json", exclude_none=True) for p in config.participants
        ] == [
            record["teams"][cell["orders"]][0],
            record["teams"][cell["routes"]][1],
        ]
        assert all("SUPPLY_TICKET" not in p.env for p in config.participants)
    assert observed == set(product([53, 2], range(2), range(2), range(2)))
    assert {p.stem for p in (out / "configs").iterdir()} == tickets
    assert (out.stat().st_mode & 0o077) == 0
    with pytest.raises(FileExistsError):
        registration.emit([0], first, second, out)
    assert (out / "registration.json").read_bytes() == raw


def test_identical_rosters_are_enrolled_separately(tmp_path):
    roster = _oracle(tmp_path / "roster.json")
    first = tmp_path / "first"
    second = tmp_path / "second"
    one = registration.emit([0], roster, roster, first)
    two = registration.emit([0], roster, roster, second)
    a = registration.load(first, one["registration_sha256"])
    b = registration.load(second, two["registration_sha256"])
    assert a["teams"][0] == a["teams"][1] == b["teams"][0] == b["teams"][1]
    assert len(a["cells"]) == len(b["cells"]) == 8
    assert {cell["ticket"] for cell in a["cells"]}.isdisjoint(
        cell["ticket"] for cell in b["cells"]
    )
    assert one["registration_sha256"] != two["registration_sha256"]


@pytest.mark.parametrize("cases", [[], [54], [-1], [True], [0, 0]])
def test_invalid_case_catalog_does_not_create_registration(tmp_path, cases):
    roster = _oracle(tmp_path / "roster.json")
    out = tmp_path / "study"
    with pytest.raises(ValueError):
        registration.emit(cases, roster, roster, out)
    assert not out.exists()


@pytest.mark.parametrize(
    "fields",
    [
        {"name": "arbitrary-code"},
        {"import_path": "pkg:arbitrary"},
        {"env": {"OPENAI_API_KEY": "literal-secret"}},
        {"env": {"SUPPLY_TICKET": "${SUPPLY_TICKET}"}},
        {"kwargs": {"command": "arbitrary"}},
        {"base_url": "https://example.com/path"},
        {"skills": ["/tmp/arbitrary"]},
        {"seat": "routes"},
        {"unexpected": True},
    ],
)
def test_unsafe_or_ambiguous_roster_never_reaches_native_config(tmp_path, fields):
    good = _oracle(tmp_path / "good.json")
    bad = _write(
        tmp_path / "bad.json",
        [
            {"seat": "orders", "name": "terminus-2", **fields},
            {"seat": "routes", "name": "oracle"},
        ],
    )
    out = tmp_path / "study"
    with pytest.raises(ValueError):
        registration.emit([0], good, bad, out)
    assert not out.exists()


def test_registration_rejects_byte_change_and_even_repinned_duplicate_cell(tmp_path):
    roster = _oracle(tmp_path / "roster.json")
    out = tmp_path / "study"
    pin = registration.emit([0], roster, roster, out)["registration_sha256"]
    path = out / "registration.json"
    raw = path.read_bytes()
    path.chmod(0o600)
    path.write_bytes(raw + b"\n")
    with pytest.raises(ValueError, match="pin mismatch"):
        registration.load(out, pin)
    modified = json.loads(raw)
    duplicate = dict(modified["cells"][0])
    duplicate["ticket"] = modified["cells"][1]["ticket"]
    modified["cells"][1] = duplicate
    changed = json.dumps(modified).encode("utf-8")
    path.write_bytes(changed)
    with pytest.raises(ValueError, match="repeated cell"):
        registration.load(out, "sha256:" + hashlib.sha256(changed).hexdigest())


def test_collection_requires_the_original_world_and_instructions(tmp_path, monkeypatch):
    roster = _oracle(tmp_path / "roster.json")
    out = tmp_path / "study"
    pin = registration.emit([6], roster, roster, out)["registration_sha256"]
    copy = tmp_path / "mindustry-supply"
    shutil.copytree(registration.TASK_DIR, copy)
    monkeypatch.setattr(registration, "TASK_DIR", copy)
    assert registration.load(out, pin)["cases"] == [6]
    instructions = copy / "instructions" / "orders.md"
    instructions.write_text(instructions.read_text() + "\nSend the initial order.\n")
    with pytest.raises(ValueError, match="current task files"):
        registration.load(out, pin)
