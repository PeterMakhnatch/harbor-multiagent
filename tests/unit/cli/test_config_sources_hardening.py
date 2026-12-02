import os
import signal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from harbor.cli import config_sources
from harbor.cli.config_validation import _check_git_metadata


@pytest.mark.parametrize(
    "url",
    [
        " https://example.test/config.yaml",
        "https://example.test/config.yaml\n",
        "https://example.test/con\tfig.yaml",
        "https://example.test/con\x00fig.yaml",
        "https://example.test/con\x1ffig.yaml",
        "https://example.test/con\x7ffig.yaml",
        "https://example.test/config\u00a0file.yaml",
        "https://example.test:invalid/config.yaml",
        "https://example.test:65536/config.yaml",
        "https://example.test:-1/config.yaml",
        "https://example.test:/config.yaml",
        "https://[::1]bad:443/config.yaml",
        "https://[::1/config.yaml",
        "file:///config.yaml",
    ],
)
def test_invalid_http_urls_are_rejected(url):
    assert not config_sources.is_http_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.test/config.yml",
        "https://example.test:8443/config%20file.yaml?version=1",
        "https://[::1]:443/config.yaml",
    ],
)
def test_valid_http_urls_are_accepted(url):
    assert config_sources.is_http_url(url)
    assert config_sources.github_blob_url_to_raw_url(url) == url


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize(
    "path",
    [
        "/owner/repo/blob/main/../config.yaml",
        "/owner/repo/blob/main/./config.yaml",
        "/owner/repo/blob/main/%2e%2e/config.yaml",
        "/owner/repo/blob/main/%2e/config.yaml",
        "/owner/repo/blob/main/%252e%252e/config.yaml",
        "/owner/repo/blob/main//config.yaml",
        "/owner/repo/blob//config.yaml",
        "/owner//blob/main/config.yaml",
        "//owner/repo/blob/main/config.yaml",
        "//repo/blob/main/config.yaml",
        "/owner/repo/blob/main/config.yaml/",
    ],
)
def test_unsafe_github_blob_fails_without_fetching(monkeypatch, scheme, path):
    get = Mock(side_effect=AssertionError("unexpected HTTP request"))
    monkeypatch.setattr(requests, "get", get)
    url = f"{scheme}://github.com{path}"
    with pytest.raises(ValueError):
        config_sources.github_blob_url_to_raw_url(url)
    with pytest.raises(ValueError):
        config_sources.read_config_source(url)
    get.assert_not_called()


def test_github_blob_rewrite_preserves_valid_path():
    url = "https://github.com/owner/repo/blob/main/configs/sample%20file.yaml?plain=1"
    assert config_sources.github_blob_url_to_raw_url(url) == (
        "https://raw.githubusercontent.com/owner/repo/main/configs/sample%20file.yaml"
    )
    non_http = "ftp://github.com/owner/repo/blob/main/config.yaml"
    assert config_sources.github_blob_url_to_raw_url(non_http) == non_http


@pytest.fixture
def small_byte_limit(monkeypatch):
    monkeypatch.setattr(config_sources, "MAX_CONFIG_SOURCE_BYTES", 8)


def test_local_config_byte_limit(tmp_path, small_byte_limit):
    source = tmp_path / "config.yaml"
    source.write_bytes("éééé".encode())
    content = config_sources.read_config_source(source)
    assert content.text == "éééé"
    assert content.suffix == ".yaml"
    source.write_bytes("ééééx".encode())
    with pytest.raises(ValueError):
        config_sources.read_config_source(source)


def test_local_byte_limit_does_not_trust_reported_size(
    tmp_path, monkeypatch, small_byte_limit
):
    source = tmp_path / "config.yaml"
    source.write_bytes(b"x" * 9)
    stat_info = SimpleNamespace(st_size=0, st_mode=source.stat().st_mode)
    monkeypatch.setattr(os, "fstat", lambda fd: stat_info)
    with pytest.raises(ValueError):
        config_sources.read_config_source(source)


def test_local_config_default_byte_limit(tmp_path):
    source = tmp_path / "config.json"
    with source.open("wb") as file:
        file.truncate(16 * 1024 * 1024 + 1)
    with pytest.raises(ValueError):
        config_sources.read_config_source(source)


@pytest.mark.parametrize("data", [b"\xff\xfe", b"text\x00with NUL"])
def test_local_binary_config_is_rejected(tmp_path, data):
    source = tmp_path / "binary.yaml"
    source.write_bytes(data)
    with pytest.raises(ValueError) as error:
        config_sources.read_config_source(source)
    assert str(source) in str(error.value)


