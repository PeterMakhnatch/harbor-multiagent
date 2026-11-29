import argparse
import json
from collections.abc import Iterable
import sys
from pathlib import Path
from types import SimpleNamespace

from ... import native_evidence as e
from ... import native_study as ns
from . import pack, pack_proof as proof
from .panel import packet

SCHEMA = "seatlab.dispatch-harbor-results/v1"
CELLS = ("both_optimal", "only_fresh", "only_silent", "neither_optimal")
ROW = {
    "key",
    "arm",
    "trial_id",
    "job_id",
    "task_digest",
    "world_sha256",
    "reports",
    "chosen",
    "ack_mask",
    "reward",
}
HEADER = {
    "schema",
    "split",
    "side",
    "scope",
    "pack_sha256",
    "team_sha256",
    "scripted_reference",
    "rows",
}


def selected(m: e.Record, side: str, scope: str) -> dict[str, e.Record]:
    e.require(
        side in (*pack.SIDES, "both") and scope in ("smoke", "full"),
        "invalid cohort scope",
    )
    out = {}
    for name in pack.SIDES:
        if side not in ("both", name):
            continue
        rows = [r for r in m["worlds"] if r["side"] == name]
        for r in pack.smoke(rows) if scope == "smoke" else rows:
            out[r["key"]] = r
    return out


def _registered(
    config: e.Record, worlds: dict[str, e.Record]
) -> set[tuple[str, str, str]]:
    tasks = ns.as_list(config.get("tasks"), "job tasks", 0, 288)
    datasets = ns.as_list(config.get("datasets"), "job datasets", 0, 1)
    e.require(
        bool(tasks) != bool(datasets),
        "expected explicit tasks or one local dataset",
    )
    if tasks:
        keys = set()
        for item in tasks:
            task = ns.as_record(item, "job task")
            e.require(
                not any(v for k, v in task.items() if k != "path"),
                "expected an explicit local task without overrides",
            )
            keys.add(proof.coordinate(task.get("path")))
        e.require(len(keys) == len(tasks), "duplicate task in one job")
        return keys
    e.require(len(datasets) == 1, "provide one local dataset per job")
    dataset = ns.as_record(datasets[0], "dataset")
    raw = dataset.get("path")
    e.require(
        isinstance(raw, str)
        and len(raw) <= 4096
        and Path(raw).is_absolute()
        and not any(v for k, v in dataset.items() if k != "path"),
        "not a complete generated local dataset",
    )
    side, arm, _ = proof.coordinate(str(raw) + "/task")
    e.require(
        side in pack.SIDES and arm in pack.ARMS, "not a registered native dataset"
    )
    keys = {(side, arm, r["key"]) for r in worlds.values() if r["side"] == side}
    e.require(len(keys) == 72, "a full native dataset is not a smoke subset")
    return keys


def _job(
    directory: Path, root: Path, worlds: dict[str, e.Record], harbor: SimpleNamespace
) -> tuple[str, list[tuple[e.Record, str, bool]]]:
    cfg = proof.document(directory, "config.json")
    res = proof.document(directory, "result.json")
    jid = ns.as_text(res.get("id"), "job ID", ns.TASK_ENTRY)
    e.require(
        e.canonical_uuid(jid, 4)
        and cfg.get("job_name") == directory.name
        and res.get("finished_at") is not None,
        "missing finished native job identity",
    )
    e.require(
        e.same(cfg.get("n_attempts"), 1)
        and e.same(ns.as_record(cfg.get("retry"), "job retry").get("max_retries"), 0)
        and cfg.get("install_only") is False,
        "require first attempts without retries",
    )
    all_keys = _registered(cfg, worlds)
    total = len(all_keys)
    stats = ns.as_record(res.get("stats"), "job counts")
    e.require(
        total > 0
        and e.same(res.get("n_total_trials"), total)
        and e.same(stats.get("n_completed_trials"), total)
        and all(
            e.same(stats.get(k), 0)
            for k in (
                "n_retries",
                "n_cancelled_trials",
                "n_pending_trials",
                "n_running_trials",
                "n_errored_trials",
            )
        ),
        "job has missing, failed, or repeated trials",
    )
    team = e.seat_map(
        cfg.get("participants"), "job participant registration", proof.ROLES
    )
    dirs = sorted(p for p in directory.iterdir() if p.is_dir() or p.is_symlink())
    e.require(
        len(dirs) == total and all(not p.is_symlink() for p in dirs),
        "native trial directory count differs from the job",
    )
    rows = []
    for d in dirs:
        outcome = proof.trial_row(d, root, worlds, harbor, team, jid)
        row, _, _ = outcome
        key = (worlds[row["key"]]["side"], row["arm"], row["key"])
        e.require(key in all_keys, "native trial is extra or repeated in its job")
        all_keys.remove(key)
        rows.append(outcome)
    e.require(not all_keys, "some registered tasks did not return")
    return jid, rows


