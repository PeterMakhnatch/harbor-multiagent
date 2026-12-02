"""CLI views of the public agent names and options discovery resources."""

from __future__ import annotations

from typing import Any

import httpx

from harbor.api.client import HarborAPIError, create_client
from harbor.auth.errors import AuthenticationError


class HarborHubAgentCatalogError(RuntimeError):
    """The deployed agent discovery resources could not be loaded."""


def _validated_unique_names(names: Any) -> list[str]:
    if not isinstance(names, list):
        raise ValueError("Harbor Hub agent names must be a list")
    unique_names = []
    seen = set()
    for name in names:
        if not isinstance(name, str) or not name:
            raise ValueError("Harbor Hub agent names must be non-empty strings")
        if name not in seen:
            seen.add(name)
            unique_names.append(name)
    return unique_names


async def fetch_harbor_hub_agent_catalog(
    agent_names: list[str] | None = None, *, include_options: bool = True
) -> dict[str, dict[str, Any] | None]:
    """Load names, and options only for requested agents, through native SDK calls.

    A listed agent whose options endpoint returns 404 has no declared schema.
    """
    try:
        async with create_client() as client:
            names = _validated_unique_names((await client.agents.list()).agents)
            selected = set(agent_names if agent_names is not None else names)
            entries = {}
            for name in names:
                schema = None
                if include_options and name in selected:
                    try:
                        schema = await client.agents.get_options(name=name)
                    except HarborAPIError as exc:
                        if exc.status_code != 404:
                            raise
                    if schema is not None and not isinstance(schema, dict):
                        raise ValueError(
                            f"Harbor Hub options for agent {name!r} must be a dict"
                        )
                entries[name] = schema
        return entries
    except (HarborAPIError, AuthenticationError, httpx.HTTPError, ValueError) as exc:
        raise HarborHubAgentCatalogError(
            f"Could not load Harbor Hub agent discovery: {exc}"
        ) from exc
