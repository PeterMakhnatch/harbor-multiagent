"""Check published supply receipts against the frozen tape and grade offline.

The trusted archive pin attests to collection. Hashes of unpublished trial,
lock, config and reward files are commitments, not independently verified
artifacts. This does not rerun the JVM or independently verify seat playback.
"""

import hashlib
import re
from pathlib import Path

from ... import native_evidence as evidence
from ...native_evidence import Record
from . import handoff_grade, handoff_tape
from .tasklib import runtime, supply

SCHEMA = "seatlab.supply-native-archive/v1"
ARMS = ("baseline", "candidate")
PIN = re.compile(r"sha256:[a-f0-9]{64}")
RUN = re.compile(r"[a-f0-9]{12}4[a-f0-9]{3}[89ab][a-f0-9]{15}")
TURN = re.compile(r"c[0-9]{2}-w[0-3]-(ordinary|current_first)")
SOURCES = {"config", "result", "lock", "supply", "reward"}
PUBLIC_FIELDS = (
    "id",
    "arm",
    "trial_id",
    "world_id",
    "native_reward",
    "native_elapsed_ms",
    "source_sha256",
)
FIELDS = {*PUBLIC_FIELDS, "receipt_utf8"}
LIMIT = 16384


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _index(rows: list[Record]) -> dict[tuple[str, str], Record]:
    _require(
        type(rows) is list and 0 < len(rows) <= handoff_grade.MAX_ACTIONS,
        "invalid archive coverage",
    )
    result = {}
    for row in rows:
        _require(
            type(row) is dict
            and _matches(TURN, row.get("id"))
            and row.get("arm") in ARMS,
            "invalid archive coordinate",
        )
        key = (row["id"], row["arm"])
        _require(key not in result, "duplicate archive coordinate")
        result[key] = row
    _require(len(result) == 2 * len({key[0] for key in result}), "missing paired arm")
    return result


def _ticket(header: Record, key: tuple[str, str]) -> str:
    return (
        "ms-"
        + handoff_tape.pin(
            [header["run"], header["grade_pin"], {"id": key[0], "arm": key[1]}]
        )[7:31]
    )


def _header(archive: Record) -> None:
    _require(
        archive.keys()
        == {"schema", "run", "registration_pin", "tape_pin", "grade_pin", "rows"}
        and archive["schema"] == SCHEMA,
        "invalid native archive fields",
    )
    _require(
        _matches(RUN, archive["run"])
        and all(
            _matches(PIN, archive[k])
            for k in ("registration_pin", "tape_pin", "grade_pin")
        ),
        "invalid native archive identifiers",
    )


def _check_row(
    row: Record,
    key: tuple[str, str],
    expected: Record,
    header: Record,
    identities: set[str],
) -> None:
    _require(row.keys() == FIELDS, "invalid native archive row fields")
    _require(
        type(row["native_elapsed_ms"]) is int and row["native_elapsed_ms"] >= 0,
        "invalid native trial duration",
    )
    for name in ("trial_id", "world_id"):
        identity = row[name]
        _require(
            evidence.canonical_uuid(identity, version=4) and identity not in identities,
            "invalid or repeated native identity",
        )
        identities.add(identity)
    hashes = row["source_sha256"]
    _require(
        type(hashes) is dict
        and hashes.keys() == SOURCES
        and all(_matches(PIN, p) for p in hashes.values()),
        "invalid native source hashes",
    )
    text = row["receipt_utf8"]
    _require(type(text) is str and len(text) <= LIMIT, "invalid receipt text")
    data = text.encode("utf-8", errors="strict")
    _require(
        len(data) <= LIMIT and _sha(data) == hashes["supply"],
        "native receipt hash differs",
    )
    try:
        receipt = evidence.strict_object(data, "native receipt")
    except evidence.Invalid as error:
        raise ValueError(str(error)) from error
    reward = supply.score_request(
        expected["case"], expected["request"], expected["engine"]
    )
    wanted = {
        "schema": "mindustry.supply-run/v1",
        "ticket": _ticket(header, key),
        "run": row["world_id"],
        "case": expected["case"],
        "engine_sha256": runtime.ENGINE_SHA256,
        "request": expected["request"],
        "engine": expected["engine"],
        "reward": reward,
    }
    _require(
        evidence.same(receipt, wanted),
        "native receipt differs from registered delivery",
    )
    _require(
        evidence.same(expected["reward"], reward)
        and evidence.same(row["native_reward"], reward),
        "native binary reward differs",
    )


