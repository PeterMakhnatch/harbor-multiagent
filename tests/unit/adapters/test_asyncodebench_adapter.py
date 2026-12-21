from __future__ import annotations

import json
import re
import socket
import sys
import tomllib
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from harbor.models.task.config import TaskConfig
from harbor.models.trial.paths import TrialPaths
from harbor.verifier.verifier import Verifier

ADAPTER_DIR = Path(__file__).parents[3] / "adapters/asyncodebench"
sys.path.insert(0, str(ADAPTER_DIR / "src"))
from asyncodebench_adapter import adapter, cli  # noqa: E402

PROTOCOLS = (
    "single",
    "serial_specialists",
    "async_private",
    "caid_manager",
    "async_manager",
)
SEATS = {
    "single": ["agent1"],
    "serial_specialists": ["agent1", "agent2"],
    "async_private": ["agent1", "agent2"],
    "caid_manager": ["agent1", "agent2", "manager"],
    "async_manager": ["agent1", "agent2", "manager"],
}
WRITABLE_PATHS = {
    "agent1": "src/cachetools/keys.py",
    "agent2": "src/cachetools/func.py",
}
GUARD = "git -c core.hooksPath=/dev/null"
UNGUARDED_GIT = re.compile(r"(?<![\w./-])git\s+(?!-c core\.hooksPath=/dev/null)")
REAL_SOURCE = Path("/Users/petermakhnatch/Developer/AsynCodeBench")


@pytest.fixture(autouse=True, scope="module")
def no_network():
    def blocked(*args, **kwargs):
        raise AssertionError("network access is forbidden")

    with (
        patch.object(socket.socket, "connect", blocked),
        patch.object(socket, "create_connection", blocked),
        patch.object(socket, "getaddrinfo", blocked),
    ):
        yield


