import json
import os
import signal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from harbor.cli.main import app
from harbor.exec import ExecPhaseResult, ExecResult
from harbor.models.exec import ExecConfig
from harbor.models.job.result import JobResult

pytestmark = pytest.mark.unit
runner = CliRunner()
MAX_FILE_BYTES = 4 * 1024 * 1024


@pytest.mark.parametrize("codepoint", [*range(32), 127])
def test_exec_rejects_every_ascii_control_character(codepoint: int) -> None:
    result = runner.invoke(
        app,
        [
            "exec",
            "--instruction",
            "Do it.",
            "--job-name",
            f"a{chr(codepoint)}b",
            "--print-config",
        ],
    )

    assert result.exit_code == 1
    assert "control characters" in result.output.lower()
    assert "\x00" not in result.output


@pytest.mark.parametrize("control", ["\x00", "\x7f"], ids=["nul", "del"])
@pytest.mark.parametrize(
    ("flag", "value", "first_value"),
    [
        ("--config", "exec.json", None),
        ("--path", "input.txt", "first.txt"),
        ("--instruction", "Do it.", None),
        ("--instruction-path", "prompt.md", None),
        ("--task-template", "template", None),
        ("--image", "ubuntu:latest", None),
        ("--workdir", "/workspace", None),
        ("--artifact", "/app/output.txt", "/app/first.txt"),
        ("--reward-artifact", "/app/reward.json", None),
        ("--tasks-dir", "tasks", None),
        ("--env", "docker", None),
        ("--jobs-dir", "jobs", None),
        ("--agent", "claude-code", None),
        ("--model", "model", "first-model"),
        ("--agent-kwarg", "foo=value", "bar=1"),
        ("--agent-env", "FOO=value", "BAR=1"),
        ("--reduce-instruction", "Summarize it.", None),
        ("--reduce-instruction-path", "reduce.md", None),
        ("--reduce-task-template", "reduce-template", None),
        ("--reduce-image", "ubuntu:latest", None),
        ("--reduce-workdir", "/workspace", None),
        ("--reduce-artifact", "/app/result.txt", "/app/first.txt"),
        ("--reduce-reward-artifact", "/app/reward.json", None),
        ("--reduce-agent", "claude-code", None),
        ("--reduce-model", "model", "first-model"),
        ("--reduce-agent-kwarg", "foo=value", "bar=1"),
        ("--reduce-agent-env", "FOO=value", "BAR=1"),
        ("--reduce-job-name", "reduce", None),
        ("--plugin", "pkg.b:PluginB", "pkg.a:PluginA"),
        ("--plugin-kwarg", "foo=value", "bar=1"),
    ],
)
def test_exec_rejects_controls_in_cli_parameters(
    flag: str, value: str, first_value: str | None, control: str
) -> None:
    args = ["exec", "--print-config"]
    if flag != "--config":
        if flag not in {"--instruction", "--instruction-path"}:
            args += ["--instruction", "Do it."]
        if flag != "--agent":
            args += ["--agent", "claude-code"]
        if flag.startswith("--reduce-") and flag not in {
            "--reduce-instruction",
            "--reduce-instruction-path",
        }:
            args += ["--reduce-instruction", "Summarize it."]
        if flag == "--plugin-kwarg":
            args += ["--plugin", "pkg.a:PluginA"]
    if first_value is not None:
        args += [flag, first_value]
    args += [flag, f"{value}{control}x"]

    result = runner.invoke(app, args)

    assert result.exit_code in (1, 2), result.output
    assert {"control", "characters."} <= set(result.output.lower().split())
    assert f"{value}{control}x" not in result.output


@pytest.mark.parametrize("message", ["[bold]literal[/bold]", "unmatched [/green]"])
def test_exec_error_preserves_literal_markup(message: str) -> None:
    result = runner.invoke(
        app,
        [
            "exec",
            "--instruction",
            "Do it.",
            "--agent",
            "claude-code",
            "--agent-kwarg",
            message,
            "--print-config",
        ],
    )

    assert result.exit_code == 1
    assert "Error:" in result.output
    assert message in result.output


@pytest.mark.parametrize("with_reduce", [False, True])
def test_exec_status_preserves_literal_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, with_reduce: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "harbor.cli.exec.tempfile.gettempdir", lambda: str(tmp_path / "temporary")
    )
    map_result = ExecPhaseResult(
        task_dirs=[Path("tasks[bold]/map")],
        job_dir=Path("jobs[bold]/map[red]"),
        job_result=JobResult.model_construct(),
    )
    reduce_result = ExecPhaseResult(
        task_dirs=[Path("tasks[bold]/reduce[green]")],
        job_dir=Path("jobs[bold]/reduce[cyan]"),
        job_result=JobResult.model_construct(),
    )

    class FakeExecutor:
        def __init__(self, _config: ExecConfig, **_kwargs):
            pass

        async def execute(self) -> ExecResult:
            return ExecResult(
                map=map_result, reduce=reduce_result if with_reduce else None
            )

    monkeypatch.setattr("harbor.cli.exec.Executor", FakeExecutor)
    monkeypatch.setattr("harbor.cli.exec.print_job_results_tables", lambda _: None)
    args = ["exec", "--instruction", "Do it.", "--tasks-dir", "tasks[bold]"]
    if with_reduce:
        args += [
            "--artifact",
            "/app/result.txt",
            "--reduce-instruction",
            "Summarize it.",
        ]

    result = runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    assert "Map tasks written to tasks[bold]" in result.output
    assert f"Map job written to {map_result.job_dir}" in result.output
    if with_reduce:
        assert f"Reduce task written to {reduce_result.task_dirs[0]}" in result.output
        assert f"Reduce job written to {reduce_result.job_dir}" in result.output
    assert "Inspect results by running `harbor view jobs[bold]`" in result.output


