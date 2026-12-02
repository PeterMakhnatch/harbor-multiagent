import json
import os
import shutil
import signal

import pytest

from harbor.models.trial.config import TrialConfig
from harbor.viewer import scanner as scanner_module
from harbor.viewer import task_scanner as task_scanner_module
from harbor.viewer.scanner import JobScanner
from harbor.viewer.task_scanner import TaskDefinitionScanner


def _write_trial_config(trial_dir, *, trial_name: str, task_name: str) -> None:
    config = TrialConfig.model_validate(
        {
            "task": {"name": task_name},
            "trial_name": trial_name,
            "agent": {
                "name": "terminus-slim",
                "model_name": "anthropic/claude-opus-4-8",
            },
        }
    )
    trial_dir.mkdir(parents=True, exist_ok=True)
    (trial_dir / "config.json").write_text(config.model_dump_json(indent=2))


def test_list_trials_includes_config_without_result(tmp_path) -> None:
    job_dir = tmp_path / "my-job"
    job_dir.mkdir()
    trial_dir = job_dir / "hello-world__abc1234"
    _write_trial_config(
        trial_dir, trial_name="hello-world__abc1234", task_name="hello-world"
    )

    scanner = JobScanner(tmp_path)
    assert scanner.list_trials("my-job") == ["hello-world__abc1234"]
    assert scanner.get_trial_result("my-job", "hello-world__abc1234") is None
    assert scanner.get_trial_config("my-job", "hello-world__abc1234") is not None


def test_list_trials_includes_legacy_result_without_config(tmp_path) -> None:
    job_dir = tmp_path / "my-job"
    job_dir.mkdir()
    (job_dir / "orphan-dir").mkdir()
    (job_dir / "finished__trial").mkdir()
    (job_dir / "finished__trial" / "result.json").write_text("{}")

    scanner = JobScanner(tmp_path)
    assert scanner.list_trials("my-job") == ["finished__trial"]


def test_get_job_config_coerces_numeric_dataset_refs(tmp_path) -> None:
    job_dir = tmp_path / "hosted-job"
    job_dir.mkdir()
    (job_dir / "config.json").write_text(
        """
        {
            "job_name": "hosted-job",
            "datasets": [
                {"name": "org/dataset", "version": 6},
                {"name": "org/other-dataset", "ref": 7}
            ]
        }
        """
    )

    config = JobScanner(tmp_path).get_job_config("hosted-job")

    assert config is not None
    assert config.datasets[0].version == "6"
    assert config.datasets[1].ref == "7"


def _write_job_tree(job_dir):
    trial_dir = job_dir / "trial"
    _write_trial_config(trial_dir, trial_name="trial", task_name="example")
    (job_dir / "config.json").write_text(json.dumps({"job_name": job_dir.name}))
    (job_dir / "result.json").write_text(
        json.dumps(
            {
                "id": "00000000-0000-0000-0000-000000000001",
                "started_at": "2026-01-01T00:00:00Z",
                "n_total_trials": 1,
                "stats": {},
            }
        )
    )
    (trial_dir / "result.json").write_text(
        json.dumps(
            {
                "trial_name": "trial",
                "task_name": "example",
                "trial_uri": trial_dir.as_uri(),
                "task_id": {"path": str(job_dir)},
                "task_checksum": "example",
                "config": json.loads((trial_dir / "config.json").read_text()),
                "agent_info": {"name": "terminus-slim", "version": "1.0"},
            }
        )
    )
    return trial_dir


def _assert_job_readable(scanner, name="example"):
    assert name in scanner.list_jobs()
    assert scanner.list_trials(name) == ["trial"]
    assert scanner.get_job_config(name) is not None
    assert scanner.get_job_result(name) is not None
    assert scanner.get_trial_config(name, "trial") is not None
    assert scanner.get_trial_result(name, "trial") is not None


def _assert_job_unavailable(scanner, name):
    assert scanner.list_trials(name) == []
    assert scanner.get_job_config(name) is None
    assert scanner.get_job_result(name) is None
    assert scanner.get_trial_config(name, "trial") is None
    assert scanner.get_trial_result(name, "trial") is None


_INVALID_NAMES = (
    "",
    ".",
    "..",
    "../secret",
    "../example",
    "/etc/passwd",
    "a/b",
    r"a\b",
    "\0",
    None,
    1,
)


