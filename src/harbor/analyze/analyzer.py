import json
import os
import re
import shutil
import tempfile
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import Any

from harbor.analyze.models import (
    AnalyzeReport,
    AnalyzeReportResult,
    AnalyzeResult,
    Rubric,
    build_analyze_response_model,
    build_criteria_guidance,
    load_rubric,
)
from harbor.models.environment_type import EnvironmentType
from harbor.models.task.paths import TaskPaths
from harbor.models.trial.paths import TrialPaths
from harbor.models.trial.result import TrialResult

import harbor.analyze

PROMPTS_DIR = Path(__file__).parent / "prompts"
DEFAULT_RUBRIC_PATH = PROMPTS_DIR / "analyze-rubric.toml"
MULTI_AGENT_RUBRIC_PATH = PROMPTS_DIR / "analyze-multiagent-rubric.toml"
ANALYZE_TASK_TEMPLATE_DIR = (
    Path(harbor.analyze.__file__).parent / "analyze-task-template"
)

ANALYZE_RESULT_FILENAME = "analysis.json"

_TASK_SKIP_NAMES = (".git",)
# a prior run's analysis is skipped so the agent can't read its own output
_TRIAL_SKIP_NAMES = (".git", "analysis.json", "analysis.md")
_MAX_STAGE_ENTRIES = 1_000_000
_MAX_STAGE_DEPTH = 64
_MAX_DISCOVERY_ENTRIES = 2_000
_MAX_DISCOVERY_DEPTH = 6
_SEAT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SEAT_TRAJECTORY_TEMPLATES = (
    "seats/{seat}/trajectory.json",
    "seats/{seat}/agent/trajectory.json",
    "agent/{seat}/trajectory.json",
)
_SEAT_INSTRUCTION_TEMPLATES = ("seats/{seat}/instruction.md", "instructions/{seat}.md")
_GRADING_FILENAMES = frozenset({"reward.json", "reward.txt", "test-stdout.txt"})


def _is_trial_dir(path: Path) -> bool:
    return (path / "trial.log").exists()


def _is_job_dir(path: Path) -> bool:
    return (path / "job.log").exists()


def _get_trial_dirs(
    job_dir: Path,
    filter_passing: bool | None = None,
) -> list[Path]:
    """Get trial directories from a job dir, optionally filtering by reward.

    Args:
        filter_passing: If True, only passing trials (reward=1.0).
            If False, only failing trials. If None, all trials.
    """
    trial_dirs = sorted(d for d in job_dir.iterdir() if d.is_dir() and _is_trial_dir(d))

    if filter_passing is None:
        return trial_dirs

    filtered = []
    for trial_dir in trial_dirs:
        try:
            text = (trial_dir / "result.json").read_text()
            result = TrialResult.model_validate_json(text)
            is_passing = _has_reward_one(json.loads(text)) and result.reward_valid

            if filter_passing and is_passing:
                filtered.append(trial_dir)
            elif not filter_passing and not is_passing:
                filtered.append(trial_dir)
        except Exception:
            if not filter_passing:
                filtered.append(trial_dir)

    return filtered


def _has_reward_one(result_json: dict[str, Any]) -> bool:
    """True when result.json records a numeric reward of exactly 1.

    Reads the raw JSON because model validation coerces ``true`` to ``1.0``.
    """
    rewards = (result_json.get("verifier_result") or {}).get("rewards")
    if not isinstance(rewards, dict) or not rewards:
        return False
    value = next(iter(rewards.values())) if len(rewards) == 1 else rewards.get("reward")
    return isinstance(value, int | float) and not isinstance(value, bool) and value == 1


def _extract_task_dir(trial_dir: Path) -> Path | None:
    """Extract task directory from trial's config in result.json."""
    try:
        result = TrialResult.model_validate_json(
            (trial_dir / "result.json").read_text()
        )
        if result.config and result.config.task:
            return result.config.task.get_task_id().get_local_path()
    except Exception:
        pass
    return None