def test_exec_print_config_preserves_literal_values() -> None:
    literal = "[bold]café[/bold] \\ value"
    result = runner.invoke(
        app,
        [
            "exec",
            "--instruction",
            literal,
            "--path",
            literal,
            "--no-scan",
            "--job-name",
            literal,
            "--agent",
            "claude-code",
            "--agent-env",
            f"NOTE={literal}",
            "--agent-kwarg",
            f"note={json.dumps(literal)}",
            "--artifact",
            "/app/result.txt",
            "--reduce-instruction",
            literal,
            "--print-config",
        ],
    )

    assert result.exit_code == 0, result.output
    config = json.loads(result.output)
    assert config["map"]["compile"]["instructions"][0]["text"] == literal
    assert config["map"]["compile"]["environments"][0]["paths"] == [literal]
    assert config["map"]["job"]["job_name"] == literal
    assert config["map"]["job"]["agents"][0]["env"]["NOTE"] == literal
    assert config["map"]["job"]["agents"][0]["kwargs"]["note"] == literal
    assert config["reduce"]["task"]["instruction"]["text"] == literal


def _local_exec_file(tmp_path: Path, target: str) -> tuple[Path, list[str], bytes]:
    config_path = tmp_path / "exec.json"
    args = ["exec", "--config", str(config_path), "--print-config"]
    compile_config = {
        "output_dir": str(tmp_path / "tasks"),
        "instructions": [{"text": "Do it."}],
    }
    config = {"map": {"compile": compile_config}}
    if target == "config":
        return config_path, args, json.dumps(config).encode()

    template = tmp_path / "template"
    template.mkdir()
    environment = tmp_path / "environment"
    environment.mkdir()
    compile_config["task_template"] = str(template)
    compile_config["environments"] = [{"path": str(environment)}]
    config_path.write_text(json.dumps(config))
    task_toml = b'[environment]\ndocker_image = "python:3.12"\nworkdir = "/workspace"\n'
    return template / "task.toml", args, task_toml


@pytest.mark.parametrize("target", ["config", "template"])
@pytest.mark.parametrize("kind", ["directory", "device"])
def test_exec_rejects_nonregular_local_file(
    tmp_path: Path, target: str, kind: str
) -> None:
    path, args, _ = _local_exec_file(tmp_path, target)
    if kind == "directory":
        path.mkdir()
    else:
        device = Path("/dev/null")
        if not device.is_char_device():
            pytest.skip("Requires a character device")
        path.symlink_to(device)

    result = runner.invoke(app, args)

    assert result.exit_code == 1
    assert "regular file" in result.output.lower()


@pytest.mark.skipif(
    not hasattr(os, "mkfifo") or not hasattr(signal, "SIGALRM"),
    reason="Requires POSIX FIFOs and signals",
)
@pytest.mark.parametrize("target", ["config", "template"])
def test_exec_rejects_fifo_without_a_writer(tmp_path: Path, target: str) -> None:
    path, args, _ = _local_exec_file(tmp_path, target)
    os.mkfifo(path)

    def on_timeout(_signum, _frame):
        pytest.fail(f"Exec blocked instead of rejecting FIFO: {path}")

    previous_handler = signal.signal(signal.SIGALRM, on_timeout)
    previous_alarm = signal.alarm(3)
    try:
        result = runner.invoke(app, args)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_handler)
        signal.alarm(previous_alarm)

    assert result.exit_code == 1
    assert "regular file" in result.output.lower()


@pytest.mark.parametrize("target", ["config", "template"])
def test_exec_accepts_exactly_4_mib_local_file(tmp_path: Path, target: str) -> None:
    path, args, content = _local_exec_file(tmp_path, target)
    path.write_bytes(content + b" " * (MAX_FILE_BYTES - len(content)))

    result = runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    config = json.loads(result.output)
    assert config["map"]["compile"]["instructions"][0]["text"] == "Do it."
    if target == "template":
        environment = config["map"]["compile"]["environments"][0]
        assert environment["docker_image"] == "python:3.12"
        assert environment["workdir"] == "/workspace"


@pytest.mark.parametrize("target", ["config", "template"])
def test_exec_rejects_local_file_one_byte_over_4_mib(
    tmp_path: Path, target: str
) -> None:
    path, args, content = _local_exec_file(tmp_path, target)
    path.write_bytes(content + b" " * (MAX_FILE_BYTES + 1 - len(content)))

    result = runner.invoke(app, args)

    assert result.exit_code == 1
    assert "4 MiB" in result.output


def test_exec_allows_missing_optional_template_task_toml(tmp_path: Path) -> None:
    path, args, _ = _local_exec_file(tmp_path, "template")

    result = runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    config = json.loads(result.output)
    assert config["map"]["compile"]["task_template"] == str(path.parent)
    assert "docker_image" not in config["map"]["compile"]["environments"][0]
    assert "workdir" not in config["map"]["compile"]["environments"][0]
