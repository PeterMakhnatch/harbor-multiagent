"""Remote-source validation and upstream ownership regressions."""

import asyncio
import gzip
from contextlib import AsyncExitStack

import httpx
import pytest

from harbor.client import APIError
from harbor.viewer.sources import remote
from harbor.viewer.sources.remote import HarborApiSource


@pytest.fixture
async def source_factory():
    sources = []

    def make(handler, *, url="https://upstream", api_key="private-key"):
        source = HarborApiSource(
            url, api_key=api_key, transport=httpx.MockTransport(handler)
        )
        sources.append(source)
        return source

    yield make
    for source in sources:
        await source.close()


def no_upstream(request):
    pytest.fail("Invalid parameters must not reach the upstream server")


def assert_bad_request(error):
    assert error.status_code == 400
    assert error.code == "BadRequest"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "ftp://upstream",
        "https://",
        "https://user:private-key@upstream",
        "https://upstream?token=private-key",
        "https://upstream\r",
        "https://upstream\n",
        "https://upstream\x00",
        "https://upstream\x1f",
        "https://upstream\x7f",
    ],
)
async def test_invalid_remote_url_is_redacted(source_factory, url):
    with pytest.raises(APIError) as exc:
        source_factory(no_upstream, url=url)
    assert_bad_request(exc.value)
    assert "private-key" not in str(exc.value)
    assert "private-key" not in repr(exc.value.details)


@pytest.mark.parametrize(
    "api_key",
    [
        "   ",
        " private-key",
        "private-key ",
        "private-key\r",
        "private-key\n",
        "private-key\x00",
        "private-key\t",
        "private-key\x7f",
        "private-key-\u00e9",
    ],
)
async def test_invalid_remote_key_is_redacted(source_factory, api_key):
    with pytest.raises(APIError) as exc:
        source_factory(no_upstream, api_key=api_key)
    assert_bad_request(exc.value)
    assert "private-key" not in str(exc.value)
    assert "private-key" not in repr(exc.value.details)


@pytest.mark.parametrize("scheme", ["http", "https"])
async def test_remote_url_supports_http_and_https(source_factory, scheme):
    def upstream(request):
        assert str(request.url) == f"{scheme}://upstream/prefix/jobs"
        assert request.headers["authorization"] == "Bearer private-key"
        return httpx.Response(200, json={"items": [], "total": 0})

    source = source_factory(upstream, url=f"{scheme}://upstream/prefix")
    assert (await source.read("jobs", {}))["items"] == []


@pytest.mark.parametrize("operation", ["job", "rollout"])
@pytest.mark.parametrize(
    "parameters", [{}, {"id": None}, {"id": ""}, {"id": "invalid"}, {"id": 123}]
)
async def test_read_rejects_invalid_resource_id(source_factory, operation, parameters):
    source = source_factory(no_upstream)
    with pytest.raises(APIError) as exc:
        await source.read(operation, parameters)
    assert_bad_request(exc.value)


@pytest.mark.parametrize(
    "operation,parameters",
    [
        ("jobs", None),
        ("jobs", []),
        ("jobs", {"page_size": -1}),
        ("rollouts", {"sort": "unknown"}),
        ("job_filters", {}),
        ("rollout_filters", {"field": "unknown"}),
        ("query", {}),
        ("query", {"statements": []}),
        ("schema", {"unexpected": True}),
    ],
)
async def test_read_rejects_invalid_parameters(source_factory, operation, parameters):
    source = source_factory(no_upstream)
    with pytest.raises(APIError) as exc:
        await source.read(operation, parameters)
    assert_bad_request(exc.value)


@pytest.mark.parametrize("method", ["POST", "DELETE", "get", "", "HEAD\n"])
async def test_download_rejects_invalid_method(source_factory, method):
    source = source_factory(no_upstream)
    with pytest.raises(APIError) as exc:
        await source.download("s3://bucket/file", method=method, headers={})
    assert_bad_request(exc.value)


@pytest.mark.parametrize(
    "header", ["Range", "If-Range", "If-None-Match", "If-Modified-Since"]
)
@pytest.mark.parametrize("invalid", ["\r", "\n", "\x00"])
async def test_download_rejects_invalid_forwarded_header(
    source_factory, header, invalid
):
    source = source_factory(no_upstream)
    with pytest.raises(APIError) as exc:
        await source.download(
            "s3://bucket/file", method="GET", headers={header: f"value{invalid}"}
        )
    assert_bad_request(exc.value)


@pytest.mark.parametrize("name", ["Range\r", "If-Range\n", "Bad\x00Name"])
async def test_download_rejects_invalid_header_name(source_factory, name):
    source = source_factory(no_upstream)
    with pytest.raises(APIError) as exc:
        await source.download("s3://bucket/file", method="GET", headers={name: "x"})
    assert_bad_request(exc.value)


