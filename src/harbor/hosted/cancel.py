"""Cancel hosted jobs through Harbor Hub."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx

from harbor.api.client import HarborAPIError, create_client
from harbor.hosted.status import (
    HostedJobTrialStatus,
    _parse_job_id,
    get_job_trial_status,
)


@dataclass(frozen=True)
class HostedCancelResult:
    job_id: UUID
    status: HostedJobTrialStatus | None
    status_error: str | None = None


async def cancel_hosted_job(
    job_id: str | UUID,
    *,
    force: bool = True,
) -> HostedCancelResult:
    parsed_job_id = _parse_job_id(job_id)
    if not isinstance(force, bool):
        raise TypeError("force must be a bool.")
    key = str(uuid4())
    async with create_client(require_auth=True) as client:
        try:
            await client.jobs.cancel(
                job_id=str(parsed_job_id), idempotency_key=key, force=force
            )
        except (HarborAPIError, httpx.HTTPError, ValueError) as exc:
            if (
                isinstance(exc, HarborAPIError)
                and exc.status_code is not None
                and exc.status_code < 500
            ):
                raise
            raise RuntimeError(
                f"Cancellation outcome may be unknown ({type(exc).__name__}). Idempotency-Key: {key}"
            ) from None
    # A failed refresh must not erase the accepted command or repeat it.
    try:
        status = await get_job_trial_status(parsed_job_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        return HostedCancelResult(
            job_id=parsed_job_id,
            status=None,
            status_error=f"Could not refresh job status ({type(exc).__name__}).",
        )
    return HostedCancelResult(
        job_id=parsed_job_id,
        status=status,
    )
