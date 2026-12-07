import asyncio
import os
from collections.abc import Callable
from pathlib import Path

import pytest

import harbor.exec.executor as executor_module
from harbor.exec import Executor
from harbor.models.compile import CompileConfig, CompileInstruction
from harbor.models.exec import (
    ExecConfig,
    ExecJobConfig,
    ExecMapConfig,
    ExecReduceConfig,
    ExecReduceEnvironment,
    ExecReduceTaskConfig,
)
from harbor.models.job.config import JobConfig
from harbor.models.job.result import JobResult
from harbor.models.task.paths import TaskPaths
from harbor.models.trial.config import TaskConfig
from harbor.models.trial.result import TrialResult


class FakeJob:
    def __init__(self, config: JobConfig, result: JobResult):
        self.job_dir = config.jobs_dir / config.job_name
        self.result = result

    async def run(self) -> JobResult:
        return self.result


def _patch_job_create(
    monkeypatch: pytest.MonkeyPatch,
    results: list[JobResult],
) -> list[JobConfig]:
    captured_configs: list[JobConfig] = []

    async def fake_create(config: JobConfig) -> FakeJob:
        captured_configs.append(config)
        return FakeJob(config, results.pop(0))

    monkeypatch.setattr(executor_module.Job, "create", staticmethod(fake_create))
    return captured_configs


def _trial_result(trial_name: str, trial_dir: Path) -> TrialResult:
    return TrialResult.model_construct(
        trial_name=trial_name,
        trial_uri=trial_dir.resolve().as_uri(),
    )


def _executor() -> Executor:
    return Executor(
        ExecConfig(
            map=ExecMapConfig(
                compile=CompileConfig(
                    instructions=[CompileInstruction(text="Do it.")],
                ),
                job=ExecJobConfig(),
            )
        )
    )


@pytest.mark.asyncio
async def test_executor_compiles_map_tasks_and_runs_map_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    map_result = JobResult.model_construct(trial_results=[])
    captured_configs = _patch_job_create(monkeypatch, [map_result])

    config = ExecConfig(
        map=ExecMapConfig(
            compile=CompileConfig(
                output_dir=tmp_path / "map-tasks",
                instructions=[CompileInstruction(text="Write the answer.")],
            ),
            job=ExecJobConfig(
                job_name="map-job",
                jobs_dir=tmp_path / "jobs",
                quiet=True,
            ),
        )
    )

    result = await Executor(config).execute()

    assert result.map.job_result is map_result
    assert result.map.job_dir == tmp_path / "jobs" / "map-job"
    assert result.reduce is None
    assert len(result.map.task_dirs) == 1
    assert TaskPaths(result.map.task_dirs[0]).instruction_path.read_text() == (
        "Write the answer.\n"
    )
    assert captured_configs == [
        JobConfig(
            job_name="map-job",
            jobs_dir=tmp_path / "jobs",
            quiet=True,
            tasks=[TaskConfig(path=result.map.task_dirs[0])],
        )
    ]


