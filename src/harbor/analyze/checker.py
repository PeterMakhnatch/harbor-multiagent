"""Run `harbor check` as one or more self-contained Harbor tasks.

For each task under review, assembles an ephemeral wrapper task that runs an
agent against a copy of it, then reads back the structured result the verifier
validated against the rubric. All wrapper tasks run as a single Harbor job, so a
directory of tasks is checked concurrently. Reward 1.0 means a valid check was
produced.
"""

import heapq
import json
import os
import re
import shutil
import tempfile
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any

from harbor.analyze.models import (
    QualityCheckResult,
    Rubric,
    build_check_response_model,
    build_criteria_guidance,
    load_rubric,
)
from harbor.cli.quality_checker.models import CheckReport
from harbor.models.environment_type import EnvironmentType
from harbor.models.task.paths import TaskPaths
from harbor.models.task.task import Task
from harbor.models.trial.paths import TrialPaths

import harbor.analyze

PROMPTS_DIR = Path(harbor.analyze.__file__).parent / "prompts"
CHECK_TASK_TEMPLATE_DIR = Path(harbor.analyze.__file__).parent / "check-task-template"

RESULT_FILENAME = "check-result.json"
MULTI_AGENT_CHECK_RUBRIC_PATH = PROMPTS_DIR / "check-multiagent-rubric.toml"

_MAX_DISCOVERED = 64
_SEAT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")


@dataclass(frozen=True, slots=True)
class TaskArtifactLayout:
    """Seats and isolation-relevant files of a task; paths are task-relative."""

    is_multi_agent: bool
    seats: tuple[str, ...]
    seat_instructions: dict[str, str]
    compose_files: tuple[str, ...]
    dockerfiles: tuple[str, ...]
    verifier_environment_mode: str | None
    verifier_network_mode: str | None
    has_dockerignore: bool


