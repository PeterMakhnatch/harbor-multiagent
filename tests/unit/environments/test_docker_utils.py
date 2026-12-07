import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from harbor.environments.docker import utils as docker_utils


def _write_context(tmp_path: Path) -> tuple[Path, Path]:
    context = tmp_path / "context"
    context.mkdir()
    dockerfile = context / "Dockerfile"
    dockerfile.write_text("FROM scratch\n")
    (context / "payload.txt").write_text("payload\n")
    return context, dockerfile


async def test_ensure_docker_image_built_names_include_platform_and_build_args(
    tmp_path, monkeypatch
):
    context, dockerfile = _write_context(tmp_path)
    build_calls = []

    async def image_exists(image_name: str) -> bool:
        return True

    async def build_image(**kwargs):
        build_calls.append(kwargs)

    monkeypatch.setattr(docker_utils, "docker_image_exists", image_exists)
    monkeypatch.setattr(docker_utils, "build_docker_image_with_buildx", build_image)

    base_image = await docker_utils.ensure_docker_image_built(
        docker_name="harbor-prebuilt:harbor-test-image",
        docker_build_context=context,
        dockerfile_path=dockerfile,
        build_args={"MODE": "test"},
        platform="linux/amd64",
    )
    same_image = await docker_utils.ensure_docker_image_built(
        docker_name="harbor-prebuilt:harbor-test-image",
        docker_build_context=context,
        dockerfile_path=dockerfile,
        build_args={"MODE": "test"},
        platform="linux/amd64",
    )
    platform_image = await docker_utils.ensure_docker_image_built(
        docker_name="harbor-prebuilt:harbor-test-image",
        docker_build_context=context,
        dockerfile_path=dockerfile,
        build_args={"MODE": "test"},
        platform="linux/arm64",
    )
    build_arg_image = await docker_utils.ensure_docker_image_built(
        docker_name="harbor-prebuilt:harbor-test-image",
        docker_build_context=context,
        dockerfile_path=dockerfile,
        build_args={"MODE": "prod"},
        platform="linux/amd64",
    )

    assert base_image == same_image
    assert base_image != platform_image
    assert base_image != build_arg_image
    assert platform_image != build_arg_image
    assert base_image.startswith("harbor-prebuilt:harbor-test-image--")
    assert build_calls == []


async def test_ensure_docker_image_built_skips_existing_image(tmp_path, monkeypatch):
    context, dockerfile = _write_context(tmp_path)
    build_calls = []
    checked_images = []

    async def image_exists(image_name: str) -> bool:
        checked_images.append(image_name)
        return True

    async def build_image(**kwargs):
        build_calls.append(kwargs)

    monkeypatch.setattr(docker_utils, "docker_image_exists", image_exists)
    monkeypatch.setattr(docker_utils, "build_docker_image_with_buildx", build_image)

    image_name = await docker_utils.ensure_docker_image_built(
        docker_name="harbor-prebuilt:harbor-test-image",
        docker_build_context=context,
        dockerfile_path=dockerfile,
        build_args={},
        platform="linux/arm64",
    )

    assert image_name == checked_images[0]
    assert image_name.startswith("harbor-prebuilt:harbor-test-image--")
    assert build_calls == []


