from __future__ import annotations

import importlib
import logging
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from harbor.models.task.config import TaskConfig
from harbor.models.task.task import Task

ADAPTER_SRC = Path(__file__).parents[3] / "adapters/cooperbench/src"
sys.path.insert(0, str(ADAPTER_SRC))

import cooperbench.adapter as cooperbench_adapter  # noqa: E402
from cooperbench.adapter import (  # noqa: E402
    CooperBenchAdapter,
    CooperBenchFeature,
    CooperBenchPair,
)

TEMPLATE_DIR = ADAPTER_SRC / "cooperbench/task-template"
NO_HOOKS = "-c core.hooksPath=/dev/null"
BARE_GIT = re.compile(r"\bgit (?!-c core\.hooksPath=/dev/null )[a-z]")
BOTH = {"agent1", "agent2"}
PROTOCOL_SEATS = [("talk", BOTH), ("silent", BOTH), ("solo", {"agent1"})]


def _feature(feature_id: str) -> CooperBenchFeature:
    return CooperBenchFeature(
        instance_id=f"pallets__jinja-1621-{feature_id}",
        repo="pallets/jinja",
        base_commit="abc123",
        problem_statement=f"Implement synthetic feature {feature_id}.",
        patch="",
        test_patch=f"diff --git a/tests/test_f{feature_id}.py b/tests/test_f{feature_id}.py\n",
        version="1",
        environment_setup_commit="abc123",
        hints_text=None,
        cooperbench_task_id="1621",
        cooperbench_feature_id=feature_id,
    )


@pytest.fixture
def pair(monkeypatch: pytest.MonkeyPatch) -> CooperBenchPair:
    monkeypatch.setattr(
        cooperbench_adapter,
        "_fetch_combined_patch",
        lambda repo, task_id: "diff --git a/src/x.py b/src/x.py\n",
    )
    return CooperBenchPair(
        repo="pallets/jinja",
        task_id="1621",
        base_commit="abc123",
        feature_a=_feature("1"),
        feature_b=_feature("6"),
    )


def _native(tmp_path: Path, pair: CooperBenchPair, protocol: str) -> Path:
    adapter = CooperBenchAdapter(
        output_dir=tmp_path,
        mode="native-seats",
        protocol=protocol,
        agent_timeout_sec=900.0,
    )
    return adapter.generate_task(pair)


@pytest.mark.parametrize(("protocol", "seats"), PROTOCOL_SEATS)
def test_native_seats_task_loads_as_harbor_seat_task(
    tmp_path: Path, pair: CooperBenchPair, protocol: str, seats: set[str]
) -> None:
    task_dir = _native(tmp_path, pair, protocol)

    config = TaskConfig.model_validate_toml((task_dir / "task.toml").read_text())
    assert config.schema_version == "1.4"
    assert set(config.agents) == seats
    assert config.task is not None
    assert config.task.name == "cooperbench/cooperbench__1621"
    assert config.metadata["protocol"] == protocol
    assert config.metadata["features"] == ["1", "6"]
    assert config.agent.timeout_sec == 900.0
    assert config.verifier.timeout_sec == 1800.0
    assert config.environment.cpus == 2

    assert set(Task(task_dir).config.agents) == seats
    assert (task_dir / "instruction.md").is_file()
    assert {p.stem for p in (task_dir / "instructions").glob("*.md")} == seats
    compose = yaml.safe_load((task_dir / "environment/docker-compose.yaml").read_text())
    assert set(compose["services"]) == seats | {"main"}
    for seat in seats:
        shared = f"{seat}_out:/shared/{seat}"
        assert shared in compose["services"]["main"]["volumes"]
        assert shared in compose["services"][seat]["volumes"]
        assert compose["services"][seat]["environment"] == {"AGENT_ID": seat}


@pytest.mark.parametrize(("protocol", "seats"), PROTOCOL_SEATS)
def test_instructions_carry_feature_protocol_and_handoff(
    tmp_path: Path, pair: CooperBenchPair, protocol: str, seats: set[str]
) -> None:
    instructions = _native(tmp_path, pair, protocol) / "instructions"
    agent1 = (instructions / "agent1.md").read_text()

    assert "Implement synthetic feature 1." in agent1
    assert ("Implement synthetic feature 6." in agent1) == (protocol == "solo")
    assert ("send_message agent2" in agent1) == (protocol == "talk")
    assert ("no message channel" in agent1) == (protocol != "talk")
    if protocol != "solo":
        agent2 = (instructions / "agent2.md").read_text()
        assert "Implement synthetic feature 6." in agent2
        assert "Implement synthetic feature 1." not in agent2
    for seat in seats:
        text = (instructions / f"{seat}.md").read_text()
        assert NO_HOOKS in text
        assert f"/shared/{seat}/agent.patch" in text


@pytest.mark.parametrize(("protocol", "seats"), PROTOCOL_SEATS)
def test_environment_is_strict_and_harness_free(
    tmp_path: Path, pair: CooperBenchPair, protocol: str, seats: set[str]
) -> None:
    environment = _native(tmp_path, pair, protocol) / "environment"

    ignored = set((environment / ".dockerignore").read_text().splitlines())
    assert {".git", ".env", "*.pem", "*.key", "__pycache__", ".venv"} <= ignored

    compose_text = (environment / "docker-compose.yaml").read_text()
    built = (
        compose_text
        + (environment / "Dockerfile").read_text()
        + (environment / "seat/Dockerfile").read_text()
    )
    for baked in ("API_KEY", "mini-swe-agent", "openhands"):
        assert baked not in built

    services = yaml.safe_load(compose_text)["services"]
    talk = protocol == "talk"
    assert ("redis" in built) == talk
    assert (environment / "seat/send_message").exists() == talk
    assert (environment / "seat/check_messages").exists() == talk
    if talk:
        assert services["main"]["command"][0] == "redis-server"
        assert services["main"]["networks"]["default"]["aliases"] == ["redis"]
        for seat in seats:
            assert services[seat]["depends_on"]["main"] == {
                "condition": "service_healthy"
            }


