import hashlib
import json
from datetime import UTC, datetime, timedelta
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from harbor.models.agent.context import AgentContext, ModelUsage
from harbor.models.job.lock import build_trial_lock
from harbor.models.task.config import VerifierEnvironmentMode
from harbor.models.trial.config import TrialConfig
from harbor.models.trial.result import AgentInfo, SeatResult, TrialResult
from harbor.models.verifier.result import VerifierResult

from examples.native_evidence import Record
from examples.seatlab.supply_partners import intake, panel, registration, sender_study
from examples.seatlab.supply_partners.tasklib import TASK_DIR, supply
from examples.seatlab.visibility import deepseek


@pytest.fixture
def study(tmp_path):
    out = tmp_path / "sender"
    summary = sender_study.prepare(out)
    return out, summary


def test_sender_study_primary_cells_and_native_config(study):
    out, summary = study
    pin = summary["registration_sha256"]
    assert summary == {
        "registration_sha256": pin,
        "registered_trials": 72,
        "requested_trials": 36,
        "excluded_trials": 36,
        "launched_trials": 0,
    }
    assert list((out / "trials").iterdir()) == []
    enrolled = registration.load(out, pin)
    cases = [1, 11, 16, 21, 25, 30, 38, 42, 53]
    assert enrolled["cases"] == cases
    first, second = enrolled["teams"]
    assert first[1] == second[1]
    prefix = "examples.seatlab.supply_partners.direct:"
    assert first[1]["import_path"] == prefix + "SupplyReceiver"
    assert first[0]["import_path"] == prefix + "SupplySender"
    assert second[0] == {**first[0], "import_path": prefix + "CurrentFirstSender"}
    cells = sender_study.selected(out, pin)
    assert cells == [cell for cell in enrolled["cells"] if cell["routes"] == 0]
    assert len(cells) == 36
    assert {(c["case"], c["wave"], c["orders"], c["routes"]) for c in cells} == set(
        product(cases, range(2), range(2), (0,))
    )
    for cell in cells:
        request = sender_study.native_config(out, pin, cell)
        assert request == json.loads(
            (out / "configs" / f"{cell['ticket']}.json").read_text()
        )
        config = TrialConfig.model_validate(request)
        assert config.trial_name == cell["ticket"]
        assert config.task.path == TASK_DIR
        assert config.trials_dir == out / "trials"
        assert config.environment.env == {
            "SUPPLY_CASE": str(cell["case"]),
            "SUPPLY_TICKET": cell["ticket"],
        }
        assert [
            p.model_dump(mode="json", exclude_none=True) for p in config.participants
        ] == [enrolled["teams"][cell["orders"]][0], first[1]]
        assert all(
            p.name is None
            and p.model_name == "deepseek/deepseek-flash"
            and not p.env
            and not p.kwargs
            for p in config.participants
        )
    excluded = next(cell for cell in enrolled["cells"] if cell["routes"] == 1)
    with pytest.raises(ValueError, match="not a primary"):
        sender_study.native_config(out, pin, excluded)
    with pytest.raises(ValueError, match="not a primary"):
        sender_study.native_config(out, pin, {**cells[0], "routes": False})


def _rewrite(path: Path, value: Record) -> str:
    path.chmod(0o600)
    payload = json.dumps(value).encode()
    path.write_bytes(payload)
    return "sha256:" + hashlib.sha256(payload).hexdigest()


@pytest.mark.parametrize("change", ["cases", "sender-order", "receiver"])
def test_sender_study_rejects_a_repinned_different_design(study, change):
    out, summary = study
    pin = summary["registration_sha256"]
    record = registration.load(out, pin)
    if change == "cases":
        record["cases"][0] = 2
        for cell in record["cells"]:
            if cell["case"] == 1:
                cell["case"] = 2
    elif change == "sender-order":
        record["teams"].reverse()
    else:
        record["teams"][1][1] = registration.native.normalize(
            registration.native.native(), {"name": "nop", "seat": "routes"}
        )
    new_pin = _rewrite(out / "registration.json", record)
    with pytest.raises(ValueError, match="pin mismatch"):
        sender_study.selected(out, pin)
    with pytest.raises(ValueError, match="sender study (cases|rosters) differ"):
        sender_study.selected(out, new_pin)