async def test_ensure_docker_image_built_builds_missing_image(tmp_path, monkeypatch):
    context, dockerfile = _write_context(tmp_path)
    exists_results = iter([False, False, True])
    build_calls = []
    checked_images = []

    async def image_exists(image_name: str) -> bool:
        checked_images.append(image_name)
        return next(exists_results)

    async def build_image(**kwargs):
        build_calls.append(kwargs)

    monkeypatch.setattr(docker_utils, "_docker_build_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(docker_utils, "docker_image_exists", image_exists)
    monkeypatch.setattr(docker_utils, "build_docker_image_with_buildx", build_image)

    image_name = await docker_utils.ensure_docker_image_built(
        docker_name="harbor-prebuilt:harbor-test-image",
        docker_build_context=context,
        dockerfile_path=dockerfile,
        build_args={"MODE": "test"},
        platform="linux/amd64",
        timeout_sec=30,
    )

    assert checked_images == [image_name, image_name, image_name]
    assert image_name.startswith("harbor-prebuilt:harbor-test-image--")
    assert len(build_calls) == 1
    assert build_calls[0]["docker_image_name"] == image_name
    assert build_calls[0]["context"] == context
    assert build_calls[0]["dockerfile_path"] == dockerfile
    assert build_calls[0]["build_args"] == {"MODE": "test"}
    assert build_calls[0]["platform"] == "linux/amd64"
    assert build_calls[0]["push"] is False
    assert build_calls[0]["ignore_existing_tag_push_error"] is False
    assert build_calls[0]["timeout_sec"] == 30
    assert build_calls[0]["build_log_path"].name == "build.log"


async def test_ensure_docker_image_built_push_skips_existing_remote_image(
    tmp_path, monkeypatch
):
    context, dockerfile = _write_context(tmp_path)
    remote_checks = []
    build_calls = []

    async def remote_image_exists(image_name: str, logger=None) -> bool:
        remote_checks.append((image_name, logger))
        return True

    async def local_image_exists(image_name: str) -> bool:
        raise AssertionError(f"unexpected local image check for {image_name}")

    async def build_image(**kwargs):
        build_calls.append(kwargs)

    monkeypatch.setattr(docker_utils, "remote_docker_image_exists", remote_image_exists)
    monkeypatch.setattr(docker_utils, "docker_image_exists", local_image_exists)
    monkeypatch.setattr(docker_utils, "build_docker_image_with_buildx", build_image)

    image_name = await docker_utils.ensure_docker_image_built(
        docker_name="harbor-prebuilt:harbor-test-image",
        docker_build_context=context,
        dockerfile_path=dockerfile,
        build_args={},
        platform="linux/amd64",
        push=True,
    )

    assert remote_checks == [(image_name, None)]
    assert image_name.startswith("harbor-prebuilt:harbor-test-image--")
    assert build_calls == []


async def test_ensure_docker_image_built_push_builds_missing_remote_image(
    tmp_path, monkeypatch
):
    context, dockerfile = _write_context(tmp_path)
    docker_name = "ghcr.io/foo/bar/harbor-prebuilt:foobar"
    remote_results = iter([False, False, True])
    remote_checks = []
    build_calls = []

    async def remote_image_exists(image_name: str, logger=None) -> bool:
        remote_checks.append((image_name, logger))
        return next(remote_results)

    async def local_image_exists(image_name: str) -> bool:
        raise AssertionError(f"unexpected local image check for {image_name}")

    async def build_image(**kwargs):
        build_calls.append(kwargs)

    monkeypatch.setattr(docker_utils, "_docker_build_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(docker_utils, "remote_docker_image_exists", remote_image_exists)
    monkeypatch.setattr(docker_utils, "docker_image_exists", local_image_exists)
    monkeypatch.setattr(docker_utils, "build_docker_image_with_buildx", build_image)

    image_name = await docker_utils.ensure_docker_image_built(
        docker_name=docker_name,
        docker_build_context=context,
        dockerfile_path=dockerfile,
        build_args={"MODE": "push"},
        platform="linux/amd64",
        push=True,
        ignore_existing_tag_push_error=True,
        timeout_sec=30,
    )

    assert remote_checks == [(image_name, None), (image_name, None), (image_name, None)]
    assert image_name.startswith(f"{docker_name}--")
    assert len(build_calls) == 1
    assert build_calls[0]["docker_image_name"] == image_name
    assert build_calls[0]["context"] == context
    assert build_calls[0]["dockerfile_path"] == dockerfile
    assert build_calls[0]["build_args"] == {"MODE": "push"}
    assert build_calls[0]["platform"] == "linux/amd64"
    assert build_calls[0]["push"] is True
    assert build_calls[0]["ignore_existing_tag_push_error"] is True
    assert build_calls[0]["timeout_sec"] == 30
    assert build_calls[0]["build_log_path"].name == "build.log"


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        *[
            (field, value, "control characters")
            for control in ("\0", "\r", "\n", "\x1f", "\x7f", "\x85")
            for field, value in (
                ("image_name", f"repo:tag{control}"),
                ("platform", f"linux/{control}amd64"),
                ("build_args", {f"KEY{control}": "value"}),
                ("build_args", {"TOKEN": f"private-value{control}"}),
            )
        ],
        ("image_name", "repo:tag,extra=value", "image name"),
        ("image_name", "repo:tag with space", "image name"),
        ("image_name", "-option", "image name"),
        ("image_name", "", "image name"),
        ("platform", "", "platform"),
        ("build_args", {"KEY=OTHER": "value"}, "argument key"),
        ("build_args", {"KEY NAME": "value"}, "argument key"),
        ("build_args", {"": "value"}, "argument key"),
        ("timeout_sec", 0, "timeout_sec"),
        ("timeout_sec", -1, "timeout_sec"),
        ("timeout_sec", float("inf"), "timeout_sec"),
        ("timeout_sec", float("nan"), "timeout_sec"),
    ],
)
async def test_build_validation_precedes_hash_and_cache_hit(
    tmp_path, monkeypatch, field, value, message
):
    context, dockerfile = _write_context(tmp_path)
    options = {
        "build_args": {},
        "platform": "linux/amd64",
        "timeout_sec": 30,
    }
    image_name = "repo:tag"
    if field == "image_name":
        image_name = value
    else:
        options[field] = value
    hash_context = Mock(return_value="abc")
    local_exists = AsyncMock(return_value=True)
    remote_exists = AsyncMock(return_value=True)
    spawn = AsyncMock()
    monkeypatch.setattr(docker_utils, "docker_build_context_hash", hash_context)
    monkeypatch.setattr(docker_utils, "docker_image_exists", local_exists)
    monkeypatch.setattr(docker_utils, "remote_docker_image_exists", remote_exists)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    with pytest.raises(ValueError, match=message) as direct_error:
        await docker_utils.build_docker_image_with_buildx(
            docker_image_name=image_name,
            context=context,
            dockerfile_path=dockerfile,
            build_log_path=tmp_path / "build.log",
            **options,
        )
    assert "private-value" not in str(direct_error.value)
    for push in (False, True):
        with pytest.raises(ValueError, match=message) as cache_error:
            await docker_utils.ensure_docker_image_built(
                docker_name=image_name,
                docker_build_context=context,
                dockerfile_path=dockerfile,
                push=push,
                **options,
            )
        assert "private-value" not in str(cache_error.value)

    hash_context.assert_not_called()
    local_exists.assert_not_awaited()
    remote_exists.assert_not_awaited()
    spawn.assert_not_awaited()
    assert not (tmp_path / "build.log").exists()


