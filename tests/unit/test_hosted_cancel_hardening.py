import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest

from harbor.hosted.cancel import cancel_hosted_job


def _cancel_client() -> MagicMock:
    client = MagicMock()
    client.__aenter__.return_value = client
    client.jobs.cancel = AsyncMock(return_value=None)
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "job_id",
    [
        True,
        False,
        None,
        "",
        "   ",
        "not-a-uuid",
        f" {uuid4()}",
        f"{uuid4()} ",
        f"{uuid4()}\t",
        f"{uuid4()}\n",
        f"{uuid4()}\x00",
    ],
)
async def test_cancel_rejects_invalid_job_ids_before_creating_client(
    monkeypatch, job_id
) -> None:
    create_client = MagicMock()
    monkeypatch.setattr("harbor.hosted.cancel.create_client", create_client)

    with pytest.raises(ValueError):
        await cancel_hosted_job(job_id)

    create_client.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("force", [0, 1, None, "true", "false"])
async def test_cancel_rejects_non_bool_force_before_creating_client(
    monkeypatch, force
) -> None:
    create_client = MagicMock()
    monkeypatch.setattr("harbor.hosted.cancel.create_client", create_client)

    with pytest.raises(TypeError, match="force must be a bool"):
        await cancel_hosted_job(uuid4(), force=force)

    create_client.assert_not_called()


@pytest.mark.asyncio
async def test_cancel_propagates_cancellation_from_status_refresh(monkeypatch) -> None:
    job_id = uuid4()
    client = _cancel_client()
    refresh_status = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(
        "harbor.hosted.cancel.create_client", MagicMock(return_value=client)
    )
    monkeypatch.setattr("harbor.hosted.cancel.get_job_trial_status", refresh_status)

    with pytest.raises(asyncio.CancelledError):
        await cancel_hosted_job(job_id)

    client.jobs.cancel.assert_awaited_once()
    refresh_status.assert_awaited_once_with(job_id)


@pytest.mark.asyncio
async def test_cancel_returns_status_error_without_repeating_accepted_cancel(
    monkeypatch,
) -> None:
    job_id = uuid4()
    client = _cancel_client()
    refresh_status = AsyncMock(side_effect=RuntimeError("status read failed"))
    monkeypatch.setattr(
        "harbor.hosted.cancel.create_client", MagicMock(return_value=client)
    )
    monkeypatch.setattr("harbor.hosted.cancel.get_job_trial_status", refresh_status)

    result = await cancel_hosted_job(job_id)

    assert result.job_id == job_id
    assert result.status is None
    assert result.status_error == "Could not refresh job status (RuntimeError)."
    client.jobs.cancel.assert_awaited_once()
    refresh_status.assert_awaited_once_with(job_id)


@pytest.mark.asyncio
async def test_cancel_unknown_outcome_reports_single_idempotency_key(monkeypatch) -> None:
    job_id = uuid4()
    client = _cancel_client()
    client.jobs.cancel.side_effect = httpx.TimeoutException("timed out")
    refresh_status = AsyncMock()
    monkeypatch.setattr(
        "harbor.hosted.cancel.create_client", MagicMock(return_value=client)
    )
    monkeypatch.setattr("harbor.hosted.cancel.get_job_trial_status", refresh_status)

    with pytest.raises(RuntimeError) as exc_info:
        await cancel_hosted_job(job_id)

    client.jobs.cancel.assert_awaited_once()
    key = client.jobs.cancel.await_args.kwargs["idempotency_key"]
    assert UUID(key).version == 4
    assert str(exc_info.value) == (
        "Cancellation outcome may be unknown (TimeoutException). "
        f"Idempotency-Key: {key}"
    )
    refresh_status.assert_not_awaited()