@pytest.mark.parametrize(
    "change",
    [
        {"import_path": "pkg:Arbitrary"},
        {"import_path": registration.DIRECT_PREFIX + "SupplyReceiver"},
        {"model_name": "openai/gpt-5"},
        {"name": "oracle"},
        {"skip_model_parsing": True},
        {"env": {"DEEPSEEK_API_KEY": "${DEEPSEEK_API_KEY}"}},
        {"kwargs": {"temperature": 1}},
        {"base_url": "https://example.com"},
        {"model_api_key_name": "OTHER_KEY"},
        {"model_api_format": "openai_chat"},
    ],
)
def test_direct_enrollment_rejects_nonpilot_fields(tmp_path, change):
    member = {
        "seat": "orders",
        "import_path": registration.DIRECT_PREFIX + "SupplySender",
        "model_name": "deepseek/deepseek-flash",
    }
    first = tmp_path / "first.json"
    first.write_text(
        json.dumps(
            {"participants": [{**member, **change}, {"seat": "routes", "name": "nop"}]}
        )
    )
    out = tmp_path / "study"
    with pytest.raises(ValueError):
        registration.emit([1], first, first, out)
    assert not out.exists()


def _test_only_contexts(case: int) -> dict[str, AgentContext]:
    round_ = supply.Round(case)
    actions = {
        "orders": {"message": "Current order: graphite."},
        "routes": {"lane": 0, "release_tick": 180},
    }
    served = "DeepSeek-V4.1-Flash-1017"
    usage = ModelUsage(n_input_tokens=150, n_cache_tokens=20, n_output_tokens=30)
    contexts = {}
    for role, action in actions.items():
        view = round_.view(role)
        payload = json.dumps(
            view, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
        contexts[role] = AgentContext(
            n_input_tokens=usage.n_input_tokens,
            n_cache_tokens=usage.n_cache_tokens,
            n_output_tokens=usage.n_output_tokens,
            model_usage={served: usage},
            metadata={
                "role": role,
                "phase": "submitted",
                "published_revision": deepseek.REVISION,
                "served_model": served,
                "view_sha256": hashlib.sha256(payload).hexdigest(),
                "action": action,
            },
        )
        if role == "orders":
            round_.send(action["message"])
    return contexts


def _native_receipt(out: Path, pin: str) -> Path:
    cell = next(cell for cell in sender_study.selected(out, pin) if cell["orders"] == 1)
    config = TrialConfig.model_validate(sender_study.native_config(out, pin, cell))
    trial = out / "trials" / cell["ticket"]
    (trial / "verifier").mkdir(parents=True)
    enrolled = registration.load(out, pin)
    lock = build_trial_lock(
        trial_config=config,
        task_download_result=SimpleNamespace(
            path=TASK_DIR, content_hash=None, resolved_git_commit_id=None
        ),
    )
    start = datetime(2026, 1, 1, tzinfo=UTC)
    agents = [AgentInfo(name="fixture", version="fixture") for _ in config.participants]
    contexts = _test_only_contexts(cell["case"])
    result = TrialResult(
        id=UUID(int=1, version=4),
        task_name=enrolled["task"]["name"],
        trial_name=config.trial_name,
        trial_uri=trial.as_uri(),
        task_id=config.task.get_task_id(),
        task_checksum=enrolled["task"]["checksum"],
        config=config,
        agent_info=agents[0],
        verifier_result=VerifierResult(rewards={"reward": 0}),
        verifier_environment_mode=VerifierEnvironmentMode.SHARED,
        started_at=start,
        finished_at=start + timedelta(seconds=1),
        seat_results=[
            SeatResult(
                seat=p.seat,
                under_test=True,
                agent_info=agent,
                agent_result=contexts[p.seat],
                execution_disposition="returned",
            )
            for p, agent in zip(config.participants, agents, strict=True)
        ],
    )
    (trial / "config.json").write_text(config.model_dump_json(exclude={"agent"}))
    (trial / "result.json").write_text(result.model_dump_json())
    (trial / "lock.json").write_text(lock.model_dump_json(exclude_none=True))
    (trial / "verifier" / "reward.json").write_text('{"reward": 0}')
    (trial / "verifier" / "supply.json").write_text(
        json.dumps(
            {
                "schema": "mindustry.supply-run/v1",
                "run": str(UUID(int=2, version=4)),
                "case": cell["case"],
                "ticket": cell["ticket"],
                "engine_sha256": panel.ENGINE_SHA256,
                "request": [cell["case"] % 6, 0, 180],
                "engine": {
                    "deadline_tick": 180,
                    "end_tick": 360,
                    "at_deadline": [0, 0, 0],
                    "at_end": [0, 0, 0],
                },
                "reward": 0,
            }
        )
    )
    return trial


@pytest.mark.parametrize("artifact", ["config.json", "result.json", "lock.json"])
def test_sender_receipt_binds_actual_native_serialization(study, artifact):
    out, summary = study
    pin = summary["registration_sha256"]
    trial = _native_receipt(out, pin)
    report = intake.collect(out, pin, [out / "trials"])
    assert report["intake"]["usable"] == 1
    assert report["pairings"]["10"]["losses"] == 1
    path = trial / artifact
    record = json.loads(path.read_text())
    config = record["config"] if artifact == "result.json" else record
    config["participants"][0]["import_path"] = (
        registration.DIRECT_PREFIX + "SupplySender"
    )
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="participants differ"):
        intake.collect(out, pin, [out / "trials"])


