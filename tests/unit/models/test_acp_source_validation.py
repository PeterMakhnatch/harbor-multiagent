import pytest
from pydantic import ValidationError

from harbor.models.agent.acp_source import AcpAgentSource, AcpSourceManifest


def _source(**overrides) -> AcpAgentSource:
    return AcpAgentSource.model_validate(
        {"repo_url": "https://example.com/agent.git", "ref": "main", **overrides}
    )


def _manifest(*, version: str = "1.0.0", **runtime) -> AcpSourceManifest:
    return AcpSourceManifest.model_validate(
        {
            "schema_version": 1,
            "id": "example-agent",
            "version": version,
            "protocol": "acp",
            "runtime": {
                "kind": "python-uv",
                "python": "3.12",
                "entrypoint": ["python", "-m", "example_agent"],
                **runtime,
            },
        }
    )


@pytest.mark.parametrize(
    "url",
    [
        "https:///agent.git",
        "ssh:///agent.git",
        "https://:443/agent.git",
        "https://example.com:/agent.git",
        "https://example.com:not-a-port/agent.git",
        "ssh://example.com:65536/agent.git",
        "ssh://example.com:0/agent.git",
        "https://[::1/agent.git",
        "https://[::1]example.com/agent.git",
        "https://example..com/agent.git",
        "https://example%2ecom/agent.git",
        "https://example.com\\agent.git",
        "https://example.com/agent name.git",
        "https://example.com/agent\n.git",
        "https://example.com/agent\x7f.git",
        "ssh://example.com/agent%0A.git",
    ],
)
def test_source_rejects_invalid_url_authority_or_characters(url: str) -> None:
    with pytest.raises(ValidationError, match="repo_url"):
        _source(repo_url=url)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com:8443/team/agent.git",
        "ssh://git-server.example.com:2222/project/agent.git",
        "https://[2001:db8::1]/team/agent.git",
        "ssh://[::1]:22/agent.git",
        "ssh://[fe80::1%25en0]:22/agent.git",
        "https://münchen.example/team%20name/agent.git",
    ],
)
def test_source_preserves_valid_repo_urls(url: str) -> None:
    assert _source(repo_url=url).repo_url == url


@pytest.mark.parametrize(
    "ref",
    [
        "/main",
        "+main",
        "main/",
        "refs//heads/main",
        "refs/heads/.main",
        "refs/heads/main.lock",
        "main.",
        "main..other",
        "main~1",
        "main^",
        "main@{1}",
        "@",
        "refs/heads/*",
        "main:other",
        "main?",
        "main[other",
        "main\\other",
        "ma\x1fin",
        "ma\x7fin",
    ],
)
def test_source_rejects_invalid_git_refs(ref: str) -> None:
    with pytest.raises(ValidationError, match="ref"):
        _source(ref=ref)


@pytest.mark.parametrize(
    ("ref", "pinned"),
    [
        ("HEAD", False),
        ("release/1.2", False),
        ("refs/heads/main", False),
        ("refs/tags/v1.0.0", False),
        ("ab12cde", False),
        ("a" * 39, False),
        ("a" * 40, True),
        ("a" * 41, False),
        ("a" * 64, True),
    ],
)
def test_only_full_commit_sha_pins_source(ref: str, pinned: bool) -> None:
    source = _source(ref=ref)
    assert source.ref == ref
    assert source.is_pinned_commit is pinned


@pytest.mark.parametrize("length", [40, 64])
def test_source_uses_canonical_sha_for_pinned_commit_comparison(length: int) -> None:
    ref = "aB" * (length // 2)
    source = _source(ref=ref)
    assert source.is_pinned_commit
    assert source.ref == ref.lower()


@pytest.mark.parametrize(
    "digest", ["a" * 64 + "\n", "a" * 63 + "A", "a" * 65, b"a" * 64]
)
def test_source_rejects_non_exact_lowercase_digest(digest: str | bytes) -> None:
    with pytest.raises(ValidationError, match="manifest_sha256"):
        _source(manifest_sha256=digest)


@pytest.mark.parametrize("digest", [None, "0123456789abcdef" * 4])
def test_source_preserves_valid_digest(digest: str | None) -> None:
    assert _source(manifest_sha256=digest).manifest_sha256 == digest


@pytest.mark.parametrize(
    "path", [" ", "dir\x1ffile", "dir\x7ffile", "dir\nfile", "C:/dir/file", "C:file"]
)
def test_source_and_project_reject_invalid_paths(path: str) -> None:
    with pytest.raises(ValidationError, match="source_dir"):
        _source(source_dir=path)
    with pytest.raises(ValidationError, match="manifest_path"):
        _source(manifest_path=path)
    with pytest.raises(ValidationError, match="project"):
        _manifest(project=path)


def test_manifest_path_must_name_file() -> None:
    with pytest.raises(ValidationError, match="manifest_path"):
        _source(manifest_path=".")


@pytest.mark.parametrize("project", [".", "agents/my agent"])
def test_source_and_runtime_preserve_valid_paths(project: str) -> None:
    source = _source(source_dir=project, manifest_path="config/harbor agent.json")
    assert source.source_dir == project
    assert source.manifest_path == "config/harbor agent.json"
    assert _manifest(project=project).runtime.project == project
    assert _manifest().runtime.project == "."


@pytest.mark.parametrize(
    "command", [".", "..", "./python", "python/", "bin\\python", "-python", " "]
)
def test_runtime_rejects_invalid_command_names(command: str) -> None:
    with pytest.raises(ValidationError, match="entrypoint"):
        _manifest(entrypoint=[command])


@pytest.mark.parametrize("char", ["\x00", "\t", "\n", "\r", "\x1f", "\x7f", "\x85"])
def test_runtime_rejects_controls_in_command_or_argument(char: str) -> None:
    with pytest.raises(ValidationError, match="entrypoint"):
        _manifest(entrypoint=[f"python{char}"])
    with pytest.raises(ValidationError, match="entrypoint"):
        _manifest(entrypoint=["python", "--name", f"example{char}agent"])


def test_runtime_preserves_raw_arguments_with_spaces() -> None:
    argv = ["python", "-m", "example_agent", "--name", "Example Agent"]
    assert _manifest(entrypoint=argv).runtime.entrypoint == argv


@pytest.mark.parametrize("version", [" ", "1.0\n.0", "1.0\x00.0", "1.0\x7f.0"])
def test_manifest_rejects_blank_or_control_character_version(version: str) -> None:
    with pytest.raises(ValidationError, match="version"):
        _manifest(version=version)


def test_manifest_preserves_printable_version() -> None:
    assert _manifest(version="release candidate 1").version == "release candidate 1"
