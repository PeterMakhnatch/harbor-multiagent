import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console
from typer.testing import CliRunner

from harbor.cli import environments
from harbor.environments.factory import EnvironmentFactory

runner = CliRunner()
pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def fixed_console(monkeypatch):
    monkeypatch.setattr(environments, "console", Console(width=200))


@pytest.mark.parametrize(
    "name",
    ["", "   ", "\u2003", *(f"pkg:Class{chr(i)}" for i in range(32)), "pkg:Class\x7f"],
)
def test_schema_rejects_invalid_name_before_resolution(monkeypatch, name):
    resolve = Mock(side_effect=AssertionError("Invalid names must not resolve"))
    monkeypatch.setattr(EnvironmentFactory, "get_environment_class", resolve)

    result = runner.invoke(environments.environments_app, ["schema", name, "--json"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Error:" in result.output
    assert "environment name" in result.output.lower()
    if name.startswith("pkg:"):
        assert name not in result.output
    resolve.assert_not_called()


def test_list_treats_names_as_literal_text_and_preserves_json(monkeypatch):
    names = ["docker", "[bold]plugin[/bold]"]
    monkeypatch.setattr(EnvironmentFactory, "registered_names", lambda: names)

    table = runner.invoke(environments.environments_app, ["list"])
    raw = runner.invoke(environments.environments_app, ["list", "--json"])

    assert table.exit_code == 0, table.exception
    assert names[1] in table.output
    assert raw.exit_code == 0, raw.exception
    assert json.loads(raw.stdout) == names


def test_schema_unknown_environment_error_treats_name_as_literal_text():
    name = "[bold]unknown[/bold]"

    result = runner.invoke(environments.environments_app, ["schema", name])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Error:" in result.output
    assert name in result.output


def test_schema_lookup_error_treats_exception_as_literal_text(monkeypatch):
    message = "Could not load [bold]plugin[/bold]"
    monkeypatch.setattr(
        EnvironmentFactory,
        "get_environment_class",
        Mock(side_effect=ImportError(message)),
    )

    result = runner.invoke(environments.environments_app, ["schema", "pkg:Plugin"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert message in result.output


def test_schema_missing_options_model_treats_name_as_literal_text(monkeypatch):
    name = "pkg:[bold]Plugin[/bold]"
    monkeypatch.setattr(
        EnvironmentFactory,
        "get_environment_class",
        lambda **kwargs: SimpleNamespace(options_model=None),
    )

    result = runner.invoke(environments.environments_app, ["schema", name])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert name in result.output
    assert "does not declare an options_model" in result.output


def test_schema_renderer_value_error_is_reported_without_affecting_json(monkeypatch):
    schema = {"properties": {"option": {"description": "[bold]literal[/bold]"}}}
    monkeypatch.setattr(
        EnvironmentFactory,
        "get_environment_class",
        lambda **kwargs: SimpleNamespace(
            options_model=object(), options_schema=lambda: schema
        ),
    )
    message = "Invalid [bold]schema[/bold]"
    render = Mock(side_effect=ValueError(message))
    monkeypatch.setattr(environments, "print_options_table", render)

    table = runner.invoke(environments.environments_app, ["schema", "pkg:Plugin"])
    raw = runner.invoke(
        environments.environments_app, ["schema", "pkg:Plugin", "--json"]
    )

    assert table.exit_code == 1
    assert isinstance(table.exception, SystemExit)
    assert message in table.output
    assert raw.exit_code == 0, raw.exception
    assert json.loads(raw.stdout) == schema
    render.assert_called_once_with("pkg:Plugin", schema)
