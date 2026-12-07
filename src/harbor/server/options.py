"""Discover built-in configuration schemas without constructing providers."""

from typing import Any, Literal
from unicodedata import category

from harbor.agents.factory import AgentFactory
from harbor.environments.factory import EnvironmentFactory
from harbor.models.agent.name import AgentName
from harbor.models.environment_type import EnvironmentType
from harbor.server.models import APIError
from harbor.utils.logger import logger


def _unexpected_error() -> APIError:
    logger.debug("Option schema discovery failed", exc_info=True)
    return APIError("InternalServerError", "An unexpected error occurred", 500)


def options_schema(kind: Literal["agent", "sandbox"], name: str) -> dict[str, Any]:
    if not name.strip() or any(category(char) == "Cc" for char in name):
        raise APIError("NotFound", "Unknown option name.", 404)
    try:
        names = (
            AgentFactory.registered_names()
            if kind == "agent"
            else EnvironmentFactory.registered_names()
        )
        known = name in names
    except Exception:
        raise _unexpected_error() from None
    if not known:
        raise APIError("NotFound", f"Unknown {kind}: {name}.", 404)
    try:
        provider = (
            AgentFactory.get_agent_class(AgentName(name))
            if kind == "agent"
            else EnvironmentFactory.get_environment_class(EnvironmentType(name))
        )
    except Exception as exc:
        if isinstance(exc, ImportError) or (
            isinstance(exc, ValueError) and isinstance(exc.__cause__, ImportError)
        ):
            raise APIError(
                "ServiceUnavailable",
                f"The {kind} '{name}' requires dependencies unavailable on this server.",
                503,
            ) from None
        raise _unexpected_error() from None
    try:
        if provider.options_model is not None:
            return provider.options_schema()
    except Exception:
        raise _unexpected_error() from None
    raise APIError(
        "NotFound",
        f"The {kind} '{name}' does not declare an options schema.",
        404,
    )
