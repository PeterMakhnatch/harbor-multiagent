import argparse
import sys
from collections import Counter
from pathlib import Path

from ... import native_evidence as e
from . import aec_branch as branch, aec_games as games, model_bill as bill, turn_diff

ROOT = Path(__file__).parent / "fixtures" / "real-game-branch"
BUNDLED_PIN = "sha256:9747a83aafe43eb70b221863ac5a5b6212f23d55469122ded106fc6fcb374035"
SAMPLES = {
    "visible": "speaker-listener-message",
    "hidden": "speaker-listener-neither",
    "board": "tic-tac-toe-board",
}


def sample(name: str) -> tuple[Path, str]:
    study = branch.load(ROOT / "study.json", BUNDLED_PIN)
    cell = SAMPLES[name]
    return ROOT / cell, study["files"][cell]["ledger"]


def build(directory: Path, pin: str, *, reveal: bool) -> e.Record:
    ledger = branch.load(directory / "ledger.json", pin)
    original, changed, native = (
        branch.load(directory / (stem + ".json"), ledger[k])
        for stem, k in (
            ("original", "original_pin"),
            ("branch", "branch_pin"),
            ("confirmed", "confirmed_pin"),
        )
    )
    verified = bill.verify(ledger, original, changed, native)
    old = turn_diff.decisions(original["episode"])
    new = turn_diff.decisions(changed["episode"])
    roles = games.ROLES[verified["game"]]
    groups = {}
    paid = {(row["phase"], row["game_turn"]): row for row in ledger["turns"]}
    left = {r: [s for s in old if s.role == r] for r in roles}
    right = {
        r: [
            (s, src)
            for s, src in zip(new, changed["source_by_live_turn"], strict=True)
            if s.role == r
        ]
        for r in roles
    }
    for role in roles:
        groups[role] = compare_role(left[role], right[role], paid, reveal=reveal)
    fix = changed["edit"]
    before = original["episode"]["turns"][fix["turn"]]["action"]
    return {
        "verified": verified,
        "roles": groups,
        "original_action": before,
        "include_values": reveal,
        "pins": {
            "ledger": pin,
            "original": ledger["original_pin"],
            "branch": ledger["branch_pin"],
            "confirmation": ledger["confirmed_pin"],
        },
        "source_trial": original["harbor"]["trial_id"],
        "confirmation_trial": native["harbor"]["trial_id"],
    }


def charge(row: e.Record | None) -> e.Record | None:
    if row is None:
        return None
    return {
        "usd": row["usd"],
        "input_tokens": row["input_tokens"],
        "output_tokens": row["output_tokens"],
        "elapsed_us": bill.micros(row["ended_utc"]) - bill.micros(row["started_utc"]),
    }


def compare_role(
    old: list[turn_diff.Decision],
    new: list[tuple[turn_diff.Decision, str]],
    paid: dict[tuple[str, int], e.Record],
    *,
    reveal: bool,
) -> e.Record:
    rows = []
    counts: Counter[str] = Counter()
    old_cost = bill.usd("0")
    new_cost = bill.usd("0")
    for i in range(max(len(old), len(new))):
        prev = old[i] if i < len(old) else None
        now, src = new[i] if i < len(new) else (None, "not_reached")
        before = charge(paid.get(("original", prev.global_turn))) if prev else None
        after = charge(paid.get(("branch", now.global_turn))) if now else None
        e.require(
            (prev is None) == (before is None)
            and (src == "new_call") == (after is not None),
            "payment origin differs from the two native games",
        )
        fields = (
            []
            if prev is None or now is None
            else turn_diff.changes(prev.wire, now.wire)
        )
        state = "both" if prev and now else "original_only" if prev else "branch_only"
        diff = (
            state == "both"
            and prev is not None
            and now is not None
            and prev.action != now.action
        )
        if before is not None:
            old_cost += bill.usd(before["usd"])
        if after is not None:
            new_cost += bill.usd(after["usd"])
        counts.update(
            {
                "matched": int(state == "both"),
                "input_changes": int(bool(fields)),
                "action_changes": int(diff),
                "new_calls": int(after is not None),
                "original_calls": int(before is not None),
            }
        )
        rows.append(
            {
                "seat_turn": i,
                "old_game_turn": prev.global_turn if prev else None,
                "new_game_turn": now.global_turn if now else None,
                "old_action": prev.action if prev else None,
                "new_action": now.action if now else None,
                "state": state,
                "origin": src,
                "fields": fields if reveal else [{"field": f["field"]} for f in fields],
                "original_charge": before,
                "branch_charge": after,
            }
        )
    return {
        "counts": dict(counts),
        "original_usd": format(old_cost, "f"),
        "branch_usd": format(new_cost, "f"),
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    from . import game_report_html

    p = argparse.ArgumentParser(
        description="Build a standalone, verified multi-agent branch report. No server, network requests, model calls, or Docker."
    )
    sel = p.add_mutually_exclusive_group(required=True)
    sel.add_argument("--sample", choices=tuple(SAMPLES))
    sel.add_argument(
        "--directory",
        type=Path,
        help="directory containing ledger.json, original.json, branch.json and confirmed.json",
    )
    p.add_argument(
        "--pin", help="expected ledger SHA-256, required for your own directory"
    )
    p.add_argument(
        "--include-values",
        action="store_true",
        help="opt in to including the actual changed observation values in the local HTML",
    )
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)
    if bool(a.directory) != bool(a.pin):
        p.error("supply --pin with --directory only")
    try:
        directory, pin = sample(a.sample) if a.sample else (a.directory, a.pin)
        report = build(directory, pin, reveal=a.include_values)
        html = game_report_html.render(report)
        with a.out.open("x", encoding="utf-8") as target:
            target.write(html)
        calls = sum(r["counts"]["new_calls"] for r in report["roles"].values())
        print(
            f"Wrote {a.out}: {report['verified']['game']}, {game_report_html.count(calls, 'new model call')}."
        )
        return 0
    except (
        OSError,
        e.Invalid,
        e.Incomplete,
        KeyError,
        ValueError,
        TypeError,
        IndexError,
        ImportError,
    ) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