@pytest.mark.asyncio
async def test_executor_stages_map_artifacts_into_reduce_task_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reduce_template_dir = tmp_path / "reduce-template"
    reduce_template_environment_dir = reduce_template_dir / "environment"
    reduce_template_environment_dir.mkdir(parents=True)
    (reduce_template_environment_dir / "keep.txt").write_text("template environment")
    reduce_template_artifacts_dir = reduce_template_environment_dir / "artifacts"
    reduce_template_artifacts_dir.mkdir()
    (reduce_template_artifacts_dir / "keep.txt").write_text("template artifacts")

    trial_dir = tmp_path / "map-job" / "map-trial"
    artifacts_dir = trial_dir / "artifacts"
    artifacts_dir.mkdir(parents=True)
    (artifacts_dir / "result.txt").write_text("map output")
    (artifacts_dir / "nested").mkdir()
    (artifacts_dir / "nested" / "result.txt").write_text("nested output")
    (reduce_template_artifacts_dir / "0001-map-trial").mkdir()
    (reduce_template_artifacts_dir / "0001-map-trial" / "old.txt").write_text("old")

    map_result = JobResult.model_construct(
        trial_results=[
            TrialResult.model_construct(
                trial_name="Map Trial",
                trial_uri=trial_dir.resolve().as_uri(),
            )
        ]
    )
    reduce_result = JobResult.model_construct(trial_results=[])
    captured_configs = _patch_job_create(monkeypatch, [map_result, reduce_result])

    config = ExecConfig(
        map=ExecMapConfig(
            compile=CompileConfig(
                output_dir=tmp_path / "map-tasks",
                artifacts=["/app/result.txt"],
                instructions=[CompileInstruction(text="Write the answer.")],
            ),
            job=ExecJobConfig(
                job_name="map-job",
                jobs_dir=tmp_path / "map-jobs",
            ),
        ),
        reduce=ExecReduceConfig(
            task=ExecReduceTaskConfig(
                task_name="reduce",
                output_dir=tmp_path / "reduce-tasks",
                task_template=reduce_template_dir,
                instruction=CompileInstruction(text="Summarize the artifacts."),
                artifacts=["/app/summary.txt"],
                environment=ExecReduceEnvironment(
                    docker_image="python:3.12",
                    workdir="/app",
                ),
            ),
            job=ExecJobConfig(
                job_name="reduce-job",
                jobs_dir=tmp_path / "reduce-jobs",
            ),
        ),
    )

    result = await Executor(config).execute()

    assert result.reduce is not None
    assert result.reduce.job_result is reduce_result
    assert result.reduce.job_dir == tmp_path / "reduce-jobs" / "reduce-job"
    assert len(result.reduce.task_dirs) == 1
    reduce_task_dir = result.reduce.task_dirs[0]
    reduce_paths = TaskPaths(reduce_task_dir)
    assert (
        reduce_paths.environment_dir / "keep.txt"
    ).read_text() == "template environment"
    assert (
        reduce_paths.environment_dir
        / executor_module.REDUCE_ARTIFACTS_DIRNAME
        / "keep.txt"
    ).read_text() == "template artifacts"
    assert (
        reduce_paths.environment_dir
        / executor_module.REDUCE_ARTIFACTS_DIRNAME
        / "0001-map-trial"
        / "result.txt"
    ).read_text() == "map output"
    staged = reduce_paths.environment_dir / "artifacts" / "0001-map-trial"
    assert (staged / "nested" / "result.txt").read_text() == "nested output"
    assert not (staged / "old.txt").exists()

    reduce_task_config = TaskConfig(path=reduce_task_dir)
    assert captured_configs[1] == JobConfig(
        job_name="reduce-job",
        jobs_dir=tmp_path / "reduce-jobs",
        tasks=[reduce_task_config],
    )


def test_executor_skips_map_trials_missing_artifacts(tmp_path: Path) -> None:
    present_trial_dir = tmp_path / "map-job" / "present-trial"
    present_artifacts_dir = present_trial_dir / "artifacts"
    present_artifacts_dir.mkdir(parents=True)
    (present_artifacts_dir / "result.txt").write_text("map output")

    missing_trial_dir = tmp_path / "map-job" / "missing-trial"
    missing_trial_dir.mkdir()

    destination_dir = tmp_path / "staged-artifacts"
    destination_dir.mkdir()

    _executor()._stage_map_artifacts(
        [
            _trial_result("Present Trial", present_trial_dir),
            _trial_result("Missing Trial", missing_trial_dir),
        ],
        destination_dir,
    )

    assert (destination_dir / "0001-present-trial" / "result.txt").read_text() == (
        "map output"
    )
    assert [path.name for path in destination_dir.iterdir()] == ["0001-present-trial"]


def test_executor_raises_when_all_map_trial_artifacts_are_missing(
    tmp_path: Path,
) -> None:
    first_trial_dir = tmp_path / "map-job" / "first-trial"
    second_trial_dir = tmp_path / "map-job" / "second-trial"
    first_trial_dir.mkdir(parents=True)
    second_trial_dir.mkdir()

    destination_dir = tmp_path / "staged-artifacts"
    destination_dir.mkdir()

    with pytest.raises(ValueError, match="no trial artifacts"):
        _executor()._stage_map_artifacts(
            [
                _trial_result("First Trial", first_trial_dir),
                _trial_result("Second Trial", second_trial_dir),
            ],
            destination_dir,
        )


