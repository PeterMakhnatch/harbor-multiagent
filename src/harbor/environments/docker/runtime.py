"""CLI backends for local compose environments (Docker vs Podman).

The orchestrator in ``DockerEnvironment`` is shared. ``-e docker`` and
``-e podman`` only swap this runtime: engine argv, compose argv, and a few
capability flags. Do not fork ``start()`` / ``stop()`` to express dialect
differences.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class ContainerRuntime:
    """How to invoke a local OCI engine and its Compose frontend."""

    engine: tuple[str, ...]
    compose: tuple[str, ...]
    # Whether the stack can gate startup on container healthchecks: both
    # `up --wait` and `depends_on: {condition: service_healthy}`. False for
    # Podman, where health state never reaches compose through the
    # Docker-compat API and either form blocks forever.
    supports_compose_wait: bool = True
    supports_compose_cp: bool = True
    supports_compose_project_directory: bool = True

    def __post_init__(self) -> None:
        for name, command in (("engine", self.engine), ("compose", self.compose)):
            if not command or any(
                not isinstance(arg, str)
                or not arg.strip()
                or re.search(r"[\x00-\x1f\x7f-\x9f]", arg)
                for arg in command
            ):
                raise ValueError(
                    f"{name} must contain non-blank command elements without control characters"
                )

    def engine_cmd(self, *args: str) -> list[str]:
        return [*self.engine, *args]

    def compose_cmd(self, *args: str) -> list[str]:
        return [*self.compose, *args]

    @property
    def up_args(self) -> list[str]:
        if self.supports_compose_wait:
            return ["--detach", "--wait"]
        return ["--detach"]


DOCKER_RUNTIME = ContainerRuntime(
    engine=("docker",),
    compose=("docker", "compose"),
)

_Which = Callable[[str], str | None]
_Run = Callable[..., subprocess.CompletedProcess[bytes]]
_MAX_HELP_BYTES = 64 * 1024


def _run_bounded(
    argv: list[str], *, capture_output: bool, timeout: float
) -> subprocess.CompletedProcess[bytes]:
    assert capture_output
    with (
        tempfile.TemporaryFile() as stdout_file,
        tempfile.TemporaryFile() as stderr_file,
    ):
        result = subprocess.run(
            argv, stdout=stdout_file, stderr=stderr_file, timeout=timeout
        )
        stdout_file.seek(0)
        stdout = stdout_file.read(_MAX_HELP_BYTES + 1)
        stderr_file.seek(0)
        result.stdout = stdout
        result.stderr = stderr_file.read(_MAX_HELP_BYTES + 1 - len(stdout))
        return result


def _run_help(
    argv: list[str],
    *,
    run: _Run,
) -> bytes:
    try:
        result = run(argv, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return b""
    stdout = result.stdout or b""
    stderr = result.stderr or b""
    if (
        len(stdout) + len(stderr) > _MAX_HELP_BYTES
        or b"\x00" in stdout
        or b"\x00" in stderr
    ):
        return b""
    return b"\n".join((stdout, stderr))


def _help_mentions(argv: list[str], flag: str, *, run: _Run) -> bool:
    return flag.encode() in _run_help(argv, run=run)


def _podman_compose_1x(compose: tuple[str, ...]) -> ContainerRuntime:
    return ContainerRuntime(
        engine=("podman",),
        compose=(*compose, "--in-pod=false"),
        supports_compose_wait=False,
        supports_compose_cp=False,
        supports_compose_project_directory=False,
    )


def resolve_podman_runtime(
    *,
    which: _Which = shutil.which,
    run: _Run = _run_bounded,
) -> ContainerRuntime:
    """Pick a Podman compose frontend and advertise its dialect flags.

    Prefers ``podman compose`` (Compose V2 plugin or wrapper). Uses the
    podman-compose 1.x dialect when the wrapper delegates to podman-compose,
    and falls back to ``podman-compose --in-pod=false`` when that is all that
    is installed.
    """
    if which("podman"):
        up_help = _run_help(["podman", "compose", "up", "--help"], run=run)
        # `podman compose` is only a wrapper around an external provider. When
        # docker-compose is missing it runs podman-compose, which also accepts
        # `--detach` but lacks the Compose V2 dialect (`ls`, `cp`,
        # `--project-directory`). Match its argparse usage line, which survives
        # PODMAN_COMPOSE_WARNING_LOGS=false; the provider banner says "see
        # podman-compose(1)" for docker-compose too, so a bare name is unsafe.
        # Keep invoking the wrapper so commands run the provider Podman chose
        # (PODMAN_COMPOSE_PROVIDER / containers.conf), not whichever
        # podman-compose is first on PATH.
        if b"usage: podman-compose" in up_help:
            return _podman_compose_1x(("podman", "compose"))
        if b"--detach" in up_help:
            cp = _help_mentions(["podman", "compose", "cp", "--help"], "Usage", run=run)
            # `up --wait` is advertised but hangs under Podman on rootless
            # Linux: healthcheck state never reaches the compose provider
            # through the Docker-compat API (observed on podman 5.8, GitHub
            # runners), so `--wait` blocks forever. Poll readiness instead.
            return ContainerRuntime(
                engine=("podman",),
                compose=("podman", "compose"),
                supports_compose_wait=False,
                supports_compose_cp=cp,
                supports_compose_project_directory=True,
            )

    if which("podman-compose"):
        return _podman_compose_1x(("podman-compose",))

    return ContainerRuntime(
        engine=("podman",),
        compose=("podman", "compose"),
        supports_compose_wait=False,
        supports_compose_cp=False,
        supports_compose_project_directory=True,
    )
