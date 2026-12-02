from typing import cast
from unittest.mock import AsyncMock

import httpx
import pytest

from harbor.environments.sbx.cloud import client as client_module
from harbor.environments.sbx.cloud.client import Clients, Connection
from harbor.environments.sbx.cloud.http import EndpointClient
from harbor.environments.sbx.options import CloudOptions as Options


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("endpoint", "http://sandbox.example"),
        ("endpoint", "https://user:private-token@sandbox.example"),
        ("policy_endpoint", "http://policy.example"),
        ("token_env", ""),
        ("token_env", "INVALID NAME"),
        ("token_env", "INVALID=NAME"),
        ("rpc_timeout", 0),
        ("rpc_timeout", float("inf")),
        ("management_timeout", float("nan")),
        ("cleanup_timeout", -1),
        ("transfer_timeout", float("inf")),
        ("command_timeout", 0),
        ("credential_refresh_margin", -1),
        ("management_request_interval_sec", float("nan")),
        ("poll_interval", 1),
        ("reconnect_attempts", -1),
        ("reconnect_attempts", 11),
        ("reconnect_attempts", 1.5),
        ("reconnect_attempts", True),
    ],
)
def test_unvalidated_options_are_rejected_without_disclosing_values(field, value):
    options = Options.model_construct(**{field: value})

    with pytest.raises(ValueError, match=field) as caught:
        Clients(options)

    assert "private-token" not in str(caught.value)


@pytest.mark.parametrize("token", [None, "", "private-token with spaces"])
async def test_open_requires_a_valid_api_token_before_allocating_http(
    monkeypatch, token
):
    if token is None:
        monkeypatch.delenv("SBX_TOKEN", raising=False)
    else:
        monkeypatch.setenv("SBX_TOKEN", token)
    http = AsyncMock()
    monkeypatch.setattr(client_module.httpx, "AsyncClient", http)
    clients = Clients(Options())

    with pytest.raises(ValueError) as caught:
        await clients.open()

    assert "private-token" not in str(caught.value)
    http.assert_not_called()
    await clients.close()


class FailingSetupClient:
    def __init__(self, cleanup_fails):
        self.cleanup_fails = cleanup_fails
        self.close_attempts = 0
        self.closed = False

    async def __aenter__(self):
        raise RuntimeError("setup failed")

    async def aclose(self):
        self.close_attempts += 1
        self.closed = True
        if self.cleanup_fails and self.close_attempts == 1:
            raise RuntimeError("setup cleanup failed")


@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_partial_setup_closes_registered_clients_and_preserves_failures(
    monkeypatch, cleanup_fails
):
    monkeypatch.setenv("SBX_TOKEN", "valid-token")
    real_client = httpx.AsyncClient
    opened = []
    partial = FailingSetupClient(cleanup_fails)

    def create_client(*args, **kwargs):
        if opened:
            return partial
        http = real_client(
            *args,
            transport=httpx.MockTransport(lambda _: httpx.Response(200)),
            **kwargs,
        )
        opened.append(http)
        return http

    monkeypatch.setattr(client_module.httpx, "AsyncClient", create_client)
    clients = Clients(Options())

    if cleanup_fails:
        with pytest.raises(BaseExceptionGroup) as caught:
            await clients.open()
        assert "setup failed" in repr(caught.value)
        assert "setup cleanup failed" in repr(caught.value)
    else:
        with pytest.raises(RuntimeError, match="setup failed"):
            await clients.open()

    assert opened[0].is_closed
    assert partial.closed
    await clients.close()
    assert partial.close_attempts == 1 + cleanup_fails


class FailFirstClose:
    def __init__(self):
        self.attempts = 0

    async def aclose(self):
        self.attempts += 1
        if self.attempts == 1:
            raise RuntimeError("transport close failed")


async def test_repeated_close_retries_only_the_failed_connection():
    clients = Clients(Options())
    transport = FailFirstClose()
    connection = Connection(cast(EndpointClient, transport), refresh_at=float("inf"))
    clients._connections.add(connection)
    clients._connection = connection

    with pytest.raises(ExceptionGroup, match="Sandbox client closure failed"):
        await clients.close()

    assert transport.attempts == 1
    assert connection in clients._connections

    await clients.close()
    await clients.close()

    assert transport.attempts == 2
    assert not clients._connections
    assert clients._connection is None
