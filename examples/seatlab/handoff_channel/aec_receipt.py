import argparse
import json
import math
import sys
from pathlib import Path

from ... import native_evidence as e, native_study as ns
from . import aec_games as games, aec_pack as pack, pack_proof as native
from .farama_runtime import score as scoring

SCHEMA = "seatlab.farama-harbor-receipt/v1"
FILES = {"job": "result.json", "job_config": "config.json", "job_lock": "lock.json"}
TRIAL = {
    "trial": "result.json",
    "trial_config": "config.json",
    "trial_lock": "lock.json",
    "world": "artifacts/logs/world/episode.json",
    "grade": "verifier/farama-grade.json",
    "reward": "verifier/reward.txt",
}


def signature(data: e.Record) -> str:
    return games.digest(games.wire(data) + b"\n")


def _job(job: Path, task: Path) -> tuple[Path, e.Record, str, e.Record]:
    cfg = native.document(job, "config.json")
    result = native.document(job, "result.json")
    stats = result["stats"]
    e.require(
        result.get("finished_at") is not None
        and e.canonical_uuid(result.get("id"), 4)
        and cfg.get("job_name") == job.name,
        "missing finished job",
    )
    e.require(
        e.same(cfg.get("n_attempts"), 1)
        and e.same(cfg["retry"].get("max_retries"), 0)
        and cfg.get("install_only") is False
        and not cfg.get("datasets"),
        "expected one first attempt",
    )
    tasks = cfg.get("tasks")
    e.require(
        type(tasks) is list
        and len(tasks) == 1
        and tasks[0].get("path") == str(task)
        and not any(v for k, v in tasks[0].items() if k != "path"),
        "different assigned task",
    )
    e.require(
        e.same(result.get("n_total_trials"), 1)
        and e.same(stats.get("n_completed_trials"), 1)
        and all(
            e.same(stats.get(k), 0)
            for k in (
                "n_retries",
                "n_errored_trials",
                "n_pending_trials",
                "n_cancelled_trials",
                "n_running_trials",
            )
        ),
        "incomplete, extra or repeated native trial",
    )
    dirs = [p for p in job.iterdir() if p.is_dir() or p.is_symlink()]
    e.require(
        len(dirs) == 1 and not dirs[0].is_symlink(),
        "job does not contain exactly its one trial",
    )
    return dirs[0], cfg, result["id"], native.document(job, "lock.json")


def _provenance(
    trial: Path, task: Path, scene: e.Record, cfg: e.Record, jid: str, joblock: e.Record
) -> tuple[e.Record, float]:
    roles = games.ROLES[scene["game"]]
    config = native.document(trial, "config.json")
    lock = native.document(trial, "lock.json")
    r = native.document(trial, "result.json")
    native._runtime(config, lock, r)
    expected = ns.task_identity(ns.native(), task, "seatlab/farama-" + scene["game"])
    e.require(
        e.same(joblock.get("trials"), [lock])
        and e.same(
            lock.get("task"),
            {
                "path": str(task),
                "name": task.name,
                "type": "local",
                "digest": expected["digest"],
            },
        ),
        "different locked task",
    )
    e.require(
        config.get("job_id") == jid
        and config.get("trial_name") == trial.name == r.get("trial_name")
        and e.canonical_uuid(r.get("id"), 4)
        and r["id"] != jid,
        "different native trial identity",
    )
    e.require(
        e.same(r.get("task_id"), {"path": str(task)})
        and r.get("task_name") == expected["name"]
        and r.get("task_checksum") == expected["checksum"],
        "result uses a different task",
    )
    team = e.seat_map(cfg.get("participants"), "job", roles)
    e.require(
        all(
            e.same(e.seat_map(obj.get("participants"), "trial", roles), team)
            for obj in (lock, config)
        ),
        "different native participants",
    )
    seats = e.seat_map(r.get("seat_results"), "outcomes", roles)
    e.require(
        all(
            s.get("execution_disposition") == "returned"
            and s.get("under_test") is True
            and not s.get("exception_info")
            and type(s.get("agent_info")) is dict
            for s in seats.values()
        ),
        "both native seats must return",
    )
    infos = {r: s["agent_info"] for r, s in seats.items()}
    reference = all(
        e.same(team[r], ns.normalize(ns.native(), {"name": "oracle", "seat": r}))
        and infos[r].get("name") == "oracle"
        and infos[r].get("model_info") is None
        for r in roles
    )
    raw = r["verifier_result"]["rewards"]
    e.require(
        type(raw) is dict
        and raw.keys() == {"reward"}
        and type(raw["reward"]) in (float, int)
        and math.isfinite(raw["reward"]),
        "expected one native reward",
    )
    return {
        "job_id": jid,
        "trial_id": r["id"],
        "task": expected,
        "team_sha256": signature({"participants": team, "actual": infos}),
        "scripted_reference": reference,
    }, float(raw["reward"])


