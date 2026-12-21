"""Agent auth resolution diagnostics for inspection and local dry runs."""

import os
import re
import unicodedata
from typing import Any
from urllib.parse import urlsplit

from rich.console import Console
from rich.table import Table
from rich.text import Text

from harbor.agents.agent_auth_resolution import (
    MissingModelCredentialError,
    resolved_agent_model_config,
)
from harbor.models.bridge import BridgeKind
from harbor.models.job.config import JobConfig
from harbor.models.model_api_format import ModelApiFormat
from harbor.models.trial.config import AgentConfig
from harbor.utils.env import resolve_env_vars


class AgentAuthResolutionError(ValueError):
    """Invalid input to agent authentication diagnostics."""


def _has_control(value: str) -> bool:
    return any(
        unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in value
    )


def _is_identifier(value: str) -> bool:
    return bool(value) and value.isprintable() and " " not in value


def _check_env_name(name: str) -> None:
    if not _is_identifier(name) or "=" in name:
        raise AgentAuthResolutionError("Invalid environment variable name")


def _check_credential(value: str | None) -> None:
    if value and (_has_control(value) or value != value.strip()):
        raise AgentAuthResolutionError(
            "API key contains control characters or surrounding whitespace"
        )


def _check_endpoint(value: str | None) -> None:
    if not value:
        return
    if _has_control(value) or any(char.isspace() for char in value):
        raise AgentAuthResolutionError(
            "Base URL contains whitespace or control characters"
        )
    url = urlsplit(value)
    if url.scheme not in {"http", "https"} or not url.hostname:
        raise AgentAuthResolutionError("Base URL must be an absolute HTTP(S) URL")


def _validate_candidates(details: dict[str, Any], scoped: dict[str, str]) -> None:
    for field, validate in (
        ("api_key_precedence", _check_credential),
        ("base_url_precedence", _check_endpoint),
    ):
        for row in details[field]:
            name = row["name"]
            if name is not None:
                _check_env_name(name)
                validate(scoped.get(name))
                validate(os.environ.get(name))
            if field == "api_key_precedence":
                # The adapter may select a native credential not found in either env.
                validate(row["value"])
    _check_credential(details["api_key_preview"])
    _check_endpoint(details["resolved_base_url"])
    _check_endpoint(details["inferred_base_url"])


def _agent_auth_details(
    config: AgentConfig, *, bridge: BridgeKind | None = None
) -> dict[str, Any]:
    selector = config.model_api_key_name
    if selector is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", selector):
        raise AgentAuthResolutionError(
            "--api-key-name must name an environment variable"
        )
    api_format = config.model_api_format or config.kwargs.get("model_api_format")
    if api_format is not None and api_format not in ModelApiFormat:
        raise AgentAuthResolutionError("Invalid model API format")
    try:
        method = config.kwargs.get("authenticate_method_id")
        if config.name == "acp" and method is not None and not _is_identifier(method):
            raise AgentAuthResolutionError("Invalid ACP authentication method ID")
        for name in config.env:
            _check_env_name(name)
        _check_endpoint(
            config.base_url
            if config.base_url is not None
            else config.kwargs.get("base_url")
        )
        details = resolved_agent_model_config(config, bridge=bridge)
        _validate_candidates(details, resolve_env_vars(config.env))
    except MissingModelCredentialError:
        error: ValueError = MissingModelCredentialError(
            f"Environment variable '{selector}' selected by --api-key-name is not set"
            if selector is not None
            and selector not in config.env
            and selector not in os.environ
            else "A required model credential is not set"
        )
    except AgentAuthResolutionError:
        raise
    except (ValueError, TypeError, AttributeError, LookupError, OSError, RuntimeError):
        # Native configuration, environment parsing, and adapter errors may quote
        # credential values. Never pass those messages to the caller or console.
        error = AgentAuthResolutionError("Invalid agent authentication configuration")
    else:
        return details
    raise error


def credential_status(details: dict[str, Any], *, missing_style: str) -> Text:
    if not details["supports_model_connection"]:
        return Text("No agent auth resolution", style="dim")
    if details["api_key_status"] == "empty":
        return Text(
            f"{details['api_key_source_name']} is empty; fallback is suppressed",
            style=missing_style,
        )
    names = (
        details["provider_api_key_candidate_names"]
        or details["default_api_key_candidate_names"]
    )
    hint = f" Set {names[0]} or use --api-key-name." if names else ""
    return Text("No API key selected." + hint, style=missing_style)


def job_agent_auth_resolution(config: JobConfig) -> list[dict[str, Any]]:
    """Inspect configured agents without resolving tasks or constructing agents."""
    # Derived jobs must first establish which trials will actually run inference.
    if config.source_jobs:
        return []
    bridge = config.user_agent.bridge.kind if config.user_agent is not None else None
    details = [_agent_auth_details(agent, bridge=bridge) for agent in config.agents]
    if config.user_agent is not None:
        details.append(
            {**_agent_auth_details(config.user_agent), "role": "simulated user"}
        )
    return details


def _precedence_text(candidates: list[dict[str, Any]]) -> Text:
    result = Text()
    for index, candidate in enumerate(candidates, 1):
        if index > 1:
            result.append("\n")
        label = " ".join(
            part for part in (candidate["source"], candidate["name"]) if part
        )
        status = (
            "selected"
            if candidate["selected"]
            else "not selected"
            if candidate["supplied"]
            else "not set"
        )
        value = candidate["value"]
        suffix = (
            f" ({value})"
            if value
            else " (empty)"
            if candidate["supplied"] and value == ""
            else ""
        )
        result.append(
            f"{index}. {label} — {status}{suffix}",
            style="green" if candidate["selected"] else "red",
        )
    return result if candidates else Text("No agent auth resolution", style="dim")


def print_job_agent_auth_resolution(config: JobConfig, console: Console) -> None:
    for item in job_agent_auth_resolution(config):
        label = item["agent"]
        if item.get("role"):
            label += f" ({item['role']})"
        if item["bridge"]:
            label += f" ({item['bridge']})"
        table = Table(
            title=Text(f"{label} agent auth resolution (dry run)"), show_lines=True
        )
        table.add_column("Setting", no_wrap=True)
        table.add_column("Value")
        for name, value in (
            ("Parsed provider", Text(item["provider"] or "Not resolved")),
            ("Resolved model", Text(item["resolved_model"] or "Agent default")),
            (
                "Endpoint",
                Text(
                    item["resolved_base_url"]
                    or (
                        f"{item['inferred_base_url']} (best guess; not injected)"
                        if item["inferred_base_url"]
                        else "Agent/SDK default (unknown)"
                    )
                ),
            ),
            ("API format", Text(item["model_api_format"] or "Agent/SDK default")),
            ("API key precedence", _precedence_text(item["api_key_precedence"])),
            ("Base URL precedence", _precedence_text(item["base_url_precedence"])),
        ):
            table.add_row(name, value)
        console.print(table)
        if item["api_key_status"] != "selected":
            console.print(credential_status(item, missing_style="red"))
    console.print(
        "Keys and model availability were not verified. "
        "Native login or other authentication may apply when no API key is found."
    )