def export(study: Path, manifest: Record, collection: Record) -> Record:
    registration_pin = handoff_tape.pin(manifest)
    _require(
        manifest.get("schema") == "seatlab.supply-native-confirm/v1",
        "invalid native registration schema",
    )
    _require(
        collection.get("schema") == "seatlab.supply-native-confirm-report/v1"
        and collection.get("source") == "native_harbor_playback_of_recorded_actions",
        "invalid native collection schema",
    )
    _require(
        collection.get("verdict") == "complete"
        and collection.get("registration_pin") == registration_pin
        and collection.get("grade_pin") == manifest["grade_pin"],
        "collection is incomplete or has different pins",
    )
    cells, confirmed = _index(manifest["cells"]), _index(collection["rows"])
    _require(
        cells.keys() == confirmed.keys()
        and evidence.same(collection.get("planned"), len(cells))
        and evidence.same(collection.get("counts"), {"confirmed": len(cells)}),
        "collection coverage differs",
    )
    archive = {
        "schema": SCHEMA,
        "run": manifest["run"],
        "registration_pin": registration_pin,
        "tape_pin": manifest["tape_pin"],
        "grade_pin": manifest["grade_pin"],
        "rows": [],
    }
    _header(archive)
    identities: set[str] = set()
    for key, cell in cells.items():
        row = confirmed[key]
        ticket = _ticket(archive, key)
        _require(
            cell.get("ticket") == row.get("ticket") == ticket
            and row.get("status") == "confirmed"
            and row.get("stocks_matched") is True
            and "unavailable" not in cell,
            "unconfirmed native cell",
        )
        _require(
            type(cell["case"]) is int and key[0].startswith(f"c{cell['case']:02d}-"),
            "native case differs from coordinate",
        )
        try:
            data = evidence.read_bytes(
                study / "trials" / ticket, ("verifier", "supply.json"), LIMIT
            )
        except (evidence.Incomplete, evidence.Invalid) as error:
            raise ValueError("confirmed supply receipt is unavailable") from error
        public = {name: row[name] for name in PUBLIC_FIELDS}
        public["receipt_utf8"] = data.decode("utf-8", errors="strict")
        _check_row(public, key, cell, archive, identities)
        archive["rows"].append(public)
    return archive


def verify(tape: Record, packet: Record, archive: Record, archive_pin: str) -> Record:
    _require(handoff_tape.pin(archive) == archive_pin, "trusted archive pin differs")
    _header(archive)
    _require(
        archive["tape_pin"] == handoff_tape.pin(tape) == packet.get("tape_sha256")
        and archive["grade_pin"] == handoff_tape.pin(packet),
        "archive tape or grade pin differs",
    )
    report = handoff_grade.replay(tape, packet)
    turns = report["rows"]
    _require(report["paired"] == report["total"], "grade does not cover both arms")
    rows = _index(archive["rows"])
    _require(
        rows.keys() == {(turn["id"], arm) for turn in turns for arm in ARMS},
        "archive does not cover the full frozen tape",
    )
    stocks = {tuple(row["request"]): row["engine"] for row in packet["rows"]}
    identities: set[str] = set()
    scores = dict.fromkeys(ARMS, 0)
    seen = 0
    for turn in turns:
        for arm in ARMS:
            score = turn[arm]
            case = turn["case"]
            request = (
                supply.Round(case).request()[0],
                score["lane"],
                score["release_tick"],
            )
            expected = {
                "case": case,
                "request": list(request),
                "engine": stocks[request],
                "reward": score["reward"],
            }
            key = (turn["id"], arm)
            row = rows[key]
            _check_row(row, key, expected, archive, identities)
            scores[arm] += row["native_reward"]
            seen += 1
    _require(seen == 2 * len(turns) == len(rows), "native trial count differs")
    _require(
        scores == {arm: report[arm + "_wins"] for arm in ARMS},
        "native scores differ from grade",
    )
    return {
        "verified": True,
        "full_trials": seen,
        "native_score": scores,
        "distinct_physical_requests": len(stocks),
    }
