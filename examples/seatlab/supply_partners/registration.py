import hashlib
import math
import re
import secrets
from itertools import product
from pathlib import Path
from typing import Any

from harbor.models.agent.name import AgentName

from ... import native_evidence as evidence
from ... import native_study as native
from .tasklib import TASK_DIR

SCHEMA = "seatlab.supply-registration/v1"
TASK_NAME = "harbor/mindustry-supply"
ROLES = ("orders", "routes")
CASE_COUNT = 54
TICKET = re.compile(r"ms-[0-9a-f]{24}")
MODEL_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._:@+-]|/(?!/)){0,255}")
CREDENTIAL = re.compile(r"KEY|SECRET|TOKEN|PASSWORD|CREDENTIAL|AUTH")
REQUIRED = frozenset({"seat", "name", "skip_model_parsing", *native.NATIVE_DEFAULTS})
OPTIONAL = frozenset(
    {
        "model_name",
        "model_api_key_name",
        "model_api_format",
        "override_setup_timeout_sec",
        "env",
    }
)
CELL_FIELDS = frozenset({"ticket", "case", "wave", "orders", "routes"})
REGISTRATION_FIELDS = frozenset(
    {"schema", "task", "task_files_sha256", "cases", "teams", "cells"}
)
MAX_REGISTRATION_BYTES = 128 << 10
MAX_ROSTER_BYTES = 16 << 10
DIRECT_MODEL = "deepseek/deepseek-flash"
DIRECT_PREFIX = "examples.seatlab.supply_partners.direct:"
DIRECT_CLASSES = {
    "orders": ("SupplySender", "CurrentFirstSender"),
    "routes": ("SupplyReceiver",),
}
DIRECT_FIELDS = frozenset({"seat", "import_path", "model_name"})
DIRECT_DEFAULTS = {**native.NATIVE_DEFAULTS, "skip_model_parsing": False}


def _read(path: Path, limit: int) -> bytes:
    try:
        return evidence.read_bytes(path.parent, (path.name,), limit)
    except (evidence.Incomplete, evidence.Invalid) as error:
        raise ValueError(str(error)) from error


def _parse(payload: bytes, label: str) -> dict[str, Any]:
    try:
        return evidence.strict_object(payload, label)
    except evidence.Invalid as error:
        raise ValueError(str(error)) from error


