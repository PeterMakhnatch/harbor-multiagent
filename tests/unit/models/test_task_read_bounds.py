import os
import signal
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

import pytest

from harbor.models.task.task import Task

MAX_BYTES = 4 * 1024 * 1024
LOCATIONS = ["config", "valid_dir", "primary", "extra", "step", "seat"]


@pytest.fixture
def task_dir(tmp_path: Path) -> Path:
    root = tmp_path / "task"
    (root / "environment").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "task.toml").write_text("")
    (root / "instruction.md").write_text("Do the task.")
    (root / "environment/Dockerfile").write_text("FROM ubuntu\n")
    (root / "tests/test.sh").write_text("exit 0\n")
    return root


def _reader(task_dir: Path, location: str) -> tuple[Path, Callable[[], object]]:
    if location == "config":
        return task_dir / "task.toml", lambda: Task(task_dir)
    if location == "valid_dir":
        return task_dir / "task.toml", lambda: Task.is_valid_dir(task_dir)
    if location == "primary":
        return task_dir / "instruction.md", lambda: Task(task_dir).instruction
    if location == "extra":
        path = task_dir.parent / "extra.md"
        path.write_text("Extra content.")
        return path, lambda: Task(task_dir, extra_instruction_paths=[path]).instruction
    if location == "step":
        (task_dir / "task.toml").write_text('[[steps]]\nname = "grade"\n')
        path = task_dir / "steps/grade/instruction.md"
        path.parent.mkdir(parents=True)
        path.write_text("Grade the task.")
        task = Task(task_dir)
        return path, lambda: task.step_instruction("grade")
    if location == "seat":
        (task_dir / "task.toml").write_text("[agents.worker]\n")
        path = task_dir / "instructions/worker.md"
        path.parent.mkdir()
        path.write_text("Seat instructions.")
        task = Task(task_dir)
        return path, lambda: task.seat_instruction("worker")
    raise AssertionError(f"Unknown location: {location}")


@contextmanager
def _fifo_deadline() -> Iterator[None]:
    if not hasattr(os, "mkfifo") or not hasattr(signal, "SIGALRM"):
        pytest.skip("FIFO deadline requires POSIX signals")

    def expired(signum: int, frame: object) -> None:
        raise AssertionError("Reading the FIFO blocked")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(3)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


@pytest.mark.parametrize("location", LOCATIONS)
@pytest.mark.parametrize("kind", ["fifo", "directory", "oversize"])
def test_refuses_unsafe_task_text(task_dir: Path, location: str, kind: str) -> None:
    path, read = _reader(task_dir, location)
    path.unlink()
    with _fifo_deadline() if kind == "fifo" else nullcontext():
        if kind == "fifo":
            os.mkfifo(path)
        elif kind == "directory":
            path.mkdir()
        else:
            path.write_bytes(b"#" * (MAX_BYTES + 1))

        if location == "valid_dir":
            assert read() is False
        elif kind == "oversize":
            with pytest.raises(ValueError, match="4 MiB"):
                read()
        else:
            with pytest.raises((ValueError, OSError)):
                read()


@pytest.mark.parametrize("location", LOCATIONS)
def test_accepts_exactly_four_mibibytes(task_dir: Path, location: str) -> None:
    path, read = _reader(task_dir, location)
    data = b"#" + b"a" * (MAX_BYTES - 1)
    path.write_bytes(data)

    result = read()
    if location == "config":
        assert isinstance(result, Task)
        assert result.instruction == "Do the task."
    elif location == "valid_dir":
        assert result is True
    elif location == "extra":
        assert result == "Do the task.\n\n" + data.decode()
    else:
        assert result == data.decode()


