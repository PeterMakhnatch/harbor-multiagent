import pytest
from pydantic import ValidationError

from harbor.models.trajectories import FinalMetrics, Metrics
from harbor.models.trajectories.metrics import (
    MAX_EXTRA_DEPTH,
    MAX_EXTRA_NODES,
    MAX_METRIC_COUNT,
)

NON_FINITE = [float("nan"), float("inf"), float("-inf")]
COUNT_FIELDS = {
    Metrics: ["prompt_tokens", "completion_tokens", "cached_tokens"],
    FinalMetrics: [
        "total_prompt_tokens",
        "total_completion_tokens",
        "total_cached_tokens",
        "total_steps",
    ],
}
COST_FIELD = {Metrics: "cost_usd", FinalMetrics: "total_cost_usd"}


def nested(depth: int) -> dict:
    value: dict = {}
    for _ in range(depth - 1):
        value = {"k": value}
    return value


def count_cases():
    return [
        (model, field) for model, fields in COUNT_FIELDS.items() for field in fields
    ]


def test_metrics_preserve_zero_none_and_signed_values():
    metrics = Metrics(
        prompt_tokens=0,
        cost_usd=0.0,
        completion_token_ids=[0, 7, -1],
        logprobs=[0.0, -0.5, -1e300, 0.25],
        extra={"delta": -3, "nested": [{"x": -1.5, "y": None}]},
    )
    assert metrics.logprobs == [0.0, -0.5, -1e300, 0.25]
    assert metrics.completion_token_ids == [0, 7, -1]
    assert metrics.extra == {"delta": -3, "nested": [{"x": -1.5, "y": None}]}
    assert Metrics().cost_usd is None
    assert FinalMetrics(total_steps=0, total_cost_usd=0.0, extra={"d": -2.5}).extra == {
        "d": -2.5
    }


@pytest.mark.parametrize("model", [Metrics, FinalMetrics])
def test_extra_boundaries_are_accepted(model):
    model(extra=nested(MAX_EXTRA_DEPTH))
    model(extra={str(i): i for i in range(MAX_EXTRA_NODES)})


@pytest.mark.parametrize(("model", "field"), count_cases())
def test_accepts_count_maximum(model, field):
    assert getattr(model(**{field: MAX_METRIC_COUNT}), field) == MAX_METRIC_COUNT


@pytest.mark.parametrize(("model", "field"), count_cases())
@pytest.mark.parametrize("value", [-1, MAX_METRIC_COUNT + 1])
def test_rejects_out_of_range_counts(model, field, value):
    with pytest.raises(ValidationError):
        model(**{field: value})


@pytest.mark.parametrize("model", [Metrics, FinalMetrics])
@pytest.mark.parametrize("value", [-0.01, *NON_FINITE])
def test_rejects_negative_and_non_finite_cost(model, value):
    with pytest.raises(ValidationError):
        model(**{COST_FIELD[model]: value})


@pytest.mark.parametrize("value", NON_FINITE)
def test_rejects_non_finite_logprobs(value):
    with pytest.raises(ValidationError):
        Metrics(logprobs=[-0.1, value])


@pytest.mark.parametrize("model", [Metrics, FinalMetrics])
@pytest.mark.parametrize("value", NON_FINITE)
@pytest.mark.parametrize(
    "build",
    [
        lambda v: {"a": v},
        lambda v: {"a": [1, {"b": v}]},
        lambda v: {"a": (1, v)},
    ],
)
def test_rejects_nested_non_finite_extra(model, value, build):
    with pytest.raises(ValidationError, match="NaN or infinite"):
        model(extra=build(value))


@pytest.mark.parametrize("model", [Metrics, FinalMetrics])
def test_rejects_extra_nested_too_deep(model):
    with pytest.raises(ValidationError, match="nest deeper"):
        model(extra=nested(MAX_EXTRA_DEPTH + 1))
    cyclic: dict = {}
    cyclic["self"] = cyclic
    with pytest.raises(ValidationError, match="nest deeper"):
        model(extra=cyclic)


@pytest.mark.parametrize("model", [Metrics, FinalMetrics])
def test_rejects_extra_with_too_many_values(model):
    with pytest.raises(ValidationError, match="at most"):
        model(extra={str(i): i for i in range(MAX_EXTRA_NODES + 1)})
    with pytest.raises(ValidationError, match="at most"):
        model(extra={"a": [0] * MAX_EXTRA_NODES})
