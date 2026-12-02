import asyncio
import math
from dataclasses import dataclass
from pathlib import Path

from pydantic import AnyHttpUrl, TypeAdapter, ValidationError

from harbor.agents.agent_auth_resolution import resolve_agent_model_connection
from harbor.agents.factory import AgentFactory
from harbor.environments.factory import EnvironmentFactory
from harbor.job_plan import JobPlan
from harbor.metrics.mean import Mean
from harbor.models.job.config import JobConfig
from harbor.models.job.lock import JobLock, TrialLock, build_trial_lock
from harbor.models.model_api_format import ModelApiFormat
from harbor.models.task.task import Task
from harbor.models.trial.config import AgentConfig, TaskConfig, TrialConfig
from harbor.server.models import APIError

_RELAY_URL = TypeAdapter(AnyHttpUrl)


def relay_agent_config(config: AgentConfig, base_url: str, token: str) -> AgentConfig:
    if not isinstance(base_url, str) or any(
        c.isspace() or ord(c) < 32 or ord(c) == 127 for c in base_url
    ):
        raise ValueError("Relay base_url must be a URL without whitespace or controls.")
    try:
        url = _RELAY_URL.validate_python(base_url, strict=True)
    except ValidationError:
        raise ValueError("Relay base_url must be a valid HTTP(S) URL.") from None
    if not url.host or url.query is not None or url.fragment is not None:
        raise ValueError("Relay base_url requires a hostname and no query or fragment.")
    if not isinstance(token, str) or not token or any(c in token for c in "\r\n\0"):
        raise ValueError(
            "Relay token must be a non-empty string without CR, LF, or NUL."
        )

    key_name = "HARBOR_MODEL_API_KEY"
    config = config.model_copy(
        update={
            "base_url": base_url.rstrip("/"),
            "model_api_key_name": key_name,
            "env": {**config.env, key_name: token},
            # Freeze the original group before the per-rollout credential changes it.
            "concurrency_group": config.concurrency_group
            if config.concurrency_group is not None
            else config.concurrency_key,
        }
    )
    connection = resolve_agent_model_connection(config)
    if (
        not connection.can_configure_base_url
        or connection.api_key != token
        or connection.api_key_destination_name is None
    ):
        raise ValueError(
            "This agent configuration cannot use relay URL/token overrides."
        )
    if connection.model_api_format in {
        ModelApiFormat.OPENAI_CHAT_COMPLETIONS,
        ModelApiFormat.OPENAI_RESPONSES,
    }:
        config.base_url = base_url.rstrip("/") + "/v1"
    return config


@dataclass
class ResolvedJob:
    config: JobConfig
    lock: JobLock
    trials: list[TrialConfig]


def locked_task(lock: TrialLock) -> TaskConfig:
    task = lock.task
    if task.type == "package":
        return TaskConfig(name=task.name, ref=task.digest, source=task.source)
    if task.path is None:
        raise APIError("BadRequest", "Local/git task locks require a path.")
    return TaskConfig(
        path=task.path if task.type == "git" else task.path.expanduser().resolve(),
        git_url=task.git_url if task.type == "git" else None,
        git_commit_id=task.git_commit_id if task.type == "git" else None,
        source=task.source,
    )


def _validate_agent_concurrency(agent: AgentConfig) -> None:
    limit = agent.n_concurrent
    if limit is not None and (type(limit) is not int or limit < 1):
        raise APIError("BadRequest", "Agent n_concurrent must be a positive integer.")


