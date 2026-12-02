import asyncio
import logging
import traceback
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from harbor.environments.sbx.cloud.http import (
    ApiError,
    Diagnostics,
    EndpointClient,
    Sandbox,
    failure_fields,
    management_retry_stop,
    resource_path,
    transient_read,
)
from harbor.environments.sbx.errors import InfrastructureTimeout, operation_timeout


async def invoke(client, streaming, **kwargs):
    if streaming:
        async with client.stream("GET", "/v1/processes", **kwargs) as response:
            return await response.aread()
    return await client.request("GET", "/v1/processes", **kwargs)


@pytest.mark.parametrize(
    "base",
    [
        "https://",
        "http://example.test",
        "https://example.test:0",
        "https://example.test/prefix?",
        "https://example.test/prefix#",
        "https://example.test/prefix//nested",
    ],
)
async def test_invalid_base_rejected_before_transport(base):
    def respond(_):
        pytest.fail("Unexpected dispatch")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        with pytest.raises(ValueError, match="base URL"):
            EndpointClient(http, base)


@pytest.mark.parametrize(
    "name",
    [
        "sandboxes/",
        "sandboxes/two words",
        "sandboxes/label?",
        "sandboxes/\x00",
        "processes/test",
    ],
)
def test_resource_paths_require_one_valid_identifier(name):
    with pytest.raises(ValueError, match="resource name"):
        resource_path(name, "sandboxes")
    assert (
        resource_path("sandboxes/sbx_test-1", "sandboxes") == "/v1/sandboxes/sbx_test-1"
    )


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "example.test"},
        {"Authorization": "Bearer example"},
        {"Cookie": "example=1"},
    ],
)
async def test_transport_rejects_origin_bound_header_overrides(streaming, headers):
    def respond(_):
        pytest.fail("Unexpected dispatch")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        endpoint = EndpointClient(http, "https://example.test/prefix")
        with pytest.raises(ValueError, match="Invalid Sandboxes API request"):
            await invoke(endpoint, streaming, headers=headers)


@pytest.mark.parametrize("streaming", [False, True])
async def test_transport_preserves_prefix_headers_and_preparation(streaming):
    requests = []

    async def prepare(request):
        request.headers["Authorization"] = "Bearer synthetic"

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        endpoint = EndpointClient(
            http, "https://example.test/prefix/", prepare_request=prepare
        )
        await invoke(endpoint, streaming, headers={"If-Match": "version"})
    assert len(requests) == 1
    assert requests[0].url.path == "/prefix/v1/processes"
    assert requests[0].headers["Authorization"] == "Bearer synthetic"
    assert requests[0].headers["If-Match"] == "version"


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("timeout", [-1, float("nan"), float("inf"), 2**31])
async def test_invalid_timeouts_do_not_dispatch(streaming, timeout):
    def respond(_):
        pytest.fail("Unexpected dispatch")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        endpoint = EndpointClient(http, "https://example.test")
        with pytest.raises(ValueError, match="finite and nonnegative"):
            await invoke(endpoint, streaming, timeout=timeout)


@pytest.mark.parametrize("streaming", [False, True])
async def test_redirect_and_reflected_headers_stay_redacted(streaming, caplog):
    token = "syntheticCredential"
    calls = []
    diagnostics = Diagnostics(logging.getLogger("sbx-http-test"))
    caplog.set_level(logging.DEBUG, logger="sbx-http-test")

    def respond(request):
        calls.append(request)
        return httpx.Response(
            302,
            headers={
                "Location": "https://example.test/next",
                "X-Request-ID": token,
                "X-Trace-ID": token,
            },
            json={"code": "unavailable", "message": token},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond),
        follow_redirects=True,
        headers={"Authorization": f"Bearer {token}"},
        event_hooks={"response": [diagnostics.response]},
    ) as http:
        endpoint = EndpointClient(http, "https://example.test/prefix")
        with pytest.raises(ApiError) as caught:
            await invoke(endpoint, streaming)
    assert len(calls) == 1
    assert caught.value.status == 302
    assert not transient_read(caught.value)
    assert token not in str(caught.value)
    assert token not in str(failure_fields(caught.value))
    assert token not in caplog.text


@pytest.mark.parametrize("streaming", [False, True])
async def test_transport_error_preserves_retry_type_but_not_details(streaming):
    def respond(_):
        raise httpx.ReadError("synthetic-sensitive-value")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        endpoint = EndpointClient(http, "https://example.test")
        with pytest.raises(httpx.ReadError) as caught:
            await invoke(endpoint, streaming)
    assert transient_read(caught.value)
    assert "synthetic-sensitive-value" not in "".join(
        traceback.format_exception(caught.value)
    )


