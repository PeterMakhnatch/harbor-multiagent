import asyncio
import json
import tarfile
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest

from harbor.auth.errors import NotAuthenticatedError
from harbor.auth.organization_selection import OrganizationSelectionError
from harbor.server.models import APIError, UploadJobRequest
from harbor.server.uploads import upload_job
from tests.unit.test_server import (
    job_input as _job_input,
    server as _server,
    submit,
    until,
)
from tests.unit.test_uploader import mock_uploader as _mock_uploader

job_input = _job_input
server = _server
mock_uploader = _mock_uploader


async def finish(service, executor, job_id):
    async def done():
        for gate in executor.gates.values():
            gate.set()
        job = await service.get_job(job_id)
        return job.state in {"finished", "cancelled"} and not service.tasks

    await until(done)


@pytest.fixture
async def upload_records(server, job_input):
    service, executor, client = server
    job_id = UUID(await submit(client, job_input))
    await finish(service, executor, job_id)
    return service.database.get_job(job_id), service.database.job_rollouts(job_id)


async def test_upload_preserves_attempts_and_redacts_secrets(
    server, job_input, mock_uploader, monkeypatch, tmp_path
):
    service, executor, client = server
    monkeypatch.setattr("harbor.server.uploads.Uploader", lambda: mock_uploader)
    job_input["agents"][0]["env"] = {"OPENAI_API_KEY": "per-job-secret"}
    job_id = UUID(await submit(client, job_input))
    job_name = service.database.get_job(job_id).name
    await finish(service, executor, job_id)
    original = service.database.job_rollouts(job_id)[0]
    await service.retry(original.id)
    await finish(service, executor, job_id)
    rollouts = service.database.job_rollouts(job_id)
    assert len(rollouts) == 3 and rollouts[-1].name == original.name

    archives = {}

    async def capture(**kwargs):
        source = next(f.source for f in kwargs["files"] if f.role == "archive")
        with tarfile.open(source) as tar:
            archives[(kwargs["kind"], kwargs["resource_id"])] = {
                member.name: tar.extractfile(member).read()
                for member in tar.getmembers()
                if member.isfile()
            }

    mock_uploader._upload_artifacts.side_effect = capture
    response = await client.post(f"/hub/jobs/{job_id}/upload")
    assert response.status_code == 200, response.text
    assert response.json() == {"job_id": str(job_id)}
    api = mock_uploader._api
    assert api.jobs.import_results.await_args.kwargs["visibility"] == "private"
    assert {call.kwargs["trial_id"] for call in api.trials.create.await_args_list} == {
        str(rollout.id) for rollout in rollouts
    }
    files = {
        name.removeprefix(f"{job_name}/"): content
        for name, content in archives[("job", job_id)].items()
    }
    assert {key for key in archives if key[0] == "trial"} == {
        ("trial", rollout.id) for rollout in rollouts
    }
    for rollout in rollouts:
        saved = json.loads(files[f"{rollout.id}/result.json"])
        assert saved["id"] == str(rollout.id)
        assert saved["trial_name"] == rollout.name
        assert saved["reward_valid"] is True
    assert all(b"per-job-secret" not in value for value in files.values())
    assert not any("runtime_env" in key or ".harbor-upload" in key for key in files)
    job_result = json.loads(files["result.json"])
    assert job_result["n_total_trials"] == 2
    assert job_result["stats"]["n_retries"] == 1
    assert (
        service.database.get_rollout(original.id).runtime_env["agent"]["OPENAI_API_KEY"]
        == "per-job-secret"
    )


async def test_upload_cancelled_before_execution(
    server, job_input, mock_uploader, monkeypatch
):
    service, executor, client = server
    monkeypatch.setattr("harbor.server.uploads.Uploader", lambda: mock_uploader)
    job_id = UUID(await submit(client, job_input))
    await service.cancel_job(job_id, force=True)
    await finish(service, executor, job_id)
    response = await client.post(
        f"/hub/jobs/{job_id}/upload", json={"visibility": "public"}
    )
    assert response.status_code == 200, response.text
    api = mock_uploader._api
    assert api.jobs.import_results.await_args.kwargs["visibility"] == "public"
    assert api.trials.create.await_count == 2
    assert all(
        call.kwargs["exception_type"] == "CancelledError"
        and call.kwargs.get("rewards") is None
        for call in api.trials.create.await_args_list
    )


