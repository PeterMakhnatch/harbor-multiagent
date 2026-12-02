import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from harbor.models.dataset import manifest as manifest_module
from harbor.models.dataset.manifest import (
    DatasetFileRef,
    DatasetInfo,
    DatasetManifest,
    DatasetTaskRef,
)


VALID_DIGEST = "sha256:" + "a" * 64
VALID_TOML = '[dataset]\nname = "org/example"\ndescription = "café"\n'.encode("utf-8")


def test_dataset_package_version_accepts_non_semver_strings():
    manifest = DatasetManifest.model_validate(
        {"dataset": {"name": "org/example", "version": "release-candidate"}}
    )

    assert manifest.dataset.version == "release-candidate"


def test_dataset_package_version_rejects_empty_strings():
    with pytest.raises(ValidationError):
        DatasetManifest.model_validate(
            {"dataset": {"name": "org/example", "version": ""}}
        )


def test_legacy_dataset_without_package_version_preserves_none():
    manifest = DatasetManifest.model_validate({"dataset": {"name": "org/example"}})

    assert manifest.dataset.version is None
    assert "version" not in manifest.to_toml()


def test_dataset_metadata_survives_manifest_updates():
    manifest = DatasetManifest.from_toml("""
[dataset]
name = "org/example"
[metadata]
custom = "value"
[metadata.harbor.lint]
select = []
extend-select = ["root-agent"]
ignore = ["shared-verifier"]
""")
    manifest.files.append(DatasetFileRef(path="metric.py"))
    restored = DatasetManifest.from_toml(manifest.to_toml())
    assert restored.metadata == {
        "custom": "value",
        "harbor": {
            "lint": {
                "select": [],
                "extend-select": ["root-agent"],
                "ignore": ["shared-verifier"],
            }
        },
    }
    assert restored.files == manifest.files


def test_dataset_without_metadata_does_not_add_a_section():
    manifest = DatasetManifest.model_validate({"dataset": {"name": "org/example"}})
    assert manifest.metadata == {}
    assert "metadata" not in manifest.to_toml()


@pytest.mark.parametrize("suffix", ["\n", "\r", "\x00"])
def test_task_name_rejects_control_suffixes(suffix):
    with pytest.raises(ValidationError) as exc_info:
        DatasetTaskRef(name="org/task" + suffix, digest=VALID_DIGEST)

    assert exc_info.value.errors()[0]["loc"] == ("name",)


@pytest.mark.parametrize("suffix", ["\n", "\r", "\x00"])
def test_task_digest_rejects_control_suffixes(suffix):
    with pytest.raises(ValidationError) as exc_info:
        DatasetTaskRef(name="org/task", digest=VALID_DIGEST + suffix)

    assert exc_info.value.errors()[0]["loc"] == ("digest",)


@pytest.mark.parametrize("suffix", ["\n", "\r", "\x00"])
def test_file_digest_rejects_control_suffixes(suffix):
    with pytest.raises(ValidationError) as exc_info:
        DatasetFileRef(path="metric.py", digest=VALID_DIGEST + suffix)

    assert exc_info.value.errors()[0]["loc"] == ("digest",)


@pytest.mark.parametrize("suffix", ["\n", "\r", "\x00"])
def test_dataset_name_rejects_control_suffixes(suffix):
    name = "org/example" + suffix
    assert not DatasetInfo.is_valid_name_format(name)
    with pytest.raises(ValidationError) as exc_info:
        DatasetInfo(name=name)

    assert exc_info.value.errors()[0]["loc"] == ("name",)


@pytest.mark.parametrize("path", ["", ".", "..", "/", "\\", "dir/file", "dir\\file"])
def test_file_path_rejects_non_filenames(path):
    with pytest.raises(ValidationError) as exc_info:
        DatasetFileRef(path=path)

    assert exc_info.value.errors()[0]["loc"] == ("path",)


@pytest.mark.parametrize("template", ["{}", "metric{}.py"], ids=["alone", "embedded"])
@pytest.mark.parametrize("codepoint", [*range(32), 127])
def test_file_path_rejects_ascii_controls(codepoint, template):
    with pytest.raises(ValidationError) as exc_info:
        DatasetFileRef(path=template.format(chr(codepoint)))

    assert exc_info.value.errors()[0]["loc"] == ("path",)


def test_manifest_refs_accept_valid_values():
    assert DatasetTaskRef(name="org/task", digest=VALID_DIGEST).digest == VALID_DIGEST
    assert DatasetFileRef(path="metric.py", digest=VALID_DIGEST).digest == VALID_DIGEST
    assert DatasetFileRef(path="metric.py").digest == ""
    assert DatasetInfo.is_valid_name_format("org/example")


def test_manifest_file_rejects_directory(tmp_path):
    with pytest.raises(ValueError, match="regular file"):
        DatasetManifest.from_toml_file(tmp_path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are unavailable")
def test_manifest_file_rejects_fifo(tmp_path):
    path = tmp_path / "dataset.toml"
    os.mkfifo(path)
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from harbor.models.dataset.manifest import DatasetManifest

try:
    DatasetManifest.from_toml_file(sys.argv[1])
except ValueError as exc:
    assert "regular file" in str(exc)
else:
    raise AssertionError("Manifest loader accepted a FIFO")
""",
            str(path),
        ],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        check=True,
        timeout=15,
    )


def test_manifest_file_rejects_device():
    path = Path(os.devnull)
    if not path.is_char_device():
        pytest.skip("Character device is unavailable")
    with pytest.raises(ValueError, match="regular file"):
        DatasetManifest.from_toml_file(path)


def test_manifest_file_preserves_missing_file_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        DatasetManifest.from_toml_file(tmp_path / "missing.toml")


def test_manifest_file_rejects_invalid_utf8(tmp_path):
    path = tmp_path / "dataset.toml"
    path.write_bytes(b"\xff")

    with pytest.raises(ValueError, match="UTF-8") as exc_info:
        DatasetManifest.from_toml_file(path)

    assert not isinstance(exc_info.value, UnicodeDecodeError)


def test_manifest_file_rejects_oversized_input(tmp_path, monkeypatch):
    monkeypatch.setattr(manifest_module, "MAX_DATASET_MANIFEST_BYTES", 32)
    path = tmp_path / "dataset.toml"
    path.write_bytes(b" " * 64)

    with pytest.raises(ValueError, match="exceeds"):
        DatasetManifest.from_toml_file(path)


def test_manifest_file_byte_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(
        manifest_module, "MAX_DATASET_MANIFEST_BYTES", len(VALID_TOML)
    )
    path = tmp_path / "dataset.toml"
    path.write_bytes(VALID_TOML)
    assert DatasetManifest.from_toml_file(path).dataset.description == "café"

    path.write_bytes(VALID_TOML + b"\n")
    with pytest.raises(ValueError, match="exceeds"):
        DatasetManifest.from_toml_file(path)
