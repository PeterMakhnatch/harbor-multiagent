import json
import math
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import chain
from pathlib import Path, PureWindowsPath
from typing import Any

from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.systems.models import (
    ServiceAccess,
    ServiceSnapshotRecord,
    SystemInfo,
    SystemResult,
)
from harbor.systems.services import BaseService
from harbor.utils.path_safety import validate_output_path


class AgentSystem(ABC):
    @staticmethod
    @abstractmethod
    def name() -> str: ...

    @staticmethod
    def version() -> str | None:
        return None

    async def start(
        self, environment: BaseEnvironment, services: Mapping[str, ServiceAccess]
    ) -> None: ...

    async def setup(self, environment: BaseEnvironment) -> None: ...

    @abstractmethod
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> SystemResult | None: ...

    async def save(self, output_dir: Path) -> None: ...

    async def snapshot(self, output_dir: Path) -> None: ...

    async def stop(self) -> None: ...

    def info(self) -> SystemInfo:
        return SystemInfo(name=self.name(), version=self.version())

    def secrets(self) -> Mapping[str, str]:
        return {}


def validate_safe_segment(segment: str, *, label: str) -> str:
    if (
        segment in {"", ".", ".."}
        or PureWindowsPath(segment).drive
        or any(char in segment for char in "/\\\0")
    ):
        raise ValueError(f"Invalid {label} path segment: {segment!r}")
    return segment


def write_step_grade(
    trial_dir: Path,
    step: str,
    worker: str,
    reward: float,
    *,
    extra: Mapping[str, Any] | None = None,
) -> Path:
    if isinstance(reward, bool) or not math.isfinite(reward):
        raise ValueError("Grade reward must be a finite number")
    if extra is not None and "reward" in extra:
        raise ValueError("Grade extra must not override reward")
    step = validate_safe_segment(step, label="step")
    worker = validate_safe_segment(worker, label="worker")
    path = trial_dir / "system" / "grading" / step / worker / "reward.json"
    validate_output_path(path, trial_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"reward": float(reward), **(extra or {})}
    encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n"
    path.write_text(encoded, encoding="utf-8")
    return path


@dataclass
class SystemLifecycleRunner:
    system: AgentSystem
    services: Sequence[BaseService] = ()

    async def execute(
        self,
        *,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
        trial_dir: Path,
    ) -> tuple[SystemResult | None, list[ServiceSnapshotRecord]]:
        started: dict[str, BaseService] = {}
        body_error: BaseException | None = None
        try:
            for service in self.services:
                name = validate_safe_segment(service.name(), label="service")
                if name in started:
                    raise ValueError(f"Duplicate service name: {name!r}")
                await service.prepare()
                started[name] = service
            access_map = {
                name: await service.prepare_sandbox(environment)
                for name, service in started.items()
            }
            await self.system.start(environment, access_map)
            await self.system.setup(environment)
            result = await self.system.run(instruction, environment, context)
            await self.system.save(trial_dir)
            snapshots = []
            for name, service in started.items():
                dest = trial_dir / "system" / name
                validate_output_path(dest, trial_dir)
                snapshots.append(await service.snapshot(dest))
            return result, snapshots
        except BaseException as exc:
            body_error = exc
            raise
        finally:
            primary = body_error
            for participant in chain((self.system,), reversed(started.values())):
                try:
                    await participant.stop()
                except BaseException as error:
                    if primary is None:
                        primary = error
                    else:
                        primary.add_note(
                            f"{type(participant).__name__}.stop: {error!r}"
                        )
            if body_error is None and primary is not None:
                raise primary