def collect(root: Path, pin: str, dirs: list[Path], side: str, scope: str) -> e.Record:
    m, actual = pack.verified(root, pin)
    worlds = selected(m, side, scope)
    e.require(
        0 < len(dirs) <= len(worlds) * 2, "wrong number of Harbor job directories"
    )
    teams: set[tuple[str, bool]] = set()
    jobs: set[str] = set()
    rows = []
    harbor = ns.native()
    for directory in dirs:
        jid, outcomes = _job(directory, root.resolve(), worlds, harbor)
        e.require(jid not in jobs, "duplicate native job")
        jobs.add(jid)
        for row, team, ref in outcomes:
            rows.append(row)
            teams.add((team, ref))
    e.require(
        len(teams) == 1,
        "cannot pool jobs with different participant configurations or versions",
    )
    team, ref = next(iter(teams))
    archive = {
        "schema": SCHEMA,
        "split": m["split"],
        "side": side,
        "scope": scope,
        "pack_sha256": actual,
        "team_sha256": team,
        "scripted_reference": ref,
        "rows": sorted(rows, key=lambda r: (r["key"], r["arm"])),
    }
    summary(archive, False)
    return archive


def _decision(row: e.Record, world: e.Record, ref: bool) -> None:
    e.require(row.keys() == ROW, "unexpected public trial fields")
    for k in ("task_digest", "world_sha256"):
        ns.as_text(row.get(k), k, ns.DIGEST)
    reports = ns.as_list(row["reports"], "accepted inventory reports", 2, 2)
    e.require(
        all(
            isinstance(s, str) and len(s) == 2 and s[0] < s[1] and set(s) <= set("ABCD")
            for s in reports
        ),
        "invalid public bay report",
    )
    masks = [{"revision": i, "available": list(s)} for i, s in enumerate(reports, 1)]
    dossier, reward, hashes, follows = proof.played(
        world["seed"], row["arm"], masks, row["chosen"]
    )
    e.require(
        type(row["reward"]) is int and reward == row["reward"],
        "public reward does not replay",
    )
    ack = ns.as_int(row["ack_mask"], "acknowledged seats", 0, 3)
    dossier["observation_receipts"] = {
        s: {"ack_sha256": hashes[s]}
        for i, s in enumerate(proof.ROLES)
        if ack & (1 << i)
    }
    e.require(
        pack._digest(packet(dossier) + b"\n") == row["world_sha256"],
        "public commitments do not reconstruct the exported observations and choices",
    )
    if ref:
        e.require(
            ack == 3 and follows and reward == world["reference"][row["arm"]],
            "scripted reference did not follow its stock policy",
        )


def verify_decision(
    row: e.Record, world: e.Record, base: dict[str, str], ref: bool
) -> None:
    files = dict(base)
    files[pack.SCENARIO] = pack._digest(
        packet(pack.scenario(world["seed"], row["arm"])) + b"\n"
    )
    preimage = "".join(f"{path}\0{files[path][7:]}\n" for path in sorted(files))
    e.require(
        pack._digest(preimage.encode("ascii")) == row["task_digest"],
        "public digest does not bind the stock native package",
    )
    _decision(row, world, ref)


def _paired(scores: dict[tuple[str, str], int], keys: Iterable[str]) -> e.Record:
    cells = dict.fromkeys(CELLS, 0)
    for key in keys:
        fresh, silent = scores[key, "fresh"], scores[key, "silent"]
        cells[CELLS[(1 - fresh) * 2 + 1 - silent]] += 1
    return {
        "orders": sum(cells.values()),
        "fresh_optimal": cells[CELLS[0]] + cells[CELLS[1]],
        "silent_optimal": cells[CELLS[0]] + cells[CELLS[2]],
        "paired": cells,
    }


