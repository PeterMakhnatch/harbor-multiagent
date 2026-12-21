"""Hardening tests for leaderboard model and config-file validation."""

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from harbor.cli.hub_leaderboards import _load_config
from harbor.hub import leaderboards as leaderboard_models
from harbor.hub.leaderboards import (
    LeaderboardCreateConfig,
    LeaderboardDefinitionUpdateConfig,
    LeaderboardRowCreate,
    LeaderboardRowExportItem,
    LeaderboardRowsExport,
    LeaderboardRowsUpdateConfig,
    LeaderboardRowUpdateConfig,
)

pytestmark = pytest.mark.unit

_LEADERBOARD_ID = "0b6f1a2e-1111-4222-8333-444455556666"
_ROW_ID = "0b6f1a2e-2222-4222-8333-444455556666"
_MAX_CONFIG_BYTES = 16 * 1024 * 1024


def _column(column_id: str = "reward", accessor: str = "metrics.reward") -> dict:
    return {
        "id": column_id,
        "header": "Reward",
        "accessor": accessor,
        "type": "number",
        "display_accessor": "metrics.display",
    }


def _definition_data() -> dict[str, Any]:
    return {
        "package": "org/dataset",
        "name": "main",
        "title": "Dataset Leaderboard",
        "columns": [_column()],
        "rank_by": [{"accessor": "metrics.reward", "direction": "desc"}],
    }


def _set_path(data: dict[str, Any], path: tuple[str | int, ...], value: str) -> None:
    target: Any = data
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value


def _schema_patterns(value: Any) -> set[str]:
    patterns: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "pattern" and isinstance(child, str):
                patterns.add(child)
            else:
                patterns.update(_schema_patterns(child))
    elif isinstance(value, list):
        for child in value:
            patterns.update(_schema_patterns(child))
    return patterns


def _row_export_item(metrics: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _ROW_ID,
        "expected_updated_at": None,
        "metadata": {},
        "metrics": metrics,
        "status": "display",
    }


def _data_with_metrics(model: type[BaseModel], metrics: dict[str, Any]) -> dict:
    if model is LeaderboardRowExportItem:
        return _row_export_item(metrics)
    if model is LeaderboardRowsExport:
        return {
            "leaderboard_id": _LEADERBOARD_ID,
            "expected_updated_at": None,
            "rows": [_row_export_item(metrics)],
        }
    if model is LeaderboardRowUpdateConfig:
        return {"metrics": metrics}
    if model is LeaderboardRowsUpdateConfig:
        return {"rows": [{"id": _ROW_ID, "metrics": metrics}]}
    if model is LeaderboardRowCreate:
        return {"metrics": metrics}
    raise AssertionError(f"unsupported model: {model}")


@pytest.mark.parametrize(
    "model",
    [LeaderboardCreateConfig, LeaderboardDefinitionUpdateConfig],
    ids=["create", "definition-update"],
)
@pytest.mark.parametrize(
    ("path", "valid_value"),
    [
        (("name",), "main"),
        (("package",), "org/dataset"),
        (("columns", 0, "id"), "reward"),
        (("columns", 0, "accessor"), "metrics.reward"),
        (("columns", 0, "display_accessor"), "metrics.display"),
        (("rank_by", 0, "accessor"), "metrics.reward"),
    ],
    ids=[
        "name",
        "package",
        "column-id",
        "accessor",
        "display-accessor",
        "rank-accessor",
    ],
)
@pytest.mark.parametrize("terminator", ["\n", "\r"], ids=["newline", "carriage-return"])
def test_definition_fields_reject_trailing_line_breaks(
    model: type[BaseModel],
    path: tuple[str | int, ...],
    valid_value: str,
    terminator: str,
) -> None:
    data = _definition_data()
    _set_path(data, path, valid_value + terminator)

    with pytest.raises(ValidationError):
        model.model_validate(data)


