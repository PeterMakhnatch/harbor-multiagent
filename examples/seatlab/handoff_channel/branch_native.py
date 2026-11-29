import argparse
import json
import sys
from pathlib import Path

from ... import native_evidence as e
from . import (
    aec_branch as branch,
    aec_games as games,
    aec_pack as pack,
    aec_receipt as receipts,
)

AGENT = "examples.seatlab.handoff_channel.playback_seat:RecordedPlayer"


def checked(base: e.Record, base_pin: str, data: e.Record, pin: str) -> e.Record:
    source = branch.source(base, base_pin)
    branch.verify(source, base_pin, data, pin)
    return data["episode"]


def tapes(episode: e.Record) -> dict[str, list[list[str | int]]]:
    roles = games.ROLES[episode["game"]]
    return {
        role: [
            [r["input_sha256"], r["action"]]
            for r in episode["turns"]
            if r["seat"] == role and r["action"] is not None
        ]
        for role in roles
    }


def job(task: Path, jobs: Path, episode: e.Record) -> e.Record:
    s, _ = pack.registered(task)
    e.require(
        all(e.same(episode.get(k), v) for k, v in s.items()),
        "registered task does not match the branch",
    )
    native = pack.job(task, jobs)
    native["participants"] = [
        {"seat": r, "import_path": AGENT, "kwargs": {"role": r, "moves": v}}
        for r, v in tapes(episode).items()
    ]
    return native


def confirm(task: Path, job_dir: Path, episode: e.Record) -> e.Record:
    proof = receipts.collect(task, job_dir)
    e.require(
        e.same(proof["episode"], episode),
        "native stock replay differs from the controlled branch",
    )
    trial, jcfg, _, _ = receipts._job(job_dir, task.resolve(strict=True))
    native = receipts.native.document(trial, "result.json")
    roles = games.ROLES[episode["game"]]
    registered = e.seat_map(jcfg["participants"], "registered players", roles)
    actual = e.seat_map(native["seat_results"], "completed players", roles)
    data = tapes(episode)
    expected = e.seat_map(
        job(task, job_dir.parent, episode)["participants"], "expected role tapes", roles
    )
    for r in roles:
        e.require(
            e.same(
                registered[r], receipts.ns.normalize(receipts.ns.native(), expected[r])
            ),
            "wrong registered tape",
        )
        info = actual[r]["agent_info"]
        meta = actual[r]["agent_result"]["metadata"]
        e.require(
            info.get("name") == "seatlab-recorded-farama-player"
            and info.get("model_info") is None
            and info.get("version") == "1.0.0"
            and e.same(
                meta,
                {
                    "schema": "seatlab.native-role-playback/v1",
                    "role": r,
                    "closed": True,
                    "submitted": len(data[r]),
                    "moves_sha256": games.digest(games.wire({"moves": data[r]})),
                },
            ),
            "native role missed, duplicated or used a different input or move",
        )
    return proof


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Play a checked counterfactual back through two isolated Harbor seats. Never starts a model."
    )
    ops = parser.add_subparsers(dest="op", required=True)
    j = ops.add_parser("job")
    c = ops.add_parser("collect")
    m = ops.add_parser(
        "match",
        help="compare a portable native receipt to the branch without Harbor or either player",
    )
    m.add_argument("native", type=Path)
    m.add_argument("--native-pin", required=True)
    for p in (j, c, m):
        p.add_argument("baseline", type=Path)
        p.add_argument("branch", type=Path)
        p.add_argument("--base-pin", required=True)
        p.add_argument("--pin", required=True)
    for p in (j, c):
        p.add_argument("task", type=Path)
    j.add_argument("--jobs", type=Path, required=True)
    c.add_argument("job", type=Path)
    c.add_argument("--out", type=Path, required=True)
    a = parser.parse_args()
    try:
        ep = checked(
            branch.load(a.baseline, a.base_pin),
            a.base_pin,
            branch.load(a.branch, a.pin),
            a.pin,
        )
        if a.op == "job":
            out = job(a.task, a.jobs, ep)
        elif a.op == "match":
            native = branch.load(a.native, a.native_pin)
            out = receipts.verify(native, a.native_pin)
            e.require(
                e.same(native["episode"], ep),
                "native episode differs from the requested branch",
            )
            out.update(branch_sha256=a.pin, native_sha256=a.native_pin)
        else:
            proof = confirm(a.task.resolve(strict=True), a.job.resolve(strict=True), ep)
            with a.out.open("xb") as f:
                f.write(games.wire(proof) + b"\n")
            out = {
                "branch_sha256": a.pin,
                "native_sha256": receipts.signature(proof),
                "matched_actions": ep["actions_by_seat"],
                "native_returns": ep["returns"],
            }
        print(json.dumps(out, indent=2))
        return 0
    except (
        OSError,
        e.Invalid,
        e.Incomplete,
        ValueError,
        TypeError,
        KeyError,
        ImportError,
    ) as err:
        print(str(err), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
