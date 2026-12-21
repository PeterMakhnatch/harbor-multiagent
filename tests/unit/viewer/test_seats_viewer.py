"""Seat-aware viewer routes and projections on the folder and API adapter backends."""

import json
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient

from harbor.models.job.lock import TrialLock
from harbor.models.trial.config import AgentConfig, Participant
from harbor.models.trial.result import AgentInfo, ModelInfo, SeatResult, TimingInfo
from harbor.server import projections
from harbor.viewer.server import create_app
from tests.unit.viewer.test_api_adapter import RemoteFixture
from tests.unit.viewer.test_sources import write_job

BACKENDS = ("folder", "adapter")
SEATS = ["rival", "solver"]
TRAJECTORY = {"schema_version": "ATIF-v1.6", "steps": []}
SOLVER_FILES = {
    "agent/trajectory.json": json.dumps(TRAJECTORY),
    "agent/command-0/stdout.txt": "moved",
    "artifacts/board.txt": "x",
}
SCOPED_ROUTES = ("trajectory", "agent-logs", "files", "files/agent/x.txt", "artifacts")
REJECTED = [
    ({"step": "one", "seat": "solver"}, 400),
    ({"seat": "../agent"}, 400),
    ({"seat": ".."}, 400),
    ({"seat": ""}, 400),
    ({"seat": "ghost"}, 404),
    ({"seat": "stray"}, 404),
]


def write_seat_job(folder):
    """A two-seat trial whose second participant is the one under test."""
    job, result, trial = write_job(folder)
    now = result.started_at
    running = TimingInfo(started_at=now)
    finished = TimingInfo(started_at=now, finished_at=now)
    participants = [
        Participant(seat="rival", name="nop", kwargs={"reasoning_effort": "low"}),
        Participant(
            seat="solver",
            name="codex",
            model_name="openai/gpt-x",
            kwargs={"reasoning_effort": "high"},
        ),
    ]
    seated = {"agent": AgentConfig(), "participants": participants}
    config = result.config.model_copy(update=seated)
    model = ModelInfo(name="gpt-x", provider="openai")
    result = result.model_copy(
        update={
            "config": config,
            "agent_info": AgentInfo(name="codex", version="1", model_info=model),
            "seat_results": [
                SeatResult(seat="rival", under_test=False, agent_execution=running),
                SeatResult(seat="solver", under_test=True, agent_execution=finished),
            ],
        }
    )
    lock = TrialLock.model_validate_json((trial / "lock.json").read_text())
    (trial / "lock.json").write_text(lock.model_copy(update=seated).model_dump_json())
    (trial / "config.json").write_text(config.model_dump_json(exclude={"agent"}))
    (trial / "result.json").write_text(result.model_dump_json())
    for path, text in SOLVER_FILES.items():
        target = trial / "seats" / "solver" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    (trial / "seats" / "rival" / "agent").mkdir(parents=True)
    (trial / "seats" / "stray").mkdir()
    return job, result, trial


@contextmanager
def open_viewer(folder, backend, *, finished=True):
    job, _, trial = write_seat_job(folder)
    if not finished:
        (trial / "result.json").unlink()
    adapter = backend == "adapter"
    # RemoteFixture is not a FolderSource, so the app serves the API adapter routes.
    source: Any = RemoteFixture(folder) if adapter else None
    app = create_app(folder, source=source)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        trials = f"/api/jobs/{job.id if adapter else 'example'}/trials"
        (row,) = client.get(trials).json()["items"]
        yield client, f"{trials}/{row.get('route_id') or row['name']}", row


@pytest.fixture(params=BACKENDS)
def viewer(request, tmp_path):
    with open_viewer(tmp_path, request.param) as opened:
        yield opened


def test_seats_listing(viewer):
    client, trial, _ = viewer
    response = client.get(f"{trial}/seats")
    assert response.status_code == 200, response.text
    rival, solver = (list(seat.values()) for seat in response.json()["seats"])
    # name, under_test, agent_name, reasoning_effort, model_provider, model_name
    assert rival[:6] == ["rival", False, "nop", "low", None, None]
    assert solver[:6] == ["solver", True, "codex", "high", "openai", "gpt-x"]
    # status, error_type, n_files, has_trajectory, has_logs
    assert rival[6:] == ["running", None, 0, False, False]
    assert solver[6:] == ["completed", None, 3, True, True]


def test_seat_scoped_reads(viewer):
    client, trial, _ = viewer
    seat = {"seat": "solver"}
    assert client.get(f"{trial}/trajectory").json() is None
    assert client.get(f"{trial}/trajectory", params=seat).json() == TRAJECTORY
    assert client.get(f"{trial}/trajectory", params={"seat": "rival"}).json() is None
    logs = client.get(f"{trial}/agent-logs", params=seat).json()
    assert logs["commands"] == [{"index": 0, "content": "moved"}]
    listing = client.get(f"{trial}/files", params=seat).json()
    assert {f["path"] for f in listing if not f["is_dir"]} == set(SOLVER_FILES)
    stdout = client.get(f"{trial}/files/agent/command-0/stdout.txt", params=seat)
    assert stdout.text == "moved"
    artifacts = client.get(f"{trial}/artifacts", params=seat).json()
    assert [f["path"] for f in artifacts["files"]] == ["board.txt"]


def test_seat_validation(viewer):
    client, trial, _ = viewer
    for route in SCOPED_ROUTES:
        for params, status in REJECTED:
            response = client.get(f"{trial}/{route}", params=params)
            assert response.status_code == status, (route, params, response.text)


def test_trial_reports_the_participant_under_test(viewer):
    client, trial, row = viewer
    assert (row["agent_name"], row["reasoning_effort"]) == ("codex", "high")
    # The SQL projection keeps the configured model string, provider prefix included.
    assert row["model_provider"] == "openai" and row["model_name"].endswith("gpt-x")
    detail = client.get(trial).json()
    assert [p["seat"] for p in detail["config"]["participants"]] == SEATS
    assert [s["seat"] for s in detail["seat_results"]] == SEATS


@pytest.mark.parametrize("backend", BACKENDS)
def test_in_progress_trial_reports_the_first_participant(tmp_path, backend):
    with open_viewer(tmp_path, backend, finished=False) as (client, trial, row):
        assert (row["agent_name"], row["reasoning_effort"]) == ("nop", "low")
        detail = client.get(trial).json()
        assert detail["agent_info"]["name"] == "nop"
        assert [p["seat"] for p in detail["config"]["participants"]] == SEATS
        assert detail.get("seat_results") is None
        seats = client.get(f"{trial}/seats").json()["seats"]
        assert [(s["status"], s["under_test"]) for s in seats] == [
            ("pending", None)
        ] * 2
        assert [s["has_trajectory"] for s in seats] == [False, True]


@pytest.mark.parametrize("seated", [True, False])
def test_projections(tmp_path, seated):
    _, result, trial = (write_seat_job if seated else write_job)(tmp_path)
    lock = TrialLock.model_validate_json((trial / "lock.json").read_text())
    fields = ("agent_name", "model_name", "reasoning_effort")
    queued = projections.input_projection(result.config, lock)
    finished = projections.result_projection(result)
    assert [queued[f] for f in fields] == ["nop", None, "low" if seated else None]
    expected = ["codex", "openai/gpt-x", "high"] if seated else ["nop", None, None]
    assert [finished[f] for f in fields] == expected
    assert projections.current_phase(result) == ("agent_execution" if seated else None)
