from collections.abc import Sequence
from fnmatch import fnmatch


def _validate_no_ascii_controls(values: Sequence[str], label: str) -> None:
    for index, value in enumerate(values):
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError(
                f"Invalid {label} at index {index}: "
                f"ASCII control characters are not allowed: {value!r}"
            )


def filter_paths_by_patterns(
    paths: Sequence[str],
    *,
    include: Sequence[str] | None = None,
    exclude: Sequence[str] | None = None,
) -> list[str]:
    """Filter relative file paths with fnmatch glob patterns.

    Mirrors dataset task filtering semantics: ``include`` narrows the set to
    matching paths when set, then ``exclude`` removes matches, so exclude wins
    on overlap. Note that fnmatch's ``*`` also matches ``/``.
    """
    _validate_no_ascii_controls(paths, "path")
    if include is not None:
        _validate_no_ascii_controls(include, "include pattern")
    if exclude is not None:
        _validate_no_ascii_controls(exclude, "exclude pattern")

    selected = list(paths)
    if include:
        selected = [
            path
            for path in selected
            if any(fnmatch(path, pattern) for pattern in include)
        ]
    if exclude:
        selected = [
            path
            for path in selected
            if not any(fnmatch(path, pattern) for pattern in exclude)
        ]
    return selected
