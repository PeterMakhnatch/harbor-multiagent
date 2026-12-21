from pathlib import Path
from unittest.mock import patch

import pytest

from harbor.models.dataset.paths import DatasetPaths


@pytest.mark.parametrize(
    "dataset_dir", ["", " ", "\t\r\n", "\u2003", Path(" "), Path("\u2003")]
)
def test_reject_blank_dataset_path(dataset_dir):
    with patch.object(Path, "resolve", side_effect=AssertionError("No resolve")):
        with pytest.raises(ValueError, match="blank"):
            DatasetPaths(dataset_dir)


@pytest.mark.parametrize("path_type", [str, Path])
@pytest.mark.parametrize(
    "control", ["\x00", "\t", "\n", "\r", "\x1f", "\x7f", "\x80", "\x85", "\x9f"]
)
def test_reject_control_characters_before_resolution(path_type, control):
    dataset_dir = path_type(f"data{control}set")
    with patch.object(Path, "resolve", side_effect=AssertionError("No resolve")):
        with pytest.raises(ValueError, match="control characters"):
            DatasetPaths(dataset_dir)


@pytest.mark.parametrize("path_type", [str, Path])
@pytest.mark.parametrize(
    "relative", [".", " data ", "dataset with spaces", "nested/../café"]
)
def test_resolve_relative_dataset_path(tmp_path, monkeypatch, path_type, relative):
    monkeypatch.chdir(tmp_path)
    expected = (tmp_path / relative).resolve()

    paths = DatasetPaths(path_type(relative))

    assert paths.dataset_dir == expected
    assert paths.manifest_path == expected / "dataset.toml"
    assert paths.metric_path == expected / "metric.py"
    assert paths.readme_path == expected / "README.md"


@pytest.mark.parametrize("path_type", [str, Path])
def test_resolve_absolute_dataset_path(tmp_path, path_type):
    assert DatasetPaths(path_type(tmp_path)).dataset_dir == tmp_path.resolve()
