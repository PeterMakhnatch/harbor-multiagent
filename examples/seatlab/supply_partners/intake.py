import os
import stat
from collections import Counter
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from ... import native_study
from ...native_evidence import (
    Incomplete,
    Invalid,
    Record,
    canonical_uuid,
    check_binding,
    native_reward,
    read_bytes,
    require,
    same,
    seat_map,
    strict_object,
)
from . import panel, registration, sender_evidence
from .tasklib import TASK_DIR

ROLES = ("orders", "routes")
MAX_ROOTS = 64
CONFIG = ("config.json",)
RESULT = ("result.json",)
LOCK = ("lock.json",)
RECEIPT = ("verifier", "supply.json")
REWARD = ("verifier", "reward.json")
LIMITS: dict[tuple[str, ...], int] = {
    CONFIG: 1 << 20,
    RESULT: 8 << 20,
    LOCK: 1 << 20,
    RECEIPT: 16384,
    REWARD: 4096,
}
STATUSES = ("usable", "missing", "incomplete", "native_error")


def _optional(trial: Path, parts: tuple[str, ...]) -> Record | None:
    try:
        data = read_bytes(trial, parts, LIMITS[parts])
    except Incomplete:
        return None
    return strict_object(data, "/".join(parts))


def _timestamp(value: object) -> datetime:
    if type(value) is not str or len(value) > 64:
        raise Invalid("missing or invalid native timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise Invalid("invalid native timestamp") from None
    require(parsed.utcoffset() is not None, "native timestamp has no offset")
    return parsed


def _expected(
    study: Path, cell: Record, teams: list[list[Record]], harbor: SimpleNamespace
) -> tuple[dict[str, Record], dict[str, str], Record]:
    members = [
        seat_map(teams[cell[role]], "registered team", ROLES)[role] for role in ROLES
    ]
    team = seat_map(members, "registered cell", ROLES)
    env = {"SUPPLY_CASE": str(cell["case"]), "SUPPLY_TICKET": cell["ticket"]}
    request = native_study.registration_request(
        TASK_DIR, study / "trials", cell["ticket"], members, env
    )
    expected = harbor.TrialConfig.model_validate(request).model_dump(
        mode="json", context={"redact_sensitive_env": False}
    )
    return team, env, expected


def _portable_config(config: Record) -> Record:
    return {
        **{
            key: value
            for key, value in config.items()
            if key not in {"trials_dir", "job_id", "task"}
        },
        "task": {key: value for key, value in config["task"].items() if key != "path"},
    }


def _check_config(
    config: object,
    expected: Record,
    team: dict[str, Record],
    env: dict[str, str],
    harbor: SimpleNamespace,
    label: str,
) -> None:
    if type(config) is not dict or config.get("trial_name") != expected["trial_name"]:
        raise Invalid(f"{label} trial_name differs from registration")
    check_binding(config, env, team, ROLES, label)
    normalized = harbor.TrialConfig.model_validate(config).model_dump(
        mode="json", context={"redact_sensitive_env": False}
    )
    require(
        same(_portable_config(normalized), _portable_config(expected)),
        f"{label} differs from registered native configuration",
    )


def _check_lock(
    lock: Record,
    task: Record,
    expected: Record,
    team: dict[str, Record],
    env: dict[str, str],
) -> None:
    from harbor.models.job.lock import TrialLock

    require(
        type(lock.get("schema_version")) is int and lock["schema_version"] == 2,
        "lock.json is not version 2",
    )
    pinned = lock.get("task")
    if (
        type(pinned) is not dict
        or pinned.get("type") != "local"
        or pinned.get("name") != TASK_DIR.name
        or pinned.get("digest") != task["digest"]
    ):
        raise Invalid("lock.json task differs from registration")
    check_binding(lock, env, team, ROLES, "lock.json")
    replay = {
        key: value
        for key, value in expected.items()
        if key in TrialLock.model_fields
        and key not in {"schema_version", "task", "verifier", "extra_instructions"}
    }
    registered_lock = TrialLock.model_validate(
        {
            **replay,
            "task": {
                "name": TASK_DIR.name,
                "type": "local",
                "digest": task["digest"],
            },
            "verifier": {**expected["verifier"], "environment_mode": "shared"},
        }
    )
    native_lock = TrialLock.model_validate(lock)
    exclude = {"task": {"path", "version"}}
    context = {"redact_sensitive_env": False}
    require(
        same(
            native_lock.model_dump(mode="json", context=context, exclude=exclude),
            registered_lock.model_dump(mode="json", context=context, exclude=exclude),
        ),
        "lock.json differs from registered native configuration",
    )


def _check_result(result: Record, cell: Record, task: Record) -> str:
    require(
        type(result.get("schema_version")) is int and result["schema_version"] == 1,
        "result.json is not version 1",
    )
    require(canonical_uuid(result.get("id")), "invalid native trial ID")
    require(
        result.get("trial_name") == cell["ticket"]
        and result.get("task_name") == task["name"]
        and result.get("task_checksum") == task["checksum"],
        "native result differs from registration",
    )
    start = _timestamp(result.get("started_at"))
    finished = result.get("finished_at")
    if finished is not None:
        require(_timestamp(finished) >= start, "native trial ends before it starts")
    require("exception_info" in result, "missing native trial error record")
    if result["exception_info"] is not None:
        return "native_error"
    if finished is None:
        return "incomplete"
    require(result.get("step_results") in (None, []), "unexpected native step results")
    require(
        result.get("verifier_environment_mode") == "shared",
        "native result verifier mode differs from the shared supply world",
    )
    seats = result.get("seat_results")
    if type(seats) is not list or len(seats) != 2:
        raise Invalid("native result does not contain two seat results")
    seat_map(seats, "native seat results", ROLES)
    for seat in seats:
        require(
            seat.get("under_test") is True and "exception_info" in seat,
            "missing native seat error record",
        )
    if any(
        seat["exception_info"] is not None
        or seat.get("execution_disposition")
        in ("raised", "cancelled", "stop_requested")
        for seat in seats
    ):
        return "native_error"
    require(type(result.get("reward_valid")) is bool, "missing native reward validity")
    if any(seat.get("execution_disposition") != "returned" for seat in seats):
        return "incomplete"
    return "usable" if result["reward_valid"] else "native_error"


def _claim_id(seen: set[str], identifier: object, label: str) -> None:
    if not isinstance(identifier, str) or not canonical_uuid(identifier):
        raise Invalid(f"invalid {label} ID")
    require(identifier not in seen, f"duplicate {label} or native/world ID")
    seen.add(identifier)


def _evaluate(
    trial: Path,
    study: Path,
    cell: Record,
    enrolled: Record,
    seen: set[str],
    harbor: SimpleNamespace,
) -> tuple[str, Record | None]:
    team, env, expected = _expected(study, cell, enrolled["teams"], harbor)
    config, result, lock, receipt, public_reward = (
        _optional(trial, parts) for parts in (CONFIG, RESULT, LOCK, RECEIPT, REWARD)
    )
    if config is not None:
        _check_config(config, expected, team, env, harbor, "config.json")
    if lock is not None:
        _check_lock(lock, enrolled["task"], expected, team, env)
    if receipt is not None:
        _claim_id(seen, receipt.get("run"), "world")
        require(
            receipt.pop("ticket", None) == cell["ticket"]
            and same(receipt.get("case"), cell["case"]),
            "world receipt differs from registered cell",
        )
        panel._grade(receipt)
    if public_reward is not None:
        require(
            set(public_reward) == {"reward"}
            and type(public_reward["reward"]) in (int, float)
            and public_reward["reward"] in (0, 1),
            "invalid public verifier reward",
        )
        if receipt is not None:
            require(
                public_reward["reward"] == receipt["reward"],
                "public reward differs from world receipt",
            )
    if result is None:
        return "incomplete", None
    _claim_id(seen, result.get("id"), "native trial")
    _check_config(
        result.get("config"), expected, team, env, harbor, "result.json config"
    )
    status = _check_result(result, cell, enrolled["task"])
    if status != "usable":
        return status, None
    reward = native_reward(result)
    if public_reward is not None:
        require(
            public_reward["reward"] == reward,
            "native reward differs from public reward",
        )
    if receipt is not None:
        require(receipt["reward"] == reward, "native reward differs from world receipt")
    if config is None or lock is None or receipt is None or public_reward is None:
        return "incomplete", None
    if not sender_evidence.complete(team, result, receipt):
        return "incomplete", None
    return "usable", {
        **{role: cell[role] for role in ("wave", *ROLES)},
        "receipt": receipt,
    }


def _roots(roots: list[Path]) -> list[Path]:
    if not 1 <= len(roots) <= MAX_ROOTS:
        raise ValueError(f"give 1 to {MAX_ROOTS} trials roots")
    seen = set()
    for root in roots:
        info = root.stat()
        key = (info.st_dev, info.st_ino)
        if not stat.S_ISDIR(info.st_mode) or key in seen:
            raise ValueError("invalid or duplicate trials root")
        seen.add(key)
    return roots


def _find(roots: list[Path], ticket: str, seen: set[tuple[int, int]]) -> Path | None:
    found = []
    for root in roots:
        path = root / ticket
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue
        key = (info.st_dev, info.st_ino)
        require(stat.S_ISDIR(info.st_mode), "ticket must name a plain trial directory")
        require(key not in seen, "duplicate physical trial directory")
        seen.add(key)
        found.append(path)
    require(len(found) <= 1, "duplicate ticket directories")
    return found[0] if found else None


def collect(
    study: Path, pin: str, roots: list[Path], *, replay_path: Path | None = None
) -> Record:
    enrolled = registration.load(study, pin)
    harbor = native_study.native()
    roots = _roots(roots)
    counts = Counter({status: 0 for status in STATUSES})
    rows = []
    identities: set[str] = set()
    directories: set[tuple[int, int]] = set()
    for cell in enrolled["cells"]:
        try:
            trial = _find(roots, cell["ticket"], directories)
            status, row = (
                ("missing", None)
                if trial is None
                else _evaluate(
                    trial, study.resolve(), cell, enrolled, identities, harbor
                )
            )
        except Invalid as error:
            raise ValueError(str(error)) from None
        counts[status] += 1
        if row is not None:
            rows.append(row)
    report = panel.summarize(enrolled["cases"], rows, source="collected_native_trials")
    report["intake"] = {"registration_sha256": pin, **dict(counts)}
    if replay_path is not None:
        from .replay import dump

        report["replay_sha256"] = dump(
            replay_path, pin, enrolled["task_files_sha256"], enrolled["cases"], rows
        )
    return report
