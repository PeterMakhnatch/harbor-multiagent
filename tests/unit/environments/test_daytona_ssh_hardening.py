import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from daytona.common.errors import DaytonaError
from pydantic import ValidationError

from harbor.environments.daytona import ssh as daytona_ssh
from harbor.environments.daytona.environment import DaytonaClientManager
from harbor.environments.daytona.ssh import connect_ssh, ssh_destination
from harbor.environments.ssh import SSHAccessError, StreamHandle


@pytest.mark.parametrize(
    "command",
    [
        "not-ssh token@gateway.example.com",
        "ssh token@gateway.example.com extra",
        "ssh -p 22 -p 443 token@gateway.example.com",
        "ssh -p +22 token@gateway.example.com",
        "ssh -p 1_22 token@gateway.example.com",
        "ssh -p １２ token@gateway.example.com",
        "ssh -p 0 token@gateway.example.com",
        "ssh token@gateway..example.com",
        "ssh token@gateway-.example.com",
        "ssh token@gateway." + "a" * 64,
        "ssh token@gateway.example.com\n",
        "ssh 'token@gateway.example.com",
    ],
)
def test_rejects_malformed_lease_commands(command):
    with pytest.raises(SSHAccessError) as error:
        ssh_destination(command, "token")
    assert "token@gateway" not in str(error.value)
    assert error.value.__cause__ is None


@pytest.mark.parametrize("token", ["", "two words", "two@parts", "-token", "tökén"])
def test_rejects_invalid_lease_token(token):
    with pytest.raises(SSHAccessError, match="Invalid Daytona SSH token"):
        ssh_destination(f"ssh '{token}@gateway.example.com'", token)


@pytest.mark.parametrize("token", ["token-123", "token_123", "token.123"])
def test_accepts_matching_lease_token_and_port(token):
    assert ssh_destination(f"ssh -p 65535 '{token}@gateway.example.com'", token) == (
        "gateway.example.com",
        65535,
    )


@pytest.fixture
def lease_sandbox(monkeypatch):
    sandbox = SimpleNamespace(
        state="started",
        get_work_dir=AsyncMock(return_value="/app"),
        create_ssh_access=AsyncMock(
            return_value=SimpleNamespace(
                token="token", ssh_command="ssh token@gateway.example.com"
            )
        ),
        revoke_ssh_access=AsyncMock(),
    )
    client = SimpleNamespace(get=AsyncMock(return_value=sandbox))
    manager = SimpleNamespace(get_client=AsyncMock(return_value=client))
    monkeypatch.setattr(
        DaytonaClientManager, "get_instance", AsyncMock(return_value=manager)
    )
    return sandbox


@pytest.mark.parametrize("sandbox_id", [".", "..", "../sandbox"])
async def test_rejects_invalid_sandbox_path_segment(lease_sandbox, sandbox_id):
    handle = StreamHandle(provider="daytona", reference={"sandbox_id": sandbox_id})
    with pytest.raises(ValidationError):
        async with connect_ssh(handle):
            pytest.fail("Invalid sandbox ID must not open a connection")
    DaytonaClientManager.get_instance.assert_not_awaited()
    lease_sandbox.create_ssh_access.assert_not_awaited()


@pytest.mark.parametrize(
    "workspace",
    ["relative", "/app/../other", "/..", "/app\x00", "/app\n", "/" + "a" * 4096],
)
async def test_invalid_sdk_workspace_does_not_create_lease(lease_sandbox, workspace):
    lease_sandbox.get_work_dir.return_value = workspace
    handle = StreamHandle(provider="daytona", reference={"sandbox_id": "sandbox"})
    with pytest.raises(SSHAccessError, match="Invalid Daytona workspace path"):
        async with connect_ssh(handle):
            pytest.fail("Invalid working directory must not open a connection")
    lease_sandbox.create_ssh_access.assert_not_awaited()


async def test_invalid_token_still_revokes_lease(lease_sandbox):
    lease_sandbox.create_ssh_access.return_value.token = "invalid token"
    handle = StreamHandle(provider="daytona", reference={"sandbox_id": "sandbox"})
    with pytest.raises(SSHAccessError, match="Invalid Daytona SSH token"):
        async with connect_ssh(handle):
            pytest.fail("Invalid token must not open a connection")
    lease_sandbox.revoke_ssh_access.assert_awaited_once_with("invalid token")


@pytest.mark.parametrize("error_type", [DaytonaError, TimeoutError])
async def test_lease_acquisition_errors_do_not_expose_provider_messages(
    lease_sandbox, error_type
):
    lease_sandbox.create_ssh_access.side_effect = error_type(
        "private provider response"
    )
    handle = StreamHandle(provider="daytona", reference={"sandbox_id": "sandbox"})
    with pytest.raises(
        SSHAccessError, match="Could not acquire Daytona SSH access"
    ) as error:
        async with connect_ssh(handle):
            pytest.fail("Failed acquisition must not open a connection")
    assert "private provider response" not in str(error.value)
    assert error.value.__suppress_context__
    lease_sandbox.revoke_ssh_access.assert_not_awaited()


async def test_lease_acquisition_has_deadline(lease_sandbox, monkeypatch):
    async def pending_lease(**kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(daytona_ssh, "_SSH_SETUP_TIMEOUT_SEC", 0)
    lease_sandbox.create_ssh_access.side_effect = pending_lease
    handle = StreamHandle(provider="daytona", reference={"sandbox_id": "sandbox"})
    with pytest.raises(SSHAccessError, match="Could not acquire Daytona SSH access"):
        async with connect_ssh(handle):
            pytest.fail("Timed out acquisition must not open a connection")
    lease_sandbox.create_ssh_access.assert_awaited_once()
    lease_sandbox.revoke_ssh_access.assert_not_awaited()
