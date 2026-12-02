import json

import pytest
from typer.testing import CliRunner

from harbor.agents.agent_auth_resolution import (
    PROVIDERS,
    ModelConnectionSpec,
    ProviderAccess,
)
from harbor.agents.factory import AgentFactory
from harbor.agents.installed.codex import Codex
from harbor.cli.main import app
from harbor.hub.agent_catalog import (
    HarborHubAgentCatalogError,
)
from harbor.models.model_api_format import ModelApiFormat

runner = CliRunner()
pytestmark = pytest.mark.unit


def _mock_hub_catalog(monkeypatch) -> None:
    catalog = {
        "codex": {
            "type": "object",
            "properties": {"model": {"type": "string"}},
        },
        "claude-code": None,
    }

    async def fetch_catalog(*args, **kwargs):
        return catalog

    monkeypatch.setattr(
        "harbor.cli.agents.fetch_harbor_hub_agent_catalog", fetch_catalog
    )


def test_schema_json_matches_options_schema() -> None:
    result = runner.invoke(app, ["agent", "schema", "codex", "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout) == Codex.options_schema()


def test_schema_accepts_import_path() -> None:
    result = runner.invoke(
        app,
        ["agent", "schema", "harbor.agents.installed.codex:Codex", "--json"],
    )

    assert result.exit_code == 0
    assert json.loads(result.stdout) == Codex.options_schema()


def test_schema_rejects_unknown_agent() -> None:
    result = runner.invoke(app, ["agent", "schema", "not-an-agent", "--json"])

    assert result.exit_code == 1
    assert "not-an-agent" in result.output


def test_list_json_includes_registered_agents() -> None:
    result = runner.invoke(app, ["agent", "list", "--json"])

    assert result.exit_code == 0
    names = json.loads(result.stdout)
    assert names == AgentFactory.registered_names()
    assert "claude-code" in names
    assert "terminus-2" in names
    assert "terminus" not in names


def test_list_plural_alias() -> None:
    result = runner.invoke(app, ["agents", "list", "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout) == AgentFactory.registered_names()


def test_schema_requires_options_model() -> None:
    result = runner.invoke(app, ["agent", "schema", "nop", "--json"])

    assert result.exit_code == 1
    assert "does not declare an options_model" in result.output


@pytest.mark.parametrize(
    "name,expected_field",
    [
        ("terminus-2", "max_turns"),
        ("computer-1", "desktop_width"),
        ("dspy-rlm", "max_iterations"),
        ("strands", "factory_path"),
    ],
)
def test_schema_json_covers_non_installed_agents(name, expected_field) -> None:
    result = runner.invoke(app, ["agent", "schema", name, "--json"])

    assert result.exit_code == 0
    schema = json.loads(result.stdout)
    assert expected_field in schema["properties"]


def test_hub_list_json_uses_deployed_catalog(monkeypatch) -> None:
    _mock_hub_catalog(monkeypatch)

    result = runner.invoke(app, ["agent", "list", "--hub", "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout) == ["claude-code", "codex"]


def test_retired_credential_mode_filter_is_not_accepted(monkeypatch) -> None:
    _mock_hub_catalog(monkeypatch)
    result = runner.invoke(
        app, ["agent", "list", "--hub", "--credential-mode", "gateway", "--json"]
    )
    assert result.exit_code == 2


def test_hub_schema_json_uses_deployed_schema(monkeypatch) -> None:
    _mock_hub_catalog(monkeypatch)

    result = runner.invoke(app, ["agent", "schema", "codex", "--hub", "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout) == {
        "type": "object",
        "properties": {"model": {"type": "string"}},
    }


def test_hub_schema_requires_declared_schema(monkeypatch) -> None:
    _mock_hub_catalog(monkeypatch)

    result = runner.invoke(app, ["agent", "schema", "claude-code", "--hub", "--json"])

    assert result.exit_code == 1
    assert "does not declare an options_model" in result.output


def test_hub_catalog_failure_does_not_fall_back_to_local(monkeypatch) -> None:
    async def fail(*args, **kwargs):
        raise HarborHubAgentCatalogError("catalog unavailable")

    monkeypatch.setattr("harbor.cli.agents.fetch_harbor_hub_agent_catalog", fail)

    result = runner.invoke(app, ["agent", "list", "--hub", "--json"])

    assert result.exit_code == 1
    assert "catalog unavailable" in result.output
    assert "claude-code" not in result.output


def test_auth_is_class_metadata_without_instantiation(monkeypatch) -> None:
    def fail_constructor(*args, **kwargs):
        raise AssertionError("Discovery must not construct an agent")

    monkeypatch.setattr(Codex, "__init__", fail_constructor)
    result = runner.invoke(app, ["agent", "auth", "codex", "--json"])
    assert result.exit_code == 0, result.output
    schema = json.loads(result.stdout)
    assert schema["agent"] == "codex"
    assert schema["supports_model_connection"] is True
    assert schema["api_key_destination_names"] == {"default": "OPENAI_API_KEY"}
    assert schema["base_url_destination_names"] == {"default": "OPENAI_BASE_URL"}
    assert "possible_api_key_destinations" not in schema
    assert "OPENAI_API_KEY" in schema["fallback_api_key_candidate_names"]
    assert "openai_responses" in schema["supported_api_formats"]


def test_auth_accepts_import_path() -> None:
    result = runner.invoke(
        app, ["agent", "auth", "harbor.agents.installed.codex:Codex", "--json"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["agent"] == "codex"


@pytest.mark.parametrize(
    ("agent", "supported_api_formats"),
    [
        ("fx", ["openai_chat_completions"]),
        ("fx-dev", ["openai_chat_completions"]),
        ("muse-code", ["openai_responses"]),
        (
            "copilot-cli",
            ["openai_chat_completions", "openai_responses", "anthropic_messages"],
        ),
    ],
)
def test_endpoint_agents_auth_exposes_custom_routing(
    agent: str, supported_api_formats: list[str]
) -> None:
    result = runner.invoke(app, ["agent", "auth", agent, "--json"])
    assert result.exit_code == 0, result.output
    schema = json.loads(result.stdout)
    assert schema["supports_overriding_base_url"] is True
    assert schema["supported_api_formats"] == supported_api_formats
    assert (
        schema["default_api_format_by_provider"]["default"] == supported_api_formats[0]
    )


@pytest.mark.parametrize(
    "name,supported",
    [
        ("codex", True),
        ("fx-dev", True),
        ("cline-cli", False),
        ("junie", False),
        ("nop", False),
    ],
)
def test_auth_reports_base_url_option_support(name, supported):
    result = runner.invoke(app, ["agent", "auth", name, "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["supports_overriding_base_url"] is supported


@pytest.mark.parametrize("name,supported", [("aider", True), ("junie", False)])
def test_options_schema_restricts_base_url_when_unsupported(name, supported):
    result = runner.invoke(app, ["agent", "schema", name, "--json"])
    assert result.exit_code == 0, result.output
    properties = json.loads(result.stdout)["properties"]
    assert "base_url" in properties
    assert (properties["base_url"].get("type") != "null") is supported


INVALID_NAMES = ["", "   ", "\t", "a\x00b", "a\nb", "a\x1bb", "a\x7fb"]
HOSTILE = "[bold red]x[/bold red] [/oops]"


@pytest.mark.parametrize("name", INVALID_NAMES)
@pytest.mark.parametrize("subcommand", ["schema", "auth"])
def test_local_lookup_rejects_blank_and_control_names(
    monkeypatch, subcommand, name
) -> None:
    def fail_lookup(*args, **kwargs):
        raise AssertionError("lookup must not run for invalid names")

    monkeypatch.setattr(
        "harbor.cli.agents.AgentFactory.get_agent_class_from_config", fail_lookup
    )
    result = runner.invoke(app, ["agent", subcommand, name, "--json"])
    assert result.exit_code == 1
    assert "Agent" in result.output


@pytest.mark.parametrize("name", INVALID_NAMES)
def test_hub_schema_rejects_blank_and_control_names(monkeypatch, name) -> None:
    async def fail_fetch(*args, **kwargs):
        raise AssertionError("hub lookup must not run for invalid names")

    monkeypatch.setattr("harbor.cli.agents.fetch_harbor_hub_agent_catalog", fail_fetch)
    result = runner.invoke(app, ["agent", "schema", name, "--hub", "--json"])
    assert result.exit_code == 1
    assert "Agent" in result.output


def test_local_unknown_name_error_is_literal() -> None:
    result = runner.invoke(app, ["agent", "schema", "[bold]nope[/bold]", "--json"])
    assert result.exit_code == 1
    assert "[bold]nope[/bold]" in result.output.replace("\n", "")


def test_hub_unknown_name_error_is_literal(monkeypatch) -> None:
    async def fetch_catalog(*args, **kwargs):
        return {}

    monkeypatch.setattr(
        "harbor.cli.agents.fetch_harbor_hub_agent_catalog", fetch_catalog
    )
    result = runner.invoke(app, ["agent", "schema", "[b]x[/b]", "--hub"])
    assert result.exit_code == 1
    assert "Unknown Harbor Hub agent: [b]x[/b]" in result.output


def test_hub_catalog_error_is_literal(monkeypatch) -> None:
    async def fail(*args, **kwargs):
        raise HarborHubAgentCatalogError("down [/oops]")

    monkeypatch.setattr("harbor.cli.agents.fetch_harbor_hub_agent_catalog", fail)
    result = runner.invoke(app, ["agent", "list", "--hub"])
    assert result.exit_code == 1
    assert "Error: down [/oops]" in result.output


@pytest.mark.parametrize("hub", [False, True])
def test_schema_renderer_value_error_is_cli_error(monkeypatch, hub) -> None:
    _mock_hub_catalog(monkeypatch)

    def fail_render(name, schema):
        raise ValueError("bad [/oops]")

    monkeypatch.setattr("harbor.cli.agents.print_options_table", fail_render)
    args = ["agent", "schema", "codex"] + (["--hub"] if hub else [])
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert "Error: bad [/oops]" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("hub", [False, True])
def test_schema_json_skips_renderer(monkeypatch, hub) -> None:
    _mock_hub_catalog(monkeypatch)

    def fail_render(name, schema):
        raise ValueError("renderer must not run")

    monkeypatch.setattr("harbor.cli.agents.print_options_table", fail_render)
    args = ["agent", "schema", "codex", "--json"] + (["--hub"] if hub else [])
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output


def test_list_table_cells_are_literal(monkeypatch) -> None:
    monkeypatch.setattr(
        "harbor.cli.agents.AgentFactory.registered_names", lambda: [HOSTILE]
    )
    result = runner.invoke(app, ["agent", "list"])
    assert result.exit_code == 0, result.output
    assert HOSTILE in result.output


def test_hub_list_table_cells_are_literal(monkeypatch) -> None:
    async def fetch_catalog(*args, **kwargs):
        return {HOSTILE: None}

    monkeypatch.setattr(
        "harbor.cli.agents.fetch_harbor_hub_agent_catalog", fetch_catalog
    )
    result = runner.invoke(app, ["agent", "list", "--hub"])
    assert result.exit_code == 0, result.output
    assert HOSTILE in result.output


def test_auth_table_cells_are_literal(monkeypatch) -> None:
    provider = ProviderAccess(
        api_key_candidate_names=["[b]KEY[/b]"],
        base_url_candidate_names=["[x]URL"],
        extra_env_names=["[/oops]ENV"],
        base_urls={ModelApiFormat.OPENAI_RESPONSES: "https://[i]h[/i].test"},
        default_api_format=ModelApiFormat.OPENAI_RESPONSES,
    )
    monkeypatch.setitem(PROVIDERS, "[red]prov[/red]", provider)

    class FakeAgent:
        MODEL_CONNECTION = ModelConnectionSpec(
            default_provider="[red]prov[/red]",
            agent_provider_access=ProviderAccess(
                api_key_candidate_names=["[u]FALLBACK[/u]"],
                base_url_candidate_names=["[y]base"],
            ),
            supported_api_formats=[ModelApiFormat.OPENAI_RESPONSES],
            api_key_destination_names={"[a]route[/a]": "[b]dest[/b]"},
            base_url_destination_names={"[c]r[/c]": "[z]d"},
            default_api_format_by_provider={
                "[red]prov[/red]": ModelApiFormat.OPENAI_RESPONSES
            },
        )
        capabilities = Codex.capabilities

        @classmethod
        def name(cls) -> str:
            return "fake"

    monkeypatch.setattr(
        "harbor.cli.agents._resolve_agent_class", lambda name: FakeAgent
    )
    result = runner.invoke(app, ["agent", "auth", "fake"])
    assert result.exit_code == 0, result.output
    for literal in (
        "[red]prov[/red]",
        "[b]KEY[/b]",
        "[x]URL",
        "[/oops]ENV",
        "[u]FALLBACK[/u]",
        "[y]base",
        "[a]route[/a]: [b]dest[/b]",
        "[c]r[/c]: [z]d",
        "[red]prov[/red]: openai_responses",
    ):
        assert literal in result.output
