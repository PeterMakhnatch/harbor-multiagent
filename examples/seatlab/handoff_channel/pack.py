import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any

from ... import native_evidence as evidence
from . import native, splits
from .limits import Panel
from .panel import packet

SCHEMA = "seatlab.dispatch-harbor-pack/v1"
SIDES = ("train", "holdout")
ARMS = ("fresh", "silent")
FILES = (
    "environment/Dockerfile",
    "environment/docker-compose.yaml",
    "environment/player/Dockerfile",
    "environment/seatworld.py",
    "environment/serve.py",
    "instructions/dispatch.md",
    "instructions/inventory.md",
    "solution/solve.sh",
    "task.toml",
    "tests/score.py",
    "tests/test.sh",
)
SCENARIO = "environment/scenario.json"
LIMIT = 128 * 1024


def _digest(data: bytes) -> str:
    return "sha256:" + sha256(data).hexdigest()


def template() -> dict[str, bytes]:
    return {
        n: evidence.read_bytes(native._DISPATCH, Path(n).parts, LIMIT) for n in FILES
    }


def scenario(seed: int, arm: str) -> evidence.Record:
    return {
        "schema": "seatlab.scenario/v1",
        "episodes": 1,
        "condition": arm,
        "seed": seed,
    }


def _world(seed: int, arm: str) -> tuple[int, int]:
    cls, verifier, _ = native._dispatch_sources()
    w = cls(scenario(seed, arm))
    w.submit("inventory", {"rows": w.view("inventory")["cases"]})
    row = w.view("dispatch")["cases"][0]
    if row["pooled_available"] is not None or [
        m["revision"] for m in row["messages"]
    ] != ([2] if arm == "fresh" else []):
        raise ValueError("stock world changed the receiver's observation")
    utilities, messages = row["utilities"], row["messages"]
    candidates = messages[0]["available"] if messages else utilities
    w.submit(
        "dispatch",
        {"rows": [{"id": 0, "bay": max(candidates, key=utilities.__getitem__)}]},
    )
    scored = verifier(w.evidence())
    if scored["episodes"] != 1:
        raise ValueError("each native trial must have one independent decision")
    return scored["optimal"], len(messages)


def manifest(variant: str, files: dict[str, bytes]) -> evidence.Record:
    study = native.dispatch_study()
    train = splits.native(study, "dispatch", variant)
    rows: list[evidence.Record] = []
    for c in study.panel.cases:
        seed = int(c.label.removeprefix("dispatch-"))
        key = (
            "order-"
            + sha256(f"dispatch-harbor-pack/v1:{seed}".encode()).hexdigest()[:16]
        )
        result = {a: _world(seed, a)[0] for a in ARMS}
        if result["fresh"] != 1:
            raise ValueError("stock reference team cannot ship this order")
        rows.append(
            {
                "key": key,
                "seed": seed,
                "side": "train" if c.label in train else "holdout",
                "reference": result,
            }
        )
    if len(rows) != 144 or len({r["key"] for r in rows}) != len(rows):
        raise ValueError("dispatch panel size or task key collision")
    ceilings, controls = {}, {}
    for side in SIDES:
        p = Panel(
            [c for c in study.panel.cases if (c.label in train) == (side == "train")]
        )
        ceilings[side] = {
            "worlds": len(p.cases),
            "solo_best": p.best(1).score,
            "team_best": p.joint().score,
        }
        controls[side] = {
            arm: sum(r["reference"][arm] for r in rows if r["side"] == side)
            for arm in ARMS
        }
    return {
        "schema": SCHEMA,
        "split": variant,
        "task": "harbor/dispatch-handoff",
        "base_files": {k: _digest(v) for k, v in files.items()},
        "ceilings": ceilings,
        "reference": controls,
        "worlds": sorted(rows, key=lambda r: r["key"]),
    }


def _dir(path: Path, names: set[str]) -> None:
    if (
        path.is_symlink()
        or not path.is_dir()
        or {p.name for p in path.iterdir()} != names
    ):
        raise ValueError(f"wrong dataset entries: {path}")


