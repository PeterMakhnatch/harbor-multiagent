from pathlib import Path

from ... import native_evidence as e
from ... import native_study as ns
from . import pack, pack_proof, pack_results, preflight as pf
from .panel import packet

SCHEMA = "seatlab.native-dispatch-preflight/v1"
ADAPTER = "examples.seatlab.handoff_channel.preflight_seat:MappedDispatch"


def job(
    root: Path, manifest: e.Record, panel: pf.Panel, jobs: Path, mapping: str | None
) -> e.Record:
    cfg = pack.job(root, manifest, "train", "fresh", jobs, True)
    cfg["tasks"] = [
        {"path": str(root.resolve() / "train" / "fresh" / o.key)}
        for o in panel.selected
    ]
    if mapping is not None:
        if mapping not in pf.CHANNELS:
            raise ValueError("unknown diagnostic mapping")
        cfg["participants"][1] = {
            "seat": "dispatch",
            "import_path": ADAPTER,
            "kwargs": {"mapping": mapping},
        }
    return cfg


def _label(directory: Path, reference: bool) -> str | None:
    cfg = pack_proof.document(directory, "config.json")
    seats = e.seat_map(cfg["participants"], "job participants", pack_proof.ROLES)
    if reference:
        return pf.BAYS
    if (
        seats["inventory"].get("name") == "oracle"
        and seats["dispatch"].get("import_path") == ADAPTER
    ):
        args = seats["dispatch"].get("kwargs")
        if (
            isinstance(args, dict)
            and args.keys() == {"mapping"}
            and args["mapping"] in pf.CHANNELS
        ):
            return str(args["mapping"])
    return None


def collect(
    root: Path, manifest: e.Record, pin: str, panel: pf.Panel, directories: list[Path]
) -> e.Record:
    keys = {r.key for r in panel.selected}
    worlds = {r["key"]: r for r in manifest["worlds"] if r["key"] in keys}
    e.require(
        0 < len(directories) <= len(keys) * len(pf.CHANNELS),
        "wrong number of native jobs",
    )
    harbor = ns.native()
    teams: dict[str, e.Record] = {}
    jobs: set[str] = set()
    for directory in directories:
        jid, outcomes = pack_results._job(directory, root.resolve(), worlds, harbor)
        e.require(jid not in jobs and bool(outcomes), "duplicate or empty native job")
        jobs.add(jid)
        label = _label(directory, outcomes[0][2])
        for row, team, ref in outcomes:
            item = teams.setdefault(
                team,
                {
                    "team_sha256": team,
                    "registered_control": label,
                    "scripted_reference": ref,
                    "rows": [],
                },
            )
            e.require(
                item["registered_control"] == label
                and item["scripted_reference"] == ref,
                "inconsistent native team",
            )
            item["rows"].append(row)
    for group in teams.values():
        group["rows"].sort(key=lambda r: r["key"])
    return {
        "schema": SCHEMA,
        "mode": panel.mode,
        "pack_sha256": pin,
        "cohorts": [teams[t] for t in sorted(teams)],
    }


def _classify(panel: pf.Panel, rows: list[e.Record]) -> e.Record:
    keys = {o.key: o for o in panel.selected}
    choices = {r["key"]: r["chosen"] for r in rows}
    untrusted = sorted(
        r["key"] for r in rows if r["reports"][1] != keys[r["key"]].reports[1]
    )
    missed = sorted(r["key"] for r in rows if r["reward"] == 0)
    matches = None if untrusted else list(panel.match(choices))
    if untrusted:
        status = "sender_report_differs"
    elif not missed:
        status = "matches_reference"
    else:
        status = "receiver_differs" if matches else "outside_fault_catalogue"
    return {
        "status": status,
        "consistent_channels": matches,
        "missed_orders": missed,
        "nonreference_current_reports": untrusted,
        "actions": choices,
    }