class RecordingPlugin:
    events: list[tuple[str, object, str | None]] = []

    def __init__(self, label: str | None = None):
        self.label = label

    async def on_job_start(self, job) -> None:
        RecordingPlugin.events.append(("start", job.job_dir, self.label))

    async def on_job_end(self, job_result: JobResult) -> None:
        RecordingPlugin.events.append(("end", job_result, self.label))


@pytest.mark.asyncio
async def test_executor_attaches_plugins_around_map_and_reduce_jobs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    from harbor.cli.job_plugins import PluginConfig

    plugin_module = types.ModuleType("exec_recording_plugin")
    plugin_module.RecordingPlugin = RecordingPlugin
    monkeypatch.setitem(sys.modules, "exec_recording_plugin", plugin_module)
    monkeypatch.setattr(RecordingPlugin, "events", [])

    trial_dir = tmp_path / "map-job" / "map-trial"
    (trial_dir / "artifacts").mkdir(parents=True)
    (trial_dir / "artifacts" / "result.txt").write_text("map output")
    map_result = JobResult.model_construct(
        trial_results=[_trial_result("map-trial", trial_dir)]
    )
    reduce_result = JobResult.model_construct(trial_results=[])
    _patch_job_create(monkeypatch, [map_result, reduce_result])

    config = ExecConfig(
        map=ExecMapConfig(
            compile=CompileConfig(
                output_dir=tmp_path / "map-tasks",
                artifacts=["/app/result.txt"],
                instructions=[CompileInstruction(text="Write the answer.")],
            ),
            job=ExecJobConfig(job_name="map-job", jobs_dir=tmp_path / "jobs"),
        ),
        reduce=ExecReduceConfig(
            task=ExecReduceTaskConfig(
                output_dir=tmp_path / "reduce-tasks",
                instruction=CompileInstruction(text="Summarize."),
            ),
            job=ExecJobConfig(job_name="reduce-job", jobs_dir=tmp_path / "jobs"),
        ),
    )

    await Executor(
        config,
        plugin_configs=[
            PluginConfig(
                import_path="exec_recording_plugin:RecordingPlugin",
                kwargs={"label": "p"},
            )
        ],
    ).execute()

    assert RecordingPlugin.events == [
        ("start", tmp_path / "jobs" / "map-job", "p"),
        ("end", map_result, "p"),
        ("start", tmp_path / "jobs" / "reduce-job", "p"),
        ("end", reduce_result, "p"),
    ]


