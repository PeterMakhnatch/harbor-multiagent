import math
import os
import stat
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from harbor.cli.utils import run_async
from harbor.models.environment_type import EnvironmentType

console = Console()

_OUTCOME_STYLES = {
    "pass": "green",
    "fail": "red",
    "not_applicable": "grey50",
}

_MAX_EVALUATOR_FILE_BYTES = 4 * 1024 * 1024


def _validate_evaluator_file(path: Path | None, option: str) -> None:
    if path is None:
        return
    try:
        info = path.stat()
        readable = os.access(path, os.R_OK)
    except (OSError, ValueError) as e:
        raise ValueError(f"Cannot access {option} file {path}: {e}") from e
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{option} requires a regular file: {path}")
    if info.st_size > _MAX_EVALUATOR_FILE_BYTES:
        raise ValueError(f"{option} file exceeds 4 MiB: {path}")
    if not readable:
        raise ValueError(f"Cannot read {option} file {path}")


def _valid_identifier(value: str) -> bool:
    return (
        bool(value)
        and value.isprintable()
        and not any(char.isspace() for char in value)
    )


def _validate_options(
    *,
    rubric: Path | None,
    prompt: Path | None,
    agent: str,
    model: str,
    agent_env: list[str] | None,
    n_concurrent: int,
    n_attempts: int,
    limit: tuple[str, int | None],
) -> None:
    for option, value in (("--agent", agent), ("--model", model)):
        if not _valid_identifier(value):
            raise ValueError(f"{option} requires a printable value without whitespace")
    for item in agent_env or []:
        key, separator, value = item.partition("=")
        if not separator or not _valid_identifier(key) or "\x00" in value:
            raise ValueError(
                "--agent-env requires KEY=VALUE with a printable, nonempty key "
                "without whitespace and a value without NUL"
            )
    for option, value, maximum in (
        ("--n-concurrent", n_concurrent, 1024),
        ("--n-attempts", n_attempts, 1024),
        (limit[0], limit[1], 100_000),
    ):
        if value is not None and not 1 <= value <= maximum:
            raise ValueError(f"{option} must be between 1 and {maximum}")
    _validate_evaluator_file(rubric, "--rubric")
    _validate_evaluator_file(prompt, "--prompt")


def _outcome_str(check) -> tuple[str, str]:
    """Extract (outcome, explanation) strings from a check, handling enums and dicts."""
    if isinstance(check, dict):
        return str(check.get("outcome", "")), str(check.get("explanation", ""))
    outcome = check.outcome
    return str(getattr(outcome, "value", outcome)), str(check.explanation)


def _render_checks_table(
    title: str, checks: dict[str, Any], summary: str | None = None
):
    """Render a Rich table for rubric check results."""
    table = Table(title=Text(title), show_lines=True)
    table.add_column("Check")
    table.add_column("Outcome")
    table.add_column("Explanation")

    for name, check in checks.items():
        outcome, explanation = _outcome_str(check)
        table.add_row(
            Text(name.replace("_", " ").title()),
            Text(outcome),
            Text(explanation),
            style=_OUTCOME_STYLES.get(outcome, "white"),
        )

    if summary:
        console.print(Text.assemble("\n", ("Summary:", "bold"), f" {summary}\n"))
    console.print(table)


def _format_cost(cost: float | None) -> str | None:
    if cost is None or not math.isfinite(cost) or cost < 0:
        return None
    return f"{cost:.4f}"


def _print_cost(label: str, cost: float | None) -> None:
    formatted = _format_cost(cost)
    if formatted is not None:
        console.print(Text(f"{label}: ${formatted}", style="dim"))


def _print_result_error(
    name: str | None, error: str, *, first_line: bool = False
) -> None:
    if first_line:
        error = next(iter(error.splitlines()), "")
    if not error.strip():
        error = "Unknown error"
    console.print(Text(f"❌ {name or '?'}: {error}", style="red"))


def _render_summary(report, title: str, kind: str) -> None:
    table = Table(title=Text(title), show_lines=True)
    for col in (kind, "Pass", "Fail", "N/A", "Cost ($)"):
        table.add_column(col)

    name_attr = f"{kind.lower()}_name"
    for r in report.results:
        name = Text(getattr(r, name_attr) or "?")
        if r.error is not None:
            table.add_row(name, "-", "-", "-", "-", style="red")
            continue
        counts = {"pass": 0, "fail": 0, "not_applicable": 0}
        for check in r.checks.values():
            outcome, _ = _outcome_str(check)
            counts[outcome] = counts.get(outcome, 0) + 1
        table.add_row(
            name,
            str(counts["pass"]),
            str(counts["fail"]),
            str(counts["not_applicable"]),
            _format_cost(r.cost_usd) or "-",
            style="red" if counts["fail"] else "white",
        )

    console.print(table)
    for r in report.results:
        if r.error is not None:
            _print_result_error(getattr(r, name_attr), r.error, first_line=True)
    _print_cost("Total agent cost", report.total_cost_usd)


