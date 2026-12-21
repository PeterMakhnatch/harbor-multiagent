"""Tests for harbor.models.task.paths — TaskPaths with script discovery."""

import os
import signal
import stat
from pathlib import Path

import pytest

from harbor.models.task.config import TaskOS
from harbor.models.task.paths import TaskPaths, read_task_metadata


def _create_task_dir(tmp_path: Path, test_ext: str = ".sh", solve_ext: str = ".sh"):
    """Helper to scaffold a minimal valid task directory."""
    (tmp_path / "instruction.md").write_text("Do something")
    (tmp_path / "task.toml").write_text("[verifier]\ntimeout_sec = 60.0\n")
    (tmp_path / "environment").mkdir()
    (tmp_path / "environment" / "Dockerfile").write_text("FROM alpine")
    (tmp_path / "tests").mkdir()
    (tmp_path / f"tests/test{test_ext}").write_text("#!/bin/bash\necho ok")
    (tmp_path / "solution").mkdir()
    (tmp_path / f"solution/solve{solve_ext}").write_text("#!/bin/bash\necho solved")


class TestTestPath:
    def test_default_is_sh(self, tmp_path):
        _create_task_dir(tmp_path)
        paths = TaskPaths(tmp_path)
        assert paths.test_path == tmp_path / "tests" / "test.sh"

    def test_always_returns_concrete_path(self, tmp_path):
        """test_path always returns a concrete Path (for adapter write targets)."""
        _create_task_dir(tmp_path)
        (tmp_path / "tests" / "test.sh").unlink()
        paths = TaskPaths(tmp_path)
        assert paths.test_path == tmp_path / "tests" / "test.sh"

    def test_path_for_linux_is_sh(self, tmp_path):
        _create_task_dir(tmp_path)
        paths = TaskPaths(tmp_path)
        assert paths.test_path_for(TaskOS.LINUX) == tmp_path / "tests" / "test.sh"

    def test_path_for_windows_is_bat(self, tmp_path):
        _create_task_dir(tmp_path)
        paths = TaskPaths(tmp_path)
        assert paths.test_path_for(TaskOS.WINDOWS) == tmp_path / "tests" / "test.bat"


class TestDiscoveredTestPath:
    def test_discovers_sh(self, tmp_path):
        _create_task_dir(tmp_path, test_ext=".sh")
        paths = TaskPaths(tmp_path)
        assert paths.discovered_test_path == tmp_path / "tests" / "test.sh"

    def test_discovers_bat(self, tmp_path):
        _create_task_dir(tmp_path, test_ext=".bat")
        paths = TaskPaths(tmp_path)
        assert paths.discovered_test_path == tmp_path / "tests" / "test.bat"

    def test_returns_none_when_missing(self, tmp_path):
        _create_task_dir(tmp_path)
        (tmp_path / "tests" / "test.sh").unlink()
        paths = TaskPaths(tmp_path)
        assert paths.discovered_test_path is None


class TestSolvePath:
    def test_default_is_sh(self, tmp_path):
        _create_task_dir(tmp_path)
        paths = TaskPaths(tmp_path)
        assert paths.solve_path == tmp_path / "solution" / "solve.sh"

    def test_always_returns_concrete_path(self, tmp_path):
        """solve_path always returns a concrete Path (for adapter write targets)."""
        _create_task_dir(tmp_path)
        (tmp_path / "solution" / "solve.sh").unlink()
        paths = TaskPaths(tmp_path)
        assert paths.solve_path == tmp_path / "solution" / "solve.sh"

    def test_path_for_linux_is_sh(self, tmp_path):
        _create_task_dir(tmp_path)
        paths = TaskPaths(tmp_path)
        assert paths.solve_path_for(TaskOS.LINUX) == tmp_path / "solution" / "solve.sh"

    def test_path_for_windows_is_bat(self, tmp_path):
        _create_task_dir(tmp_path)
        paths = TaskPaths(tmp_path)
        assert paths.solve_path_for(TaskOS.WINDOWS) == (
            tmp_path / "solution" / "solve.bat"
        )


class TestDiscoveredSolvePath:
    def test_discovers_sh(self, tmp_path):
        _create_task_dir(tmp_path, solve_ext=".sh")
        paths = TaskPaths(tmp_path)
        assert paths.discovered_solve_path == tmp_path / "solution" / "solve.sh"

    def test_discovers_ps1(self, tmp_path):
        """solve.ps1 is no longer a supported entrypoint; discovery returns None."""
        _create_task_dir(tmp_path, solve_ext=".ps1")
        paths = TaskPaths(tmp_path)
        assert paths.discovered_solve_path is None

    def test_returns_none_when_missing(self, tmp_path):
        _create_task_dir(tmp_path)
        (tmp_path / "solution" / "solve.sh").unlink()
        paths = TaskPaths(tmp_path)
        assert paths.discovered_solve_path is None


