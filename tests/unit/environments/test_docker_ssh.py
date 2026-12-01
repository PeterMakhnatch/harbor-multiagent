import asyncio
import contextlib
import io
import json
import tarfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest

from harbor.agents.installed.claude_code import ClaudeCode
from harbor.environments.base import ExecResult
from harbor.environments.docker import ssh
from harbor.environments.docker.docker import DockerEnvironment
from harbor.environments.seat import SeatEnvironment
from harbor.environments.ssh import SSHAccess, SSHAccessError, StreamHandle
from harbor.models.task.config import (
    EnvironmentConfig,
    NetworkMode,
    NetworkPolicy,
    TaskOS,
)
from harbor.models.trial.paths import TrialPaths
from harbor.trial.sync_trajectory import sync_trajectory


@pytest.fixture
def handle(tmp_path, monkeypatch):
    monkeypatch.setattr(ssh, "user_cache_path", lambda _: tmp_path / "cache")
    return StreamHandle(
        provider="docker",
        reference={"container_id": "a" * 64, "context": "desktop-linux"},
    )


@pytest.fixture
def daemon(monkeypatch):
    data = {
        "running": True,
        "ports": {"22222/tcp": [{"HostIp": "127.0.0.1", "HostPort": "34567"}]},
        "workspace": "/app",
    }
    uploads = []

    async def run(*command, input=None):
        if command[0] == "ssh-keygen":
            path = Path(command[-1])
            path.write_text(f"private-{path.name}")
            path.with_suffix(".pub").write_text("ssh-ed25519 AAAA public-key")
        elif "exec" in command:
            uploads.append(input)
        elif "context" in command:
            return b"unix:///var/run/docker.sock"
        else:
            return json.dumps(data).encode()
        return b""

    monkeypatch.setattr(ssh, "run_local", run)
    monkeypatch.setattr(SSHAccess, "run", AsyncMock(return_value=b""))
    return SimpleNamespace(data=data, uploads=uploads)


@pytest.fixture
def environment():
    return SimpleNamespace(
        exec=AsyncMock(return_value=ExecResult(return_code=0)),
        _run_docker_compose_command=AsyncMock(
            return_value=ExecResult(stdout="a" * 64, return_code=0)
        ),
        task_env_config=EnvironmentConfig(),
    )


async def test_setup_keeps_client_key_local_and_resolves_workspace(
    handle, daemon, environment
):
    created = await ssh.start_ssh(environment, "desktop-linux")
    assert created == handle
    directory = ssh._key_dir(ssh.DockerStreamReference.model_validate(handle.reference))
    assert (directory / "identity").read_text() == "private-identity"
    assert not (directory / "host_key").exists()
    with tarfile.open(fileobj=io.BytesIO(daemon.uploads[0])) as archive:
        assert set(archive.getnames()) == {"authorized_keys", "host_key", "sshd_config"}
        assert b"private-identity" not in daemon.uploads[0]
    async with ssh.connect_ssh(handle) as access:
        assert access.config.workspace == "/app"
        assert access.config.connection.host == "127.0.0.1"
        assert access.config.connection.port == 34567
        assert access.config.connection.host_key == "ssh-ed25519 AAAA"
    handle.workspace = "/workspace"
    async with ssh.connect_ssh(handle) as access:
        assert access.config.workspace == "/workspace"
    ssh.remove_keys(handle)
    assert not directory.exists()


async def test_failed_setup_removes_private_keys(
    handle, daemon, environment, monkeypatch
):
    monkeypatch.setattr(
        SSHAccess, "__aenter__", AsyncMock(side_effect=SSHAccessError("failed"))
    )
    with pytest.raises(SSHAccessError, match="failed"):
        await ssh.start_ssh(environment, "desktop-linux")
    assert not ssh._key_dir(
        ssh.DockerStreamReference.model_validate(handle.reference)
    ).exists()