def collect(task: Path, job: Path) -> e.Record:
    task = task.resolve(strict=True)
    scene, pin = pack.registered(task)
    trial, jcfg, jid, jlock = _job(job, task)
    metadata, reward = _provenance(trial, task, scene, jcfg, jid, jlock)
    sources = {
        name: e.read_bytes(base, tuple(path.split("/")), 1 << 20)
        for base, paths in ((job, FILES), (trial, TRIAL))
        for name, path in paths.items()
    }
    manifest = e.read_bytes(trial, ("artifacts", "manifest.json"), 64 << 10)
    artifacts = json.loads(manifest)
    e.require(
        type(artifacts) is list
        and all(a.get("status") == "ok" for a in artifacts)
        and sum(
            a.get("source") == "/logs/world/episode.json"
            and a.get("destination") == TRIAL["world"]
            for a in artifacts
        )
        == 1,
        "native job did not export the required world",
    )
    grade = e.strict_object(sources["grade"], "native grade")
    episode = e.strict_object(sources["world"], "native game")
    e.require(
        e.same(reward, grade.get("reward"))
        and sources["reward"] == (str(reward) + "\n").encode("ascii"),
        "native grade and Harbor reward differ",
    )
    e.require(
        sources["world"] == games.wire(episode) + b"\n"
        and grade.get("episode_sha256") == games.digest(sources["world"])
        and all(e.same(episode.get(k), v) for k, v in scene.items()),
        "different world or visibility condition",
    )
    return {
        "schema": SCHEMA,
        "scenario": scene,
        "task_pin": pin,
        "harbor": metadata,
        "source_sha256": {k: games.digest(v) for k, v in sources.items()},
        "episode": episode,
        "grade": grade,
    }


def _pin(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 71
        and value.startswith("sha256:")
        and all(c in "0123456789abcdef" for c in value[7:])
    )


def verify(proof: e.Record, pin: str) -> e.Record:
    e.require(
        proof.keys()
        == {
            "schema",
            "scenario",
            "task_pin",
            "harbor",
            "source_sha256",
            "episode",
            "grade",
        }
        and proof["schema"] == SCHEMA
        and signature(proof) == pin,
        "receipt does not match the expected pin",
    )
    scene = proof["scenario"]
    meta = proof["harbor"]
    src = proof["source_sha256"]
    e.require(
        meta.keys()
        == {"job_id", "trial_id", "task", "team_sha256", "scripted_reference"}
        and all(e.canonical_uuid(meta[k], 4) for k in ("job_id", "trial_id"))
        and meta["job_id"] != meta["trial_id"]
        and _pin(meta["team_sha256"])
        and type(meta["scripted_reference"]) is bool,
        "invalid job or team identity",
    )
    ns.check_task(meta["task"], "seatlab/farama-" + scene["game"])
    e.require(
        src.keys() == set(FILES) | set(TRIAL) and all(_pin(v) for v in src.values()),
        "invalid native file commitments",
    )
    e.require(
        pack.describe(pack.layout.files(scene["game"], scene["profile"], scene["seed"]))
        == proof["task_pin"],
        "different task generator or registration",
    )
    actual = scoring.score(scene, proof["episode"])
    e.require(
        e.same(actual, proof["grade"])
        and actual["episode_sha256"] == src["world"]
        and signature(actual) == src["grade"]
        and games.digest((str(actual["reward"]) + "\n").encode("ascii"))
        == src["reward"],
        "portable replay differs from native grade",
    )
    return {
        "verified": True,
        **scene,
        "reward": actual["reward"],
        "returns": actual["native_returns"],
        "actions_by_seat": actual["actions_by_seat"],
        "within_target_radius": actual["within_target_radius"],
        "scripted_reference": meta["scripted_reference"],
    }


def main() -> int:
    p = argparse.ArgumentParser(
        description="Export a native Harbor job; independently replay it without Harbor."
    )
    s = p.add_subparsers(dest="op", required=True)
    c = s.add_parser("collect")
    c.add_argument("task", type=Path)
    c.add_argument("job", type=Path)
    c.add_argument("--out", type=Path, required=True)
    v = s.add_parser("verify")
    v.add_argument("receipt", type=Path)
    v.add_argument("--pin", required=True)
    a = p.parse_args()
    try:
        if a.op == "collect":
            data = collect(a.task, a.job)
            with a.out.open("xb") as f:
                f.write(games.wire(data) + b"\n")
            out = {"receipt_pin": signature(data)}
        else:
            data = e.strict_object(
                e.read_bytes(a.receipt.parent, (a.receipt.name,), 1 << 20),
                "published receipt",
            )
            out = verify(data, a.pin)
        print(json.dumps(out))
        return 0
    except (e.Invalid, e.Incomplete, ValueError, OSError, TypeError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