def _publish(path: Path, data: bytes, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as out:
        out.write(data)
    path.chmod(0o755 if executable else 0o644)


def create(root: Path, variant: str) -> evidence.Record:
    if root.resolve().is_relative_to(Path(__file__).resolve().parents[3]):
        raise ValueError("export to a new directory outside the checkout")
    files = template()
    m = manifest(variant, files)
    root.mkdir(mode=0o700)
    for row in m["worlds"]:
        for arm in ARMS:
            task = root / row["side"] / arm / row["key"]
            for name, content in files.items():
                _publish(task / name, content, name.endswith(".sh"))
            _publish(task / SCENARIO, packet(scenario(row["seed"], arm)) + b"\n")
    raw = packet(m) + b"\n"
    _publish(root / "pack.json", raw)
    return {
        "pack_sha256": _digest(raw),
        "native_tasks": len(m["worlds"]) * len(ARMS),
        "worlds": len(m["worlds"]),
        "reference": m["reference"],
        "ceilings": m["ceilings"],
    }


def verified(root: Path, pin: str | None) -> tuple[evidence.Record, str]:
    raw = evidence.read_bytes(root, ("pack.json",), LIMIT)
    actual = _digest(raw)
    if pin is not None and pin != actual:
        raise ValueError("pack does not match the expected commitment")
    given = evidence.strict_object(raw, "Dispatch dataset pack")
    files = template()
    variant = given.get("split")
    if type(variant) is not str or variant not in ("balanced", "shortcut"):
        raise ValueError("unknown Dispatch dataset split")
    m = manifest(variant, files)
    if raw != packet(m) + b"\n":
        raise ValueError(
            "dataset manifest does not match the stock panel, split and task bytes"
        )
    _dir(root, {"pack.json", *SIDES})
    layout: dict[Path, set[str]] = {}
    for filename in (*FILES, SCENARIO):
        p = Path(filename)
        for i in range(len(p.parts)):
            layout.setdefault(Path(*p.parts[:i]), set()).add(p.parts[i])
    for side in SIDES:
        _dir(root / side, set(ARMS))
        keys = {r["key"] for r in m["worlds"] if r["side"] == side}
        for a in ARMS:
            _dir(root / side / a, keys)
    for row in m["worlds"]:
        for arm in ARMS:
            task = root / row["side"] / arm / row["key"]
            for folder, names in layout.items():
                _dir(task / folder, names)
            for name, expected in (
                *files.items(),
                (SCENARIO, packet(scenario(row["seed"], arm)) + b"\n"),
            ):
                target = task / name
                data = evidence.read_bytes(task, Path(name).parts, LIMIT)
                if data != expected or bool(
                    target.stat().st_mode & 0o111
                ) != name.endswith(".sh"):
                    raise ValueError(
                        f"changed native task file: {row['side']}/{arm}/{row['key']}/{name}"
                    )
    return m, actual


def smoke(rows: list[evidence.Record]) -> list[evidence.Record]:
    ordered = sorted(rows, key=lambda r: r["key"])
    first = ordered[0]
    return [
        first,
        next(
            (
                r
                for r in ordered[1:]
                if r["reference"]["silent"] != first["reference"]["silent"]
            ),
            ordered[1],
        ),
    ]


def job(
    root: Path, m: evidence.Record, side: str, arm: str, jobs: Path, subset: bool
) -> evidence.Record:
    if side not in SIDES or arm not in ARMS:
        raise ValueError("unknown dataset side or delivery condition")
    if jobs.resolve().is_relative_to(root.resolve()):
        raise ValueError("put Harbor results outside the verified pack")
    folder = root.resolve() / side / arm
    rows = [r for r in m["worlds"] if r["side"] == side]
    participants = [{"seat": s, "name": "oracle"} for s in ("inventory", "dispatch")]
    cfg: dict[str, Any] = {
        "schema_version": 1,
        "participants": participants,
        "n_attempts": 1,
        "n_concurrent_trials": 1,
        "retry": {"max_retries": 0},
        "jobs_dir": str(jobs.resolve()),
        "environment": {"type": "docker", "delete": True},
        "verifier": {"disable": False},
    }
    if subset:
        cfg["tasks"] = [{"path": str(folder / r["key"])} for r in smoke(rows)]
    else:
        cfg["datasets"] = [{"path": str(folder)}]
    return cfg


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Export and check a portable two-seat Harbor dataset. This command never launches a trial."
    )
    ops = p.add_subparsers(dest="op", required=True)
    build = ops.add_parser("build")
    build.add_argument("out", type=Path)
    build.add_argument("--split", choices=("balanced", "shortcut"), default="balanced")
    check = ops.add_parser("check")
    emit = ops.add_parser("job")
    for cmd in (check, emit):
        cmd.add_argument("pack", type=Path)
        cmd.add_argument("--pin")
    emit.add_argument("--side", choices=SIDES, required=True)
    emit.add_argument("--delivery", choices=ARMS, required=True)
    emit.add_argument("--jobs-dir", type=Path, required=True)
    emit.add_argument("--smoke", action="store_true")
    args = p.parse_args(argv)
    try:
        if args.op == "build":
            out = create(args.out, args.split)
        else:
            m, pin = verified(args.pack, args.pin)
            if args.op == "job":
                out = job(
                    args.pack, m, args.side, args.delivery, args.jobs_dir, args.smoke
                )
            else:
                out = {
                    "verified": True,
                    "pack_sha256": pin,
                    "worlds": len(m["worlds"]),
                    "native_tasks": len(m["worlds"]) * len(ARMS),
                    "reference": m["reference"],
                    "ceilings": m["ceilings"],
                }
    except (
        OSError,
        ValueError,
        evidence.Invalid,
        evidence.Incomplete,
        RecursionError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