@pytest.mark.parametrize("return_code", [1, 127])
async def test_failed_install_stops_before_creating_ssh_keys(
    handle, environment, return_code
):
    environment.exec.return_value = ExecResult(return_code=return_code)
    with pytest.raises(SSHAccessError, match="apt-get.*openssh-server"):
        await ssh.start_ssh(environment, "desktop-linux")
    environment._run_docker_compose_command.assert_not_awaited()
    assert not ssh._key_dir(
        ssh.DockerStreamReference.model_validate(handle.reference)
    ).exists()


@pytest.mark.parametrize("failure", ["stopped", "public-port", "missing-key"])
async def test_unavailable_container_does_not_yield_access(handle, daemon, failure):
    directory = ssh._key_dir(ssh.DockerStreamReference.model_validate(handle.reference))
    directory.mkdir(parents=True)
    (directory / "host_key.pub").write_text("ssh-ed25519 AAAA")
    if failure != "missing-key":
        (directory / "identity").write_text("private-key")
    if failure == "stopped":
        daemon.data["running"] = False
    elif failure == "public-port":
        daemon.data["ports"]["22222/tcp"][0]["HostIp"] = "0.0.0.0"
    with pytest.raises(SSHAccessError):
        async with ssh.connect_ssh(handle):
            pytest.fail("Invalid access must not be returned")


async def test_remote_context_is_rejected(handle, monkeypatch):
    run = AsyncMock(return_value=b"ssh://remote-host")
    monkeypatch.setattr(ssh, "run_local", run)
    with pytest.raises(SSHAccessError, match="local Docker context"):
        async with ssh.connect_ssh(handle):
            pass
    assert run.await_count == 1


def _stream_environment(tmp_path, monkeypatch, mode):
    (tmp_path / "Dockerfile").write_text("FROM ubuntu:24.04")
    if mode == "compose":
        (tmp_path / "docker-compose.yaml").write_text("services:\n  main: {}\n")
    monkeypatch.setattr(
        DockerEnvironment, "_egress_control_kernel_support", staticmethod(lambda: True)
    )
    return DockerEnvironment(
        environment_dir=tmp_path,
        environment_name="test",
        session_id="Test.Trial",
        trial_paths=TrialPaths(tmp_path / "trial"),
        task_env_config=EnvironmentConfig(
            os=TaskOS.WINDOWS if mode == "windows" else TaskOS.LINUX, workdir="/app"
        ),
        network_policy=NetworkPolicy(network_mode=NetworkMode.NO_NETWORK)
        if mode == "egress"
        else None,
        stream=True,
    )


def test_unsupported_configuration_rejected_before_start(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="stream mode"):
        _stream_environment(tmp_path, monkeypatch, "windows")


async def test_start_publishes_local_port_and_no_delete_preserves_access(
    tmp_path, handle, monkeypatch
):
    (tmp_path / "Dockerfile").write_text("FROM ubuntu:24.04")
    environment = DockerEnvironment(
        environment_dir=tmp_path,
        environment_name="test",
        session_id="test",
        trial_paths=TrialPaths(tmp_path / "trial"),
        task_env_config=EnvironmentConfig(docker_image="ubuntu:24.04"),
        stream=True,
    )
    monkeypatch.setattr(environment, "_validate_daemon_mode", lambda: None)
    monkeypatch.setattr(environment, "_validate_image_os", AsyncMock())
    command = AsyncMock(return_value=ExecResult(return_code=0))
    monkeypatch.setattr(environment, "_run_docker_compose_command", command)
    monkeypatch.setattr(ssh, "local_context", AsyncMock(return_value="desktop-linux"))
    monkeypatch.setattr(ssh, "start_ssh", AsyncMock(return_value=handle))
    await environment.start(force_build=False)
    overlay = environment._stream_compose_path
    assert overlay in environment._docker_compose_paths
    assert json.loads(overlay.read_text())["services"]["main"]["ports"] == [
        {"target": 22222, "host_ip": "127.0.0.1"}
    ]
    directory = ssh._key_dir(ssh.DockerStreamReference.model_validate(handle.reference))
    directory.mkdir(parents=True)
    command.reset_mock()
    await environment.stop(delete=False)
    command.assert_not_awaited()
    assert directory.exists()
    assert environment.stream_handle == handle
    await environment.stop(delete=True)
    command.assert_awaited_once_with(
        ["down", "--rmi", "local", "--volumes", "--remove-orphans"]
    )
    assert not directory.exists()
    assert not overlay.exists()