class TestDiscoveredPathsOSFiltered:
    """Tests for the OS-filtered discovery methods used by oracle and verifier."""

    def test_windows_finds_bat_test(self, tmp_path):
        _create_task_dir(tmp_path, test_ext=".bat")
        paths = TaskPaths(tmp_path)
        assert paths.discovered_test_path_for(TaskOS.WINDOWS) == (
            tmp_path / "tests" / "test.bat"
        )

    def test_windows_finds_bat_solve(self, tmp_path):
        _create_task_dir(tmp_path, solve_ext=".bat")
        paths = TaskPaths(tmp_path)
        assert paths.discovered_solve_path_for(TaskOS.WINDOWS) == (
            tmp_path / "solution" / "solve.bat"
        )

    def test_linux_ignores_bat_test(self, tmp_path):
        _create_task_dir(tmp_path, test_ext=".bat")
        paths = TaskPaths(tmp_path)
        assert paths.discovered_test_path_for(TaskOS.LINUX) is None

    def test_linux_ignores_bat_solve(self, tmp_path):
        _create_task_dir(tmp_path, solve_ext=".bat")
        paths = TaskPaths(tmp_path)
        assert paths.discovered_solve_path_for(TaskOS.LINUX) is None

    def test_none_os_uses_legacy_sh_priority(self, tmp_path):
        _create_task_dir(tmp_path, test_ext=".sh")
        (tmp_path / "tests" / "test.bat").touch()
        paths = TaskPaths(tmp_path)
        assert paths.discovered_test_path_for(None) == (tmp_path / "tests" / "test.sh")


class TestStepScriptPaths:
    def test_step_test_path_for_linux_is_sh(self, tmp_path):
        _create_task_dir(tmp_path)
        paths = TaskPaths(tmp_path)

        assert paths.step_test_path_for("grade", TaskOS.LINUX) == (
            tmp_path / "steps" / "grade" / "tests" / "test.sh"
        )

    def test_step_test_path_for_windows_is_bat(self, tmp_path):
        _create_task_dir(tmp_path)
        paths = TaskPaths(tmp_path)

        assert paths.step_test_path_for("grade", TaskOS.WINDOWS) == (
            tmp_path / "steps" / "grade" / "tests" / "test.bat"
        )

    def test_discovers_windows_step_test(self, tmp_path):
        _create_task_dir(tmp_path)
        step_tests_dir = tmp_path / "steps" / "grade" / "tests"
        step_tests_dir.mkdir(parents=True)
        (step_tests_dir / "test.bat").write_text("@echo off\r\nexit /b 0\r\n")
        paths = TaskPaths(tmp_path)

        assert paths.discovered_step_test_path_for("grade", TaskOS.WINDOWS) == (
            step_tests_dir / "test.bat"
        )

    def test_step_solve_path_for_windows_is_bat(self, tmp_path):
        _create_task_dir(tmp_path)
        paths = TaskPaths(tmp_path)

        assert paths.step_solve_path_for("grade", TaskOS.WINDOWS) == (
            tmp_path / "steps" / "grade" / "solution" / "solve.bat"
        )

    def test_discovers_windows_step_solve(self, tmp_path):
        _create_task_dir(tmp_path)
        step_solution_dir = tmp_path / "steps" / "grade" / "solution"
        step_solution_dir.mkdir(parents=True)
        (step_solution_dir / "solve.bat").write_text("@echo off\r\nexit /b 0\r\n")
        paths = TaskPaths(tmp_path)

        assert paths.discovered_step_solve_path_for("grade", TaskOS.WINDOWS) == (
            step_solution_dir / "solve.bat"
        )


@pytest.mark.parametrize(
    "seat",
    [
        "",
        "   ",
        ".",
        "..",
        "../other",
        "a/b",
        r"..\other",
        "/absolute",
        r"\absolute",
        "C:relative",
        r"C:\absolute",
        "seat:stream",
        "a\x00b",
        "a\nb",
        "a\x1fb",
        "a\x7fb",
        "a\x80b",
        "a\x9fb",
    ],
)
def test_seat_instruction_rejects_invalid_component(tmp_path, seat):
    with pytest.raises(ValueError, match="Invalid seat name"):
        TaskPaths(tmp_path).seat_instruction_path(seat)


@pytest.mark.parametrize("seat", ["maya", "reviewer_1", "seat..v2", "研究"])
def test_seat_instruction_accepts_single_component(tmp_path, seat):
    paths = TaskPaths(tmp_path)
    assert paths.seat_instruction_path(seat) == (
        paths.task_dir / "instructions" / f"{seat}.md"
    )


def test_seat_instruction_rejects_external_directory_link(tmp_path):
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    external_dir = tmp_path / "external"
    external_dir.mkdir()
    (task_dir / "instructions").symlink_to(external_dir, target_is_directory=True)

    with pytest.raises(ValueError, match="within instructions"):
        TaskPaths(task_dir).seat_instruction_path("maya")


def test_seat_instruction_rejects_link_outside_instructions(tmp_path):
    paths = TaskPaths(tmp_path)
    instructions = paths.task_dir / "instructions"
    instructions.mkdir()
    other_instruction = paths.task_dir / "instruction.md"
    other_instruction.write_text("Not a seat instruction.")
    (instructions / "maya.md").symlink_to(other_instruction)

    with pytest.raises(ValueError, match="within instructions"):
        paths.seat_instruction_path("maya")