def check_command(
    path: Path = typer.Argument(
        ..., help="Path to a task directory or a directory of task directories"
    ),
    rubric: Path | None = typer.Option(
        None,
        "-r",
        "--rubric",
        readable=False,
        help="Rubric file (TOML/YAML/JSON). Uses built-in default if not specified.",
    ),
    prompt: Path | None = typer.Option(
        None,
        "-p",
        "--prompt",
        readable=False,
        help="Prompt file for the evaluator agent. Uses built-in default if not specified.",
    ),
    agent: str = typer.Option("claude-code", "-a", "--agent", help="Agent to use"),
    model: str = typer.Option(
        "claude-sonnet-4-6", "-m", "--model", help="Model to use"
    ),
    agent_kwargs: list[str] | None = typer.Option(
        None, "--ak", "--agent-kwarg", help="Agent kwarg key=value (repeatable)"
    ),
    agent_env: list[str] | None = typer.Option(
        None, "--ae", "--agent-env", help="Env var KEY=VALUE for the agent (repeatable)"
    ),
    environment: EnvironmentType = typer.Option(
        EnvironmentType.DOCKER,
        "-e",
        "--env",
        help="Environment type to run the check in (e.g. docker, daytona).",
    ),
    environment_kwargs: list[str] | None = typer.Option(
        None,
        "--ek",
        "--environment-kwarg",
        help="Environment kwarg key=value (repeatable)",
    ),
    n_concurrent: int = typer.Option(
        4, "-n", "--n-concurrent", help="Max concurrent task checks"
    ),
    n_attempts: int = typer.Option(1, "-k", "--n-attempts", help="Attempts per task"),
    include_task_names: list[str] | None = typer.Option(
        None,
        "-i",
        "--include-task-name",
        help="Only check tasks matching glob (repeatable)",
    ),
    exclude_task_names: list[str] | None = typer.Option(
        None, "-x", "--exclude-task-name", help="Skip tasks matching glob (repeatable)"
    ),
    n_tasks: int | None = typer.Option(
        None, "-l", "--n-tasks", help="Max tasks to check"
    ),
    job_name: str | None = typer.Option(
        None, "--job-name", help="Job name (default: timestamp)"
    ),
    jobs_dir: Path | None = typer.Option(
        None, "-o", "--jobs-dir", help="Directory to store job results (default: jobs)"
    ),
    config: Path | None = typer.Option(
        None, "-c", "--config", help="Base JobConfig (YAML/JSON) for advanced settings"
    ),
    quiet: bool = typer.Option(False, "-q", "--quiet", help="Suppress trial progress"),
):
    """Check task quality against a rubric.

    PATH may be a single task directory or a directory of task directories; each
    task is checked as a trial in one Harbor job.
    """
    from harbor.analyze.checker import run_checks
    from harbor.cli.utils import parse_env_vars, parse_kwargs

    console.print("\n[blue]🔎 Checking task quality...[/blue]")

    try:
        _validate_options(
            rubric=rubric,
            prompt=prompt,
            agent=agent,
            model=model,
            agent_env=agent_env,
            n_concurrent=n_concurrent,
            n_attempts=n_attempts,
            limit=("--n-tasks", n_tasks),
        )
        report, job_dir = run_async(
            run_checks(
                path=path,
                agent=agent,
                model=model,
                rubric_path=rubric,
                prompt_path=prompt,
                environment=environment,
                n_concurrent=n_concurrent,
                n_attempts=n_attempts,
                job_name=job_name,
                jobs_dir=jobs_dir,
                agent_kwargs=parse_kwargs(agent_kwargs),
                agent_env=parse_env_vars(agent_env),
                environment_kwargs=parse_kwargs(environment_kwargs),
                include_task_names=include_task_names,
                exclude_task_names=exclude_task_names,
                n_tasks=n_tasks,
                config_path=config,
                quiet=quiet,
            )
        )
    except (OSError, ValueError, RuntimeError) as e:
        console.print(Text(f"❌ {e}", style="red"))
        raise typer.Exit(1)

    if len(report.results) == 1:
        result = report.results[0]
        if result.error is not None:
            _print_result_error(result.task_name, result.error)
        else:
            _render_checks_table(
                f"Task Quality Checks: {result.task_name}", result.checks
            )
            _print_cost("Agent cost", result.cost_usd)
    else:
        _render_summary(report, "Task Quality Checks", "Task")

    console.print(
        Text.assemble("\n", ("Report:", "bold"), f" {job_dir / 'check_report.json'}")
    )
    console.print(Text(f"Inspect results by running `harbor view {job_dir.parent}`"))
    console.print(
        "[dim]In the viewer, open a trial's Artifacts tab to read its "
        "check-result.json, and use ← / → to switch between tasks.[/dim]"
    )

    if any(r.error is not None for r in report.results):
        raise typer.Exit(1)


