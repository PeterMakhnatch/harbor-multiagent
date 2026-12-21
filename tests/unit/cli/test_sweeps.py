import json
import os
import signal
import sys
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import yaml
from typer import BadParameter

from harbor.cli import sweeps as sweeps_module
from harbor.cli.sweeps import run_sweeps
from harbor.models.job.config import JobConfig


class _Jobs:
    def __init__(self):
        self.created: list[JobConfig] = []
        self.populate: Callable[[JobConfig, Path], None] | None = None

    async def create(self, config: JobConfig):
        self.created.append(config.model_copy(deep=True))
        job_dir = config.jobs_dir / config.job_name
        job_dir.mkdir(parents=True)

        async def run():
            if self.populate is not None:
                self.populate(config, job_dir)

        return SimpleNamespace(job_dir=job_dir, run=run)

    @property
    def task_batches(self) -> list[list[str]]:
        return [_task_names(config) for config in self.created]


@pytest.fixture
def jobs(monkeypatch):
    fake = _Jobs()
    monkeypatch.setattr("harbor.job.Job.create", fake.create)
    return fake


def _task_names(config: JobConfig) -> list[str]:
    return [task.get_task_id().get_name() for task in config.tasks]


def _config(tmp_path: Path, tasks: list[str], suffix: str = ".json") -> Path:
    config_path = tmp_path / f"config{suffix}"
    data = {
        "job_name": "job",
        "jobs_dir": str(tmp_path / "jobs"),
        "tasks": [{"path": str(tmp_path / name)} for name in tasks],
        "agents": [
            {"name": "nop", "kwargs": {"keep": "first"}},
            {"name": "nop", "kwargs": {"keep": "second"}},
        ],
    }
    for name in tasks:
        (tmp_path / name).mkdir(exist_ok=True)
    text = json.dumps(data) if suffix.lower() == ".json" else yaml.safe_dump(data)
    config_path.write_text(text)
    return config_path


def _hints(tmp_path: Path, hints: dict[str, str]) -> Path:
    path = tmp_path / "hints.json"
    path.write_text(json.dumps(hints))
    return path


def _trial(job_dir: Path, name: str, result: object) -> Path:
    trial_dir = job_dir / name
    trial_dir.mkdir()
    result_path = trial_dir / "result.json"
    result_path.write_text(json.dumps(result))
    return result_path


def _hint_options(tmp_path: Path, per_task: bool) -> dict[str, Path]:
    return {"hints_file": _hints(tmp_path, {"unused": "hint"})} if per_task else {}


@pytest.mark.parametrize("suffix", [".yml", ".yaml", ".json", ".YML", ".Yaml", ".JSON"])
def test_config_formats(tmp_path, jobs, suffix):
    config = _config(tmp_path, ["alpha", "beta"], suffix)
    run_sweeps(config, sweeps=1, trials_per_task=3)

    assert jobs.task_batches == [["alpha", "beta"]]
    assert jobs.created[0].n_attempts == 3


@pytest.mark.parametrize("content", ["- task\n", "null\n", "scalar\n", "true\n"])
def test_non_mapping_yaml_rejected_before_model_validation(
    tmp_path, jobs, monkeypatch, content
):
    config = tmp_path / "config.yaml"
    config.write_text(content)

    def unexpected_validation(*args, **kwargs):
        pytest.fail("Non-mapping YAML reached JobConfig.model_validate")

    monkeypatch.setattr(JobConfig, "model_validate", unexpected_validation)
    with pytest.raises((ValueError, BadParameter)):
        run_sweeps(config)

    assert jobs.created == []


