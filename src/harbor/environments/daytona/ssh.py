"""Daytona's provider-specific SSH lease; all transport uses shared OpenSSH."""

import asyncio
import contextlib
import re
from collections.abc import AsyncIterator

from pydantic import BaseModel, ConfigDict, Field

from harbor.environments.ssh import SSHAccess, SSHAccessError, StreamHandle
from harbor.models.asp import ASPConfig, ASPConnection

_SSH_SETUP_TIMEOUT_SEC = 30


class DaytonaStreamReference(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    sandbox_id: str = Field(min_length=1, max_length=256, pattern=r"^[\w-][\w.-]*$")


def ssh_destination(command: str, token: str) -> tuple[str, int]:
    """Extract the SDK destination without executing its command string."""
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,1023}", token):
        raise SSHAccessError("Invalid Daytona SSH token")
    match = re.fullmatch(
        r"""ssh[ \t]+(?:-p[ \t]+([0-9]{1,5})[ \t]+)?(['"]?)([a-zA-Z0-9_.-]{1,1024})@([a-zA-Z0-9.-]{1,254})\2""",
        command,
    )
    if not match or match[3] != token:
        raise SSHAccessError("Daytona returned an invalid SSH destination")
    port, host = int(match[1] or "22"), str(match[4])
    domain = host.removesuffix(".")
    if len(domain) > 253 or not all(
        re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
        for label in domain.split(".")
    ):
        raise SSHAccessError("Invalid SSH gateway host")
    if not 1 <= port <= 65535:
        raise SSHAccessError("Invalid SSH gateway port")
    return host, port


@contextlib.asynccontextmanager
async def connect_ssh(handle: StreamHandle) -> AsyncIterator[SSHAccess]:
    from daytona.common.errors import DaytonaAuthenticationError, DaytonaError

    from harbor.environments.daytona.environment import DaytonaClientManager

    reference = DaytonaStreamReference.model_validate(handle.reference)
    try:
        async with asyncio.timeout(_SSH_SETUP_TIMEOUT_SEC):
            manager = await DaytonaClientManager.get_instance()
            daytona = await manager.get_client()
            sandbox = await daytona.get(reference.sandbox_id)
            if sandbox.state != "started":
                raise SSHAccessError(
                    "Sandbox is not running. Keep inspection runs alive with --no-delete."
                )
            workspace = handle.workspace or await sandbox.get_work_dir()
            parents = ".." in workspace.split("/")
            if parents or not re.fullmatch(r"/[^\x00-\x1f\x7f]{0,4095}", workspace):
                raise SSHAccessError("Invalid Daytona workspace path")
            lease = await sandbox.create_ssh_access(expires_in_minutes=60)
    except DaytonaAuthenticationError:
        raise SSHAccessError(
            "Missing Daytona credentials. Set DAYTONA_API_KEY (or DAYTONA_JWT_TOKEN "
            "and DAYTONA_ORGANIZATION_ID), then restart the viewer from that terminal."
        ) from None
    except (DaytonaError, TimeoutError, ValueError):
        raise SSHAccessError("Could not acquire Daytona SSH access") from None
    try:
        host, port = ssh_destination(lease.ssh_command, lease.token)
        config = ASPConfig(
            version="0",
            transport="ssh",
            connection=ASPConnection(host=host, port=port, user=lease.token),
            workspace=workspace,
        )
        async with SSHAccess(config) as access:
            yield access
    finally:
        with contextlib.suppress(Exception):
            async with asyncio.timeout(5):
                await sandbox.revoke_ssh_access(lease.token)
