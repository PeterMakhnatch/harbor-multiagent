import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import uuid4

from harbor.models.task.config import MCPServerConfig
from harbor.utils.env import (
    is_sensitive_env_key,
    is_sensitive_header_name,
    resolve_embedded_env_vars,
    sensitive_header_secrets,
)

_HTTP_HEADER_NAME_PATTERN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_CONTROL_CHAR_PATTERN = re.compile(r"[\x00-\x1f\x7f-\x9f]")


@dataclass(frozen=True)
class MCPHeaderEnv:
    """MCP HTTP headers resolved into a private exec env for native clients.

    Agent configs reference the generated variables instead of embedding
    resolved values, so credentials only travel through the exec env.
    """

    # Server name -> header name -> generated env variable.
    refs: dict[str, dict[str, str]]
    # Generated env variable -> resolved header value.
    env: dict[str, str]
    # Resolved credentials to scrub from persisted trial output.
    secrets: frozenset[str]


def resolve_mcp_header_env(
    servers: Sequence[MCPServerConfig], get_env: Callable[[str], str | None]
) -> MCPHeaderEnv:
    """Resolve the ``${VAR}`` templates in every server's headers.

    Raises:
        ValueError: If names are invalid, header resolution fails, or a
            resolved value contains control characters.
    """
    # ACP target and user agents share an exec environment, so each agent
    # gets its own names. AUTH in the name makes command logging redact them.
    prefix = f"MCP_AUTH_{uuid4().hex.upper()}"
    refs: dict[str, dict[str, str]] = {}
    env: dict[str, str] = {}
    secrets: set[str] = set()
    missing_name: str | None = None

    def get_header_env(name: str) -> str | None:
        nonlocal missing_name
        missing_name = None
        value = get_env(name)
        if value is None:
            missing_name = name
        if value and is_sensitive_env_key(name):
            secrets.add(value)
        return value

    for server_index, server in enumerate(servers):
        if _CONTROL_CHAR_PATTERN.search(server.name):
            raise ValueError(f"Invalid MCP server name at index {server_index}")
        if not server.headers:
            continue
        server_refs = refs.setdefault(server.name, {})
        for header_index, (name, value) in enumerate(server.headers.items()):
            if not _HTTP_HEADER_NAME_PATTERN.fullmatch(name):
                raise ValueError(
                    f"Invalid MCP HTTP header name at index {header_index} "
                    f"for server '{server.name}'"
                )
            where = f"MCP server '{server.name}' header '{name}'"
            missing_name = None
            try:
                resolved = resolve_embedded_env_vars(value, get_header_env)
            except ValueError as exc:
                detail = "Failed to resolve header value"
                if missing_name is not None:
                    missing_detail = f"Environment variable '{missing_name}' is not set"
                    if exc.args == (missing_detail,):
                        detail = missing_detail
                if exc.args == ("Invalid environment variable template",):
                    detail = "Invalid environment variable template"
                raise ValueError(f"{where}: {detail}") from None
            if _CONTROL_CHAR_PATTERN.search(resolved):
                raise ValueError(
                    f"{where} must not contain newlines or other control characters"
                )

            variable = f"{prefix}_{server_index}_{header_index}"
            server_refs[name] = variable
            env[variable] = resolved
            if is_sensitive_header_name(name):
                secrets.update(sensitive_header_secrets(resolved))
    return MCPHeaderEnv(refs=refs, env=env, secrets=frozenset(secrets))
