"""Unit tests for the shared Docker/Podman ContainerRuntime."""

import asyncio
import subprocess
import sys

import pytest

from harbor.environments.docker.runtime import (
    DOCKER_RUNTIME,
    ContainerRuntime,
    resolve_podman_runtime,
)


def test_docker_runtime_keeps_compose_v2_up_args() -> None:
    assert DOCKER_RUNTIME.engine == ("docker",)
    assert DOCKER_RUNTIME.compose == ("docker", "compose")
    assert DOCKER_RUNTIME.up_args == ["--detach", "--wait"]
    assert DOCKER_RUNTIME.supports_compose_project_directory is True


def test_resolve_podman_prefers_compose_v2() -> None:
    def which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name == "podman" else None

    def run(argv, **kwargs):
        stdout = b""
        if argv[:4] == ["podman", "compose", "up", "--help"]:
            # The wrapper banner mentions podman-compose(1) even when the
            # provider is docker-compose.
            stdout = (
                b'>>>> Executing external compose provider "/usr/bin/docker-compose". '
                b"Please see podman-compose(1) for how to disable this message. <<<<\n"
                b"Usage:  docker compose up [OPTIONS] [SERVICE...]\n"
                b"Options:\n  --detach\n  --wait\n"
            )
        elif argv[:4] == ["podman", "compose", "cp", "--help"]:
            stdout = b"Usage: podman compose cp"
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr=b"")

    runtime = resolve_podman_runtime(which=which, run=run)
    assert runtime.engine == ("podman",)
    assert runtime.compose == ("podman", "compose")
    # `up --wait` hangs under Podman even when advertised in --help, so the
    # resolver must never enable it.
    assert runtime.supports_compose_wait is False
    assert runtime.supports_compose_cp is True
    assert runtime.up_args == ["--detach"]


def test_resolve_podman_falls_back_to_podman_compose_1x() -> None:
    def which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name in {"podman", "podman-compose"} else None

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, stdout=b"", stderr=b"not found")

    runtime = resolve_podman_runtime(which=which, run=run)
    assert runtime.compose == ("podman-compose", "--in-pod=false")
    assert runtime.supports_compose_wait is False
    assert runtime.supports_compose_cp is False
    assert runtime.supports_compose_project_directory is False
    assert runtime.up_args == ["--detach"]


PODMAN_COMPOSE_PROVIDER_BANNER = (
    b'>>>> Executing external compose provider "/opt/team/podman-compose". '
    b"Please see podman-compose(1) for how to disable this message. <<<<\n\n"
)
PODMAN_COMPOSE_UP_USAGE = (
    b"usage: podman-compose up [-h] [-d] [--no-color]\n"
    b"  -d, --detach          Detached mode: Run container in the background\n"
)


def _podman_compose_provider_run(up_help: bytes):
    def run(argv, **kwargs):
        if argv[:4] == ["podman", "compose", "up", "--help"]:
            return subprocess.CompletedProcess(argv, 0, stdout=up_help, stderr=b"")
        raise AssertionError(f"unexpected probe: {argv}")

    return run


def test_resolve_podman_detects_podman_compose_provider_behind_wrapper() -> None:
    # `podman compose` delegating to podman-compose advertises `--detach` too,
    # but must not be treated as Compose V2 (no `ls`, `cp`,
    # `--project-directory`). A different podman-compose on PATH must not
    # replace the provider the wrapper selected.
    def which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name in {"podman", "podman-compose"} else None

    runtime = resolve_podman_runtime(
        which=which,
        run=_podman_compose_provider_run(
            PODMAN_COMPOSE_PROVIDER_BANNER + PODMAN_COMPOSE_UP_USAGE
        ),
    )
    assert runtime.compose == ("podman", "compose", "--in-pod=false")
    assert runtime.supports_compose_wait is False
    assert runtime.supports_compose_cp is False
    assert runtime.supports_compose_project_directory is False


def test_resolve_podman_detects_podman_compose_provider_without_banner() -> None:
    # Banner disabled (PODMAN_COMPOSE_WARNING_LOGS=false): the usage line alone
    # identifies the provider.
    def which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name == "podman" else None

    runtime = resolve_podman_runtime(
        which=which, run=_podman_compose_provider_run(PODMAN_COMPOSE_UP_USAGE)
    )
    assert runtime.compose == ("podman", "compose", "--in-pod=false")
    assert runtime.supports_compose_cp is False
    assert runtime.supports_compose_project_directory is False


