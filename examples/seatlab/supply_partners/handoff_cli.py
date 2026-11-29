import argparse
import json
from pathlib import Path
from typing import Any

from ... import native_evidence, native_study

_MAX_BYTES = 4 << 20
_EXIT = {"no_regression": 0, "regression": 1, "incomplete": 3}


def add_commands(parent: argparse.ArgumentParser) -> None:
    sub = parent.add_subparsers(dest="operation", required=True)
    plan = sub.add_parser("plan", help="register the sender cases and repeats")
    plan.add_argument("--case", dest="cases", action="append", type=int)
    plan.add_argument("--repeats", type=int, default=2)
    requests = sub.add_parser("requests", help="export only what each seat may see")
    source = requests.add_mutually_exclusive_group(required=True)
    source.add_argument("--plan", type=Path)
    source.add_argument("--tape", type=Path)
    freeze = sub.add_parser("freeze", help="save sender messages without filling gaps")
    freeze.add_argument("--plan", type=Path, required=True)
    freeze.add_argument("--answers", type=Path, required=True)
    grade = sub.add_parser("grade", help="score baseline and candidate deliveries")
    grade.add_argument("--baseline", type=Path, required=True)
    grade.add_argument("--candidate", type=Path, required=True)
    check = sub.add_parser("check", help="regrade the recorded deliveries without Java")
    check.add_argument("--packet", type=Path, required=True)
    check.add_argument("--detail", action="store_true", help="include individual cases")
    compare = sub.add_parser(
        "compare", help="test new decisions against a saved reference arm"
    )
    compare.add_argument(
        "--reference", type=Path, required=True, help="previous grade packet"
    )
    compare.add_argument(
        "--reference-arm", choices=("baseline", "candidate"), required=True
    )
    compare.add_argument("--candidate", type=Path, required=True)
    witness = sub.add_parser(
        "witness", help="explain the first loss or a selected decision"
    )
    witness.add_argument("--packet", type=Path, required=True)
    witness.add_argument("--id", dest="turn_id")
    guard = sub.add_parser(
        "guard",
        help="compare raw and timing-assisted actions without changing their lane",
    )
    guard.add_argument("--reference", type=Path, required=True)
    guard.add_argument(
        "--reference-arm", choices=("baseline", "candidate"), required=True
    )
    advise = sub.add_parser(
        "deadline",
        help="check a proposed release using only the receiver's visible layout",
    )
    advise.add_argument("--lanes", nargs=3, required=True, metavar="MATERIAL")
    advise.add_argument("--lane", type=int, required=True)
    advise.add_argument("--release-tick", type=int, required=True)
    recapture = sub.add_parser(
        "recapture", help="check the shipped stock table against the actual JVM"
    )
    recapture.add_argument("--seed", type=int, default=20261129)
    for command in (grade, compare, guard):
        command.add_argument("--engine", choices=("table", "jvm"), default="table")
    for command in (grade, check, compare, guard, witness):
        command.add_argument("--tape", type=Path, required=True)
    for command in (plan, freeze, grade, compare, guard):
        command.add_argument("--out", type=Path, required=True, help="new output file")
    for command in (requests, freeze, grade, check, compare, guard, witness):
        command.add_argument(
            "--pin",
            required=True,
            help="trusted content hash of the source plan, tape, or grade packet",
        )


def _body(path: Path) -> bytes:
    try:
        return native_evidence.read_bytes(
            path.parent.resolve(), (path.name,), _MAX_BYTES
        )
    except (native_evidence.Incomplete, native_evidence.Invalid) as error:
        raise ValueError(str(error)) from error


def _record(path: Path, expected: str | None = None) -> dict[str, Any]:
    from .handoff_tape import pin

    try:
        record = native_evidence.strict_object(_body(path), path.name)
    except native_evidence.Invalid as error:
        raise ValueError(str(error)) from error
    if expected is not None and pin(record) != expected:
        raise ValueError(f"{path.name}: content pin mismatch")
    return record


