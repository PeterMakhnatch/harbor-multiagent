import yaml

from harbor.agents.installed import acp_registry


def test_fetch_json_uses_bounded_timeout(monkeypatch):
    captured = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, size):
            captured["size"] = size
            return b'{"ok": true}'

    class _Opener:
        def open(self, request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return _Response()

    monkeypatch.setattr(acp_registry, "build_opener", lambda *args: _Opener())

    url = "https://raw.githubusercontent.com/agentclientprotocol/registry/main/opencode/agent.json"
    assert acp_registry._fetch_json(url) == {"ok": True}
    assert captured["request"].full_url == url
    assert captured["timeout"] == 30.0
    assert captured["size"] == acp_registry._MAX_FETCH_BYTES + 1


def test_parse_registry_spec_supports_optional_version():
    assert acp_registry.parse_registry_spec("opencode") == ("opencode", None)
    assert acp_registry.parse_registry_spec("opencode@1.3.9") == (
        "opencode",
        "1.3.9",
    )
    assert acp_registry.parse_registry_spec("acp:opencode@1.3.9") == (
        "opencode",
        "1.3.9",
    )


def test_resolve_registry_entry_can_find_historical_version(tmp_path, monkeypatch):
    old_sha = "a" * 40
    new_sha = "b" * 40

    def _fake_fetch_json(url: str):
        if url.endswith("/main/opencode/agent.json"):
            return {"id": "opencode", "version": "1.3.9"}
        if "commits?path=opencode%2Fagent.json" in url and url.endswith(
            "&per_page=100&page=1"
        ):
            return [{"sha": old_sha}, {"sha": new_sha}]
        if "commits?path=opencode%2Fagent.json" in url and url.endswith(
            "&per_page=100&page=2"
        ):
            return []
        if url.endswith(f"/{old_sha}/opencode/agent.json"):
            return {"id": "opencode", "version": "1.2.0"}
        if url.endswith(f"/{new_sha}/opencode/agent.json"):
            return {"id": "opencode", "version": "1.3.8"}
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(
        "harbor.agents.installed.acp_registry._fetch_json",
        _fake_fetch_json,
    )

    payload = acp_registry.resolve_registry_entry_payload_sync(
        "opencode@1.2.0",
        registry_ref="main",
        registry_cache_dir=tmp_path,
    )

    resolved = tmp_path / "versions" / "opencode" / "1.2.0" / "agent.json"
    assert payload["version"] == "1.2.0"
    assert yaml.safe_load(resolved.read_text())["version"] == "1.2.0"
