"""Run task annotation as one or more self-contained Harbor tasks."""

import json
import os
import re
import shutil
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from stat import S_IMODE, S_ISDIR, S_ISREG
from typing import Any

from pydantic import BaseModel

from harbor.models.environment_type import EnvironmentType
from harbor.models.task.config import TaskConfig as TaskDefinitionConfig
from harbor.models.task.paths import TaskPaths
from harbor.models.trial.paths import TrialPaths
from harbor.utils.path_safety import (
    validate_input_tree,
    validate_output_path,
    validated_download_path,
)

ANNOTATOR_DIR = Path(__file__).parent
ANNOTATE_PROMPT = (ANNOTATOR_DIR / "annotate-task.md").read_text()
ANNOTATE_TASK_TEMPLATE_DIR = ANNOTATOR_DIR / "annotate-task-template"
ANNOTATE_RESULT_FILENAME = "annotate-result.json"
_MAX_TEXT_BYTES = 4 * 1024 * 1024


class AnnotateOutput(BaseModel):
    readme: str
    description: str


@dataclass
class AnnotateResult:
    annotated: int = 0
    skipped: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)
    job_dir: Path | None = None


def _validate_arg(name: str, value: str) -> None:
    if not value or any(c.isspace() or not c.isprintable() for c in value):
        raise ValueError(f"{name} must not be empty or contain whitespace or controls")


def _validate_job_name(value: str) -> None:
    _validate_arg("job_name", value)
    if (
        value in {".", ".."}
        or any(c in value for c in "/\\")
        or PureWindowsPath(value).drive
    ):
        raise ValueError("job_name must be a single directory name")


def _checked_file(
    path: Path,
    root: Path,
    *,
    optional: bool = False,
    max_bytes: int | None = _MAX_TEXT_BYTES,
) -> os.stat_result | None:
    if root.is_symlink() or path.is_symlink():
        raise ValueError(f"Symbolic links are not allowed: {path}")
    validate_output_path(path, root)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return None
        raise
    if not S_ISREG(info.st_mode):
        raise ValueError(f"Expected a regular file: {path}")
    if max_bytes is not None and info.st_size > max_bytes:
        raise ValueError(f"Expected a regular file of at most 4 MiB: {path}")
    return info


def _read_text(path: Path, root: Path) -> str:
    _checked_file(path, root)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f"Expected a regular file: {path}")
        data = stream.read(_MAX_TEXT_BYTES + 1)
    if len(data) > _MAX_TEXT_BYTES:
        raise ValueError(f"Expected a file of at most 4 MiB: {path}")
    return data.decode("utf-8")


def _read_optional_text(path: Path, root: Path) -> str | None:
    try:
        return _read_text(path, root)
    except FileNotFoundError:
        return None


def _exclude_task_entry(path: Path, root: Path) -> bool:
    if path != root and path.name == ".git":
        return True
    mode = path.stat().st_mode
    if not (S_ISDIR(mode) or S_ISREG(mode)):
        raise ValueError(f"Expected a regular file or directory: {path}")
    return False


def _validate_task_inputs(task_dir: Path) -> None:
    paths = TaskPaths(task_dir)
    config = _read_text(paths.config_path, task_dir)
    definition = TaskDefinitionConfig.model_validate_toml(config)
    _checked_file(
        paths.instruction_path,
        task_dir,
        optional=bool(definition.steps or definition.agents),
    )
    for step in definition.steps or []:
        _checked_file(paths.step_instruction_path(step.name), task_dir)
    for seat in definition.agents:
        _checked_file(paths.seat_instruction_path(seat), task_dir)
    validate_input_tree(
        task_dir, task_dir, exclude=lambda path: _exclude_task_entry(path, task_dir)
    )


def _replace_text(path: Path, text: str, info: os.stat_result | None) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        pending = Path(tmp) / path.name
        pending.write_text(text, encoding="utf-8")
        if info is not None:
            pending.chmod(S_IMODE(info.st_mode))
        pending.replace(path)


