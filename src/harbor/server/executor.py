import asyncio
from collections.abc import Awaitable, Callable
from uuid import UUID

from harbor.models.trial.config import TrialConfig
from harbor.models.trial.result import TrialResult
from harbor.trial.hooks import TrialEvent, TrialHookEvent
from harbor.trial.trial import Trial

ResultCallback = Callable[[TrialResult], Awaitable[None]]


class TrialExecutor:
    """Adapter around the existing agent, sandbox, verifier and cleanup lifecycle."""

    def __init__(self) -> None:
        self.active: dict[UUID, Trial | None] = {}
        self.agent_slots: dict[tuple[UUID | None, str], asyncio.Semaphore] = {}

    def get_result(self, rollout_id: UUID) -> TrialResult | None:
        trial = self.active.get(rollout_id)
        if trial is None:
            return None
        try:
            return trial.result
        except RuntimeError:
            return None

    async def run(
        self,
        rollout_id: UUID,
        config: TrialConfig,
        on_result: ResultCallback,
    ) -> TrialResult:
        if rollout_id in self.active:
            raise ValueError(f"Rollout {rollout_id} is already running")
        limit = config.agent.n_concurrent
        if limit is not None and limit < 1:
            raise ValueError("Agent n_concurrent must be at least 1")

        self.active[rollout_id] = None
        key = None
        held = False
        semaphore = None

        async def acquire(event: TrialHookEvent) -> None:
            nonlocal held
            if semaphore is not None:
                await semaphore.acquire()
                held = True

        def release_slot() -> None:
            nonlocal held
            if semaphore is not None and held:
                semaphore.release()
                held = False

        async def release(event: TrialHookEvent) -> None:
            release_slot()

        async def report_result(event: TrialHookEvent) -> None:
            await on_result(event.result)

        try:
            trial = await Trial.create(config, trial_id=rollout_id)
            self.active[rollout_id] = trial
            if limit is not None:
                key = (config.job_id, config.agent.concurrency_key)
                semaphore = self.agent_slots.get(key)
                if semaphore is None:
                    semaphore = self.agent_slots[key] = asyncio.Semaphore(limit)

                trial.add_hook(TrialEvent.AGENT_START, acquire)
                trial.add_hook(TrialEvent.AGENT_END, release)
            for event in TrialEvent:
                trial.add_hook(event, report_result)

            try:
                return await trial.run()
            finally:
                result = self.get_result(rollout_id)
                if result is not None:
                    await on_result(result)
        finally:
            release_slot()
            self.active.pop(rollout_id, None)
            if key is not None and not any(
                item is not None
                and item.config.agent.n_concurrent is not None
                and (item.config.job_id, item.config.agent.concurrency_key) == key
                for item in self.active.values()
            ):
                self.agent_slots.pop(key, None)
