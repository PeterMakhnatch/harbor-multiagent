import hashlib
import re
from datetime import datetime
from pathlib import Path
from typing import cast

from ... import native_evidence as evidence
from ...native_evidence import Record
from .handoff_native import PARTICIPANTS, PREFIX, ROLES
from .handoff_tape import pin
from .tasklib import runtime, supply

TICKET = re.compile(r"ms-[a-f0-9]{24}")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
PIN = re.compile(r"sha256:[a-f0-9]{64}")
FIELDS = {
    "id",
    "arm",
    "ticket",
    "case",
    "request",
    "engine",
    "reward",
    "view_pins",
    "action_pins",
}
FILES = {
    "config": (("config.json",), 1 << 20),
    "result": (("result.json",), 8 << 20),
    "lock": (("lock.json",), 1 << 20),
    "supply": (("verifier", "supply.json"), 16384),
    "reward": (("verifier", "reward.json"), 4096),
}


class Rejected(Exception):
    pass


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise Rejected(reason)


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return (
        type(value) is str
        and len(value) <= 128
        and pattern.fullmatch(value) is not None
    )


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _identity(expectation: object) -> Record:
    record = expectation if type(expectation) is dict else {}
    return {
        "id": record.get("id") if _matches(ID, record.get("id")) else None,
        "arm": record.get("arm")
        if record.get("arm") in ("baseline", "candidate")
        else None,
        "ticket": record.get("ticket")
        if _matches(TICKET, record.get("ticket"))
        else None,
    }


def _expectation(expected: Record) -> None:
    _require(type(expected) is dict and expected.keys() == FIELDS, "expectation")
    _require(
        all(value is not None for value in _identity(expected).values()), "expectation"
    )
    _require(
        type(expected["case"]) is int and 0 <= expected["case"] < supply.CASE_COUNT,
        "expectation",
    )
    _require(
        type(expected["reward"]) is int and expected["reward"] in (0, 1), "expectation"
    )
    for key in ("view_pins", "action_pins"):
        pins = expected[key]
        _require(type(pins) is dict and pins.keys() == set(ROLES), "expectation")
        _require(all(_matches(PIN, pins[role]) for role in ROLES), "expectation")


def _object(data: bytes) -> Record:
    return evidence.strict_object(data, "native artifact")


def _load(trial: Path) -> tuple[dict[str, Record], dict[str, str]]:
    records, hashes = {}, {}
    for name, (parts, limit) in FILES.items():
        try:
            data = evidence.read_bytes(trial, parts, limit)
        except evidence.Incomplete:
            continue
        records[name] = _object(data)
        hashes[name] = _sha(data)
    if records.keys() != FILES.keys():
        raise evidence.Incomplete("artifacts")
    return records, hashes


def _timestamp(value: object) -> datetime:
    if type(value) is not str or len(value) > 64:
        raise Rejected("trial_result")
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        raise Rejected("trial_result") from None
    _require(result.utcoffset() is not None, "trial_result")
    return result


def _without_null(record: Record) -> Record:
    return {key: value for key, value in record.items() if value is not None}


def _seats(value: object, reason: str) -> dict[str, Record]:
    if type(value) is not list or len(value) != 2:
        raise Rejected(reason)
    result: dict[str, Record] = {}
    for member in value:
        if not isinstance(member, dict):
            raise Rejected(reason)
        record = cast(Record, member)
        role = record.get("seat")
        if not isinstance(role, str) or role not in ROLES or role in result:
            raise Rejected(reason)
        result[role] = record
    _require(result.keys() == set(ROLES), reason)
    return result


def _task_binding(
    config: Record, lock: Record, result: Record, identity: Record
) -> None:
    task = config.get("task")
    pinned = lock.get("task")
    if type(task) is not dict or type(pinned) is not dict:
        raise Rejected("task_binding")
    path = task.get("path")
    _require(
        type(path) is str
        and 0 < len(path) <= 4096
        and Path(path).name == "mindustry-supply",
        "task_binding",
    )
    _require(
        all(
            task.get(key) is None
            for key in ("git_url", "git_commit_id", "name", "ref", "source")
        ),
        "task_binding",
    )
    _require(
        pinned.get("type") == "local"
        and pinned.get("name") == "mindustry-supply"
        and pinned.get("path") == path
        and pinned.get("digest") == identity["digest"],
        "task_binding",
    )
    _require(
        all(pinned.get(key) is None for key in ("git_url", "git_commit_id", "source")),
        "task_binding",
    )
    _require(
        result.get("task_name") == identity["name"]
        and result.get("task_id") == {"path": path}
        and result.get("source") is None,
        "task_binding",
    )
    _require(result.get("task_checksum") == identity["checksum"], "task_binding")


