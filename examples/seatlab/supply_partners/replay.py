import hashlib
import json
import os
import re
from pathlib import Path

from ...native_evidence import Incomplete, Invalid, Record, read_bytes, strict_object
from . import panel

SCHEMA = "seatlab.supply-outcomes/v1"
SOURCE = "published_native_outcomes"
MAX_PACKET_BYTES = 256 << 10
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
PROVENANCE = ("registration_sha256", "task_files_sha256")
FIELDS = {"schema", *PROVENANCE, "cases", "rows"}


def _digest(value: object) -> None:
    if type(value) is not str or DIGEST.fullmatch(value) is None:
        raise ValueError("expected sha256:<64 lowercase hex digits>")


def _pin(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _summarize(packet: Record) -> Record:
    if set(packet) != FIELDS or packet["schema"] != SCHEMA:
        raise ValueError("invalid supply outcomes packet")
    for field in PROVENANCE:
        _digest(packet[field])
    report = panel.summarize(packet["cases"], packet["rows"], source=SOURCE)
    report["provenance"] = {field: packet[field] for field in PROVENANCE}
    return report


def _coordinate(row: Record) -> panel.Coordinate:
    return (row["receipt"]["case"], row["wave"], row["orders"], row["routes"])


def dump(
    path: Path,
    registration_sha256: str,
    task_files_sha256: str,
    cases: list[int],
    rows: list[Record],
) -> str:
    packet: Record = {
        "schema": SCHEMA,
        "registration_sha256": registration_sha256,
        "task_files_sha256": task_files_sha256,
        "cases": cases,
        "rows": rows,
    }
    _summarize(packet)
    packet["rows"] = sorted(rows, key=_coordinate)
    payload = (
        json.dumps(packet, sort_keys=True, separators=(",", ":"), allow_nan=False)
        + "\n"
    ).encode("utf-8")
    if len(payload) > MAX_PACKET_BYTES:
        raise ValueError("supply outcomes packet exceeds size limit")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(payload)
    return _pin(payload)


def _validated_packet(path: Path, pin: str) -> tuple[Record, Record]:
    _digest(pin)
    try:
        payload = read_bytes(path.parent.resolve(), (path.name,), MAX_PACKET_BYTES)
        if _pin(payload) != pin:
            raise ValueError("supply outcomes pin mismatch")
        packet = strict_object(payload, "supply outcomes packet")
    except (Incomplete, Invalid) as error:
        raise ValueError(str(error)) from error
    return packet, _summarize(packet)


def load(path: Path, pin: str) -> Record:
    _, report = _validated_packet(path, pin)
    return report