def _pin(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _cases(value: object) -> list[int]:
    cases = [
        native.as_int(case, "case", 0, CASE_COUNT - 1)
        for case in native.as_list(value, "cases", 1, CASE_COUNT)
    ]
    native.require(len(cases) == len(set(cases)), "duplicate case")
    return cases


def _env(value: object) -> None:
    env = native.as_record(value, "participant env")
    native.require(len(env) <= 8, "too many participant env references")
    for key, reference in env.items():
        native.as_text(key, "env name", native.KEY_NAME)
        native.require(
            CREDENTIAL.search(key) is not None
            and not key.startswith("SUPPLY_")
            and reference == "${" + key + "}",
            "participant env must contain only bare credential references",
        )


def _direct_member(member: dict[str, Any], normalized: bool) -> None:
    keys = set(member)
    fields = DIRECT_FIELDS | DIRECT_DEFAULTS.keys()
    required = fields if normalized else DIRECT_FIELDS
    native.require(required <= keys <= fields, "unsupported direct participant fields")
    seat = native.as_choice(member["seat"], "direct participant seat", ROLES)
    native.as_choice(
        member["import_path"],
        "direct participant import",
        tuple(DIRECT_PREFIX + name for name in DIRECT_CLASSES[seat]),
    )
    native.require(
        member["model_name"] == DIRECT_MODEL, "direct participant model differs"
    )
    defaults = {**DIRECT_DEFAULTS, **member}
    native.check_native_defaults(defaults, "direct participant")
    native.require(
        not defaults["skip_model_parsing"], "direct participant parsing differs"
    )


def _member(value: object, normalized: bool) -> dict[str, Any]:
    member = native.as_record(value, "participant")
    if "import_path" in member:
        _direct_member(member, normalized)
        return member
    keys = set(member)
    required = REQUIRED if normalized else {"name", "seat"}
    native.require(
        required <= keys <= REQUIRED | OPTIONAL, "unsupported participant fields"
    )
    native.as_choice(member["seat"], "participant seat", ROLES)
    native.as_choice(member["name"], "stock participant name", AgentName.values())
    defaults = {**native.NATIVE_DEFAULTS, "skip_model_parsing": False, **member}
    native.check_native_defaults(defaults, "participant")
    if "model_name" in member:
        native.as_text(member["model_name"], "model_name", MODEL_NAME)
    if "model_api_key_name" in member:
        native.as_text(
            member["model_api_key_name"], "model_api_key_name", native.KEY_NAME
        )
    if "model_api_format" in member:
        native.as_text(
            member["model_api_format"], "model_api_format", native.API_FORMAT
        )
    if "override_setup_timeout_sec" in member:
        timeout = member["override_setup_timeout_sec"]
        native.require(
            type(timeout) in (int, float)
            and 0 < timeout <= 86400
            and math.isfinite(timeout),
            "invalid participant setup timeout",
        )
    if "env" in member:
        if member["name"] == "oracle" and member["env"]:
            policy = native.as_record(
                member["env"], "oracle env", frozenset({"SUPPLY_DIALECT"})
            )
            native.as_choice(policy["SUPPLY_DIALECT"], "oracle dialect", ("ABC", "BCA"))
        else:
            _env(member["env"])
    if member["name"] in {"oracle", "nop"}:
        native.require(
            not keys & {"model_name", "model_api_key_name", "model_api_format"}
            and not defaults["skip_model_parsing"],
            "model-free participant cannot set model fields",
        )
    return member


def _roster(harbor: Any, value: object, normalized: bool) -> list[dict[str, Any]]:
    members = {}
    for item in native.as_list(value, "participants", 2, 2):
        raw = _member(item, normalized)
        member = native.normalize(harbor, raw)
        _member(member, True)
        if normalized:
            native.require(evidence.same(raw, member), "participant is not normalized")
        native.require(member["seat"] not in members, "duplicate participant seat")
        members[member["seat"]] = member
    native.require(set(members) == set(ROLES), "roster must bind both seats")
    team = [members[role] for role in ROLES]
    if normalized:
        native.require(evidence.same(value, team), "roster seat order differs")
    return team


def _enroll(harbor: Any, path: Path) -> list[dict[str, Any]]:
    value = _parse(_read(path, MAX_ROSTER_BYTES), "enrollment")
    native.as_record(value, "enrollment", frozenset({"participants"}))
    return _roster(harbor, value["participants"], False)


def _coordinates(cases: list[int]) -> set[tuple[int, int, int, int]]:
    return set(product(cases, range(2), range(2), range(2)))


def _cells(cases: list[int]) -> list[dict[str, Any]]:
    cells = []
    tickets = set()
    for case, wave, orders, routes in sorted(_coordinates(cases)):
        ticket = "ms-" + secrets.token_hex(12)
        native.require(ticket not in tickets, "random ticket collision")
        tickets.add(ticket)
        cells.append(
            {
                "ticket": ticket,
                "case": case,
                "wave": wave,
                "orders": orders,
                "routes": routes,
            }
        )
    secrets.SystemRandom().shuffle(cells)
    return cells


def _validate_cells(value: object, cases: list[int]) -> None:
    expected = _coordinates(cases)
    cells = native.as_list(value, "cells", len(expected), len(expected))
    tickets = set()
    for item in cells:
        cell = native.as_record(item, "cell", CELL_FIELDS)
        ticket = native.as_text(cell["ticket"], "ticket", TICKET)
        native.require(ticket not in tickets, "duplicate registered ticket")
        tickets.add(ticket)
        coordinate = (
            native.as_int(cell["case"], "cell case", 0, CASE_COUNT - 1),
            native.as_int(cell["wave"], "wave", 0, 1),
            native.as_int(cell["orders"], "orders team", 0, 1),
            native.as_int(cell["routes"], "routes team", 0, 1),
        )
        native.require(coordinate in expected, "unexpected or repeated cell")
        expected.remove(coordinate)
    native.require(not expected, "incomplete registered matrix")


def emit(cases: list[int], first: Path, second: Path, out: Path) -> dict[str, Any]:
    cases = _cases(cases)
    harbor = native.native()
    teams = [_enroll(harbor, path) for path in (first, second)]
    return _emit(harbor, cases, teams, out)


def _request(
    harbor: Any, study: Path, cell: dict[str, Any], teams: list[list[dict[str, Any]]]
) -> dict[str, Any]:
    ticket = cell["ticket"]
    members = [teams[cell[role]][i] for i, role in enumerate(ROLES)]
    env = {"SUPPLY_CASE": str(cell["case"]), "SUPPLY_TICKET": ticket}
    return native.trial_request(
        harbor, TASK_DIR.resolve(), study.absolute() / "trials", ticket, members, env
    )


def _emit(
    harbor: Any,
    cases: list[int],
    teams: list[list[dict[str, Any]]],
    out: Path,
    *,
    sender_protocol_sha256: str | None = None,
) -> dict[str, Any]:
    cases = _cases(cases)
    teams = [_roster(harbor, team, True) for team in teams]
    native.require(len(teams) == 2, "expected two enrolled teams")
    task_dir = TASK_DIR.resolve()
    task = native.task_identity(harbor, task_dir, TASK_NAME)
    cells = _cells(cases)
    registration = {
        "schema": SCHEMA,
        "task": task,
        "task_files_sha256": native.task_files_digest(task_dir, task),
        "cases": cases,
        "teams": teams,
        "cells": cells,
    }
    if sender_protocol_sha256 is not None:
        registration["sender_protocol_sha256"] = native.as_text(
            sender_protocol_sha256, "sender protocol digest", native.DIGEST
        )
    out = out.absolute()
    configs = []
    for cell in cells:
        configs.append((cell["ticket"], _request(harbor, out, cell, teams)))
    payload = native.record_bytes(registration)
    native.require(
        len(payload) <= MAX_REGISTRATION_BYTES, "registration exceeds size limit"
    )
    out.mkdir(mode=0o700)
    (out / "configs").mkdir(mode=0o700)
    (out / "trials").mkdir(mode=0o700)
    for ticket, request in configs:
        native.write_exclusive(out / "configs" / f"{ticket}.json", request, 0o600)
    native.write_exclusive(out / "registration.json", registration, 0o400)
    return {
        "registration_sha256": _pin(payload),
        "registered_trials": len(cells),
        "launched_trials": 0,
    }


def load(study: Path, pin: str) -> dict[str, Any]:
    native.as_text(pin, "registration pin", native.DIGEST)
    payload = _read(study / "registration.json", MAX_REGISTRATION_BYTES)
    native.require(_pin(payload) == pin, "registration pin mismatch")
    record = _parse(payload, "registration")
    fields = REGISTRATION_FIELDS
    if "sender_protocol_sha256" in record:
        fields = fields | {"sender_protocol_sha256"}
        native.as_text(
            record["sender_protocol_sha256"], "sender protocol digest", native.DIGEST
        )
    native.as_record(record, "registration", fields)
    native.require(record["schema"] == SCHEMA, "registration schema differs")
    native.check_task(record["task"], TASK_NAME)
    digest = native.as_text(
        record["task_files_sha256"], "task files digest", native.DIGEST
    )
    native.require(
        native.task_files_digest(TASK_DIR, record["task"]) == digest,
        "current task files differ from the registered study",
    )
    cases = _cases(record["cases"])
    harbor = native.native()
    for roster in native.as_list(record["teams"], "teams", 2, 2):
        _roster(harbor, roster, True)
    _validate_cells(record["cells"], cases)
    return record
