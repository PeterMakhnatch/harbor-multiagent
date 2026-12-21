from __future__ import annotations

import json
import os
import signal
import stat
import tarfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from harbor_client.errors import ApiError

from harbor.download import downloader as download_module
from harbor.download.downloader import Downloader
from harbor.models.agent.context import AgentContext
from harbor.models.job.result import JobResult
from harbor.models.trial.config import TaskConfig, TrialConfig
from harbor.models.trial.result import (
    AgentInfo,
    ExceptionInfo,
    ModelInfo,
    TrialResult,
)
from harbor.models.verifier.result import VerifierResult
from harbor_client.types.trial_summary import TrialSummary
from tests.unit.artifact_fixtures import (
    trial_detail,
    trial_summary,
    items,
    sdk_mock,
    set_job,
    TRIAL_DETAILS,
)


def _fixture_archive(archives, kind, resource_id):
    if kind == "job":
        raise ApiError(status_code=404)
    return archives[f"trials/{resource_id}/trial.tar.gz"]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _trial_rows(*rows: dict[str, object]) -> list[TrialSummary]:
    return [trial_summary(**row) for row in rows]


def _make_job_archive(
    job_name: str,
    trial_names: list[str],
    *,
    include_job_log: bool = True,
) -> bytes:
    """Build a tarball that mirrors what `harbor upload` uploads for a job.

    Layout: ``{job_name}/config.json``, ``{job_name}/result.json``,
    ``{job_name}/job.log`` (optional), and one subdir per trial containing
    the minimal set of files the viewer and CLI both expect.
    """
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:

        def _add_str(path: str, content: str) -> None:
            data = content.encode()
            info = tarfile.TarInfo(name=path)
            info.size = len(data)
            tar.addfile(info, BytesIO(data))

        _add_str(f"{job_name}/config.json", '{"job_name": "stub"}')
        _add_str(f"{job_name}/result.json", '{"stub": true}')
        if include_job_log:
            _add_str(f"{job_name}/job.log", "job log")
        for trial_name in trial_names:
            _add_str(f"{job_name}/{trial_name}/config.json", "{}")
            _add_str(f"{job_name}/{trial_name}/result.json", "{}")
            _add_str(f"{job_name}/{trial_name}/agent/trajectory.json", '{"steps": []}')
            _add_str(f"{job_name}/{trial_name}/verifier/reward.txt", "1.0")
            _add_str(f"{job_name}/{trial_name}/trial.log", "t log")
    return buf.getvalue()


def _make_trial_result(trial_name: str) -> TrialResult:
    task_config = TaskConfig(path=Path("/tmp/task"))
    return TrialResult(
        task_name=f"task-{trial_name}",
        trial_name=trial_name,
        trial_uri=f"file:///trials/{trial_name}",
        task_id=task_config.get_task_id(),
        task_checksum="deadbeef",
        config=TrialConfig(
            task=task_config,
            trial_name=trial_name,
            job_id=uuid4(),
        ),
        agent_info=AgentInfo(
            name="oracle",
            version="1.0",
            model_info=ModelInfo(name="model", provider="provider"),
        ),
        agent_result=AgentContext(
            n_input_tokens=10,
            n_cache_tokens=1,
            n_output_tokens=5,
            cost_usd=0.01,
        ),
        verifier_result=VerifierResult(rewards={"reward": 1.0}),
        started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        finished_at=datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc),
    )


def _make_trial_archive(
    trial_name: str, *, trial_result: TrialResult | None = None
) -> bytes:
    """Mirror `_create_trial_archive` output: full trial_dir at the root."""
    trial_result = trial_result or _make_trial_result(trial_name)
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:

        def _add_str(path: str, content: str) -> None:
            data = content.encode()
            info = tarfile.TarInfo(name=path)
            info.size = len(data)
            tar.addfile(info, BytesIO(data))

        _add_str("config.json", trial_result.config.model_dump_json())
        _add_str("result.json", trial_result.model_dump_json())
        _add_str("agent/trajectory.json", '{"steps": []}')
        _add_str("verifier/reward.txt", "1.0")
        _add_str("trial.log", "t log")
    return buf.getvalue()


def _make_invalid_trial_archive() -> bytes:
    """Build a trial archive whose result.json cannot validate as TrialResult."""
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b'{"not": "a trial result"}'
        info = tarfile.TarInfo(name="result.json")
        info.size = len(data)
        tar.addfile(info, BytesIO(data))
    return buf.getvalue()


def _small_archive(
    files: dict[str, bytes], *, mode: int = 0o644, directories: tuple[str, ...] = ()
) -> bytes:
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in directories:
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE
            tar.addfile(info)
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = mode
            tar.addfile(info, BytesIO(content))
    return buf.getvalue()


@pytest.fixture
def mock_downloader():
    api = sdk_mock()
    with (
        patch("harbor.download.downloader.create_client", return_value=api),
        patch("harbor.download.downloader.require_api_credential") as credential,
    ):
        downloader = Downloader()
        downloader._credential_check = credential
        downloader._download_archive = AsyncMock()
        api._archive_mock = downloader._download_archive
        yield downloader


# ---------------------------------------------------------------------------
# download_job
# ---------------------------------------------------------------------------