class Annotator:
    def __init__(
        self,
        task_dirs: list[Path],
        n_concurrent: int = 4,
        agent: str = "claude-code",
        model: str = "claude-sonnet-4-6",
        environment: EnvironmentType = EnvironmentType.DOCKER,
        n_attempts: int = 1,
        job_name: str | None = None,
        jobs_dir: Path | None = None,
        agent_kwargs: dict[str, Any] | None = None,
        agent_env: dict[str, str] | None = None,
        environment_kwargs: dict[str, Any] | None = None,
        config_path: Path | None = None,
        quiet: bool = False,
        overwrite: bool = False,
    ):
        if n_concurrent < 1:
            raise ValueError("n_concurrent must be at least 1")
        if n_attempts < 1:
            raise ValueError("n_attempts must be at least 1")
        _validate_arg("agent", agent)
        _validate_arg("model", model)
        if job_name is not None:
            _validate_job_name(job_name)
        for key, value in (agent_env or {}).items():
            _validate_arg("agent_env key", key)
            if "=" in key:
                raise ValueError("agent_env keys must not contain '='")
            if "\x00" in value:
                raise ValueError("agent_env values must not contain NUL")
        self.task_dirs = task_dirs
        self.n_concurrent = n_concurrent
        self.agent = agent
        self.model = model
        self.environment = environment
        self.n_attempts = n_attempts
        self.job_name = job_name
        self.jobs_dir = jobs_dir
        self.agent_kwargs = agent_kwargs or {}
        self.agent_env = agent_env or {}
        self.environment_kwargs = environment_kwargs or {}
        self.config_path = config_path
        self.quiet = quiet
        self.overwrite = overwrite

    async def run(self) -> AnnotateResult:
        result = AnnotateResult()
        task_dirs = []
        for task_dir in self.task_dirs:
            if (task_dir / "README.md").exists() and not self.overwrite:
                result.skipped += 1
            else:
                task_dirs.append(task_dir.resolve())

        if not task_dirs:
            return result

        with tempfile.TemporaryDirectory(prefix="harbor-annotate-") as tmp:
            source_task_by_wrapper: dict[str, Path] = {}
            wrappers: list[Path] = []
            output_schema = AnnotateOutput.model_json_schema()
            for index, task_dir in enumerate(task_dirs):
                safe_name = re.sub(r"[^a-zA-Z0-9_-]", "-", task_dir.name)[:64]
                wrapper = assemble_annotate_task(
                    task_dir=task_dir,
                    output_schema=output_schema,
                    dest=Path(tmp) / f"annotate-{index}-{safe_name}",
                )
                wrappers.append(wrapper)
                source_task_by_wrapper[str(wrapper.resolve())] = task_dir

            job_result = await _run_annotate_job(
                wrappers=wrappers,
                source_task_by_wrapper=source_task_by_wrapper,
                agent=self.agent,
                model=self.model,
                environment=self.environment,
                n_concurrent=self.n_concurrent,
                n_attempts=self.n_attempts,
                job_name=self.job_name,
                jobs_dir=self.jobs_dir,
                agent_kwargs=self.agent_kwargs,
                agent_env=self.agent_env,
                environment_kwargs=self.environment_kwargs,
                config_path=self.config_path,
                quiet=self.quiet,
            )
            result.annotated += job_result.annotated
            result.failed += job_result.failed
            result.errors.extend(job_result.errors)
            result.job_dir = job_result.job_dir
            return result


def assemble_annotate_task(
    task_dir: Path,
    output_schema: dict[str, Any],
    dest: Path,
) -> Path:
    task_dir = task_dir.resolve()
    resolved_dest = dest.resolve()
    if resolved_dest.is_relative_to(task_dir) or task_dir.is_relative_to(resolved_dest):
        raise ValueError("Source task and wrapper destination must not overlap")
    _validate_task_inputs(task_dir)
    if dest.exists():
        shutil.rmtree(dest)
    paths = TaskPaths(dest)

    paths.environment_dir.mkdir(parents=True)
    review_dir = paths.environment_dir / "task"
    shutil.copytree(task_dir, review_dir, ignore=shutil.ignore_patterns(".git"))

    template_paths = TaskPaths(ANNOTATE_TASK_TEMPLATE_DIR)
    paths.tests_dir.mkdir()
    shutil.copy(template_paths.test_path, paths.test_path)
    shutil.copy(
        template_paths.tests_dir / "validate.py", paths.tests_dir / "validate.py"
    )
    shutil.copy(template_paths.config_path, paths.config_path)

    workdir = (
        tomllib.loads(paths.config_path.read_text())
        .get("environment", {})
        .get("workdir")
        or "/"
    )
    task_path = str(PurePosixPath(workdir) / "task")
    rendered = ANNOTATE_PROMPT.format(
        task_path=task_path,
        file_tree=_build_file_tree(review_dir),
        result_filename=ANNOTATE_RESULT_FILENAME,
        output_schema=json.dumps(output_schema, indent=2),
    )
    paths.instruction_path.write_text(f"{rendered.rstrip()}\n")
    return dest


