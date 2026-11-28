import json
import shutil
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from examples.seatlab.supply_partners import intake, panel, registration
from examples.seatlab.supply_partners.tasklib import TASK_DIR
from harbor.models.job.lock import build_trial_lock
from harbor.models.task.config import VerifierEnvironmentMode
from harbor.models.trial.config import TrialConfig
from harbor.models.trial.result import AgentInfo, SeatResult, TrialResult
from harbor.models.verifier.result import VerifierResult


def _write(path, value):
    path.write_text(json.dumps(value))


@pytest.fixture
def study(tmp_path):
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    for path, name in ((first, "oracle"), (second, "nop")):
        _write(
            path,
            {"participants": [{"seat": role, "name": name} for role in intake.ROLES]},
        )
    out = tmp_path / "study"
    pin = registration.emit([0], first, second, out)["registration_sha256"]
    return out, pin, registration.load(out, pin)


def _native(study, index, reward=0):
    out, _, enrolled = study
    cell = enrolled["cells"][index]
    ticket = cell["ticket"]
    trial = out / "trials" / ticket
    (trial / "verifier").mkdir(parents=True)
    config = TrialConfig.model_validate_json(
        (out / "configs" / f"{ticket}.json").read_text()
    )
    lock = build_trial_lock(
        trial_config=config,
        task_download_result=SimpleNamespace(
            path=TASK_DIR, content_hash=None, resolved_git_commit_id=None
        ),
    )
    start = datetime(2026, 1, 1, tzinfo=UTC)
    agents = []
    for participant in config.participants:
        assert participant.name is not None
        agents.append(AgentInfo(name=participant.name, version="fixture"))
    result = TrialResult(
        id=UUID(int=index + 1, version=4),
        task_name=enrolled["task"]["name"],
        trial_name=ticket,
        trial_uri=trial.as_uri(),
        task_id=config.task.get_task_id(),
        task_checksum=enrolled["task"]["checksum"],
        config=config,
        agent_info=agents[0],
        verifier_result=VerifierResult(rewards={"reward": reward}),
        verifier_environment_mode=VerifierEnvironmentMode.SHARED,
        started_at=start,
        finished_at=start + timedelta(seconds=1),
        seat_results=[
            SeatResult(
                seat=p.seat,
                under_test=True,
                agent_info=agent,
                execution_disposition="returned",
            )
            for p, agent in zip(config.participants, agents, strict=True)
        ],
    )
    (trial / "config.json").write_text(config.model_dump_json(exclude={"agent"}))
    (trial / "result.json").write_text(result.model_dump_json())
    (trial / "lock.json").write_text(lock.model_dump_json(exclude_none=True))
    inventory = [reward, 0, 0]
    _write(
        trial / "verifier" / "supply.json",
        {
            "schema": "mindustry.supply-run/v1",
            "run": str(UUID(int=index + 100, version=4)),
            "case": cell["case"],
            "ticket": ticket,
            "engine_sha256": panel.ENGINE_SHA256,
            "request": [0, 0 if reward else -1, 0],
            "engine": {
                "deadline_tick": 180,
                "end_tick": 360,
                "at_deadline": inventory,
                "at_end": inventory,
            },
            "reward": reward,
        },
    )
    _write(trial / "verifier" / "reward.json", {"reward": reward})
    return trial


def _collect(study, *roots):
    out, pin, _ = study
    return intake.collect(out, pin, [out / "trials", *roots])


def _change(trial, name, change):
    path = trial / name
    record = json.loads(path.read_text())
    change(record)
    _write(path, record)


def test_intake_counts_errors_and_partial_evidence_as_unknown(study):
    _native(study, 0, 1)
    _native(study, 1, 0)
    failed = _native(study, 2, 1)
    _change(
        failed,
        "result.json",
        lambda r: r["seat_results"][0].update(
            exception_info={"exception_type": "AgentTimeoutError"}
        ),
    )
    partial = _native(study, 3, 1)
    (partial / "verifier" / "reward.json").unlink()
    unfinished = _native(study, 4, 1)
    _change(unfinished, "result.json", lambda r: r.update(finished_at=None))
    report = _collect(study)
    assert report["source"] == "collected_native_trials"
    assert report["intake"] == {
        "registration_sha256": study[1],
        "usable": 2,
        "missing": 3,
        "incomplete": 2,
        "native_error": 1,
    }
    assert report["coverage"] == {
        "requested": 8,
        "observed": 2,
        "unknown": 6,
        "complete": False,
    }
    assert sum(report["pairings"][key]["wins"] for key in ("00", "01", "10", "11")) == 1
    assert (
        sum(report["pairings"][key]["losses"] for key in ("00", "01", "10", "11")) == 1
    )
    serialized = json.dumps(report)
    assert all(cell["ticket"] not in serialized for cell in study[2]["cells"])
    assert str(study[0]) not in serialized


