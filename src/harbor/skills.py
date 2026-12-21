from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from harbor.utils.git import select_ls_remote_sha

__all__ = [
    "SKILL_FILE_NAME",
    "ResolvedRepo",
    "ResolvedSkill",
    "compute_skill_digest",
    "get_git_skill_metadata",
    "resolve_repo_source",
    "resolve_skill_sources",
    "resolve_skills",
    "select_ls_remote_sha",
]

if sys.platform != "win32":
    import fcntl
else:
    fcntl = None

logger = logging.getLogger(__name__)

SKILL_FILE_NAME = "SKILL.md"

_CACHE_DIR = Path.home() / ".cache" / "harbor" / "skills"

_DEFAULT_SKILL_SUBDIR = "skills"

_SHORTHAND_RE = re.compile(
    r"^(?P<org>[A-Za-z0-9._-]+)/(?P<name>[A-Za-z0-9._-]+)(?:@(?P<ref>.+))?$"
)
_SEGMENT_RE = re.compile(r"(?!-)(?!\.\.?\Z)[A-Za-z0-9._-]+")
_HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?")
_UNSAFE_CHAR_RE = re.compile(r"[\s\x00-\x1f\x7f\\]")
_RESOLVED_SHA_RE = re.compile(r"[0-9a-fA-F]{40,64}")
_CHECKOUT_SHA_RE = re.compile(r"[0-9a-fA-F]{4,64}")

_MAX_SKILL_FILES = 10_000
_MAX_SKILL_FILE_BYTES = 64 * 1024 * 1024
_MAX_SKILL_TOTAL_BYTES = 256 * 1024 * 1024
_DIGEST_CHUNK_BYTES = 64 * 1024

_GIT_HARDENING_CONFIG = (
    ("core.hooksPath", os.devnull),
    ("core.fsmonitor", "false"),
    ("core.symlinks", "false"),
    ("submodule.recurse", "false"),
    ("protocol.ext.allow", "never"),
)


@dataclass(frozen=True)
class ResolvedRepo:
    """Parsed representation of a git skill source."""

    host: str
    org: str
    name: str
    ref: str | None = None
    subdir: str | None = None

    @property
    def clone_url(self) -> str:
        return f"https://{self.host}/{self.org}/{self.name}.git"

    @property
    def display_url(self) -> str:
        return f"https://{self.host}/{self.org}/{self.name}"


@dataclass(frozen=True)
class ResolvedSkill:
    name: str
    source: Path


def resolve_repo_source(value: str) -> ResolvedRepo:
    """Parse a git source string into a ResolvedRepo.

    Accepts:
    - org/name          -> github.com/org/name, ref=None
    - org/name@ref      -> github.com/org/name, ref=ref
    - https://github.com/org/name
    - https://github.com/org/name/tree/branch/subdir
    """
    if _UNSAFE_CHAR_RE.search(value):
        raise ValueError(f"Invalid skill source: {value!r}")
    parsed = urlparse(value)
    if parsed.scheme in ("https", "http") and parsed.netloc:
        if "@" in parsed.netloc or "?" in value or "#" in value:
            raise ValueError(f"Invalid skill source: {value!r}")
        hostname = parsed.hostname or ""
        host = hostname if parsed.port is None else f"{hostname}:{parsed.port}"
        path = parsed.path.strip("/")
        path_parts = path.split("/") if path else []
        if len(path_parts) < 2:
            raise ValueError(
                f"Git URL must have at least org/name in the path: {value}"
            )
        if "" in path_parts:
            raise ValueError(f"Invalid skill source: {value!r}")
        org = path_parts[0]
        name = path_parts[1].removesuffix(".git")

        ref: str | None = None
        subdir: str | None = None
        if len(path_parts) >= 4 and path_parts[2] == "tree":
            ref = path_parts[3]
            if len(path_parts) > 4:
                subdir = "/".join(path_parts[4:])

        # Default to skills/ subdirectory when no explicit path is given
        if subdir is None:
            subdir = _DEFAULT_SKILL_SUBDIR

        repo = ResolvedRepo(host=host, org=org, name=name, ref=ref, subdir=subdir)
        return _validated_repo(repo)

    # Try shorthand: org/name or org/name@ref
    m = _SHORTHAND_RE.match(value)
    if m:
        repo = ResolvedRepo(
            host="github.com",
            org=m.group("org"),
            name=m.group("name"),
            ref=m.group("ref"),
            subdir=_DEFAULT_SKILL_SUBDIR,
        )
        return _validated_repo(repo)

    raise ValueError(
        f"Cannot parse skill source: {value!r}. "
        "Expected a local path, org/name[@ref], or a full URL."
    )


