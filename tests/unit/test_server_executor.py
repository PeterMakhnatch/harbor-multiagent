import asyncio
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from harbor.server.executor import TrialExecutor
from harbor.trial.hooks import TrialEvent
from harbor.trial.trial import Trial


class FakeTrial:
    def __init__(self, config):
        self.config = config
        self.result = object()
        self.hooks = defaultdict(list)
        self.starting = asyncio.Event()
        self.started = asyncio.Event()
        self.finish = asyncio.Event()

    def add_hook(self, event, callback):
        self.hooks[event].append(callback)

    async def run(self):
        self.starting.set()
        for hook in self.hooks[TrialEvent.AGENT_START]:
            await hook(SimpleNamespace(result=self.result))
        self.started.set()
        await self.finish.wait()
        return self.result


@pytest.fixture
def setup(monkeypatch):
    config = SimpleNamespace(
        job_id=uuid4(), agent=SimpleNamespace(n_concurrent=1, concurrency_key="agent")
    )
    create = AsyncMock()
    monkeypatch.setattr(Trial, "create", create)
    return TrialExecutor(), config, create


async def wait(event):
    await asyncio.wait_for(event.wait(), timeout=5)


async def stop(*tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("limit", [0, -1])
async def test_invalid_limit_rejected_before_creation(setup, limit):
    executor, config, create = setup
    config.agent.n_concurrent = limit
    with pytest.raises(ValueError, match="n_concurrent"):
        await executor.run(uuid4(), config, AsyncMock())
    create.assert_not_called()
    assert not executor.active
    assert not executor.agent_slots


@pytest.mark.parametrize("cancel_creation", [False, True])
async def test_duplicate_during_creation_and_final_callback(setup, cancel_creation):
    executor, config, create = setup
    rollout_id = uuid4()
    trial = FakeTrial(config)
    creating, create_gate = asyncio.Event(), asyncio.Event()
    reporting, report_gate = asyncio.Event(), asyncio.Event()

    async def create_trial(*args, **kwargs):
        creating.set()
        await create_gate.wait()
        return trial

    async def report(result):
        if trial.finish.is_set():
            reporting.set()
            await report_gate.wait()

    async def reject_duplicate():
        with pytest.raises(ValueError, match="already running"):
            await asyncio.wait_for(
                executor.run(rollout_id, config, AsyncMock()), timeout=5
            )

    create.side_effect = create_trial
    task = asyncio.create_task(executor.run(rollout_id, config, report))
    try:
        await wait(creating)
        assert executor.get_result(rollout_id) is None
        await reject_duplicate()
        if cancel_creation:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            task = asyncio.create_task(executor.run(rollout_id, config, report))
        create_gate.set()
        await wait(trial.started)
        trial.finish.set()
        await wait(reporting)
        await reject_duplicate()
        assert create.await_count == (2 if cancel_creation else 1)
        assert executor.get_result(rollout_id) is trial.result
        report_gate.set()
        assert await task is trial.result
        assert not executor.active
        assert not executor.agent_slots
    finally:
        report_gate.set()
        await stop(task)


async def test_failed_acquisition_removes_slot(setup, monkeypatch):
    executor, config, create = setup
    slot = asyncio.BoundedSemaphore(1)
    monkeypatch.setattr(slot, "acquire", AsyncMock(side_effect=RuntimeError("acquire")))
    executor.agent_slots[(config.job_id, config.agent.concurrency_key)] = slot
    create.return_value = FakeTrial(config)
    with pytest.raises(RuntimeError, match="acquire"):
        await executor.run(uuid4(), config, AsyncMock())
    assert not executor.active
    assert not executor.agent_slots


@pytest.mark.parametrize("cancel", [False, True])
async def test_final_callback_failure_releases_shared_slot(setup, cancel):
    executor, config, create = setup
    first, second = FakeTrial(config), FakeTrial(config)
    create.side_effect = [first, second]
    reporting, report_gate = asyncio.Event(), asyncio.Event()

    async def report(result):
        if first.finish.is_set():
            reporting.set()
            await report_gate.wait()
            raise RuntimeError("checkpoint failed")

    tasks = [asyncio.create_task(executor.run(uuid4(), config, report))]
    try:
        await wait(first.started)
        key = (config.job_id, config.agent.concurrency_key)
        slot = executor.agent_slots[key]
        tasks.append(asyncio.create_task(executor.run(uuid4(), config, AsyncMock())))
        await wait(second.starting)
        assert not second.started.is_set()
        first.finish.set()
        await wait(reporting)
        if cancel:
            tasks[0].cancel()
        else:
            report_gate.set()
        with pytest.raises(asyncio.CancelledError if cancel else RuntimeError):
            await tasks[0]
        await wait(second.started)
        assert executor.agent_slots[key] is slot
        assert len(executor.active) == 1
        second.finish.set()
        assert await tasks[1] is second.result
        assert not executor.active
        assert not executor.agent_slots
    finally:
        report_gate.set()
        await stop(*tasks)
