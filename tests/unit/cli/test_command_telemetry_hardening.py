import os

import click
import pytest
from typer.main import get_command
from typer.testing import CliRunner

from harbor.cli.main import _command_telemetry_from_argv, app, main, version_callback
from harbor.telemetry import LAUNCH_SOURCE_ENV


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (
            ["run", "--task", "--yes", "-m", "--task", "--no-stream", "--yes"],
            ("run", ["--task", "-m", "--no-stream", "--yes"]),
        ),
        (
            ["run", "--task=--yes", "-m--config", "--no-stream"],
            ("run", ["--task", "-m", "--no-stream"]),
        ),
        (["run", "-ym--task", "--no-stream"], ("run", ["-y", "-m", "--no-stream"])),
        (["run", "--task", "--", "--yes"], ("run", ["--task"])),
        (["unknown", "run", "--yes"], ("unknown", [])),
        (["--unknown", "run", "--yes"], ("unknown", [])),
        (["job", "unknown", "start", "--yes"], ("job", [])),
        (["run", "--unknown", "--yes"], ("run", [])),
        (["run", "--yes=private", "--task"], ("run", [])),
        (["run", "--task\x1b=private", "--yes"], ("run", [])),
        (
            ["run", "--task", "private\n--yes", "--config=private"],
            ("run", ["--task", "--config"]),
        ),
        (
            ["exec", "--prompt=private\n--agent", "--agent", "codex"],
            ("exec", ["--prompt", "--agent"]),
        ),
        (["run", "--version"], ("run", [])),
        (["jobs", "start", "-h"], ("jobs start", ["-h"])),
    ],
)
def test_telemetry_respects_command_and_option_boundaries(args, expected) -> None:
    with click.Context(get_command(app), help_option_names=["-h", "--help"]) as ctx:
        assert _command_telemetry_from_argv(ctx, args) == expected


def test_telemetry_consumes_each_value_of_multi_value_options() -> None:
    leaf = click.Command(
        "start",
        params=[
            click.Option(["--pair"], nargs=2),
            click.Option(["--verbose"], count=True),
            click.Option(["--enabled/--disabled"]),
        ],
    )
    root = click.Group(
        "harbor", commands={"start": leaf}, params=[click.Option(["--credential"])]
    )
    with click.Context(root) as ctx:
        assert _command_telemetry_from_argv(ctx, ["--credential", "start"]) == (
            "unknown",
            ["--credential"],
        )
        assert _command_telemetry_from_argv(
            ctx,
            [
                "--credential",
                "start",
                "start",
                "--pair=--enabled",
                "--verbose",
                "--disabled",
            ],
        ) == ("start", ["--credential", "--pair", "--disabled"])
        assert _command_telemetry_from_argv(
            ctx, ["start", "--verbose", "--enabled"]
        ) == ("start", ["--verbose", "--enabled"])


def test_command_callback_uses_invocation_not_process_argv(monkeypatch) -> None:
    captured = []
    monkeypatch.setattr("sys.argv", ["harbor", "run", "--yes"])
    monkeypatch.setattr(
        "harbor.cli.main.capture_command_finished",
        lambda **event: captured.append(event),
    )
    monkeypatch.setenv(LAUNCH_SOURCE_ENV, "viewer")

    result = CliRunner().invoke(app, ["agent", "list", "--json"])

    assert result.exit_code == 0
    assert len(captured) == 1
    assert captured[0]["command_path"] == "agent list"
    assert captured[0]["command_flags"] == ["--json"]
    assert captured[0]["exception"] is None
    assert captured[0]["duration_seconds"] >= 0
    assert os.environ[LAUNCH_SOURCE_ENV] == "viewer"


def test_resilient_parsing_does_not_trigger_cli_callback_side_effects(
    monkeypatch,
) -> None:
    def unexpected(*args, **kwargs):
        pytest.fail("resilient parsing must not perform CLI callback side effects")

    monkeypatch.setenv(LAUNCH_SOURCE_ENV, "viewer")
    monkeypatch.setattr("harbor.cli.main.version", unexpected)
    monkeypatch.setattr("harbor.cli.main.reset_command_job_ids", unexpected)
    monkeypatch.setattr("harbor.cli.main.capture_command_finished", unexpected)
    with click.Context(get_command(app), resilient_parsing=True) as ctx:
        version_callback(True)
        main(ctx, None)
    assert os.environ[LAUNCH_SOURCE_ENV] == "viewer"
