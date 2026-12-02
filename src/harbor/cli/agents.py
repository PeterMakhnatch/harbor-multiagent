import json
from typing import Annotated, Any, NoReturn

from rich.console import Console
from rich.markup import escape
from rich.table import Table
from typer import Argument, Option, Typer

from harbor.agents.agent_auth_resolution import (
    PROVIDERS,
    ModelConnectionSpec,
)
from harbor.agents.base import BaseAgent
from harbor.agents.factory import AgentFactory
from harbor.cli.options import print_options_table, validate_cli_name
from harbor.cli.utils import run_async
from harbor.hub.agent_catalog import (
    HarborHubAgentCatalogError,
    fetch_harbor_hub_agent_catalog,
)
from harbor.models.trial.config import AgentConfig

agents_app = Typer(
    no_args_is_help=True, context_settings={"help_option_names": ["-h", "--help"]}
)
console = Console()


def _abort(message: object) -> NoReturn:
    console.print(f"[red]Error:[/red] {escape(str(message))}")
    raise SystemExit(1) from None


def _load_hub_catalog(
    agent_names: list[str] | None = None, *, include_options: bool = True
) -> dict[str, dict[str, Any] | None]:
    try:
        return run_async(
            fetch_harbor_hub_agent_catalog(agent_names, include_options=include_options)
        )
    except HarborHubAgentCatalogError as exc:
        _abort(exc)


def _resolve_agent_class(name: str) -> type[BaseAgent]:
    validate_cli_name(name, "Agent")
    try:
        return AgentFactory.get_agent_class_from_config(AgentConfig(name=name))
    except (TypeError, ValueError) as exc:
        _abort(exc)


@agents_app.command("schema")
def schema_cmd(
    name: Annotated[
        str,
        Argument(help="Agent name, or a local import path (module.path:ClassName)."),
    ],
    as_json: Annotated[
        bool,
        Option("--json", help="Print the options JSON Schema."),
    ] = False,
    hub: Annotated[
        bool,
        Option("--hub", help="Use the agents deployed on Harbor Hub."),
    ] = False,
) -> None:
    """Print the user-facing kwargs an agent accepts."""
    try:
        if hub:
            validate_cli_name(name, "Agent")
            catalog = _load_hub_catalog([name])
            if name not in catalog:
                _abort(f"Unknown Harbor Hub agent: {name}")
            title, schema = name, catalog[name]
            if schema is None:
                _abort(f"Agent {name!r} does not declare an options_model")
        else:
            agent_class = _resolve_agent_class(name)
            title, schema = agent_class.name(), agent_class.options_schema()
        if as_json:
            print(json.dumps(schema, indent=2, ensure_ascii=False))
        else:
            print_options_table(title, schema)
    except ValueError as exc:
        _abort(exc)


@agents_app.command("list")
def list_cmd(
    as_json: Annotated[
        bool,
        Option("--json", help="Print agent names as JSON."),
    ] = False,
    hub: Annotated[
        bool,
        Option("--hub", help="Use the agents deployed on Harbor Hub."),
    ] = False,
) -> None:
    """List local or deployed Harbor Hub agent names."""
    if hub:
        names = sorted(_load_hub_catalog(include_options=False))
    else:
        names = AgentFactory.registered_names()
    if as_json:
        print(json.dumps(names, indent=2, ensure_ascii=False))
        return

    table = Table(title="Harbor Hub agents" if hub else "Agents", show_lines=False)
    table.add_column("Name", style="cyan")
    for name in names:
        table.add_row(escape(name))
    console.print(table)