def _require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _validated_repo(repo: ResolvedRepo) -> ResolvedRepo:
    host, ref, subdir = repo.host, repo.ref, repo.subdir
    _require(_HOST_RE.fullmatch(host) and ".." not in host, f"Invalid host: {host!r}")
    for value in (repo.org, repo.name):
        _require(_SEGMENT_RE.fullmatch(value), f"Invalid repository: {value!r}")
    if ref is not None:
        bad_ref = ref.startswith("-") or ".." in ref or _UNSAFE_CHAR_RE.search(ref)
        _require(ref and not bad_ref, f"Invalid git ref: {ref!r}")
    if subdir is not None:
        parts = subdir.split("/")
        bad_part = any(p in ("", ".", "..") or p.startswith("-") for p in parts)
        bad_subdir = bad_part or _UNSAFE_CHAR_RE.search(subdir)
        _require(not bad_subdir, f"Invalid skill subdirectory: {subdir!r}")
    return repo


def resolve_skills(skills: list[str | Path]) -> list[ResolvedSkill]:
    """Resolve injected skill inputs, with duplicate skill names using last-wins."""
    resolved: dict[str, ResolvedSkill] = {}

    for skill_input in skills:
        for skill_dir in _find_skill_dirs(skill_input):
            skill = ResolvedSkill(
                name=skill_dir.name,
                source=skill_dir,
            )
            resolved[skill.name] = skill

    return sorted(resolved.values(), key=lambda skill: skill.name)


def resolve_skill_sources(values: list[str]) -> list[Path]:
    """Resolve --skill values to local directory paths.

    Local paths pass through. Git sources (org/name[@ref] or URLs) are
    resolved to a commit SHA, then sparse-checked-out into a local cache
    keyed by ``{host}/{org}/{name}/{sha}``.
    """
    paths: list[Path] = []
    for value in values:
        expanded = Path(value).expanduser()
        if expanded.exists() or value.startswith((".", "/", "~")):
            paths.append(expanded)
        else:
            try:
                repo = resolve_repo_source(value)
            except ValueError:
                raise FileNotFoundError(
                    f"Skill path does not exist: {value!r}. "
                    "If this is a relative path, prefix it with './' "
                    f"(e.g. './{value}')."
                )
            try:
                sha = _resolve_sha(repo)
            except RuntimeError as exc:
                # If the value looks like it could be a relative path
                # (no @ ref, not a URL), hint at the ./ prefix.
                if "@" not in value and "://" not in value:
                    raise RuntimeError(
                        f"{exc}  If {value!r} is a local path, prefix it "
                        f"with './' (e.g. './{value}')."
                    ) from exc
                raise
            cache_dir = _skill_cache_path(repo, sha)
            if not cache_dir.exists():
                # Cache miss -- either a fresh clone or a new subdir from
                # an already-cached repo.  _checkout_skills handles both:
                # it re-initialises git inside the existing repo_root and
                # checks out only the missing subdir, preserving any
                # previously-checked-out subdirectories.
                repo_root = _repo_cache_root(repo, sha)
                with _flock_cache(repo_root):
                    # Re-check after acquiring the lock -- another process
                    # may have populated the cache while we waited.
                    if not cache_dir.exists():
                        _checkout_skills(repo, sha, repo_root)
            paths.append(cache_dir)
    return paths


