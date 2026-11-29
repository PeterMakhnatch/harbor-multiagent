import hashlib
import json
from itertools import product

from .tasklib import TASK_DIR, supply

PLAN_SCHEMA = "seatlab.supply-handoff-plan/v1"
TAPE_SCHEMA = "seatlab.supply-handoff-tape/v1"
PROTOCOL = "seatlab.supply-handoff-host/v1"
RULE = "Name the current order first. If it changed, name what it replaced."
SENDERS = ("ordinary", "current_first")
_WRAPPERS = {
    "orders": 'Return only the JSON action object for /send: {"message": "..."}.',
    "routes": 'Return only the JSON action object for /route: {"lane": <index>, "release_tick": <tick>}.',
}
_WORLD_FILES = (
    "task.toml",
    "environment/supply.py",
    "environment/world.py",
    "environment/runtime.py",
    "environment/SupplyLine.java",
    "environment/Dockerfile",
    "environment/docker-compose.yaml",
)


def pin(value: object) -> str:
    payload = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _instruction(role: str) -> str:
    return (TASK_DIR / "instructions" / f"{role}.md").read_text(encoding="utf-8")


def _source() -> dict:
    return {
        "protocol": PROTOCOL,
        "orders": pin(
            {
                "instruction": _instruction("orders"),
                "wrapper": _WRAPPERS["orders"],
                "rules": dict(zip(SENDERS, ("", RULE), strict=True)),
            }
        ),
        "routes": pin(
            {"instruction": _instruction("routes"), "wrapper": _WRAPPERS["routes"]}
        ),
        "world": pin(
            {
                name: "sha256:"
                + hashlib.sha256((TASK_DIR / name).read_bytes()).hexdigest()
                for name in _WORLD_FILES
            }
        ),
    }


def plan(cases: list[int], repeats: int) -> dict:
    if (
        type(cases) is not list
        or not 1 <= len(cases) <= supply.CASE_COUNT
        or any(
            type(case) is not int or not 0 <= case < supply.CASE_COUNT for case in cases
        )
        or cases != sorted(set(cases))
        or type(repeats) is not int
        or not 1 <= repeats <= 4
    ):
        raise ValueError("expected sorted unique public cases and 1..4 repeats")
    return {
        "schema": PLAN_SCHEMA,
        "source": _source(),
        "cases": cases.copy(),
        "repeats": repeats,
        "senders": list(SENDERS),
    }


def _checked_plan(value: dict) -> dict:
    if type(value) is not dict or value.keys() != {
        "schema",
        "source",
        "cases",
        "repeats",
        "senders",
    }:
        raise ValueError("invalid handoff plan fields")
    expected = plan(value["cases"], value["repeats"])
    if value != expected:
        raise ValueError("invalid or stale handoff plan protocol")
    return expected


def _coordinates(value: dict) -> list[dict]:
    return [
        {
            "id": f"c{case:02d}-w{wave}-{sender}",
            "case": case,
            "wave": wave,
            "sender": sender,
        }
        for case, wave, sender in product(
            value["cases"], range(value["repeats"]), SENDERS
        )
    ]


def _prompt(instruction: str, role: str, view: dict, rule: str = "") -> str:
    payload = json.dumps(
        view, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return "\n\n".join(
        part
        for part in (instruction, rule, "GET /view:\n" + payload, _WRAPPERS[role])
        if part
    )


def sender_requests(plan: dict) -> list[dict]:
    coordinates = _coordinates(_checked_plan(plan))
    instruction = _instruction("orders")
    return [
        {
            "id": row["id"],
            "prompt": _prompt(
                instruction,
                "orders",
                supply.Round(row["case"]).view("orders"),
                RULE if row["sender"] == "current_first" else "",
            ),
        }
        for row in coordinates
    ]


def freeze(plan: dict, answers: list[dict]) -> dict:
    checked = _checked_plan(plan)
    coordinates = _coordinates(checked)
    if type(answers) is not list or len(answers) > len(coordinates):
        raise ValueError("invalid handoff answers")
    known = {row["id"]: row["case"] for row in coordinates}
    messages = {}
    for answer in answers:
        if type(answer) is not dict or answer.keys() != {"id", "message"}:
            raise ValueError("invalid sender answer fields")
        request_id = answer["id"]
        if (
            type(request_id) is not str
            or request_id not in known
            or request_id in messages
        ):
            raise ValueError("unknown or duplicate sender answer ID")
        message = answer["message"]
        supply.Round(known[request_id]).send(message)
        messages[request_id] = message
    rows = [{**row, "message": messages.get(row["id"])} for row in coordinates]
    return {
        "schema": TAPE_SCHEMA,
        "plan": checked,
        "plan_sha256": pin(checked),
        "rows": rows,
        "rows_sha256": pin(rows),
    }


def verify_tape(tape: dict) -> list[dict]:
    if (
        type(tape) is not dict
        or tape.keys() != {"schema", "plan", "plan_sha256", "rows", "rows_sha256"}
        or tape["schema"] != TAPE_SCHEMA
    ):
        raise ValueError("invalid handoff tape fields or schema")
    checked = _checked_plan(tape["plan"])
    if tape["plan_sha256"] != pin(checked):
        raise ValueError("handoff plan pin mismatch")
    coordinates = _coordinates(checked)
    rows = tape["rows"]
    if type(rows) is not list or len(rows) != len(coordinates):
        raise ValueError("invalid handoff tape coverage")
    result = []
    for row, expected in zip(rows, coordinates, strict=True):
        if type(row) is not dict or row.keys() != {
            "id",
            "case",
            "wave",
            "sender",
            "message",
        }:
            raise ValueError("invalid handoff row fields")
        if any(
            type(row[key]) is not type(value) or row[key] != value
            for key, value in expected.items()
        ):
            raise ValueError("invalid, repeated or reflected handoff coordinate")
        message = row["message"]
        if message is not None:
            supply.Round(expected["case"]).send(message)
        result.append({**expected, "message": message})
    if tape["rows_sha256"] != pin(result):
        raise ValueError("handoff rows pin mismatch")
    return result


def receiver_requests(tape: dict) -> list[dict]:
    rows = verify_tape(tape)
    instruction = _instruction("routes")
    requests = []
    for row in rows:
        if row["message"] is None:
            continue
        round_ = supply.Round(row["case"])
        round_.send(row["message"])
        requests.append(
            {
                "id": row["id"],
                "prompt": _prompt(instruction, "routes", round_.view("routes")),
            }
        )
    return requests
