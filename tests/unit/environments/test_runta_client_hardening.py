from __future__ import annotations

import logging
import traceback
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from runta import ConfigError

from harbor.environments.runta import client as runta_client
from harbor.environments.runta.client import RuntaClientConfig, RuntaClientManager


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch, tmp_path):
    monkeypatch.delenv("RUNTA_ENDPOINT", raising=False)
    monkeypatch.delenv("RUNTA_TOKEN", raising=False)
    monkeypatch.setenv("RUNTA_CONFIG", str(tmp_path / "absent.toml"))
    monkeypatch.setattr(runta_client, "register_async_cleanup", lambda _: None)
    monkeypatch.setattr(runta_client.atexit, "register", lambda _: None)


@pytest.fixture
def sdk_factory(monkeypatch):
    factory = Mock(return_value=SimpleNamespace(close=AsyncMock()))
    monkeypatch.setattr(runta_client, "AsyncRunta", factory)
    return factory


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("endpoint", "", "endpoint"),
        ("endpoint", "runta.test", "endpoint"),
        ("endpoint", "ftp://runta.test", "endpoint"),
        ("endpoint", "https://", "endpoint"),
        ("endpoint", "https://user:private-marker@runta.test", "endpoint"),
        ("endpoint", "https://runta.test?private-marker", "endpoint"),
        ("endpoint", "https://runta.test#private-marker", "endpoint"),
        ("endpoint", "https://runta.test:invalid", "endpoint"),
        ("endpoint", "https://runta.test:", "endpoint"),
        ("endpoint", "https://runta.test:0", "endpoint"),
        ("endpoint", "https://runta.test:65536", "endpoint"),
        ("endpoint", "https://[::1]extra", "endpoint"),
        ("endpoint", "http://runta.test", "endpoint"),
        ("token", "", "token"),
        ("token", "private-marker\n", "token"),
        ("token", "private-marker extra", "token"),
        ("token", "private-markeré", "token"),
        ("timeout", 0, "timeout"),
        ("timeout", -1, "timeout"),
        ("timeout", float("nan"), "timeout"),
        ("timeout", float("inf"), "timeout"),
        ("timeout", True, "timeout"),
        ("timeout", "10", "timeout"),
        ("timeout", 10**400, "timeout"),
    ],
)
async def test_invalid_config_does_not_construct_sdk(
    sdk_factory, field, value, message
):
    config = replace(RuntaClientConfig(None, None, 120), **{field: value})
    manager = RuntaClientManager()
    with pytest.raises(ValueError, match=message) as error:
        await manager.acquire(config)
    assert "private-marker" not in repr(config)
    assert "private-marker" not in str(error.value)
    sdk_factory.assert_not_called()


@pytest.mark.parametrize(
    ("env_var", "value", "message"),
    [
        ("RUNTA_ENDPOINT", "not-a-url", "endpoint"),
        ("RUNTA_TOKEN", "private-marker extra", "token"),
    ],
)
async def test_invalid_environment_fallback_is_rejected(
    monkeypatch, sdk_factory, env_var, value, message
):
    monkeypatch.setenv(env_var, value)
    manager = RuntaClientManager()
    with pytest.raises(ValueError, match=message) as error:
        await manager.acquire(RuntaClientConfig(None, None, 120))
    assert "private-marker" not in str(error.value)
    sdk_factory.assert_not_called()


async def test_environment_fallback_binds_shared_client_config(
    monkeypatch, sdk_factory
):
    monkeypatch.setenv("RUNTA_ENDPOINT", " http://localhost:8080/v2/ ")
    monkeypatch.setenv("RUNTA_TOKEN", " first-token ")
    manager = RuntaClientManager()
    config = RuntaClientConfig(None, None, 120, None)
    lease = await manager.acquire(config)
    try:
        sdk_factory.assert_called_once_with(
            endpoint="http://localhost:8080/v2/",
            token="first-token",
            timeout=120,
            connection_pool_maxsize=None,
        )
        monkeypatch.setenv("RUNTA_TOKEN", "second-token")
        with pytest.raises(ValueError, match="configuration conflicts") as error:
            await manager.acquire(config)
        assert "first-token" not in str(error.value)
        assert "second-token" not in str(error.value)
        sdk_factory.assert_called_once()
    finally:
        lease.release()
        await lease.wait_closed()


@pytest.mark.parametrize(
    "endpoint",
    ["https://runta.test/api/", "http://127.0.0.1:8080", "http://[::1]:8080"],
)
async def test_explicit_credentials_take_precedence_over_environment(
    monkeypatch, sdk_factory, endpoint
):
    monkeypatch.setenv("RUNTA_ENDPOINT", "not-a-url")
    monkeypatch.setenv("RUNTA_TOKEN", "invalid token")
    manager = RuntaClientManager()
    lease = await manager.acquire(RuntaClientConfig(endpoint, "valid-token", 0.5))
    try:
        sdk_factory.assert_called_once_with(
            endpoint=endpoint,
            token="valid-token",
            timeout=0.5,
            connection_pool_maxsize=250,
        )
    finally:
        lease.release()
        await lease.wait_closed()


async def test_sdk_config_failure_has_no_sensitive_exception_chain(
    monkeypatch, tmp_path
):
    config_path = tmp_path / "private-marker.toml"
    config_path.write_text("[unterminated")
    monkeypatch.setenv("RUNTA_CONFIG", str(config_path))
    manager = RuntaClientManager()
    with pytest.raises(ConfigError, match="check endpoint and token") as error:
        await manager.acquire(RuntaClientConfig(None, None, 120))
    assert "private-marker" not in "".join(traceback.format_exception(error.value))
    assert error.value.__cause__ is None
    assert error.value.__context__ is None


async def test_idle_cleanup_log_omits_transport_error_details(sdk_factory, caplog):
    sdk_factory.return_value.close.side_effect = OSError("private-marker")
    manager = RuntaClientManager()
    lease = await manager.acquire(RuntaClientConfig(None, None, 120))
    with caplog.at_level(logging.DEBUG):
        lease.release()
        await lease.wait_closed()
    assert "Failed to close idle Runta client" in caplog.text
    assert "private-marker" not in caplog.text
    assert any(
        record.exc_info and record.exc_info[2] is not None for record in caplog.records
    )