def test_job_scanner_rejects_invalid_names(tmp_path):
    root = tmp_path / "jobs"
    trial_dir = _write_job_tree(root / "example")
    _write_job_tree(root / "a" / "b")
    shutil.copytree(trial_dir, root / "example" / "a" / "b")
    scanner = JobScanner(root)
    _assert_job_readable(scanner)

    for name in (*_INVALID_NAMES, str(root / "example")):
        _assert_job_unavailable(scanner, name)
    for name in (*_INVALID_NAMES, str(trial_dir)):
        assert scanner.get_trial_config("example", name) is None
        assert scanner.get_trial_result("example", name) is None


def test_job_scanner_ignores_symlinked_roots_and_directories(tmp_path):
    root = tmp_path / "jobs"
    trial_dir = _write_job_tree(root / "example")
    scanner = JobScanner(root)
    (root / "alias").symlink_to(root / "example", target_is_directory=True)
    (root / "example" / "alias").symlink_to(trial_dir, target_is_directory=True)
    assert scanner.list_jobs() == ["example"]
    _assert_job_readable(scanner)
    _assert_job_unavailable(scanner, "alias")
    assert scanner.get_trial_config("example", "alias") is None
    assert scanner.get_trial_result("example", "alias") is None

    link = tmp_path / "linked-jobs"
    link.symlink_to(root, target_is_directory=True)
    for unavailable_root in (link, tmp_path / "missing"):
        scanner = JobScanner(unavailable_root)
        assert scanner.list_jobs() == []
        _assert_job_unavailable(scanner, "example")


def _replace_with_symlink(path):
    backup = path.with_name(f"original-{path.name}")
    path.rename(backup)
    path.symlink_to(backup, target_is_directory=backup.is_dir())


def test_job_scanner_ignores_symlinked_markers(tmp_path):
    trial_dir = _write_job_tree(tmp_path / "example")
    scanner = JobScanner(tmp_path)
    _assert_job_readable(scanner)

    for directory in (trial_dir.parent, trial_dir):
        for name in ("config.json", "result.json"):
            _replace_with_symlink(directory / name)
    assert scanner.list_trials("example") == []
    assert scanner.get_job_config("example") is None
    assert scanner.get_job_result("example") is None
    assert scanner.get_trial_config("example", "trial") is None
    assert scanner.get_trial_result("example", "trial") is None

    (trial_dir / "config.json").unlink()
    assert scanner.list_trials("example") == []
    (trial_dir / "result.json").unlink()
    (trial_dir / "config.json").symlink_to(trial_dir / "original-config.json")
    assert scanner.list_trials("example") == []


def _write_task_tree(task_dir):
    task_dir.mkdir(parents=True)
    (task_dir / "task.toml").write_text('[metadata]\nlabel = "Example"\n')
    (task_dir / "instruction.md").write_text("Example instruction")
    (task_dir / "a").mkdir()
    (task_dir / "a" / "b").write_text("Nested file")
    for name in ("environment", "tests", "solution"):
        (task_dir / name).mkdir()
    (task_dir / "environment" / "docker-compose.yaml").write_text("services: {}")


def _assert_task_readable(scanner, name="example"):
    assert name in scanner.list_tasks()
    assert scanner.get_task_config(name) is not None
    assert scanner.get_instruction(name) == "Example instruction"
    assert scanner.get_file_content(name, "a/b") == "Nested file"
    assert scanner.get_task_paths_info(name) == {
        "has_instruction": True,
        "has_config": True,
        "has_environment": True,
        "has_tests": True,
        "has_solution": True,
        "has_docker_compose": True,
    }
    assert "a/b" in [entry["path"] for entry in scanner.list_files(name)]


def _assert_task_unavailable(scanner, name):
    assert scanner.get_task_config(name) is None
    assert scanner.get_instruction(name) is None
    assert scanner.get_file_content(name, "a/b") is None
    assert scanner.list_files(name) == []
    assert scanner.get_task_paths_info(name) == {
        "has_instruction": False,
        "has_config": False,
        "has_environment": False,
        "has_tests": False,
        "has_solution": False,
        "has_docker_compose": False,
    }


