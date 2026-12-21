import asyncio
import os
from queue import Queue
from threading import Thread
from unittest.mock import AsyncMock, MagicMock

import pytest

from harbor.api.client import api_base_url, create_client
from harbor.auth.errors import AuthenticationError
from harbor.auth.organization_selection import (
    OrganizationSelectionError,
    resolve_owner_organization,
)
from harbor.hosted.config import HostedAgentConfig, HostedJobConfig
from harbor.hosted.preflight import format_preflight_warnings, run_hosted_preflight
from harbor.models.trial.config import TaskConfig
from tests.unit.artifact_fixtures import membership, pager, sdk_mock


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("https:///tasks", id="empty-host"),
        pytest.param("https://[invalid", id="malformed-host"),
        pytest.param("https://@api.example.com", id="empty-userinfo"),
        pytest.param("https://user:pass@api.example.com", id="userinfo"),
        pytest.param("https://api.example.com?x=1", id="query"),
        pytest.param("https://api.example.com?", id="empty-query"),
        pytest.param("https://api.example.com#section", id="fragment"),
        pytest.param("https://api.example.com#", id="empty-fragment"),
        pytest.param("https://api.example.com /", id="whitespace"),
        pytest.param("\u2003https://api.example.com", id="unicode-whitespace"),
        pytest.param("https://api.example.com\t", id="tab"),
        pytest.param("https://api.example.com/\n", id="newline"),
        pytest.param("https://api.example.com/\x00", id="nul"),
        pytest.param("https://api.example.com/\x7f", id="del"),
        pytest.param("https://api.example.com:not-a-port", id="invalid-port"),
        pytest.param("https://api.example.com:65536", id="out-of-range-port"),
    ],
)
def test_api_base_url_rejects_malformed_urls(url):
    with pytest.raises(AuthenticationError):
        api_base_url(url)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_api_base_url_keeps_http_for_loopback(host):
    url = f"http://{host}:8000/api"
    assert api_base_url(f"{url}/") == url


def test_api_base_url_requires_https_for_remote_host():
    with pytest.raises(AuthenticationError, match="requires HTTPS"):
        api_base_url("http://api.example.com")


@pytest.mark.parametrize(
    "token", ["token\r", "token\n", "token\x00", "token\x1f", "token\x7f"]
)
def test_create_client_rejects_control_chars_in_explicit_token(token):
    with pytest.raises(AuthenticationError):
        create_client(base_url="https://api.example.com", access_token=token)


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", ["", " ", "\t\n"])
async def test_resolve_owner_organization_rejects_blank_request(requested):
    api = sdk_mock()
    with pytest.raises(OrganizationSelectionError):
        await resolve_owner_organization(api, requested)
    api.account.list_organization_memberships.assert_not_called()


@pytest.mark.asyncio
async def test_resolve_owner_organization_prefers_exact_slug():
    api = sdk_mock()
    display_match = membership(
        {"name": "first", "display_name": "Acme", "kind": "team"}
    )
    slug_match = membership({"name": "Acme", "display_name": "Other", "kind": "team"})
    api.account.list_organization_memberships = pager([display_match, slug_match])

    assert await resolve_owner_organization(api, " acme ") == slug_match


@pytest.mark.asyncio
async def test_resolve_owner_organization_rejects_ambiguous_display_name():
    api = sdk_mock()
    organizations = [
        membership({"name": "acme-one", "display_name": "Acme Inc", "kind": "team"}),
        membership({"name": "acme-two", "display_name": "Acme Inc", "kind": "team"}),
    ]
    api.account.list_organization_memberships = pager(organizations)

    with pytest.raises(OrganizationSelectionError) as error:
        await resolve_owner_organization(api, "acme inc")

    message = str(error.value).lower()
    assert "ambiguous" in message
    assert "acme-one" in message and "acme-two" in message


def _config(task: TaskConfig) -> HostedJobConfig:
    return HostedJobConfig(
        job_name="preflight",
        tasks=[task],
        agents=[HostedAgentConfig(name="oracle")],
    )


@pytest.fixture
def preflight_api(monkeypatch):
    api = MagicMock()
    api.__aenter__.return_value = api
    api.secrets.preflight = AsyncMock(return_value=MagicMock())
    api.secrets.preflight.return_value.model_dump.return_value = {"ok": True}
    monkeypatch.setattr("harbor.api.client.create_client", lambda **kwargs: api)
    return api


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Requires POSIX FIFOs")
def test_run_hosted_preflight_rejects_fifo_without_blocking(preflight_api, tmp_path):
    path = tmp_path / "task.toml"
    os.mkfifo(path)
    config = _config(TaskConfig(path=tmp_path))
    outcome = Queue(maxsize=1)

    def call_preflight():
        try:
            asyncio.run(run_hosted_preflight(config))
        except BaseException as exc:
            outcome.put(exc)
        else:
            outcome.put(None)

    worker = Thread(target=call_preflight, daemon=True)
    worker.start()
    worker.join(timeout=10)
    blocked = worker.is_alive()
    if blocked:
        descriptor = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        os.close(descriptor)
        worker.join(timeout=2)

    assert not worker.is_alive(), "FIFO cleanup could not release preflight"
    assert not blocked, "preflight blocked while opening a FIFO"
    error = outcome.get_nowait()
    assert isinstance(error, ValueError)
    assert "regular file" in str(error).lower()
    preflight_api.secrets.preflight.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("extra_bytes", [0, 1], ids=["at-limit", "over-limit"])
async def test_run_hosted_preflight_limits_task_config_bytes(
    preflight_api, tmp_path, extra_bytes
):
    limit = 4 * 1024 * 1024
    path = tmp_path / "task.toml"
    path.write_bytes(b"#".ljust(limit + extra_bytes, b"x"))
    config = _config(TaskConfig(path=tmp_path))

    if extra_bytes:
        with pytest.raises(ValueError, match="4 MiB"):
            await run_hosted_preflight(config)
        preflight_api.secrets.preflight.assert_not_awaited()
    else:
        assert await run_hosted_preflight(config) == {"ok": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ["invalid", "nan", "inf", "-inf", "0", "-1"])
async def test_run_hosted_preflight_timeout_falls_back_to_eight_seconds(
    preflight_api, monkeypatch, setting
):
    monkeypatch.setenv("HARBOR_HOSTED_PREFLIGHT_TIMEOUT_SEC", setting)

    await run_hosted_preflight(_config(TaskConfig(name="harbor/task", ref="latest")))

    options = preflight_api.secrets.preflight.await_args.kwargs["request_options"]
    assert options == {"timeout_in_seconds": 8.0}


@pytest.mark.parametrize(
    "samples",
    ["org/titanic", ("org/titanic",), {"task": "org/titanic"}],
)
def test_format_preflight_warnings_suppresses_non_list_samples(samples):
    warnings = format_preflight_warnings(
        {
            "task_requirements": [
                {
                    "env_var": "KAGGLE_API_KEY",
                    "phase": "verifier",
                    "task_count": 1,
                    "sample_tasks": samples,
                    "configured": False,
                }
            ]
        }
    )

    assert warnings.task_lines == [
        "  - 1 task(s) require KAGGLE_API_KEY in their verifier phase"
    ]