@pytest.mark.parametrize("option", ["sweeps", "trials_per_task"])
@pytest.mark.parametrize("value", [0, -1, True, False, 1.0, 1.5, "2"])
def test_invalid_counts_fail_before_job_create(tmp_path, jobs, option, value):
    config = _config(tmp_path, ["alpha"])
    with pytest.raises((ValueError, BadParameter)):
        run_sweeps(config, **{option: value})

    assert jobs.created == []


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"export_repo_success": "org/s", "export_repo_failure": "org/f"},
        {"export_splits": False, "export_repo": "org/all"},
        {"export_splits": False, "export_repo_success": "org/s"},
        {"export_splits": False, "export_repo_failure": "org/f"},
    ],
)
def test_invalid_push_options_fail_before_job_create(tmp_path, jobs, options):
    config = _config(tmp_path, ["alpha"])
    with pytest.raises((ValueError, BadParameter)):
        run_sweeps(config, push=True, **options)

    assert jobs.created == []


def test_no_push_does_not_require_export_repo(tmp_path, jobs):
    config = _config(tmp_path, ["alpha"])
    run_sweeps(config, sweeps=1, export_splits=False, push=False)
    assert jobs.task_batches == [["alpha"]]


@pytest.mark.parametrize(
    "content",
    [
        None,
        b"{",
        b"[]",
        b"null",
        b'"hint"',
        b'{1: "hint"}',
        b'{"alpha": 1}',
        b'{"alpha": true}',
        b'{"alpha": null}',
        b'{"alpha": {}}',
        b'{"alpha": []}',
        b"\xff",
    ],
)
def test_invalid_explicit_hints_fail_before_job_create(tmp_path, jobs, content):
    config = _config(tmp_path, ["alpha"])
    hints = tmp_path / "hints.json"
    if content is not None:
        hints.write_bytes(content)

    with pytest.raises((ValueError, OSError, BadParameter)):
        run_sweeps(config, hints_file=hints)

    assert jobs.created == []


def test_per_task_hints_override_generic_hint_without_leaking(tmp_path, jobs):
    config = _config(tmp_path, ["alpha", "beta", "gamma"])
    hints = _hints(tmp_path, {"alpha": "task hint", "beta": ""})
    run_sweeps(config, sweeps=2, add_hint="generic", hints_file=hints)

    assert jobs.task_batches == [["alpha"], ["beta"], ["gamma"]] * 2
    for job, hint in zip(jobs.created, ["task hint", "", "generic"] * 2, strict=True):
        assert [agent.kwargs for agent in job.agents] == [
            {"keep": "first", "hint": hint},
            {"keep": "second", "hint": hint},
        ]


def test_grouped_empty_generic_hint_is_injected(tmp_path, jobs):
    config = _config(tmp_path, ["alpha", "beta"])
    run_sweeps(config, sweeps=1, add_hint="", hints_file=_hints(tmp_path, {}))

    assert jobs.task_batches == [["alpha", "beta"]]
    assert [agent.kwargs for agent in jobs.created[0].agents] == [
        {"keep": "first", "hint": ""},
        {"keep": "second", "hint": ""},
    ]


