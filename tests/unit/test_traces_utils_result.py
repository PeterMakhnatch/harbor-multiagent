import json
from pathlib import Path

import pytest

from harbor.models.trial.config import Participant, TrialConfig
from harbor.models.trial.result import AgentInfo, ModelInfo, SeatResult
from harbor.utils import traces_utils
from harbor.utils.optional_import import MissingExtraError
from harbor.utils.traces_utils import collect_conversations_from_trial


def _write_basic_trajectory(trial_dir: Path) -> None:
    agent_dir = trial_dir / "agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    trajectory = {
        "agent": {"name": "terminus-2", "model_name": "test-model"},
        "steps": [
            {"source": "system", "message": "Task instructions."},
            {
                "source": "agent",
                "message": "All done.",
                "observation": {"results": [{"content": "output"}]},
            },
        ],
    }
    (agent_dir / "trajectory.json").write_text(json.dumps(trajectory))


def _base_run_meta(trial_name: str) -> dict:
    return {
        "agent_name": "terminus-2",
        "model_name": "test-model",
        "model_provider": "test-provider",
        "start_time": "2024-01-01T00:00:00Z",
        "task_name": "test-task",
        "trial_name": trial_name,
        "run_id": "test-run",
    }


def test_collect_conversations_includes_reward(tmp_path):
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    trial_name = "trial-success__ABC"
    trial_dir = job_dir / trial_name
    trial_dir.mkdir()
    _write_basic_trajectory(trial_dir)

    result_payload = {
        "stats": {
            "evals": {
                "terminus-2": {
                    "reward_stats": {"reward": {"1.0": [trial_name]}},
                    "exception_stats": {},
                }
            }
        }
    }
    (job_dir / "result.json").write_text(json.dumps(result_payload))
    traces_utils._RESULT_JSON_CACHE.clear()

    conversations = collect_conversations_from_trial(
        trial_dir, _base_run_meta(trial_name)
    )
    assert conversations
    assert conversations[0]["result"] == "1.0"


def test_collect_conversations_prefers_exception(tmp_path):
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    trial_name = "trial-exception__ABC"
    trial_dir = job_dir / trial_name
    trial_dir.mkdir()
    _write_basic_trajectory(trial_dir)

    result_payload = {
        "stats": {
            "evals": {
                "terminus-2": {
                    "reward_stats": {"reward": {"0.0": [trial_name]}},
                    "exception_stats": {"AgentTimeoutError": [trial_name]},
                }
            }
        }
    }
    (job_dir / "result.json").write_text(json.dumps(result_payload))
    traces_utils._RESULT_JSON_CACHE.clear()

    conversations = collect_conversations_from_trial(
        trial_dir, _base_run_meta(trial_name)
    )
    assert conversations
    assert conversations[0]["result"] == "AgentTimeoutError"


def test_rows_to_dataset_requires_huggingface_extra(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "datasets":
            raise ImportError("no datasets")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    with pytest.raises(MissingExtraError, match="harbor\\[huggingface\\]"):
        traces_utils.rows_to_dataset([])


def _write_seat_trial(trial_dir: Path) -> dict:
    infos = {
        seat: AgentInfo(
            name=name,
            version="1",
            model_info=ModelInfo(name=f"model-{seat}", provider=f"provider-{seat}"),
        )
        for seat, name in (("a", "claude-code"), ("b", "codex"))
    }
    for seat in infos:
        agent_dir = trial_dir / "seats" / seat / "agent"
        agent_dir.mkdir(parents=True)
        steps = [{"source": "agent", "message": f"{seat} move {i}"} for i in range(2)]
        (agent_dir / "trajectory.json").write_text(json.dumps({"steps": steps}))
    config = TrialConfig(
        task={"path": "duel"},
        participants=[Participant(seat=s, name=i.name) for s, i in infos.items()],
    )
    raw = {
        "trial_name": trial_dir.name,
        "config": config.model_dump(mode="json"),
        "agent_info": infos["b"].model_dump(),
        "seat_results": [
            SeatResult(seat=s, under_test=s == "b", agent_info=i).model_dump()
            for s, i in infos.items()
        ],
    }
    (trial_dir / "result.json").write_text(json.dumps(raw))
    traces_utils._RESULT_JSON_CACHE.clear()
    return raw


def test_iter_trial_dirs_finds_seat_trials_without_nested_fakes(tmp_path):
    job = tmp_path / "job"
    for sub in ("b/seats/y/agent", "b/seats/x/agent", "a/agent", "a/steps/s/agent"):
        (job / sub).mkdir(parents=True)
    assert list(traces_utils.iter_trial_dirs(tmp_path)) == [job / "a", job / "b"]
    assert list(traces_utils.iter_trial_dirs(job / "b", recursive=False)) == [job / "b"]


@pytest.mark.parametrize("dropped", [None, "agent_info", "seat_results"])
def test_seat_run_metadata_uses_under_test_seat_not_default_oracle(tmp_path, dropped):
    raw = _write_seat_trial(tmp_path / "duel")
    assert raw["config"]["agent"]["name"] == "oracle"
    raw.pop(dropped, None)
    assert traces_utils._normalize_run_metadata(raw)["agent_name"] == "codex"


@pytest.mark.parametrize("chunk_size", [None, 1])
def test_export_traces_aligns_seat_rows_with_single_agent_rows(tmp_path, chunk_size):
    solo = tmp_path / "job" / "a-solo"
    _write_basic_trajectory(solo)
    (solo / "result.json").write_text('{"config": {"agent": {"name": "terminus-2"}}}')
    _write_seat_trial(tmp_path / "job" / "b-duel")
    ds = traces_utils.export_traces(
        solo.parent, episodes="last", chunk_size=chunk_size, use_rich_progress=False
    )
    assert list(ds["seat"]) == [None, "a", "b"]
    assert list(ds["agent"]) == ["terminus-2", "claude-code", "codex"]
    assert list(ds["model"]) == ["test-model", "model-a", "model-b"]
    assert list(ds["model_provider"])[1:] == ["provider-a", "provider-b"]
    assert list(ds["episode"]) == ["episode-0", "episode-1", "episode-1"]
    assert "seat" not in collect_conversations_from_trial(solo, _base_run_meta("a"))[0]
