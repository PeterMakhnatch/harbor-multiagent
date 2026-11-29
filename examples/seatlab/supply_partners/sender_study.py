import hashlib
from pathlib import Path
from typing import Any

from ... import native_evidence as evidence
from ... import native_study as native
from . import registration
from .sender_decision import PILOT_CASES

CASES = PILOT_CASES
PRIMARY_TRIALS = len(CASES) * 2 * 2
PROTOCOL_FILES = (
    "supply_partners/sender_study.py",
    "supply_partners/direct.py",
    "supply_partners/sender_decision.py",
    "supply_partners/sender_run.py",
    "supply_partners/sender_evidence.py",
    "visibility/deepseek.py",
    "visibility/spend.py",
)


def _protocol_digest() -> str:
    root = Path(__file__).resolve().parent.parent
    outer = hashlib.sha256()
    for label in PROTOCOL_FILES:
        try:
            data = (root / label).read_bytes()
        except OSError as error:
            raise ValueError(f"cannot read sender protocol source {label}") from error
        digest = hashlib.sha256(data).hexdigest()
        outer.update(f"{label}\0{digest}\n".encode("ascii"))
    return "sha256:" + outer.hexdigest()


def _participant(seat: str, name: str) -> dict[str, str]:
    return {
        "seat": seat,
        "import_path": registration.DIRECT_PREFIX + name,
        "model_name": registration.DIRECT_MODEL,
    }


def _teams(harbor: Any) -> list[list[dict[str, Any]]]:
    return [
        registration._roster(
            harbor,
            [_participant("orders", sender), _participant("routes", "SupplyReceiver")],
            False,
        )
        for sender in ("SupplySender", "CurrentFirstSender")
    ]


def prepare(out: Path) -> dict[str, Any]:
    harbor = native.native()
    summary = registration._emit(
        harbor,
        list(CASES),
        _teams(harbor),
        out,
        sender_protocol_sha256=_protocol_digest(),
    )
    return {
        **summary,
        "requested_trials": PRIMARY_TRIALS,
        "excluded_trials": summary["registered_trials"] - PRIMARY_TRIALS,
    }


def _selected(
    study: Path, pin: str, harbor: Any
) -> tuple[evidence.Record, list[evidence.Record]]:
    enrolled = registration.load(study, pin)
    native.require(
        "sender_protocol_sha256" in enrolled, "sender study protocol digest missing"
    )
    native.require(
        enrolled["sender_protocol_sha256"] == _protocol_digest(),
        "sender study protocol digest differs",
    )
    native.require(enrolled["cases"] == list(CASES), "sender study cases differ")
    native.require(
        evidence.same(enrolled["teams"], _teams(harbor)), "sender study rosters differ"
    )
    task = native.task_identity(
        harbor, registration.TASK_DIR.resolve(), registration.TASK_NAME
    )
    native.require(
        evidence.same(enrolled["task"], task), "sender study task identity differs"
    )
    cells = [cell for cell in enrolled["cells"] if cell["routes"] == 0]
    native.require(
        len(cells) == PRIMARY_TRIALS, "sender study primary coverage differs"
    )
    return enrolled, cells


def selected(study: Path, pin: str) -> list[dict[str, Any]]:
    _, cells = _selected(study, pin, native.native())
    return cells


def native_config(study: Path, pin: str, cell: dict[str, Any]) -> dict[str, Any]:
    harbor = native.native()
    enrolled, cells = _selected(study, pin, harbor)
    native.require(
        any(evidence.same(cell, item) for item in cells),
        "not a primary sender study cell",
    )
    return registration._request(harbor, study, cell, enrolled["teams"])
