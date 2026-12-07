from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.systems import (
    AgentRecord,
    AgentSystem,
    BaseService,
    ServiceAccess,
    ServiceSnapshotRecord,
    SingleAgentSystem,
    SystemConfig,
    SystemLifecycleRunner,
    SystemRegistry,
    SystemResult,
    create_agent_system,
    import_object,
    redact_secrets,
    write_multi_agent_root_trajectory,
    write_service_jsonl,
    write_step_grade,
)

pytestmark = pytest.mark.unit


class _RecordingService(BaseService):
    def __init__(
        self,
        service_name: str,
        events: list[str],
        *,
        prepare_error: Exception | None = None,
        stop_error: Exception | None = None,
    ) -> None:
        self._service_name = service_name
        self._events = events
        self._prepare_error = prepare_error
        self._stop_error = stop_error
        self.snapshot_dest: Path | None = None

    def name(self) -> str:
        return self._service_name

    async def prepare(self) -> None:
        self._events.append(f"{self._service_name}.prepare")
        if self._prepare_error is not None:
            raise self._prepare_error

    async def prepare_sandbox(self, environment: BaseEnvironment) -> ServiceAccess:
        self._events.append(f"{self._service_name}.prepare_sandbox")
        return ServiceAccess(
            service=self._service_name,
            env={"SERVICE_NAME": self._service_name},
        )

    async def snapshot(self, dest: Path) -> ServiceSnapshotRecord:
        self._events.append(f"{self._service_name}.snapshot")
        self.snapshot_dest = dest
        return ServiceSnapshotRecord(service=self._service_name)

    async def stop(self) -> None:
        self._events.append(f"{self._service_name}.stop")
        if self._stop_error is not None:
            raise self._stop_error


class _RecordingSystem(AgentSystem):
    def __init__(
        self,
        events: list[str],
        *,
        failure_phase: str | None = None,
        body_error: Exception | None = None,
        stop_error: Exception | None = None,
    ) -> None:
        self._events = events
        self._failure_phase = failure_phase
        self._body_error = body_error
        self._stop_error = stop_error
        self.result = SystemResult(metadata={"completed": True})
        self.access: Mapping[str, ServiceAccess] | None = None

    @staticmethod
    def name() -> str:
        return "recording"

    async def start(
        self,
        environment: BaseEnvironment,
        services: Mapping[str, ServiceAccess],
    ) -> None:
        self._events.append("system.start")
        self.access = services

    async def setup(self, environment: BaseEnvironment) -> None:
        self._events.append("system.setup")
        if self._failure_phase == "setup":
            assert self._body_error is not None
            raise self._body_error

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> SystemResult:
        self._events.append("system.run")
        if self._failure_phase == "run":
            assert self._body_error is not None
            raise self._body_error
        return self.result

    async def save(self, output_dir: Path) -> None:
        self._events.append("system.save")

    async def stop(self) -> None:
        self._events.append("system.stop")
        if self._stop_error is not None:
            raise self._stop_error


class _DefaultService(BaseService):
    def name(self) -> str:
        return "defaults"


class _FakeAgent(BaseAgent):
    def __init__(self, logs_dir: Path) -> None:
        super().__init__(logs_dir=logs_dir)
        self.calls: list[tuple[Any, ...]] = []

    @staticmethod
    def name() -> str:
        return "fake-agent"

    def version(self) -> str:
        return "1.2.3"

    async def setup(self, environment: BaseEnvironment) -> None:
        self.calls.append(("setup", environment))

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        self.calls.append(("run", instruction, environment, context))
        context.n_input_tokens = 7


class _CustomSystem(AgentSystem):
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs

    @staticmethod
    def name() -> str:
        return "custom"

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        return None


@pytest.fixture
def fake_agent(tmp_path: Path) -> _FakeAgent:
    return _FakeAgent(tmp_path / "agent-logs")


async def _execute_lifecycle(
    system: AgentSystem, services: list[BaseService], trial_dir: Path
) -> tuple[SystemResult | None, list[ServiceSnapshotRecord]]:
    return await SystemLifecycleRunner(system, services).execute(
        instruction="solve",
        environment=MagicMock(spec=BaseEnvironment),
        context=AgentContext(),
        trial_dir=trial_dir,
    )


