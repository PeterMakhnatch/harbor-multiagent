"""Tests for registry.json validation using registry.py models."""

import gzip
import io
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
from pydantic import ValidationError
from urllib3.response import HTTPResponse

from harbor.models import registry as registry_models
from harbor.models.registry import DatasetSpec, Registry, RegistryTaskId

# Path to the registry.json file at the root of the repository
REGISTRY_PATH = Path(__file__).parents[3] / "registry.json"


class TestRegistryParsing:
    """Test that registry.json is parsable by the registry.py models."""

    def test_registry_json_exists(self):
        """Verify registry.json file exists."""
        assert REGISTRY_PATH.exists(), f"registry.json not found at {REGISTRY_PATH}"

    def test_registry_json_is_parsable(self):
        """Test that registry.json can be parsed by Registry.from_path."""
        registry = Registry.from_path(REGISTRY_PATH)

        assert registry is not None
        assert isinstance(registry.datasets, list)
        assert len(registry.datasets) > 0, (
            "Registry should contain at least one dataset"
        )

    def test_all_datasets_have_required_fields(self):
        """Test that all datasets have required fields."""
        registry = Registry.from_path(REGISTRY_PATH)

        for dataset in registry.datasets:
            assert isinstance(dataset, DatasetSpec)
            assert dataset.name, f"Dataset missing name: {dataset}"
            assert dataset.version, f"Dataset missing version: {dataset}"
            assert isinstance(dataset.description, str), (
                f"Dataset {dataset.name}@{dataset.version} missing description"
            )

    def test_all_tasks_are_valid(self):
        """Test that all tasks in all datasets are valid RegistryTaskId instances."""
        registry = Registry.from_path(REGISTRY_PATH)

        for dataset in registry.datasets:
            assert isinstance(dataset.tasks, list)
            for task in dataset.tasks:
                assert isinstance(task, RegistryTaskId), (
                    f"Task in {dataset.name}@{dataset.version} is not RegistryTaskId: {task}"
                )
                assert task.path, (
                    f"Task in {dataset.name}@{dataset.version} missing path"
                )


class TestNoDuplicateDatasets:
    """Test that registry.json contains no duplicate (name, version) dataset keys."""

    def test_no_duplicate_dataset_keys(self):
        """Verify no duplicate (name, version) pairs exist in registry."""
        registry = Registry.from_path(REGISTRY_PATH)

        seen_keys: dict[tuple[str, str], int] = {}
        duplicates: list[tuple[str, str]] = []

        for dataset in registry.datasets:
            key = (dataset.name, dataset.version)
            if key in seen_keys:
                duplicates.append(key)
            seen_keys[key] = seen_keys.get(key, 0) + 1

        if duplicates:
            duplicate_info = [
                f"{name}@{version} (appears {seen_keys[(name, version)]} times)"
                for name, version in set(duplicates)
            ]
            pytest.fail(
                "Found duplicate dataset keys in registry.json:\n"
                + "\n".join(f"  - {info}" for info in duplicate_info)
            )


class TestNoDuplicateTasks:
    """Test that each dataset has unique task keys."""

    def test_no_duplicate_task_keys_within_dataset(self):
        """Verify no dataset contains the same task key more than once."""
        registry = Registry.from_path(REGISTRY_PATH)

        duplicate_info: list[str] = []
        for dataset in registry.datasets:
            seen_keys: dict[tuple[str, str | None, str | None, Path], int] = {}
            for task in dataset.tasks:
                key = (task.name, task.git_url, task.git_commit_id, task.path)
                seen_keys[key] = seen_keys.get(key, 0) + 1

            duplicates = [key for key, count in seen_keys.items() if count > 1]
            for task_name, git_url, git_commit_id, path in duplicates:
                duplicate_info.append(
                    f"{dataset.name}@{dataset.version}: "
                    f"{task_name} ({git_url}, {git_commit_id}, {path})"
                )

        if duplicate_info:
            pytest.fail(
                "Found duplicate task keys in registry.json:\n"
                + "\n".join(f"  - {item}" for item in duplicate_info)
            )


