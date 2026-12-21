from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from harbor.hosted.status import HostedJobTrialStatus, get_job_trial_status


_COUNT_FIELDS = ("pending", "running", "completed", "failed", "canceled", "total")
_JOB_ID = "123e4567-e89b-42d3-a456-426614174000"
_INVALID_DIRECT_COUNTS = (True, False, 1.0, 1.5, "1", None, -1)
_INVALID_API_COUNTS = (
    True,
    False,
    "1",
    None,
    -1,
    -1.0,
    1.5,
    float("nan"),
    float("inf"),
    float("-inf"),
)
_INVALID_JOB_IDS = (
    True,
    None,
    123,
    b"123e4567-e89b-42d3-a456-426614174000",
    "",
    "   ",
    f" {_JOB_ID}",
    f"{_JOB_ID} ",
    f"{_JOB_ID[:18]} {_JOB_ID[19:]}",
    f"{_JOB_ID}\n",
    f"{_JOB_ID}\x00",
    f"{_JOB_ID}\x7f",
    "not-a-uuid",
)


def _status_counts() -> dict[str, Any]:
    return dict.fromkeys(_COUNT_FIELDS, 0)


def _mock_status_client(monkeypatch, row) -> MagicMock:
    client = MagicMock()
    client.__aenter__.return_value = client
    client.jobs.get_trial_status = AsyncMock(return_value=[row])
    monkeypatch.setattr(
        "harbor.hosted.status.create_client",
        MagicMock(return_value=client),
    )
    return client


def test_hosted_status_accepts_zero_counts() -> None:
    status = HostedJobTrialStatus(job_id=uuid4(), **_status_counts())

    assert status.derived_status == "pending"


@pytest.mark.parametrize("field", _COUNT_FIELDS)
@pytest.mark.parametrize("value", _INVALID_DIRECT_COUNTS)
def test_hosted_status_rejects_invalid_counts(field, value) -> None:
    counts = _status_counts()
    counts[field] = value

    with pytest.raises(ValueError, match=field):
        HostedJobTrialStatus(job_id=uuid4(), **counts)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", _COUNT_FIELDS)
@pytest.mark.parametrize("value", _INVALID_API_COUNTS)
async def test_api_status_rejects_invalid_counts(monkeypatch, field, value) -> None:
    counts = _status_counts()
    counts[field] = value
    client = _mock_status_client(monkeypatch, SimpleNamespace(**counts))

    with pytest.raises(ValueError, match=field):
        await get_job_trial_status(uuid4())

    client.jobs.get_trial_status.assert_awaited_once()


@pytest.mark.asyncio
async def test_api_status_accepts_integral_float_counts(monkeypatch) -> None:
    job_id = uuid4()
    row = SimpleNamespace(
        pending=0.0,
        running=1.0,
        completed=2.0,
        failed=3.0,
        canceled=4.0,
        total=10.0,
    )
    _mock_status_client(monkeypatch, row)

    result = await get_job_trial_status(job_id)

    assert result == HostedJobTrialStatus(
        job_id=job_id,
        pending=0,
        running=1,
        completed=2,
        failed=3,
        canceled=4,
        total=10,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("as_string", [False, True])
async def test_api_status_accepts_uuid_and_zero_counts(monkeypatch, as_string) -> None:
    job_id = uuid4()
    client = _mock_status_client(monkeypatch, SimpleNamespace(**_status_counts()))

    result = await get_job_trial_status(str(job_id) if as_string else job_id)

    assert result == HostedJobTrialStatus(job_id=job_id, **_status_counts())
    assert result.derived_status == "pending"
    client.jobs.get_trial_status.assert_awaited_once_with(job_id=str(job_id))


@pytest.mark.asyncio
@pytest.mark.parametrize("job_id", _INVALID_JOB_IDS)
async def test_api_status_rejects_invalid_job_ids_before_request(
    monkeypatch, job_id
) -> None:
    create_client = MagicMock()
    monkeypatch.setattr("harbor.hosted.status.create_client", create_client)

    with pytest.raises(ValueError, match="job_id"):
        await get_job_trial_status(job_id)

    create_client.assert_not_called()
