import asyncio
import os
from pathlib import Path

from ... import native_evidence as evidence
from ... import native_study as native
from ...native_evidence import Record
from . import handoff_tape
from .handoff_cli import _record
from .handoff_native import ROLES, SCHEMA, _team
from .handoff_native_proof import TICKET, confirm
from .tasklib import TASK_DIR


class AlreadyClaimed(ValueError):
    pass


def attempted(study: Path, ticket: str) -> bool:
    native.as_text(ticket, "ticket", TICKET)
    return os.path.lexists(study / "trials" / ticket) or os.path.lexists(
        study / (ticket + ".first-attempt")
    )


def _registered(study: Path, pin: str) -> Record:
    manifest = _record(study / "registration.json", pin)
    native.require(
        manifest.get("schema") == SCHEMA, "invalid replay registration schema"
    )
    native.require(
        native.task_files_digest(TASK_DIR, manifest["task"])
        == manifest["task_files_pin"],
        "registered task bytes differ",
    )
    return manifest


def worklist(study: Path, pin: str, shard: tuple[int, int]) -> list[Record]:
    manifest = _registered(study, pin)
    offset, count = shard
    native.require(0 <= offset < count <= native.MAX_SHARDS, "invalid worklist shard")
    return [
        {key: cell[key] for key in ("ticket", "id", "arm")}
        for i, cell in enumerate(manifest["cells"])
        if i % count == offset and "ticket" in cell
    ]


def _request(study: Path, manifest: Record, ticket: str) -> tuple[Record, Record]:
    native.as_text(ticket, "ticket", TICKET)
    cell = next((row for row in manifest["cells"] if row.get("ticket") == ticket), None)
    if cell is None:
        raise ValueError("ticket not registered for a native replay")
    try:
        raw = evidence.read_bytes(study, ("configs", ticket + ".json"), 65536)
        issued = evidence.strict_object(raw, "issued native configuration")
        seats = evidence.seat_map(
            issued.get("participants"), "issued native replay", ROLES
        )
    except (evidence.Incomplete, evidence.Invalid) as error:
        raise ValueError(str(error)) from error
    actions = {role: seats[role]["kwargs"]["action"] for role in ROLES}
    native.require(
        all(handoff_tape.pin(actions[r]) == cell["action_pins"][r] for r in ROLES),
        "issued replay actions differ",
    )
    harbor = native.native()
    expected = native.trial_request(
        harbor,
        TASK_DIR,
        study / "trials",
        ticket,
        _team(harbor, cell, actions),
        {"SUPPLY_CASE": str(cell["case"]), "SUPPLY_TICKET": ticket},
    )
    native.require(
        evidence.same(expected, issued), "issued config differs from registration"
    )
    return expected, cell


def claim(study: Path, pin: str, ticket: str) -> None:
    native.as_text(ticket, "ticket", TICKET)
    if os.path.lexists(study / "trials" / ticket):
        raise AlreadyClaimed("a native attempt already exists for this ticket")
    try:
        native.write_exclusive(
            study / (ticket + ".first-attempt"),
            {"registration_pin": pin, "ticket": ticket},
            0o600,
        )
    except FileExistsError:
        raise AlreadyClaimed("a worker already claimed this first attempt") from None


def launch(study: Path, pin: str, ticket: str) -> Record:
    from .sender_run import _native_run

    study = study.resolve(strict=True)
    manifest = _registered(study, pin)
    request, cell = _request(study, manifest, ticket)
    claim(study, pin, ticket)
    result = asyncio.run(_native_run(request))
    proof = confirm(study / "trials" / ticket, cell, manifest["task"])
    return {
        "ticket": ticket,
        "source": "frozen_action_replay",
        **result,
        "proof": proof,
    }
