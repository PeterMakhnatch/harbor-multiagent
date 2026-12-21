import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from harbor.models.registry import Registry
from harbor.registry.client.json import JsonRegistryClient

pytestmark = pytest.mark.unit


def _dataset(name: str = "demo", version: str = "1.0") -> dict[str, object]:
    return {"name": name, "version": version, "description": "", "tasks": []}


def _client(
    tmp_path: Path, datasets: list[dict[str, object]] | None = None
) -> JsonRegistryClient:
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps(datasets or [_dataset()]))
    return JsonRegistryClient(path=registry_path)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "error"),
    [
        ("", r"Dataset name.*empty"),
        ("@1.0", r"Dataset name.*empty"),
        ("demo@", r"Dataset version.*empty"),
        ("de mo@1.0", r"Dataset name.*whitespace or control characters"),
        (" demo@1.0", r"Dataset name.*whitespace or control characters"),
        ("demo @1.0", r"Dataset name.*whitespace or control characters"),
        ("demo\t@1.0", r"Dataset name.*whitespace or control characters"),
        ("demo\n@1.0", r"Dataset name.*whitespace or control characters"),
        ("de\x7fmo@1.0", r"Dataset name.*whitespace or control characters"),
        ("demo@1 0", r"Dataset version.*whitespace or control characters"),
        ("demo@ 1.0", r"Dataset version.*whitespace or control characters"),
        ("demo@1.0 ", r"Dataset version.*whitespace or control characters"),
        ("demo@1\t0", r"Dataset version.*whitespace or control characters"),
        ("demo@1\n0", r"Dataset version.*whitespace or control characters"),
        ("demo@1\x7f0", r"Dataset version.*whitespace or control characters"),
    ],
)
async def test_invalid_dataset_references_are_rejected(
    tmp_path: Path, reference: str, error: str
) -> None:
    client = _client(tmp_path)

    with pytest.raises(ValueError, match=error):
        await client.get_dataset_metadata(reference)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "expected_version"),
    [("demo@1.0", "1.0"), ("demo", "head")],
)
async def test_valid_dataset_references_resolve(
    tmp_path: Path, reference: str, expected_version: str
) -> None:
    client = _client(
        tmp_path,
        [
            _dataset(version="1.0"),
            _dataset(version="2.0"),
            _dataset(version="head"),
        ],
    )

    metadata = await client.get_dataset_metadata(reference)

    assert metadata.name == "demo"
    assert metadata.version == expected_version


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "https://example.com/reg istry.json",
        "https://example.com/\tregistry.json",
        "https://example.com/\nregistry.json",
        "https://example.com/\x00registry.json",
        "https://example.com/\x7fregistry.json",
    ],
)
def test_invalid_registry_urls_are_rejected_before_fetch(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from_url = MagicMock()
    monkeypatch.setattr(Registry, "from_url", from_url)

    with pytest.raises(ValueError, match="Registry URL"):
        JsonRegistryClient(url=url)

    from_url.assert_not_called()


def test_duplicate_dataset_rejection_uses_first_repeat(tmp_path: Path) -> None:
    with pytest.raises(ValueError) as exc_info:
        _client(
            tmp_path,
            [
                _dataset(name="demo", version="1.0"),
                _dataset(name="alpha", version="1.0"),
                _dataset(name="alpha", version="1.0"),
                _dataset(name="demo", version="1.0"),
            ],
        )

    message = str(exc_info.value)
    assert "Duplicate dataset" in message
    assert "alpha@1.0" in message
    assert "demo@1.0" not in message