def test_seat_instruction_allows_internal_directory_and_leaf_links(tmp_path):
    paths = TaskPaths(tmp_path)
    target_dir = paths.task_dir / "seat_docs"
    target_dir.mkdir()
    real_instruction = target_dir / "shared.md"
    real_instruction.write_text("Read this.")
    (target_dir / "maya.md").symlink_to(real_instruction)
    instructions = paths.task_dir / "instructions"
    instructions.symlink_to(target_dir, target_is_directory=True)

    assert paths.seat_instruction_path("maya") == instructions / "maya.md"
    assert paths.seat_instruction_path("maya").read_text() == "Read this."


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"[[steps]]\nname = 'grade'\n", True),
        (b"steps = [{name = 'grade'}]\n", True),
        (b"steps = []\n", False),
        (b"[verifier]\ntimeout_sec = 60.0\n", False),
        (b"[[steps]", False),
        (b"\xff", False),
    ],
)
def test_has_configured_steps(tmp_path, content, expected):
    paths = TaskPaths(tmp_path)
    paths.config_path.write_bytes(content)

    assert paths.has_configured_steps() is expected


def test_has_configured_steps_checks_symlink_containment(tmp_path):
    task_dir = tmp_path / "task"
    task_dir.mkdir()
    paths = TaskPaths(task_dir)
    external_config = tmp_path / "outside.toml"
    external_config.write_text("[[steps]]\nname = 'grade'\n")
    paths.config_path.symlink_to(external_config)
    assert paths.has_configured_steps() is False

    paths.config_path.unlink()
    internal_config = task_dir / "inside.toml"
    internal_config.write_text("[[steps]]\nname = 'grade'\n")
    paths.config_path.symlink_to(internal_config)
    assert paths.has_configured_steps() is True


def test_task_metadata_missing_and_nonregular_file(tmp_path):
    paths = TaskPaths(tmp_path)
    assert paths.has_configured_steps() is False
    with pytest.raises(FileNotFoundError):
        read_task_metadata(paths.config_path)

    paths.config_path.mkdir()
    assert paths.has_configured_steps() is False
    with pytest.raises(ValueError, match="regular file"):
        read_task_metadata(paths.config_path)


def test_task_metadata_preserves_text_read_behavior(tmp_path):
    paths = TaskPaths(tmp_path)
    paths.config_path.write_bytes(b"[[steps]]\r\nname = 'grade'\r")

    assert read_task_metadata(paths.config_path) == paths.config_path.read_text()


def test_task_metadata_exact_size_limit(tmp_path):
    paths = TaskPaths(tmp_path)
    size_limit = 4 * 1024 * 1024
    config = b"[[steps]]\nname = 'grade'\n#"
    paths.config_path.write_bytes(config + b" " * (size_limit - len(config)))
    assert len(read_task_metadata(paths.config_path)) == size_limit
    assert paths.has_configured_steps() is True

    with paths.config_path.open("ab") as file:
        file.write(b" ")
    assert paths.has_configured_steps() is False
    with pytest.raises(ValueError, match="4 MiB"):
        read_task_metadata(paths.config_path)


@pytest.mark.parametrize("new_size", [64, 4 * 1024 * 1024 + 1])
def test_task_metadata_rejects_growth_after_fstat(tmp_path, monkeypatch, new_size):
    path = tmp_path / "task.toml"
    path.write_text("[[steps]]\nname = 'grade'\n")
    original_fstat = os.fstat

    def grow_after_fstat(fd):
        info = original_fstat(fd)
        os.truncate(path, new_size)
        return info

    monkeypatch.setattr(os, "fstat", grow_after_fstat)
    with pytest.raises(ValueError, match="size changed"):
        read_task_metadata(path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Requires POSIX FIFO support")
@pytest.mark.parametrize("replace_after_stat", [False, True])
def test_task_metadata_rejects_fifo_without_blocking(
    tmp_path, monkeypatch, replace_after_stat
):
    paths = TaskPaths(tmp_path)
    path = paths.config_path
    if replace_after_stat:
        path.write_text("[[steps]]\nname = 'grade'\n")
        original_stat = Path.stat

        def replace_with_fifo_after_stat(candidate, *args, **kwargs):
            info = original_stat(candidate, *args, **kwargs)
            if candidate == path and stat.S_ISREG(info.st_mode):
                path.unlink()
                os.mkfifo(path)
            return info

        monkeypatch.setattr(Path, "stat", replace_with_fifo_after_stat)
    else:
        os.mkfifo(path)

    def fail_if_blocked(*_args):
        raise AssertionError("Reading metadata blocked on a FIFO")

    previous_handler = signal.signal(signal.SIGALRM, fail_if_blocked)
    signal.alarm(3)
    try:
        with pytest.raises(ValueError, match="regular file"):
            read_task_metadata(path)
        assert paths.has_configured_steps() is False
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_handler)
