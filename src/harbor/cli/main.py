import os
import sys
import time
from importlib.metadata import version
from typing import Optional, override

import click
import typer
from typer import Typer
from typer.core import TyperGroup

from harbor.cli.adapters import adapters_app
from harbor.cli.add import add_command
from harbor.cli.admin.admin import admin_app
from harbor.cli.agents import agents_app
from harbor.cli.analyze import analyze_command, check_command
from harbor.cli.auth import auth_app
from harbor.cli.cache import cache_app
from harbor.cli.datasets import datasets_app
from harbor.cli.download import download_command
from harbor.cli.environments import environments_app
from harbor.cli.exec import EXEC_COMMAND_HELP, EXEC_COMMAND_SHORT_HELP, exec_command
from harbor.cli.hub import hub_app
from harbor.cli.init import init_command
from harbor.cli.jobs import jobs_app, start
from harbor.cli.lint import LINT_HELP, lint_command
from harbor.cli.plugins_cmd import plugins_app
from harbor.cli.publish import publish_command
from harbor.cli.remove import remove_command
from harbor.cli.serve import serve_command
from harbor.cli.sweeps import sweeps_app
from harbor.cli.sync import sync_command
from harbor.cli.tasks import tasks_app
from harbor.cli.traces import traces_app
from harbor.cli.trials import trials_app
from harbor.cli.upload import upload_command
from harbor.cli.versions import versions_app
from harbor.cli.view import view_command
from harbor.telemetry import (
    LAUNCH_SOURCE_ENV,
    capture_command_finished,
    reset_command_job_ids,
)


def version_callback(value: bool) -> None:
    ctx = click.get_current_context(silent=True)
    if value and (ctx is None or not ctx.resilient_parsing):
        print(version("harbor"))
        raise typer.Exit()


class _TelemetryGroup(TyperGroup):
    @override
    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        if not ctx.resilient_parsing:
            ctx.meta["harbor_command_telemetry"] = _command_telemetry_from_argv(
                ctx, args
            )
        return super().parse_args(ctx, args)