async def test_lifecycle_executes_in_rfc_order(tmp_path: Path) -> None:
    events: list[str] = []
    system = _RecordingSystem(events)
    first = _RecordingService("first", events)
    second = _RecordingService("second", events)

    result, snapshots = await _execute_lifecycle(system, [first, second], tmp_path)

    assert events == [
        "first.prepare",
        "second.prepare",
        "first.prepare_sandbox",
        "second.prepare_sandbox",
        "system.start",
        "system.setup",
        "system.run",
        "system.save",
        "first.snapshot",
        "second.snapshot",
        "system.stop",
        "second.stop",
        "first.stop",
    ]
    assert result is system.result
    assert [record.service for record in snapshots] == ["first", "second"]
    assert system.access is not None
    assert set(system.access) == {"first", "second"}
    assert system.access["second"].env == {"SERVICE_NAME": "second"}
    assert first.snapshot_dest == tmp_path / "system" / "first"
    assert second.snapshot_dest == tmp_path / "system" / "second"


@pytest.mark.parametrize("failure_phase", ["setup", "run"])
async def test_body_error_survives_all_teardown_failures(
    tmp_path: Path, failure_phase: str
) -> None:
    events: list[str] = []
    body_error = RuntimeError("body failed")
    system = _RecordingSystem(
        events,
        failure_phase=failure_phase,
        body_error=body_error,
        stop_error=RuntimeError("system stop failed"),
    )
    services = [
        _RecordingService(
            "first", events, stop_error=RuntimeError("first stop failed")
        ),
        _RecordingService(
            "second", events, stop_error=RuntimeError("second stop failed")
        ),
    ]

    with pytest.raises(RuntimeError) as caught:
        await _execute_lifecycle(system, services, tmp_path)

    assert caught.value is body_error
    expected = [
        "first.prepare",
        "second.prepare",
        "first.prepare_sandbox",
        "second.prepare_sandbox",
        "system.start",
        "system.setup",
    ]
    if failure_phase == "run":
        expected.append("system.run")
    assert events == expected + ["system.stop", "second.stop", "first.stop"]