@pytest.mark.asyncio
async def test_executor_without_plugins_does_not_attach_any(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    map_result = JobResult.model_construct(trial_results=[])
    _patch_job_create(monkeypatch, [map_result])
    attached: list[object] = []

    async def fake_attach(job, plugin_configs):
        attached.extend(plugin_configs)
        return []

    monkeypatch.setattr(executor_module, "attach_job_plugins", fake_attach)

    result = await _executor_with_output(tmp_path).execute()

    assert result.map.job_result is map_result
    assert attached == []


def _executor_with_output(tmp_path: Path) -> Executor:
    return Executor(
        ExecConfig(
            map=ExecMapConfig(
                compile=CompileConfig(
                    output_dir=tmp_path / "map-tasks",
                    instructions=[CompileInstruction(text="Do it.")],
                ),
                job=ExecJobConfig(job_name="map-job", jobs_dir=tmp_path / "jobs"),
            )
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [RuntimeError("run failed"), asyncio.CancelledError()]
)
@pytest.mark.parametrize("has_partial", [False, True])
async def test_executor_finalizes_available_partial_result_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    has_partial: bool,
) -> None:
    partial = JobResult.model_construct(trial_results=[])
    finalized: list[JobResult] = []

    class FailedJob(FakeJob):
        async def run(self) -> JobResult:
            if has_partial:
                self._job_result = partial
            raise error

    async def create(config: JobConfig) -> FailedJob:
        return FailedJob(config, partial)

    async def finalize(plugins, result: JobResult) -> None:
        finalized.append(result)

    monkeypatch.setattr(executor_module.Job, "create", staticmethod(create))
    monkeypatch.setattr(executor_module, "finalize_job_plugins", finalize)
    executor = _executor_with_output(tmp_path)

    with pytest.raises(type(error)) as exc_info:
        await executor._run_job(executor.config.map.job, [tmp_path])

    assert exc_info.value is error
    assert finalized == ([partial] if has_partial else [])


@pytest.mark.parametrize(
    "uri",
    [
        "https://example.com/trial",
        "file:relative",
        "file:///trial/../other",
        "file:///trial/%2E%2e/other",
        "file:///trial/%00",
        "file:///trial/%7f",
        "file:///trial/\nname",
        "file:///trial/%5cname",
        "file:///trial?query",
        "file:///trial#fragment",
    ],
)
def test_executor_rejects_invalid_trial_uri(uri: str) -> None:
    with pytest.raises(ValueError):
        Executor._trial_dir_from_uri(uri)


def test_executor_accepts_network_file_uri() -> None:
    assert Executor._trial_dir_from_uri("file://server/share/trial") == Path(
        "//server/share/trial"
    )


def test_executor_accepts_trial_uri_with_parent_alias(tmp_path: Path) -> None:
    trial = tmp_path / "real-parent" / "trial"
    artifacts = trial / "artifacts"
    artifacts.mkdir(parents=True)
    (artifacts / "result.txt").write_text("map output")
    alias = tmp_path / "parent-alias"
    alias.symlink_to(trial.parent, target_is_directory=True)
    staged = tmp_path / "staged"
    staged.mkdir()
    result = TrialResult.model_construct(
        trial_name="Map Trial", trial_uri=(alias / "trial").as_uri()
    )
    _executor()._stage_map_artifacts([result], staged)
    assert (staged / "0001-map-trial" / "result.txt").read_text() == "map output"


def test_executor_accepts_local_trial_uri_with_spaces(tmp_path: Path) -> None:
    trial = tmp_path.resolve() / "Map Trial"
    assert Executor._trial_dir_from_uri(trial.as_uri()) == trial
    assert (
        Executor._trial_dir_from_uri(
            trial.as_uri().replace("file://", "file://localhost", 1)
        )
        == trial
    )


@pytest.mark.parametrize(
    "name",
    [".", "..", "../outside", "/absolute", "a\\b", "C:trial", "a\x00b", "a\x85b"],
)
def test_executor_rejects_unsafe_trial_names(tmp_path: Path, name: str) -> None:
    trial = tmp_path / "trial"
    (trial / "artifacts").mkdir(parents=True)
    staged = tmp_path / "staged"
    staged.mkdir()
    with pytest.raises(ValueError, match="Unsafe artifact name"):
        _executor()._stage_map_artifacts([_trial_result(name, trial)], staged)
    assert list(staged.iterdir()) == []


def _artifact_paths(
    tmp_path: Path, phase: str
) -> tuple[Path, Path, Path, Callable[[], None]]:
    if phase == "stage":
        trial = tmp_path / "trial"
        source = trial / "artifacts"
        target = tmp_path / "staged"
        destination = target / "0001-map-trial"
        source.mkdir(parents=True)
        target.mkdir()

        def copy() -> None:
            _executor()._stage_map_artifacts(
                [_trial_result("Map Trial", trial)], target
            )

    else:
        map_artifacts = tmp_path / "staged"
        source = map_artifacts / "0001-map-trial"
        reduce_task = tmp_path / "reduce-task"
        target = reduce_task / "environment" / "artifacts"
        destination = target / source.name
        source.mkdir(parents=True)
        target.mkdir(parents=True)

        def copy() -> None:
            _executor()._copy_map_artifacts_to_reduce_task(map_artifacts, [reduce_task])

    return source, target, destination, copy


@pytest.mark.parametrize("phase", ["stage", "reduce"])
@pytest.mark.parametrize(
    "kind", ["root_link", "nested_link", "broken_link", "cycle", "unsafe_name", "fifo"]
)
def test_executor_rejects_unsafe_artifact_entries(
    tmp_path: Path, phase: str, kind: str
) -> None:
    if kind == "fifo" and not hasattr(os, "mkfifo"):
        pytest.skip("Requires FIFO support")
    source, target, _, copy = _artifact_paths(tmp_path, phase)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("unchanged")
    if kind == "root_link":
        source.rmdir()
        source.symlink_to(outside, target_is_directory=True)
    else:
        nested = source / "nested"
        nested.mkdir()
        if kind == "nested_link":
            (nested / "link").symlink_to(outside, target_is_directory=True)
        elif kind == "cycle":
            (nested / "link").symlink_to(source, target_is_directory=True)
        elif kind == "broken_link":
            (nested / "link").symlink_to(outside / "missing")
        elif kind == "unsafe_name":
            (nested / "bad\nname").touch()
        else:
            os.mkfifo(nested / "pipe")

    with pytest.raises(ValueError):
        copy()

    assert (outside / "keep.txt").read_text() == "unchanged"
    assert not any(target.rglob("keep.txt"))


@pytest.mark.parametrize("phase", ["stage", "reduce"])
def test_executor_copies_safe_internal_artifact_symlinks(
    tmp_path: Path, phase: str
) -> None:
    source, _, destination, copy = _artifact_paths(tmp_path, phase)
    nested = source / "nested"
    nested.mkdir()
    result = nested / "result.txt"
    result.write_text("map output")
    (source / "file-alias").symlink_to(result.relative_to(source))
    (source / "directory-alias").symlink_to("nested", target_is_directory=True)

    copy()

    for artifact in [
        destination / "nested" / "result.txt",
        destination / "file-alias",
        destination / "directory-alias" / "result.txt",
    ]:
        assert artifact.read_text() == "map output"
        assert not artifact.is_symlink()
    assert not (destination / "directory-alias").is_symlink()


@pytest.mark.parametrize("phase", ["stage", "reduce"])
@pytest.mark.parametrize("redirect", ["root", "child"])
def test_executor_rejects_destination_symlinks(
    tmp_path: Path, phase: str, redirect: str
) -> None:
    source, target, destination, copy = _artifact_paths(tmp_path, phase)
    (source / "result.txt").write_text("map output")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("unchanged")
    if redirect == "root":
        target.rmdir()
        target.symlink_to(outside, target_is_directory=True)
    else:
        destination.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="symbolic links"):
        copy()

    assert [path.name for path in outside.iterdir()] == ["keep.txt"]
    assert (outside / "keep.txt").read_text() == "unchanged"


