from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from harbor.environments.compose_service_ops import ComposeServiceTransport
from harbor.environments.gke import GKEEnvironment


TRANSFERS = ("upload_file", "upload_dir", "download_file", "download_dir")
INVALID_PATHS = ("", " ", "a\0", "a\n", "a\x7f", "a;", "a*", "#a", "-a")
INVALID_SERVICES = ("", " ", "main ", "db\0", "db\n", "db;", "-db", "db:other")
SERVICES = (None, "main", "db")


@pytest.fixture
def compose_env(monkeypatch):
    env = object.__new__(GKEEnvironment)
    calls = Mock()
    transport = Mock(spec=ComposeServiceTransport)
    calls.attach_mock(transport, "transport")
    calls.dispatch.return_value = transport
    monkeypatch.setattr(env, "_compose_service_transport", calls.dispatch)
    for name in (*TRANSFERS, "exec", "is_dir", "_download_dir_with_exclusions_impl"):
        mock = AsyncMock()
        calls.attach_mock(mock, name)
        monkeypatch.setattr(env, name, mock)
    return env, calls


@pytest.mark.parametrize("service", INVALID_SERVICES)
async def test_invalid_service_names(compose_env, service):
    env, calls = compose_env
    with pytest.raises(ValueError, match="service name"):
        await env.service_exec("true", service=service)
    for name in TRANSFERS:
        with pytest.raises(ValueError, match="service name"):
            await getattr(env, f"service_{name}")("/source", "/target", service=service)
    with pytest.raises(ValueError, match="service name"):
        await env.service_download_dir_with_exclusions(
            source_dir="/source", target_dir="/target", exclude=[], service=service
        )
    with pytest.raises(ValueError, match="service name"):
        await env.service_is_dir("/source", service=service)
    with pytest.raises(ValueError, match="service name"):
        await env.stop_service(service)
    with pytest.raises(ValueError, match="service name"):
        await env.wait_for_services(["main", service])
    assert calls.mock_calls == []


@pytest.mark.parametrize("services", [[], [None], "main"])
async def test_wait_requires_service_names(compose_env, services):
    env, calls = compose_env
    with pytest.raises(ValueError, match="service name"):
        await env.wait_for_services(services)
    assert calls.mock_calls == []


@pytest.mark.parametrize("service", SERVICES)
@pytest.mark.parametrize("path", (*INVALID_PATHS, Path("sample\nname")))
async def test_invalid_transfer_paths(compose_env, service, path):
    env, calls = compose_env
    for source, target in ((path, "/target"), ("/source", path)):
        for name in TRANSFERS:
            with pytest.raises(ValueError, match="transfer .* path"):
                await getattr(env, f"service_{name}")(source, target, service=service)
        with pytest.raises(ValueError, match="transfer .* path"):
            await env.service_download_dir_with_exclusions(
                source_dir=source, target_dir=target, exclude=[], service=service
            )
    with pytest.raises(ValueError, match="directory path"):
        await env.service_is_dir(path, service=service)
    assert calls.mock_calls == []


@pytest.mark.parametrize("service", SERVICES)
@pytest.mark.parametrize(
    "overrides",
    [
        {"cwd": ""},
        {"cwd": "/sample\n"},
        {"cwd": "/sample;"},
        {"user": ""},
        {"user": "user\0"},
        {"user": "user name"},
        {"user": True},
        {"env": {"": "value"}},
        {"env": {"A-NAME": "value"}},
        {"env": {"NAME\n": "value"}},
        {"env": {"NAME": "value\0"}},
    ],
)
async def test_invalid_exec_overrides(compose_env, service, overrides):
    env, calls = compose_env
    with pytest.raises(ValueError, match="exec"):
        await env.service_exec("true", service=service, **overrides)
    assert calls.mock_calls == []


@pytest.mark.parametrize("service", SERVICES)
async def test_nul_and_bool_rejected_before_effects(compose_env, service):
    env, calls = compose_env
    with pytest.raises(ValueError, match="exec command"):
        await env.service_exec("true\0", service=service)
    with pytest.raises(ValueError, match="exec user"):
        await env.service_is_dir("/source", service=service, user=False)
    with pytest.raises(ValueError, match="exclusion pattern"):
        await env.service_download_dir_with_exclusions(
            source_dir="/source",
            target_dir="/target",
            exclude=["*.log\0"],
            service=service,
        )
    assert calls.mock_calls == []


@pytest.mark.parametrize("service", SERVICES)
async def test_exec_preserves_shell_and_data(compose_env, service):
    env, calls = compose_env
    command = "printf '%s\\n' 'a;b' | cat\ntrue"
    overrides = dict(
        cwd="/app data",
        user="1000:1001",
        env={"EMPTY": "", "VALUE": "literal $ ;\nsecond line"},
        timeout_sec=15,
    )
    await env.service_exec(command, service=service, **overrides)
    if service == "db":
        calls.transport.service_exec.assert_awaited_once_with(
            command, service=service, **overrides
        )
    else:
        calls.exec.assert_awaited_once_with(command, **overrides)


async def test_safe_paths_and_exclusion_patterns(compose_env):
    env, calls = compose_env
    path = Path("local data") / "report"
    await env.service_upload_file(path, "/remote data")
    calls.upload_file.assert_awaited_once_with(path, "/remote data")
    await env.service_download_file("/remote data", path, service="db")
    calls.transport.service_download_file.assert_awaited_once_with(
        "/remote data", path, service="db"
    )
    kwargs = dict(
        source_dir="/remote data",
        target_dir=path,
        exclude=["*.log", "cache/[0-9]*"],
        service="db",
    )
    await env.service_download_dir_with_exclusions(**kwargs)
    calls._download_dir_with_exclusions_impl.assert_awaited_once_with(**kwargs)


@pytest.mark.parametrize("path", INVALID_PATHS)
def test_extra_compose_paths_validate_before_file_lookup(compose_env, tmp_path, path):
    env, _ = compose_env
    with pytest.raises(ValueError, match="extra Docker Compose path"):
        env._normalize_extra_docker_compose_paths([tmp_path / "missing", path])


def test_extra_compose_paths_preserve_files(compose_env, tmp_path):
    env, _ = compose_env
    path = tmp_path / "compose overlay.yaml"
    path.write_text("services: {}\n")
    expected = path.resolve()
    assert (
        env._normalize_extra_docker_compose_paths([path, str(path)]) == [expected] * 2
    )
    with pytest.raises(ValueError, match="sequence of paths"):
        env._normalize_extra_docker_compose_paths(str(path))