def _verified(
    archive: e.Record, require_reference: bool
) -> tuple[e.Record, e.Record, dict[tuple[str, str], int]]:
    e.require(
        archive.keys() == HEADER and archive.get("schema") == SCHEMA,
        "unexpected receipt header",
    )
    split = ns.as_choice(archive["split"], "split", ("balanced", "shortcut"))
    m = pack.manifest(split, pack.template())
    e.require(
        pack._digest(packet(m) + b"\n") == archive["pack_sha256"],
        "receipt is not for this generated pack",
    )
    ns.as_text(archive["team_sha256"], "team pin", ns.DIGEST)
    ref = archive["scripted_reference"]
    e.require(
        type(ref) is bool and (not require_reference or ref),
        "not the scripted reference team",
    )
    worlds = selected(m, archive["side"], archive["scope"])
    rows = ns.as_list(
        archive["rows"], "public trials", 2 * len(worlds), 2 * len(worlds)
    )
    ids = set()
    jobs = set()
    scores = {}
    acks = [0, 0]
    for value in rows:
        row = ns.as_record(value, "trial")
        k = ns.as_text(row.get("key"), "order key", ns.TASK_ENTRY)
        arm = ns.as_choice(row.get("arm"), "delivery condition", pack.ARMS)
        e.require(
            k in worlds and (k, arm) not in scores,
            "duplicate or unknown public trial cell",
        )
        jid, tid = row.get("job_id"), row.get("trial_id")
        e.require(
            e.canonical_uuid(tid, 4) and e.canonical_uuid(jid, 4) and tid not in ids,
            "duplicate or invalid native identity",
        )
        ids.add(tid)
        jobs.add(jid)
        verify_decision(row, worlds[k], m["base_files"], ref)
        scores[k, arm] = row["reward"]
        for i in range(2):
            acks[i] += bool(row["ack_mask"] & (1 << i))
    e.require(ids.isdisjoint(jobs), "job and trial reuse a native identity")
    tables = {}
    for side in pack.SIDES:
        ks = [k for k, r in worlds.items() if r["side"] == side]
        if not ks:
            continue
        tables[side] = _paired(scores, ks)
    report = {
        "trials": len(rows),
        "jobs": len(jobs),
        "scripted_reference": ref,
        "split": split,
        "scope": archive["scope"],
        "observations_acknowledged": dict(zip(proof.ROLES, acks, strict=True)),
        "results": tables,
        "pack_sha256": archive["pack_sha256"],
        "receipt_sha256": pack._digest(packet(archive) + b"\n"),
    }
    return report, m, scores


def summary(archive: e.Record, require_reference: bool) -> e.Record:
    return _verified(archive, require_reference)[0]


def reassign(archive: e.Record, training: frozenset[str]) -> e.Record:
    e.require(
        archive.get("side") == "both" and archive.get("scope") == "full",
        "reallocation requires both arms on both full native splits",
    )
    source, manifest, scores = _verified(archive, True)
    labels = {f"dispatch-{r['seed']}": r["key"] for r in manifest["worlds"]}
    e.require(
        training <= labels.keys() and len(training) * 2 == len(labels),
        "reallocation must select half of the registered orders",
    )
    original = {
        f"dispatch-{r['seed']}" for r in manifest["worlds"] if r["side"] == "train"
    }
    return {
        "schema": "seatlab.dispatch-reassigned-results/v1",
        "evidence": "same recorded scripted teams; no new trials",
        "task": manifest["task"],
        "roles": list(proof.ROLES),
        "source": source,
        "team_sha256": archive["team_sha256"],
        "moved_from_archived_split": len(original ^ training),
        "results": {
            side: _paired(
                scores,
                (
                    key
                    for label, key in labels.items()
                    if (label in training) == (side == "train")
                ),
            )
            for side in pack.SIDES
        },
    }


def main(argv: list[str] | None = None) -> int:
    cli = argparse.ArgumentParser(
        description="Collect finished Harbor jobs, or verify their public decisions without Harbor or Docker."
    )
    ops = cli.add_subparsers(dest="op", required=True)
    c = ops.add_parser("collect")
    c.add_argument("pack", type=Path)
    c.add_argument("jobs", nargs="+", type=Path)
    c.add_argument("--pin", required=True)
    c.add_argument("--side", choices=(*pack.SIDES, "both"), default="both")
    c.add_argument("--scope", choices=("full", "smoke"), default="full")
    c.add_argument("--out", type=Path, required=True)
    v = ops.add_parser("report")
    v.add_argument("receipt", type=Path)
    v.add_argument("--receipt-pin")
    for sub in (c, v):
        sub.add_argument("--require-reference", action="store_true")
    args = cli.parse_args(argv)
    try:
        if args.op == "collect":
            archive = collect(args.pack, args.pin, args.jobs, args.side, args.scope)
            result = summary(archive, args.require_reference)
            if args.out.resolve().is_relative_to(args.pack.resolve()):
                raise ValueError("store the receipt outside the generated pack")
            with args.out.open("xb") as out:
                out.write(packet(archive) + b"\n")
        else:
            data = e.read_bytes(args.receipt.parent, (args.receipt.name,), 2 << 20)
            if args.receipt_pin and args.receipt_pin != pack._digest(data):
                raise ValueError("wrong receipt commitment")
            archive = e.strict_object(data, "warehouse results")
            result = summary(archive, args.require_reference)
            if data != packet(archive) + b"\n":
                raise ValueError("receipt is not in its canonical encoding")
    except (
        ValueError,
        OSError,
        e.Invalid,
        e.Incomplete,
        KeyError,
        TypeError,
        RecursionError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