async def run_checks(
    path: Path,
    agent: str = "claude-code",
    model: str = "claude-sonnet-4-6",
    rubric_path: Path | None = None,
    prompt_path: Path | None = None,
    environment: EnvironmentType = EnvironmentType.DOCKER,
    n_concurrent: int = 4,
    n_attempts: int = 1,
    job_name: str | None = None,
    jobs_dir: Path | None = None,
    agent_kwargs: dict[str, Any] | None = None,
    agent_env: dict[str, str] | None = None,
    environment_kwargs: dict[str, Any] | None = None,
    include_task_names: list[str] | None = None,
    exclude_task_names: list[str] | None = None,
    n_tasks: int | None = None,
    config_path: Path | None = None,
    quiet: bool = False,
) -> tuple[CheckReport, Path]:
    """Check a task directory (or a directory of task directories) as a Harbor job.

    Returns the report (one result per task) and the job directory, which holds
    each task's trial artifacts and a ``check_report.json``.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Path '{path}' does not exist")
    task_dirs = _resolve_task_dirs(
        path, include_task_names, exclude_task_names, n_tasks
    )

    rubric = load_rubric(rubric_path)
    response_model = build_check_response_model(rubric)
    template = (
        prompt_path.read_text()
        if prompt_path
        else (PROMPTS_DIR / "check.txt").read_text()
    )

    tmp = Path(tempfile.mkdtemp(prefix="harbor-check-"))
    try:
        task_name_by_wrapper: dict[str, str] = {}
        wrappers: list[Path] = []
        for task_dir in task_dirs:
            wrapper = assemble_check_task(
                task_dir=task_dir,
                rubric=rubric,
                template=template,
                output_schema=response_model.model_json_schema(),
                dest=tmp / f"check-{task_dir.resolve().name}",
            )
            wrappers.append(wrapper)
            task_name_by_wrapper[str(wrapper.resolve())] = task_dir.name

        return await _run_check_job(
            wrappers=wrappers,
            task_name_by_wrapper=task_name_by_wrapper,
            response_model=response_model,
            agent=agent,
            model=model,
            environment=environment,
            n_concurrent=n_concurrent,
            n_attempts=n_attempts,
            job_name=job_name,
            jobs_dir=jobs_dir,
            agent_kwargs=agent_kwargs,
            agent_env=agent_env,
            environment_kwargs=environment_kwargs,
            config_path=config_path,
            quiet=quiet,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _resolve_task_dirs(
    path: Path,
    include: list[str] | None,
    exclude: list[str] | None,
    n_tasks: int | None,
) -> list[Path]:
    """Resolve a path to task dirs: a single task, or a directory of task dirs."""
    if Task.is_valid_dir(path):
        return [path]
    if not path.is_dir():
        raise ValueError(
            f"'{path}' is not a valid task directory "
            f"(missing instruction.md, task.toml, or tests/) or a directory of tasks. "
            f"For trial analysis, use 'harbor analyze <trial-dir>' instead."
        )

    dirs = [d for d in sorted(path.iterdir()) if d.is_dir() and Task.is_valid_dir(d)]
    if include:
        dirs = [d for d in dirs if any(fnmatch(d.name, p) for p in include)]
    if exclude:
        dirs = [d for d in dirs if not any(fnmatch(d.name, p) for p in exclude)]
    if n_tasks is not None:
        dirs = dirs[:n_tasks]
    if not dirs:
        raise ValueError(f"No valid task directories found in '{path}'")
    return dirs


def _seat_names(value: Any) -> list[str]:
    """Seat names from a table keyed by seat, or a list of names or named tables."""
    items = value if isinstance(value, (dict, list)) else ()
    names = (item.get("name") if isinstance(item, dict) else item for item in items)
    return [name for name in names if isinstance(name, str)]


def discover_task_artifacts(task_dir: Path) -> TaskArtifactLayout:
    """Describe a task's seats and isolation files without validating the task.

    A missing or malformed task.toml yields no declared seats, and only files
    that resolve inside the task are reported.
    """
    root = task_dir.resolve()

    def contained(path: Path) -> bool:
        return path.is_file() and path.resolve().is_relative_to(root)

    def find(*patterns: str) -> tuple[str, ...]:
        found = (
            path.relative_to(task_dir).as_posix()
            for pattern in patterns
            for path in task_dir.glob(pattern)
            if contained(path)
        )
        return tuple(heapq.nsmallest(_MAX_DISCOVERED, found))

    config: dict[str, Any] = {}
    config_path = task_dir / "task.toml"
    if contained(config_path):
        try:
            config = tomllib.loads(config_path.read_text())
        except (OSError, ValueError):
            pass
    metadata = config.get("metadata")
    verifier = config.get("verifier")

    def verifier_mode(key: str) -> str | None:
        value = verifier.get(key) if isinstance(verifier, dict) else None
        return value if isinstance(value, str) else None

    # [agents.<service>] is this fork's seat table; the others are tolerated spellings.
    declared = (
        config.get("agents"),
        config.get("seats"),
        metadata.get("seats") if isinstance(metadata, dict) else None,
    )
    instructions = {
        PurePosixPath(file).parent.name: file for file in find("seats/*/instruction.md")
    }
    instructions |= {
        PurePosixPath(file).stem: file for file in find("instructions/*.md")
    }
    names = {*instructions, *(n for value in declared for n in _seat_names(value))}
    seats = tuple(heapq.nsmallest(_MAX_DISCOVERED, filter(_SEAT_NAME.fullmatch, names)))
    return TaskArtifactLayout(
        # A bare seat count of 1 declares a single-agent task.
        is_multi_agent=bool(seats) or any(v and v != 1 for v in declared),
        seats=seats,
        seat_instructions={s: instructions[s] for s in seats if s in instructions},
        compose_files=find(
            "environment/docker-compose*.yml", "environment/docker-compose*.yaml"
        ),
        dockerfiles=find(
            "environment/Dockerfile*", "environment/*/Dockerfile*", "tests/Dockerfile*"
        ),
        verifier_environment_mode=verifier_mode("environment_mode"),
        verifier_network_mode=verifier_mode("network_mode"),
        has_dockerignore=contained(task_dir / "environment" / ".dockerignore")
        or contained(task_dir / ".dockerignore"),
    )


def _render_multi_agent_section(layout: TaskArtifactLayout, task_path: str) -> str:
    """Point the reviewer at each seat's instruction and the isolation files."""

    def listed(files: tuple[str, ...]) -> str:
        return ", ".join(f"{task_path}/{file}" for file in files) or "none found"

    lines = [
        "<multi_agent_layout>",
        "This is a multi-seat task: several agents each work from their own seat. "
        "Review every seat's instruction and the files below, not only "
        "instruction.md.",
    ]
    for seat in layout.seats:
        instruction = layout.seat_instructions.get(seat)
        lines.append(
            f"- Seat {seat} instruction: {listed((instruction,) if instruction else ())}"
        )
    lines += [
        f"- Compose files: {listed(layout.compose_files)}",
        f"- Dockerfiles: {listed(layout.dockerfiles)}",
        f"- Verifier environment mode: {layout.verifier_environment_mode or 'not set'}",
        f"- Verifier network mode: {layout.verifier_network_mode or 'not set'}",
        f"- .dockerignore: {'present' if layout.has_dockerignore else 'missing'}",
        "</multi_agent_layout>",
    ]
    return "\n" + "\n".join(lines) + "\n"