@pytest.mark.parametrize("location", LOCATIONS)
def test_refuses_file_that_grows_after_fstat(
    task_dir: Path, location: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, read = _reader(task_dir, location)
    path.write_bytes(b"#" * MAX_BYTES)
    target = path.stat()
    original_fstat = os.fstat

    def fstat(fd: int) -> os.stat_result:
        info = original_fstat(fd)
        if (info.st_dev, info.st_ino) == (target.st_dev, target.st_ino):
            with path.open("ab") as file:
                file.write(b"x")
        return info

    monkeypatch.setattr(os, "fstat", fstat)
    if location == "valid_dir":
        assert read() is False
    else:
        with pytest.raises(ValueError, match="4 MiB"):
            read()


def _symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as error:
        pytest.skip(f"Symlinks unavailable: {error}")


def test_extra_instruction_symlink(task_dir: Path) -> None:
    target = task_dir.parent / "extra.txt"
    target.write_bytes(b"First\r\nSecond\rThird\n")
    link = task_dir / "extra.md"
    _symlink(link, target)

    assert Task(task_dir, extra_instruction_paths=[link]).instruction == (
        "Do the task.\n\nFirst\nSecond\nThird\n"
    )


@pytest.mark.parametrize("kind", ["fifo", "oversize"])
def test_refuses_bad_extra_symlink_target(task_dir: Path, kind: str) -> None:
    target = task_dir.parent / "extra.txt"
    link = task_dir / "extra.md"
    with _fifo_deadline() if kind == "fifo" else nullcontext():
        if kind == "fifo":
            os.mkfifo(target)
            message = "regular file"
        else:
            target.write_bytes(b"a" * (MAX_BYTES + 1))
            message = "4 MiB"
        _symlink(link, target)

        with pytest.raises(ValueError, match=message):
            Task(task_dir, extra_instruction_paths=[link])


def test_refuses_character_device_extra_instruction(task_dir: Path) -> None:
    device = Path(os.devnull)
    if not device.is_char_device():
        pytest.skip("No null character device")

    with pytest.raises(ValueError, match="regular file"):
        Task(task_dir, extra_instruction_paths=[device])


@pytest.mark.parametrize("directory_link", [False, True])
def test_safe_seat_instruction_symlinks(task_dir: Path, directory_link: bool) -> None:
    file, read = _reader(task_dir, "seat")
    if directory_link:
        directory = task_dir / "seat-inputs"
        file.parent.rename(directory)
        _symlink(file.parent, directory)
    else:
        target = file.with_name("shared.md")
        file.rename(target)
        _symlink(file, target)

    assert Task.is_valid_dir(task_dir)
    assert read() == "Seat instructions."
    assert Task(task_dir).seat_instruction("worker") == "Seat instructions."


@pytest.mark.parametrize(
    "redirect",
    [
        "file-outside",
        "file-sibling",
        "file-instructions-root",
        "directory",
        "task-root",
    ],
)
def test_refuses_seat_instruction_symlink_escape(task_dir: Path, redirect: str) -> None:
    file, read = _reader(task_dir, "seat")
    if redirect == "directory":
        directory = task_dir.parent / "outside"
        file.parent.rename(directory)
        _symlink(file.parent, directory)
    elif redirect == "task-root":
        file.rename(task_dir / file.name)
        file.parent.rmdir()
        _symlink(file.parent, task_dir)
    elif redirect == "file-instructions-root":
        file.unlink()
        _symlink(file, file.parent)
    else:
        target = (
            task_dir.parent if redirect == "file-outside" else task_dir
        ) / "other.md"
        file.rename(target)
        _symlink(file, target)

    with pytest.raises(ValueError, match="within task instructions"):
        read()
    with pytest.raises(ValueError, match="within task instructions"):
        Task(task_dir)
    assert not Task.is_valid_dir(task_dir)
    assert not Task.is_valid_dir(task_dir, disable_verification=True)


@pytest.mark.parametrize(
    "seat",
    [
        "",
        " ",
        ".",
        "..",
        "../other",
        "a/b",
        r"a\b",
        "C:foo",
        "a\x00b",
        "a\x85b",
        "a\x9fb",
        "a b",
        "a ",
        "CON",
    ],
)
def test_refuses_unsafe_seat_names(task_dir: Path, seat: str) -> None:
    with pytest.raises(ValueError, match="Invalid seat name"):
        Task(task_dir).seat_instruction(seat)


@pytest.mark.parametrize("seat", ["worker", "Worker-2", "worker_2.3", "worker."])
def test_accepts_safe_seat_names(task_dir: Path, seat: str) -> None:
    (task_dir / "task.toml").write_text(f'[agents."{seat}"]\n')
    (task_dir / "instructions").mkdir()
    (task_dir / "instructions" / f"{seat}.md").write_bytes(b"# canary\r\n\rSeat.\r")

    task = Task(task_dir)
    assert task.seat_instruction(seat) == "Seat.\n"


@pytest.mark.parametrize("location", LOCATIONS)
def test_missing_task_text_preserves_error(task_dir: Path, location: str) -> None:
    path, read = _reader(task_dir, location)
    path.unlink()
    if location == "valid_dir":
        assert read() is False
    elif location == "extra":
        with pytest.raises(FileNotFoundError, match="Extra instruction file not found"):
            read()
    else:
        with pytest.raises(FileNotFoundError):
            read()
