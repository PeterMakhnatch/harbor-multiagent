import re
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from rich.console import Console
from typer import Typer
from typer.testing import CliRunner

from harbor.cli.analyze import analyze_command, check_command

pytestmark = pytest.mark.unit

_JOB_DIR = Path("output/[bold]jobs/[red]run")

app = Typer()
app.command("check")(check_command)
app.command("analyze")(analyze_command)


@pytest.fixture(params=["check", "analyze"])
def command(request):
    return request.param


def _row(name, *, checks=None, summary=None, error=None, cost=None):
    return SimpleNamespace(
        task_name=name,
        trial_name=name,
        checks=checks or {},
        summary=summary,
        error=error,
        cost_usd=cost,
    )


def _invoke(command, tmp_path, monkeypatch, rows, *, total=None, backend_error=None):
    output = StringIO()
    console = Console(file=output, width=256, color_system=None)
    monkeypatch.setattr("harbor.cli.analyze.console", console)
    backend = (
        "harbor.analyze.checker.run_checks"
        if command == "check"
        else "harbor.analyze.analyzer.run_analyze"
    )
    report = SimpleNamespace(results=rows, total_cost_usd=total)
    mock_run = AsyncMock(return_value=(report, _JOB_DIR), side_effect=backend_error)
    with patch(backend, mock_run):
        result = CliRunner().invoke(app, [command, str(tmp_path)])
    mock_run.assert_awaited_once()
    return result, output.getvalue()


def test_single_result_preserves_literal_markup(command, tmp_path, monkeypatch):
    name = "[bold]subject[/bold]"
    criterion = "quality_[red]criterion[/red]"
    outcome = "[green]pass[/green]"
    explanation = "Literal [blue]reason[/blue] and [/red]"
    summary = "Literal [magenta]summary[/magenta]"
    row = _row(
        name,
        checks={criterion: {"outcome": outcome, "explanation": explanation}},
        summary=summary,
        cost=0.123456,
    )

    result, output = _invoke(command, tmp_path, monkeypatch, [row])

    assert result.exit_code == 0, result.exception
    title = "Task Quality Checks" if command == "check" else "Trial"
    assert f"{title}: {name}" in output
    assert criterion.replace("_", " ").title() in output
    assert outcome in output
    assert explanation in output
    if command == "analyze":
        assert f"Summary: {summary}" in output
    filename = "check_report.json" if command == "check" else "analysis.json"
    assert f"Report: {_JOB_DIR / filename}" in output
    assert f"harbor view {_JOB_DIR.parent}" in output
    assert "Agent cost: $0.1235" in output
    assert "[dim]Agent cost:" not in output


def test_multiple_results_preserve_literal_rows_and_first_error_line(
    command, tmp_path, monkeypatch
):
    passed = "[green]valid task[/green]"
    failed_check = "[bold]failed criterion[/bold]"
    failed_result = "[blue]broken task[/blue]"
    first_line = "[magenta]first error[/magenta]"
    omitted_line = "additional diagnostic [/red]"
    rows = [
        _row(passed, checks={"criterion": {"outcome": "pass"}}, cost=0.0),
        _row(failed_check, checks={"criterion": {"outcome": "fail"}}, cost=1.23456),
        _row(failed_result, error=f"{first_line}\n{omitted_line}", cost=98.7654),
    ]

    result, output = _invoke(command, tmp_path, monkeypatch, rows, total=1.23456)

    assert result.exit_code == 1
    assert passed in output
    assert failed_check in output
    assert output.count(failed_result) >= 2
    assert f"{failed_result}: {first_line}" in output
    assert omitted_line not in output
    assert "0.0000" in output
    assert "1.2346" in output
    assert "98.7654" not in output
    assert "Total agent cost: $1.2346" in output
    assert "[dim]Total agent cost:" not in output


def test_single_error_preserves_full_literal_message(command, tmp_path, monkeypatch):
    name = "[bold]task[/bold]"
    first_line = "[green]error[/green]"
    next_line = "literal closing tag [/red]"
    row = _row(name, error=f"{first_line}\n{next_line}")

    result, output = _invoke(command, tmp_path, monkeypatch, [row])

    assert result.exit_code == 1
    assert f"❌ {name}: {first_line}" in output
    assert next_line in output
    assert "[red]❌" not in output


def test_backend_error_preserves_literal_message(command, tmp_path, monkeypatch):
    message = "Evaluator failed with [bold]error[/bold] at [/red]"

    result, output = _invoke(
        command, tmp_path, monkeypatch, [], backend_error=RuntimeError(message)
    )

    assert result.exit_code == 1
    assert message in output
    assert "[red]❌" not in output


@pytest.mark.parametrize("error", ["", "\n", " \t "])
@pytest.mark.parametrize("multiple", [False, True])
def test_non_none_blank_errors_are_failures(
    command, tmp_path, monkeypatch, error, multiple
):
    failed = _row(
        "failed task",
        checks={"not_rendered": {"outcome": "pass"}},
        error=error,
        cost=12.3456,
    )
    rows = [failed, _row("valid task")] if multiple else [failed]

    result, output = _invoke(command, tmp_path, monkeypatch, rows)

    assert result.exit_code == 1
    assert "❌ failed task:" in output
    assert "Not Rendered" not in output
    assert "12.3456" not in output
    assert "Report:" in output


@pytest.mark.parametrize(
    "cost", [None, float("nan"), float("inf"), -float("inf"), -1.25]
)
@pytest.mark.parametrize("multiple", [False, True])
def test_invalid_or_missing_cost_does_not_render_money(
    command, tmp_path, monkeypatch, cost, multiple
):
    rows = [_row("task", cost=cost)]
    if multiple:
        rows.append(_row("other task", cost=cost))

    result, output = _invoke(command, tmp_path, monkeypatch, rows, total=cost)

    assert result.exit_code == 0, result.exception
    assert not re.search(r"\b(?:nan|inf(?:inity)?)\b", output, re.IGNORECASE)
    assert not re.search(r"\$\s*[-+]?\d|\b\d+\.\d+\b", output)


@pytest.mark.parametrize("cost,amount", [(0.0, "0.0000"), (1.23456, "1.2346")])
@pytest.mark.parametrize("multiple", [False, True])
def test_valid_cost_retains_four_decimals(
    command, tmp_path, monkeypatch, cost, amount, multiple
):
    rows = [_row("task", cost=cost)]
    if multiple:
        rows.append(_row("other task"))

    result, output = _invoke(command, tmp_path, monkeypatch, rows, total=cost)

    assert result.exit_code == 0, result.exception
    if multiple:
        assert f"Total agent cost: ${amount}" in output
        assert output.count(amount) >= 2
    else:
        assert f"Agent cost: ${amount}" in output