def test_executor_rejects_redirected_reduce_environment(tmp_path: Path) -> None:
    source, target, _, copy = _artifact_paths(tmp_path, "reduce")
    (source / "result.txt").write_text("map output")
    outside = tmp_path / "outside"
    outside.mkdir()
    target.rmdir()
    target.parent.rmdir()
    target.parent.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="symbolic links"):
        copy()

    assert list(outside.iterdir()) == []


def test_executor_rejects_redirected_map_staging_root(tmp_path: Path) -> None:
    source, target, _, copy = _artifact_paths(tmp_path, "reduce")
    outside = tmp_path / "outside"
    source.parent.rename(outside)
    source.parent.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic links"):
        copy()
    assert list(target.iterdir()) == []


def test_executor_rejects_unsafe_staged_directory_name(tmp_path: Path) -> None:
    source, target, _, copy = _artifact_paths(tmp_path, "reduce")
    source.rename(source.with_name("bad\nname"))
    with pytest.raises(ValueError, match="Unsafe artifact name"):
        copy()
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("phase", ["stage", "reduce"])
@pytest.mark.parametrize("limit", ["bytes", "entries", "depth"])
def test_executor_bounds_artifact_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str, limit: str
) -> None:
    source, _, _, copy = _artifact_paths(tmp_path, phase)
    if limit == "bytes":
        monkeypatch.setattr(executor_module, "MAX_STAGED_ARTIFACT_BYTES", 5)
        (source / "one.txt").write_bytes(b"123")
        (source / "two.txt").write_bytes(b"456")
        message = "byte limit"
    elif limit == "entries":
        monkeypatch.setattr(executor_module, "MAX_STAGED_ARTIFACT_ENTRIES", 2)
        (source / "one.txt").touch()
        (source / "two.txt").touch()
        message = "Too many"
    else:
        monkeypatch.setattr(executor_module, "MAX_STAGED_ARTIFACT_DEPTH", 1)
        (source / "nested").mkdir()
        message = "nesting limit"
    with pytest.raises(ValueError, match=message):
        copy()