def test_local_directory_is_rejected(tmp_path):
    source = tmp_path / "directory.yaml"
    source.mkdir()
    with pytest.raises(ValueError):
        config_sources.read_config_source(source)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires a named pipe")
def test_local_fifo_is_rejected_without_waiting(tmp_path):
    source = tmp_path / "pipe.yaml"
    os.mkfifo(source)

    def fail_on_blocking_read(signum, frame):
        raise AssertionError("config reader blocked on FIFO")

    previous_handler = signal.signal(signal.SIGALRM, fail_on_blocking_read)
    previous_timer = signal.setitimer(signal.ITIMER_REAL, 2)
    try:
        with pytest.raises(ValueError):
            config_sources.read_config_source(source)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        signal.setitimer(signal.ITIMER_REAL, *previous_timer)


REMOTE_URL = "https://example.test/config.yaml"


def _mock_streaming_response(monkeypatch, chunks, *, url=REMOTE_URL, status=200):
    response = requests.Response()
    response.url = url
    response.status_code = status
    response.encoding = "utf-8"
    response.raw = Mock()
    response.raw.stream.return_value = iter(chunks)
    response.close = Mock(wraps=response.close)

    def fake_get(url, *, timeout, stream, **kwargs):
        assert url == REMOTE_URL
        assert timeout == config_sources.CONFIG_FETCH_TIMEOUT_SEC
        assert stream is True
        return response

    monkeypatch.setattr(requests, "get", fake_get)
    return response


def test_streamed_config_at_byte_limit(monkeypatch, small_byte_limit):
    encoded = "éééé".encode()
    response = _mock_streaming_response(monkeypatch, [encoded[:3], encoded[3:]])
    content = config_sources.read_config_source(REMOTE_URL)
    assert content.text == "éééé"
    assert content.suffix == ".yaml"
    response.raw.stream.assert_called_once()
    response.close.assert_called_once()


def test_streamed_config_over_byte_limit_stops_reading(monkeypatch, small_byte_limit):
    def chunks():
        yield "éééé".encode()
        yield b"x"
        raise AssertionError("read continued past the configured byte limit")

    response = _mock_streaming_response(monkeypatch, chunks())
    with pytest.raises(ValueError):
        config_sources.read_config_source(REMOTE_URL)
    response.close.assert_called_once()


def test_streamed_config_bad_final_scheme_is_closed(monkeypatch):
    response = _mock_streaming_response(
        monkeypatch, [b"key: value"], url="file:///config.yaml"
    )
    with pytest.raises(ValueError):
        config_sources.read_config_source(REMOTE_URL)
    response.raw.stream.assert_not_called()
    response.close.assert_called_once()


def test_streamed_config_http_error_is_closed(monkeypatch):
    response = _mock_streaming_response(monkeypatch, [b"not found"], status=404)
    with pytest.raises(ValueError):
        config_sources.read_config_source(REMOTE_URL)
    response.raw.stream.assert_not_called()
    response.close.assert_called_once()


def test_streamed_config_read_error_is_closed(monkeypatch):
    def chunks():
        yield b"key: "
        raise requests.ConnectionError("synthetic read failure")

    response = _mock_streaming_response(monkeypatch, chunks())
    with pytest.raises(ValueError):
        config_sources.read_config_source(REMOTE_URL)
    response.close.assert_called_once()


def test_redirect_body_is_not_buffered(monkeypatch, small_byte_limit):
    destination = "https://example.test/other.yaml"
    requests_seen = []
    redirect = requests.Response()
    redirect.status_code = 302
    redirect.headers["Location"] = destination
    redirect.raw = SimpleNamespace(
        stream=Mock(side_effect=AssertionError("redirect body must not be read")),
        read=Mock(side_effect=AssertionError("redirect body must not be read")),
        close=Mock(),
        release_conn=Mock(),
    )
    final = requests.Response()
    final.status_code = 200
    final.encoding = "utf-8"
    final.raw = SimpleNamespace(
        stream=Mock(return_value=iter(["éééé".encode()])),
        close=Mock(),
        release_conn=Mock(),
    )
    final.close = Mock(wraps=final.close)

    def fake_send(self, request, **kwargs):
        assert kwargs["stream"] is True
        requests_seen.append(request.url)
        assert request.url in {REMOTE_URL, destination}
        response = redirect if request.url == REMOTE_URL else final
        response.url = request.url
        response.request = request
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", fake_send)
    content = config_sources.read_config_source(REMOTE_URL)
    assert content.text == "éééé"
    assert requests_seen == [REMOTE_URL, destination]
    redirect.raw.stream.assert_not_called()
    redirect.raw.read.assert_not_called()
    redirect.raw.close.assert_called_once()
    final.raw.stream.assert_called_once()
    final.close.assert_called_once()