@pytest.mark.parametrize(
    ("reference", "valid"),
    [
        ({"container_id": "a" * 64}, True),
        ({"project": "trial", "service": "main"}, True),
        ({"container_id": "a" * 64, "project": "trial", "service": "main"}, False),
        ({"container_id": "a" * 64, "service": "main"}, False),
        ({"project": "trial"}, False),
        ({"service": "main"}, False),
        ({}, False),
    ],
)
def test_reference_names_a_container_or_a_compose_service(reference, valid):
    reference = {"context": "desktop-linux", **reference}
    if valid:
        parsed = ssh.DockerStreamReference.model_validate(reference)
        assert parsed.model_dump(exclude_none=True) == reference
    else:
        with pytest.raises(ValueError, match="container_id or both"):
            ssh.DockerStreamReference.model_validate(reference)


@pytest.mark.parametrize("mode", ["compose", "egress"])
async def test_compose_stream_starts_and_stops_without_ssh_overlay_or_keys(
    tmp_path, monkeypatch, mode
):
    monkeypatch.setattr(ssh, "user_cache_path", lambda _: tmp_path / "cache")
    environment = _stream_environment(tmp_path, monkeypatch, mode)
    assert environment._uses_compose is (mode == "compose")
    assert environment._enable_egress_control is (mode == "egress")
    monkeypatch.setattr(environment, "_validate_daemon_mode", lambda: None)
    monkeypatch.setattr(environment, "_validate_image_os", AsyncMock())
    monkeypatch.setattr(
        environment, "_ensure_egress_control_sidecar_image_built", AsyncMock()
    )
    command = AsyncMock(return_value=ExecResult(return_code=0))
    monkeypatch.setattr(environment, "_run_docker_compose_command", command)
    monkeypatch.setattr(ssh, "local_context", AsyncMock(return_value="desktop-linux"))
    start_ssh = AsyncMock()
    monkeypatch.setattr(ssh, "start_ssh", start_ssh)
    await environment.start(force_build=False)
    start_ssh.assert_not_awaited()
    assert environment._stream_compose_path is None
    assert environment.stream_handle == _compose_handle("main", "/app")
    await environment.stop(delete=True)
    assert environment._stream_handle is None
    assert not (tmp_path / "cache").exists()


def _compose_handle(service, workspace=None):
    return StreamHandle(
        provider="docker",
        reference={
            "context": "desktop-linux",
            "project": "test-trial",
            "service": service,
        },
        workspace=workspace,
    )


@pytest.fixture
def compose(tmp_path, monkeypatch):
    state = SimpleNamespace(
        containers={"maya": ["c-maya"], "raj": ["c-raj"]},
        workdir='"/srv"',
        local=[],
        execs=[],
    )
    spawn = asyncio.create_subprocess_exec

    async def run(*command, input=None):
        state.local.append(command)
        if "context" in command:
            return b"unix:///var/run/docker.sock"
        if "ps" in command:
            service = command[-1].rpartition("=")[2]
            return "\n".join(state.containers[service]).encode()
        return state.workdir.encode()

    async def exec_in_container(*command, **pipes):
        # Each container is a host directory, so the wrapped command really runs.
        state.execs.append(command)
        root = tmp_path / command[-4]
        root.mkdir(exist_ok=True)
        return await spawn("sh", "-c", command[-1], cwd=root, **pipes)

    monkeypatch.setattr(ssh.shutil, "which", lambda _: "/usr/bin/docker")
    monkeypatch.setattr(ssh, "run_local", run)
    monkeypatch.setattr(ssh.asyncio, "create_subprocess_exec", exec_in_container)
    return state