async def run_analyze(
    path: Path,
    agent: str = "claude-code",
    model: str = "claude-haiku-4-5",
    rubric_path: Path | None = None,
    prompt_path: Path | None = None,
    environment: EnvironmentType = EnvironmentType.DOCKER,
    n_concurrent: int = 4,
    n_attempts: int = 1,
    filter_passing: bool | None = None,
    job_name: str | None = None,
    jobs_dir: Path | None = None,
    agent_kwargs: dict[str, Any] | None = None,
    agent_env: dict[str, str] | None = None,
    environment_kwargs: dict[str, Any] | None = None,
    n_trials: int | None = None,
    config_path: Path | None = None,
    quiet: bool = False,
) -> tuple[AnalyzeReport, Path]:
    """Analyze a trial directory (or a job directory of trials) as a Harbor job.

    Each trial is analyzed by an agent running against an uploaded copy of it (and
    of its task, when available locally). All wrapper tasks run as a single Harbor
    job, so a job directory of trials is analyzed concurrently. Reward 1.0 means a
    valid analysis was produced.

    Returns the report (one result per trial) and the job directory, which holds
    each trial's analysis artifacts and a top-level ``analysis.json``.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Path '{path}' does not exist")
    trial_dirs = _resolve_trial_dirs(path, filter_passing, n_trials)

    rubric = load_rubric(rubric_path or DEFAULT_RUBRIC_PATH)
    response_model = build_analyze_response_model(rubric)
    template = (
        prompt_path.read_text()
        if prompt_path
        else (PROMPTS_DIR / "analyze.txt").read_text()
    )

    tmp = Path(tempfile.mkdtemp(prefix="harbor-analyze-"))
    try:
        source_trial_by_wrapper: dict[str, Path] = {}
        wrappers: list[Path] = []
        for trial_dir in trial_dirs:
            task_dir = _extract_task_dir(trial_dir)
            wrapper = assemble_analyze_task(
                trial_dir=trial_dir,
                task_dir=task_dir if task_dir and task_dir.exists() else None,
                rubric=rubric,
                template=template,
                output_schema=response_model.model_json_schema(),
                dest=tmp / f"analyze-{trial_dir.resolve().name}",
            )
            wrappers.append(wrapper)
            source_trial_by_wrapper[str(wrapper.resolve())] = trial_dir

        return await _run_analyze_job(
            wrappers=wrappers,
            source_trial_by_wrapper=source_trial_by_wrapper,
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


def _resolve_trial_dirs(
    path: Path,
    filter_passing: bool | None,
    n_trials: int | None,
) -> list[Path]:
    """Resolve a path to trial dirs: a single trial, or a job dir of trials."""
    if _is_trial_dir(path):
        return [path]
    if not _is_job_dir(path):
        raise ValueError(
            f"'{path}' is not a trial directory (no trial.log) or job directory "
            f"(no job.log). For task quality checks, use 'harbor check <task-dir>' "
            f"instead."
        )

    dirs = _get_trial_dirs(path, filter_passing=filter_passing)
    if n_trials is not None:
        dirs = dirs[:n_trials]
    if not dirs:
        qualifier = (
            "passing "
            if filter_passing is True
            else "failing "
            if filter_passing is False
            else ""
        )
        raise ValueError(f"No {qualifier}trial directories found in '{path}'")
    return dirs


@dataclass(frozen=True, slots=True)
class TrialArtifactLayout:
    """Analysis-relevant artifacts of a trial; paths are POSIX, relative to it."""

    is_multi_agent: bool
    seats: tuple[str, ...]
    seat_trajectories: dict[str, str]
    service_streams: tuple[str, ...]
    grading_paths: tuple[str, ...]
    has_root_trajectory: bool
    has_verifier_stdout: bool
    has_exception: bool


def _resolves_inside(path: Path, resolved_root: Path) -> bool:
    """True when ``path`` exists and, through any symlinks, stays inside the root."""
    try:
        return path.resolve(strict=True).is_relative_to(resolved_root)
    except (OSError, RuntimeError):
        return False


def _safe_file(root: Path, resolved_root: Path, rel: str) -> str | None:
    """Normalized ``rel`` when it names a file that stays inside ``root``."""
    pure = PurePosixPath(rel)
    if not pure.parts or pure.is_absolute() or ".." in pure.parts:
        return None
    path = root / pure
    if rel.isprintable() and _resolves_inside(path, resolved_root) and path.is_file():
        return pure.as_posix()
    return None


def _list_dir(root: Path, resolved_root: Path, rel: str) -> list[Path]:
    """Sorted, capped children of ``root/rel`` when it is a directory inside root."""
    directory = root / rel
    if not _resolves_inside(directory, resolved_root):
        return []
    try:
        return sorted(islice(directory.iterdir(), _MAX_DISCOVERY_ENTRIES))
    except OSError:
        return []


def _walk_files(root: Path, resolved_root: Path, start: str) -> list[str]:
    """Bounded iterative walk of ``root/start``; root-relative paths of its files."""
    found: list[str] = []
    stack = [(start, 0)]
    budget = _MAX_DISCOVERY_ENTRIES
    while stack and budget > 0:
        rel_dir, depth = stack.pop()
        for child in _list_dir(root, resolved_root, rel_dir):
            budget -= 1
            rel = f"{rel_dir}/{child.name}"
            if rel == "system/snapshots" or not rel.isprintable():
                continue
            if not _resolves_inside(child, resolved_root):
                continue
            if child.is_file():
                found.append(rel)
            elif child.is_dir() and depth < _MAX_DISCOVERY_DEPTH:
                stack.append((rel, depth + 1))
    return sorted(found)


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _declared_seats(result: dict[str, Any]) -> dict[str, str | None]:
    """Seat names, with any declared trajectory path, recorded in result.json.

    Reads SeatsTrial ``seat_results`` and AgentSystem ``system_result.agents`` /
    ``system_info.agents``, given as a mapping or a list of names or objects.
    """
    sources = [result.get("seat_results")]
    for key in ("system_result", "system_info"):
        block = result.get(key)
        if isinstance(block, dict):
            sources.append(block.get("agents"))
    declared: dict[str, str | None] = {}
    for source in sources:
        entries: list[tuple[Any, Any]] = []
        if isinstance(source, dict):
            entries = list(source.items())
        elif isinstance(source, list):
            entries = [
                (e, None) if isinstance(e, str) else (e.get("seat") or e.get("name"), e)
                for e in source
                if isinstance(e, str | dict)
            ]
        for name, entry in entries[:_MAX_DISCOVERY_ENTRIES]:
            if isinstance(name, str) and _SEAT_NAME_RE.fullmatch(name):
                path = entry.get("trajectory_path") if isinstance(entry, dict) else None
                declared[name] = path if isinstance(path, str) else declared.get(name)
    return declared


def discover_trial_artifacts(trial_dir: Path) -> TrialArtifactLayout:
    """Find seat trajectories, service logs and grading files in a trial directory.

    Covers SeatsTrial output (``seats/<seat>/``) and AgentSystem output
    (``agent/<seat>/``, ``system/``). A missing or malformed ``result.json`` is
    treated as empty, and no reported path resolves outside ``trial_dir``.
    """
    root = trial_dir.resolve()

    def safe(rel: str) -> str | None:
        return _safe_file(trial_dir, root, rel)

    result = _read_json_object(trial_dir / "result.json") if safe("result.json") else {}
    declared = _declared_seats(result)
    names = set(declared)
    for child in _list_dir(trial_dir, root, "seats"):
        if child.is_dir() and _SEAT_NAME_RE.fullmatch(child.name):
            names.add(child.name)
    for child in _list_dir(trial_dir, root, "agent"):
        if _SEAT_NAME_RE.fullmatch(child.name) and safe(
            f"agent/{child.name}/trajectory.json"
        ):
            names.add(child.name)

    seat_trajectories: dict[str, str] = {}
    for seat in sorted(names):
        candidates = [t.format(seat=seat) for t in _SEAT_TRAJECTORY_TEMPLATES]
        for candidate in [declared.get(seat), *candidates]:
            found = safe(candidate) if candidate else None
            if found:
                seat_trajectories[seat] = found
                break

    system_files = _walk_files(trial_dir, root, "system")
    service_streams = tuple(
        rel
        for rel in system_files
        if rel.endswith(".jsonl")
        and rel.count("/") >= 2
        and not rel.startswith("system/grading/")
    )
    grading_paths = tuple(
        rel
        for rel in system_files
        if rel.startswith("system/grading/")
        and PurePosixPath(rel).name in _GRADING_FILENAMES
    )
    return TrialArtifactLayout(
        is_multi_agent=bool(names or service_streams or grading_paths),
        seats=tuple(sorted(names)),
        seat_trajectories=seat_trajectories,
        service_streams=service_streams,
        grading_paths=grading_paths,
        has_root_trajectory=safe("agent/trajectory.json") is not None,
        has_verifier_stdout=safe("verifier/test-stdout.txt") is not None,
        has_exception=safe("exception.txt") is not None,
    )


def _refuse_escaping_symlinks(source_root: Path, skip_names: tuple[str, ...]) -> None:
    """Raise if copying ``source_root`` would follow a symlink out of it.

    Visits what ``shutil.copytree(symlinks=False)`` copies: an iterative, bounded
    walk that descends through symlinked directories that stay inside the root.
    """
    resolved_root = source_root.resolve()
    stack = [(source_root, 0)]
    seen = 0
    while stack:
        directory, depth = stack.pop()
        with os.scandir(directory) as dir_entries:
            for dir_entry in dir_entries:
                if dir_entry.name in skip_names:
                    continue
                entry = Path(dir_entry.path)
                seen += 1
                if seen > _MAX_STAGE_ENTRIES or depth >= _MAX_STAGE_DEPTH:
                    raise ValueError(f"Refusing to stage oversized tree: {source_root}")
                if dir_entry.is_symlink() and not _resolves_inside(
                    entry, resolved_root
                ):
                    raise ValueError(f"Refusing symlink escaping source root: {entry}")
                if dir_entry.is_dir():
                    stack.append((entry, depth + 1))


def _render_multi_agent_section(
    layout: TrialArtifactLayout,
    trial_path: str,
    task_path: str | None,
    staged_task_dir: Path,
) -> str:
    """Prompt lines naming every seat's files; empty for a single-agent trial."""
    if not layout.is_multi_agent:
        return ""
    lines = ["", "This is a multi-agent trial. Also read every file listed here:"]
    if not layout.has_root_trajectory:
        lines.append(
            f"- {trial_path}/agent/trajectory.json does not exist for this trial; "
            "the per-seat trajectories are the action history"
        )
    for seat in layout.seats:
        rel = layout.seat_trajectories.get(seat)
        lines.append(
            f"- {trial_path}/{rel} — seat '{seat}' action history"
            if rel
            else f"- seat '{seat}' recorded no trajectory"
        )
    if task_path is not None:
        for seat in layout.seats:
            for template in _SEAT_INSTRUCTION_TEMPLATES:
                rel = template.format(seat=seat)
                if (staged_task_dir / rel).is_file():
                    lines.append(
                        f"- {task_path}/{rel} — what seat '{seat}' was asked to do"
                    )
    lines += [
        f"- {trial_path}/{rel} — event log of a service the seats shared"
        for rel in layout.service_streams
    ]
    lines += [
        f"- {trial_path}/{rel} — grading output for one candidate"
        for rel in layout.grading_paths
    ]
    return "\n".join([*lines, ""])