class TestTasksHaveGitInfo:
    """Test that all tasks have git_url and git_commit_id specified."""

    def test_all_tasks_have_git_url(self):
        """Verify all tasks have git_url specified."""
        registry = Registry.from_path(REGISTRY_PATH)

        missing_git_url: list[str] = []

        for dataset in registry.datasets:
            for task in dataset.tasks:
                if task.git_url is None:
                    task_name = task.name or str(task.path)
                    missing_git_url.append(
                        f"{dataset.name}@{dataset.version}: {task_name}"
                    )

        if missing_git_url:
            pytest.fail(
                f"Found {len(missing_git_url)} task(s) without git_url:\n"
                + "\n".join(f"  - {item}" for item in missing_git_url[:20])
                + (
                    f"\n  ... and {len(missing_git_url) - 20} more"
                    if len(missing_git_url) > 20
                    else ""
                )
            )

    def test_all_tasks_have_git_commit_id(self):
        """Verify all tasks have git_commit_id specified.

        Tasks should have an explicit git_commit_id. If a commit is not pinned,
        use 'HEAD' to indicate the latest commit.
        """
        registry = Registry.from_path(REGISTRY_PATH)

        missing_git_commit_id: list[str] = []

        for dataset in registry.datasets:
            for task in dataset.tasks:
                if task.git_commit_id is None:
                    task_name = task.name or str(task.path)
                    missing_git_commit_id.append(
                        f"{dataset.name}@{dataset.version}: {task_name} "
                        f"(suggest using 'HEAD' if commit is not pinned)"
                    )

        if missing_git_commit_id:
            pytest.fail(
                f"Found {len(missing_git_commit_id)} task(s) without git_commit_id:\n"
                + "\n".join(f"  - {item}" for item in missing_git_commit_id[:20])
                + (
                    f"\n  ... and {len(missing_git_commit_id) - 20} more"
                    if len(missing_git_commit_id) > 20
                    else ""
                )
            )


VALID_REGISTRY = b'[{"name":"example","version":"1","description":"","tasks":[]}]'
REGISTRY_URL = "https://example.com/registry.json"


def _mock_registry_response(monkeypatch, payload, *, compressed=False):
    raw = HTTPResponse(
        body=io.BytesIO(gzip.compress(payload) if compressed else payload),
        headers={"Content-Encoding": "gzip"} if compressed else {},
        preload_content=False,
    )
    response = Mock(raw=raw)
    get = Mock(return_value=response)
    monkeypatch.setattr(requests, "get", get)
    return response, get


@pytest.mark.parametrize(
    ("url", "path"),
    [(None, None), (REGISTRY_URL, Path("registry.json"))],
)
def test_registry_requires_exactly_one_source(url, path):
    with pytest.raises(ValidationError):
        Registry(url=url, path=path, datasets=[])


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/registry.json",
        "ftp://example.com/registry.json",
        "https:///registry",
    ],
)
def test_from_url_rejects_invalid_source(monkeypatch, url):
    _, get = _mock_registry_response(monkeypatch, b"[]")

    with pytest.raises(ValueError, match="HTTP"):
        Registry.from_url(url)

    get.assert_not_called()


def test_from_url_limits_decoded_bytes_and_closes(monkeypatch):
    limit = 64 * 1024 + 3
    monkeypatch.setattr(registry_models, "_MAX_REGISTRY_BYTES", limit)
    response, get = _mock_registry_response(monkeypatch, b" " * (limit + 20))

    with pytest.raises(ValueError, match="maximum size"):
        Registry.from_url(REGISTRY_URL)

    get.assert_called_once_with(REGISTRY_URL, timeout=60, stream=True)
    response.raise_for_status.assert_called_once_with()
    assert response.raw.tell() == limit + 1
    response.close.assert_called_once_with()


