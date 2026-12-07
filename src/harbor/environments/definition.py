from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

DOCKERFILE_NAME = "Dockerfile"
COMPOSE_FILE_NAME = "docker-compose.yaml"


def has_agent_environment_definition(
    environment_dir: Path,
    *,
    docker_image: str | None = None,
    extra_docker_compose_paths: Sequence[Path] | None = None,
) -> bool:
    if docker_image:
        return True
    if (environment_dir / DOCKERFILE_NAME).exists():
        return True
    if (environment_dir / COMPOSE_FILE_NAME).exists():
        return True
    return bool(extra_docker_compose_paths)


def should_use_prebuilt_docker_image(
    environment_dir: Path,
    *,
    docker_image: str | None,
    force_build: bool,
) -> bool:
    if not docker_image:
        return False
    if not force_build:
        return True
    return not (environment_dir / DOCKERFILE_NAME).exists()


def should_upload_environment_dir(
    environment_dir: Path,
    *,
    docker_image: str | None,
) -> bool:
    """True when task uses a prebuilt image without a build spec on disk."""
    if not docker_image:
        return False
    if (environment_dir / DOCKERFILE_NAME).exists():
        return False
    if (environment_dir / COMPOSE_FILE_NAME).exists():
        return False
    if not environment_dir.is_dir():
        return False
    return any(environment_dir.iterdir())


def require_agent_environment_definition(
    environment_dir: Path,
    *,
    docker_image: str | None = None,
    extra_docker_compose_paths: Sequence[Path] | None = None,
) -> None:
    if has_agent_environment_definition(
        environment_dir,
        docker_image=docker_image,
        extra_docker_compose_paths=extra_docker_compose_paths,
    ):
        return
    directory = environment_dir.name
    prefix = f"{directory}/" if directory in ("environment", "tests") else ""
    raise FileNotFoundError(
        "Task environment directory has no environment definition. "
        "Set docker_image in the corresponding [environment] (or [verifier.environment]) "
        f"section, or add {prefix}{DOCKERFILE_NAME} or {prefix}{COMPOSE_FILE_NAME}."
    )


def validate_environment_name(environment_name: object) -> None:
    if not isinstance(environment_name, str) or not environment_name.strip():
        raise ValueError("environment_name must be a nonblank string")


def validate_environment_import_path(import_path: object) -> None:
    if isinstance(import_path, str):
        module_path, _, class_name = import_path.partition(":")
        if class_name.isidentifier() and all(
            part.isidentifier() for part in module_path.split(".")
        ):
            return
    raise ValueError("import_path must be in format 'module.path:ClassName'")


def validate_environment_resources(
    *,
    cpus: object = None,
    memory_mb: object = None,
    storage_mb: object = None,
    gpus: object = None,
) -> None:
    if cpus is not None:
        try:
            valid_cpu = (
                isinstance(cpus, (int, float))
                and not isinstance(cpus, bool)
                and cpus > 0
                and math.isfinite(cpus)
            )
        except OverflowError:
            valid_cpu = False
        if not valid_cpu:
            raise ValueError("cpus must be a positive finite number")

    for field, value in (("memory_mb", memory_mb), ("storage_mb", storage_mb)):
        if value is not None and (
            not isinstance(value, int) or isinstance(value, bool) or value <= 0
        ):
            raise ValueError(f"{field} must be a positive integer")

    # Preserve the legacy -1 count (no GPU reservation).
    if gpus is not None and (
        not isinstance(gpus, int) or isinstance(gpus, bool) or gpus < -1
    ):
        raise ValueError("gpus must be an integer greater than or equal to -1")


_CONTENT_HASH_IGNORE_NAMES = frozenset({".DS_Store", ".git", "__pycache__"})

# Length of hash suffixes embedded in provider snapshot/template/image names.
SNAPSHOT_HASH_LEN = 12


def environment_content_hash(
    environment_dir: Path,
    *,
    docker_image: str | None = None,
    truncate: int = 32,
) -> str:
    """Return a stable SHA-256 hash of the environment contents.

    The result is consistent across Linux and macOS. For an empty environment,
    the Docker image reference is hashed instead.
    """
    candidates: list[tuple[str, Path]] = []
    for path in environment_dir.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(environment_dir)
        if _CONTENT_HASH_IGNORE_NAMES & set(rel.parts):
            continue
        candidates.append((rel.as_posix(), path))

    if not candidates:
        seed = (docker_image or environment_dir.name).encode("utf-8")
        return hashlib.sha256(seed).hexdigest()[:truncate]

    candidates.sort(key=lambda item: item[0])

    paths_and_stems: list[tuple[Path, bytes]] = []
    sizes: list[int] = []
    for rel_posix, path in candidates:
        path_stat = path.stat()
        paths_and_stems.append((path, rel_posix.encode("utf-8")))
        sizes.append(path_stat.st_size)

    needs_large = any(sz >= 2**32 for sz in sizes)

    digest = hashlib.sha256()
    if needs_large:
        digest.update(b"\x01")
        content_len_bytes = 8
    else:
        content_len_bytes = 4

    chunk_size = 1 << 20  # 1 MiB
    for (path, stem_bytes), size in zip(paths_and_stems, sizes, strict=True):
        digest.update(len(stem_bytes).to_bytes(4, "big"))
        digest.update(stem_bytes)
        digest.update(size.to_bytes(content_len_bytes, "big"))
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
    return digest.hexdigest()[:truncate]


def parse_dockerfile_workdir(dockerfile_path: Path) -> str | None:
    """Return the effective WORKDIR of the final build stage, or None.

    WORKDIR does not carry across build stages, so each FROM resets the
    working directory. Relative WORKDIR values resolve against the current
    stage's working directory.
    """
    if not dockerfile_path.exists():
        return None
    from dockerfile_parse import DockerfileParser

    workdir: str | None = None
    for instruction in DockerfileParser(path=str(dockerfile_path)).structure:
        name = instruction.get("instruction")
        if name == "FROM":
            workdir = None
            continue
        if name != "WORKDIR":
            continue
        value = str(instruction.get("value", "")).strip()
        if not value:
            continue
        if value.startswith("/"):
            workdir = value
        else:
            workdir = str(PurePosixPath(workdir or "/") / value)
    return workdir


def effective_exec_cwd(
    cwd: str | None,
    config_workdir: str | None,
    dockerfile_workdir: str | None,
) -> str | None:
    return cwd or config_workdir or dockerfile_workdir
