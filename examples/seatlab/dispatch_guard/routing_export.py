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
from . import live, live_cost_export as billing, live_proof as proof, routing


def ledger(db: sqlite3.Connection, pin: str, rules: e.Record) -> e.Record:
    settings = dict(
        db.execute(
            "SELECT key,value FROM settings WHERE key IN ('frozen_registration','route')"
        )
    )
    e.require(
        proof._hex(pin) and settings.get("frozen_registration") == pin,
        "provider records belong to a different registration",
    )
    provider = e.strict_object(settings["route"].encode(), "registered price route")
    prices = provider["endpoint_pricing"]
    fields = {
        "input": "prompt",
        "output": "completion",
        "cached_input": "input_cache_read",
    }
    e.require(
        all(k in fields.values() or Decimal(str(v)) == 0 for k, v in prices.items()),
        "unrecognized nonzero price component",
    )
    db.row_factory = sqlite3.Row
    raw = db.execute(
        "SELECT leg,id,digest,model,provider,http_status,error,generation_id,served_model,served_provider,cost,receipt,output FROM calls ORDER BY id,leg LIMIT 1025"
    )
    return {
        "instructions": rules,
        "model": provider["model"],
        "endpoint": provider["provider"],
        "served_provider": provider["provider_name"],
        "prices_per_token_usd": {
            k: format(Decimal(str(prices[v])), "f") for k, v in fields.items()
        },
        "turns": [billing._charge(row, provider) for row in raw],
    }


def collect(
    cells: Path,
    reg: e.Record,
    registration_pin: str,
    db: sqlite3.Connection,
    rules: e.Record,
) -> e.Record:
    planned = reg["cells"]
    e.require(
        type(planned) is dict
        and 2 <= len(planned) <= 512
        and set(reg["sequence"]) == set(planned)
        and len(reg["sequence"]) == len(planned),
        "invalid sequence or registered cell list",
    )
    first = next(iter(planned.values()))
    n = first["episodes"]
    condition = first["condition"]
    seeds = sorted({x["seed"] for x in planned.values()})
    slots = routing.design(seeds, n, condition)
    e.require(
        set(planned) == {f"{s}-{a}" for s, a in slots},
        "missing arm from original registration",
    )
    trials = []
    missing = []
    for seed, arm in slots:
        tag = f"{seed}-{arm}"
        settings = {"seed": seed, "arm": arm, "condition": condition, "episodes": n}
        e.require(
            e.same(planned[tag], settings),
            "mixed task conditions or wrong seed in registration",
        )
        case = cells / tag
        if case.is_dir():
            e.require(
                e.same(live.validate(case), settings),
                "staged task does not match registration",
            )
            job = live.config(case, arm, n)
            p = case / "trials" / job["trial_name"] / "result.json"
            if p.exists():
                native = e.strict_object(
                    e.read_bytes(p.parent, (p.name,), 2 << 20), "first native attempt"
                )
                if (
                    not native.get("exception_info")
                    and native.get("reward_valid") is not False
                ):
                    trials.append(proof.collect(case))
                    continue
        missing.append({"seed": seed, "arm": arm})
    out = {
        "schema": routing.SCHEMA,
        "registration_sha256": registration_pin,
        "episodes": n,
        "condition": condition,
        "seeds": seeds,
        "trials": trials,
        "missing": missing,
        "ledger": ledger(db, registration_pin, rules),
    }
    e.require(
        out["ledger"]["model"] == reg["model"]
        and out["ledger"]["endpoint"] == reg["provider"],
        "charged different model or provider",
    )
    routing.report(out)
    return out


def main() -> int:
    p = argparse.ArgumentParser(
        description="Join first-attempt native tasks and a read-only OpenRouter journal. Publish the output, never the private journal."
    )
    p.add_argument("cells", type=Path)
    p.add_argument("registration", type=Path)
    p.add_argument("journal", type=Path)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    try:
        from ..seat_agent import _RULES

        raw = e.read_bytes(a.registration.parent, (a.registration.name,), 2 << 20)
        pin = sha256(raw).hexdigest()
        reg = e.strict_object(raw, "original registration")
        with closing(
            sqlite3.connect(
                a.journal.resolve(strict=True).as_uri() + "?mode=ro", uri=True
            )
        ) as db:
            db.execute("PRAGMA query_only=1")
            data = collect(
                a.cells.resolve(strict=True),
                reg,
                pin,
                db,
                {r: _RULES[r] for r in live.ROLES},
            )
        with a.out.open("xb") as f:
            f.write(capsule.encode_view(data) + b"\n")
        print(
            json.dumps(
                {
                    "sha256": proof.seal(data),
                    "native": len(data["trials"]),
                    "missing": len(data["missing"]),
                    "charges": len(data["ledger"]["turns"]),
                }
            )
        )
        return 0
    except (
        e.Invalid,
        e.Incomplete,
        sqlite3.Error,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