async def test_partial_prepare_failure_stops_only_prepared_services(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    prepare_error = RuntimeError("prepare failed")
    system = _RecordingSystem(events)
    services = [
        _RecordingService("first", events),
        _RecordingService("second", events, prepare_error=prepare_error),
        _RecordingService("third", events),
    ]

    with pytest.raises(RuntimeError) as caught:
        await _execute_lifecycle(system, services, tmp_path)

    assert caught.value is prepare_error
    assert events == [
        "first.prepare",
        "second.prepare",
        "system.stop",
        "first.stop",
    ]


async def test_teardown_failure_after_success_is_not_discarded(tmp_path: Path) -> None:
    events: list[str] = []
    stop_error = RuntimeError("stop failed")
    system = _RecordingSystem(events, stop_error=stop_error)
    service = _RecordingService("service", events)

    with pytest.raises(RuntimeError) as caught:
        await _execute_lifecycle(system, [service], tmp_path)

    assert caught.value is stop_error
    assert events[-3:] == ["service.snapshot", "system.stop", "service.stop"]
    assert events[:2] == ["service.prepare", "service.prepare_sandbox"]


async def test_service_defaults_prepare_agent_and_snapshot(tmp_path: Path) -> None:
    service = _DefaultService()
    environment = MagicMock(spec=BaseEnvironment)

    await service.prepare()
    sandbox_access = await service.prepare_sandbox(environment)
    agent_access = await service.prepare_agent("worker-1", role="coder")
    snapshot = await service.snapshot(tmp_path / "snapshot")
    await service.stop()

    assert sandbox_access.service == "defaults"
    assert agent_access.service == "defaults"
    assert snapshot == ServiceSnapshotRecord(service="defaults")
    assert (tmp_path / "snapshot").is_dir()


async def test_single_agent_system_delegates_and_returns_context(
    fake_agent: _FakeAgent,
) -> None:
    system = SingleAgentSystem(fake_agent)
    environment = MagicMock(spec=BaseEnvironment)
    context = AgentContext()

    await system.setup(environment)
    result = await system.run("solve", environment, context)

    assert system.name() == "single"
    assert system.info().name == "fake-agent"
    assert system.info().version == "1.2.3"
    assert fake_agent.calls == [
        ("setup", environment),
        ("run", "solve", environment, context),
    ]
    assert context.n_input_tokens == 7
    assert set(result.agents) == {"main"}
    record = result.agents["main"]
    assert record.name == "main"
    assert record.trajectory_path == "agent/trajectory.json"
    assert record.agent_result is context


def test_redact_secrets_recurses_into_string_keys_and_nested_values() -> None:
    value = {
        "credential=abc123": [
            {"value": "abc123", "count": 4},
            ("abc123", None, True, 1.5),
        ],
        7: "abc",
    }

    redacted = redact_secrets(value, {"short": "abc", "long": "abc123"})

    assert redacted == {
        "credential=[REDACTED:long]": [
            {"value": "[REDACTED:long]", "count": 4},
            ("[REDACTED:long]", None, True, 1.5),
        ],
        7: "[REDACTED:short]",
    }


def test_longer_secret_wins_even_when_the_shorter_one_starts_first() -> None:
    redacted = redact_secrets("pqrst/pqr/qrst", {"short": "pqr", "long": "qrst"})

    assert redacted == "p[REDACTED:long]/[REDACTED:short]/[REDACTED:long]"


def test_redact_secrets_ignores_empty_secret() -> None:
    value = {"": "ordinary", "nested": ["", 0, False, None]}

    assert redact_secrets(value, {"empty": ""}) == value


@pytest.mark.parametrize("secrets", [{"": "s3cr3t"}, {"token-s3cr3t": "s3cr3t"}])
def test_redact_secrets_anonymizes_unsafe_labels(secrets: dict[str, str]) -> None:
    assert redact_secrets("s3cr3t", secrets) == "[REDACTED]"


def test_service_jsonl_writes_exact_utf8_bytes_hash_and_size(tmp_path: Path) -> None:
    rows = [
        {"sëcret": "sëcret", "text": "héllo 👋"},
        {"ok": True, "count": 2},
    ]
    expected = (
        '{"[REDACTED:api]":"[REDACTED:api]","text":"héllo 👋"}\n{"ok":true,"count":2}\n'
    ).encode("utf-8")

    output, digest, byte_count = write_service_jsonl(
        tmp_path, "events.jsonl", rows, secrets={"api": "sëcret"}
    )

    payload = output.read_bytes()
    assert output == tmp_path / "events.jsonl"
    assert payload == expected
    assert "sëcret".encode("utf-8") not in payload
    assert digest == f"sha256:{hashlib.sha256(expected).hexdigest()}"
    assert byte_count == len(expected)


@pytest.mark.parametrize(
    "filename",
    [
        "",
        "..",
        "../escape.jsonl",
        "/tmp/escape.jsonl",
        "nested/events.jsonl",
        r"nested\events.jsonl",
        "events.txt",
        "events.jsonl.tmp",
    ],
)
def test_service_jsonl_rejects_unsafe_or_non_jsonl_filenames(
    tmp_path: Path, filename: str
) -> None:
    with pytest.raises(ValueError):
        write_service_jsonl(tmp_path, filename, [])


def test_service_jsonl_nan_preserves_existing_output(tmp_path: Path) -> None:
    output = tmp_path / "events.jsonl"
    previous = b'{"previous":true}\n'
    output.write_bytes(previous)

    with pytest.raises(ValueError):
        write_service_jsonl(tmp_path, "events.jsonl", [{"value": float("nan")}])

    assert output.read_bytes() == previous


def test_write_step_grade_writes_float_reward_and_extra(tmp_path: Path) -> None:
    output = write_step_grade(
        tmp_path,
        "step-1",
        "worker-2",
        1,
        extra={"source": "verifier", "passed": True},
    )

    assert output == (
        tmp_path / "system" / "grading" / "step-1" / "worker-2" / "reward.json"
    )
    assert json.loads(output.read_text(encoding="utf-8")) == {
        "reward": 1.0,
        "source": "verifier",
        "passed": True,
    }


def test_write_step_grade_rejects_extra_reward(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        write_step_grade(tmp_path, "step-1", "worker-2", 0.75, extra={"reward": 0.0})

    assert not (
        tmp_path / "system" / "grading" / "step-1" / "worker-2" / "reward.json"
    ).exists()


@pytest.mark.parametrize("reward", [float("nan"), float("inf"), float("-inf"), True])
def test_write_step_grade_rejects_non_finite_or_boolean_rewards(
    tmp_path: Path, reward: float
) -> None:
    with pytest.raises((TypeError, ValueError)):
        write_step_grade(tmp_path, "step", "worker", reward)


@pytest.mark.parametrize(
    "segment",
    ["", ".", "..", "../escape", "a/b", r"a\b", "bad\0segment", "C:worker"],
)
@pytest.mark.parametrize("location", ["step", "worker"])
def test_write_step_grade_rejects_unsafe_path_segments(
    tmp_path: Path, segment: str, location: str
) -> None:
    step = segment if location == "step" else "step"
    worker = segment if location == "worker" else "worker"

    with pytest.raises(ValueError):
        write_step_grade(tmp_path, step, worker, 1.0)


def test_write_step_grade_rejects_symlink_escape(tmp_path: Path) -> None:
    trial_dir = tmp_path / "trial"
    outside = tmp_path / "outside"
    trial_dir.mkdir()
    outside.mkdir()
    try:
        (trial_dir / "system").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symbolic links are unavailable")

    with pytest.raises(ValueError):
        write_step_grade(trial_dir, "step", "worker", 1.0)

    assert not (outside / "grading" / "step" / "worker" / "reward.json").exists()


def test_root_trajectory_preserves_paths_and_sorts_by_record_key(
    tmp_path: Path,
) -> None:
    records = {
        "z-key": AgentRecord(
            name="alice", trajectory_path="custom/alice-trajectory.json"
        ),
        "a-key": AgentRecord(
            name="zoe", trajectory_path="agent/zoe/trajectory.json", role="coder"
        ),
    }

    output = write_multi_agent_root_trajectory(tmp_path, records)

    assert output == tmp_path / "agent" / "trajectory.json"
    assert json.loads(output.read_text(encoding="utf-8")) == {
        "subagent_trajectory_ref": [
            {"trajectory_path": "agent/zoe/trajectory.json", "agent": "zoe"},
            {
                "trajectory_path": "custom/alice-trajectory.json",
                "agent": "alice",
            },
        ]
    }


def test_factory_creates_default_single_system(fake_agent: _FakeAgent) -> None:
    system = create_agent_system(SystemConfig(), single_agent=fake_agent)

    assert isinstance(system, SingleAgentSystem)
    assert system.info().name == "fake-agent"


def test_registry_loads_custom_system_with_call_kwargs_precedence() -> None:
    config = SystemConfig(
        name="custom",
        import_path=f"{__name__}:_CustomSystem",
        kwargs={"shared": "config", "config_only": 1},
    )

    system = SystemRegistry.create(config, shared="call", call_only=2)

    assert isinstance(system, _CustomSystem)
    assert system.kwargs == {
        "shared": "call",
        "config_only": 1,
        "call_only": 2,
    }


@pytest.mark.parametrize("import_path", ["builtins:int", "builtins:len"])
def test_registry_rejects_non_agent_system_targets(import_path: str) -> None:
    with pytest.raises(TypeError):
        SystemRegistry.create(SystemConfig(name="invalid", import_path=import_path))


@pytest.mark.parametrize(
    "import_path",
    [
        "",
        "module",
        "module:",
        ":Class",
        "module:Class:Extra",
        "module.Class",
        "1module:Class",
        "module-name:Class",
        "module:Class()",
        "module..sub:Class",
    ],
)
def test_import_object_rejects_invalid_import_paths(import_path: str) -> None:
    with pytest.raises(ValueError):
        import_object(import_path)