@pytest.mark.parametrize("body", [b"{", b"\xff", b'{"value": NaN}', b"[1,2]"])
async def test_invalid_json_is_a_redacted_protocol_failure(body):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body))
    ) as http:
        endpoint = EndpointClient(http, "https://example.test")
        with pytest.raises(ValueError, match="malformed JSON|non-object response"):
            await endpoint.request("GET", "/v1/processes")


async def test_no_content_status_rejects_a_body():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(204, json={"value": 1}))
    ) as http:
        endpoint = EndpointClient(http, "https://example.test")
        with pytest.raises(ValueError, match="HTTP 204"):
            await endpoint.request("DELETE", "/v1/sandboxes/one")


@pytest.mark.parametrize("attempts", [0, 12, True, 1.5])
def test_management_retry_attempts_are_bounded(attempts):
    with pytest.raises(ValueError, match="attempts"):
        management_retry_stop(30, attempts)


def test_unknown_service_code_does_not_enter_diagnostics():
    error = ApiError(httpx.Response(400, json={"code": "syntheticCredential"}))
    assert "syntheticCredential" not in str(error)
    assert "syntheticCredential" not in str(failure_fields(error))
    identifier = "syntheticCredential"
    error = ApiError(httpx.Response(400, headers={"X-Request-ID": identifier}))
    assert error.request_id == identifier
    assert identifier not in str(error)


@pytest.mark.parametrize("status,reads", [(302, 0), (503, 3)])
async def test_stream_error_reads_only_bounded_diagnostics(status, reads):
    class Body(httpx.AsyncByteStream):
        count = 0
        closed = False

        async def __aiter__(self):
            for _ in range(4):
                self.count += 1
                yield b"x" * 32768

        async def aclose(self):
            self.closed = True

    body = Body()
    response = httpx.Response(status, stream=body)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response)
    ) as http:
        endpoint = EndpointClient(http, "https://example.test")
        with pytest.raises(ApiError) as caught:
            await invoke(endpoint, True)
    assert caught.value.response is response
    assert caught.value.status == status
    assert body.count == reads
    assert body.closed


async def test_excessive_retry_after_preserves_original_error(monkeypatch):
    from harbor.environments.sbx.cloud import http as api
    from harbor.environments.sbx.options import CloudOptions

    error = ApiError(httpx.Response(429, headers={"Retry-After": "1e300"}))
    calls = 0

    async def attempt():
        nonlocal calls
        calls += 1
        raise error

    async def sleep(_):
        pytest.fail("Excessive Retry-After must not schedule a sleep")

    retrying = api.AsyncRetrying
    monkeypatch.setattr(api, "AsyncRetrying", lambda **kw: retrying(sleep=sleep, **kw))
    with pytest.raises(ApiError) as caught:
        await api.retry(CloudOptions(), attempt)
    assert caught.value is error
    assert calls == 1


def test_malformed_model_data_preserves_receipt_and_hides_inputs():
    body = {
        "name": "sandboxes/test",
        "uid": "test",
        "core": {
            "status": "running",
            "etag": "e",
            "endpoint": {
                "uri": "syntheticCredential",
                "sandbox": "sandboxes/test",
                "sandboxUid": "test",
                "credentialAudience": "guest",
            },
        },
    }
    assert Sandbox.model_validate(body).core.endpoint is not None
    body["effectiveFeatures"] = {"timeouts": {"expiresAt": "syntheticCredential"}}
    sandbox = Sandbox.model_validate(body)
    with pytest.raises(ValueError, match="expiry") as expiry:
        _ = sandbox.expires_at
    assert "syntheticCredential" not in str(expiry.value)
    body["core"]["endpoint"]["uri"] = {"secret": "syntheticCredential"}
    with pytest.raises(ValueError) as caught:
        Sandbox.model_validate(body)
    assert "syntheticCredential" not in str(caught.value)


@pytest.mark.parametrize("streaming", [False, True])
async def test_local_expiry_stops_dispatch_for_both_paths(streaming):
    from harbor.environments.sbx.cloud.http import EndpointCredentialExpired

    def respond(_):
        pytest.fail("Unexpected dispatch")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        endpoint = EndpointClient(
            http,
            "https://example.test",
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        with pytest.raises(EndpointCredentialExpired):
            await invoke(endpoint, streaming)


async def test_timeout_validation_does_not_swallow_cancellation_or_inner_timeout():
    with pytest.raises(ValueError, match="finite"):
        async with operation_timeout(float("inf"), "test"):
            pytest.fail("Invalid scope was entered")
    with pytest.raises(InfrastructureTimeout):
        async with operation_timeout(0, "test"):
            await asyncio.sleep(0)
    with pytest.raises(TimeoutError, match="inner"):
        async with operation_timeout(1, "test"):
            raise TimeoutError("inner")
    with pytest.raises(asyncio.CancelledError):
        async with operation_timeout(1, "test"):
            raise asyncio.CancelledError