@pytest.mark.parametrize("role", ["orders", "routes"])
@pytest.mark.parametrize(
    "failure",
    [
        "absent",
        "offline",
        "missing_view",
        "missing_model_usage",
        "unknown_model",
        "phase",
        "role",
        "revision",
        "zero_usage",
        "boolean_usage",
        "excess_cache",
        "other_model_usage",
        "invalid_action",
    ],
)
def test_direct_seat_without_completed_provider_evidence_is_unmeasured(
    study, role, failure
):
    out, summary = study
    pin = summary["registration_sha256"]
    trial = _native_receipt(out, pin)
    path = trial / "result.json"
    result = json.loads(path.read_text())
    seat = next(seat for seat in result["seat_results"] if seat["seat"] == role)
    context = seat["agent_result"]
    metadata = context["metadata"]
    if failure == "absent":
        seat["agent_result"] = None
    elif failure == "offline":
        metadata["served_model"] = "offline-test"
    elif failure == "unknown_model":
        metadata["served_model"] = "deepseek-other"
    elif failure == "phase":
        metadata["phase"] = "validating_reply"
    elif failure == "role":
        metadata["role"] = "routes" if role == "orders" else "orders"
    elif failure == "missing_view":
        del metadata["view_sha256"]
    elif failure == "missing_model_usage":
        context["model_usage"] = None
    elif failure == "revision":
        metadata["published_revision"] = "unverified"
    elif failure == "zero_usage":
        context["n_output_tokens"] = 0
    elif failure == "boolean_usage":
        context["n_output_tokens"] = True
    elif failure == "excess_cache":
        context["n_cache_tokens"] = context["n_input_tokens"] + 1
    elif failure == "other_model_usage":
        context["model_usage"] = {
            "deepseek-other": next(iter(context["model_usage"].values()))
        }
    elif failure == "invalid_action":
        metadata["action"] = (
            {"message": ""} if role == "orders" else {"lane": True, "release_tick": 180}
        )
    path.write_text(json.dumps(result))
    report = intake.collect(out, pin, [out / "trials"])
    assert report["intake"]["incomplete"] == 1
    assert report["intake"]["usable"] == 0
    assert report["pairings"]["10"]["losses"] == 0


@pytest.mark.parametrize("failure", ["lane", "release_tick", "dispatch"])
def test_direct_seat_evidence_binds_world_and_dispatch(study, failure):
    out, summary = study
    pin = summary["registration_sha256"]
    trial = _native_receipt(out, pin)
    path = trial / "result.json"
    result = json.loads(path.read_text())
    metadata = {
        seat["seat"]: seat["agent_result"]["metadata"]
        for seat in result["seat_results"]
    }
    match = "direct receiver action contradicts native world route"
    if failure == "lane":
        metadata["routes"]["action"]["lane"] = 1
    elif failure == "release_tick":
        metadata["routes"]["action"]["release_tick"] = 179
    else:
        metadata["orders"]["action"]["message"] = "Different dispatch."
        match = "direct routes view differs"
    path.write_text(json.dumps(result))
    with pytest.raises(ValueError, match=match):
        intake.collect(out, pin, [out / "trials"])