app = Typer(
    cls=_TelemetryGroup,
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@app.callback()
def main(
    ctx: typer.Context,
    version: Optional[bool] = typer.Option(
        None, "--version", "-v", callback=version_callback, is_eager=True
    ),
) -> None:
    if ctx.resilient_parsing:
        return
    os.environ.setdefault(LAUNCH_SOURCE_ENV, "cli")
    reset_command_job_ids()
    _capture_command_finished_on_close(ctx)


def _capture_command_finished_on_close(ctx: typer.Context) -> None:
    started_at = time.monotonic()
    command_path, command_flags = ctx.meta.get(
        "harbor_command_telemetry", ("unknown", [])
    )

    def capture() -> None:
        capture_command_finished(
            command_path=command_path,
            command_flags=command_flags,
            duration_seconds=time.monotonic() - started_at,
            exception=sys.exc_info()[1],
        )

    ctx.call_on_close(capture)


def _command_telemetry_from_argv(
    ctx: click.Context, args: list[str]
) -> tuple[str, list[str]]:
    """Resolve the invoked command path and used flag names from argv.

    Record registered option names only, consuming their values before
    inspecting the next token. Stop at ambiguous syntax rather than guessing.
    """
    command = ctx.command
    path: list[str] = []
    options = _option_arities(command, ctx.help_option_names)
    flags: list[str] = []
    remaining = 0

    for arg in args:
        if arg == "--":
            break
        if remaining:
            remaining -= 1
            continue
        if arg.startswith("-") and arg != "-":
            name, equals, _ = arg.partition("=")
            if not name.isprintable():
                break
            exact = name in options or arg.startswith("--")
            names = (name,) if exact else ("-" + char for char in arg[1:])
            for i, flag in enumerate(names):
                arity = options.get(flag)
                if arity is None or (exact and equals and not arity):
                    return " ".join(path) if path else "unknown", flags
                if flag not in flags:
                    flags.append(flag)
                if arity:
                    attached = bool(equals) if exact else i + 2 < len(arg)
                    remaining = arity - int(attached)
                    break
            continue
        if isinstance(command, click.Group):
            if arg not in command.commands:
                break
            path.append(arg)
            command = command.commands[arg]
            options = _option_arities(command, ctx.help_option_names)
        elif (arg and not arg.isprintable()) or not command.context_settings.get(
            "allow_interspersed_args", command.allow_interspersed_args
        ):
            break
    return " ".join(path) if path else "unknown", flags


def _option_arities(command: click.Command, help_names: list[str]) -> dict[str, int]:
    options = dict.fromkeys(help_names, 0) if command.add_help_option else {}
    for param in command.params:
        if isinstance(param, click.Option):
            arity = 0 if param.is_flag or param.count else param.nargs
            options.update(dict.fromkeys(param.opts + param.secondary_opts, arity))
    return options


# Primary commands (singular)
app.add_typer(adapters_app, name="adapter", help="Manage adapters.")
app.add_typer(agents_app, name="agent", help="Inspect built-in agents.")
app.add_typer(
    environments_app, name="environment", help="List and inspect environments."
)
app.add_typer(tasks_app, name="task", help="Manage tasks.")
app.add_typer(datasets_app, name="dataset", help="Manage datasets.")
app.add_typer(jobs_app, name="job", help="Manage jobs.")
app.add_typer(hub_app, name="hub", help="View Harbor Hub jobs, tasks, and trials.")
app.add_typer(trials_app, name="trial", help="Manage trials.")
app.add_typer(cache_app, name="cache", help="Manage Harbor cache.")
app.add_typer(plugins_app, name="plugins", help="Manage job plugins.")
app.add_typer(auth_app, name="auth", help="Manage authentication.")
app.add_typer(versions_app, name="version", help="Manage package versions.")

# Plural aliases (hidden, backwards compat)
app.add_typer(adapters_app, name="adapters", help="Manage adapters.", hidden=True)
app.add_typer(agents_app, name="agents", help="Inspect built-in agents.", hidden=True)
app.add_typer(environments_app, name="environments", hidden=True)
app.add_typer(tasks_app, name="tasks", help="Manage tasks.", hidden=True)
app.add_typer(datasets_app, name="datasets", help="Manage datasets.", hidden=True)
app.add_typer(jobs_app, name="jobs", help="Manage jobs.", hidden=True)
app.add_typer(trials_app, name="trials", help="Manage trials.", hidden=True)

# Hidden commands (plural only)
app.add_typer(traces_app, name="traces", help="Trace export utilities.", hidden=True)
app.add_typer(
    sweeps_app,
    name="sweeps",
    help="Run successive sweeps to focus on successes.",
    hidden=True,
)
app.add_typer(admin_app, name="admin")
app.command(name="check", help="Check task quality against a rubric.")(check_command)
app.command(name="lint", help=LINT_HELP, short_help="Statically check task files.")(
    lint_command
)
app.command(name="analyze", help="Analyze trial trajectories.")(analyze_command)

app.command(name="init", help="Initialize a new task or dataset.")(init_command)
app.command(name="run", help="Start a job. Alias for `harbor job start`.")(start)
app.command(name="serve", help="Start the Harbor server.")(serve_command)
app.command(name="exec", help=EXEC_COMMAND_HELP, short_help=EXEC_COMMAND_SHORT_HELP)(
    exec_command
)
app.command(name="publish", help="Publish tasks and datasets to the Harbor registry.")(
    publish_command
)
app.command(name="upload", help="Upload job results to the Harbor platform.")(
    upload_command
)
app.command(name="add", help="Alias for `harbor dataset add`.", hidden=True)(
    add_command
)
app.command(name="download", help="Download a task or dataset.")(download_command)
app.command(name="remove", help="Alias for `harbor dataset remove`.", hidden=True)(
    remove_command
)
app.command(name="sync", help="Update task digests in a dataset manifest.")(
    sync_command
)
app.command(name="view", help="Start web server to browse trajectory files.")(
    view_command
)

if __name__ == "__main__":
    app()
