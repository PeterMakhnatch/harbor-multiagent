import asyncio
import json
import logging
import traceback
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import httpx
import pytest

from harbor.environments.sbx import remote
from harbor.environments.sbx.cloud import sandboxes
from harbor.environments.sbx.cloud.client import Clients
from harbor.environments.sbx.cloud.http import Sandbox
from harbor.environments.sbx.errors import InfrastructureTimeout
from harbor.environments.sbx.options import CloudOptions


SECRET = "secret-credential-marker"


def create_params(**overrides):
    return {
        "display_name": "Harbor test",
        "image_ref": "docker/sandbox-templates:shell-docker",
        "cpus": 2,
        "memory_mib": 4096,
        "platform": "linux/amd64",
        "lifetime_sec": 42,
        **overrides,
    }


def resource(**core):
    return {
        "name": "sandboxes/test",
        "uid": "sandbox-1",
        "core": {
            "status": "running",
            "etag": '"v1"',
            "endpoint": {
                "uri": "https://guest.example",
                "sandbox": "sandboxes/test",
                "sandboxUid": "sandbox-1",
                "credentialAudience": "guest",
            },
            **core,
        },
    }


def clients(send, **options):
    return cast(
        Clients,
        SimpleNamespace(
            management=SimpleNamespace(request=send),
            options=CloudOptions().model_copy(update={"poll_interval": 0, **options}),
        ),
    )


def assert_redacted(error):
    assert SECRET not in "".join(traceback.format_exception(error))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("display_name", ""),
        ("display_name", " \t"),
        ("display_name", SECRET + "\r\n"),
        ("image_ref", ""),
        ("image_ref", "registry.example/my template"),
        ("image_ref", f"https://user:{SECRET}@registry.example/host"),
        ("image_ref", "registry.example/host@invalid"),
        ("image_ref", "registry.example//host"),
        ("cpus", True),
        ("cpus", 0),
        ("cpus", 17),
        ("memory_mib", 0),
        ("memory_mib", 32769),
        ("memory_mib", 4096.5),
        ("platform", "windows/amd64"),
        ("platform", "linux/amd64/v2"),
        ("lifetime_sec", 0),
        ("lifetime_sec", 1.5),
        ("lifetime_sec", 315_576_000_001),
    ],
)
def test_create_params_rejected_without_echo(key, value):
    with pytest.raises(ValueError) as error:
        sandboxes.create_sandbox_request(**create_params(**{key: value}))
    assert_redacted(error.value)


@pytest.mark.parametrize(
    "image_ref",
    [
        "docker/sandbox-templates:shell-docker",
        "registry.example:5000/team/host:tag",
        "registry.example/team/host@sha256:" + "a" * 64,
    ],
)
def test_valid_create_params_preserve_wire_values(image_ref):
    body = sandboxes.create_sandbox_request(
        **create_params(
            image_ref=image_ref,
            platform="linux/arm64",
            cpus=16,
            memory_mib=32768,
        )
    )
    assert body["imageRef"] == image_ref
    assert body["platform"] == {"os": "linux", "architecture": "arm64"}
    assert body["resources"] == {"cpus": 16, "memoryMib": 32768}
    assert body["features"]["timeouts"] == {"timeout": "42s", "onTimeout": "delete"}
    assert "templateRef" not in body


@pytest.mark.parametrize("operation", ["put", "delete"])
@pytest.mark.parametrize(
    "sandbox_id", ["", ".", "..", "tenant/..", "tenant//name", f"{SECRET}\r\n"]
)
async def test_invalid_policy_ids_never_dispatch(operation, sandbox_id):
    request = AsyncMock()
    headers = AsyncMock(return_value={})
    client = sandboxes.NetworkPolicyClient(
        CloudOptions(),
        cast(httpx.AsyncClient, SimpleNamespace(request=request)),
        headers=headers,
    )
    with pytest.raises(ValueError) as error:
        if operation == "put":
            await client.put(sandbox_id, {"mode": "deny-all"})
        else:
            await client.delete(sandbox_id)
    assert_redacted(error.value)
    request.assert_not_awaited()
    headers.assert_not_awaited()