def _validate_task_tree(
    task_dir: Path, max_depth: int = 64, max_entries: int = 1_000_000
) -> None:
    """Raise ValueError unless copytree, which follows symlinks, can stage the task.

    Rejects symlinks that are broken or resolve outside the task, directory
    symlinks that lead back into a directory being traversed, and trees past
    the depth or entry bounds. ``.git`` is skipped, as it is when copying.
    """
    root = task_dir.resolve()
    # (real directory, depth, real directories whose symlinks led here)
    stack: list[tuple[Path, int, tuple[Path, ...]]] = [(root, 0, ())]
    n_entries = 0
    while stack:
        directory, depth, crossed = stack.pop()
        if depth > max_depth:
            raise ValueError(
                f"Task '{task_dir}' nests deeper than {max_depth} directories."
            )
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name == ".git":
                    continue
                n_entries += 1
                if n_entries > max_entries:
                    raise ValueError(
                        f"Task '{task_dir}' has more than {max_entries} entries."
                    )
                if not entry.is_symlink():
                    if entry.is_dir(follow_symlinks=False):
                        stack.append((Path(entry.path), depth + 1, crossed))
                    continue
                link = os.path.relpath(entry.path, root)
                try:
                    target = Path(entry.path).resolve(strict=True)
                except (OSError, RuntimeError) as e:
                    raise ValueError(
                        f"Task '{task_dir}' has a broken symlink: {link}"
                    ) from e
                if not target.is_relative_to(root):
                    raise ValueError(
                        f"Task '{task_dir}' has a symlink that resolves outside "
                        f"the task: {link} -> {target}"
                    )
                if not target.is_dir():
                    continue
                if any(d.is_relative_to(target) for d in (*crossed, directory)):
                    raise ValueError(
                        f"Task '{task_dir}' has a directory symlink cycle: "
                        f"{link} -> {target}"
                    )
                stack.append((target, depth + 1, (*crossed, directory)))


def assemble_check_task(
    task_dir: Path,
    rubric: Rubric,
    template: str,
    output_schema: dict[str, Any],
    dest: Path,
) -> Path:
    """Assemble the wrapper task: a prebuilt-image task (no Dockerfile) that
    uploads the task under review to the workdir and validates the agent's result.
    """
    _validate_task_tree(task_dir)
    if dest.exists():
        shutil.rmtree(dest)
    paths = TaskPaths(dest)

    # The reviewed task is copied into environment/task/ and uploaded to the
    # sandbox at runtime (see task.toml); "task" is our own subdir convention.
    paths.environment_dir.mkdir(parents=True)
    review_dir = paths.environment_dir / "task"
    shutil.copytree(task_dir, review_dir, ignore=shutil.ignore_patterns(".git"))

    # The template dir is itself a task skeleton, so both sides go through
    # TaskPaths; only our own helpers (validate.py, criteria.json) are literals.
    template_paths = TaskPaths(CHECK_TASK_TEMPLATE_DIR)
    paths.tests_dir.mkdir()
    shutil.copy(template_paths.test_path, paths.test_path)
    shutil.copy(
        template_paths.tests_dir / "validate.py", paths.tests_dir / "validate.py"
    )
    (paths.tests_dir / "criteria.json").write_text(
        json.dumps([c.name for c in rubric.criteria], indent=2)
    )
    shutil.copy(template_paths.config_path, paths.config_path)

    workdir = (
        tomllib.loads(paths.config_path.read_text())
        .get("environment", {})
        .get("workdir")
        or "/"
    )
    task_path = str(PurePosixPath(workdir) / "task")

    layout = discover_task_artifacts(review_dir)
    section = (
        _render_multi_agent_section(layout, task_path) if layout.is_multi_agent else ""
    )
    rendered = template.format_map(
        defaultdict(
            str,
            file_tree=_build_file_tree(review_dir),
            criteria_guidance=build_criteria_guidance(rubric),
            task_path=task_path,
            multi_agent_section=section,
        )
    )
    if section and "{multi_agent_section}" not in template:
        rendered = f"{rendered.rstrip()}\n\n{section.strip()}"
    output_section = (
        (PROMPTS_DIR / "check-output.txt")
        .read_text()
        .format_map(
            defaultdict(
                str,
                result_filename=RESULT_FILENAME,
                output_schema=json.dumps(output_schema, indent=2),
            )
        )
    )
    paths.instruction_path.write_text(
        f"{rendered.rstrip()}\n\n{output_section.strip()}\n"
    )
    return dest