def analyze_command(
    path: Path = typer.Argument(
        ..., help="Path to a trial directory or a job directory of trials"
    ),
    rubric: Path | None = typer.Option(
        None,
        "-r",
        "--rubric",
        readable=False,
        help="Rubric file (TOML/YAML/JSON). Uses built-in default (reward_hacking, task_specification) if not specified.",
    ),
    prompt: Path | None = typer.Option(
        None,
        "-p",
        "--prompt",
        readable=False,
        help="Prompt file for the evaluator agent. Uses built-in default if not specified.",
    ),
    agent: str = typer.Option("claude-code", "-a", "--agent", help="Agent to use"),
    model: str = typer.Option("claude-haiku-4-5", "-m", "--model", help="Model to use"),
    agent_kwargs: list[str] | None = typer.Option(
        None, "--ak", "--agent-kwarg", help="Agent kwarg key=value (repeatable)"
    ),
    agent_env: list[str] | None = typer.Option(
        None, "--ae", "--agent-env", help="Env var KEY=VALUE for the agent (repeatable)"
    ),
    environment: EnvironmentType = typer.Option(
        EnvironmentType.DOCKER,
        "-e",
        "--env",
        help="Environment type to run the analysis in (e.g. docker, daytona).",
    ),
    environment_kwargs: list[str] | None = typer.Option(
        None,
        "--ek",
        "--environment-kwarg",
        help="Environment kwarg key=value (repeatable)",
    ),
    n_concurrent: int = typer.Option(
        4, "-n", "--n-concurrent", help="Max concurrent trial analyses"
    ),
    n_attempts: int = typer.Option(1, "-k", "--n-attempts", help="Attempts per trial"),
    passing: bool = typer.Option(
        False, "--passing", help="Only analyze passing trials (reward=1.0)"
    ),
    failing: bool = typer.Option(
        False, "--failing", help="Only analyze failing trials (reward<1.0 or exception)"
    ),
    n_trials: int | None = typer.Option(
        None, "-l", "--n-trials", help="Max trials to analyze"
    ),
    job_name: str | None = typer.Option(
        None, "--job-name", help="Job name (default: timestamp)"
    ),
    jobs_dir: Path | None = typer.Option(
        None, "-o", "--jobs-dir", help="Directory to store job results (default: jobs)"
    ),
    config: Path | None = typer.Option(
        None, "-c", "--config", help="Base JobConfig (YAML/JSON) for advanced settings"
    ),
    quiet: bool = typer.Option(False, "-q", "--quiet", help="Suppress trial progress"),
):
    """Analyze trial trajectories against a rubric.

    PATH may be a single trial directory or a job directory of trials; each trial
    is analyzed as a trial in one Harbor job.
    """
    from harbor.analyze.analyzer import run_analyze
    from harbor.cli.utils import parse_env_vars, parse_kwargs

    if passing and failing:
        console.print("[red]❌ Cannot use both --passing and --failing[/red]")
        raise typer.Exit(1)

    filter_passing: bool | None = True if passing else (False if failing else None)

    console.print("\n[blue]🔍 Analyzing trial(s)...[/blue]")

    try:
        _validate_options(
            rubric=rubric,
            prompt=prompt,
            agent=agent,
            model=model,
            agent_env=agent_env,
            n_concurrent=n_concurrent,
            n_attempts=n_attempts,
            limit=("--n-trials", n_trials),
        )
        report, job_dir = run_async(
            run_analyze(
                path=path,
                agent=agent,
                model=model,
                rubric_path=rubric,
                prompt_path=prompt,
                environment=environment,
                n_concurrent=n_concurrent,
                n_attempts=n_attempts,
                filter_passing=filter_passing,
                job_name=job_name,
                jobs_dir=jobs_dir,
                agent_kwargs=parse_kwargs(agent_kwargs),
                agent_env=parse_env_vars(agent_env),
                environment_kwargs=parse_kwargs(environment_kwargs),
                n_trials=n_trials,
                config_path=config,
                quiet=quiet,
            )
        )
    except (OSError, ValueError, RuntimeError) as e:
        console.print(Text(f"❌ {e}", style="red"))
        raise typer.Exit(1)

    if len(report.results) == 1:
        result = report.results[0]
        if result.error is not None:
            _print_result_error(result.trial_name, result.error)
        else:
            _render_checks_table(
                f"Trial: {result.trial_name}", result.checks, summary=result.summary
            )
            _print_cost("Agent cost", result.cost_usd)
    else:
        _render_summary(report, "Trial Analyses", "Trial")

    console.print(
        Text.assemble("\n", ("Report:", "bold"), f" {job_dir / 'analysis.json'}")
    )
    console.print(
        Text(
            f"Inspect with `harbor view {job_dir.parent}` — two ways to read "
            "the analysis:",
            style="dim",
        )
    )
    console.print("[dim]  1. Open the analyzed job → a trial's Analysis tab.[/dim]")
    console.print(
        "[dim]  2. Open this job → a trial's Artifacts tab (analysis.json).[/dim]"
    )

    if any(r.error is not None for r in report.results):
        raise typer.Exit(1)