@pytest.mark.parametrize(("protocol", "seats"), PROTOCOL_SEATS)
def test_emitted_git_commands_disable_hooks(
    tmp_path: Path, pair: CooperBenchPair, protocol: str, seats: set[str]
) -> None:
    task_dir = _native(tmp_path, pair, protocol)
    scripts = [
        task_dir / "tests/test.sh",
        task_dir / "solution/solve.sh",
        task_dir / "environment/seat/seat_patch_sync",
    ]
    emitted = [
        *scripts,
        *task_dir.rglob("Dockerfile"),
        *task_dir.rglob("*.md"),
        *(task_dir / "environment/seat").glob("*_message*"),
    ]
    for path in emitted:
        commands = [
            line
            for line in path.read_text().splitlines()
            if not line.lstrip().startswith("#")
        ]
        assert not [line for line in commands if BARE_GIT.search(line)], path
    for script in scripts:
        assert NO_HOOKS in script.read_text()
        if bash := shutil.which("bash"):
            subprocess.run([bash, "-n", str(script)], check=True)


def test_verifier_and_oracle_agree_on_the_seat_handoff(
    tmp_path: Path, pair: CooperBenchPair
) -> None:
    task_dir = _native(tmp_path / "talk", pair, "talk")
    test_sh = (task_dir / "tests/test.sh").read_text()
    solve_sh = (task_dir / "solution/solve.sh").read_text()
    sync = (task_dir / "environment/seat/seat_patch_sync").read_text()

    assert "for seat in agent1 agent2; do" in test_sh
    assert 'touch "/shared/$seat/collect.request"' in test_sh
    assert '"$OUT/collect.request"' in sync and '"$OUT/agent.done"' in sync
    assert 'cp "/shared/$seat/combined.patch" /patches/combined.patch' in test_sh
    assert '"/shared/${AGENT_ID}"/combined.patch' in solve_sh
    assert "/patches" not in solve_sh
    assert "trap _numeric_rewards EXIT" in test_sh

    solo_test_sh = (
        _native(tmp_path / "solo", pair, "solo") / "tests/test.sh"
    ).read_text()
    assert "for seat in agent1; do" in solo_test_sh
    assert ": > /shared/agent2/agent.patch" in solo_test_sh


def test_sidecar_mode_stays_the_default_bundle(
    tmp_path: Path, pair: CooperBenchPair
) -> None:
    adapter = CooperBenchAdapter(output_dir=tmp_path)
    task_dir = adapter.generate_task(pair)

    assert (adapter.mode, adapter.protocol) == ("sidecar", "talk")
    task_toml = (task_dir / "task.toml").read_text()
    assert 'schema_version = "1.0"' in task_toml
    assert not TaskConfig.model_validate_toml(task_toml).agents
    for native_only in (
        "instructions",
        "environment/.dockerignore",
        "environment/seat",
    ):
        assert not (task_dir / native_only).exists()
    for copied in (
        "environment/docker-compose.yaml",
        "tests/test.sh",
        "solution/solve.sh",
    ):
        assert (task_dir / copied).read_bytes() == (TEMPLATE_DIR / copied).read_bytes()
    for seat, feature in (("agent1", "1"), ("agent2", "6")):
        sidecar = task_dir / "environment" / seat
        assert (sidecar / "entrypoint.sh").is_file()
        assert "mini-swe-agent" in (sidecar / "Dockerfile").read_text()
        assert (
            sidecar / "instruction.md"
        ).read_text() == f"Implement synthetic feature {feature}."


@pytest.mark.parametrize(
    ("mode", "protocol"),
    [("seats", "talk"), ("native-seats", "shout"), ("sidecar", "silent")],
)
def test_rejects_unknown_or_inconsistent_mode_and_protocol(
    tmp_path: Path, mode: str, protocol: str
) -> None:
    with pytest.raises(ValueError):
        CooperBenchAdapter(output_dir=tmp_path, mode=mode, protocol=protocol)


def test_cli_mode_and_protocol_reach_generation(
    tmp_path: Path, pair: CooperBenchPair, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logging, "basicConfig", lambda **_: None)
    cli = importlib.import_module("cooperbench.main")
    monkeypatch.setattr(
        cooperbench_adapter.CooperBenchLoader,
        "load",
        lambda self, **_: [pair.feature_a, pair.feature_b],
    )
    argv = ["cooperbench", "--output-dir", str(tmp_path)]

    monkeypatch.setattr(
        sys, "argv", [*argv, "--mode", "native-seats", "--protocol", "silent"]
    )
    cli.main()
    config = TaskConfig.model_validate_toml(
        (tmp_path / pair.pair_id / "task.toml").read_text()
    )
    assert set(config.agents) == BOTH
    assert config.metadata["protocol"] == "silent"

    monkeypatch.setattr(sys, "argv", [*argv, "--protocol", "silent"])
    with pytest.raises(SystemExit):
        cli.main()
