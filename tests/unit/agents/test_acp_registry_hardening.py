import io
import json
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

import pytest

from harbor.agents.installed import acp_registry

_API_URL = "https://api.github.com/repos/agentclientprotocol/registry/commits"
_RAW_BASE = "https://raw.githubusercontent.com/agentclientprotocol/registry"
_RAW_URL = f"{_RAW_BASE}/main/opencode/agent.json"


def test_registry_authentication_is_only_sent_to_api(monkeypatch):
    requests = []
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")

    class Opener:
        def open(self, request, timeout):
            requests.append(request)
            return io.BytesIO(b"{}")

    monkeypatch.setattr(acp_registry, "build_opener", lambda *args: Opener())
    acp_registry._fetch_json(_API_URL)
    acp_registry._fetch_json(_RAW_URL)
    assert requests[0].get_header("Authorization") == "Bearer test-token"
    assert requests[1].get_header("Authorization") is None


def test_invalid_api_token_is_not_echoed(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "sensitive\nvalue")
    with pytest.raises(ValueError) as exc:
        acp_registry._fetch_json(_API_URL)
    assert str(exc.value) == "Invalid GitHub API token"


@pytest.mark.parametrize(
    "url",
    [
        "http://api.github.com/",
        "https://example.org/",
        "https://guest@api.github.com/",
        "https://api.github.com:8443/",
        "https://api.github.com/#section",
    ],
)
def test_registry_rejects_unexpected_url_before_open(monkeypatch, url):
    def unexpected_open(*args):
        pytest.fail("Invalid registry URL reached the network opener")

    monkeypatch.setattr(acp_registry, "build_opener", unexpected_open)
    with pytest.raises(ValueError, match="registry URL"):
        acp_registry._fetch_json(url)


@pytest.mark.parametrize("destination", [_API_URL, _RAW_URL, "https://example.org/"])
def test_registry_does_not_follow_redirects(destination):
    handler = acp_registry._RegistryRedirectHandler()
    with pytest.raises(ValueError, match="redirect"):
        handler.redirect_request(Request(_API_URL), None, 302, "Found", {}, destination)


def test_registry_rejects_oversized_response(monkeypatch):
    monkeypatch.setattr(acp_registry, "_MAX_FETCH_BYTES", 16)

    class Opener:
        def open(self, request, timeout):
            return io.BytesIO(b'"' + b"a" * 32 + b'"')

    monkeypatch.setattr(acp_registry, "build_opener", lambda *args: Opener())
    with pytest.raises(ValueError, match="size limit"):
        acp_registry._fetch_json(_RAW_URL)


@pytest.mark.parametrize("spec", ["bad id", "agent/name", "agent@", "agent@two words"])
def test_invalid_registry_spec_does_not_fetch(monkeypatch, tmp_path, spec):
    def unexpected_fetch(url):
        pytest.fail("Invalid registry spec reached fetch")

    monkeypatch.setattr(acp_registry, "_fetch_json", unexpected_fetch)
    with pytest.raises(ValueError):
        acp_registry.resolve_registry_entry_payload_sync(
            spec, registry_cache_dir=tmp_path
        )


@pytest.mark.parametrize(
    "ref", ["", "release//current", "release branch", "release.lock"]
)
def test_invalid_registry_ref_does_not_fetch(monkeypatch, tmp_path, ref):
    def unexpected_fetch(url):
        pytest.fail("Invalid git ref reached fetch")

    monkeypatch.setattr(acp_registry, "_fetch_json", unexpected_fetch)
    with pytest.raises(ValueError, match="git ref"):
        acp_registry.resolve_registry_entry_payload_sync(
            "opencode", registry_ref=ref, registry_cache_dir=tmp_path
        )


@pytest.mark.parametrize("ref", ["release/stable", "refs/tags/v1.2.0", "a" * 40])
def test_valid_ref_resolves_and_caches_manifest(monkeypatch, tmp_path, ref):
    manifest = {"id": "opencode", "version": "1.2.0-beta+build"}

    def fetch(url):
        assert url == f"{_RAW_BASE}/{ref}/opencode/agent.json"
        return manifest

    monkeypatch.setattr(acp_registry, "_fetch_json", fetch)
    result = acp_registry.resolve_registry_entry_payload_sync(
        "acp:opencode@1.2.0-beta+build", registry_ref=ref, registry_cache_dir=tmp_path
    )
    assert result == manifest
    assert json.loads((tmp_path / ref / "opencode/agent.json").read_text()) == manifest