async def test_download_filters_headers_and_retains_stream_ownership(source_factory):
    response = httpx.Response(
        206,
        stream=httpx.ByteStream(b"abc"),
        headers={
            "Content-Type": "application/octet-stream",
            "Content-Range": "bytes 0-2/6",
            "Cache-Control": "invalid\r",
            "Last-Modified": "invalid\n",
            "ETag": "invalid\x00",
            "Set-Cookie": "private=value",
            "X-Unknown": "ignored",
        },
    )

    def upstream(request):
        assert request.method == "GET"
        assert request.headers["range"] == "bytes=0-2"
        assert "x-unknown" not in request.headers
        assert "cookie" not in request.headers
        return response

    source = source_factory(upstream)
    download = await source.download(
        "s3://bucket/file",
        method="GET",
        headers={"Range": "bytes=0-2", "X-Unknown": "ignored", "Cookie": "ignored"},
    )
    assert not response.is_closed
    assert download.status_code == 206
    assert download.headers["content-type"] == "application/octet-stream"
    assert download.headers["content-range"] == "bytes 0-2/6"
    for name in ["cache-control", "last-modified", "etag", "set-cookie", "x-unknown"]:
        assert name not in download.headers

    async def receive():
        pytest.fail("Unexpected ASGI receive")

    messages = []

    async def send(message):
        messages.append(message)

    await download({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
    assert b"".join(message["body"] for message in messages[1:]) == b"abc"
    assert response.is_closed


@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
@pytest.mark.parametrize("stage", ["enter", "constructor"])
async def test_download_closes_upstream_if_setup_is_interrupted(
    source_factory, monkeypatch, error_type, stage
):
    upstream = httpx.Response(200, stream=httpx.ByteStream(b"artifact"))
    source = source_factory(lambda _: upstream)

    if stage == "enter":

        class InterruptedStack(AsyncExitStack):
            async def enter_async_context(self, cm):
                response = await super().enter_async_context(cm)
                assert response is upstream and not response.is_closed
                raise error_type("Setup interrupted")

        monkeypatch.setattr(remote, "AsyncExitStack", InterruptedStack)
    else:

        def interrupted_response(response, stack):
            assert response is upstream and not response.is_closed
            raise error_type("Setup interrupted")

        monkeypatch.setattr(remote, "_DownloadResponse", interrupted_response)

    with pytest.raises(error_type):
        await source.download("s3://bucket/file", method="GET", headers={})
    assert upstream.is_closed


class TrackedStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.yielded = []
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.yielded.append(chunk)
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize("headers", [{}, {"Content-Length": "5"}])
async def test_artifact_accepts_exact_size_limit(source_factory, monkeypatch, headers):
    monkeypatch.setattr(remote, "_MAX_ARTIFACT_BYTES", 5)
    stream = TrackedStream([b"ab", b"cde"])
    response = httpx.Response(200, stream=stream, headers=headers)
    source = source_factory(lambda _: response)
    assert await source.read_artifact("s3://bucket/file") == b"abcde"
    assert stream.closed


@pytest.mark.parametrize("status", [200, 500])
async def test_artifact_rejects_large_content_length_without_reading_body(
    source_factory, monkeypatch, status
):
    monkeypatch.setattr(remote, "_MAX_ARTIFACT_BYTES", 5)
    stream = TrackedStream([b"abcdef"])
    response = httpx.Response(status, stream=stream, headers={"Content-Length": "6"})
    source = source_factory(lambda _: response)
    with pytest.raises(APIError) as exc:
        await source.read_artifact("s3://bucket/file")
    assert exc.value.status_code == 502
    assert stream.yielded == []
    assert stream.closed


@pytest.mark.parametrize("status", [200, 500])
@pytest.mark.parametrize("headers", [{}, {"Content-Length": "5"}])
async def test_artifact_stops_stream_when_size_limit_is_exceeded(
    source_factory, monkeypatch, headers, status
):
    monkeypatch.setattr(remote, "_MAX_ARTIFACT_BYTES", 5)
    stream = TrackedStream([b"abc", b"def", b"tail"])
    response = httpx.Response(status, stream=stream, headers=headers)
    source = source_factory(lambda _: response)
    with pytest.raises(APIError) as exc:
        await source.read_artifact("s3://bucket/file")
    assert exc.value.status_code == 502
    assert stream.yielded == [b"abc", b"def"]
    assert stream.closed


async def test_artifact_rejects_unrequested_compression(source_factory, monkeypatch):
    monkeypatch.setattr(remote, "_MAX_ARTIFACT_BYTES", 64)
    data = b"a" * 1024
    compressed = gzip.compress(data)
    assert len(compressed) < 64
    stream = TrackedStream([compressed])
    response = httpx.Response(
        200,
        stream=stream,
        headers={"Content-Encoding": "gzip", "Content-Length": str(len(compressed))},
    )

    def upstream(request):
        assert request.headers["accept-encoding"] == "identity"
        return response

    source = source_factory(upstream)
    with pytest.raises(APIError) as exc:
        await source.read_artifact("s3://bucket/file")
    assert exc.value.status_code == 502
    assert stream.yielded == []
    assert stream.closed


@pytest.mark.parametrize("status", [400, 404, 500, 502, 503])
@pytest.mark.parametrize("operation", ["read", "read_artifact", "download"])
async def test_upstream_error_contract_and_500_redaction(
    source_factory, status, operation
):
    payload = {
        "_tag": "UpstreamError",
        "detail": "private internal exception",
        "context": "private implementation path",
        "notes": ["private traceback"],
    }
    source = source_factory(lambda _: httpx.Response(status, json=payload))
    with pytest.raises(APIError) as exc:
        if operation == "read":
            await source.read("jobs", {})
        elif operation == "read_artifact":
            await source.read_artifact("s3://bucket/file")
        else:
            await source.download("s3://bucket/file", method="GET", headers={})
    error = exc.value
    assert error.status_code == status
    if status == 500:
        assert error.code == "InternalServerError"
        assert "private internal exception" not in error.message
        assert "private internal exception" not in str(error)
        assert error.details == {}
    else:
        assert error.code == payload["_tag"]
        assert error.message == payload["detail"]
        assert error.details == {
            "context": payload["context"],
            "notes": payload["notes"],
        }