@pytest.mark.parametrize("failure", ["status", "read"])
def test_from_url_closes_after_http_errors(monkeypatch, failure):
    response, _ = _mock_registry_response(monkeypatch, b"[]")
    if failure == "status":
        response.raise_for_status.side_effect = requests.HTTPError("status")
    else:
        monkeypatch.setattr(
            response.raw, "read", Mock(side_effect=requests.ConnectionError("read"))
        )

    with pytest.raises(requests.RequestException, match=failure):
        Registry.from_url(REGISTRY_URL)

    if failure == "status":
        assert response.raw.tell() == 0
    response.close.assert_called_once_with()


def test_from_url_accepts_exact_limits(monkeypatch):
    limit = len(VALID_REGISTRY)
    monkeypatch.setattr(registry_models, "_MAX_REGISTRY_BYTES", limit)
    monkeypatch.setattr(registry_models, "_MAX_REGISTRY_DATASETS", 1)
    response, _ = _mock_registry_response(monkeypatch, VALID_REGISTRY, compressed=True)

    registry = Registry.from_url(REGISTRY_URL)

    assert registry.url == REGISTRY_URL
    assert registry.path is None
    assert [dataset.name for dataset in registry.datasets] == ["example"]
    response.close.assert_called_once_with()


def test_from_path_accepts_exact_limits(monkeypatch, tmp_path):
    path = tmp_path / "registry.json"
    path.write_bytes(VALID_REGISTRY)
    monkeypatch.setattr(registry_models, "_MAX_REGISTRY_BYTES", len(VALID_REGISTRY))
    monkeypatch.setattr(registry_models, "_MAX_REGISTRY_DATASETS", 1)

    registry = Registry.from_path(path)

    assert registry.path == path
    assert registry.url is None
    assert [dataset.name for dataset in registry.datasets] == ["example"]


@pytest.mark.parametrize("source", ["url", "path"])
@pytest.mark.parametrize(
    ("payload", "error", "message"),
    [
        (b"{}", ValueError, "JSON list"),
        (b"[{}, {}]", ValueError, "maximum dataset count"),
        (b'["\xff"]', UnicodeDecodeError, None),
        (b"[]x", ValueError, "Extra data"),
        (b"[{}]", ValidationError, None),
    ],
)
def test_registry_rejects_invalid_payload(
    monkeypatch, tmp_path, source, payload, error, message
):
    monkeypatch.setattr(registry_models, "_MAX_REGISTRY_DATASETS", 1)
    if source == "url":
        response, _ = _mock_registry_response(monkeypatch, payload)
        with pytest.raises(error, match=message):
            Registry.from_url(REGISTRY_URL)
        response.close.assert_called_once_with()
    else:
        path = tmp_path / "registry.json"
        path.write_bytes(payload)
        with pytest.raises(error, match=message):
            Registry.from_path(path)


def test_from_path_rejects_symlink(tmp_path):
    target = tmp_path / "target.json"
    target.write_bytes(b"[]")
    path = tmp_path / "registry.json"
    path.symlink_to(target)

    with pytest.raises(ValueError, match="regular file"):
        Registry.from_path(path)


def test_from_path_rejects_directory(tmp_path):
    with pytest.raises(ValueError, match="regular file"):
        Registry.from_path(tmp_path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="Requires POSIX FIFOs")
def test_from_path_rejects_fifo(tmp_path):
    path = tmp_path / "registry.json"
    os.mkfifo(path)

    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, pytest\n"
            "from pathlib import Path\n"
            "from harbor.models.registry import Registry\n"
            "with pytest.raises(ValueError, match='regular file'):\n"
            "    Registry.from_path(Path(sys.argv[1]))",
            str(path),
        ],
        check=True,
        timeout=10,
    )


def test_from_path_rejects_oversized_file(monkeypatch, tmp_path):
    path = tmp_path / "registry.json"
    path.write_bytes(b"[] ")
    monkeypatch.setattr(registry_models, "_MAX_REGISTRY_BYTES", 2)

    with pytest.raises(ValueError, match="maximum size"):
        Registry.from_path(path)