@contextlib.contextmanager
def _flock_cache(repo_root: Path) -> Iterator[None]:
    """Serialize concurrent checkouts into the same *repo_root*.

    Uses ``fcntl.flock`` (Linux/macOS) to prevent two ``harbor run``
    processes from racing on ``git init`` + checkout in the same
    directory.  On Windows (no ``fcntl``) the lock is skipped -- the
    worst case is a redundant checkout, not data corruption.
    """
    lock_path = repo_root.with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        yield
        return
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def compute_skill_digest(skill_dir: Path) -> str:
    if skill_dir.is_symlink() or not skill_dir.is_dir():
        raise ValueError(f"Skill directory must be a real directory: {skill_dir}")
    hasher = hashlib.sha256()
    remaining_bytes = _MAX_SKILL_TOTAL_BYTES
    for file_path in _list_skill_files(skill_dir):
        relative_path = file_path.relative_to(skill_dir).as_posix()
        content_digest, size = _hash_regular_file(file_path, remaining_bytes)
        remaining_bytes -= size
        hasher.update(relative_path.encode())
        hasher.update(b"\0")
        hasher.update(content_digest.encode())
        hasher.update(b"\0")
    return f"sha256:{hasher.hexdigest()}"


def _raise_walk_error(error: OSError) -> None:
    raise error


def _list_skill_files(skill_dir: Path) -> list[Path]:
    files: list[Path] = []
    for root, dir_names, file_names in os.walk(
        skill_dir, onerror=_raise_walk_error, followlinks=False
    ):
        for dir_name in dir_names:
            if os.path.islink(os.path.join(root, dir_name)):
                raise ValueError(f"Skill contains a symlink: {root}/{dir_name}")
        files.extend(Path(root, file_name) for file_name in file_names)
        if len(files) > _MAX_SKILL_FILES:
            raise ValueError(f"Skill has over {_MAX_SKILL_FILES} files: {skill_dir}")
    return sorted(files)


def _hash_regular_file(file_path: Path, remaining_bytes: int) -> tuple[str, int]:
    before = os.lstat(file_path)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"Skill file must be a regular file: {file_path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(file_path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(before, opened):
            raise ValueError(f"Skill file changed while hashing: {file_path}")
        digest = hashlib.sha256()
        size = 0
        while chunk := os.read(fd, _DIGEST_CHUNK_BYTES):
            size += len(chunk)
            if size > min(_MAX_SKILL_FILE_BYTES, remaining_bytes):
                raise ValueError(f"Skill exceeds its size limit at {file_path}")
            digest.update(chunk)
    finally:
        os.close(fd)
    return digest.hexdigest(), size


def get_git_skill_metadata(
    skill_source: Path,
) -> tuple[str, str] | None:
    """Return (git_url, git_commit_id) if a skill path lives in the git cache.

    Returns None for local (non-cached) skills.
    """
    try:
        rel = skill_source.relative_to(_CACHE_DIR.resolve())
    except ValueError:
        return None

    # Cache layout: {host}/{org}/{name}/{sha}/...
    parts = rel.parts
    if len(parts) < 4:
        return None

    host, org, name, sha = parts[0], parts[1], parts[2], parts[3]
    git_url = f"https://{host}/{org}/{name}"
    return git_url, sha


def _contained_cache_path(path: Path) -> Path:
    normalized = Path(os.path.normpath(path))
    inside = normalized != _CACHE_DIR and normalized.is_relative_to(_CACHE_DIR)
    _require(normalized == path and inside, f"Skill cache path escapes: {path}")
    return path