@pytest.mark.parametrize("field", ["engine", "compose"])
@pytest.mark.parametrize(
    "command",
    [
        (),
        ("",),
        (" ",),
        ("podman", "\u2003"),
        ("podman", "arg\x00"),
        ("podman", "arg\r"),
        ("podman", "arg\n"),
        ("podman", "arg\t"),
        ("podman", "arg\x1f"),
        ("podman", "arg\x7f"),
        ("podman", "arg\x80"),
        ("podman", "arg\x9f"),
    ],
)
def test_runtime_rejects_invalid_command_prefix(field, command) -> None:
    prefixes = {"engine": ("podman",), "compose": ("podman", "compose")}
    prefixes[field] = command
    with pytest.raises(ValueError, match=field):
        ContainerRuntime(**prefixes)


def test_runtime_preserves_spaces_and_dynamic_arguments() -> None:
    runtime = ContainerRuntime(
        engine=("/path with spaces/podman",),
        compose=("/path with spaces/podman", "compose", "--flag=with spaces"),
    )
    args = ("exec", "", "first\nsecond")
    assert runtime.engine_cmd(*args) == [*runtime.engine, *args]
    assert runtime.compose_cmd(*args) == [*runtime.compose, *args]


@pytest.mark.parametrize(
    "error",
    [
        OSError("probe unavailable"),
        subprocess.SubprocessError("probe failed"),
        subprocess.TimeoutExpired(["podman"], 10),
    ],
)
def test_resolve_podman_falls_back_on_probe_errors(error) -> None:
    def run(argv, **kwargs):
        raise error

    runtime = resolve_podman_runtime(which=lambda name: f"/usr/bin/{name}", run=run)
    assert runtime.compose == ("podman-compose", "--in-pod=false")


@pytest.mark.parametrize(
    "error",
    [
        ValueError,
        RuntimeError,
        AssertionError,
        KeyboardInterrupt,
        asyncio.CancelledError,
    ],
)
def test_resolve_podman_propagates_unexpected_probe_errors(error) -> None:
    def run(argv, **kwargs):
        raise error

    with pytest.raises(error):
        resolve_podman_runtime(which=lambda name: f"/usr/bin/{name}", run=run)


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.parametrize(
    "malformed", [b"\x00", b"x" * (64 * 1024)], ids=["nul", "oversized"]
)
def test_resolve_podman_rejects_malformed_help(stream, malformed) -> None:
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, **{stream: malformed + b"--detach"})

    runtime = resolve_podman_runtime(which=lambda name: f"/usr/bin/{name}", run=run)
    assert runtime.compose == ("podman-compose", "--in-pod=false")


def test_resolve_podman_accepts_help_on_stderr_without_decoding() -> None:
    def run(argv, **kwargs):
        output = b"\xff--detach" if argv[2] == "up" else b"\xffUsage"
        return subprocess.CompletedProcess(argv, 0, stderr=output)

    runtime = resolve_podman_runtime(which=lambda name: f"/usr/bin/{name}", run=run)
    assert runtime.compose == ("podman", "compose")
    assert runtime.supports_compose_cp is True


def test_resolve_podman_does_not_match_flags_across_streams() -> None:
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout=b"--de", stderr=b"tach")

    runtime = resolve_podman_runtime(which=lambda name: f"/usr/bin/{name}", run=run)
    assert runtime.compose == ("podman-compose", "--in-pod=false")


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (100, ("podman", "compose")),
        (1024 * 1024, ("podman-compose", "--in-pod=false")),
    ],
    ids=["bounded", "oversized"],
)
def test_resolve_podman_streams_real_process_output(
    monkeypatch, size, expected
) -> None:
    subprocess_run = subprocess.run

    def run(argv, **kwargs):
        marker = b"--detach" if argv[2] == "up" else b"Usage"
        script = f"import sys; sys.stderr.buffer.write(b'x' * {size} + {marker!r})"
        result = subprocess_run([sys.executable, "-c", script], **kwargs)
        assert result.returncode == 0
        assert result.stdout is None and result.stderr is None
        return result

    monkeypatch.setattr(subprocess, "run", run)
    runtime = resolve_podman_runtime(which=lambda name: f"/usr/bin/{name}")
    assert runtime.compose == expected