async def _run_check_job(
    wrappers: list[Path],
    task_name_by_wrapper: dict[str, str],
    response_model,
    agent: str,
    model: str,
    environment: EnvironmentType,
    n_concurrent: int,
    n_attempts: int,
    job_name: str | None,
    jobs_dir: Path | None,
    agent_kwargs: dict[str, Any] | None,
    agent_env: dict[str, str] | None,
    environment_kwargs: dict[str, Any] | None,
    config_path: Path | None,
    quiet: bool,
) -> tuple[CheckReport, Path]:
    """Run all wrapper tasks as one job; return (report, job_dir)."""
    from harbor.job import Job
    from harbor.models.trial.config import AgentConfig, EnvironmentConfig, TaskConfig

    config = _load_job_config(config_path)
    if jobs_dir is not None:
        config.jobs_dir = jobs_dir
    if job_name is not None:
        config.job_name = job_name
    config.n_concurrent_trials = n_concurrent
    config.n_attempts = n_attempts
    config.quiet = quiet
    config.agents = [
        AgentConfig(
            name=agent,
            model_name=model,
            kwargs=agent_kwargs or {},
            env=agent_env or {},
        )
    ]
    config.environment = EnvironmentConfig(
        type=environment, kwargs=environment_kwargs or {}
    )
    config.tasks = [TaskConfig(path=w) for w in wrappers]
    config.datasets = []

    job = await Job.create(config)
    job_result = await job.run()

    results: list[QualityCheckResult] = []
    for trial_result in job_result.trial_results:
        wrapper_path = trial_result.config.task.path
        key = str(wrapper_path.resolve()) if wrapper_path else ""
        task_name = task_name_by_wrapper.get(key, trial_result.trial_name)
        trial_dir = job.job_dir / trial_result.trial_name
        try:
            result = _extract_check_result(trial_result, trial_dir, response_model)
            result.task_name = task_name
        except (ValueError, RuntimeError) as e:
            result = QualityCheckResult(task_name=task_name, error=str(e))
        results.append(result)

    results.sort(key=lambda r: r.task_name or "")
    report = CheckReport(results=results)
    (job.job_dir / "check_report.json").write_text(report.model_dump_json(indent=2))
    return report, job.job_dir


def _load_job_config(config_path: Path | None):
    """Load a base JobConfig from a YAML/JSON file, or a fresh one."""
    from harbor.models.job.config import JobConfig

    if config_path is None:
        return JobConfig()
    import yaml

    data = yaml.safe_load(Path(config_path).read_text())
    return JobConfig.model_validate(data)


def _extract_check_result(
    trial_result, trial_dir: Path, response_model
) -> QualityCheckResult:
    """Read and validate the check result from a finished trial."""
    if trial_result.exception_info is not None:
        raise RuntimeError(
            f"Check trial failed with {trial_result.exception_info.exception_type}: "
            f"{trial_result.exception_info.exception_message}\n"
            f"Trial artifacts: {trial_dir}"
        )

    paths = TrialPaths(trial_dir)
    rewards = (
        trial_result.verifier_result.rewards if trial_result.verifier_result else None
    )
    result_path = paths.artifacts_dir / RESULT_FILENAME

    reward = (rewards or {}).get("reward")
    # bool is an int subclass (True == 1); only a numeric 1 is a passing reward.
    passed = (
        not isinstance(reward, bool)
        and reward == 1
        and getattr(trial_result, "reward_valid", True)
    )
    if not passed or not result_path.exists():
        reasons = (
            paths.test_stdout_path.read_text().strip()
            if paths.test_stdout_path.exists()
            else "no verifier output"
        )
        raise ValueError(
            f"Check agent did not produce a valid result.\n"
            f"Verifier output:\n{reasons}\n"
            f"Trial artifacts: {trial_dir}\n"
            f"Try again or use a more capable model (-m sonnet or -m opus)."
        )

    parsed = response_model.model_validate(json.loads(result_path.read_text()))
    _, _, _, cost_usd = trial_result.compute_token_cost_totals()
    return QualityCheckResult(checks=parsed.model_dump(), cost_usd=cost_usd)


def _build_file_tree(task_dir: Path) -> str:
    files = (
        path.relative_to(task_dir)
        for path in sorted(task_dir.rglob("*"))
        if path.is_file()
    )
    lines = [file.as_posix() for file in files if ".git" not in file.parts]
    return "\n".join(lines) if lines else "No files found"