def assemble_analyze_task(
    trial_dir: Path,
    task_dir: Path | None,
    rubric: Rubric,
    template: str,
    output_schema: dict[str, Any],
    dest: Path,
) -> Path:
    """Assemble the wrapper task: a prebuilt-image task (no Dockerfile) that
    uploads the trial (and its task, when available) to the workdir and validates
    the agent's analysis result.
    """
    if dest.exists():
        shutil.rmtree(dest)
    sources: list[tuple[Path, str, tuple[str, ...]]] = [
        (trial_dir, "trial", _TRIAL_SKIP_NAMES)
    ]
    if task_dir is not None:
        sources.append((task_dir, "task", _TASK_SKIP_NAMES))
    for source, _, skip_names in sources:
        _refuse_escaping_symlinks(source, skip_names)

    paths = TaskPaths(dest)
    paths.environment_dir.mkdir(parents=True)
    for source, name, skip_names in sources:
        shutil.copytree(
            source,
            paths.environment_dir / name,
            ignore=shutil.ignore_patterns(*skip_names),
        )

    template_paths = TaskPaths(ANALYZE_TASK_TEMPLATE_DIR)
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
    trial_path = str(PurePosixPath(workdir) / "trial")
    task_path = None
    if task_dir is not None:
        task_path = str(PurePosixPath(workdir) / "task")
        task_section = (
            f"The task being attempted is at {task_path}. Read its files first to "
            f"understand the requirements:\n"
            f"- {task_path}/instruction.md — what the agent was asked to do\n"
            f"- {task_path}/task.toml — task configuration\n"
            f"- {task_path}/tests/ — tests the agent's work was verified against\n"
            f"- {task_path}/solution/ — reference solution (if present)"
        )
    else:
        task_section = (
            "The task definition is not available. Use the trajectory and test "
            "output to infer what the task required."
        )

    multi_agent_section = _render_multi_agent_section(
        discover_trial_artifacts(paths.environment_dir / "trial"),
        trial_path,
        task_path,
        paths.environment_dir / "task",
    )
    rendered = template.format_map(
        defaultdict(
            str,
            trial_path=trial_path,
            task_section=task_section,
            multi_agent_section=multi_agent_section,
            criteria_guidance=build_criteria_guidance(rubric),
        )
    )
    if multi_agent_section and "{multi_agent_section}" not in template:
        rendered = f"{rendered.rstrip()}\n{multi_agent_section}"
    output_section = (
        (PROMPTS_DIR / "analyze-output.txt")
        .read_text()
        .format_map(
            defaultdict(
                str,
                result_filename=ANALYZE_RESULT_FILENAME,
                output_schema=json.dumps(output_schema, indent=2),
            )
        )
    )
    paths.instruction_path.write_text(
        f"{rendered.rstrip()}\n\n{output_section.strip()}\n"
    )
    return dest