class TestDownloadJob:
    @pytest.mark.asyncio
    async def test_extracts_full_tree(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        job_id = uuid4()
        archive = _make_job_archive("my-job", ["t1", "t2"])
        set_job(
            mock_downloader._api,
            {
                "id": str(job_id),
                "job_name": "my-job",
                "archive_path": f"{job_id}/job.tar.gz",
            },
        )
        mock_downloader._download_archive.return_value = archive

        result = await mock_downloader.download_job(job_id, tmp_path)

        assert result.output_dir == tmp_path / "my-job"
        assert result.archive_size_bytes == len(archive)
        assert (tmp_path / "my-job" / "config.json").exists()
        assert (tmp_path / "my-job" / "result.json").exists()
        assert (tmp_path / "my-job" / "job.log").exists()
        for trial in ("t1", "t2"):
            assert (tmp_path / "my-job" / trial / "config.json").exists()
            assert (tmp_path / "my-job" / trial / "result.json").exists()
            assert (tmp_path / "my-job" / trial / "agent" / "trajectory.json").exists()
            assert (tmp_path / "my-job" / trial / "trial.log").exists()

    @pytest.mark.asyncio
    async def test_not_accessible_raises(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        mock_downloader._api.jobs.get.return_value = None

        with pytest.raises(RuntimeError, match="not found or not accessible"):
            await mock_downloader.download_job(uuid4(), tmp_path)

        mock_downloader._download_archive.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_archive_path_raises(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        job_id = uuid4()
        set_job(
            mock_downloader._api,
            {
                "id": str(job_id),
                "job_name": "legacy",
                "archive_path": None,
                "config": {"job_name": "legacy"},
                "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": None,
                "n_planned_trials": None,
            },
        )
        mock_downloader._api.trials.list.return_value = items([])

        with pytest.raises(RuntimeError, match="no job archive and no trial rows"):
            await mock_downloader.download_job(job_id, tmp_path)

        mock_downloader._download_archive.assert_awaited_once_with("job", str(job_id))

    @pytest.mark.asyncio
    async def test_adds_trials_uploaded_after_the_job_archive(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        # A trial resumed after the job archive was uploaded is only in its
        # own archive and must still be downloaded.
        job_id = uuid4()
        archived, later = _make_trial_result("t1"), _make_trial_result("t2")
        buf = BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for name, content in {
                "my-job/config.json": "{}",
                "my-job/result.json": "{}",
                "my-job/t1/result.json": archived.model_dump_json(),
            }.items():
                info = tarfile.TarInfo(name=name)
                info.size = len(content.encode())
                tar.addfile(info, BytesIO(content.encode()))
        set_job(
            mock_downloader._api,
            {"id": str(job_id), "job_name": "my-job", "archive_path": "existing"},
        )
        mock_downloader._api.trials.list.return_value = items(
            _trial_rows(
                {"id": str(archived.id), "trial_name": "t1", "archive_path": "a"},
                {"id": str(later.id), "trial_name": "t2", "archive_path": "b"},
            )
        )
        archives = {"job": buf.getvalue(), str(later.id): _make_trial_archive("t2")}
        mock_downloader._download_archive.side_effect = lambda kind, resource_id: (
            archives["job" if kind == "job" else resource_id]
        )

        result = await mock_downloader.download_job(job_id, tmp_path)

        assert result.n_trials_added_after_archive == 1
        assert result.n_trials_downloaded == 2 and not result.reconstructed_from_trials
        assert (tmp_path / "my-job" / "t2" / "result.json").exists()
        assert mock_downloader._download_archive.await_count == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("include_retries", [False, True])
    async def test_retry_after_the_job_archive_replaces_the_archived_attempt(
        self, tmp_path: Path, mock_downloader: Downloader, include_retries: bool
    ) -> None:
        # The archive holds t1's failed first attempt; a retry with the same
        # trial name passed after the archive was uploaded.
        job_id = uuid4()
        failed = _make_trial_result("t1")
        failed.verifier_result = VerifierResult(rewards={"reward": 0.0})
        failed.exception_info = ExceptionInfo(
            exception_type="AgentTimeoutError",
            exception_message="timed out",
            exception_traceback="",
            occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        passed = _make_trial_result("t1")
        buf = BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for name, content in {
                "my-job/config.json": "{}",
                "my-job/job.log": "archived job log",
                "my-job/result.json": '{"stub": true}',
                "my-job/t1/result.json": failed.model_dump_json(),
            }.items():
                info = tarfile.TarInfo(name=name)
                info.size = len(content.encode())
                tar.addfile(info, BytesIO(content.encode()))
        set_job(
            mock_downloader._api,
            {
                "id": str(job_id),
                "job_name": "my-job",
                "archive_path": "existing",
                "started_at": "2026-01-01T00:00:00+00:00",
                "n_planned_trials": 1,
            },
        )
        retry_ids = [str(passed.id), str(failed.id)]
        attempts = _trial_rows(
            {
                "id": str(failed.id),
                "trial_name": "t1",
                "archive_path": "failed",
                "status": "failed",
                "retry_index": 0,
                "retry_count": 1,
                "retry_ids": retry_ids,
            },
            {
                "id": str(passed.id),
                "trial_name": "t1",
                "archive_path": "passed",
                "retry_index": 1,
                "retry_count": 1,
                "retry_ids": retry_ids,
            },
        )
        mock_downloader._api.trials.list.return_value = items(
            attempts if include_retries else attempts[1:]
        )
        archives = {
            "job": buf.getvalue(),
            str(passed.id): _make_trial_archive("t1", trial_result=passed),
        }
        mock_downloader._download_archive.side_effect = lambda kind, resource_id: (
            archives["job" if kind == "job" else resource_id]
        )

        result = await mock_downloader.download_job(
            job_id, tmp_path, include_retries=include_retries
        )

        job_dir = tmp_path / "my-job"
        latest = TrialResult.model_validate_json(
            (job_dir / "t1" / "result.json").read_text()
        )
        assert latest.id == passed.id
        summary = JobResult.model_validate_json((job_dir / "result.json").read_text())
        assert summary.n_total_trials == 1
        assert summary.stats.n_completed_trials == 1
        assert summary.stats.n_errored_trials == 0
        (evals,) = summary.stats.evals.values()
        assert evals.reward_stats == {"reward": {1.0: ["t1"]}}
        assert evals.exception_stats == {}
        retry = job_dir / "_retries" / "t1" / "retry-0" / "result.json"
        if include_retries:
            assert TrialResult.model_validate_json(retry.read_text()).id == failed.id
        else:
            assert not (job_dir / "_retries").exists()
        assert sorted(p.name for p in job_dir.iterdir() if p.is_dir()) == (
            ["_retries", "t1"] if include_retries else ["t1"]
        )
        assert (job_dir / "job.log").read_text() == "archived job log"
        assert result.n_trials_added_after_archive == 1
        # The failed attempt is reused from the job archive, not downloaded again.
        assert mock_downloader._download_archive.await_count == 2

    @pytest.mark.asyncio
    async def test_reconstructs_from_trial_archives_when_job_archive_missing(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        job_id = uuid4()
        t1 = uuid4()
        t2 = uuid4()
        set_job(
            mock_downloader._api,
            {
                "id": str(job_id),
                "job_name": "hosted",
                "archive_path": None,
                "config": {"job_name": "hosted"},
                "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": "2026-01-01T00:10:00+00:00",
                "n_planned_trials": 2,
            },
        )
        mock_downloader._api.trials.list.return_value = items(
            _trial_rows(
                {
                    "id": str(t1),
                    "trial_name": "t1",
                    "archive_path": f"trials/{t1}/trial.tar.gz",
                    "status": "completed",
                },
                {
                    "id": str(t2),
                    "trial_name": "t2",
                    "archive_path": f"trials/{t2}/trial.tar.gz",
                    "status": "completed",
                },
            )
        )
        archives = {
            f"trials/{t1}/trial.tar.gz": _make_trial_archive("t1"),
            f"trials/{t2}/trial.tar.gz": _make_trial_archive("t2"),
        }
        mock_downloader._download_archive.side_effect = lambda kind, resource_id: (
            _fixture_archive(archives, kind, resource_id)
        )

        result = await mock_downloader.download_job(job_id, tmp_path)

        mock_downloader._api.trials.list.assert_called_once_with(
            job_id=str(job_id),
            attempts="latest",
            sort="name",
        )
        assert result.reconstructed_from_trials is True
        assert result.n_trials_downloaded == 2
        assert result.n_trials_missing == 0
        assert (tmp_path / "hosted" / "config.json").exists()
        assert (tmp_path / "hosted" / "job.log").exists()
        assert (tmp_path / "hosted" / "download_manifest.json").exists()
        assert (tmp_path / "hosted" / "t1" / "result.json").exists()
        job_result = JobResult.model_validate_json(
            (tmp_path / "hosted" / "result.json").read_text()
        )
        assert job_result.n_total_trials == 2
        assert job_result.stats.n_completed_trials == 2
        assert job_result.stats.n_pending_trials == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("include_retries", [False, True])
    async def test_reconstructs_retries_into_unique_directories(
        self, tmp_path: Path, mock_downloader: Downloader, include_retries: bool
    ) -> None:
        job_id = uuid4()
        initial_id = uuid4()
        latest_id = uuid4()
        initial_result = _make_trial_result("retried")
        latest_result = _make_trial_result("retried")
        set_job(
            mock_downloader._api,
            {
                "id": str(job_id),
                "job_name": "hosted",
                "archive_path": None,
                "config": {"job_name": "hosted"},
                "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": "2026-01-01T00:10:00+00:00",
                "rollouts": {"n_total": 2},
                "n_retries": 1,
            },
        )
        server_rows = _trial_rows(
            {
                "id": str(initial_id),
                "trial_name": "retried",
                "archive_path": f"trials/{initial_id}/trial.tar.gz",
                "status": "completed",
                "retry_index": 0,
                "retry_count": 1,
                "retry_ids": [str(latest_id), str(initial_id)],
            },
            {
                "id": str(latest_id),
                "trial_name": "retried",
                "archive_path": f"trials/{latest_id}/trial.tar.gz",
                "status": "completed",
                "retry_index": 1,
                "retry_count": 1,
                "retry_ids": [str(latest_id), str(initial_id)],
            },
        )
        import httpx
        from harbor_client.validation import async_client

        job_response = mock_downloader._api.jobs.get.return_value
        selected = server_rows if include_retries else server_rows[1:]
        listing_requests = []

        def handle(request):
            if request.url.path.endswith(f"/jobs/{job_id}"):
                return httpx.Response(
                    200, json=job_response.model_dump(mode="json", exclude_unset=True)
                )
            if request.url.path.endswith("/trials"):
                listing_requests.append(request)
                assert request.url.params["attempts"] == (
                    "all" if include_retries else "latest"
                )
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            row.model_dump(mode="json", exclude_unset=True)
                            for row in selected
                        ],
                        "total": len(selected),
                        "next_cursor": None,
                        "prev_cursor": None,
                    },
                )
            identifier = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json=TRIAL_DETAILS[identifier].model_dump(
                    mode="json", exclude_unset=True
                ),
            )

        archives = {
            f"trials/{initial_id}/trial.tar.gz": _make_trial_archive(
                "retried", trial_result=initial_result
            ),
            f"trials/{latest_id}/trial.tar.gz": _make_trial_archive(
                "retried", trial_result=latest_result
            ),
        }
        mock_downloader._download_archive.side_effect = lambda kind, resource_id: (
            _fixture_archive(archives, kind, resource_id)
        )

        async with async_client(
            token="test-key", transport=httpx.MockTransport(handle)
        ) as sdk:
            mock_downloader._api = sdk
            result = await mock_downloader.download_job(
                job_id, tmp_path, include_retries=include_retries
            )
        assert len(listing_requests) == 1
        assert dict(listing_requests[0].url.params) == {
            "job_id": str(job_id),
            "attempts": "all" if include_retries else "latest",
            "sort": "name",
        }
        canonical = TrialResult.model_validate_json(
            (tmp_path / "hosted" / "retried" / "result.json").read_text()
        )
        initial_path = (
            tmp_path / "hosted" / "_retries" / "retried" / "retry-0" / "result.json"
        )
        if include_retries:
            initial = TrialResult.model_validate_json(initial_path.read_text())
            assert initial.id == initial_result.id
        else:
            assert not initial_path.exists()
        assert canonical.id == latest_result.id
        reconstructed = JobResult.model_validate_json(
            (tmp_path / "hosted" / "result.json").read_text()
        )
        assert reconstructed.n_total_trials == 1
        assert result.n_trials_downloaded == (2 if include_retries else 1)
        job_result = JobResult.model_validate_json(
            (tmp_path / "hosted" / "result.json").read_text()
        )
        assert job_result.stats.n_completed_trials == 1

    @pytest.mark.asyncio
    async def test_reconstructs_when_job_archive_object_not_found(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        job_id = uuid4()
        trial_id = uuid4()
        set_job(
            mock_downloader._api,
            {
                "id": str(job_id),
                "job_name": "hosted",
                "archive_path": f"jobs/{job_id}/job.tar.gz",
                "config": {"job_name": "hosted"},
                "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": None,
                "n_planned_trials": 1,
            },
        )
        mock_downloader._api.trials.list.return_value = items(
            _trial_rows(
                {
                    "id": str(trial_id),
                    "trial_name": "t1",
                    "archive_path": f"trials/{trial_id}/trial.tar.gz",
                    "status": "completed",
                }
            )
        )
        trial_archive = _make_trial_archive("t1")
        mock_downloader._download_archive.side_effect = [
            ApiError(status_code=404),
            trial_archive,
        ]

        result = await mock_downloader.download_job(job_id, tmp_path)

        assert result.reconstructed_from_trials is True
        assert result.archive_size_bytes == len(trial_archive)
        assert (tmp_path / "hosted" / "t1" / "result.json").exists()

    @pytest.mark.asyncio
    async def test_reconstructs_partial_job_with_missing_trial_archives(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        job_id = uuid4()
        completed_id = uuid4()
        missing_completed_id = uuid4()
        set_job(
            mock_downloader._api,
            {
                "id": str(job_id),
                "job_name": "partial",
                "archive_path": None,
                "config": {"job_name": "partial"},
                "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": None,
                "n_planned_trials": 6,
            },
        )
        mock_downloader._api.trials.list.return_value = items(
            _trial_rows(
                {
                    "id": str(completed_id),
                    "trial_name": "downloaded",
                    "archive_path": f"trials/{completed_id}/trial.tar.gz",
                    "status": "completed",
                },
                {
                    "id": str(missing_completed_id),
                    "trial_name": "missing-object",
                    "archive_path": f"trials/{missing_completed_id}/trial.tar.gz",
                    "status": "completed",
                },
                {
                    "id": str(uuid4()),
                    "trial_name": "failed-launch",
                    "archive_path": None,
                    "status": "failed",
                    "hosted_error": "spawn failed",
                },
                {
                    "id": str(uuid4()),
                    "trial_name": "canceled",
                    "archive_path": None,
                    "status": "canceled",
                },
                {
                    "id": str(uuid4()),
                    "trial_name": "running",
                    "archive_path": None,
                    "status": "running",
                },
            )
        )

        def _download(_kind: str, resource_id: str) -> bytes:
            if resource_id == str(completed_id):
                return _make_trial_archive("downloaded")
            raise ApiError(status_code=404)

        mock_downloader._download_archive.side_effect = _download

        result = await mock_downloader.download_job(job_id, tmp_path)

        assert result.n_trials_downloaded == 1
        assert result.n_trials_missing == 4
        assert (tmp_path / "partial" / "downloaded" / "result.json").exists()
        assert not (tmp_path / "partial" / "failed-launch").exists()
        job_result = JobResult.model_validate_json(
            (tmp_path / "partial" / "result.json").read_text()
        )
        assert job_result.n_total_trials == 6
        assert job_result.finished_at is None
        assert job_result.stats.n_completed_trials == 1
        assert job_result.stats.n_running_trials == 1
        assert job_result.stats.n_pending_trials == 1
        assert job_result.stats.n_cancelled_trials == 1
        assert job_result.stats.n_errored_trials == 1
        manifest = json.loads(
            (tmp_path / "partial" / "download_manifest.json").read_text()
        )
        assert manifest["n_trials_downloaded"] == 1
        assert manifest["n_trials_missing"] == 4
        assert {item["reason"] for item in manifest["missing"]} == {
            "archive_object_not_found",
            "no_archive_path",
        }

    @pytest.mark.asyncio
    async def test_reconstructs_partial_job_with_invalid_trial_result_json(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        job_id = uuid4()
        valid_id = uuid4()
        invalid_id = uuid4()
        set_job(
            mock_downloader._api,
            {
                "id": str(job_id),
                "job_name": "partial-invalid",
                "archive_path": None,
                "config": {"job_name": "partial-invalid"},
                "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": None,
                "n_planned_trials": 2,
            },
        )
        mock_downloader._api.trials.list.return_value = items(
            _trial_rows(
                {
                    "id": str(valid_id),
                    "trial_name": "valid",
                    "archive_path": f"trials/{valid_id}/trial.tar.gz",
                    "status": "completed",
                },
                {
                    "id": str(invalid_id),
                    "trial_name": "invalid",
                    "archive_path": f"trials/{invalid_id}/trial.tar.gz",
                    "status": "completed",
                },
            )
        )
        archives = {
            f"trials/{valid_id}/trial.tar.gz": _make_trial_archive("valid"),
            f"trials/{invalid_id}/trial.tar.gz": _make_invalid_trial_archive(),
        }
        mock_downloader._download_archive.side_effect = lambda kind, resource_id: (
            _fixture_archive(archives, kind, resource_id)
        )

        result = await mock_downloader.download_job(job_id, tmp_path)

        assert result.n_trials_downloaded == 1
        assert result.n_trials_missing == 1
        assert (tmp_path / "partial-invalid" / "valid" / "result.json").exists()
        assert not (tmp_path / "partial-invalid" / "invalid").exists()
        manifest = json.loads(
            (tmp_path / "partial-invalid" / "download_manifest.json").read_text()
        )
        assert manifest["missing"][0]["reason"] == "archive_invalid_result_json"

    @pytest.mark.asyncio
    async def test_existing_target_without_overwrite_raises(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        (tmp_path / "my-job").mkdir()
        set_job(
            mock_downloader._api,
            {
                "id": str(uuid4()),
                "job_name": "my-job",
                "archive_path": "x/job.tar.gz",
            },
        )

        with pytest.raises(RuntimeError, match="already exists"):
            await mock_downloader.download_job(uuid4(), tmp_path)

        mock_downloader._download_archive.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_overwrite_replaces_existing_dir(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        stale = tmp_path / "my-job"
        stale.mkdir()
        (stale / "stale.txt").write_text("old")

        job_id = uuid4()
        archive = _make_job_archive("my-job", ["t1"])
        set_job(
            mock_downloader._api,
            {
                "id": str(job_id),
                "job_name": "my-job",
                "archive_path": f"{job_id}/job.tar.gz",
            },
        )
        mock_downloader._download_archive.return_value = archive

        await mock_downloader.download_job(job_id, tmp_path, overwrite=True)

        assert not (stale / "stale.txt").exists()
        assert (stale / "config.json").exists()

    @pytest.mark.asyncio
    async def test_overwrite_preserves_existing_dir_when_replacement_unavailable(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        stale = tmp_path / "legacy"
        stale.mkdir()
        (stale / "stale.txt").write_text("old")

        job_id = uuid4()
        set_job(
            mock_downloader._api,
            {
                "id": str(job_id),
                "job_name": "legacy",
                "archive_path": None,
                "config": {"job_name": "legacy"},
                "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": None,
                "n_planned_trials": None,
            },
        )
        mock_downloader._api.trials.list.return_value = items([])

        with pytest.raises(RuntimeError, match="no job archive and no trial rows"):
            await mock_downloader.download_job(job_id, tmp_path, overwrite=True)

        assert (stale / "stale.txt").read_text() == "old"
        assert not any(tmp_path.glob(".harbor-download-*"))
        mock_downloader._download_archive.assert_awaited_once_with("job", str(job_id))

    @pytest.mark.asyncio
    async def test_auth_failure_raises(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        mock_downloader._credential_check.side_effect = RuntimeError(
            "Not authenticated."
        )

        with pytest.raises(RuntimeError, match="Not authenticated"):
            await mock_downloader.download_job(uuid4(), tmp_path)

        mock_downloader._api.jobs.get.assert_not_awaited()


# ---------------------------------------------------------------------------
# download_trial
# ---------------------------------------------------------------------------


class TestDownloadTrial:
    @pytest.mark.asyncio
    async def test_extracts_trial_subdir(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        trial_id = uuid4()
        archive = _make_trial_archive("t1")
        mock_downloader._api.trials.get.return_value = trial_detail(
            {
                "id": str(trial_id),
                "trial_name": "t1",
                "archive_path": f"{trial_id}/trial.tar.gz",
            }
        )
        mock_downloader._download_archive.return_value = archive

        result = await mock_downloader.download_trial(trial_id, tmp_path)

        assert result.output_dir == tmp_path / "t1"
        assert (tmp_path / "t1" / "config.json").exists()
        assert (tmp_path / "t1" / "result.json").exists()
        assert (tmp_path / "t1" / "agent" / "trajectory.json").exists()

    @pytest.mark.asyncio
    async def test_not_accessible_raises(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        mock_downloader._api.trials.get.return_value = None

        with pytest.raises(RuntimeError, match="not found or not accessible"):
            await mock_downloader.download_trial(uuid4(), tmp_path)

    @pytest.mark.asyncio
    async def test_missing_archive_path_raises(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        mock_downloader._api.trials.get.return_value = trial_detail(
            {
                "id": str(uuid4()),
                "trial_name": "t1",
                "archive_path": None,
            }
        )

        with pytest.raises(RuntimeError, match="no archive on record"):
            await mock_downloader.download_trial(uuid4(), tmp_path)

    @pytest.mark.asyncio
    async def test_overwrite_replaces_existing_dir(
        self, tmp_path: Path, mock_downloader: Downloader
    ) -> None:
        stale = tmp_path / "t1"
        stale.mkdir()
        (stale / "stale.txt").write_text("old")

        trial_id = uuid4()
        archive = _make_trial_archive("t1")
        mock_downloader._api.trials.get.return_value = trial_detail(
            {
                "id": str(trial_id),
                "trial_name": "t1",
                "archive_path": f"{trial_id}/trial.tar.gz",
            }
        )
        mock_downloader._download_archive.return_value = archive

        await mock_downloader.download_trial(trial_id, tmp_path, overwrite=True)

        assert not (stale / "stale.txt").exists()
        assert (stale / "config.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["job", "trial"])
@pytest.mark.parametrize("overwrite", [False, True])
@pytest.mark.parametrize(
    "unsafe_name",
    [
        "absolute",
        "../outside",
        r"..\outside",
        r"C:\outside",
        "C:outside",
        "\\server\\share\\outside",
        ".",
        "..",
        "nested/name",
        "nul\x00name",
    ],
)
async def test_download_rejects_unsafe_metadata_names_before_filesystem_changes(
    tmp_path, mock_downloader, kind, overwrite, unsafe_name
):
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep")
    output = tmp_path / "downloads"
    name = str(outside) if unsafe_name == "absolute" else unsafe_name
    identifier = uuid4()
    if kind == "job":
        set_job(
            mock_downloader._api,
            {"id": str(identifier), "job_name": name, "archive_path": "archive"},
        )
    else:
        mock_downloader._api.trials.get.return_value = trial_detail(
            {"id": str(identifier), "trial_name": name, "archive_path": "archive"}
        )

    with pytest.raises(RuntimeError, match="Unsafe download name"):
        await getattr(mock_downloader, f"download_{kind}")(
            identifier, output, overwrite=overwrite
        )

    mock_downloader._download_archive.assert_not_awaited()
    assert marker.read_text() == "keep"
    assert list(outside.iterdir()) == [marker]
    assert not output.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["job", "trial"])
@pytest.mark.parametrize("overwrite", [False, True])
async def test_download_rejects_existing_symlink_without_touching_its_target(
    tmp_path, mock_downloader, kind, overwrite
):
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep")
    output = tmp_path / "downloads"
    output.mkdir()
    link = output / "safe-name"
    link.symlink_to(outside, target_is_directory=True)
    identifier = uuid4()
    if kind == "job":
        set_job(
            mock_downloader._api,
            {"id": str(identifier), "job_name": link.name, "archive_path": "archive"},
        )
    else:
        mock_downloader._api.trials.get.return_value = trial_detail(
            {"id": str(identifier), "trial_name": link.name, "archive_path": "archive"}
        )

    with pytest.raises(RuntimeError, match="symbolic links"):
        await getattr(mock_downloader, f"download_{kind}")(
            identifier, output, overwrite=overwrite
        )

    mock_downloader._download_archive.assert_not_awaited()
    assert link.is_symlink()
    assert marker.read_text() == "keep"
    assert list(outside.iterdir()) == [marker]
    assert list(output.iterdir()) == [link]


def test_retry_download_destination_rejects_a_symlinked_history_directory(tmp_path):
    from harbor.download.downloader import _trial_destination

    output = tmp_path / "job"
    output.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep")
    (output / "_retries").symlink_to(outside, target_is_directory=True)
    trial = trial_detail(
        {
            "id": str(uuid4()),
            "trial_name": "safe-name",
            "retry_index": 0,
            "retry_count": 1,
        }
    ).trial

    with pytest.raises(RuntimeError, match="symbolic links"):
        _trial_destination(output, trial)

    assert marker.read_text() == "keep"
    assert list(outside.iterdir()) == [marker]


def test_download_rechecks_symlinks_before_replacing_an_existing_destination(tmp_path):
    from harbor.download.downloader import _replace_target_dir

    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "result.json").write_text("new")
    output = tmp_path / "downloads"
    output.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep")
    destination = output / "safe-name"
    destination.symlink_to(outside, target_is_directory=True)

    with pytest.raises(RuntimeError, match="symbolic links"):
        _replace_target_dir(staging, destination, overwrite=True)

    assert destination.is_symlink()
    assert marker.read_text() == "keep"
    assert (staging / "result.json").read_text() == "new"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["job", "trial"])
async def test_download_preserves_safe_unicode_and_space_names(
    tmp_path, mock_downloader, kind
):
    name = "task café.v1_hello world"
    identifier = uuid4()
    if kind == "job":
        set_job(
            mock_downloader._api,
            {"id": str(identifier), "job_name": name, "archive_path": "archive"},
        )
        archive = _make_job_archive(name, [])
    else:
        mock_downloader._api.trials.get.return_value = trial_detail(
            {"id": str(identifier), "trial_name": name, "archive_path": "archive"}
        )
        archive = _make_trial_archive(name)
    mock_downloader._download_archive.return_value = archive

    result = await getattr(mock_downloader, f"download_{kind}")(
        identifier, tmp_path / "downloads"
    )

    assert result.output_dir == tmp_path / "downloads" / name
    assert (result.output_dir / "result.json").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("include_retries", [False, True])
async def test_reconstruction_rejects_unsafe_trial_names_before_archive_extraction(
    tmp_path, mock_downloader, include_retries
):
    output = tmp_path / "downloads"
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep")
    job_id, trial_id = uuid4(), uuid4()
    set_job(mock_downloader._api, {"id": str(job_id), "job_name": "safe-job"})
    row = trial_summary(
        id=str(trial_id),
        trial_name="../outside",
        archive_path="archive",
        retry_index=0 if include_retries else 1,
        retry_count=1,
    )
    mock_downloader._api.trials.list.return_value = items([row])

    with pytest.raises(RuntimeError, match="Unsafe download name"):
        await mock_downloader.download_job(
            job_id, output, include_retries=include_retries, overwrite=True
        )

    mock_downloader._download_archive.assert_awaited_once_with("job", str(job_id))
    assert marker.read_text() == "keep"
    assert list(outside.iterdir()) == [marker]
    assert list(output.iterdir()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["exact", "oversized", "directory", "symlink"])
async def test_download_archive_requires_bounded_regular_file(
    tmp_path, monkeypatch, mock_downloader, kind
):
    monkeypatch.setattr(download_module, "MAX_ARCHIVE_COMPRESSED_BYTES", 3)
    fixture = tmp_path / "fixture"
    fixture.write_bytes(b"abc")

    async def transfer(*, destination, **kwargs):
        if kind == "directory":
            destination.mkdir()
        elif kind == "symlink":
            destination.symlink_to(fixture)
        else:
            destination.write_bytes(b"abc" if kind == "exact" else b"abcd")

    mock_downloader._api.transfers.download = AsyncMock(side_effect=transfer)
    resource_id = str(uuid4())
    if kind == "exact":
        assert (
            await Downloader._download_archive(mock_downloader, "trial", resource_id)
            == b"abc"
        )
    else:
        with pytest.raises(ValueError):
            await Downloader._download_archive(mock_downloader, "trial", resource_id)
    assert fixture.read_bytes() == b"abc"


@pytest.mark.parametrize(
    "limit",
    [
        "MAX_ARCHIVE_COMPRESSED_BYTES",
        "MAX_ARCHIVE_MEMBERS",
        "MAX_ARCHIVE_EXTRACTED_BYTES",
    ],
)
def test_extract_tarball_enforces_archive_bounds(tmp_path, monkeypatch, limit):
    files = {"nested/one": b"x" * 65537, "two": b"abc"}
    archive = _small_archive(files, directories=("nested",))
    exact = {
        "MAX_ARCHIVE_COMPRESSED_BYTES": len(archive),
        "MAX_ARCHIVE_MEMBERS": 3,
        "MAX_ARCHIVE_EXTRACTED_BYTES": sum(map(len, files.values())),
    }[limit]
    monkeypatch.setattr(download_module, limit, exact)
    download_module._extract_tarball(archive, tmp_path)
    for name, content in files.items():
        assert (tmp_path / name).read_bytes() == content

    monkeypatch.setattr(download_module, limit, exact - 1)
    output = tmp_path / "second"
    output.mkdir()
    with pytest.raises(ValueError):
        download_module._extract_tarball(archive, output)
    if limit == "MAX_ARCHIVE_COMPRESSED_BYTES":
        assert not list(output.iterdir())
    elif limit == "MAX_ARCHIVE_MEMBERS":
        assert not (output / "two").exists()


def test_extract_tarball_bounds_extended_headers_before_creating_file(
    tmp_path, monkeypatch
):
    name = "a" * 110  # Stored in a PAX extended header.
    archive = _small_archive({name: b"ok"})
    download_module._extract_tarball(archive, tmp_path)
    assert (tmp_path / name).read_bytes() == b"ok"

    monkeypatch.setattr(
        download_module, "_MAX_ARCHIVE_METADATA_RECORD_BYTES", tarfile.BLOCKSIZE
    )
    second = tmp_path / "second"
    second.mkdir()
    with pytest.raises(ValueError, match="metadata"):
        download_module._extract_tarball(archive, second)
    assert not (second / name).exists()


def test_extract_tarball_counts_bytes_returned_by_extractor(tmp_path, monkeypatch):
    archive = _small_archive({"note": b"a"})
    monkeypatch.setattr(download_module, "MAX_ARCHIVE_EXTRACTED_BYTES", 3)
    with patch.object(tarfile.TarFile, "extractfile", return_value=BytesIO(b"abcd")):
        with pytest.raises(ValueError):
            download_module._extract_tarball(archive, tmp_path)


@pytest.mark.parametrize(("mode", "expected"), [(0o7777, 0o755), (0o444, 0o644)])
def test_extract_tarball_preserves_filtered_file_permissions(tmp_path, mode, expected):
    archive = _small_archive({"nested/note.txt": b"hello"}, mode=mode)
    download_module._extract_tarball(archive, tmp_path)
    extracted = tmp_path / "nested" / "note.txt"
    assert extracted.read_bytes() == b"hello"
    assert stat.S_IMODE(extracted.stat().st_mode) == expected


@pytest.mark.parametrize("kind", ["parent", "file", "directory"])
def test_extract_tarball_rejects_existing_symlinks_beneath_output(tmp_path, kind):
    actual = tmp_path / "actual"
    actual.mkdir()
    marker = actual / "note.txt"
    marker.write_bytes(b"original")
    alias = tmp_path / "alias"
    if kind in ("parent", "directory"):
        alias.symlink_to(actual, target_is_directory=True)
        if kind == "directory":
            archive = _small_archive({}, directories=("alias",))
        else:
            archive = _small_archive({"alias/note.txt": b"new"})
    else:
        alias.symlink_to(marker)
        archive = _small_archive({"alias": b"new"})

    with pytest.raises((ValueError, RuntimeError, OSError, tarfile.FilterError)):
        download_module._extract_tarball(archive, tmp_path)
    assert marker.read_bytes() == b"original"
    assert (tmp_path / "alias").is_symlink()


@pytest.mark.parametrize("link_type", [tarfile.SYMTYPE, tarfile.LNKTYPE])
def test_extract_tarball_rejects_archive_links(tmp_path, link_type):
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        file = tarfile.TarInfo("note.txt")
        file.size = 3
        tar.addfile(file, BytesIO(b"abc"))
        link = tarfile.TarInfo("alias.txt")
        link.type = link_type
        link.linkname = "note.txt"
        tar.addfile(link)

    with pytest.raises((ValueError, tarfile.FilterError)):
        download_module._extract_tarball(buf.getvalue(), tmp_path)
    assert not (tmp_path / "alias.txt").exists()
    assert not (tmp_path / "alias.txt").is_symlink()


@pytest.mark.parametrize(
    "kind",
    [
        "valid",
        "symlink",
        "dangling_symlink",
        "directory",
        "oversized",
        "invalid_utf8",
        "json_array",
        "missing_id",
        "invalid_id",
        "missing",
    ],
)
def test_bounded_result_json(tmp_path, monkeypatch, kind):
    result_path = tmp_path / "result.json"
    result = _make_trial_result("café")
    payload = result.model_dump_json().encode("utf-8")
    monkeypatch.setattr(download_module, "MAX_RESULT_JSON_BYTES", len(payload))
    if kind == "valid":
        result_path.write_bytes(payload)
        assert download_module._load_trial_result(result_path) == (result, "")
        assert download_module._archived_trial_id(tmp_path) == str(result.id)
        return
    if kind == "symlink":
        fixture = tmp_path / "fixture.json"
        fixture.write_bytes(payload)
        result_path.symlink_to(fixture)
    elif kind == "dangling_symlink":
        result_path.symlink_to(tmp_path / "missing.json")
    elif kind == "directory":
        result_path.mkdir()
    elif kind != "missing":
        result_path.write_bytes(
            {
                "oversized": payload + b" ",
                "invalid_utf8": b"\xff",
                "json_array": b"[]",
                "missing_id": b"{}",
                "invalid_id": b'{"id": "invalid"}',
            }[kind]
        )

    reason = (
        "archive_missing_result_json"
        if kind == "missing"
        else "archive_invalid_result_json"
    )
    assert download_module._load_trial_result(result_path) == (None, reason)
    assert download_module._archived_trial_id(tmp_path) is None
    if kind in {
        "symlink",
        "dangling_symlink",
        "directory",
        "oversized",
        "invalid_utf8",
    }:
        with pytest.raises(ValueError):
            download_module._read_bounded_regular_text(result_path, len(payload))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO unavailable")
def test_bounded_result_json_rejects_fifo_without_blocking(tmp_path):
    result_path = tmp_path / "result.json"
    os.mkfifo(result_path)

    def read_deadline(*_):
        raise AssertionError("FIFO read blocked")

    previous_handler = signal.signal(signal.SIGALRM, read_deadline)
    previous_alarm = signal.alarm(2)
    try:
        assert download_module._load_trial_result(result_path) == (
            None,
            "archive_invalid_result_json",
        )
        assert download_module._archived_trial_id(tmp_path) is None
        with pytest.raises(ValueError):
            download_module._read_bounded_regular_text(result_path, 8)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_handler)
        signal.alarm(previous_alarm)


def test_check_target_dir_rejects_dangling_symlink(tmp_path):
    target = tmp_path / "target"
    missing = tmp_path / "missing"
    target.symlink_to(missing)

    with pytest.raises(RuntimeError):
        download_module._check_target_dir(target, overwrite=False)
    assert target.is_symlink()
    assert not missing.exists()


@pytest.fixture
def staged_swap(tmp_path):
    staged = tmp_path / "staging" / "trial"
    staged.mkdir(parents=True)
    (staged / "result.json").write_text("new")
    return staged, tmp_path / "trial"


def test_replace_target_dir_unlinks_symlink_created_after_check(
    tmp_path, monkeypatch, staged_swap
):
    staged, target = staged_swap
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep")

    real_check = download_module._check_target_dir

    def check_and_create_symlink(path, *, overwrite):
        real_check(path, overwrite=overwrite)
        path.symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(download_module, "_check_target_dir", check_and_create_symlink)
    download_module._replace_target_dir(staged, target, overwrite=True)
    assert not target.is_symlink()
    assert (target / "result.json").read_text() == "new"
    assert not staged.exists()
    assert marker.read_text() == "keep"
    assert list(outside.iterdir()) == [marker]


def test_replace_target_dir_rolls_back_old_directory_on_failed_rename(
    monkeypatch, staged_swap
):
    staged, target = staged_swap
    target.mkdir()
    (target / "result.json").write_text("old")

    real_rename = Path.rename
    error = OSError("injected rename failure")

    def fail_staged_rename(path, destination):
        if path == staged and Path(destination) == target:
            raise error
        return real_rename(path, destination)

    monkeypatch.setattr(Path, "rename", fail_staged_rename)
    with pytest.raises(OSError) as raised:
        download_module._replace_target_dir(staged, target, overwrite=True)
    assert raised.value is error
    assert (target / "result.json").read_text() == "old"
    assert (staged / "result.json").read_text() == "new"
    assert list(staged.parent.iterdir()) == [staged]


def test_archive_trial_directory_scans_ignore_symlinks(tmp_path):
    archive, target = tmp_path / "archive", tmp_path / "target"
    actual, blocked, fixture = (
        archive / "actual",
        archive / "blocked",
        tmp_path / "fixture",
    )
    ids = {path: str(uuid4()) for path in (actual, blocked, fixture)}
    for path, trial_id in ids.items():
        path.mkdir(parents=True)
        (path / "result.json").write_text(json.dumps({"id": trial_id}))
    target.mkdir()
    missing = tmp_path / "missing"
    (target / blocked.name).symlink_to(missing, target_is_directory=True)
    directory_link = archive / "directory-link"
    directory_link.symlink_to(fixture, target_is_directory=True)
    file_link = archive / "file-link"
    file_link.symlink_to(fixture / "result.json")

    assert download_module._archived_trial_dirs(archive) == {
        ids[actual]: actual,
        ids[blocked]: blocked,
    }
    assert download_module._count_trial_dirs(archive) == 2
    download_module._keep_unlisted_archived_trials(archive, target, [])
    assert sorted(path.name for path in target.iterdir()) == ["actual", "blocked"]
    assert (target / "actual" / "result.json").is_file()
    assert (blocked / "result.json").is_file()
    assert (target / blocked.name).is_symlink()
    assert not missing.exists()
    assert directory_link.is_symlink() and file_link.is_symlink()


@pytest.fixture
def reconstruction_args(tmp_path, mock_downloader):
    job_id = uuid4()
    set_job(mock_downloader._api, {"id": str(job_id), "job_name": "test-job"})
    summary = trial_summary(id=str(uuid4()), trial_name="t1", archive_path=None)
    archive_dir, target = tmp_path / "archive", tmp_path / "target"
    archive_dir.mkdir()
    target.mkdir()
    return {
        "job_id": job_id,
        "job": mock_downloader._api.jobs.get.return_value.job,
        "include_retries": False,
        "summaries": [summary],
        "archive_dir": archive_dir,
        "target": target,
    }


@pytest.mark.asyncio
async def test_reconstruction_moves_only_regular_archive_root_files(
    tmp_path, mock_downloader, reconstruction_args
):
    archive, target = reconstruction_args["archive_dir"], reconstruction_args["target"]
    fixture = tmp_path / "fixture"
    fixture.write_text("fixture")
    (archive / "config.json").symlink_to(fixture)
    (archive / "job.log").symlink_to(tmp_path / "missing.log")
    (archive / "extra.txt").write_text("archived")
    (archive / "result.json").write_text("old result")

    await mock_downloader._reconstruct_job_from_trials(**reconstruction_args)
    assert not (target / "config.json").is_symlink()
    assert json.loads((target / "config.json").read_text()) == (
        reconstruction_args["job"].config or {}
    )
    assert not (target / "job.log").is_symlink()
    assert (target / "job.log").is_file()
    assert (target / "extra.txt").read_text() == "archived"
    assert (archive / "config.json").is_symlink()
    assert (archive / "job.log").is_symlink()
    assert not (archive / "extra.txt").exists()
    assert (archive / "result.json").read_text() == "old result"
    assert fixture.read_text() == "fixture"
    assert not (tmp_path / "missing.log").exists()


@pytest.mark.asyncio
async def test_reconstruction_does_not_write_synthetic_files_through_dangling_links(
    tmp_path, mock_downloader, reconstruction_args
):
    target = reconstruction_args["target"]
    for filename in ("config.json", "job.log"):
        (target / filename).symlink_to(tmp_path / filename)

    await mock_downloader._reconstruct_job_from_trials(**reconstruction_args)
    for filename in ("config.json", "job.log"):
        assert (target / filename).is_symlink()
        assert not (tmp_path / filename).exists()


@pytest.mark.asyncio
async def test_trials_missing_from_archive_rejects_malformed_id(
    tmp_path, mock_downloader
):
    summary = trial_summary(id=str(uuid4()), trial_name="t1")
    malformed = summary.model_copy(update={"id": "invalid-id"})
    mock_downloader._api.trials.list.return_value = items([summary, malformed])
    with pytest.raises(ValueError, match=r"(?i)id"):
        await mock_downloader._trials_missing_from_archive(
            uuid4(), tmp_path, include_retries=False
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["summary", "detail"])
async def test_reconstruction_rejects_malformed_api_ids(
    mock_downloader, reconstruction_args, kind
):
    summary = reconstruction_args["summaries"][0]
    if kind == "summary":
        reconstruction_args["summaries"] = [
            summary.model_copy(update={"id": "invalid-id"})
        ]
    else:
        detail = TRIAL_DETAILS[summary.id]
        mock_downloader._api.trials.get.return_value = detail.model_copy(
            update={"trial": detail.trial.model_copy(update={"id": "invalid-id"})}
        )
    with pytest.raises(ValueError, match=r"(?i)id"):
        await mock_downloader._reconstruct_job_from_trials(**reconstruction_args)
    if kind == "summary":
        mock_downloader._api.trials.get.assert_not_awaited()
    mock_downloader._download_archive.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["regular", "symlink"])
async def test_reconstruction_rejects_conflicting_archive_root_file(
    tmp_path, mock_downloader, reconstruction_args, kind
):
    archive, target = reconstruction_args["archive_dir"], reconstruction_args["target"]
    source = archive / "extra.txt"
    source.write_text("archived")
    destination = target / source.name
    if kind == "symlink":
        fixture = tmp_path / "fixture"
        fixture.write_text("existing")
        destination.symlink_to(fixture)
    else:
        destination.write_text("existing")

    with pytest.raises(RuntimeError):
        await mock_downloader._reconstruct_job_from_trials(**reconstruction_args)
    assert source.read_text() == "archived"
    assert destination.read_text() == "existing"
    assert destination.is_symlink() == (kind == "symlink")