def test_regex_patterns_remain_python_and_json_schema_compatible() -> None:
    patterns = {
        name: getattr(leaderboard_models, name)
        for name in (
            "_LEADERBOARD_NAME_PATTERN",
            "_PACKAGE_PATTERN",
            "_COLUMN_ID_PATTERN",
            "_ACCESSOR_PATTERN",
        )
    }

    for pattern in patterns.values():
        re.compile(pattern)

    schemas = [
        model.model_json_schema()
        for model in (LeaderboardCreateConfig, LeaderboardDefinitionUpdateConfig)
    ]
    schema_patterns: set[str] = set()
    for schema in schemas:
        json.dumps(schema)
        schema_patterns.update(_schema_patterns(schema))
    assert schema_patterns == set(patterns.values())


@pytest.mark.parametrize(
    "model",
    [LeaderboardCreateConfig, LeaderboardDefinitionUpdateConfig],
    ids=["create", "definition-update"],
)
def test_duplicate_column_ids_are_rejected(model: type[BaseModel]) -> None:
    data = _definition_data()
    data["columns"] = [
        _column("score", "metrics.reward"),
        _column("score", "metrics.cost"),
    ]

    with pytest.raises(ValidationError):
        model.model_validate(data)


@pytest.mark.parametrize(
    "model",
    [LeaderboardCreateConfig, LeaderboardDefinitionUpdateConfig],
    ids=["create", "definition-update"],
)
def test_distinct_column_ids_are_accepted(model: type[BaseModel]) -> None:
    data = _definition_data()
    data["columns"] = [
        _column("reward", "metrics.reward"),
        _column("cost", "metrics.cost"),
    ]

    config = model.model_validate(data)

    assert [column.id for column in config.columns] == ["reward", "cost"]


_METRICS_MODELS = [
    LeaderboardRowExportItem,
    LeaderboardRowsExport,
    LeaderboardRowUpdateConfig,
    LeaderboardRowsUpdateConfig,
    LeaderboardRowCreate,
]


@pytest.mark.parametrize(
    "model",
    _METRICS_MODELS,
    ids=["row-export", "rows-export", "row-update", "rows-update", "row-create"],
)
@pytest.mark.parametrize(
    "number",
    [float("nan"), float("inf"), float("-inf")],
    ids=["nan", "positive-infinity", "negative-infinity"],
)
def test_non_finite_metrics_are_rejected(model: type[BaseModel], number: float) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(_data_with_metrics(model, {"score": number}))


def test_non_finite_number_nested_in_metrics_dict_and_list_is_rejected() -> None:
    metrics = {"outer": [{"scores": [1.0, {"inner": float("nan")}]}]}

    with pytest.raises(ValidationError):
        LeaderboardRowCreate.model_validate({"metrics": metrics})


@pytest.mark.parametrize(
    "model",
    _METRICS_MODELS,
    ids=["row-export", "rows-export", "row-update", "rows-update", "row-create"],
)
def test_finite_metrics_remain_valid(model: type[BaseModel]) -> None:
    metrics = {
        "integer": 1,
        "float": 1.25,
        "nested": {"values": [-2.5, 0, 3.75]},
    }

    model.model_validate(_data_with_metrics(model, metrics))


def _assert_config_load_fails(
    path: Path, capsys: pytest.CaptureFixture[str], expected_error: str
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        _load_config(path)

    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    output = " ".join((captured.out + captured.err).split())
    assert "error" in output.lower()
    assert expected_error in output


def test_load_config_rejects_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _assert_config_load_fails(tmp_path, capsys, "regular file")


def test_load_config_rejects_fifo_without_a_writer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fifo = tmp_path / "config.fifo"
    os.mkfifo(fifo)

    _assert_config_load_fails(fifo, capsys, "regular file")


def test_load_config_rejects_oversized_sparse_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "oversized.yaml"
    with config.open("wb") as stream:
        stream.truncate(_MAX_CONFIG_BYTES + 1)

    _assert_config_load_fails(config, capsys, "16 MiB")


def test_load_config_loads_small_regular_file(tmp_path: Path) -> None:
    config = tmp_path / "board.yaml"
    config.write_text("name: main\ntitle: Dataset Leaderboard\n")

    assert _load_config(config) == {
        "name": "main",
        "title": "Dataset Leaderboard",
    }