def _mock_text_response(monkeypatch, text, *, error=None):
    response = SimpleNamespace(text=text, raise_for_status=Mock(side_effect=error))
    calls = []

    def fake_get(url, *, timeout):
        calls.append((url, timeout))
        return response

    monkeypatch.setattr(requests, "get", fake_get)
    return response, calls


def test_text_only_config_at_byte_limit(monkeypatch, small_byte_limit):
    response, calls = _mock_text_response(monkeypatch, "éééé")
    content = config_sources.read_config_source(REMOTE_URL)
    assert content.text == "éééé"
    assert content.suffix == ".yaml"
    response.raise_for_status.assert_called_once()
    assert calls == [(REMOTE_URL, config_sources.CONFIG_FETCH_TIMEOUT_SEC)]


def test_text_only_config_over_byte_limit(monkeypatch, small_byte_limit):
    _mock_text_response(monkeypatch, "ééééx")
    with pytest.raises(ValueError):
        config_sources.read_config_source(REMOTE_URL)


def test_text_only_config_http_error(monkeypatch):
    _mock_text_response(
        monkeypatch, "key: value", error=requests.HTTPError("bad status")
    )
    with pytest.raises(ValueError):
        config_sources.read_config_source(REMOTE_URL)


def test_text_response_bad_final_scheme_is_closed(monkeypatch):
    response, _ = _mock_text_response(monkeypatch, "key: value")
    response.url = "ftp://example.test/config.yaml"
    response.close = Mock()
    with pytest.raises(ValueError):
        config_sources.read_config_source(REMOTE_URL)
    response.close.assert_called_once()


@pytest.mark.parametrize(
    ("suffix", "parser"),
    [
        (".json", "harbor.cli.config_sources.json.loads"),
        (".yaml", "harbor.cli.config_sources.yaml.safe_load"),
    ],
)
def test_parser_recursion_error_contains_source(tmp_path, monkeypatch, suffix, parser):
    source = tmp_path / f"config{suffix}"
    source.write_text("{}")
    monkeypatch.setattr(
        parser, Mock(side_effect=RecursionError("synthetic parser depth"))
    )
    with pytest.raises(ValueError) as error:
        config_sources.load_config_sources([source])
    assert str(source) in str(error.value)
    assert isinstance(error.value.__cause__, RecursionError)


def _nested_config(depth, leaf):
    for _ in range(depth):
        leaf = {"child": leaf}
    return leaf


def test_overlapping_merge_at_depth_limit():
    base = _nested_config(64, {"base": 1, "replace": "old"})
    override = _nested_config(64, {"override": 2, "replace": "new"})
    assert config_sources.merge_config(base, override) == _nested_config(
        64, {"base": 1, "override": 2, "replace": "new"}
    )


def test_overlapping_merge_beyond_depth_limit():
    base = _nested_config(65, {"base": 1})
    override = _nested_config(65, {"override": 2})
    with pytest.raises(ValueError):
        config_sources.merge_config(base, override)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "ref"),
    [
        ("ext::inert-placeholder", None),
        ("https://example.test/repo\x00.git", "main"),
        ("https://example.test/repo\n.git", "main"),
        ("https://example.test/repo.git", "ma\tin"),
        ("https://example.test/repo.git", "main\x7f"),
    ],
)
async def test_invalid_git_metadata_is_rejected_before_subprocess(
    monkeypatch, url, ref
):
    git = Mock(side_effect=AssertionError("unexpected Git subprocess"))
    monkeypatch.setattr("harbor.cli.config_validation.subprocess.run", git)
    with pytest.raises(ValueError):
        await _check_git_metadata(url, ref)
    git.assert_not_called()


@pytest.mark.asyncio
async def test_normal_git_metadata_uses_restricted_configuration(monkeypatch):
    url = "https://github.com/owner/repo.git"
    git = Mock(
        return_value=SimpleNamespace(returncode=0, stdout="abc\trefs/heads/main\n")
    )
    monkeypatch.setattr("harbor.cli.config_validation.subprocess.run", git)
    skipped = await _check_git_metadata(url, "main")
    assert skipped
    git.assert_called_once()
    argv = git.call_args.args[0]
    assert argv[0] == "git"
    assert argv[-5:] == ["ls-remote", "--exit-code", "--", url, "main"]
    assert argv[1:-5] == [
        "-c",
        "protocol.ext.allow=never",
        "-c",
        "core.hooksPath=/dev/null",
    ]
