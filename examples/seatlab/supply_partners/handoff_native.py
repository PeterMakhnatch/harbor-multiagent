import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from uuid import uuid4

from ... import native_study as native
from ...native_evidence import Record
from . import handoff_grade, handoff_tape
from .handoff_cli import _record
from .tasklib import TASK_DIR, supply

SCHEMA = "seatlab.supply-native-confirm/v1"
ROLES = ("orders", "routes")
ARMS = ("baseline", "candidate")
PARTICIPANTS = dict(zip(ROLES, ("RecordedOrders", "RecordedRoutes"), strict=True))
PREFIX = "examples.seatlab.supply_partners.handoff_native_seats:"


def _choices(selected: list[str] | None, available: list[str], name: str) -> list[str]:
    if selected is None:
        return available
    native.require(
        bool(selected)
        and len(set(selected)) == len(selected)
        and set(selected) <= set(available),
        f"unknown or duplicate {name}",
    )
    keep = set(selected)
    return [item for item in available if item in keep]


def _cell(
    run: str,
    grade_pin: str,
    row: Record,
    turn: Record,
    arm: str,
    stocks: dict[tuple[int, int, int], Record],
) -> tuple[Record, Record | None]:
    key = {"id": row["id"], "arm": arm}
    score = row[arm]
    if score is None:
        return {**key, "unavailable": True}, None
    world = supply.Round(row["case"])
    actions = {
        "orders": {"message": turn["message"]},
        "routes": {"lane": score["lane"], "release_tick": score["release_tick"]},
    }
    views = {"orders": world.view("orders")}
    world.send(actions["orders"]["message"])
    views["routes"] = world.view("routes")
    world.route(**actions["routes"])
    request = world.request()
    ticket = "ms-" + handoff_tape.pin([run, grade_pin, key]).split(":")[1][:24]
    expectation = {
        **key,
        "ticket": ticket,
        "case": row["case"],
        "request": list(request),
        "engine": stocks[request],
        "reward": score["reward"],
        "view_pins": {role: handoff_tape.pin(views[role]) for role in ROLES},
        "action_pins": {role: handoff_tape.pin(actions[role]) for role in ROLES},
    }
    return expectation, actions


def _team(harbor, expectation: Record, actions: dict[str, Record]) -> list[Record]:
    result = []
    for role in ROLES:
        member = {
            "seat": role,
            "import_path": PREFIX + PARTICIPANTS[role],
            "kwargs": {
                "ticket": expectation["ticket"],
                "expected_view_pin": expectation["view_pins"][role],
                "action": actions[role],
            },
        }
        result.append(native.normalize(harbor, member))
    return result


def emit(
    tape: Record,
    packet: Record,
    expected_pin: str,
    out: Path,
    ids: list[str] | None,
    arms: list[str] | None,
) -> Record:
    from .registration import TASK_NAME

    native.require(handoff_tape.pin(packet) == expected_pin, "grade pin differs")
    report = handoff_grade.replay(tape, packet)
    selected = set(_choices(ids, [r["id"] for r in report["rows"]], "turn id"))
    arms = _choices(arms, list(ARMS), "receiver arm")
    turns = {row["id"]: row for row in tape["rows"]}
    stocks = {tuple(row["request"]): row["engine"] for row in packet["rows"]}
    harbor = native.native()
    task = native.task_identity(harbor, TASK_DIR, TASK_NAME)
    registration = {
        "schema": SCHEMA,
        "run": uuid4().hex,
        "tape_pin": handoff_tape.pin(tape),
        "grade_pin": expected_pin,
        "task": task,
        "task_files_pin": native.task_files_digest(TASK_DIR, task),
        "cells": [],
    }
    out = out.resolve()
    configs = {}
    for row in report["rows"]:
        if row["id"] not in selected:
            continue
        for arm in arms:
            cell, actions = _cell(
                registration["run"], expected_pin, row, turns[row["id"]], arm, stocks
            )
            registration["cells"].append(cell)
            if actions is None:
                continue
            ticket = cell["ticket"]
            native.require(ticket not in configs, "duplicate native trial ticket")
            configs[ticket] = native.trial_request(
                harbor,
                TASK_DIR,
                out / "trials",
                ticket,
                _team(harbor, cell, actions),
                {"SUPPLY_CASE": str(cell["case"]), "SUPPLY_TICKET": ticket},
            )
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    (out / "configs").mkdir(mode=0o700)
    (out / "trials").mkdir(mode=0o700)
    for ticket, config in configs.items():
        native.write_exclusive(out / "configs" / (ticket + ".json"), config, 0o444)
    native.write_exclusive(out / "registration.json", registration, 0o444)
    return {
        "registration_pin": handoff_tape.pin(registration),
        "planned": len(registration["cells"]),
        "runnable": len(configs),
        "launched_trials": 0,
    }