async def test_policy_id_is_encoded_and_failure_does_not_echo_provider_data():
    def respond(request):
        assert request.url.raw_path.endswith(b"/sandboxes/tenant%2Fname/network-policy")
        return httpx.Response(
            400, json={"message": SECRET}, extensions={"reason_phrase": SECRET.encode()}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = sandboxes.NetworkPolicyClient(
            CloudOptions(), http, headers=AsyncMock(return_value={})
        )
        with pytest.raises(httpx.HTTPStatusError) as error:
            await client.put("tenant/name", {"mode": "deny-all"})
    assert_redacted(error.value)
    assert "HTTP 400" in str(error.value)


@pytest.mark.parametrize("key", ["name", "uid"])
async def test_create_without_valid_identity_retains_uncertainty(key):
    response = resource()
    response[key] = SECRET + "\r\n"
    send = AsyncMock(return_value=response)
    outcome = sandboxes.CreationOutcome()
    with pytest.raises(sandboxes.CreateOutcomeUnknown) as error:
        await sandboxes.create(clients(send), {}, "key", outcome)
    assert outcome.dispatched and outcome.uncertain
    assert_redacted(error.value)
    send.assert_awaited_once()


async def test_malformed_create_with_valid_identity_is_cleaned_up(
    tmp_path, monkeypatch
):
    owner = remote.CloudSandbox(
        CloudOptions(cache_dir=tmp_path), logging.getLogger(__name__), lambda: None
    )
    send = AsyncMock(
        side_effect=[
            resource(endpoint={"uri": SECRET}),
            resource(endpoint={"uri": SECRET}),
            {},
        ]
    )
    fake = SimpleNamespace(
        options=owner.options,
        management=SimpleNamespace(request=send),
        open=AsyncMock(),
        close=AsyncMock(),
        bind=AsyncMock(),
        owner_context=None,
    )
    monkeypatch.setattr(remote, "Clients", lambda *_: fake)
    with pytest.raises(RuntimeError, match="failed to reach") as error:
        async with owner.startup(cpus=2, memory_mib=4096):
            pytest.fail("Malformed sandbox must not reach task startup")
    assert_redacted(error.value)
    assert [call.args[0] for call in send.await_args_list] == ["POST", "GET", "DELETE"]
    assert send.await_args.kwargs["headers"]["If-Match"] == '"v1"'
    fake.bind.assert_not_awaited()
    fake.close.assert_awaited_once()
    receipt = json.loads(owner._receipt_path.read_text())
    assert receipt["state"] == "deleted"
    assert receipt["id"] == "sandbox-1"
    assert not owner.created


@pytest.mark.parametrize("phase", ["create", "ready", "delete"])
async def test_nonfinite_operation_timeout_never_dispatches(phase):
    send = AsyncMock()
    conn = clients(send, management_timeout=float("inf"), cleanup_timeout=float("inf"))
    with pytest.raises(ValueError, match="timeout"):
        if phase == "create":
            await sandboxes.create(conn, {}, "key")
        elif phase == "ready":
            await sandboxes.ready(
                conn, Sandbox.model_validate(resource(status="starting"))
            )
        else:
            await sandboxes.delete(conn, Sandbox.model_validate(resource()))
    send.assert_not_awaited()


async def test_ready_bounds_poll_request_without_owning_trial_deadline():
    async def blocked(*args, **kwargs):
        await asyncio.Event().wait()

    send = AsyncMock(side_effect=blocked)
    with pytest.raises(InfrastructureTimeout, match="management operation"):
        await sandboxes.ready(
            clients(send, management_timeout=0.01),
            Sandbox.model_validate(resource(status="starting")),
        )
    send.assert_awaited_once()


@pytest.mark.parametrize("response", ["status", "shape", "expiry", "endpoint"])
async def test_ready_error_diagnostics_do_not_echo_provider_values(response):
    body = resource()
    if response == "status":
        body["core"]["status"] = SECRET
    elif response == "shape":
        body["core"]["status"] = {"message": SECRET}
    elif response == "expiry":
        body["effectiveFeatures"] = {"timeouts": {"expiresAt": SECRET}}
    else:
        body["core"]["endpoint"]["uri"] = "https://guest.example:" + SECRET
    send = AsyncMock(return_value=body)
    with pytest.raises((ValueError, RuntimeError)) as error:
        await sandboxes.ready(
            clients(send), Sandbox.model_validate(resource(status="starting"))
        )
    assert_redacted(error.value)
    send.assert_awaited_once()


@pytest.mark.parametrize("etag", ["*", 'W/"weak"', '"a","b"', SECRET + "\n"])
async def test_delete_rejects_invalid_etag_without_mutation(etag):
    send = AsyncMock(return_value=resource(etag=etag))
    with pytest.raises(RuntimeError, match="ETag") as error:
        await sandboxes.delete(clients(send), Sandbox.model_validate(resource()))
    assert_redacted(error.value)
    send.assert_awaited_once()


async def test_delete_poll_status_does_not_echo_provider_data():
    send = AsyncMock(
        side_effect=[resource(), resource(status="deleting"), resource(status=SECRET)]
    )
    with pytest.raises(RuntimeError, match="failed to delete") as error:
        await sandboxes.delete(clients(send), Sandbox.model_validate(resource()))
    assert_redacted(error.value)
    assert [call.args[0] for call in send.await_args_list] == ["GET", "DELETE", "GET"]
