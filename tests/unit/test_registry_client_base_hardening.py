import pytest

from harbor.registry.client.base import _parse_dataset_reference, resolve_version
from harbor.registry.client.harbor.harbor import HarborRegistryClient


INVALID_VERSIONS = [
    ("", "Dataset version.*empty"),
    (" \t", "Dataset version.*empty"),
    ("1.0 2", "Dataset version.*whitespace or control characters"),
    ("1.0\n", "Dataset version.*whitespace or control characters"),
    ("1.0\x00", "Dataset version.*whitespace or control characters"),
    ("1.0\x7f", "Dataset version.*whitespace or control characters"),
]


def test_resolve_version_rejects_empty_list():
    with pytest.raises(ValueError, match="No versions available"):
        resolve_version([])


@pytest.mark.parametrize(("version", "message"), INVALID_VERSIONS)
def test_resolve_version_rejects_invalid_versions(version, message):
    with pytest.raises(ValueError, match=message):
        resolve_version([version])


@pytest.mark.parametrize(("version", "message"), INVALID_VERSIONS)
def test_resolve_version_validates_entries_before_head(version, message):
    with pytest.raises(ValueError, match=message):
        resolve_version(["head", version])


@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        (["1.0", "head", "999.0"], "head"),
        (["2.0", "10.0", "not-a-version"], "10.0"),
        (["release-a", "release-z", "release-m"], "release-z"),
    ],
)
def test_resolve_version_preserves_priority_and_fallback(versions, expected):
    assert resolve_version(versions) == expected


def test_parse_dataset_reference_splits_first_at_and_preserves_unversioned_names():
    assert _parse_dataset_reference("demo") == ("demo", None)
    assert _parse_dataset_reference("demo@1.0@candidate") == (
        "demo",
        "1.0@candidate",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reference",
    [
        "",
        "@1.0",
        "demo@",
        "demo name@1.0",
        "demo\nname@1.0",
        "demo\x7fname@1.0",
        "demo@1.0 beta",
        "demo@1.0\n",
        "demo@1.0\x7f",
    ],
)
async def test_harbor_rejects_invalid_reference_before_registry_load(
    reference, tmp_path
):
    client = HarborRegistryClient(path=tmp_path / "nonexistent-registry.json")

    with pytest.raises(ValueError, match="Dataset (name|version)"):
        await client.get_dataset_metadata(reference)

    assert client._registry_client is None