def collect(study: Path, pin: str) -> tuple[Record, int]:
    from .handoff_native_proof import confirm

    manifest = _record(study / "registration.json", pin)
    native.require(
        manifest.get("schema") == SCHEMA, "invalid replay registration schema"
    )
    native.require(
        native.task_files_digest(TASK_DIR, manifest["task"])
        == manifest["task_files_pin"],
        "registered task bytes differ",
    )
    cells = native.as_list(
        manifest.get("cells"),
        "native replay cells",
        1,
        handoff_grade.MAX_TURNS * len(ARMS),
    )
    rows = []
    identities = set()
    keys = set()
    tickets = set()
    for cell in cells:
        key = (cell["id"], cell["arm"])
        native.require(
            key not in keys and cell["arm"] in ARMS, "duplicate or unknown replay arm"
        )
        keys.add(key)
        if cell.get("unavailable") is True:
            rows.append({"id": cell["id"], "arm": cell["arm"], "status": "unrecorded"})
            continue
        ticket = cell["ticket"]
        native.require(
            isinstance(ticket, str)
            and len(ticket) == 27
            and ticket.startswith("ms-")
            and all(c in "0123456789abcdef" for c in ticket[3:])
            and ticket not in tickets,
            "invalid or duplicate trial ticket",
        )
        tickets.add(ticket)
        row = confirm(study / "trials" / ticket, cell, manifest["task"])
        if row["status"] == "confirmed":
            pair = {row["trial_id"], row["world_id"]}
            if len(pair) < 2 or identities & pair:
                raise ValueError("repeated native trial or world identity")
            identities.update(pair)
        rows.append(row)
    trial_root = study / "trials"
    native.require(
        trial_root.is_dir() and not trial_root.is_symlink(),
        "invalid native trial directory",
    )
    for path in trial_root.iterdir():
        native.require(
            path.name in tickets and not path.is_symlink() and path.is_dir(),
            "unregistered entry in native trial directory",
        )
    counts = Counter(row["status"] for row in rows)
    verdict = (
        "invalid"
        if counts["invalid"]
        else "complete"
        if counts["confirmed"] == len(rows)
        else "incomplete"
    )
    return {
        "schema": "seatlab.supply-native-confirm-report/v1",
        "registration_pin": pin,
        "grade_pin": manifest["grade_pin"],
        "source": "native_harbor_playback_of_recorded_actions",
        "planned": len(rows),
        "counts": dict(counts),
        "verdict": verdict,
        "rows": rows,
    }, {"invalid": 1, "complete": 0, "incomplete": 3}[verdict]


def _run_command(args) -> tuple[Record, int]:
    if args.op == "emit":
        return emit(
            _record(args.tape),
            _record(args.packet, args.grade_pin),
            args.grade_pin,
            args.out,
            args.id,
            args.arm,
        ), 0
    if args.op == "verify":
        from .handoff_native_archive import verify

        return verify(
            _record(args.tape),
            _record(args.packet),
            _record(args.archive, args.pin),
            args.pin,
        ), 0
    study = args.study.resolve(strict=True)
    if args.op == "collect":
        return collect(study, args.pin)
    if args.op == "export":
        from .handoff_native_archive import export, verify

        collection, code = collect(study, args.pin)
        if code:
            return collection, code
        archive = export(
            study, _record(study / "registration.json", args.pin), collection
        )
        archive_pin = handoff_tape.pin(archive)
        verification = verify(
            _record(args.tape, archive["tape_pin"]),
            _record(args.packet, archive["grade_pin"]),
            archive,
            archive_pin,
        )
        native.write_exclusive(args.out, archive, 0o444)
        return {"archive_pin": archive_pin, **verification}, 0
    from . import handoff_native_run as runner

    if args.op == "worklist":
        cells = runner.worklist(study, args.pin, native.parse_shard(args.shard))
        issued = len(cells)
        if args.pending:
            cells = [
                cell for cell in cells if not runner.attempted(study, cell["ticket"])
            ]
        return {
            "registration_pin": args.pin,
            "shard": args.shard,
            "registered_runnable": issued,
            "listed": len(cells),
            "cells": cells,
        }, 0
    try:
        result = runner.launch(study, args.pin, args.ticket)
    except runner.AlreadyClaimed:
        return {
            "ticket": args.ticket,
            "launched_trials": 0,
            "status": "already_claimed",
        }, 4
    return result, 0 if result["proof"]["status"] == "confirmed" else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Replay saved agent actions in ordinary Harbor trials and compare the native receipts."
    )
    ops = parser.add_subparsers(dest="op", required=True)
    register = ops.add_parser(
        "emit", help="write native configs, without starting a trial"
    )
    for name in ("tape", "packet", "out"):
        register.add_argument("--" + name, type=Path, required=True)
    register.add_argument("--grade-pin", required=True)
    register.add_argument("--id", action="append")
    register.add_argument("--arm", choices=ARMS, action="append")
    reap = ops.add_parser(
        "collect",
        help="check the original native first attempts; no model or JVM required",
    )
    publish = ops.add_parser(
        "export", help="export the original world receipts from complete first attempts"
    )
    publish.add_argument("--out", type=Path, required=True)
    for name in ("tape", "packet"):
        publish.add_argument("--" + name, type=Path, required=True)
    verify = ops.add_parser(
        "verify",
        help="verify a public archive against the saved decisions without starting a trial",
    )
    for name in ("tape", "packet", "archive"):
        verify.add_argument("--" + name, type=Path, required=True)
    verify.add_argument("--pin", required=True, help="trusted archive pin")
    work = ops.add_parser(
        "worklist", help="divide the registered tickets across non-overlapping workers"
    )
    work.add_argument("--shard", default="0/1", help="zero-based INDEX/COUNT")
    work.add_argument(
        "--pending",
        action="store_true",
        help="omit claimed tickets and existing first attempts, including unfinished attempts",
    )
    run = ops.add_parser(
        "run", help="claim one first attempt and start its native trial"
    )
    run.add_argument("--ticket", required=True)
    for command in (reap, publish, work, run):
        command.add_argument("--study", type=Path, required=True)
        command.add_argument("--pin", required=True, help="trusted registration pin")
    args = parser.parse_args()
    try:
        output, code = _run_command(args)
    except (KeyError, TypeError, ValueError, OSError) as error:
        print(f"native replay: {error}", file=sys.stderr)
        return 2
    print(json.dumps(output, ensure_ascii=True, allow_nan=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