async def validate_trials(
    configs: list[TrialConfig],
    locks: list[TrialLock],
    *,
    skip_credential_checks: bool = False,
    relay_inference: bool = False,
) -> None:
    for config in configs:
        _validate_agent_concurrency(config.agent)
        if config.user_agent is not None:
            _validate_agent_concurrency(config.user_agent)
    downloads = await JobPlan.cache_tasks([config.task for config in configs])
    limits: dict[str, int] = {}
    for config, lock in zip(configs, locks, strict=True):
        if lock.schema_version != 2:
            raise APIError("BadRequest", "TrialLock schema_version must be 2.")
        if config.environment.stream:
            raise APIError("BadRequest", "Workspace streaming is outside this MVP.")
        if config.agent.n_concurrent is not None:
            key = config.agent.concurrency_key
            if key in limits and limits[key] != config.agent.n_concurrent:
                raise APIError("BadRequest", "Conflicting agent concurrency limits.")
            limits[key] = config.agent.n_concurrent
        agent = (
            relay_agent_config(
                config.agent, "http://relay.invalid/inference", "preflight"
            )
            if relay_inference
            else config.agent
        )
        AgentFactory.run_preflight(
            agent,
            bridge=config.user_agent.bridge.kind if config.user_agent else None,
            skip_credential_checks=skip_credential_checks,
        )
        if config.user_agent is not None:
            AgentFactory.run_preflight(
                config.user_agent, skip_credential_checks=skip_credential_checks
            )
        EnvironmentFactory.validate_resource_policies(config.environment)
        download = downloads[config.task.get_task_id()]
        Task(
            download.path,
            extra_instruction_paths=config.extra_instruction_paths,
            extra_instructions=config.extra_instructions,
            disable_verification=config.verifier.disable,
        )
        actual = build_trial_lock(trial_config=config, task_download_result=download)
        if actual != lock:
            raise APIError(
                "Conflict",
                f"Inputs changed for task {lock.task.name!r}.",
                409,
            )
        # Bulk validation must leave room for reads and controls on other jobs.
        await asyncio.sleep(0)


async def resolve_config(
    config: JobConfig,
    *,
    relay_inference: bool = False,
    skip_credential_checks: bool = False,
) -> ResolvedJob:
    config = config.model_copy(deep=True)
    if config.source_jobs or config.metrics:
        raise APIError(
            "BadRequest",
            "Source jobs and custom job metrics are outside this MVP.",
        )
    if not config.agents or type(config.n_attempts) is not int or config.n_attempts < 1:
        raise APIError(
            "BadRequest", "A job requires agents and a positive integer n_attempts."
        )
    if type(config.n_concurrent_trials) is not int or config.n_concurrent_trials < 1:
        raise APIError("BadRequest", "n_concurrent_trials must be a positive integer.")
    retry = config.retry
    waits = (retry.min_wait_sec, retry.max_wait_sec, retry.wait_multiplier)
    if any(
        type(value) is bool or not math.isfinite(value) or value < 0 for value in waits
    ):
        raise APIError(
            "BadRequest",
            "Retry delays and multiplier must be finite and nonnegative numbers.",
        )
    if retry.min_wait_sec > retry.max_wait_sec:
        raise APIError("BadRequest", "min_wait_sec must not exceed max_wait_sec.")
    if type(retry.max_retries) is not int or retry.max_retries < 0:
        raise APIError("BadRequest", "max_retries must be a nonnegative integer.")
    for agent in config.agents:
        _validate_agent_concurrency(agent)
        if (
            agent.n_concurrent is not None
            and agent.n_concurrent > config.n_concurrent_trials
        ):
            raise APIError(
                "BadRequest",
                "Agent concurrency must be positive and not exceed job concurrency.",
            )
    if config.user_agent is not None:
        _validate_agent_concurrency(config.user_agent)
    # Files are owned by the runtime, never by a caller-supplied output path.
    plan_config = config.model_copy(deep=True)
    plan_config.jobs_dir = Path("jobs")
    plan = await JobPlan.from_config(plan_config)
    if any(
        not isinstance(metric, Mean)
        for metrics in plan.metrics.values()
        for metric in metrics
    ):
        raise APIError("BadRequest", "Custom dataset metrics are outside this MVP.")
    lock, trials = plan.job_lock, plan.trial_configs
    # Keep task references pinned to the resolved content while work is queued.
    for trial, trial_lock in zip(trials, lock.trials, strict=True):
        trial.task = locked_task(trial_lock)
    if lock.schema_version != 3:
        raise APIError("BadRequest", "JobLock schema_version must be 3.")
    if not trials:
        raise APIError("BadRequest", "A job requires rollouts.")
    await validate_trials(
        trials,
        lock.trials,
        skip_credential_checks=skip_credential_checks or config.skip_credential_checks,
        relay_inference=relay_inference,
    )
    return ResolvedJob(config, lock, trials)
