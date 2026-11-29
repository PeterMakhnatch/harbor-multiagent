from hashlib import sha256

from ... import native_evidence as e
from . import model_bill as bill


def attributes(values: dict[str, str | float | int]) -> list[e.Record]:
    out = []
    for key, value in values.items():
        if isinstance(value, int):
            field = {"intValue": str(value)}
        elif isinstance(value, float):
            field = {"doubleValue": value}
        else:
            field = {"stringValue": value}
        out.append({"key": key, "value": field})
    return out


def identity(label: str, size: int) -> str:
    result = sha256(label.encode("ascii")).hexdigest()[:size]
    e.require(any(c != "0" for c in result), "invalid zero trace identity")
    return result


def span(
    trace: str,
    sid: str,
    name: str,
    start: int,
    end: int,
    attrs: dict[str, str | float | int],
    parent: str | None = None,
) -> e.Record:
    data = {
        "traceId": trace,
        "spanId": sid,
        "name": name,
        "kind": 3 if parent else 1,
        "startTimeUnixNano": str(start * 1000),
        "endTimeUnixNano": str(end * 1000),
        "flags": 1,
        "status": {"code": 1},
        "attributes": attributes(attrs),
    }
    if parent is not None:
        data["parentSpanId"] = parent
    return data


def export(ledger: e.Record, verified: e.Record) -> e.Record:
    rows = ledger["turns"]
    e.require(bool(rows), "no measured intervals to export")
    pin = ledger["original_pin"] + "|" + ledger["branch_pin"]
    trace = identity(pin, 32)
    root = identity(pin + "|paid-window", 16)
    spans = []
    ids = {root}
    summary = verified["branch_sources"]
    amounts = verified["paid"]
    attrs = {
        "seatlab.game": verified["game"],
        "seatlab.interface": verified["profile"],
        "seatlab.seed": verified["seed"],
        "seatlab.grade.original": float(verified["old_grade"]),
        "seatlab.grade.branch": float(verified["new_grade"]),
        "seatlab.calls.original": amounts["original"]["calls"],
        "seatlab.calls.branch": amounts["branch"]["calls"],
        "seatlab.responses.reused": summary.get("recorded_response", 0)
        + summary.get("recorded_prefix", 0),
        "seatlab.moves.forced": summary.get("changed_action", 0),
        "seatlab.cost.usd": float(
            bill.usd(amounts["original"]["usd"]) + bill.usd(amounts["branch"]["usd"])
        ),
    }
    spans.append(
        span(
            trace,
            root,
            "seatlab paid request window",
            bill.micros(rows[0]["started_utc"]),
            bill.micros(rows[-1]["ended_utc"]),
            attrs,
        )
    )
    for r in rows:
        sid = identity(pin + "|" + r["ticket_sha256"], 16)
        e.require(sid not in ids, "duplicate trace span identifier")
        ids.add(sid)
        fields = {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": "openrouter",
            "gen_ai.request.model": ledger["model"],
            "gen_ai.usage.input_tokens": r["input_tokens"],
            "gen_ai.usage.output_tokens": r["output_tokens"],
            "gen_ai.usage.cache_read.input_tokens": r["cached_tokens"],
            "seatlab.serving.endpoint": ledger["endpoint"],
            "seatlab.serving.provider": ledger["served_provider"],
            "seatlab.phase": r["phase"],
            "seatlab.role": r["role"],
            "seatlab.game_turn": r["game_turn"],
            "seatlab.seat_turn": r["seat_turn"],
            "seatlab.cost.usd": float(bill.usd(r["usd"])),
        }
        spans.append(
            span(
                trace,
                sid,
                "chat " + ledger["model"],
                bill.micros(r["started_utc"]),
                bill.micros(r["ended_utc"]),
                fields,
                root,
            )
        )
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": attributes(
                        {
                            "service.name": "harbor-seatlab",
                            "service.namespace": "seatlab",
                        }
                    )
                },
                "scopeSpans": [
                    {
                        "scope": {
                            "name": "examples.seatlab.handoff_channel",
                            "version": "1",
                        },
                        "spans": spans,
                    }
                ],
            }
        ]
    }
