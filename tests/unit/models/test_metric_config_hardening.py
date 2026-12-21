import pytest
from pydantic import ValidationError

from harbor.models.metric.config import MetricConfig
from harbor.models.metric.type import MetricType


def test_metric_config_defaults_remain_stable():
    config = MetricConfig()

    assert config.type is MetricType.MEAN
    assert config.kwargs == {}
    assert config.kwargs is not MetricConfig().kwargs


@pytest.mark.parametrize("metric_type", list(MetricType))
def test_metric_config_accepts_every_metric_type(metric_type):
    config = MetricConfig.model_validate({"type": metric_type.value})

    assert config.type is metric_type


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"k": 1},
        {"threshold": 0.0, "enabled": True},
        {"script_path": "metric.py"},
    ],
)
def test_metric_config_preserves_valid_kwargs(kwargs):
    config = MetricConfig(kwargs=kwargs)

    assert config.kwargs == kwargs


@pytest.mark.parametrize(
    "payload",
    [
        {"unexpected": True},
        {"type": "mean", "unexpected": None},
        {"type": "mean", "kwargs": {}, "unexpected": 0},
    ],
)
def test_metric_config_rejects_unknown_fields(payload):
    with pytest.raises(ValidationError):
        MetricConfig.model_validate(payload)