def _agent_auth_settings(agent_class: type[BaseAgent]) -> dict[str, Any]:
    spec = agent_class.MODEL_CONNECTION or ModelConnectionSpec()
    provider = PROVIDERS.get(spec.default_provider or "")
    default_url = provider.base_url if provider else None
    return {
        "agent": agent_class.name(),
        "supports_model_connection": agent_class.MODEL_CONNECTION is not None,
        "supports_overriding_base_url": agent_class.MODEL_CONNECTION is not None
        and agent_class.capabilities.base_url,
        "default_provider": spec.default_provider,
        "provider_api_key_candidate_names": list(provider.api_key_candidate_names)
        if provider
        else [],
        "provider_base_url_candidate_names": list(provider.base_url_candidate_names)
        if provider
        else [],
        "provider_extra_env_names": list(provider.extra_env_names) if provider else [],
        "fallback_api_key_candidate_names": list(
            spec.agent_provider_access.api_key_candidate_names
        ),
        "fallback_base_url_candidate_names": list(
            spec.agent_provider_access.base_url_candidate_names
        ),
        "api_key_destination_names": {
            str(name): destination
            for name, destination in spec.api_key_destination_names.items()
        },
        "base_url_destination_names": {
            str(name): destination
            for name, destination in spec.base_url_destination_names.items()
        },
        "supported_api_formats": [
            api_format.value for api_format in spec.supported_api_formats
        ],
        "default_base_url": default_url,
        "default_api_format_by_provider": {
            provider: api_format.value
            for provider, api_format in spec.default_api_format_by_provider.items()
        },
    }


@agents_app.command("auth")
def auth_cmd(
    name: Annotated[
        str,
        Argument(help="Agent name or import path."),
    ],
    as_json: Annotated[
        bool,
        Option("--json", help="Print agent auth resolution settings as JSON."),
    ] = False,
) -> None:
    """Show agent auth resolution settings: API keys, endpoints, and API formats."""
    schema = _agent_auth_settings(_resolve_agent_class(name))
    if as_json:
        print(json.dumps(schema, indent=2, ensure_ascii=False))
        return
    provider_table = Table(
        title="Harbor provider defaults (bypassed by --skip-model-parsing-and-provider-mapping)",
        show_lines=False,
    )
    provider_table.add_column("Setting")
    provider_table.add_column("Value")
    provider_table.add_row(
        "Default provider", escape(schema["default_provider"] or "none")
    )
    provider_table.add_row(
        "Default base URL", escape(schema["default_base_url"] or "none")
    )
    for label, key in (
        ("Provider API key names", "provider_api_key_candidate_names"),
        ("Provider base URL names", "provider_base_url_candidate_names"),
        ("Provider extra environment variables", "provider_extra_env_names"),
    ):
        provider_table.add_row(label, escape(", ".join(schema[key]) or "none"))
    console.print(provider_table)
    table = Table(title="Agent connection settings", show_lines=False)
    table.add_column("Setting")
    table.add_column("Contract")
    for label, key in (
        ("Default API key names", "fallback_api_key_candidate_names"),
        ("API key injected into", "api_key_destination_names"),
        ("Default base URL name", "fallback_base_url_candidate_names"),
        ("Base URL injected into", "base_url_destination_names"),
        ("Supported API formats", "supported_api_formats"),
    ):
        value = schema[key]
        display = (
            (", ".join(value) or "none")
            if isinstance(value, list)
            else str(value or "none")
        )
        if key in {"api_key_destination_names", "base_url_destination_names"}:
            display = (
                "\n".join(f"{route}: {name or 'none'}" for route, name in value.items())
                or "none"
            )
            if not value and schema["supports_model_connection"]:
                display = (
                    "Determined by model slug and API format"
                    if key == "api_key_destination_names"
                    else "unknown"
                )
        table.add_row(label, escape(display))
    table.add_row(
        "Default API formats",
        escape(
            "; ".join(
                f"{provider}: {model_api_format}"
                for provider, model_api_format in schema[
                    "default_api_format_by_provider"
                ].items()
            )
            or "none"
        ),
    )
    table.add_row(
        "Accepts custom base URL",
        "yes (--base-url)" if schema["supports_overriding_base_url"] else "no",
    )
    table.add_row(
        "Accepts credential selector",
        "yes (--api-key-name)" if schema["supports_model_connection"] else "no",
    )
    console.print(table)