@pytest.mark.parametrize(
    "image_name",
    [
        "-option",
        "repo\0:tag",
        "repo\r:tag",
        "repo\n:tag",
        "repo\x7f:tag",
        "repo\x85:tag",
    ],
)
async def test_image_checks_reject_invalid_positional_arguments(
    monkeypatch, image_name
):
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    for check in (
        docker_utils.remote_docker_image_exists,
        docker_utils.docker_image_exists,
    ):
        with pytest.raises(ValueError):
            await check(image_name)
    spawn.assert_not_awaited()


async def test_image_check_argv_is_unchanged(monkeypatch):
    process = SimpleNamespace(returncode=0, wait=AsyncMock(return_value=0))
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    image_name = "ghcr.io/foo/bar:valid"
    for check, command in (
        (docker_utils.remote_docker_image_exists, "manifest"),
        (docker_utils.docker_image_exists, "image"),
    ):
        assert await check(image_name)
        spawn.assert_awaited_once_with(
            "docker",
            command,
            "inspect",
            image_name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        spawn.reset_mock()


@pytest.mark.parametrize(
    "stdout",
    [b"linux/arm64", b"linux/arm64\n", b"linux/arm64\r\n", b"  linux/arm64 \n"],
)
async def test_platform_argv_and_normal_line_ending(monkeypatch, stdout):
    process = SimpleNamespace(
        returncode=0, communicate=AsyncMock(return_value=(stdout, b""))
    )
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    assert await docker_utils.default_docker_platform() == "linux/arm64"
    spawn.assert_awaited_once_with(
        "docker",
        "version",
        "--format",
        "{{.Server.Os}}/{{.Server.Arch}}",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


@pytest.mark.parametrize(
    "stdout",
    [b"linux/amd64\0\n", b"linux/\namd64\n", b"linux/amd64\n\n", b"\tlinux/amd64\n"],
)
async def test_platform_rejects_unexpected_control_characters(monkeypatch, stdout):
    process = SimpleNamespace(
        returncode=0, communicate=AsyncMock(return_value=(stdout, b""))
    )
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    with pytest.raises(RuntimeError, match="invalid output"):
        await docker_utils.default_docker_platform()


@pytest.mark.parametrize("push", [False, True])
async def test_build_preserves_valid_argv(tmp_path, monkeypatch, push):
    process = SimpleNamespace(returncode=0, wait=AsyncMock(return_value=0))
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    context = tmp_path / "build context"
    dockerfile = context / "Dockerfile"
    image_name = "ghcr.io/foo/bar:valid"
    log_path = tmp_path / "build.log"

    await docker_utils.build_docker_image_with_buildx(
        docker_image_name=image_name,
        context=context,
        dockerfile_path=dockerfile,
        build_log_path=log_path,
        build_args={"NAME": "a b,c=d", "EMPTY": ""},
        platform="linux/arm64",
        timeout_sec=30,
        push=push,
    )

    output = (
        "type=image,name=ghcr.io/foo/bar:valid,push=true"
        if push
        else ("type=docker,name=ghcr.io/foo/bar:valid")
    )
    assert spawn.await_args.args == (
        "docker",
        "buildx",
        "build",
        f"--file={dockerfile}",
        "--build-arg=NAME=a b,c=d",
        "--build-arg=EMPTY=",
        "--platform=linux/arm64",
        f"--output={output}",
        str(context),
    )
    assert spawn.await_args.kwargs["stdin"] == asyncio.subprocess.DEVNULL
    assert spawn.await_args.kwargs["stdout"] is spawn.await_args.kwargs["stderr"]
    assert spawn.await_args.kwargs["stdout"].name == str(log_path)


class _InterruptedProcess:
    def __init__(self, cleanup_mode="normal"):
        self.cleanup_mode = cleanup_mode
        self.started = asyncio.Event()
        self.kill_calls = 0
        self.wait_after_kill = 0
        self.drained = False

    def kill(self):
        self.kill_calls += 1
        if self.cleanup_mode == "exited":
            raise ProcessLookupError

    async def wait(self):
        if not self.kill_calls:
            self.started.set()
            await asyncio.Future()
        self.wait_after_kill += 1
        if self.cleanup_mode == "wait_error":
            raise OSError("cleanup error")
        return -9

    async def communicate(self):
        if not self.kill_calls:
            self.started.set()
            await asyncio.Future()
        self.drained = True
        if self.cleanup_mode == "drain_error":
            raise OSError("drain error")
        return b"", b""


async def _call_docker_util(operation, tmp_path, timeout_sec=None):
    if operation == "platform":
        return await docker_utils.default_docker_platform()
    if operation == "remote":
        return await docker_utils.remote_docker_image_exists("repo:tag")
    if operation == "local":
        return await docker_utils.docker_image_exists("repo:tag")
    return await docker_utils.build_docker_image_with_buildx(
        docker_image_name="repo:tag",
        context=tmp_path,
        dockerfile_path=tmp_path / "Dockerfile",
        build_log_path=tmp_path / "build.log",
        build_args={},
        platform="linux/arm64",
        timeout_sec=timeout_sec,
    )


@pytest.mark.parametrize("operation", ["platform", "remote", "local", "build"])
@pytest.mark.parametrize("interrupt", ["cancel", "timeout"])
@pytest.mark.parametrize("cleanup_mode", ["normal", "exited", "wait_error"])
async def test_docker_interrupt_reaps_subprocess(
    tmp_path, monkeypatch, operation, interrupt, cleanup_mode
):
    process = _InterruptedProcess(cleanup_mode)
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    timers = []

    async def run():
        async with asyncio.timeout(None) as timer:
            timers.append(timer)
            return await _call_docker_util(operation, tmp_path)

    task = asyncio.create_task(run())
    await process.started.wait()
    if interrupt == "cancel":
        task.cancel()
        error = asyncio.CancelledError
    else:
        timers[0].reschedule(asyncio.get_running_loop().time())
        error = TimeoutError
    with pytest.raises(error):
        await task

    assert process.kill_calls == 1
    assert process.wait_after_kill == 1
    assert process.drained == (operation == "platform")


async def test_platform_cancellation_reaps_even_if_pipe_drain_fails(monkeypatch):
    process = _InterruptedProcess("drain_error")
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    task = asyncio.create_task(docker_utils.default_docker_platform())
    await process.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.kill_calls == 1
    assert process.drained
    assert process.wait_after_kill == 1


async def test_explicit_build_timeout_reaps_subprocess(tmp_path, monkeypatch):
    process = _InterruptedProcess("exited")
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    with pytest.raises(RuntimeError, match="Timed out building Docker image"):
        await _call_docker_util("build", tmp_path, timeout_sec=0.01)
    assert process.kill_calls == 1
    assert process.wait_after_kill == 1


def _failed_build_process(monkeypatch, payload):
    async def spawn(*args, **kwargs):
        kwargs["stdout"].buffer.write(payload)
        return SimpleNamespace(returncode=1, wait=AsyncMock(return_value=1))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)


async def test_failed_build_reads_bounded_log_tail(tmp_path, monkeypatch):
    tail = b"\x82\xac" + b"x" * (64 * 1024 - 2 - len(b"\nlast diagnostic\n"))
    tail += b"\nlast diagnostic\n"
    _failed_build_process(monkeypatch, b"old diagnostic\n\xe2" + tail)

    with pytest.raises(RuntimeError, match="exit code 1") as error:
        await _call_docker_util("build", tmp_path)

    assert "old diagnostic" not in str(error.value)
    assert str(error.value).endswith(tail.decode(errors="replace"))


async def test_sensitive_build_failure_omits_output_and_debug_log(
    tmp_path, monkeypatch, caplog
):
    context, dockerfile = _write_context(tmp_path)
    secret = "private-secret-value"
    tail_suffix = b"\nordinary diagnostic\n"
    secret_suffix = secret[5:].encode()
    payload = (
        secret[:5].encode()
        + secret_suffix
        + b"x" * (64 * 1024 - len(secret_suffix) - len(tail_suffix))
        + tail_suffix
    )
    _failed_build_process(monkeypatch, payload)
    monkeypatch.setattr(
        docker_utils, "docker_image_exists", AsyncMock(return_value=False)
    )
    monkeypatch.setattr(docker_utils, "_docker_build_cache_dir", lambda: tmp_path)
    logger = logging.getLogger("docker-build")

    with caplog.at_level(logging.DEBUG, logger=logger.name):
        with pytest.raises(RuntimeError, match="exit code 1") as error:
            await docker_utils.ensure_docker_image_built(
                docker_name="repo:tag",
                docker_build_context=context,
                dockerfile_path=dockerfile,
                build_args={"API_TOKEN": secret},
                platform="linux/arm64",
                logger=logger,
            )

    for output in (str(error.value), caplog.text):
        assert secret not in output
        assert secret_suffix.decode() not in output
        assert "ordinary diagnostic" not in output
    assert "sensitive build arguments" in str(error.value)
