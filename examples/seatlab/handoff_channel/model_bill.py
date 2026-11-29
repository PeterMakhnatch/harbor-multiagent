import argparse
import json
import re
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ... import native_evidence as e
from . import (
    aec_branch as branch,
    aec_games as games,
    aec_receipt as receipts,
    model_turn,
    turn_diff,
)

SCHEMA = "seatlab.aec-model-turns/v1"
PHASES = ("original", "branch")
type Request = tuple[str, str, int]


def usd(value: object) -> Decimal:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 40
        or not re.fullmatch(r"(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,18})?", value)
    ):
        raise e.Invalid("invalid decimal USD amount")
    return Decimal(value)


def micros(value: str) -> int:
    e.require(
        type(value) is str
        and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00", value)
        is not None,
        "expected a UTC timestamp with microsecond precision",
    )
    out = (
        datetime.fromisoformat(value) - datetime(1970, 1, 1, tzinfo=UTC)
    ) // timedelta(microseconds=1)
    e.require(0 < out < 2**63 // 1000, "timestamp outside the supported range")
    return out


def required(
    episode: e.Record, phase: str, sources: list[str] | None
) -> dict[Request, e.Record]:
    out = {}
    counter: Counter[str] = Counter()
    rows = turn_diff.decisions(episode)
    origins = ["new_call"] * len(rows) if sources is None else sources
    for d, source in zip(rows, origins, strict=True):
        if source != "new_call":
            continue
        key = (phase, d.role, counter[d.role])
        out[key] = {
            "action": d.action,
            "input_sha256": games.digest(d.wire),
            "prompt_sha256": games.digest(
                model_turn.prompt(d.wire.decode("ascii")).encode("utf8")
            ),
            "game_turn": d.global_turn,
            "seat_turn": d.local_turn,
        }
        counter[d.role] += 1
    return out


def verify(
    art: e.Record, original: e.Record, changed: e.Record, native: e.Record
) -> e.Record:
    e.require(
        art.keys()
        == {
            "schema",
            "model",
            "endpoint",
            "served_provider",
            "prices_per_token_usd",
            "original_pin",
            "branch_pin",
            "confirmed_pin",
            "turns",
        }
        and art["schema"] == SCHEMA,
        "unknown model ledger",
    )
    e.require(
        all(
            isinstance(art[k], str) and 0 < len(art[k]) <= 128
            for k in ("model", "endpoint", "served_provider")
        ),
        "invalid model route",
    )
    orig_pin = art["original_pin"]
    old = receipts.verify(original, orig_pin)
    e.require(
        old["scripted_reference"] is False,
        "original seats are marked as scripted references",
    )
    summary = branch.verify(original["episode"], orig_pin, changed, art["branch_pin"])
    final = receipts.verify(native, art["confirmed_pin"])
    e.require(
        e.same(native["episode"], changed["episode"])
        and final["scripted_reference"] is False
        and original["harbor"]["trial_id"] != native["harbor"]["trial_id"],
        "changed game not confirmed by a separate native trial",
    )
    expected = required(original["episode"], "original", None) | required(
        changed["episode"], "branch", changed["source_by_live_turn"]
    )
    bills = settled(art, expected)
    e.require(
        bills["branch"]["calls"] == sum(summary["new_calls_by_seat"].values()),
        "branch calls mismatch",
    )
    return {
        "game": old["game"],
        "profile": old["profile"],
        "seed": old["seed"],
        "model": art["model"],
        "endpoint": art["endpoint"],
        "paid": bills,
        "old_grade": old["reward"],
        "new_grade": final["reward"],
        "base_returns": old["returns"],
        "branch_returns": final["returns"],
        "move_changed": changed["edit"],
        "original_action_counts": old["actions_by_seat"],
        "branch_action_counts": final["actions_by_seat"],
        "branch_sources": dict(Counter(changed["source_by_live_turn"])),
        "new_calls_by_seat": summary["new_calls_by_seat"],
    }


def settled(art: e.Record, expected: dict[Request, e.Record]) -> dict[str, e.Record]:
    prices = art["prices_per_token_usd"]
    e.require(
        type(prices) is dict and prices.keys() == {"input", "cached_input", "output"},
        "unexpected token prices",
    )
    p, c, o = (usd(prices[k]) for k in ("input", "cached_input", "output"))
    e.require(p > 0 and o > 0 and c <= p, "invalid per-token text tariff")
    rows = art["turns"]
    e.require(
        type(rows) is list and len(rows) == len(expected) <= 100,
        "expected one charge per actual decision",
    )
    seen = set()
    tickets = set()
    hashes = set()
    counts = {k: Counter() for k in PHASES}
    costs = dict.fromkeys(PHASES, Decimal(0))
    previous: tuple[int, int, int] | None = None
    for row in rows:
        e.require(
            type(row) is dict
            and row.keys()
            == {
                "phase",
                "role",
                "ordinal",
                "action",
                "input_sha256",
                "prompt_sha256",
                "game_turn",
                "seat_turn",
                "started_utc",
                "ended_utc",
                "ticket_sha256",
                "receipt_sha256",
                "input_tokens",
                "cached_tokens",
                "output_tokens",
                "usd",
            },
            "unexpected charge fields",
        )
        phase, role, i = row["phase"], row["role"], row["ordinal"]
        key = (phase, role, i)
        e.require(
            isinstance(phase, str)
            and isinstance(role, str)
            and type(i) is int
            and key in expected
            and key not in seen,
            "duplicate, missing, or charged a reused response",
        )
        seen.add(key)
        start, end = micros(row["started_utc"]), micros(row["ended_utc"])
        e.require(start < end, "model reply predates its request")
        e.require(
            previous is None or previous[2] <= start,
            "provider intervals overlap or do not follow game order",
        )
        order = (PHASES.index(phase), row["game_turn"])
        e.require(
            previous is None or previous[:2] < order,
            "requests do not follow native turns",
        )
        previous = (*order, end)
        e.require(
            all(e.same(row[k], v) for k, v in expected[key].items()),
            "provider prompt or action does not match the native player",
        )
        ticket, receipt = row["ticket_sha256"], row["receipt_sha256"]
        e.require(
            receipts._pin(ticket)
            and receipts._pin(receipt)
            and ticket not in tickets
            and receipt not in hashes,
            "duplicate or invalid provider receipt",
        )
        tickets.add(ticket)
        hashes.add(receipt)
        n, cache, m = (
            row[k] for k in ("input_tokens", "cached_tokens", "output_tokens")
        )
        e.require(
            all(type(t) is int and 0 <= t <= 1000000 for t in (n, cache, m))
            and cache <= n
            and n > 0
            and m > 0,
            "invalid token receipt",
        )
        fee = (n - cache) * p + cache * c + m * o
        e.require(
            fee == usd(row["usd"]),
            "provider charge differs from input, cached input and output fee",
        )
        costs[phase] += fee
        counts[phase].update(
            {"calls": 1, "input_tokens": n, "cached_tokens": cache, "output_tokens": m}
        )
    return {
        phase: {
            **{
                name: counts[phase][name]
                for name in ("calls", "input_tokens", "cached_tokens", "output_tokens")
            },
            "usd": format(costs[phase], "f"),
        }
        for phase in PHASES
    }


def main() -> int:
    p = argparse.ArgumentParser(
        description="Match every paid move to a verified native game or decision branch, without contacting a model."
    )
    p.add_argument("ledger", type=Path)
    p.add_argument("original", type=Path)
    p.add_argument("branch", type=Path)
    p.add_argument("confirm", type=Path)
    p.add_argument("--pin", required=True)
    p.add_argument(
        "--otlp",
        type=Path,
        help="write a local OTLP/HTTP JSON trace of the measured provider intervals; never sends it",
    )
    a = p.parse_args()
    try:
        ledger = branch.load(a.ledger, a.pin)
        out = verify(
            ledger,
            *(
                branch.load(path, ledger[k])
                for path, k in (
                    (a.original, "original_pin"),
                    (a.branch, "branch_pin"),
                    (a.confirm, "confirmed_pin"),
                )
            ),
        )
        if a.otlp is not None:
            from . import model_spans

            with a.otlp.open("x", encoding="utf-8") as stream:
                json.dump(
                    model_spans.export(ledger, out),
                    stream,
                    separators=(",", ":"),
                    allow_nan=False,
                )
                stream.write("\n")
        print(json.dumps(out, indent=2, allow_nan=False))
        return 0
    except (
        e.Invalid,
        e.Incomplete,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        ImportError,
        IndexError,
        InvalidOperation,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
