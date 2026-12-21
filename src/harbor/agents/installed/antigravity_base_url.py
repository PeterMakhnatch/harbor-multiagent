"""Transport policy for a custom Gemini endpoint, shared by both agy agents.

Both the CLI and the SDK send ``GEMINI_API_KEY`` to whatever host
``GOOGLE_GEMINI_BASE_URL`` names, so both need the same checks on it.
"""

import logging
import re
from collections.abc import Callable
from urllib.parse import urlparse

from harbor.utils.env import is_bool_env_value, parse_bool_env_value


def http_endpoint_scheme(base_url: str, *, name: str) -> str:
    if any(c.isspace() for c in base_url):
        raise ValueError(
            f"{name} contains whitespace; set a single absolute http(s) URL"
        )
    if re.search(r"[\x00-\x1f\x7f-\x9f]", base_url):
        raise ValueError(f"{name} contains control characters")
    try:
        parsed = urlparse(base_url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.port == 0
        ):
            raise ValueError
        if "#" in base_url or "\\" in base_url:
            raise ValueError
        if "@" not in parsed.netloc and not re.fullmatch(
            r"(?:\[[^]]+\]|[\w.-]+)(?::[0-9]+)?", parsed.netloc
        ):
            raise ValueError
    except ValueError:
        raise ValueError(
            f"{name} must be an absolute http(s) URL with a valid host and port and no fragment"
        ) from None
    if "@" in parsed.netloc:
        raise ValueError(f"{name} must not embed credentials (userinfo)")
    return parsed.scheme


def validate_base_url(
    base_url: str,
    get_env: Callable[[str], str | None],
    logger: logging.Logger,
) -> None:
    """Enforce the transport policy for a custom Gemini endpoint.

    The agent sends ``GEMINI_API_KEY`` to this URL, so it must be https by
    default; plain http needs an explicit
    ``HARBOR_ALLOW_INSECURE_MODEL_BASE_URL=true`` opt-out (local gateways
    reached via ``host.docker.internal`` cannot easily serve trusted TLS
    from inside task containers). Error messages never echo the URL -- it
    can embed credentials.
    """
    scheme = http_endpoint_scheme(base_url, name="GOOGLE_GEMINI_BASE_URL")
    if scheme == "http":
        allow = get_env("HARBOR_ALLOW_INSECURE_MODEL_BASE_URL")
        if allow and allow.strip() and not is_bool_env_value(allow):
            raise ValueError(
                "Invalid value for 'HARBOR_ALLOW_INSECURE_MODEL_BASE_URL': "
                "cannot parse value as bool (expected true/false/1/0/yes/no)"
            )
        if (
            allow is None
            or not allow.strip()
            or not parse_bool_env_value(
                allow, name="HARBOR_ALLOW_INSECURE_MODEL_BASE_URL"
            )
        ):
            raise ValueError(
                "GOOGLE_GEMINI_BASE_URL uses plain HTTP and would send "
                "GEMINI_API_KEY without transport encryption. Use an "
                "https:// endpoint, or explicitly set "
                "HARBOR_ALLOW_INSECURE_MODEL_BASE_URL=true for a trusted "
                "local/test endpoint."
            )
        logger.warning(
            "GOOGLE_GEMINI_BASE_URL uses plain http; the Gemini API key "
            "will be sent in cleartext"
        )
