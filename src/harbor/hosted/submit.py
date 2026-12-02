"""Submit validated hosted jobs to the Harbor Hub launch API."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypeGuard
from uuid import UUID, uuid4

import httpx
from harbor_client import AsyncHarborAPIClient
from harbor_client.jobs.types.submit_job_request_config import SubmitJobRequestConfig

from harbor.api.client import HarborAPIError, create_client
from harbor.auth.client import require_user_id
from harbor.constants import HARBOR_VIEWER_JOBS_URL
from harbor.hosted.api_errors import (
    has_control_characters,
    hosted_api_failure,
    problem_details,
)
from harbor.hosted.config import HostedJobConfig, HostedRegradeSource
from harbor.hosted.secrets import validate_secret


def _is_nonnegative_int(value: object) -> TypeGuard[int]:
    return type(value) is int and value >= 0


@dataclass(frozen=True)
class HostedSubmitResult:
    job_id: UUID | None
    """``None`` for a dry run — nothing was queued, so no job exists."""
    job_name: str
    viewer_url: str | None
    """``None`` for a dry run: there is no job page to link to."""
    n_trials: int | None
    """Trials queued by the API; ``None`` when the response omits the count.

    On a dry run this is the trial count the submission *would* create.
    """
    owner_org: str | None = None
    """Organization the API resolved as the owner, when it reported one."""
    max_running_trials: int | None = None
    """Effective organization concurrency."""

    def concurrency_notice(self, requested: int) -> str | None:
        """Explain an organization limit that restricts this submitted job."""
        limit = self.max_running_trials
        trials = self.n_trials
        if (
            not _is_nonnegative_int(requested)
            or not _is_nonnegative_int(limit)
            or limit == 0
            or not _is_nonnegative_int(trials)
            or min(requested, trials) <= limit
        ):
            return None
        if limit == 1:
            return (
                "Your organization can run 1 trial at a time. Verify a card to "
                "unlock 1,000 concurrent trials with the free Developer "
                "plan: https://hub.harborframework.com/billing"
            )
        return (
            f"Your organization can run up to {limit:,} trials at a time "
            f"across all jobs (this job requested {requested:,}). "
            "Manage your plan at https://hub.harborframework.com/billing"
        )


class HostedQuotaExceededError(RuntimeError):
    """Raised when Harbor Hub rejects a hosted launch due to quota limits."""


_QUOTA_ERROR_CODE = "quota_exceeded"


def dump_hosted_config(config: HostedJobConfig) -> dict[str, object]:
    """Serialize a config for the Hub edge API.

    The Hub schemas validate task, dataset, and agent entries with Zod
    ``.optional()`` fields, which reject an explicit ``null``: unset fields
    must be absent. Only those entries are stripped. Everywhere else the config
    passes through ``looseObject`` validation verbatim, and keeping explicit
    nulls preserves their meaning on replay (e.g.
    ``retry.exclude_exceptions: null`` disables the default exclusion list
    rather than restoring it).

    An explicit ``agents[].secrets: []`` must survive while ``None`` remains
    absent. ``exclude_none`` gives exactly that.
    """
    body: dict[str, object] = {
        key: value
        for key, value in config.model_dump(mode="json").items()
        if key not in {"organization", "job_secrets"}
    }
    # The hub derives the concurrency mode; omitting the count requests it.
    if config.automatic_concurrency:
        body.pop("n_concurrent_trials", None)
    if config.credential_mode is None:
        # Let the API apply its own default rather than pinning one here.
        body.pop("credential_mode", None)
    if config.static_outbound_ip is None:
        body.pop("static_outbound_ip", None)
    body["tasks"] = [
        task.model_dump(mode="json", exclude_none=True) for task in config.tasks
    ]
    body["datasets"] = [
        dataset.model_dump(mode="json", exclude_none=True)
        for dataset in config.datasets
    ]
    body["agents"] = [
        agent.model_dump(mode="json", exclude_none=True, by_alias=True)
        for agent in config.agents
    ]
    return body


async def _organization_id(
    client: AsyncHarborAPIClient, organization: str | None
) -> str | None:
    if organization is None:
        return None
    try:
        return str(UUID(organization))
    except ValueError:
        return (await client.organizations.get_by_name(name=organization)).id


def _validate_submit_inputs(
    job_secrets: dict[str, str] | None,
    registry_credentials: dict[str, str] | None,
    organization: str | None,
) -> None:
    if organization is not None and (
        not isinstance(organization, str)
        or not organization.strip()
        or has_control_characters(organization)
    ):
        raise ValueError("organization must not be blank or contain control characters")
    if job_secrets is not None:
        for env_var, value in job_secrets.items():
            validate_secret(env_var, value)
    if registry_credentials is None:
        return
    for host, selector in registry_credentials.items():
        if (
            not isinstance(host, str)
            or not host
            or has_control_characters(host)
            or any(char.isspace() for char in host)
        ):
            raise ValueError(
                "registry credential hosts must be non-empty and contain no "
                "whitespace or control characters"
            )
        if (
            not isinstance(selector, str)
            or not selector
            or selector[0].isspace()
            or selector[-1].isspace()
            or has_control_characters(selector)
            or any(char.isspace() and char != " " for char in selector)
        ):
            raise ValueError(
                "registry credential selectors must be non-blank, use only "
                "ordinary interior spaces, and contain no boundary whitespace "
                "or control characters"
            )


def _optional_count(value: object, *, allow_zero: bool = True) -> int | None:
    if not _is_nonnegative_int(value) or (value == 0 and not allow_zero):
        return None
    return value


async def submit_hosted_job(
    config: HostedJobConfig,
    job_secrets: dict[str, str] | None = None,
    registry_credentials: dict[str, str] | None = None,
    organization: str | None = None,
    dry_run: bool = False,
    regrade: HostedRegradeSource | None = None,
) -> HostedSubmitResult:
    """Submit a hosted job.

    ``job_secrets`` maps env var names to secret values that apply to this
    job only. They travel as a sibling of ``config`` (never inside it, so they
    cannot reach the persisted config), are KMS-encrypted by the API, and are
    injected into this job's trials ahead of account-wide secrets.

    ``registry_credentials`` maps registry hosts to a credential id or display
    name, pinning which stored pull credential authenticates each host's
    private task images. Also a sibling of ``config``; only needed when
    several active credentials match one host.

    ``organization`` selects the organization that owns the hosted job. When
    omitted, the Hub defaults to the caller's personal organization for
    compatibility with older clients.

    ``dry_run`` asks the API to validate the submission and stop: it resolves
    tasks, agents and the owner org, checks credential and registry selections,
    and reports the trial count, but queues nothing and never charges quota.
    Credentials are validated by name only — a dry run skips encryption, so it
    works against a deployment with no credential encryptor configured.
    """
    _validate_submit_inputs(job_secrets, registry_credentials, organization)
    await require_user_id()
    submit_config = dump_hosted_config(config)
    submit_config.setdefault("credential_mode", "gateway")
    request: dict[str, Any] = {
        "config": SubmitJobRequestConfig.model_validate(submit_config),
        "relay_inference": False,
        "session_id": None,
        "idempotency_key": str(uuid4()),
    }
    if dry_run:
        request["dry_run"] = True
    if regrade is not None:
        request["regrade"] = regrade.request_payload()
    if job_secrets:
        request["job_secrets"] = job_secrets
    if registry_credentials:
        request["registry_credentials"] = registry_credentials
    try:
        async with create_client(require_auth=True) as client:
            owner_id = await _organization_id(client, organization)
            if owner_id is not None:
                request["organization_id"] = owner_id
            # Submission is idempotent. The generated client retries the same
            # serialized request with its original idempotency key.
            client.jobs.set_submit_config(
                {"retry": {"http_methods_to_retry": ["POST"], "attempts": 3}}
            )
            response = await client.jobs.submit(**request)
    except HarborAPIError as exc:
        problem = problem_details(exc)
        if exc.status_code == 429 or problem.get("code") == _QUOTA_ERROR_CODE:
            raise HostedQuotaExceededError(
                "Hosted quota exceeded. Check your hosted usage and plan at "
                "https://hub.harborframework.com/billing."
            ) from None
        raise hosted_api_failure("Hosted submit", exc) from None
    except httpx.RequestError as exc:
        raise hosted_api_failure("Hosted submit", exc) from None
    data = response.model_dump(mode="json", by_alias=True)
    raw_job_id = data.get("job_id")
    job_id = None
    if raw_job_id is None:
        if not dry_run:
            raise RuntimeError("Hosted submit failed: API returned no job id.")
    else:
        try:
            job_id = UUID(raw_job_id)
        except (AttributeError, TypeError, ValueError):
            raise RuntimeError(
                "Hosted submit failed: API returned an invalid job id."
            ) from None
    owner = data.get("owner_organization")
    owner = owner if isinstance(owner, dict) else {}
    return HostedSubmitResult(
        job_id=job_id,
        job_name=str(data.get("job_name") or config.job_name),
        viewer_url=(
            str(data.get("viewer_url") or f"{HARBOR_VIEWER_JOBS_URL}/{job_id}")
            if job_id
            else None
        ),
        n_trials=_optional_count(data.get("n_trials")),
        owner_org=str(owner["name"]) if owner.get("name") else None,
        max_running_trials=_optional_count(
            owner.get("max_running_trials"), allow_zero=False
        ),
    )