@pytest.mark.parametrize("per_task", [False, True], ids=["grouped", "per-task"])
def test_reward_selection_and_numeric_validation(tmp_path, jobs, per_task):
    successes = {
        "current-int": {"rewards": {"reward": 1}},
        "large-int": {"rewards": {"reward": 10**400}},
        "current-float": {"rewards": {"reward": 0.1}},
        "other-metric": {"rewards": {"zero": 0, "positive": 0.5}},
        "mixed-metrics": {"rewards": {"bad": "1", "positive": 1}},
        "preferred-positive": {"rewards": {"reward": 1, "other": -1}},
        "legacy": {"reward": 1.0},
        "empty-current": {"rewards": {}, "reward": 1},
        "null-current": {"rewards": None, "reward": 1},
    }
    failures = {
        "preferred-zero": {"rewards": {"reward": 0, "other": 1}},
        "preferred-invalid": {"rewards": {"reward": True, "other": 1}},
        "legacy-ignored": {"rewards": {"reward": 0}, "reward": 1},
        "other-legacy-ignored": {"rewards": {"quality": 0}, "reward": 1},
        "missing": {},
    }
    for name, value in {
        "zero": 0,
        "negative": -1,
        "large-negative-int": -(10**400),
        "bool": True,
        "false": False,
        "nan": float("nan"),
        "inf": float("inf"),
        "negative-inf": float("-inf"),
        "string": "1",
        "nonnumeric": "no",
        "list": [1],
        "object": {"x": 1},
        "null": None,
    }.items():
        failures[f"current-{name}"] = {"rewards": {"reward": value}}
        failures[f"metric-{name}"] = {"rewards": {"quality": value}}
        failures[f"legacy-{name}"] = {"reward": value}
    results = successes | failures
    config = _config(tmp_path, list(results))

    def populate(job_config, job_dir):
        if ".sweep-1" not in job_config.job_name:
            return
        for name in _task_names(job_config):
            _trial(
                job_dir,
                f"{name}__attempt1",
                {"task_name": name, "verifier_result": results[name]},
            )

    jobs.populate = populate
    run_sweeps(config, sweeps=2, **_hint_options(tmp_path, per_task))

    if per_task:
        assert jobs.task_batches == [[name] for name in [*results, *failures]]
    else:
        assert jobs.task_batches == [list(results), list(failures)]


@pytest.mark.parametrize("per_task", [False, True], ids=["grouped", "per-task"])
def test_task_name_validation_and_fallback(tmp_path, jobs, per_task):
    invalid_names = ["", None, True, 5, [], {}, ["alpha"]]
    names = ["missing", "explicit"] + [
        f"fallback-{i}" for i in range(len(invalid_names))
    ]
    config = _config(tmp_path, names)

    def populate(job_config, job_dir):
        for name in _task_names(job_config):
            result = {"verifier_result": {"rewards": {"reward": 1}}}
            trial_name = f"{name}__second__suffix"
            if name == "explicit":
                result["task_name"] = name
                trial_name = "unrelated__second"
            elif name.startswith("fallback-"):
                result["task_name"] = invalid_names[int(name.split("-")[1])]
            _trial(job_dir, f"{name}__first", {"verifier_result": {"reward": 0}})
            _trial(job_dir, trial_name, result)

    jobs.populate = populate
    run_sweeps(config, sweeps=2, **_hint_options(tmp_path, per_task))

    expected = [[name] for name in names] if per_task else [names]
    assert jobs.task_batches == expected


@pytest.mark.parametrize("per_task", [False, True], ids=["grouped", "per-task"])
def test_ignores_symlink_trial_directories_and_invalid_results(
    tmp_path, jobs, per_task
):
    names = [
        "symlink",
        "missing",
        "malformed",
        "list",
        "bad-verifier",
        "regular-file",
        "directory-result",
        "binary-result",
    ]
    config = _config(tmp_path, names)
    outside = tmp_path / "outside"
    outside.mkdir()
    _trial(
        outside, "target", {"task_name": "symlink", "verifier_result": {"reward": 1}}
    )

    def populate(job_config, job_dir):
        for name in _task_names(job_config):
            trial = job_dir / f"{name}__attempt"
            if name == "symlink":
                trial.symlink_to(outside / "target", target_is_directory=True)
            elif name == "regular-file":
                trial.write_text("not a directory")
            elif name == "missing":
                trial.mkdir()
            elif name == "malformed":
                trial.mkdir()
                (trial / "result.json").write_text("{broken")
            elif name == "list":
                _trial(job_dir, trial.name, [1])
            elif name == "directory-result":
                (trial / "result.json").mkdir(parents=True)
            elif name == "binary-result":
                trial.mkdir()
                (trial / "result.json").write_bytes(b"\xff")
            else:
                _trial(job_dir, trial.name, {"verifier_result": [1]})

    jobs.populate = populate
    run_sweeps(config, sweeps=2, **_hint_options(tmp_path, per_task))

    expected = [[name] for name in names] * 2 if per_task else [names, names]
    assert jobs.task_batches == expected


