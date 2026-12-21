"""Helpers for optional (extra) dependencies.

Cloud-provider SDKs are optional extras so that ``pip install harbor`` stays
lean.  The utilities here produce clear, actionable error messages when a
user tries to use a feature that requires a missing extra.
"""

import re


_DISTRIBUTION_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")


class MissingExtraError(ImportError):
    """Raised when an optional dependency is not installed.

    Parameters
    ----------
    package:
        The PyPI package name that is missing (e.g. ``"daytona"``).
    extra:
        The ``harbor`` extra that provides this package (e.g. ``"daytona"``).
    """

    def __init__(self, *, package: str, extra: str, hint: str | None = None) -> None:
        if not isinstance(package, str) or not _DISTRIBUTION_NAME.fullmatch(package):
            raise ValueError("Invalid optional dependency package name")
        if not isinstance(extra, str) or not _DISTRIBUTION_NAME.fullmatch(extra):
            raise ValueError("Invalid Harbor extra name")
        self.package = package
        self.extra = extra
        hint_line = (
            hint
            if hint is not None
            else "Or install all cloud environments with 'harbor[cloud]'."
        )
        message = (
            f"The '{package}' package is required but not installed. "
            f"Install it with:\n"
            f"  pip install 'harbor[{extra}]'\n"
            f"  uv tool install 'harbor[{extra}]'"
        )
        if hint_line:
            message = f"{message}\n{hint_line}"
        super().__init__(message)