@pytest.mark.parametrize(
    ("workspace", "workdir", "cwd"),
    [
        (None, '"/srv"', ["-w", "/srv"]),
        ("/workspace", '"/srv"', ["-w", "/workspace"]),
        (None, '""', []),
        (None, "<no value>", []),
    ],
)
async def test_compose_access_execs_in_the_service_container(
    compose, workspace, workdir, cwd
):
    compose.workdir = workdir
    async with ssh.connect_ssh(_compose_handle("maya", workspace)) as access:
        assert access.config.workspace == (cwd[-1] if cwd else "/")
        assert await access.run("printf ok") == b"ok"
        with pytest.raises(SSHAccessError, match="port forwarding"):
            async with access.process("true", forward=(1, 2)):
                pytest.fail("Port forwarding must not start a process")
    docker = ("docker", "--context", "desktop-linux")
    label = "--filter label=com.docker.compose"
    ps = (
        f"ps -q --filter status=running {label}.project=test-trial {label}.service=maya"
    )
    inspect = ("inspect", "--format", "{{json .Config.WorkingDir}}", "c-maya")
    expected = [(*docker, *ps.split()), (*docker, *inspect)]
    assert compose.local[1:] == expected[: 1 if workspace else 2]
    assert compose.execs == [
        (*docker, "exec", "-i", *cwd, "c-maya", "sh", "-c", "printf ok")
    ]


@pytest.mark.parametrize("containers", [[], ["c-maya", "c-stale"]])
async def test_compose_access_requires_exactly_one_running_container(
    compose, containers
):
    compose.containers["maya"] = containers
    with pytest.raises(SSHAccessError, match="exactly one running service"):
        async with ssh.connect_ssh(_compose_handle("maya")):
            pytest.fail("Ambiguous access must not be returned")
    assert compose.execs == []


async def test_two_seats_sync_their_own_trajectories_concurrently(
    tmp_path, monkeypatch, compose
):
    project = _stream_environment(tmp_path, monkeypatch, "compose")
    project._stream_handle = ssh.start_compose_stream(project, "desktop-linux")
    agents = {}
    async with contextlib.AsyncExitStack() as stack:
        stack.enter_context(
            patch.object(
                ClaudeCode,
                "remote_session_logs_dir",
                new_callable=PropertyMock,
                return_value=PurePosixPath("sessions"),
            )
        )
        for service in ("maya", "raj"):
            session = tmp_path / f"c-{service}" / "sessions" / "projects" / "-app"
            session.mkdir(parents=True)
            content = [{"type": "text", "text": service}]
            message = {
                "type": "assistant",
                "sessionId": "session",
                "timestamp": "2026-01-01T00:00:00Z",
                "message": {"id": service, "role": "assistant", "content": content},
            }
            (session / "session.jsonl").write_text(json.dumps(message) + "\n")
            seat = SeatEnvironment(
                project,
                service,
                session_id=f"test__{service}",
                trial_paths=TrialPaths(tmp_path / "trial" / "seats" / service),
            )
            assert seat.stream_enabled is True
            agents[service] = ClaudeCode(
                logs_dir=tmp_path / service, model_name="test/model"
            )
            await stack.enter_async_context(
                sync_trajectory(seat, agents[service], tmp_path / service)
            )
        async with asyncio.timeout(10):
            while not all(
                (tmp_path / service / "trajectory.json").exists() for service in agents
            ):
                await asyncio.sleep(0.01)
    for service in agents:
        trajectory = json.loads((tmp_path / service / "trajectory.json").read_text())
        assert [step["message"] for step in trajectory["steps"]] == [service]
    assert {command[-4] for command in compose.execs} == {"c-maya", "c-raj"}
    assert all(command[5:7] == ("-w", "/srv") for command in compose.execs)