def test_task_scanner_rejects_invalid_names_and_file_paths(tmp_path):
    root = tmp_path / "tasks"
    task_dir = root / "example"
    _write_task_tree(task_dir)
    _write_task_tree(root / "a" / "b")
    scanner = TaskDefinitionScanner(root)
    _assert_task_readable(scanner)
    for name in (*_INVALID_NAMES, str(task_dir)):
        _assert_task_unavailable(scanner, name)
    for path in (
        "",
        ".",
        "..",
        "../secret",
        "/etc/passwd",
        "../example/instruction.md",
        "a/../instruction.md",
        "./instruction.md",
        "a//b",
        r"a\b",
        "\0",
        str(task_dir / "instruction.md"),
        "a",
    ):
        assert scanner.get_file_content("example", path) is None


def test_task_scanner_ignores_symlinked_roots_and_directories(tmp_path):
    root = tmp_path / "tasks"
    task_dir = root / "example"
    _write_task_tree(task_dir)
    (root / "alias").symlink_to(task_dir, target_is_directory=True)
    scanner = TaskDefinitionScanner(root)
    _assert_task_readable(scanner)
    assert scanner.list_tasks() == ["example"]
    _assert_task_unavailable(scanner, "alias")

    link = tmp_path / "linked-tasks"
    link.symlink_to(root, target_is_directory=True)
    for unavailable_root in (link, tmp_path / "missing"):
        scanner = TaskDefinitionScanner(unavailable_root)
        assert scanner.list_tasks() == []
        _assert_task_unavailable(scanner, "example")


def test_task_scanner_ignores_symlinked_files_and_parents(tmp_path):
    task_dir = tmp_path / "example"
    _write_task_tree(task_dir)
    scanner = TaskDefinitionScanner(tmp_path)
    _assert_task_readable(scanner)

    _replace_with_symlink(task_dir / "environment" / "docker-compose.yaml")
    assert not scanner.get_task_paths_info("example")["has_docker_compose"]
    for name in ("task.toml", "instruction.md", "environment", "tests", "solution"):
        _replace_with_symlink(task_dir / name)
    _replace_with_symlink(task_dir / "a" / "b")
    assert scanner.list_tasks() == []
    assert scanner.get_task_config("example") is None
    assert scanner.get_instruction("example") is None
    assert scanner.get_file_content("example", "a/b") is None
    assert not any(scanner.get_task_paths_info("example").values())
    paths = {entry["path"] for entry in scanner.list_files("example")}
    assert "a/original-b" in paths
    assert paths.isdisjoint(
        {"task.toml", "instruction.md", "environment", "tests", "solution", "a/b"}
    )
    _replace_with_symlink(task_dir / "a")
    assert scanner.get_file_content("example", "a/original-b") is None


@pytest.mark.skipif(
    not hasattr(os, "mkfifo") or not hasattr(signal, "SIGALRM"),
    reason="Requires POSIX FIFOs and alarms",
)
def test_scanners_ignore_fifos(tmp_path):
    job_root, task_root = tmp_path / "jobs", tmp_path / "tasks"
    trial_dir = _write_job_tree(job_root / "example")
    task_dir = task_root / "example"
    _write_task_tree(task_dir)
    job_scanner = JobScanner(job_root)
    task_scanner = TaskDefinitionScanner(task_root)
    _assert_job_readable(job_scanner)
    _assert_task_readable(task_scanner)

    for directory, names in (
        (trial_dir.parent, ("config.json", "result.json")),
        (trial_dir, ("config.json", "result.json")),
        (task_dir, ("task.toml", "instruction.md")),
        (task_dir / "a", ("b",)),
    ):
        for name in names:
            path = directory / name
            path.unlink()
            os.mkfifo(path)

    def fail_on_block(_signum, _frame):
        pytest.fail("Scanner blocked on a FIFO")

    previous_handler = signal.signal(signal.SIGALRM, fail_on_block)
    previous_timer = signal.setitimer(signal.ITIMER_REAL, 3)
    try:
        _assert_job_unavailable(job_scanner, "example")
        assert task_scanner.list_tasks() == []
        assert task_scanner.get_task_config("example") is None
        assert task_scanner.get_instruction("example") is None
        assert task_scanner.get_file_content("example", "a/b") is None
        paths_info = task_scanner.get_task_paths_info("example")
        assert not paths_info["has_config"]
        assert not paths_info["has_instruction"]
        paths = {entry["path"] for entry in task_scanner.list_files("example")}
        assert paths.isdisjoint({"task.toml", "instruction.md", "a/b"})
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        signal.setitimer(signal.ITIMER_REAL, *previous_timer)