async def _run_annotate_job(
    wrappers: list[Path],
    source_task_by_wrapper: dict[str, Path],
    agent: str,
    model: str,
    environment: EnvironmentType,
    n_concurrent: int,
    n_attempts: int,
    job_name: str | None,
    jobs_dir: Path | None,
    agent_kwargs: dict[str, Any],
    agent_env: dict[str, str],
    environment_kwargs: dict[str, Any],
    config_path: Path | None,
    quiet: bool,
) -> AnnotateResult:
    from harbor.job import Job
    from harbor.models.trial.config import AgentConfig, EnvironmentConfig, TaskConfig

    config = _load_job_config(config_path)
    if jobs_dir is not None:
        config.jobs_dir = jobs_dir
    _validate_job_name(config.job_name if job_name is None else job_name)
    if job_name is not None:
        config.job_name = job_name
    config.n_concurrent_trials = n_concurrent
    config.n_attempts = n_attempts
    config.quiet = quiet
    config.agents = [
        AgentConfig(
            name=agent,
            model_name=model,
            kwargs=agent_kwargs,
            env=agent_env,
        )
    ]
    config.environment = EnvironmentConfig(type=environment, kwargs=environment_kwargs)
    config.tasks = [TaskConfig(path=w) for w in wrappers]
    config.datasets = []

    job = await Job.create(config)
    harbor_result = await job.run()

    result = AnnotateResult(job_dir=job.job_dir)
    for trial_result in harbor_result.trial_results:
        wrapper_path = trial_result.config.task.path
        key = str(wrapper_path.resolve()) if wrapper_path else ""
        source_task_dir = source_task_by_wrapper.get(key)
        task_name = source_task_dir.name if source_task_dir else trial_result.trial_name
        try:
            if job.job_dir.is_symlink():
                raise ValueError("Job directory must not be a symbolic link")
            trial_dir = validated_download_path(job.job_dir, trial_result.trial_name)
            output = _extract_annotate_result(trial_result, trial_dir)
            if source_task_dir is None:
                raise RuntimeError("Could not map wrapper task to source task")
            _write_results(source_task_dir, output)
            result.annotated += 1
        except (OSError, ValueError, RuntimeError) as e:
            result.failed += 1
            result.errors.append(f"{task_name}: {e}")

    return result


def _load_job_config(config_path: Path | None):
    from harbor.models.job.config import JobConfig

    if config_path is None:
        return JobConfig()
    import yaml

    config_text = _read_text(config_path, config_path.parent)
    data = yaml.safe_load(config_text)
    return JobConfig.model_validate(data)


def _extract_annotate_result(trial_result, trial_dir: Path) -> AnnotateOutput:
    if trial_result.exception_info is not None:
        raise RuntimeError(
            f"Annotate trial failed with {trial_result.exception_info.exception_type}: "
            f"{trial_result.exception_info.exception_message}\n"
            f"Trial artifacts: {trial_dir}"
        )

    paths = TrialPaths(trial_dir)
    rewards = (
        trial_result.verifier_result.rewards if trial_result.verifier_result else None
    )
    result_path = paths.artifacts_dir / ANNOTATE_RESULT_FILENAME
    output = (
        _read_optional_text(result_path, trial_dir)
        if (rewards or {}).get("reward") == 1
        else None
    )
    if output is None:
        stdout = _read_optional_text(paths.test_stdout_path, trial_dir)
        reasons = stdout.strip() if stdout is not None else "no verifier output"
        raise ValueError(
            "Annotate agent did not produce a valid result.\n"
            f"Verifier output:\n{reasons}\n"
            f"Trial artifacts: {trial_dir}\n"
            f"Try again or use a more capable model (-m claude-sonnet-4-6)."
        )

    return AnnotateOutput.model_validate(json.loads(output))


def _write_results(task_dir: Path, output: AnnotateOutput) -> None:
    config_path = task_dir / "task.toml"
    readme_path = task_dir / "README.md"
    readme_info = _checked_file(readme_path, task_dir, optional=True, max_bytes=None)
    config_text = _read_text(config_path, task_dir)
    config = TaskDefinitionConfig.model_validate_toml(config_text)
    config_info = _checked_file(config_path, task_dir)
    if config.task is not None:
        config.task.description = output.description
        _replace_text(config_path, config.model_dump_toml(), config_info)
    _replace_text(readme_path, output.readme, readme_info)


def _build_file_tree(task_dir: Path) -> str:
    lines = [
        path.relative_to(task_dir).as_posix()
        for path in sorted(task_dir.rglob("*"))
        if path.is_file()
    ]
    return "\n".join(lines) if lines else "No files found"
