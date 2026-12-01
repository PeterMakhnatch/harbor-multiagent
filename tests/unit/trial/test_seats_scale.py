"""SeatsTrial with many seats: readiness batches, bounded setup, play and
collection, startup pacing, and every seat's exit-code.txt. Agents sleep
briefly so that seats overlap; the bounds asserted are peaks."""

import asyncio
import contextlib
import json
import random
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any, override
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from harbor.agents.base import BaseAgent
from harbor.agents.installed.base import NonZeroAgentExitCodeError
from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.trial.config import (
    SeatScaleConfig,
    TaskConfig,
    TrialConfig,
    VerifierConfig,
)
from harbor.models.verifier.result import VerifierResult
from harbor.trial.seats import SeatsTrial
from harbor.trial.trial import Trial

SEATS = [f"s{number:02d}" for number in range(48)]
NO_VERIFIER = VerifierConfig(disable=True)
NOW: Counter[str] = Counter()
PEAK: Counter[str] = Counter()
STARTED: dict[str, float] = {}


@contextlib.contextmanager
def counted(phase: str) -> Iterator[None]:
    NOW[phase] += 1
    PEAK[phase] = max(PEAK[phase], NOW[phase])
    try:
        yield
    finally:
        NOW[phase] -= 1


class PacedAgent(BaseAgent):
    """Sets up and runs for the given seconds, then ends as ``fail`` says."""

    def __init__(self, *args, setup_sec=0.0, run_sec=0.01, fail="", **kwargs):
        super().__init__(*args, **kwargs)
        self.setup_sec, self.run_sec, self.fail = setup_sec, run_sec, fail

    @staticmethod
    @override
    def name() -> str:
        return "paced"

    @override
    def version(self) -> str:
        return "1.0"

    @override
    async def setup(self, environment: BaseEnvironment) -> None:
        with counted("setup"):
            await asyncio.sleep(self.setup_sec)
        if self.fail == "setup":
            raise RuntimeError("install broke")

    @override
    async def run(
        self, instruction: str, environment: BaseEnvironment, context: AgentContext
    ) -> None:
        STARTED[self.logs_dir.parent.name] = asyncio.get_running_loop().time()
        with counted("play"):
            await asyncio.sleep(self.run_sec)
        if self.fail == "exit":
            raise NonZeroAgentExitCodeError("Command failed (exit 7): make test")
        if self.fail == "crash":
            raise RuntimeError("seat crashed")
        if self.fail == "own-code":
            (self.logs_dir / "exit-code.txt").write_text("42")
            raise NonZeroAgentExitCodeError("Command failed (exit 9): make test")
        if self.fail == "hold":
            await asyncio.Event().wait()


async def compose(command: list[str], **_: Any) -> ExecResult:
    if command[0] == "cp" and command[1].endswith(":/logs/agent/."):
        with counted("collect"):
            await asyncio.sleep(0.005)
    stdout = "1000\n" if command[-1] == "exec bash -c 'id -u'" else ""
    return ExecResult(stdout=stdout, return_code=0)


async def _trial(
    root: Path,
    seats: dict[str, dict[str, Any]],
    *,
    timeout_sec: float = 30,
    bystanders: tuple[str, ...] = (),
    **config: Any,
) -> SeatsTrial:
    """A trial of ``seats``, each name mapped to its PacedAgent's kwargs."""
    for record in (NOW, PEAK, STARTED):
        record.clear()
    task_dir = root / "crowd"
    for directory in ("environment", "instructions", "tests"):
        (task_dir / directory).mkdir(parents=True)
    services = "".join(f"  {seat}: {{}}\n" for seat in seats)
    (task_dir / "environment" / "docker-compose.yaml").write_text(
        f"services:\n  main: {{}}\n{services}"
    )
    (task_dir / "tests" / "test.sh").write_text("#!/bin/bash\n")
    toml = f"[agent]\ntimeout_sec = {timeout_sec}\n"
    for seat in seats:
        (task_dir / "instructions" / f"{seat}.md").write_text(f"You are {seat}.")
        toml += f"[agents.{seat}]\nunder_test = {str(seat not in bystanders).lower()}\n"
    (task_dir / "task.toml").write_text(toml)
    agent = {
        "import_path": f"{__name__}:PacedAgent",
        "override_setup_timeout_sec": 0.15,
    }
    participants: Any = [
        {"seat": seat, "kwargs": kwargs, **agent} for seat, kwargs in seats.items()
    ]
    trial = await Trial.create(
        TrialConfig(
            task=TaskConfig(path=task_dir),
            trials_dir=root / "trials",
            participants=participants,
            **config,
        )
    )
    assert isinstance(trial, SeatsTrial)
    project: Any = trial.agent_environment
    project._run_docker_compose_command = AsyncMock(side_effect=compose)
    project.start = AsyncMock()
    project.stop = AsyncMock()
    verified = VerifierResult(rewards={"reward": 1})
    setattr(trial, "_run_shared_verifier", AsyncMock(return_value=verified))
    return trial


def _exit_codes(trial: SeatsTrial) -> dict[str, str]:
    files = {seat.name: seat.paths.agent_dir / "exit-code.txt" for seat in trial.seats}
    return {seat: file.read_text() for seat, file in files.items() if file.exists()}