def _repo_cache_root(repo: ResolvedRepo, sha: str) -> Path:
    """Return the git repo root inside the cache (no subdir appended)."""
    _validated_repo(repo)
    bad_sha = sha in ("", ".", "..") or sha.startswith("-")
    _require(not bad_sha and not re.search(r"[/\\\0]", sha), f"Invalid SHA: {sha!r}")
    return _contained_cache_path(_CACHE_DIR / repo.host / repo.org / repo.name / sha)


def _skill_cache_path(repo: ResolvedRepo, sha: str) -> Path:
    """Return the path where skill files actually live.

    For repos with a subdir, this is ``repo_root / subdir``.  The git
    checkout itself always happens at the repo root so sparse-checkout
    paths are not doubled.
    """
    root = _repo_cache_root(repo, sha)
    path = _contained_cache_path(root / repo.subdir) if repo.subdir else root
    current = _CACHE_DIR
    for part in path.relative_to(_CACHE_DIR).parts:
        current = current / part
        _require(not current.is_symlink(), f"Skill cache path is a symlink: {current}")
    return path


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    count = int(env.get("GIT_CONFIG_COUNT") or "0")
    for offset, (key, value) in enumerate(_GIT_HARDENING_CONFIG):
        env[f"GIT_CONFIG_KEY_{count + offset}"] = key
        env[f"GIT_CONFIG_VALUE_{count + offset}"] = value
    env["GIT_CONFIG_COUNT"] = str(count + len(_GIT_HARDENING_CONFIG))
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _remove_cache_entry(repo_root: Path, relative_path: str) -> None:
    current = repo_root
    for part in relative_path.split("/"):
        current = current / part
        if current.is_symlink():
            current.unlink()
            return
    if current.is_dir():
        shutil.rmtree(current)
    elif current.exists():
        current.unlink()


def _resolve_sha(repo: ResolvedRepo) -> str:
    """Resolve a repo reference to a commit SHA via git ls-remote."""
    _validated_repo(repo)
    ref = repo.ref or "HEAD"
    try:
        result = subprocess.run(
            ["git", "ls-remote", "--", repo.clone_url, ref],
            capture_output=True,
            text=True,
            env=_git_env(),
            timeout=30,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"Timed out resolving git ref for {repo.display_url}@{ref}"
        ) from exc

    if result.returncode != 0:
        raise RuntimeError(
            f"Failed to resolve git ref for {repo.display_url}@{ref}: "
            f"{result.stderr.strip()}"
        )

    output = result.stdout.strip()
    if not output:
        raise RuntimeError(f"No matching ref {ref!r} found in {repo.display_url}")

    sha = select_ls_remote_sha(output, ref)
    _require(
        _RESOLVED_SHA_RE.fullmatch(sha) is not None,
        f"Git returned an invalid commit SHA for {repo.display_url}@{ref}: {sha!r}",
    )
    return sha