def _answers(path: Path) -> list[dict[str, Any]]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate answer key")
        return result

    try:
        answers = json.loads(_body(path).decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeError, RecursionError) as error:
        raise ValueError("invalid answer JSON") from error
    if not isinstance(answers, list) or len(answers) > 54 * 4 * 2:
        raise ValueError("answers must be a bounded JSON array")
    return answers


def _save(path: Path, record: dict[str, Any]) -> dict[str, str]:
    from .handoff_tape import pin

    digest = pin(record)
    native_study.write_exclusive(path, record, 0o600)
    return {"file": str(path), "pin": digest}


def _table():
    from . import handoff_physics

    return handoff_physics.StockTable(
        _record(handoff_physics.TABLE), handoff_physics.TABLE_PIN
    )


def _observers(engine: str):
    from .tasklib import runtime

    if engine == "jvm":
        return runtime.run_batch
    return _table().batch


def execute(args: argparse.Namespace) -> int:
    from . import handoff_grade, handoff_tape
    from .sender_decision import PILOT_CASES

    code = 0
    result: Any
    if args.operation == "plan":
        cases = sorted(args.cases) if args.cases is not None else list(PILOT_CASES)
        result = _save(args.out, handoff_tape.plan(cases, args.repeats))
    elif args.operation == "requests":
        if args.plan is not None:
            result = handoff_tape.sender_requests(_record(args.plan, args.pin))
        else:
            result = handoff_tape.receiver_requests(_record(args.tape, args.pin))
    elif args.operation == "freeze":
        plan = _record(args.plan, args.pin)
        result = _save(args.out, handoff_tape.freeze(plan, _answers(args.answers)))
    elif args.operation == "grade":
        tape = _record(args.tape, args.pin)
        packet = handoff_grade.grade(
            tape,
            _answers(args.baseline),
            _answers(args.candidate),
            run_batch=_observers(args.engine),
        )
        result = {**_save(args.out, packet), "engine": args.engine}
    elif args.operation in ("compare", "guard"):
        from . import handoff_reference

        tape = _record(args.tape)
        reference = _record(args.reference, args.pin)
        edits = {}
        if args.operation == "guard":
            from . import handoff_deadline

            handoff_grade.replay(tape, reference)
            candidates, changes = handoff_deadline.apply(
                tape,
                reference[args.reference_arm],
                deadlines=handoff_deadline.Deadlines(_table()),
            )
            edits = {"assistance": "deadline_only", "changes": changes}
        else:
            candidates = _answers(args.candidate)
        packet, stats = handoff_reference.compare(
            tape,
            reference,
            candidates,
            reference_arm=args.reference_arm,
            run_batch=_observers(args.engine),
        )
        result = {
            **_save(args.out, packet),
            **stats,
            **edits,
            "engine": args.engine,
            "reference_pin": args.pin,
        }
    elif args.operation == "deadline":
        from .handoff_deadline import Deadlines

        result = Deadlines(_table()).project(args.lanes, args.lane, args.release_tick)
    elif args.operation == "witness":
        from . import handoff_reference

        result = handoff_reference.witness(
            _record(args.tape), _record(args.packet, args.pin), turn_id=args.turn_id
        )
    elif args.operation == "recapture":
        from . import handoff_physics
        from .tasklib import runtime

        stock = handoff_physics.capture(run_batch=runtime.run_batch, seed=args.seed)
        actual = handoff_tape.pin(stock)
        if actual != handoff_physics.TABLE_PIN:
            raise ValueError(
                f"live Mindustry stocks do not match the shipped table: {actual}"
            )
        result = {
            "verified_actions": len(handoff_physics.coordinates()),
            "stock_pin": actual,
            "seed": args.seed,
        }
    else:
        assert args.operation == "check"
        packet = _record(args.packet, args.pin)
        report = handoff_grade.replay(_record(args.tape), packet)
        result = (
            report
            if args.detail
            else {k: v for k, v in report.items() if not isinstance(v, list)}
        )
        code = _EXIT[report["verdict"]]
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return code