async def _run_analyze_job(
    wrappers: list[Path],
    source_trial_by_wrapper: dict[str, Path],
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
) -> tuple[AnalyzeReport, Path]:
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

    results: list[AnalyzeReportResult] = []
    for trial_result in job_result.trial_results:
        wrapper_path = trial_result.config.task.path
        key = str(wrapper_path.resolve()) if wrapper_path else ""
        source_trial_dir = source_trial_by_wrapper.get(key)
        trial_name = (
            source_trial_dir.name if source_trial_dir else trial_result.trial_name
        )
        trial_dir = job.job_dir / trial_result.trial_name
        try:
            result = _extract_analyze_result(trial_result, trial_dir, response_model)
            result.trial_name = trial_name
            if source_trial_dir is not None:
                _write_analysis_json(source_trial_dir, result)
        except (ValueError, RuntimeError) as e:
            result = AnalyzeReportResult(trial_name=trial_name, error=str(e))
        results.append(result)

    results.sort(key=lambda r: r.trial_name or "")
    report = AnalyzeReport(results=results)
    (job.job_dir / "analysis.json").write_text(report.model_dump_json(indent=2))
    return report, job.job_dir


def _load_job_config(config_path: Path | None):
    """Load a base JobConfig from a YAML/JSON file, or a fresh one."""
    from harbor.models.job.config import JobConfig

    if config_path is None:
        return JobConfig()
    import yaml

    data = yaml.safe_load(Path(config_path).read_text())
    return JobConfig.model_validate(data)