async def test_readiness_waits_in_batches_and_names_the_late_batch(tmp_path: Path):
    seats = [*SEATS, "s48", "s49"]
    scale = {"readiness_batch_size": 16, "readiness_timeout_sec": 0.05}
    trial = await _trial(tmp_path, dict.fromkeys(seats, {}), seat_scale=scale)
    batches: list[list[str]] = []

    async def wait_for_services(services: list[str]) -> None:
        batches.append(services)
        if len(batches) == 4:
            await asyncio.Event().wait()

    setattr(trial.agent_environment, "wait_for_services", wait_for_services)

    result = await trial.run()

    assert batches == [seats[:16], seats[16:32], seats[32:48], seats[48:]]
    assert result.exception_info is not None
    assert result.exception_info.exception_type == "EnvironmentStartTimeoutError"
    assert "['s48', 's49'] were not ready" in result.exception_info.exception_message
    assert not PEAK["setup"]


@pytest.mark.parametrize(
    "scale, phase, peak",
    [
        # Twelve rounds of 0.02 s outlast the 0.15 s a seat has for its own setup.
        ({"max_concurrent_setup": 4}, "setup", 4),
        ({}, "play", 48),
        ({"max_concurrent_play": 6}, "play", 6),
        ({"max_concurrent_collect": 5}, "collect", 5),
    ],
)
async def test_each_phase_keeps_to_its_bound(tmp_path: Path, scale, phase, peak):
    paces = {"setup_sec": 0.02, "run_sec": 0.05}
    trial = await _trial(
        tmp_path, dict.fromkeys(SEATS, paces), seat_scale=scale, verifier=NO_VERIFIER
    )

    result = await trial.run()

    assert result.exception_info is None
    assert PEAK[phase] == peak
    assert _exit_codes(trial) == dict.fromkeys(SEATS, "0")


async def test_seats_start_staggered_with_a_jitter_that_repeats(tmp_path: Path):
    scale = {"startup_stagger_sec": 0.05, "startup_jitter_sec": 0.01}
    trial = await _trial(
        tmp_path, dict.fromkeys(SEATS[:5], {}), seat_scale=scale, verifier=NO_VERIFIER
    )

    for place, seat in enumerate(trial.seats):
        jitter = random.Random(f"{trial._id}:{seat.name}").uniform(0.0, 0.01)
        # Past a bound of three, a seat waits for a free slot, not the stagger.
        stagger = 0.05 * place if place < 3 else 0.0
        delay = trial._seat_startup_delay(seat, place, concurrency=3)
        assert delay == pytest.approx(stagger + jitter)

    await trial.run()

    assert STARTED["s00"] < STARTED["s01"] < STARTED["s02"]
    assert STARTED["s02"] - STARTED["s00"] >= 0.05


async def test_every_seat_has_an_exit_code_when_main_gets_the_seats(tmp_path: Path):
    cases = {  # seat: (how its agent ends, its exit code)
        "clean": ("", "0"),
        "exit": ("exit", "7"),
        "crash": ("crash", "1"),
        "own-code": ("own-code", "42"),
        "late": ("hold", "124"),
        "bystander": ("hold", "143"),
    }
    seats = {seat: {"fail": fail} for seat, (fail, _) in cases.items()}
    trial = await _trial(tmp_path, seats, timeout_sec=0.2, bystanders=("bystander",))
    uploaded: dict[str, str] = {}

    async def upload_dir(source_dir: Path, target_dir: str) -> None:
        if target_dir == "/logs/seats":
            uploaded.update(_exit_codes(trial))

    setattr(trial.agent_environment, "upload_dir", upload_dir)

    await trial.run()

    assert uploaded == {seat: code for seat, (_, code) in cases.items()}


async def test_recovered_outputs_have_exit_codes_for_seats_that_started(tmp_path: Path):
    trial = await _trial(tmp_path, {"done": {}, "busy": {"fail": "hold"}})
    done = trial.seats[0].result
    run = asyncio.create_task(trial.run())
    while done.agent_execution is None or done.agent_execution.finished_at is None:
        await asyncio.sleep(0.001)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert _exit_codes(trial) == {"done": "0", "busy": "143"}

    trial = await _trial(tmp_path / "again", {"ok": {}, "broken": {"fail": "setup"}})
    await trial.run()
    assert _exit_codes(trial) == {"broken": "1"}


def test_seat_scale_validates_and_stays_out_of_a_default_config_json():
    for name in SeatScaleConfig.model_fields:
        bad = -1 if name.startswith("startup") else 0
        with pytest.raises(ValidationError):
            SeatScaleConfig.model_validate({name: bad})
    assert SeatScaleConfig().max_concurrent_play is None

    config = TrialConfig(task=TaskConfig(path=Path("task")), trial_name="trial")
    assert "seat_scale" not in json.loads(config.model_dump_json())
    assert TrialConfig.model_validate_json(config.model_dump_json()) == config

    scale = SeatScaleConfig(max_concurrent_play=8)
    scaled = config.model_copy(update={"seat_scale": scale})
    assert scaled.model_dump(mode="json")["seat_scale"]["max_concurrent_play"] == 8
    assert TrialConfig.model_validate_json(scaled.model_dump_json()) == scaled