def _config_binding(
    config: Record, lock: Record, result: Record, expected: Record
) -> dict[str, Record]:
    _require(
        type(config.get("schema_version")) is int and config["schema_version"] == 1,
        "source_config",
    )
    _require(
        type(lock.get("schema_version")) is int and lock["schema_version"] == 2,
        "source_config",
    )
    nested = result.get("config")
    _require(
        type(nested) is dict
        and evidence.same({k: v for k, v in nested.items() if k != "agent"}, config),
        "source_config",
    )
    _require(config.get("trial_name") == expected["ticket"], "ticket")
    for item in (config, lock):
        _require(
            item.get("install_only") is False
            and item.get("source_trial") is None
            and item.get("user_agent") is None,
            "source_config",
        )
        _require(
            not item.get("extra_instructions")
            and not item.get("extra_instruction_paths"),
            "source_config",
        )
    env = config.get("environment")
    verifier = config.get("verifier")
    locked_verifier = lock.get("verifier")
    if (
        type(env) is not dict
        or type(verifier) is not dict
        or type(locked_verifier) is not dict
    ):
        raise Rejected("source_config")
    _require(
        env.get("type") == "docker"
        and env.get("delete") is True
        and env.get("env")
        == {"SUPPLY_CASE": str(expected["case"]), "SUPPLY_TICKET": expected["ticket"]},
        "source_config",
    )
    _require(
        all(
            not env.get(key)
            for key in (
                "import_path",
                "kwargs",
                "mounts",
                "extra_docker_compose",
                "extra_allowed_hosts",
            )
        ),
        "source_config",
    )
    _require(
        evidence.same(_without_null(env), _without_null(lock.get("environment", {}))),
        "source_config",
    )
    _require(
        verifier.get("disable") is False
        and locked_verifier.get("environment_mode") == "shared",
        "source_config",
    )
    _require(
        evidence.same(
            _without_null(verifier),
            {
                k: v
                for k, v in _without_null(locked_verifier).items()
                if k != "environment_mode"
            },
        ),
        "source_config",
    )
    for key in (
        "timeout_multiplier",
        "agent_timeout_multiplier",
        "verifier_timeout_multiplier",
        "agent_setup_timeout_multiplier",
        "environment_build_timeout_multiplier",
        "override_error_policy",
        "artifacts",
    ):
        _require(evidence.same(config.get(key), lock.get(key)), "source_config")
    team = _seats(config.get("participants"), "participants")
    locked = _seats(lock.get("participants"), "participants")
    for role in ROLES:
        _require(
            evidence.same(_without_null(team[role]), _without_null(locked[role])),
            "participants",
        )
    return team


def _agent_name(role: str) -> str:
    return "seatlab-recorded-" + role


def _participants(team: dict[str, Record], expected: Record) -> None:
    round_ = supply.Round(expected["case"])
    for role in ROLES:
        member = team[role]
        _require(
            member.get("import_path") == PREFIX + PARTICIPANTS[role]
            and member.get("name") in (None, _agent_name(role)),
            "participants",
        )
        _require(
            all(
                not member.get(key)
                for key in (
                    "env",
                    "skills",
                    "mcp_servers",
                    "extra_allowed_hosts",
                    "resume_trajectory",
                    "load_trajectory",
                )
            ),
            "participants",
        )
        _require(
            all(
                member.get(key) is None
                for key in (
                    "model_name",
                    "model_api_key_name",
                    "base_url",
                    "model_api_format",
                )
            ),
            "participants",
        )
        kwargs = member.get("kwargs")
        if type(kwargs) is not dict:
            raise Rejected("participants")
        _require(
            {"ticket", "action", "expected_view_pin"}
            <= kwargs.keys()
            <= {"ticket", "action", "expected_view_pin", "extra_env", "model_name"},
            "participants",
        )
        _require(
            not kwargs.get("extra_env") and kwargs.get("model_name") is None,
            "participants",
        )
        _require(
            kwargs["ticket"] == expected["ticket"]
            and kwargs["expected_view_pin"] == expected["view_pins"][role],
            "participants",
        )
        _require(pin(round_.view(role)) == expected["view_pins"][role], "view_pin")
        action = kwargs["action"]
        keys = {"message"} if role == "orders" else {"lane", "release_tick"}
        _require(
            type(action) is dict
            and action.keys() == keys
            and pin(action) == expected["action_pins"][role],
            "action_pin",
        )
        try:
            if role == "orders":
                round_.send(action["message"])
            else:
                round_.route(action["lane"], action["release_tick"])
        except ValueError:
            raise Rejected("action_pin") from None
    _require(evidence.same(list(round_.request()), expected["request"]), "request")


