from pathlib import Path
from types import SimpleNamespace

from ... import native_evidence as e
from ... import native_study as ns
from . import native, pack
from .panel import packet

ROLES = ("inventory", "dispatch")
WORLD = ("artifacts", "logs", "world", "handoff.json")
NATIVE_LIMIT = 8 << 20


def document(directory: Path, name: str, limit: int = NATIVE_LIMIT) -> e.Record:
    parts = tuple(name.split("/"))
    return e.strict_object(e.read_bytes(directory, parts, limit), name)


def coordinate(path: object) -> tuple[str, str, str]:
    e.require(isinstance(path, str) and len(path) <= 4096, "invalid recorded task path")
    p = Path(str(path))
    e.require(
        p.is_absolute() and len(p.parts) >= 4 and ".." not in p.parts,
        "not an absolute task path",
    )
    return p.parts[-3], p.parts[-2], p.parts[-1]


def played(
    seed: int, arm: str, reports: object, chosen: object
) -> tuple[e.Record, int, dict[str, str], bool]:
    cls, score, bays = native._dispatch_sources()
    w = cls(pack.scenario(seed, arm))
    inv = w.view("inventory")
    truthful = inv["cases"][0]["reports"]
    if not isinstance(reports, list) or len(reports) != 2 or chosen not in bays:
        raise ValueError("invalid warehouse commitment")
    w.submit("inventory", {"rows": [{"id": 0, "reports": reports}]})
    dispatch = w.view("dispatch")
    row = dispatch["cases"][0]
    available = row["messages"][0]["available"] if row["messages"] else row["utilities"]
    reference = e.same(reports, truthful) and chosen == max(
        available, key=row["utilities"].__getitem__
    )
    w.submit("dispatch", {"rows": [{"id": 0, "bay": chosen}]})
    dossier = w.evidence()
    hashes = {
        role: pack._digest(packet(v))[7:]
        for role, v in zip(ROLES, (inv, dispatch), strict=True)
    }
    return dossier, score(dossier)["optimal"], hashes, reference


def _world(
    trial: Path, seed: int, arm: str, reward: int
) -> tuple[list[str], str, int, str]:
    raw = e.read_bytes(trial, WORLD, pack.LIMIT)
    dossier = e.strict_object(raw, "exported warehouse world")
    expected = pack.scenario(seed, arm)
    e.require(
        e.same(dossier.get("settings"), expected),
        "different native world seed or condition",
    )
    _, verifier, _ = native._dispatch_sources()
    e.require(
        verifier(dossier)["optimal"] == reward,
        "native reward disagrees with exported world",
    )
    row = dossier["cases"][0]
    new, scored, hashes, _ = played(seed, arm, row["reports"], row["chosen"])
    acks = dossier.pop("observation_receipts", None)
    e.require(
        e.same(new, dossier) and scored == reward,
        "dossier does not replay against the registered world",
    )
    e.require(
        isinstance(acks, dict) and set(acks).issubset(ROLES),
        "invalid observation acknowledgments",
    )
    seen = 0
    for i, role in enumerate(ROLES):
        if role in acks:
            e.require(
                e.same(acks[role], {"ack_sha256": hashes[role]}),
                "acknowledged different seat observation",
            )
            seen |= 1 << i
    return (
        ["".join(r["available"]) for r in row["reports"]],
        row["chosen"],
        seen,
        pack._digest(raw),
    )


def _team(
    config: e.Record, lock: e.Record, result: e.Record, expected: dict[str, e.Record]
) -> tuple[str, bool]:
    actual = e.seat_map(config.get("participants"), "native trial", ROLES)
    e.require(
        e.same(actual, expected)
        and e.same(actual, e.seat_map(lock.get("participants"), "lock", ROLES)),
        "native participant configuration differs from the job",
    )
    seats = e.seat_map(result.get("seat_results"), "outcomes", ROLES)
    infos = {}
    for role in ROLES:
        s = seats[role]
        e.require(
            s.get("under_test") is True
            and s.get("exception_info") is None
            and s.get("execution_disposition") == "returned",
            "both seats must return without an exception",
        )
        info = ns.as_record(s.get("agent_info"), "returned agent identity")
        e.require(
            isinstance(info.get("name"), str) and isinstance(info.get("version"), str),
            "missing recorded agent identity",
        )
        infos[role] = info
    ref = all(
        e.same(
            actual[role],
            {
                "seat": role,
                "name": "oracle",
                "skip_model_parsing": False,
                **ns.NATIVE_DEFAULTS,
            },
        )
        and infos[role].get("name") == "oracle"
        and infos[role].get("model_info") is None
        for role in ROLES
    )
    return pack._digest(packet([actual, infos])), ref


