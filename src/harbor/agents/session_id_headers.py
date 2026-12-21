import re

_HTTP_HEADER_NAME_PATTERN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_MAX_HEADER_NAMES = 32
_MAX_HEADER_NAME_LENGTH = 256
_RESERVED_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
    }
)


def validate_session_id_headers(
    session_id_headers: list[str] | None,
) -> list[str] | None:
    """Validate and copy configured HTTP session header names."""
    if session_id_headers is None:
        return None
    if not isinstance(session_id_headers, list):
        raise ValueError("session_id_headers must be a list of valid HTTP header names")
    if len(session_id_headers) > _MAX_HEADER_NAMES:
        raise ValueError(
            f"session_id_headers must contain at most {_MAX_HEADER_NAMES} header names"
        )
    seen: set[str] = set()
    for header_name in session_id_headers:
        if (
            not isinstance(header_name, str)
            or len(header_name) > _MAX_HEADER_NAME_LENGTH
            or _HTTP_HEADER_NAME_PATTERN.fullmatch(header_name) is None
        ):
            raise ValueError(
                "Invalid HTTP header name in session_id_headers: expected an HTTP "
                f"token of at most {_MAX_HEADER_NAME_LENGTH} characters"
            )
        normalized_name = header_name.lower()
        if normalized_name in _RESERVED_HEADER_NAMES:
            raise ValueError("Reserved HTTP header name in session_id_headers")
        if normalized_name in seen:
            raise ValueError("Duplicate HTTP header name in session_id_headers")
        seen.add(normalized_name)
    return list(session_id_headers)
