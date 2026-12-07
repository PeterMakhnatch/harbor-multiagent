from pathlib import Path

import pytest

from harbor.metrics.factory import MetricFactory
from harbor.metrics.max import Max
from harbor.metrics.mean import Mean
from harbor.metrics.min import Min
from harbor.metrics.sum import Sum
from harbor.metrics.uv_script import UvScript
from harbor.models.metric.type import MetricType


@pytest.mark.parametrize(
    ("metric_type", "metric_class"),
    [
        (MetricType.SUM, Sum),
        (MetricType.MIN, Min),
        (MetricType.MAX, Max),
        (MetricType.MEAN, Mean),
        (MetricType.UV_SCRIPT, UvScript),
    ],
)
def test_create_metric_accepts_enum_and_exact_string(
    metric_type: MetricType, metric_class: type, tmp_path: Path
) -> None:
    kwargs: dict[str, object] = {}
    if metric_type is MetricType.UV_SCRIPT:
        script_path = tmp_path / "metric.py"
        script_path.write_text("", encoding="utf-8")
        kwargs["script_path"] = script_path

    for value in (metric_type, metric_type.value):
        metric = MetricFactory.create_metric(value, **kwargs)
        assert type(metric) is metric_class


@pytest.mark.parametrize(
    "metric_type", [None, 42, [], {}, "SUM", " sum", "MetricType.SUM"]
)
def test_create_metric_rejects_invalid_metric_types(metric_type: object) -> None:
    with pytest.raises(ValueError, match="Unsupported metric type"):
        MetricFactory.create_metric(metric_type)


@pytest.mark.parametrize(
    ("metric_type", "kwargs", "message"),
    [
        (MetricType.SUM, {"unexpected": True}, "constructor arguments.*sum"),
        (MetricType.UV_SCRIPT, {}, "uv-script.*script_path"),
    ],
)
def test_create_metric_rejects_invalid_constructor_arguments(
    metric_type: MetricType, kwargs: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        MetricFactory.create_metric(metric_type, **kwargs)


def test_create_metric_preserves_missing_script_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="missing.py"):
        MetricFactory.create_metric(
            MetricType.UV_SCRIPT, script_path=tmp_path / "missing.py"
        )