def _runtime(config: e.Record, lock: e.Record, result: e.Record) -> None:
    nested = result.get("config")
    e.require(
        isinstance(nested, dict)
        and e.same({k: v for k, v in nested.items() if k != "agent"}, config),
        "trial result and configuration differ",
    )
    for src in (config, lock):
        env = ns.as_record(src.get("environment"), "trial environment")
        e.require(
            env.get("type") == "docker" and env.get("delete") is True,
            "not the native Docker world",
        )
        e.require(
            not any(
                env.get(k)
                for k in (
                    "env",
                    "import_path",
                    "extra_docker_compose",
                    "mounts",
                    "kwargs",
                    "extra_allowed_hosts",
                )
            ),
            "unexpected environment override",
        )
        verifier = src.get("verifier")
        e.require(
            isinstance(verifier, dict) and verifier.get("disable") is False,
            "verifier not enabled",
        )
        e.require(
            src.get("install_only") is False
            and not any(
                src.get(k)
                for k in (
                    "user_agent",
                    "extra_instructions",
                    "extra_instruction_paths",
                    "source_trial",
                    "artifacts",
                    "override_error_policy",
                )
            ),
            "not a clean first trial",
        )
    e.require(
        lock["verifier"].get("environment_mode") == "shared"
        and result.get("verifier_environment_mode") == "shared",
        "not the stock shared verifier",
    )
    e.require(
        result.get("reward_valid") is True
        and result.get("exception_info") is None
        and result.get("finished_at") is not None,
        "missing or failed native trial",
    )


def trial_row(
    trial: Path,
    root: Path,
    worlds: dict[str, e.Record],
    harbor: SimpleNamespace,
    team: dict[str, e.Record],
    job_id: str,
) -> tuple[e.Record, str, bool]:
    result = document(trial, "result.json")
    config = document(trial, "config.json")
    lock = document(trial, "lock.json")
    _runtime(config, lock, result)
    task = ns.as_record(config.get("task"), "native task")
    path = task.get("path")
    side, arm, key = coordinate(path)
    e.require(
        key in worlds and side == worlds[key]["side"] and arm in pack.ARMS,
        "trial not on the registered side or arm",
    )
    e.require(
        config.get("job_id") == job_id
        and result.get("trial_name") == config.get("trial_name") == trial.name
        and e.canonical_uuid(result.get("id"), 4),
        "trial and job identity differ",
    )
    name = "harbor/dispatch-handoff"
    identity = ns.task_identity(harbor, root / side / arm / key, name)
    e.require(
        e.same(result.get("task_id"), {"path": path})
        and result.get("task_name") == name
        and result.get("task_checksum") == identity["checksum"],
        "native trial used a different package",
    )
    e.require(
        e.same(
            lock.get("task"),
            {"path": path, "type": "local", "name": key, "digest": identity["digest"]},
        ),
        "native lock does not bind the generated task bytes",
    )
    team_pin, ref = _team(config, lock, result, team)
    reward = e.native_reward(result)
    e.require(
        reward
        == e.native_reward(
            {
                "verifier_result": {
                    "rewards": document(trial, "verifier/reward.json", 4096)
                }
            }
        ),
        "on-disk verifier reward disagrees",
    )
    reports, bay, seen, source = _world(trial, worlds[key]["seed"], arm, reward)
    return (
        {
            "key": key,
            "arm": arm,
            "trial_id": result["id"],
            "job_id": job_id,
            "task_digest": identity["digest"],
            "world_sha256": source,
            "reports": reports,
            "chosen": bay,
            "ack_mask": seen,
            "reward": reward,
        },
        team_pin,
        ref,
    )
