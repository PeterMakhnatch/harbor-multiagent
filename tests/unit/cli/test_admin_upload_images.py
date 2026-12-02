import asyncio
import io
import os
import signal
import stat
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from rich.console import Console
from typer.testing import CliRunner

from harbor.cli.admin import admin

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def docker(monkeypatch):
    command = AsyncMock(side_effect=AssertionError("Unexpected Docker command"))
    monkeypatch.setattr(admin.asyncio, "create_subprocess_exec", command)
    return command


@pytest.fixture
def output(monkeypatch):
    stream = io.StringIO()
    monkeypatch.setattr(admin, "console", Console(file=stream, width=300))
    return stream


def make_task(
    root: Path, directory: str = "task", name: str | None = "org/task"
) -> Path:
    task = root / directory
    (task / "environment").mkdir(parents=True)
    (task / "environment" / "Dockerfile").write_text("FROM scratch\n")
    (task / "tests").mkdir()
    (task / "tests" / "test.sh").write_text("exit 0\n")
    (task / "instruction.md").write_text("Example instruction\n")
    (task / "task.toml").write_text(
        'schema_version = "1.4"\n' + (f'[task]\nname = "{name}"\n' if name else "")
    )
    return task


async def upload(root: Path, **kwargs):
    options = {
        "registry": None,
        "tag": "stable",
        "dry_run": True,
        "task_filter": None,
        "push": True,
        "delete": False,
        "parallel": 1,
        "update_config": False,
        "override_config": False,
        **kwargs,
    }
    await admin._upload_images_async(tasks_dir=root, **options)


@pytest.mark.parametrize(
    ("option", "value", "error"),
    [
        ("--tasks-dir", "", "Tasks directory"),
        ("--tasks-dir", "\t", "Tasks directory"),
        ("--tasks-dir", "path\x00", "Tasks directory"),
        ("--registry", "", "Registry"),
        ("--registry", "host name", "Invalid container registry"),
        ("--registry", "host\nname", "Registry"),
        ("--tag", "", "Invalid image tag"),
        ("--tag", "bad\x00tag", "Invalid image tag"),
        ("--filter", " ", "Task filter"),
        ("--filter", "bad\nfilter", "Task filter"),
    ],
)
def test_invalid_cli_arguments(tmp_path, docker, option, value, error):
    args = ["--dry-run"]
    if option != "--tasks-dir":
        args += ["--tasks-dir", str(tmp_path)]
    result = CliRunner().invoke(admin.admin_app, args + [option, value])
    assert result.exit_code == 2
    assert error in result.output
    docker.assert_not_awaited()


@pytest.mark.asyncio
async def test_dry_run_renders_literal_path_and_existing_image(
    tmp_path, docker, output
):
    task = make_task(tmp_path, "task [bold]")
    config = task / "task.toml"
    original = (
        config.read_text() + '[environment]\ndocker_image = "old[bold]image[/bold]"\n'
    )
    config.write_text(original)

    await upload(tmp_path, update_config=True)
    assert "old[bold]image[/bold]" in output.getvalue()
    await upload(tmp_path, update_config=True, override_config=True)
    assert "task [bold]/task.toml" in output.getvalue()
    assert "Previous: old[bold]image[/bold]" in output.getvalue()
    assert config.read_text() == original
    docker.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_directory_renders_literal_path(tmp_path, output):
    missing = tmp_path / "missing[bold]"
    await upload(missing)
    assert str(missing) in output.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("directory", ["bad name", "bad\nname"])
async def test_invalid_task_image_or_directory_is_skipped(
    tmp_path, docker, output, directory
):
    make_task(tmp_path, directory, name=None)
    await upload(tmp_path, dry_run=False)
    assert "Could not load task" in output.getvalue()
    assert "No tasks with Dockerfiles found" in output.getvalue()
    docker.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "relative_path",
    [
        "task.toml",
        "instruction.md",
        "environment/Dockerfile",
        "tests/sub/.harborignore",
    ],
)
@pytest.mark.parametrize("kind", ["oversized", "symlink", "fifo"])
async def test_task_file_validation_precedes_task_loading(
    tmp_path, monkeypatch, output, docker, relative_path, kind
):
    root = tmp_path / "tasks"
    task = make_task(root)
    path = task / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    if kind == "oversized":
        with path.open("wb") as f:
            f.truncate(admin._MAX_FILE_BYTES + 1)
    elif kind == "symlink":
        target = tmp_path / "plain.txt"
        target.write_text("Example data\n")
        path.symlink_to(target)
    else:
        if not hasattr(os, "mkfifo"):
            pytest.skip("Requires FIFO support")
        os.mkfifo(path)
    loader = Mock(side_effect=AssertionError("Unvalidated file reached Task loader"))
    monkeypatch.setattr("harbor.models.task.task.Task", loader)

    await upload(root)
    loader.assert_not_called()
    docker.assert_not_awaited()
    assert "Could not load task" in output.getvalue()


@pytest.mark.asyncio
async def test_redirected_task_directory_is_skipped(
    tmp_path, monkeypatch, docker, output
):
    root = tmp_path / "tasks"
    root.mkdir()
    target = make_task(tmp_path)
    (root / "linked").symlink_to(target, target_is_directory=True)
    loader = Mock(side_effect=AssertionError("Unexpected task loading"))
    monkeypatch.setattr("harbor.models.task.task.Task", loader)
    await upload(root)
    loader.assert_not_called()
    docker.assert_not_awaited()
    assert "Could not load task" in output.getvalue()


def completed_process(code: int = 0, stdout: bytes = b""):
    return SimpleNamespace(
        returncode=code, communicate=AsyncMock(return_value=(stdout, None))
    )


