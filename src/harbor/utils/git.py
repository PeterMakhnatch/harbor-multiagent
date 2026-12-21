"""Shared Git reference parsing."""

import re

_SHA_PATTERN = re.compile(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")


def _validate_sha(sha: str) -> str:
    if _SHA_PATTERN.fullmatch(sha) is None:
        raise ValueError(f"Invalid Git SHA: {sha}")
    return sha


def select_ls_remote_sha(output: str, ref: str, *, exact: bool = False) -> str:
    """Pick the SHA for *ref* from ``git ls-remote <url> <ref>`` output.

    ``git ls-remote`` treats *ref* as a suffix pattern, so ``main`` also
    matches refs such as ``refs/remotes/*/main``.
    Prefer exact matches first, then non-review suffix matches, then
    first line match. Set exact=True to reject suffix-only matches.
    """
    if not ref.strip():
        raise ValueError("Git ref must not be empty")

    remotes = [
        line.split("\t", 1)
        for line in output.strip().splitlines()
        if line.strip() and "\t" in line
    ]

    for target in (ref, f"refs/heads/{ref}", f"refs/tags/{ref}", f"refs/{ref}"):
        for sha, refname in remotes:
            if refname == target:
                return _validate_sha(sha)

    if exact or not remotes:
        raise ValueError(f"No exact matching Git ref: {ref}")

    for sha, refname in remotes:
        if refname.endswith(f"/{ref}") and not refname.startswith("refs/for/"):
            return _validate_sha(sha)

    return _validate_sha(remotes[0][0])