@contextmanager
def _fifo_deadline():
    def timeout(signum, frame):
        pytest.fail("run_sweeps blocked reading a FIFO")

    previous_handler = signal.signal(signal.SIGALRM, timeout)
    signal.setitimer(signal.ITIMER_REAL, 5)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)


@pytest.mark.parametrize("target", ["config", "hints"])
def test_directory_is_not_a_valid_input_file(tmp_path, jobs, target):
    config = _config(tmp_path, ["alpha"])
    path = config if target == "config" else tmp_path / "hints.json"
    path.unlink(missing_ok=True)
    path.mkdir()
    options = {"hints_file": path} if target == "hints" else {}

    with pytest.raises((ValueError, OSError, BadParameter)):
        run_sweeps(config, **options)

    assert jobs.created == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs required")
@pytest.mark.parametrize(
    "target", ["config", "hints", "grouped-result", "per-task-result"]
)
def test_fifo_paths_do_not_block(tmp_path, jobs, target):
    config = _config(tmp_path, ["alpha"])
    if target in {"config", "hints"}:
        fifo = config if target == "config" else tmp_path / "hints.json"
        fifo.unlink(missing_ok=True)
        os.mkfifo(fifo)
        options = {"hints_file": fifo} if target == "hints" else {}
        with _fifo_deadline(), pytest.raises((ValueError, OSError, BadParameter)):
            run_sweeps(config, **options)
        assert jobs.created == []
    else:

        def populate(job_config, job_dir):
            trial = job_dir / "alpha__fifo"
            trial.mkdir()
            os.mkfifo(trial / "result.json")

        jobs.populate = populate
        options = _hint_options(tmp_path, target == "per-task-result")
        with _fifo_deadline():
            run_sweeps(config, sweeps=2, **options)
        assert jobs.task_batches == [["alpha"], ["alpha"]]


def _pad_to(path: Path, size: int) -> None:
    current = path.stat().st_size
    assert current <= size
    with path.open("ab") as handle:
        handle.write(b" " * (size - current))


@pytest.mark.parametrize(
    "target", ["config", "hints", "grouped-result", "per-task-result"]
)
def test_oversized_valid_documents_are_not_consumed(
    tmp_path, jobs, monkeypatch, target
):
    limit = 1024
    monkeypatch.setattr(sweeps_module, "_MAX_FILE_BYTES", limit)
    config = _config(tmp_path, ["alpha"])
    if target in {"config", "hints"}:
        path = config if target == "config" else _hints(tmp_path, {"alpha": "hint"})
        _pad_to(path, limit + 1)
        options = {"hints_file": path} if target == "hints" else {}
        with pytest.raises((ValueError, OSError, BadParameter)):
            run_sweeps(config, **options)
        assert jobs.created == []
    else:

        def populate(job_config, job_dir):
            result = _trial(job_dir, "alpha__large", {"verifier_result": {"reward": 1}})
            _pad_to(result, limit + 1)

        jobs.populate = populate
        run_sweeps(
            config, sweeps=2, **_hint_options(tmp_path, target == "per-task-result")
        )
        assert jobs.task_batches == [["alpha"], ["alpha"]]


def test_documents_at_size_limit_are_accepted(tmp_path, jobs, monkeypatch):
    limit = 1024
    monkeypatch.setattr(sweeps_module, "_MAX_FILE_BYTES", limit)
    config = _config(tmp_path, ["alpha"])
    hints = _hints(tmp_path, {"alpha": "hint"})
    _pad_to(config, limit)
    _pad_to(hints, limit)

    def populate(job_config, job_dir):
        result = _trial(job_dir, "alpha__exact", {"verifier_result": {"reward": 1}})
        _pad_to(result, limit)

    jobs.populate = populate
    run_sweeps(config, sweeps=2, hints_file=hints)
    assert jobs.task_batches == [["alpha"]]
    assert jobs.created[0].agents[0].kwargs["hint"] == "hint"