@pytest.fixture(scope="module")
def bundles(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("asyncodebench")
    release = adapter.load_release(adapter.FIXTURE_SOURCE)
    adapter.generate(release, out)
    return out


def bundle(root: Path, protocol: str) -> Path:
    return root / f"cachetools-{protocol.replace('_', '-')}"


def generate_args(out: Path, *options: str) -> list[str]:
    return ["generate", "--fixture-sample", *options, "--out", str(out)]


def compose(task_dir: Path) -> dict[str, Any]:
    return yaml.safe_load((task_dir / "environment/docker-compose.yaml").read_text())


def mounts(service: dict[str, Any]) -> dict[str, str]:
    result = {}
    for volume in service.get("volumes", []):
        name, target, *mode = volume.split(":")
        result[name] = target + (":ro" if mode == ["ro"] else "")
    return result


def expected_mounts(protocol: str) -> dict[str, dict[str, str]]:
    worktrees = [
        seat
        for seat in SEATS[protocol]
        if seat != "manager" or protocol == "async_manager"
    ]
    expected = {seat: {} for seat in ["main", *SEATS[protocol]]}
    for seat in worktrees:
        expected[seat][f"{seat}-repo"] = "/workspace/repo"
        expected["main"][f"{seat}-repo"] = f"/seats/{seat}:ro"
    if protocol not in {"single", "async_private"}:
        for seat in SEATS[protocol]:
            expected[seat]["shared"] = "/shared"
    if protocol == "serial_specialists":
        expected["agent2"]["agent1-repo"] = "/seats/agent1:ro"
    if protocol in {"caid_manager", "async_manager"}:
        for seat in ("agent1", "agent2"):
            expected["manager"][f"{seat}-repo"] = f"/seats/{seat}:ro"
    return expected


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_task_config_and_compose_seats(bundles: Path, protocol: str):
    task_dir = bundle(bundles, protocol)
    raw = tomllib.loads((task_dir / "task.toml").read_text())
    config = TaskConfig.model_validate_toml((task_dir / "task.toml").read_text())
    services = compose(task_dir)["services"]

    assert raw["schema_version"] == "1.4"
    assert config.schema_version == "1.4"
    assert raw["task"]["name"] == f"asyncodebench/{task_dir.name}"
    assert raw["metadata"]["protocol"] == protocol
    assert list(config.agents) == SEATS[protocol]
    assert set(config.agents) == set(services) - {"main"}
    assert "main" not in config.agents
    assert all(seat.under_test for seat in config.agents.values())
    assert {
        name: mounts(service) for name, service in services.items()
    } == expected_mounts(protocol)
    for seat in SEATS[protocol]:
        assert services[seat]["environment"] == {"SEAT": seat}


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_instructions_and_environment(bundles: Path, protocol: str):
    task_dir = bundle(bundles, protocol)
    assert (task_dir / "instruction.md").is_file()
    for seat in SEATS[protocol]:
        instruction = (task_dir / f"instructions/{seat}.md").read_text()
        assert protocol in instruction
        assert GUARD in instruction
        if seat in WRITABLE_PATHS:
            assert WRITABLE_PATHS[seat] in instruction

    ignore = task_dir / "environment/.dockerignore"
    assert ignore.read_text().splitlines() == [
        ".git",
        ".env",
        "*.pem",
        "*.key",
        "__pycache__",
        ".venv",
    ]
    for relative in ("environment/Dockerfile", "environment/seat/Dockerfile"):
        dockerfile = (task_dir / relative).read_text()
        assert re.search(
            r"^FROM(?:\s+--\S+)*\s+\S+@sha256:[0-9a-f]{64}(?:\s|$)",
            dockerfile,
            re.M,
        )


def test_git_guard_covers_every_generated_text_file(bundles: Path):
    for protocol in PROTOCOLS:
        task_dir = bundle(bundles, protocol)
        for path in task_dir.rglob("*"):
            if path.is_file():
                match = UNGUARDED_GIT.search(path.read_text())
                assert match is None, f"{path}: {match.group(0) if match else ''}"
        for relative in (
            "tests/test.sh",
            "solution/solve.sh",
            "environment/Dockerfile",
        ):
            assert GUARD in (task_dir / relative).read_text()


def test_verifier_outputs_and_harbor_parser(bundles: Path, tmp_path: Path):
    task_dir = bundle(bundles, "single")
    script = (task_dir / "tests/test.sh").read_text()
    assert "reward.txt" not in script
    for relative in ("solution/solve.sh", "tests/test.sh"):
        assert (task_dir / relative).stat().st_mode & 0o111

    reward_line = next(
        line
        for line in script.splitlines()
        if "printf" in line and "reward.json" in line
    )
    match = re.search(r"printf '([^']+)'", reward_line)
    assert match is not None
    reward_format = match.group(1)
    assert reward_format.count("%d") == 3
    assert "%s" not in reward_format
    reward_text = reward_format.replace("%d", "0").replace("\\n", "\n")
    rewards = json.loads(reward_text)
    assert set(rewards) == {"reward", "evaluator_exit_code", "merge_conflicts"}
    assert all(type(value) is int for value in rewards.values())

    details = json.loads((task_dir / "tests/details.json").read_text())
    metadata = tomllib.loads((task_dir / "task.toml").read_text())["metadata"]
    evaluator_log = details.pop("evaluator_log")
    assert isinstance(evaluator_log, str)
    assert details == {
        "task_id": "asyncodebench:cachetools",
        "protocol": "single",
        "scenario_id": metadata["scenario_id"],
    }
    copy_command = 'cp "$(dirname "$0")/details.json" /logs/verifier/details.json'
    assert copy_command in script

    trial_paths = TrialPaths(tmp_path)
    trial_paths.verifier_dir.mkdir()
    trial_paths.reward_json_path.write_text(reward_text)
    verifier = object.__new__(Verifier)
    verifier.trial_paths = trial_paths
    assert verifier._parse_reward_json() == rewards


def test_cli_inspect(capsys: pytest.CaptureFixture[str]):
    assert cli.main(["inspect", "--fixture-sample", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["task_count"] == 1
    assert payload["scenario_count"] == 5
    assert payload["protocols"] == list(PROTOCOLS)
    assert payload["tasks"][0]["seats"] == SEATS
    assert "@sha256:" in payload["tasks"][0]["image"]


def test_cli_generate_overwrite_and_filters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    out = tmp_path / "all"
    assert cli.main(generate_args(out)) == 0
    assert {path.name for path in out.iterdir()} == {
        f"cachetools-{protocol.replace('_', '-')}" for protocol in PROTOCOLS
    }
    assert cli.main(generate_args(out)) == 1
    assert capsys.readouterr().err.startswith("error:")
    assert cli.main([*generate_args(out), "--overwrite"]) == 0

    filtered = tmp_path / "filtered"
    args = generate_args(filtered, "--protocol", "async_private")
    assert cli.main(args) == 0
    assert {path.name for path in filtered.iterdir()} == {"cachetools-async-private"}
    for task_id in ("cachetools", "asyncodebench:cachetools"):
        selected = tmp_path / task_id.replace(":", "-")
        args = generate_args(selected, "--task-id", task_id, "--protocol", "single")
        assert cli.main(args) == 0
        assert {path.name for path in selected.iterdir()} == {"cachetools-single"}


def test_cli_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as exc_info:
        cli.main(generate_args(tmp_path / "invalid", "--protocol", "unknown"))
    assert exc_info.value.code == 2
    capsys.readouterr()
    assert cli.main(["inspect", "--source", str(tmp_path / "missing")]) == 1
    assert capsys.readouterr().err.startswith("error:")
    args = generate_args(tmp_path / "unknown", "--task-id", "unknown")
    assert cli.main(args) == 1
    assert capsys.readouterr().err.startswith("error:")


@pytest.mark.skipif(not REAL_SOURCE.is_dir(), reason="AsynCodeBench checkout is absent")
def test_real_release_generates_all_scenarios(tmp_path: Path):
    release = adapter.load_release(REAL_SOURCE)
    assert release.release_version == "0.4.2"
    assert len(release.tasks) == 19
    assert release.scenario_count == 95
    paths = adapter.generate(release, tmp_path)
    assert len(paths) == 95
    for task_dir in paths:
        config = TaskConfig.model_validate_toml((task_dir / "task.toml").read_text())
        services = compose(task_dir)["services"]
        assert set(config.agents) == set(services) - {"main"}
        instructions = {path.stem for path in (task_dir / "instructions").glob("*.md")}
        assert instructions == set(config.agents)