def _checkout_skills(repo: ResolvedRepo, sha: str, repo_root: Path) -> None:
    """Sparse-checkout a repo into *repo_root*.

    ``repo_root`` is always the SHA-level directory (without any subdir
    suffix) so that sparse-checkout paths are not doubled.

    When ``repo_root`` already exists (a previous subdir was already
    cached), only the new subdir is checked out -- existing files are
    preserved.  Because ``.git`` is removed after each checkout, we
    re-initialise a temporary git repo every time.
    """
    _validated_repo(repo)
    _require(
        _CHECKOUT_SHA_RE.fullmatch(sha) is not None, f"Invalid commit SHA: {sha!r}"
    )
    _require(not repo_root.is_symlink(), f"Skill cache root is a symlink: {repo_root}")
    repo_root.mkdir(parents=True, exist_ok=True)

    # Clean up any stale .git directory left behind by a previous SIGKILL
    # between ``git init`` and the post-checkout cleanup.  Without this,
    # ``git remote add origin`` fails with "remote origin already exists".
    _remove_cache_entry(repo_root, ".git")

    logger.debug(
        "Caching skills from %s@%s into %s",
        repo.display_url,
        sha[:12],
        repo_root,
    )

    try:
        if repo.subdir:
            # Sparse-checkout only the requested subdir.  When re-running
            # on an existing repo_root (for a *second* subdir), this
            # leaves previously-checked-out subdirs untouched because
            # ``git checkout FETCH_HEAD`` only writes the paths listed in
            # the sparse-checkout cone.
            cmds: list[list[str]] = [
                ["git", "init", "--quiet"],
                ["git", "remote", "add", "--", "origin", repo.clone_url],
                ["git", "sparse-checkout", "init", "--cone"],
                ["git", "sparse-checkout", "set", "--", repo.subdir],
                [
                    "git",
                    "fetch",
                    "--quiet",
                    "--depth=1",
                    "origin",
                    "--",
                    sha,
                ],
                ["git", "checkout", "FETCH_HEAD"],
            ]
        else:
            cmds = [
                ["git", "init", "--quiet"],
                ["git", "remote", "add", "--", "origin", repo.clone_url],
                [
                    "git",
                    "fetch",
                    "--quiet",
                    "--depth=1",
                    "origin",
                    "--",
                    sha,
                ],
                ["git", "checkout", "FETCH_HEAD", "--", "."],
            ]

        for cmd in cmds:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                cwd=repo_root,
                env=_git_env(),
                timeout=120,
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"Git command failed: {' '.join(cmd)}\n{result.stderr.strip()}"
                )

        # Clean up .git to save space -- the cache is keyed by SHA
        _remove_cache_entry(repo_root, ".git")

    except Exception:
        # Clean up .git and the failed subdir only -- do NOT wipe
        # repo_root, which may contain previously-cached subdirs.
        _remove_cache_entry(repo_root, ".git")
        if repo.subdir:
            _remove_cache_entry(repo_root, repo.subdir)
        else:
            # Full-repo checkout failed -- safe to wipe the root since
            # there are no subdirs to preserve.
            if repo_root.exists():
                shutil.rmtree(repo_root)
        raise


def _find_skill_dirs(path: str | Path) -> list[Path]:
    skill_path = Path(path).expanduser()
    if not skill_path.exists():
        raise FileNotFoundError(f"Skill path does not exist: {path}")
    if skill_path.is_symlink() or not skill_path.is_dir():
        raise ValueError(f"Skill path must be a directory, not a symlink: {path}")

    manifest = skill_path / SKILL_FILE_NAME
    if manifest.is_symlink():
        raise ValueError(f"{SKILL_FILE_NAME} must not be a symlink: {manifest}")
    if manifest.is_file():
        return [skill_path.resolve()]

    root = skill_path.resolve()
    child_dirs: list[Path] = []
    for child in sorted(skill_path.iterdir(), key=lambda child: child.name):
        if child.name.startswith("."):
            continue
        if child.is_symlink() and not child.resolve().is_relative_to(root):
            raise ValueError(f"Skill root {path} links outside itself: {child.name}")
        if child.is_dir():
            if (child / SKILL_FILE_NAME).is_symlink():
                raise ValueError(f"{SKILL_FILE_NAME} must not be a symlink: {child}")
            child_dirs.append(child)
    invalid_children = [
        child.name for child in child_dirs if not (child / SKILL_FILE_NAME).is_file()
    ]
    if invalid_children:
        raise ValueError(
            f"Skill root {path} contains child directories without {SKILL_FILE_NAME}: "
            f"{', '.join(invalid_children)}"
        )

    skill_dirs = [child.resolve() for child in child_dirs]
    if not skill_dirs:
        raise ValueError(
            f"Skill path {path} must be a skill directory containing "
            f"{SKILL_FILE_NAME}, or a root whose immediate child directories each "
            f"contain {SKILL_FILE_NAME}."
        )
    return skill_dirs