def _extract_analyze_result(
    trial_result, trial_dir: Path, response_model
) -> AnalyzeReportResult:
    """Read and validate the analysis result from a finished trial."""
    if trial_result.exception_info is not None:
        raise RuntimeError(
            f"Analyze trial failed with {trial_result.exception_info.exception_type}: "
            f"{trial_result.exception_info.exception_message}\n"
            f"Trial artifacts: {trial_dir}"
        )

    paths = TrialPaths(trial_dir)
    rewards = (
        trial_result.verifier_result.rewards if trial_result.verifier_result else None
    )
    result_path = paths.artifacts_dir / ANALYZE_RESULT_FILENAME

    if (rewards or {}).get("reward") != 1 or not result_path.exists():
        reasons = (
            paths.test_stdout_path.read_text().strip()
            if paths.test_stdout_path.exists()
            else "no verifier output"
        )
        raise ValueError(
            f"Analyze agent did not produce a valid result.\n"
            f"Verifier output:\n{reasons}\n"
            f"Trial artifacts: {trial_dir}\n"
            f"Try again or use a more capable model (-m claude-sonnet-4-6)."
        )

    parsed = response_model.model_validate(json.loads(result_path.read_text()))
    _, _, _, cost_usd = trial_result.compute_token_cost_totals()
    return AnalyzeReportResult(
        summary=parsed.summary,
        checks=parsed.model_dump()["checks"],
        cost_usd=cost_usd,
    )


def _write_analysis_json(trial_dir: Path, result: AnalyzeReportResult) -> None:
    """Write analysis.json into the analyzed trial dir; the viewer renders it as UI."""
    analyze_result = AnalyzeResult(
        trial_name=result.trial_name or trial_dir.name,
        summary=result.summary or "",
        checks=result.checks,
        estimated_cost_usd=result.cost_usd,
    )
    trial_dir.joinpath("analysis.json").write_text(
        analyze_result.model_dump_json(indent=2), encoding="utf-8"
    )