def test_intake_exports_partial_outcomes_for_replay(study, tmp_path):
    from examples.seatlab.supply_partners import replay

    _native(study, 0, 1)
    _native(study, 1, 0)
    partial = _native(study, 2, 1)
    (partial / "verifier" / "reward.json").unlink()
    out, pin, enrolled = study
    path = tmp_path / "outcomes.json"
    report = intake.collect(out, pin, [out / "trials"], replay_path=path)
    digest = report["replay_sha256"]
    published = replay.load(path, digest)
    assert published["source"] == "published_native_outcomes"
    assert published["coverage"] == {
        "requested": 8,
        "observed": 2,
        "unknown": 6,
        "complete": False,
    }
    for key in ("coverage", "pairings", "contrasts"):
        assert published[key] == report[key]
    assert (
        published["pairings"]["home"]["wins"] + published["pairings"]["mixed"]["wins"]
        == 1
    )
    assert (
        published["pairings"]["home"]["losses"]
        + published["pairings"]["mixed"]["losses"]
        == 1
    )
    payload = path.read_bytes()
    assert all(cell["ticket"].encode() not in payload for cell in enrolled["cells"])
    assert str(out).encode() not in payload
    assert str(path) not in json.dumps(report)
    with pytest.raises((OSError, ValueError)):
        intake.collect(out, pin, [out / "trials"], replay_path=path)
    assert path.read_bytes() == payload


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("config.json", lambda r: r["participants"][0].update(model_name="other")),
        ("config.json", lambda r: r.update(install_only=True)),
        (
            "result.json",
            lambda r: r["config"]["environment"]["env"].update(SUPPLY_CASE="1"),
        ),
        ("result.json", lambda r: r.update(task_checksum="0" * 64)),
        ("result.json", lambda r: r["verifier_result"]["rewards"].update(reward=0)),
        ("result.json", lambda r: r.update(finished_at="2026-01-01T00:00:00")),
        ("lock.json", lambda r: r["task"].update(digest="sha256:" + "0" * 64)),
        ("lock.json", lambda r: r["task"].update(name="another-game")),
        ("lock.json", lambda r: r["environment"]["env"].update(SUPPLY_TICKET="other")),
        ("lock.json", lambda r: r["participants"][1].update(model_name="other")),
        ("lock.json", lambda r: r["verifier"].update(disable=True)),
        ("verifier/supply.json", lambda r: r.update(ticket="ms-" + "0" * 24)),
        ("verifier/supply.json", lambda r: r.update(case=1)),
        ("verifier/supply.json", lambda r: r["engine"].update(at_end=[0, 0, 0])),
        ("verifier/reward.json", lambda r: r.update(reward=0)),
    ],
)
def test_intake_rejects_conflicting_evidence(study, name, change):
    trial = _native(study, 0, 1)
    _change(trial, name, change)
    with pytest.raises(ValueError):
        _collect(study)


@pytest.mark.parametrize(
    ("name", "key"), [("result.json", "id"), ("verifier/supply.json", "run")]
)
def test_intake_rejects_duplicate_ids_even_from_incomplete_trials(study, name, key):
    first, second = _native(study, 0), _native(study, 1)
    identifier = json.loads((first / name).read_text())[key]
    _change(second, name, lambda r: r.update({key: identifier}))
    (second / "verifier" / "reward.json").unlink()
    with pytest.raises(ValueError, match="duplicate"):
        _collect(study)


def test_intake_rejects_duplicate_ticket_even_if_one_is_incomplete(study, tmp_path):
    trial = _native(study, 0)
    other = tmp_path / "other"
    other.mkdir()
    shutil.copytree(trial, other / trial.name)
    (other / trial.name / "result.json").unlink()
    with pytest.raises(ValueError, match="duplicate ticket"):
        _collect(study, other)


def test_intake_ignores_unregistered_paths_and_accepts_portable_task_binding(study):
    trial = _native(study, 0, 1)
    out, _, _ = study
    (out / "trials" / "unregistered").mkdir()
    _change(
        trial,
        "config.json",
        lambda r: r["task"].update(path="/another/root/mindustry-supply"),
    )
    _change(
        trial,
        "result.json",
        lambda r: r["config"]["task"].update(path="/another/root/mindustry-supply"),
    )
    _change(
        trial,
        "lock.json",
        lambda r: r["task"].update(path="/another/root/mindustry-supply"),
    )
    assert _collect(study)["coverage"]["observed"] == 1