@pytest.mark.parametrize(
    "payload",
    [
        {"id": "other-agent", "version": "1.2.0"},
        {"id": "opencode", "version": ""},
        {"id": "opencode", "version": "release/1.2.0"},
    ],
)
def test_invalid_manifest_is_not_cached(monkeypatch, tmp_path, payload):
    monkeypatch.setattr(acp_registry, "_fetch_json", lambda url: payload)
    with pytest.raises(ValueError):
        acp_registry.resolve_registry_entry_payload_sync(
            "opencode", registry_cache_dir=tmp_path
        )
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("page_size", [1, 100])
def test_historical_lookup_uses_selected_ref(monkeypatch, tmp_path, page_size):
    monkeypatch.setattr(acp_registry, "_MAX_HISTORY_PAGES", 1)
    ref = "release/stable"
    commit_sha = "c" * 40
    manifest = {"id": "opencode", "version": "1.2.0"}
    pages = []

    def fetch(url):
        if url == f"{_RAW_BASE}/{ref}/opencode/agent.json":
            return {"id": "opencode", "version": "1.3.0"}
        if url == f"{_RAW_BASE}/{commit_sha}/opencode/agent.json":
            return manifest
        endpoint = urlsplit(url)
        assert endpoint.netloc == "api.github.com"
        query = parse_qs(endpoint.query)
        assert query["sha"] == [ref]
        assert query["path"] == ["opencode/agent.json"]
        pages.append(int(query["page"][0]))
        return [{"sha": commit_sha}] * page_size

    monkeypatch.setattr(acp_registry, "_fetch_json", fetch)
    result = acp_registry.resolve_registry_entry_payload_sync(
        "opencode@1.2.0", registry_ref=ref, registry_cache_dir=tmp_path
    )
    assert result == manifest
    assert pages == [1]
    path = tmp_path / "versions/opencode/1.2.0/agent.json"
    assert json.loads(path.read_text()) == manifest


def test_registry_history_rejects_invalid_sha(monkeypatch):
    monkeypatch.setattr(
        acp_registry, "_fetch_json", lambda url: [{"sha": "not-a-commit"}]
    )
    with pytest.raises(ValueError, match="commit SHA"):
        next(acp_registry._iter_registry_entry_commit_shas("opencode", "main"))


def test_registry_history_is_bounded(monkeypatch):
    monkeypatch.setattr(acp_registry, "_MAX_HISTORY_PAGES", 2)
    pages = []

    def fetch(url):
        pages.append(parse_qs(urlsplit(url).query)["page"])
        return [{"sha": "a" * 40}] * 100

    monkeypatch.setattr(acp_registry, "_fetch_json", fetch)
    with pytest.raises(ValueError, match="page limit"):
        list(acp_registry._iter_registry_entry_commit_shas("opencode", "main"))
    assert pages == [["1"], ["2"]]


def test_registry_history_stops_after_short_page(monkeypatch):
    pages = []
    sha = "a" * 40

    def fetch(url):
        pages.append(parse_qs(urlsplit(url).query)["page"])
        return [{"sha": sha}]

    monkeypatch.setattr(acp_registry, "_fetch_json", fetch)
    assert list(acp_registry._iter_registry_entry_commit_shas("opencode", "main")) == [
        sha
    ]
    assert pages == [["1"]]


def test_registry_does_not_write_through_cache_alias(monkeypatch, tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    alternate = tmp_path / "alternate"
    alternate.mkdir()
    (cache / "main").symlink_to(alternate, target_is_directory=True)
    manifest = {"id": "opencode", "version": "1.2.0"}
    monkeypatch.setattr(acp_registry, "_fetch_json", lambda url: manifest)

    with pytest.raises(ValueError, match="cache path"):
        acp_registry.resolve_registry_entry_payload_sync(
            "opencode", registry_cache_dir=cache
        )
    assert not list(alternate.iterdir())