@pytest.mark.parametrize("name", ["../outside", "a\\b"])
async def test_upload_rejects_job_names_with_paths(
    server, job_input, mock_uploader, monkeypatch, name
):
    service, executor, client = server
    monkeypatch.setattr("harbor.server.uploads.Uploader", lambda: mock_uploader)
    job_input["job_name"] = name
    job_id = UUID(await submit(client, job_input))
    await finish(service, executor, job_id)
    response = await client.post(f"/hub/jobs/{job_id}/upload")
    assert response.status_code == 400
    mock_uploader._api.jobs.import_results.assert_not_awaited()
    assert response.json()["_tag"] == "invalid_input"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", ""),
        ("name", "   "),
        ("name", "job\x00"),
        ("name", "job\x1f"),
        ("name", "job\x7f"),
        ("name", "job\x80"),
        ("name", "job\x9f"),
        ("id", ""),
        ("id", "not-a-uuid"),
        ("id", "id\x1f"),
        ("id", "id\x7f"),
        ("id", "id\x80"),
    ],
)
async def test_upload_rejects_invalid_staging_identifiers(
    upload_records, monkeypatch, field, value
):
    job, rollouts = upload_records
    if field == "name":
        job = job.model_copy(update={"name": value})
    else:
        rollouts[-1] = rollouts[-1].model_copy(update={"id": value})
    storage = Mock(download=AsyncMock())
    uploader = Mock()
    monkeypatch.setattr("harbor.server.uploads.Uploader", uploader)

    with pytest.raises(APIError) as caught:
        await upload_job(job, rollouts, storage, UploadJobRequest())
    assert caught.value.status_code == 400
    assert caught.value.code == "invalid_input"
    storage.download.assert_not_awaited()
    uploader.assert_not_called()


@pytest.mark.parametrize(
    ("stage", "downloads"),
    [("job", 0), ("job", 1), ("trial", 1), ("trial", 2)],
)
async def test_upload_checks_staging_resolution_at_download_boundaries(
    upload_records, monkeypatch, stage, downloads
):
    job, rollouts = upload_records
    storage = Mock(download=AsyncMock())
    uploader = Mock()
    monkeypatch.setattr("harbor.server.uploads.Uploader", uploader)
    name = job.name if stage == "job" else str(rollouts[0].id)
    original_resolve = Path.resolve

    def resolve(path, *args, **kwargs):
        if path.name == name and storage.download.await_count >= downloads:
            return path.parent
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(APIError) as caught:
        await upload_job(job, rollouts, storage, UploadJobRequest())
    assert caught.value.status_code == 400
    assert caught.value.code == "invalid_input"
    assert storage.download.await_count == downloads
    uploader.assert_not_called()


async def test_upload_missing_rollout_result_is_conflict(upload_records, monkeypatch):
    job, rollouts = upload_records
    rollouts[0] = rollouts[0].model_copy(update={"result": None})
    uploader = Mock()
    monkeypatch.setattr("harbor.server.uploads.Uploader", uploader)

    with pytest.raises(APIError) as caught:
        await upload_job(job, rollouts, Mock(download=AsyncMock()), UploadJobRequest())
    assert caught.value.status_code == 409
    assert caught.value.code == "conflict"
    uploader.assert_not_called()


async def test_upload_checks_owner_and_completion(
    server, job_input, mock_uploader, monkeypatch
):
    service, executor, client = server
    monkeypatch.setattr("harbor.server.uploads.Uploader", lambda: mock_uploader)
    job_id = UUID(await submit(client, job_input))
    with pytest.raises(APIError) as caught:
        await service.upload_job(job_id, UploadJobRequest(), owner_id="someone-else")
    assert caught.value.status_code == 404
    invalid = await client.post(
        f"/hub/jobs/{job_id}/upload", json={"visibility": "pubic"}
    )
    assert invalid.status_code == 400
    response = await client.post(f"/hub/jobs/{job_id}/upload")
    assert response.status_code == 409
    mock_uploader._api.jobs.import_results.assert_not_awaited()