def _seat_results(result: Record, expected: Record) -> None:
    for role, seat in _seats(result.get("seat_results"), "seat_results").items():
        _require(
            seat.get("under_test") is True
            and "exception_info" in seat
            and seat["exception_info"] is None
            and seat.get("execution_disposition") == "returned",
            "seat_results",
        )
        info = seat.get("agent_info")
        _require(
            type(info) is dict
            and info.get("name") == _agent_name(role)
            and info.get("version") == "1.0.0"
            and info.get("model_info") is None,
            "seat_agent",
        )
        context = seat.get("agent_result")
        if type(context) is not dict:
            raise Rejected("seat_metadata")
        _require(
            all(
                value is None or (type(value) in (int, float) and value == 0)
                for value in (
                    context.get(field)
                    for field in (
                        "n_input_tokens",
                        "n_output_tokens",
                        "n_cache_tokens",
                        "cost_usd",
                    )
                )
            )
            and not context.get("model_usage"),
            "unexpected_model_usage",
        )
        metadata = context.get("metadata")
        wanted = {
            "source": "frozen_action_replay",
            "role": role,
            "phase": "submitted",
            "view_pin": expected["view_pins"][role],
            "action_pin": expected["action_pins"][role],
        }
        _require(evidence.same(metadata, wanted), "seat_metadata")


def _native_result(result: Record, expected: Record) -> tuple[int, int]:
    _require(
        type(result.get("schema_version")) is int and result["schema_version"] == 1,
        "trial_result",
    )
    _require(
        evidence.canonical_uuid(result.get("id"), version=4)
        and result.get("trial_name") == expected["ticket"],
        "trial_result",
    )
    _require(
        "exception_info" in result
        and result["exception_info"] is None
        and result.get("reward_valid") is True
        and result.get("verifier_environment_mode") == "shared",
        "trial_result",
    )
    _require(result.get("step_results") in (None, []), "trial_result")
    duration = _timestamp(result.get("finished_at")) - _timestamp(
        result.get("started_at")
    )
    _require(duration.days >= 0, "trial_result")
    elapsed_ms = (
        duration.days * 86400 + duration.seconds
    ) * 1000 + duration.microseconds // 1000
    _seat_results(result, expected)
    try:
        return evidence.native_reward(result), elapsed_ms
    except evidence.Invalid:
        raise Rejected("native_reward") from None


def _receipt(
    receipt: Record, public: Record, result: Record, expected: Record, reward: int
) -> None:
    _require(
        receipt.keys()
        == {
            "schema",
            "ticket",
            "run",
            "case",
            "engine_sha256",
            "request",
            "engine",
            "reward",
        },
        "native_receipt",
    )
    _require(
        receipt.get("schema") == "mindustry.supply-run/v1"
        and receipt.get("engine_sha256") == runtime.ENGINE_SHA256,
        "native_receipt",
    )
    _require(
        evidence.canonical_uuid(receipt.get("run"), version=4)
        and receipt["run"] != result["id"],
        "world_id",
    )
    _require(
        receipt["ticket"] == expected["ticket"]
        and evidence.same(receipt["case"], expected["case"]),
        "ticket",
    )
    _require(evidence.same(receipt["request"], expected["request"]), "request")
    _require(evidence.same(receipt["engine"], expected["engine"]), "stocks")
    try:
        recomputed = supply.score_request(
            receipt["case"], receipt["request"], receipt["engine"]
        )
    except ValueError:
        raise Rejected("native_receipt") from None
    _require(
        type(receipt["reward"]) is int
        and receipt["reward"] == recomputed == reward == expected["reward"],
        "native_reward",
    )
    _require(
        public.keys() == {"reward"}
        and type(public["reward"]) in (int, float)
        and public["reward"] == reward,
        "native_reward",
    )


def confirm(trial: Path, expectation: Record, task: Record) -> Record:
    issued = _identity(expectation)
    try:
        _expectation(expectation)
        _require(
            isinstance(trial, Path) and trial.name == expectation["ticket"], "ticket"
        )
        records, hashes = _load(trial)
        config, lock, result = (records[key] for key in ("config", "lock", "result"))
        _task_binding(config, lock, result, task)
        team = _config_binding(config, lock, result, expectation)
        _participants(team, expectation)
        reward, elapsed_ms = _native_result(result, expectation)
        _receipt(records["supply"], records["reward"], result, expectation, reward)
    except evidence.Incomplete:
        return {"status": "missing", **issued, "reason": "artifacts"}
    except Rejected as error:
        return {"status": "invalid", **issued, "reason": str(error)}
    except (
        evidence.Invalid,
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        OverflowError,
        RecursionError,
    ):
        return {"status": "invalid", **issued, "reason": "malformed_artifact"}
    return {
        "status": "confirmed",
        **issued,
        "trial_id": result["id"],
        "world_id": records["supply"]["run"],
        "native_reward": reward,
        "native_elapsed_ms": elapsed_ms,
        "stocks_matched": True,
        "source_sha256": hashes,
    }
