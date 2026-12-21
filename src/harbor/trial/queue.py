import asyncio
import shutil
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

from harbor.models.job.config import RetryConfig
from harbor.models.trial.config import AgentConfig, TrialConfig
from harbor.models.trial.result import TrialResult
from harbor.trial.hooks import HookCallback, TrialEvent, TrialHookEvent
from harbor.utils.logger import logger


@dataclass(frozen=True)
class _AgentSemaphorePermit:
    allocations: tuple[tuple[str, int], ...]


@dataclass
class _AgentPool:
    limit: int
    available: int


class TrialQueue:
    """
    Handles orchestration of concurrent trials.

    Receives TrialConfigs, creates Trial objects internally, runs them
    with retry logic, and returns TrialResult tasks. Concurrency is
    bounded by an asyncio.Semaphore. Hooks are wired to each Trial
    instance — Trial handles all event invocations.
    """

    def __init__(
        self,
        n_concurrent: int,
        retry_config: RetryConfig | None = None,
        hooks: dict[TrialEvent, list[HookCallback]] | None = None,
    ):
        if hooks is None:
            hooks = {event: [] for event in TrialEvent}
        else:
            for event in TrialEvent:
                hooks.setdefault(event, [])

        self._n_concurrent = n_concurrent
        self._retry_config = retry_config if retry_config is not None else RetryConfig()
        self._hooks = hooks
        self._logger = logger.getChild(__name__)
        self._semaphore = asyncio.Semaphore(n_concurrent)
        self._agent_pool_limits: dict[str, int | None] = {}
        self._agent_pool_semaphores: dict[str, _AgentPool] = {}
        self._agent_pool_condition = asyncio.Condition()
        self._held_agent_permits: dict[str, list[_AgentSemaphorePermit]] = {}

    def add_hook(self, event: TrialEvent, callback: HookCallback) -> "TrialQueue":
        """Register a callback for a trial lifecycle event and return the queue."""
        self._hooks[event].append(callback)
        return self

    def on_trial_started(self, callback: HookCallback) -> "TrialQueue":
        """Register a callback that runs when a queued trial starts."""
        return self.add_hook(TrialEvent.START, callback)

    def on_environment_started(self, callback: HookCallback) -> "TrialQueue":
        """Register a callback that runs when a trial environment starts."""
        return self.add_hook(TrialEvent.ENVIRONMENT_START, callback)

    def on_agent_started(self, callback: HookCallback) -> "TrialQueue":
        """Register a callback that runs when a trial agent starts."""
        return self.add_hook(TrialEvent.AGENT_START, callback)

    def on_agent_ended(self, callback: HookCallback) -> "TrialQueue":
        """Register a callback that runs when a trial agent ends."""
        return self.add_hook(TrialEvent.AGENT_END, callback)

    def on_verification_started(self, callback: HookCallback) -> "TrialQueue":
        """Register a callback that runs when trial verification starts."""
        return self.add_hook(TrialEvent.VERIFICATION_START, callback)

    def on_trial_ended(self, callback: HookCallback) -> "TrialQueue":
        """Register a callback that runs when a queued trial ends."""
        return self.add_hook(TrialEvent.END, callback)

    def on_trial_cancelled(self, callback: HookCallback) -> "TrialQueue":
        """Register a callback that runs when a queued trial is cancelled."""
        return self.add_hook(TrialEvent.CANCEL, callback)

    def _calculate_backoff_delay_sec(self, attempt: int) -> float:
        """Calculate the backoff delay for a retry attempt."""
        delay_sec = self._retry_config.min_wait_sec * (
            self._retry_config.wait_multiplier**attempt
        )
        return min(delay_sec, self._retry_config.max_wait_sec)

    def _setup_hooks(self, trial) -> None:
        """Wire queue-level hooks to the trial."""
        if self._uses_agent_concurrency(trial.config):
            trial.add_hook(TrialEvent.AGENT_START, self._acquire_agent_permit)
            trial.add_hook(TrialEvent.AGENT_END, self._release_agent_permit)
            # Backstop cleanup for cancellation or hook failures after acquire.
            # It only releases permits held by this trial name.
            trial.add_hook(TrialEvent.END, self._release_all_agent_permits)
            trial.add_hook(TrialEvent.CANCEL, self._release_all_agent_permits)

        for event, hooks in self._hooks.items():
            for hook in hooks:
                trial.add_hook(event, hook)

    def _uses_agent_concurrency(self, trial_config: TrialConfig) -> bool:
        specs = self._agent_specs(trial_config)
        return any(spec.n_concurrent is not None for spec in specs)

    def _agent_specs(self, trial_config: TrialConfig) -> list[AgentConfig]:
        if trial_config.participants:
            return list(trial_config.participants)
        return [trial_config.agent]

    def _collect_trial_pool_requirements(
        self, trial_config: TrialConfig, pending: dict[str, int | None] | None = None
    ) -> list[tuple[str, int]]:
        new_limits: dict[str, int | None] = {} if pending is None else pending
        required: dict[str, int] = {}
        for spec in self._agent_specs(trial_config):
            limit = spec.n_concurrent
            if spec.concurrency_group is not None and limit is None:
                raise ValueError(
                    f"Agents in concurrency_group {spec.concurrency_group!r} must "
                    "set n_concurrent."
                )
            key = spec.concurrency_key
            if key in self._agent_pool_limits:
                existing_limit = self._agent_pool_limits[key]
            else:
                existing_limit = new_limits.setdefault(key, limit)
            if existing_limit != limit:
                raise ValueError(
                    f"Conflicting n_concurrent values for agent concurrency pool {key!r}: "
                    f"{existing_limit} and {limit}."
                )
            if limit is not None:
                count = required.get(key, 0) + 1
                if count > limit:
                    raise ValueError(
                        f"Trial requires {count} permits from agent concurrency pool "
                        f"{key!r}, exceeding its n_concurrent limit of {limit}."
                    )
                required[key] = count
        if pending is None:
            self._register_agent_pools(new_limits)
        return sorted(required.items())

    def _register_agent_pools(self, pending: dict[str, int | None]) -> None:
        self._agent_pool_limits.update(pending)
        for key, limit in pending.items():
            if limit is not None:
                self._agent_pool_semaphores[key] = _AgentPool(limit, limit)

    def _validate_agent_concurrency(self, configs: list[TrialConfig]) -> None:
        pending: dict[str, int | None] = {}
        for config in configs:
            self._collect_trial_pool_requirements(config, pending)
        self._register_agent_pools(pending)

    async def _acquire_agent_permit(self, event: TrialHookEvent) -> None:
        reqs = self._collect_trial_pool_requirements(event.config)
        if not reqs:
            return
        pools = self._agent_pool_semaphores
        async with self._agent_pool_condition:
            await self._agent_pool_condition.wait_for(
                lambda: all(pools[key].available >= count for key, count in reqs)
            )
            for key, count in reqs:
                pools[key].available -= count
            self._held_agent_permits.setdefault(event.trial_name, []).append(
                _AgentSemaphorePermit(allocations=tuple(reqs))
            )

    async def _release_agent_permit(
        self, event: TrialHookEvent, *, all_permits: bool = False
    ) -> None:
        async with self._agent_pool_condition:
            permits = self._held_agent_permits.get(event.trial_name)
            if not permits:
                return
            while permits:
                for key, count in permits.pop().allocations:
                    self._agent_pool_semaphores[key].available += count
                if not all_permits:
                    break
            if not permits:
                self._held_agent_permits.pop(event.trial_name)
            self._agent_pool_condition.notify_all()

    async def _release_all_agent_permits(self, event: TrialHookEvent) -> None:
        await self._release_agent_permit(event, all_permits=True)

    async def _execute_trial_with_retries(
        self, trial_config: TrialConfig
    ) -> TrialResult:
        """Execute a trial with retry logic."""
        from harbor.trial.trial import Trial

        for attempt in range(self._retry_config.max_retries + 1):
            trial = await Trial.create(trial_config)
            self._setup_hooks(trial)
            result = await trial.run()

            exceptions = result.recorded_exceptions()
            if not exceptions:
                return result

            # A retry replays the entire trial, including earlier steps.
            if not all(
                self._retry_config.is_retryable(error.exception_type)
                for error in exceptions
            ):
                self._logger.debug(
                    "Not retrying trial because an error is excluded by the retry policy"
                )
                return result
            if attempt == self._retry_config.max_retries:
                self._logger.debug(
                    "Not retrying trial because the maximum number of retries has been "
                    "reached"
                )
                return result

            shutil.rmtree(trial.paths.trial_dir, ignore_errors=True)

            delay_sec = self._calculate_backoff_delay_sec(attempt)

            self._logger.debug(
                f"Trial {trial_config.trial_name} failed with exception "
                f"{', '.join(error.exception_type for error in exceptions)}. Retrying in "
                f"{delay_sec:.2f} seconds..."
            )

            await asyncio.sleep(delay_sec)

        raise RuntimeError(
            f"Trial {trial_config.trial_name} produced no result. This should never "
            "happen."
        )

    async def _run_trial(self, trial_config: TrialConfig) -> TrialResult:
        """Execute a single trial, acquiring the semaphore for concurrency control."""
        async with self._semaphore:
            return await self._execute_trial_with_retries(trial_config)

    def submit(self, trial_config: TrialConfig) -> Coroutine[Any, Any, TrialResult]:
        """
        Return a coroutine that executes one trial.

        The caller decides how to schedule it (await, gather, TaskGroup).
        """
        self._validate_agent_concurrency([trial_config])
        return self._run_trial(trial_config)

    def submit_batch(
        self, configs: list[TrialConfig]
    ) -> list[Coroutine[Any, Any, TrialResult]]:
        """
        Return coroutines for multiple trials, ordered to match `configs`.
        """
        self._validate_agent_concurrency(configs)
        return [self._run_trial(config) for config in configs]