def test_scanners_limit_file_size_and_require_utf8(tmp_path, monkeypatch):
    job_root, task_root = tmp_path / "jobs", tmp_path / "tasks"
    _write_job_tree(job_root / "example")
    task_dir = task_root / "example"
    _write_task_tree(task_dir)
    job_scanner = JobScanner(job_root)
    task_scanner = TaskDefinitionScanner(task_root)
    _assert_job_readable(job_scanner)
    _assert_task_readable(task_scanner)

    monkeypatch.setattr(scanner_module, "_MAX_SCANNER_FILE_BYTES", 4)
    assert job_scanner.get_job_config("example") is None
    assert job_scanner.get_job_result("example") is None
    assert job_scanner.get_trial_config("example", "trial") is None
    assert job_scanner.get_trial_result("example", "trial") is None
    assert task_scanner.get_task_config("example") is None
    assert task_scanner.get_instruction("example") is None
    assert task_scanner.get_file_content("example", "a/b") is None
    assert not task_scanner.get_task_paths_info("example")["has_config"]
    assert not task_scanner.get_task_paths_info("example")["has_instruction"]

    file_path = task_dir / "a" / "b"
    file_path.write_bytes("éé".encode("utf-8"))
    assert task_scanner.get_file_content("example", "a/b") == "éé"
    file_path.write_bytes("ééé".encode("utf-8"))
    assert task_scanner.get_file_content("example", "a/b") is None
    file_path.write_bytes(b"\xff")
    assert task_scanner.get_file_content("example", "a/b") is None


@pytest.mark.parametrize(
    ("linked_path", "expected"),
    [
        ("steps/first/instruction.md", "## Step 2: second\n\nSecond instruction"),
        ("steps/first", "## Step 2: second\n\nSecond instruction"),
        ("steps", None),
        ("task.toml", None),
    ],
)
def test_task_scanner_multistep_instructions(tmp_path, linked_path, expected):
    task_dir = tmp_path / "example"
    task_dir.mkdir()
    (task_dir / "task.toml").write_text(
        '[[steps]]\nname = "first"\n[[steps]]\nname = "second"\n'
    )
    for name, text in (
        ("first", "First instruction"),
        ("second", "Second instruction"),
    ):
        step_dir = task_dir / "steps" / name
        step_dir.mkdir(parents=True)
        (step_dir / "instruction.md").write_text(text + "\n")
    scanner = TaskDefinitionScanner(tmp_path)
    assert scanner.get_task_config("example") is not None
    assert scanner.get_task_paths_info("example")["has_instruction"]
    assert scanner.get_instruction("example") == (
        "## Step 1: first\n\nFirst instruction\n\n---\n\n"
        "## Step 2: second\n\nSecond instruction"
    )
    _replace_with_symlink(task_dir / linked_path)
    assert scanner.get_instruction("example") == expected
    if linked_path == "task.toml":
        assert not scanner.get_task_paths_info("example")["has_instruction"]


def test_task_scanner_file_listing_skips_loops_and_has_entry_cap(tmp_path, monkeypatch):
    task_dir = tmp_path / "example"
    task_dir.mkdir()
    for name in ("b", "a"):
        directory = task_dir / name
        directory.mkdir()
        for filename in ("2", "1"):
            (directory / filename).write_text(filename)
    (task_dir / "a" / "loop").symlink_to(task_dir, target_is_directory=True)
    scanner = TaskDefinitionScanner(tmp_path)
    files = scanner.list_files("example")
    assert [entry["path"] for entry in files] == [
        "a",
        "a/1",
        "a/2",
        "b",
        "b/1",
        "b/2",
    ]
    assert files[0] == {"path": "a", "name": "a", "is_dir": True, "size": None}
    assert files[1] == {"path": "a/1", "name": "1", "is_dir": False, "size": 1}

    monkeypatch.setattr(task_scanner_module, "_MAX_LIST_ENTRIES", 4)
    capped = scanner.list_files("example")
    assert 0 < len(capped) <= 4
    assert all(entry in files for entry in capped)
