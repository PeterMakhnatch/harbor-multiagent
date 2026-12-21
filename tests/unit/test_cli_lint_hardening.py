import errno
import json
import os
import signal
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from harbor.cli.lint import lint_command
from harbor.lint.config import read_lint_toml
from tests.unit.test_lint import (
    cli as cli,
    configure,
    dataset_task as dataset_task,
    task as task,
    write_dataset_lint,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def nested_task(dataset_task: Path) -> Path:
    group = dataset_task.parent / "group"
    group.mkdir()
    return dataset_task.rename(group / dataset_task.name)


@pytest.fixture(params=["task", "dataset"])
def config_file(nested_task: Path, request) -> Path:
    if request.param == "task":
        return nested_task / "task.toml"
    return nested_task.parent / "dataset.toml"


def assert_findings(result, rule: str, path: Path) -> None:
    assert result.exit_code == 1
    assert {(f["rule"], f["path"]) for f in json.loads(result.stdout)} == {
        (rule, str(path))
    }


@pytest.mark.parametrize("extra_byte", [0, 1])
def test_config_size_limit(nested_task: Path, config_file: Path, cli, extra_byte):
    is_task = config_file.name == "task.toml"
    options = {"select": ["invalid-task-config"]}
    if is_task:
        configure(nested_task, verifier={}, metadata={"harbor": {"lint": options}})
    else:
        configure(nested_task, verifier={})
        write_dataset_lint(config_file.parent, options)
    contents = config_file.read_bytes() + "\n# DO_NOT_PRINT é ".encode("utf-8")
    config_file.write_bytes(contents.ljust(1024 * 1024 + extra_byte, b" "))
    result = CliRunner().invoke(cli, ["--json", str(nested_task)])
    assert "DO_NOT_PRINT" not in result.output
    if not extra_byte:
        assert result.exit_code == 0
        assert json.loads(result.stdout) == []
    elif is_task:
        assert_findings(result, "invalid-task-config", config_file)
    else:
        assert result.exit_code == 2
        assert result.stdout == ""


@pytest.mark.parametrize(
    "contents",
    [b"# DO_NOT_PRINT \xff\n", b"[metadata.DO_NOT_PRINT"],
    ids=["invalid-utf8", "malformed-toml"],
)
def test_malformed_config(nested_task: Path, config_file: Path, cli, contents):
    config_file.write_bytes(contents)
    result = CliRunner().invoke(cli, ["--json", str(nested_task)])
    assert "DO_NOT_PRINT" not in result.output
    if config_file.name == "task.toml":
        assert_findings(result, "invalid-task-config", config_file)
    else:
        assert result.exit_code == 2
        assert result.stdout == ""


@pytest.fixture
def fifo_watchdog():
    if not hasattr(os, "mkfifo") or not hasattr(signal, "SIGALRM"):
        pytest.skip("Requires POSIX FIFOs and alarms")

    def timed_out(signum, frame):
        pytest.fail("Lint blocked while checking a FIFO configuration.")

    previous_handler = signal.signal(signal.SIGALRM, timed_out)
    previous_alarm = signal.alarm(5)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_handler)
        signal.alarm(previous_alarm)


@pytest.mark.usefixtures("fifo_watchdog")
def test_fifo_config(nested_task: Path, config_file: Path, cli):
    is_task = config_file.name == "task.toml"
    if is_task:
        config_file.unlink()
    else:
        configure(nested_task, agent={})
        write_dataset_lint(nested_task.parent.parent, {"select": ["root-agent"]})
    os.mkfifo(config_file)
    result = CliRunner().invoke(cli, ["--json", str(nested_task)])
    if is_task:
        assert_findings(result, "invalid-task-files", config_file)
    else:
        assert_findings(result, "root-agent", nested_task / "task.toml")


@pytest.mark.usefixtures("fifo_watchdog")
def test_bounded_reader_rejects_fifo(tmp_path: Path):
    config_file = tmp_path / "task.toml"
    os.mkfifo(config_file)
    with pytest.raises(OSError):
        read_lint_toml(config_file)


@pytest.mark.parametrize("kind", ["escaping", "dangling", "loop", "directory"])
def test_unsafe_dataset_config_uses_next_parent(nested_task: Path, cli, kind):
    configure(nested_task, agent={})
    outer = nested_task.parent.parent
    write_dataset_lint(outer, {"select": ["root-agent"]})
    manifest = nested_task.parent / "dataset.toml"
    if kind == "escaping":
        outside = outer / "outside"
        outside.mkdir()
        write_dataset_lint(outside, {"select": []})
        manifest.symlink_to(outside / "dataset.toml")
    elif kind == "dangling":
        manifest.symlink_to("missing.toml")
    elif kind == "loop":
        manifest.symlink_to(manifest.name)
    else:
        manifest.mkdir()
    result = CliRunner().invoke(cli, ["--json", str(nested_task)])
    assert_findings(result, "root-agent", nested_task / "task.toml")


def test_contained_config_symlinks_preserve_precedence(nested_task: Path, cli):
    configure(nested_task, agent={}, verifier={})
    dockerfile = nested_task / "environment/Dockerfile"
    dockerfile.write_text("FROM ubuntu:24.04\n")
    write_dataset_lint(nested_task.parent.parent, {"select": ["shared-verifier"]})
    write_dataset_lint(nested_task.parent, {"select": ["root-agent"]})
    manifest = nested_task.parent / "dataset.toml"
    manifest.rename(manifest.with_name("settings.toml"))
    manifest.symlink_to("settings.toml")

    result = CliRunner().invoke(cli, ["--json", str(nested_task)])
    assert_findings(result, "root-agent", nested_task / "task.toml")

    configure(
        nested_task,
        agent={},
        verifier={},
        metadata={
            "harbor": {
                "lint": {"extend-select": ["unpinned-image"], "ignore": ["root-agent"]}
            }
        },
    )
    task_config = nested_task / "task.toml"
    task_config.rename(task_config.with_name("settings.toml"))
    task_config.symlink_to("settings.toml")
    result = CliRunner().invoke(cli, ["--json", str(nested_task)])
    assert_findings(result, "unpinned-image", dockerfile)

    result = CliRunner().invoke(
        cli,
        ["--json", "--select", "shared-verifier", str(nested_task)],
    )
    assert_findings(result, "shared-verifier", task_config)


def test_unreadable_config_is_operational_error(
    nested_task: Path, config_file: Path, cli, monkeypatch
):
    if config_file.name == "dataset.toml":
        write_dataset_lint(config_file.parent, {})
    original_open = os.open

    def denied(path, *args, **kwargs):
        if os.fspath(path) == str(config_file):
            raise PermissionError(errno.EACCES, "DO_NOT_PRINT")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", denied)
    result = CliRunner().invoke(cli, ["--json", str(nested_task)])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "DO_NOT_PRINT" not in result.stderr


def test_empty_task_dirs_rejected_when_called_directly():
    with pytest.raises(typer.BadParameter):
        lint_command([])


def test_plain_text_uses_absolute_path_if_relpath_fails(task: Path, cli, monkeypatch):
    configure(task, verifier={})
    config_file = task / "task.toml"
    original_relpath = os.path.relpath

    def relpath(path, *args, **kwargs):
        if Path(path) == config_file:
            raise ValueError("Paths on different drives")
        return original_relpath(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "relpath", relpath)
    result = CliRunner().invoke(cli, [str(task)])
    assert result.exit_code == 1
    assert str(config_file) in result.stdout