@pytest.fixture
def fake_export(monkeypatch):
    exports = []
    pushes = {}
    datasets = ModuleType("datasets")

    class Dataset:
        def __init__(self, rows):
            self.rows = list(rows)

        def __len__(self):
            return len(self.rows)

        @classmethod
        def from_list(cls, rows):
            return cls(rows)

        def push_to_hub(self, repo):
            pushes[repo] = self.rows

    class DatasetDict(dict):
        def push_to_hub(self, repo):
            pushes[repo] = {split: ds.rows for split, ds in self.items()}

    def concatenate_datasets(parts):
        assert all(len(ds) > 0 for ds in parts), (
            "Empty datasets have a different schema"
        )
        return Dataset([row for ds in parts for row in ds.rows])

    datasets.Dataset = Dataset
    datasets.DatasetDict = DatasetDict
    datasets.concatenate_datasets = concatenate_datasets
    rows_by_sweep = {}

    def export_traces(job_dir, *, success_filter, **kwargs):
        assert kwargs["push"] is False
        exports.append((job_dir.name, success_filter))
        return Dataset(rows_by_sweep[job_dir.name][success_filter])

    monkeypatch.setattr("harbor.utils.traces_utils.export_traces", export_traces)
    monkeypatch.setitem(sys.modules, "datasets", datasets)
    return SimpleNamespace(rows=rows_by_sweep, exports=exports, pushes=pushes)


@pytest.mark.parametrize("empty_split", ["success", "failure"])
@pytest.mark.parametrize("export_splits", [True, False], ids=["splits", "separate"])
def test_export_skips_empty_datasets_and_preserves_rows(
    tmp_path, jobs, fake_export, empty_split, export_splits
):
    config = _config(tmp_path, ["alpha"])
    other_split = "failure" if empty_split == "success" else "success"
    fake_export.rows.update(
        {
            "job.sweep-1": {empty_split: [], other_split: ["other-1"]},
            "job.sweep-2": {empty_split: ["first"], other_split: []},
            "job.sweep-3": {empty_split: ["second"], other_split: ["other-3"]},
        }
    )
    run_sweeps(
        config,
        sweeps=3,
        push=True,
        export_splits=export_splits,
        export_repo="org/all" if export_splits else None,
        export_repo_success=None if export_splits else "org/success",
        export_repo_failure=None if export_splits else "org/failure",
    )

    assert jobs.task_batches == [["alpha"]] * 3
    assert fake_export.exports == [
        (f"job.sweep-{index}", split)
        for index in range(1, 4)
        for split in ("success", "failure")
    ]
    expected = {empty_split: ["first", "second"], other_split: ["other-1", "other-3"]}
    if export_splits:
        assert fake_export.pushes == {"org/all": expected}
    else:
        assert fake_export.pushes == {
            f"org/{split}": rows for split, rows in expected.items()
        }


@pytest.mark.parametrize("export_splits", [True, False], ids=["splits", "separate"])
def test_export_split_that_remains_empty(tmp_path, jobs, fake_export, export_splits):
    config = _config(tmp_path, ["alpha"])
    fake_export.rows.update(
        {
            "job.sweep-1": {"success": [], "failure": ["one"]},
            "job.sweep-2": {"success": [], "failure": ["two"]},
        }
    )
    run_sweeps(
        config,
        sweeps=2,
        push=True,
        export_splits=export_splits,
        export_repo="org/all" if export_splits else None,
        export_repo_success=None if export_splits else "org/success",
        export_repo_failure=None if export_splits else "org/failure",
    )

    expected = {"success": [], "failure": ["one", "two"]}
    if export_splits:
        assert fake_export.pushes == {"org/all": expected}
    else:
        assert fake_export.pushes == {"org/failure": ["one", "two"]}
