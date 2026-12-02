from pathlib import Path
from unittest.mock import Mock

import pytest

from harbor.constants import DEFAULT_REGISTRY_URL
from harbor.registry.client.factory import RegistryClientFactory


@pytest.fixture
def forbid_client_construction(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("Client construction or repository resolution occurred")

    monkeypatch.setattr("harbor.registry.client.git_repo.resolve_repo_source", fail)
    monkeypatch.setattr("harbor.registry.client.git_repo.GitRepoRegistryClient", fail)
    monkeypatch.setattr("harbor.registry.client.json.JsonRegistryClient", fail)
    monkeypatch.setattr(
        "harbor.registry.client.harbor.harbor.HarborRegistryClient", fail
    )


def test_registry_url_and_registry_path_without_repo_are_rejected(
    forbid_client_construction,
):
    with pytest.raises(ValueError, match="registry_url.*registry_path"):
        RegistryClientFactory.create(
            registry_url="https://example.com/registry.json",
            registry_path=Path("registry.json"),
        )


@pytest.mark.parametrize("registry_path", [None, Path("registry.json")])
def test_repo_and_registry_url_are_rejected(
    registry_path, forbid_client_construction
):
    with pytest.raises(ValueError, match="registry_url"):
        RegistryClientFactory.create(
            repo="org/repo",
            registry_url="https://example.com/registry.json",
            registry_path=registry_path,
        )


def test_repo_and_registry_path_construct_git_repo_client(monkeypatch):
    resolved_repo = object()
    client = object()
    resolve_repo_source = Mock(return_value=resolved_repo)
    git_repo_client = Mock(return_value=client)
    monkeypatch.setattr(
        "harbor.registry.client.git_repo.resolve_repo_source", resolve_repo_source
    )
    monkeypatch.setattr(
        "harbor.registry.client.git_repo.GitRepoRegistryClient", git_repo_client
    )
    registry_path = Path("registry.json")
    path = Path("tasks")

    assert (
        RegistryClientFactory.create(
            repo="org/repo", registry_path=registry_path, path=path
        )
        is client
    )
    resolve_repo_source.assert_called_once_with("org/repo")
    git_repo_client.assert_called_once_with(
        resolved_repo, path=path, registry_path=registry_path
    )


@pytest.mark.parametrize(
    ("value", "error_detail"),
    [
        ("", "empty"),
        (" \t", "empty"),
        ("has space", "whitespace or control characters"),
        ("has\nnewline", "whitespace or control characters"),
        ("has\x00null", "whitespace or control characters"),
        ("has\x7fdelete", "whitespace or control characters"),
    ],
)
def test_invalid_registry_urls_are_rejected_before_client_construction(
    value, error_detail, forbid_client_construction
):
    with pytest.raises(ValueError, match="Registry URL") as exc_info:
        RegistryClientFactory.create(registry_url=value)

    assert error_detail in str(exc_info.value)


@pytest.mark.parametrize(
    ("value", "error_detail"),
    [
        ("", "empty"),
        (" \t", "empty"),
        ("has space", "whitespace or control characters"),
        ("has\nnewline", "whitespace or control characters"),
        ("has\x00null", "whitespace or control characters"),
        ("has\x7fdelete", "whitespace or control characters"),
    ],
)
def test_invalid_repos_are_rejected_before_repository_resolution(
    value, error_detail, forbid_client_construction
):
    with pytest.raises(ValueError, match="Repository") as exc_info:
        RegistryClientFactory.create(repo=value)

    assert error_detail in str(exc_info.value)


@pytest.mark.parametrize("registry_url", [None, DEFAULT_REGISTRY_URL])
def test_default_registry_selection_uses_harbor_client(monkeypatch, registry_url):
    client = object()
    harbor_client = Mock(return_value=client)
    json_client = Mock()
    monkeypatch.setattr(
        "harbor.registry.client.harbor.harbor.HarborRegistryClient", harbor_client
    )
    monkeypatch.setattr("harbor.registry.client.json.JsonRegistryClient", json_client)

    assert RegistryClientFactory.create(registry_url=registry_url) is client
    harbor_client.assert_called_once_with()
    json_client.assert_not_called()