async def test_upload_blocks_retries_and_other_uploads(server, job_input, monkeypatch):
    service, executor, client = server
    job_id = UUID(await submit(client, job_input))
    await finish(service, executor, job_id)
    original = service.database.job_rollouts(job_id)[0]
    retry_started, resume_retry = asyncio.Event(), asyncio.Event()
    upload_started, resume_upload = asyncio.Event(), asyncio.Event()
    prepare_rollout = service._prepare_rollout

    async def prepare(*args, **kwargs):
        retry_started.set()
        await resume_retry.wait()
        return await prepare_rollout(*args, **kwargs)

    async def upload(*args):
        upload_started.set()
        await resume_upload.wait()

    monkeypatch.setattr(service, "_prepare_rollout", prepare)
    monkeypatch.setattr("harbor.server.service.upload_job", upload)
    path = f"/hub/jobs/{job_id}/upload"
    async with asyncio.TaskGroup() as group:
        # A retry already preparing must also be rejected before it commits.
        retry = group.create_task(client.post(f"/rollouts/{original.id}/retry"))
        await asyncio.wait_for(retry_started.wait(), 5)
        uploading = group.create_task(client.post(path))
        await asyncio.wait_for(upload_started.wait(), 5)
        try:
            resume_retry.set()
            assert (await retry).status_code == 409
            assert (await client.post(path)).status_code == 409
            assert (
                await client.post(f"/rollouts/{original.id}/retry")
            ).status_code == 409
            assert len(service.database.job_rollouts(job_id)) == 2
        finally:
            resume_upload.set()
        assert (await uploading).status_code == 200
    assert (await client.post(f"/rollouts/{original.id}/retry")).status_code == 200


@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [
        ("credentials", 502, "hub_authentication_required"),
        ("trial", 502, "upload_failed"),
        ("storage", 502, "upload_failed"),
        ("organization", 400, "invalid_input"),
        ("storage_api_error", 502, "upload_failed"),
        ("uploader_api_error", 502, "upload_failed"),
    ],
)
async def test_upload_failures_are_not_success(
    server, job_input, mock_uploader, monkeypatch, failure, status, code
):
    service, executor, client = server
    monkeypatch.setattr("harbor.server.uploads.Uploader", lambda: mock_uploader)
    job_id = UUID(await submit(client, job_input))
    await finish(service, executor, job_id)
    if failure == "credentials":
        mock_uploader._credential_check.side_effect = NotAuthenticatedError()
    elif failure == "trial":
        mock_uploader._upload_artifacts.side_effect = RuntimeError("secret-message")
    elif failure == "storage":
        monkeypatch.setattr(
            service.storage,
            "download",
            AsyncMock(side_effect=OSError("secret-message")),
        )
    elif failure == "organization":
        monkeypatch.setattr(
            mock_uploader,
            "upload_job",
            AsyncMock(side_effect=OrganizationSelectionError("secret-message")),
        )
    else:
        target, method = (
            (service.storage, "download")
            if failure == "storage_api_error"
            else (mock_uploader, "upload_job")
        )
        monkeypatch.setattr(
            target,
            method,
            AsyncMock(
                side_effect=APIError(
                    "conflict", "secret-message", 409, path="/private/server-path"
                )
            ),
        )
    response = await client.post(f"/hub/jobs/{job_id}/upload")
    assert response.status_code == status, response.text
    assert response.json()["_tag"] == code
    assert "secret-message" not in response.text
    assert "/private/server-path" not in response.text
    assert all(
        call.kwargs["kind"] != "job"
        for call in mock_uploader._upload_artifacts.await_args_list
    )
    assert not service.uploading