def _cohort(
    group: e.Record,
    manifest: e.Record,
    worlds: dict[str, e.Record],
    panel: pf.Panel,
    trials: set[str],
    jobs: set[str],
) -> e.Record:
    e.require(
        group.keys()
        == {"team_sha256", "registered_control", "scripted_reference", "rows"},
        "invalid native cohort",
    )
    ref, label = group["scripted_reference"], group["registered_control"]
    e.require(
        type(ref) is bool
        and (label is None or label in pf.CHANNELS)
        and (not ref or label == pf.BAYS),
        "invalid control label",
    )
    rows = ns.as_list(group["rows"], "native decisions", len(worlds), len(worlds))
    seen: set[str] = set()
    local_jobs: set[str] = set()
    for raw in rows:
        row = ns.as_record(raw, "public trial")
        key = ns.as_text(row.get("key"), "shipment", ns.TASK_ENTRY)
        e.require(
            key in worlds and key not in seen and row.get("arm") == "fresh",
            "extra, missing or repeated selected order",
        )
        seen.add(key)
        tid = ns.as_text(row.get("trial_id"), "trial ID", ns.TASK_ENTRY)
        jid = ns.as_text(row.get("job_id"), "job ID", ns.TASK_ENTRY)
        e.require(
            e.canonical_uuid(tid, 4)
            and e.canonical_uuid(jid, 4)
            and tid not in trials
            and jid not in jobs,
            "invalid or repeated native identity",
        )
        trials.add(tid)
        local_jobs.add(jid)
        pack_results.verify_decision(row, worlds[key], manifest["base_files"], ref)
        e.require(
            row["ack_mask"] == 3,
            "both participants must acknowledge their actual views",
        )
    jobs.update(local_jobs)
    result = _classify(panel, rows)
    result.update(
        team_sha256=group["team_sha256"],
        registered_control=label,
        unique_registered_match=label is not None
        and result["consistent_channels"] == [label],
    )
    return result


def report(archive: e.Record, *, all_controls: bool) -> tuple[e.Record, int]:
    e.require(
        archive.keys() == {"schema", "mode", "pack_sha256", "cohorts"}
        and archive["schema"] == SCHEMA,
        "invalid native preflight archive",
    )
    mode = ns.as_choice(archive["mode"], "selection mode", pf.MODES)
    manifest = pack.manifest("balanced", pack.template())
    e.require(
        archive["pack_sha256"] == pack._digest(packet(manifest) + b"\n"),
        "not the stock balanced pack",
    )
    panel = pf.select(pf.orders(manifest, "train"), mode)
    keys = {o.key for o in panel.selected}
    worlds = {r["key"]: r for r in manifest["worlds"] if r["key"] in keys}
    trials: set[str] = set()
    jobs: set[str] = set()
    teams: set[str] = set()
    results = []
    for value in ns.as_list(archive["cohorts"], "cohorts", 1, len(pf.CHANNELS)):
        group = ns.as_record(value, "cohort")
        team = ns.as_text(group.get("team_sha256"), "team commitment", ns.DIGEST)
        e.require(team not in teams, "a team appears in more than one cohort")
        teams.add(team)
        results.append(_cohort(group, manifest, worlds, panel, trials, jobs))
    e.require(not trials & jobs, "a trial and a job share an identity")
    if all_controls:
        e.require(
            mode == "diagnose"
            and {r["registered_control"] for r in results} == set(pf.CHANNELS),
            "need the complete set of 25 registered control teams",
        )
    passed = all(
        r["unique_registered_match"]
        if all_controls
        else r["status"] == "matches_reference"
        for r in results
    )
    return {
        "qualification": "all_registered_controls"
        if all_controls
        else "match_reference",
        "passed": passed,
        "trials": len(trials),
        "jobs": len(jobs),
        "selection": panel.report(),
        "cohorts": results,
        "receipt_sha256": pack._digest(packet(archive) + b"\n"),
    }, 0 if passed else 1
