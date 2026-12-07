"""Read hosted trial status counts from Harbor Hub."""

from __future__ import annotations

from harbor.api.encoding import encode_query

import math
import unicodedata
from dataclasses import dataclass
from uuid import UUID

from harbor.api.client import HarborAPIError, create_client


_COUNT_FIELDS = ("pending", "running", "completed", "failed", "canceled", "total")


def _parse_job_id(job_id: str | UUID) -> UUID:
    if isinstance(job_id, UUID):
        return job_id
    if not isinstance(job_id, str):
        raise ValueError("job_id must be a UUID or UUID string")
    if not job_id or any(
        character.isspace() or unicodedata.category(character) == "Cc"
        for character in job_id
    ):
        raise ValueError(
            "job_id must be a non-empty UUID string without whitespace or control characters"
        )
    try:
        return UUID(job_id)
    except ValueError as exc:
        raise ValueError(f"job_id is not a valid UUID: {job_id!r}") from exc


def _parse_count(name: str, value: object) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer or finite integral float")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        parsed = int(value)
    else:
        raise ValueError(f"{name} must be an integer or finite integral float")
    if parsed < 0:
        raise ValueError(f"{name} must be nonnegative")
    return parsed


@dataclass(frozen=True)
class HostedJobTrialStatus:
    job_id: UUID
    pending: int
    running: int
    completed: int
    failed: int
    canceled: int
    total: int

    def __post_init__(self) -> None:
        for name in _COUNT_FIELDS:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer")
            if value < 0:
                raise ValueError(f"{name} must be nonnegative")

    @property
    def derived_status(self) -> str:
        if self.running:
            return "running"
        if self.pending:
            return "pending"
        if self.failed:
            return "failed"
        if self.canceled:
            return "canceled"
        if self.total == 0:
            # No trials at all — nothing ran, so "completed" would mislead.
            return "pending"
        return "completed"


async def get_job_trial_status(job_id: str | UUID) -> HostedJobTrialStatus | None:
    parsed_job_id = _parse_job_id(job_id)
    try:
        async with create_client(require_auth=True) as client:
            data = await client.jobs.get_trial_status(
                **encode_query({"job_id": str(parsed_job_id)})
            )
    except HarborAPIError as exc:
        if exc.status_code == 404:
            return None
        raise
    if not data:
        return None
    row = data[0]

    return HostedJobTrialStatus(
        job_id=parsed_job_id,
        pending=_parse_count("pending", row.pending),
        running=_parse_count("running", row.running),
        completed=_parse_count("completed", row.completed),
        failed=_parse_count("failed", row.failed),
        canceled=_parse_count("canceled", row.canceled),
        total=_parse_count("total", row.total),
    )
