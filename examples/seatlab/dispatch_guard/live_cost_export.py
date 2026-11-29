import argparse
import json
import sqlite3
import sys
from contextlib import closing
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from ... import native_evidence as e
from .. import capsule
from . import live, live_cost as billing, live_proof as proof, live_report


def _charge(row: sqlite3.Row, route: e.Record) -> e.Record:
    seed, sep, arm = row["id"].partition("-")
    e.require(
        sep == "-"
        and seed.isascii()
        and seed.isdecimal()
        and str(int(seed)) == seed
        and arm in live.POLICIES
        and row["leg"] in live.ROLES,
        "unregistered provider call coordinates",
    )
    e.require(
        row["model"] == route["model"] and row["provider"] == route["provider"],
        "journal changed provider routes",
    )
    item = {
        "seed": int(seed),
        "arm": arm,
        "role": row["leg"],
        "prompt_sha256": row["digest"],
        "action_sha256": None,
        "receipt_sha256": None,
        "ticket_sha256": None,
        "input_tokens": None,
        "cached_input_tokens": None,
        "output_tokens": None,
        "usd": None,
        "status": "unsettled",
    }
    if row["cost"] is None:
        e.require(row["output"] is None, "accepted output with no metered charge")
        return item
    e.require(
        row["http_status"] == 200
        and isinstance(row["receipt"], bytes)
        and len(row["receipt"]) <= 512 * 1024,
        "missing original completion receipt",
    )
    raw = json.loads(row["receipt"], parse_float=Decimal)
    usage = raw["usage"]
    e.require(
        raw["id"] == row["generation_id"]
        and isinstance(raw["id"], str)
        and bool(raw["id"]),
        "provider ticket differs",
    )
    e.require(
        raw["model"] == row["served_model"] == route["model"]
        and raw["provider"] == row["served_provider"] == route["provider_name"],
        "different model or provider served this call",
    )
    e.require(
        Decimal(str(usage["cost"])) == Decimal(row["cost"])
        and usage.get("is_byok", False) is False,
        "stored charge differs from first receipt",
    )
    details = usage.get("prompt_tokens_details") or {}
    e.require(
        not details.get("cache_write_tokens", 0)
        and not details.get("audio_tokens", 0)
        and not details.get("video_tokens", 0),
        "non-text input metering is not supported",
    )
    e.require(
        usage["total_tokens"] == usage["prompt_tokens"] + usage["completion_tokens"],
        "inconsistent total tokens",
    )
    item.update(
        receipt_sha256=sha256(row["receipt"]).hexdigest(),
        ticket_sha256=sha256(raw["id"].encode()).hexdigest(),
        input_tokens=usage["prompt_tokens"],
        cached_input_tokens=details.get("cached_tokens", 0),
        output_tokens=usage["completion_tokens"],
        usd=format(Decimal(row["cost"]), "f"),
        status="invalid",
    )
    if row["error"] is None:
        (reply,) = raw["choices"]
        e.require(
            reply["finish_reason"] == "stop"
            and reply["message"]["role"] == "assistant"
            and not reply["message"].get("tool_calls"),
            "expected a single complete text action",
        )
        first = e.strict_object(
            reply["message"]["content"].encode("utf-8"), "provider action"
        )
        e.require(
            e.same(
                first, e.strict_object(row["output"].encode("utf-8"), "journal action")
            ),
            "stored first reply differs from the provider response",
        )
        item.update(action_sha256=proof.seal(first), status="accepted")
    return item


def export(
    panel: e.Record, db: sqlite3.Connection, registration: str, instructions: e.Record
) -> e.Record:
    live_report.compare(panel)
    setting = dict(
        db.execute(
            "SELECT key,value FROM settings WHERE key IN ('route','frozen_registration')"
        )
    )
    e.require(
        proof._hex(registration) and setting.get("frozen_registration") == registration,
        "provider journal belongs to a different registration",
    )
    route = json.loads(setting["route"])
    costs = route["endpoint_pricing"]
    fields = {
        "input": "prompt",
        "cached_input": "input_cache_read",
        "output": "completion",
    }
    e.require(
        all(k in fields.values() or Decimal(str(v)) == 0 for k, v in costs.items()),
        "only a flat text-token tariff is supported",
    )
    rates = {k: format(Decimal(str(costs[v])), "f") for k, v in fields.items()}
    db.row_factory = sqlite3.Row
    rows = db.execute(
        "SELECT leg,id,digest,model,provider,http_status,error,generation_id,served_model,served_provider,cost,receipt,output FROM calls ORDER BY id,leg LIMIT 1025"
    )
    ledger = {
        "schema": billing.SCHEMA,
        "panel_sha256": proof.seal(panel),
        "instructions": instructions,
        "model": route["model"],
        "endpoint": route["provider"],
        "served_provider": route["provider_name"],
        "prices_per_token_usd": rates,
        "turns": [_charge(row, route) for row in rows],
    }
    billing.report(panel, ledger)
    return ledger


def main() -> int:
    p = argparse.ArgumentParser(
        description="Export a read-only first-attempt provider journal. No credentials or network access; never publish the original journal."
    )
    p.add_argument("panel", type=Path)
    p.add_argument("journal", type=Path)
    p.add_argument("--registration", required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    try:
        from ..seat_agent import _RULES

        rules = {role: _RULES[role] for role in live.ROLES}
        panel = e.strict_object(
            e.read_bytes(args.panel.parent, (args.panel.name,), billing.MAX),
            "native panel",
        )
        with closing(
            sqlite3.connect(
                args.journal.resolve(strict=True).as_uri() + "?mode=ro", uri=True
            )
        ) as db:
            db.execute("PRAGMA query_only=1")
            ledger = export(panel, db, args.registration, rules)
        raw = capsule.encode_view(ledger) + b"\n"
        with args.out.open("xb") as f:
            f.write(raw)
        print(
            json.dumps(
                {
                    "issued_turns": len(ledger["turns"]),
                    "sha256": sha256(raw).hexdigest(),
                }
            )
        )
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        AttributeError,
        TypeError,
        ArithmeticError,
        sqlite3.Error,
        e.Invalid,
        e.Incomplete,
    ) as err:
        print(
            f"dispatch charge export: {type(err).__name__}: cannot verify original journal",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