@pytest.mark.asyncio
async def test_build_push_delete_and_update_config(tmp_path, docker, output):
    task = make_task(tmp_path, "task with spaces")
    config = task / "task.toml"
    config.chmod(0o640)
    original_mode = stat.S_IMODE(config.stat().st_mode)
    original_config = config.read_bytes()
    linked_config = tmp_path / "original.toml"
    os.link(config, linked_config)
    docker.side_effect = [completed_process(), completed_process()]
    registry = "my--registry.example:5000/namespace/subnamespace"
    image = f"{registry}/org/task:stable"
    await upload(
        tmp_path,
        registry=registry + "/",
        dry_run=False,
        delete=True,
        update_config=True,
    )

    build, delete = docker.await_args_list
    assert build.args == (
        "docker",
        "compose",
        "-f",
        str(Path(admin.__file__).parent / "docker-compose.build.yaml"),
        "-p",
        "harbor-build-org-task",
        "build",
        "--push",
    )
    assert build.kwargs["env"]["REGISTRY"] == registry
    assert build.kwargs["env"]["BUILD_CONTEXT"] == str(task.resolve() / "environment")
    assert delete.args == ("docker", "rmi", "--", image)
    assert tomllib.loads(config.read_text())["environment"]["docker_image"] == image
    assert stat.S_IMODE(config.stat().st_mode) == original_mode
    assert linked_config.read_bytes() == original_config
    assert "Success: 1" in output.getvalue()
    assert "Deleted: 1" in output.getvalue()


@pytest.mark.asyncio
async def test_build_failure_renders_literal_output(tmp_path, docker, output):
    make_task(tmp_path)
    docker.side_effect = [
        completed_process(1, b"Diagnostic [bold]text[/bold]\xff\nMore \x1b text\r")
    ]
    await upload(tmp_path, dry_run=False, delete=True)
    assert (
        "Diagnostic [bold]text[/bold]\ufffd\nMore \\x1b text\\x0d" in output.getvalue()
    )
    assert "Failed: 1" in output.getvalue()
    assert docker.await_count == 1


@pytest.mark.asyncio
async def test_build_error_renders_literal_message(tmp_path, docker, output):
    make_task(tmp_path)
    docker.side_effect = [OSError("Error [bold]text[/bold]\x1b")]
    await upload(tmp_path, dry_run=False)
    assert "Error [bold]text[/bold]\\x1b" in output.getvalue()
    assert "Failed: 1" in output.getvalue()


@pytest.mark.parametrize(
    ("mode", "size"),
    [(stat.S_IFIFO, 0), (stat.S_IFREG, admin._MAX_FILE_BYTES + 1)],
)
def test_config_validates_open_descriptor(tmp_path, monkeypatch, mode, size):
    config = tmp_path / "task.toml"
    config.write_text('schema_version = "1.4"\n')
    with monkeypatch.context() as patch:
        opener = Mock(wraps=os.open)
        patch.setattr(admin.os, "open", opener)
        patch.setattr(
            admin.os, "fstat", lambda _: SimpleNamespace(st_mode=mode, st_size=size)
        )
        with pytest.raises(ValueError):
            admin._read_config(config, tmp_path)
        flags = opener.call_args.args[1]
        for flag in ("O_NONBLOCK", "O_NOFOLLOW"):
            if hasattr(os, flag):
                assert flags & getattr(os, flag)


def test_failed_atomic_config_update_keeps_original(tmp_path, monkeypatch):
    config = tmp_path / "task.toml"
    original = 'schema_version = "1.4"\n'
    config.write_text(original)
    monkeypatch.setattr(admin.os, "replace", Mock(side_effect=OSError("Example error")))
    with pytest.raises(OSError):
        admin._write_config(config, tmp_path, {}, 0o600)
    assert config.read_text() == original
    assert list(tmp_path.iterdir()) == [config]


@pytest.mark.asyncio
async def test_config_is_checked_again_after_build(tmp_path, monkeypatch, output):
    task = make_task(tmp_path)
    config = task / "task.toml"
    target = tmp_path / "untouched.toml"
    target.write_text("[environment]\n")

    async def completed_build(*args, **kwargs):
        config.unlink()
        config.symlink_to(target)
        return 0, ""

    monkeypatch.setattr(admin, "_run_docker", completed_build)
    await upload(tmp_path, dry_run=False, update_config=True)
    assert target.read_text() == "[environment]\n"
    assert "Error reading config" in output.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancelled", [False, True])
async def test_docker_timeout_or_cancel_kills_and_reaps(monkeypatch, docker, cancelled):
    started, killed, reaped = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def communicate():
        started.set()
        await killed.wait()
        reaped.set()
        return b"", None

    process = SimpleNamespace(
        pid=123,
        returncode=None,
        communicate=communicate,
        kill=Mock(side_effect=killed.set),
    )
    docker.side_effect = None
    docker.return_value = process
    if os.name == "posix":
        kill_group = Mock(side_effect=lambda *_: killed.set())
        monkeypatch.setattr(admin.os, "killpg", kill_group)
    monkeypatch.setattr(admin, "_DOCKER_TIMEOUT_SECONDS", 30 if cancelled else 0)

    command = asyncio.create_task(admin._run_docker(["docker", "compose", "build"]))
    if cancelled:
        await started.wait()
        command.cancel()
    with pytest.raises(asyncio.CancelledError if cancelled else TimeoutError):
        await command
    assert killed.is_set() and reaped.is_set()
    if os.name == "posix":
        kill_group.assert_called_once_with(process.pid, signal.SIGKILL)
    else:
        process.kill.assert_called_once()
