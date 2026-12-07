import pytest
from pydantic import ValidationError

from harbor.models.agent.context import AgentContext, ModelUsage
from harbor.models.metric.usage_info import UsageInfo


_AGENT_USAGE = {
    "n_input_tokens": 10,
    "n_cache_tokens": 3,
    "n_output_tokens": 5,
    "cost_usd": 0.25,
}
_CALL_USAGE = {
    "prompt_tokens": 10,
    "cache_tokens": 3,
    "completion_tokens": 5,
    "cost_usd": 0.25,
}


@pytest.mark.parametrize(
    ("model", "valid"),
    [
        (ModelUsage, _AGENT_USAGE),
        (AgentContext, _AGENT_USAGE),
        (UsageInfo, _CALL_USAGE),
    ],
)
@pytest.mark.parametrize(
    "invalid", [-1, float("nan"), float("inf"), -float("inf"), True, False]
)
def test_usage_rejects_invalid_numeric_fields(model, valid, invalid):
    usage = model(**valid)
    for field, previous in valid.items():
        with pytest.raises(ValidationError, match=field):
            model(**{**valid, field: invalid})
        with pytest.raises(ValidationError, match=field):
            setattr(usage, field, invalid)
        assert getattr(usage, field) == previous


def test_agent_context_preserves_defaults_and_model_usage_updates():
    context = AgentContext()
    assert context.is_empty()
    context.n_input_tokens = 0
    assert not context.is_empty()
    context.n_input_tokens = None
    assert context.is_empty()
    context.n_input_tokens = (context.n_input_tokens or 0) + 10
    context.n_cache_tokens = (context.n_cache_tokens or 0) + 3
    context.n_output_tokens = (context.n_output_tokens or 0) + 5
    context.cost_usd = (context.cost_usd or 0.0) + 0.25
    assert context.model_dump(include=set(_AGENT_USAGE)) == _AGENT_USAGE

    context.model_usage = {"main": ModelUsage()}
    total = context.model_usage["main"]
    assert total.model_dump() == {
        "n_input_tokens": 0,
        "n_cache_tokens": 0,
        "n_output_tokens": 0,
        "cost_usd": None,
    }
    total.n_input_tokens += 10
    total.n_cache_tokens += 3
    total.n_output_tokens += 5
    total.cost_usd = (total.cost_usd or 0.0) + 0.25
    assert total.model_dump() == _AGENT_USAGE
    total.cost_usd = None
    assert total.cost_usd is None


def test_model_usage_validates_nested_dicts_on_construction_and_assignment():
    context = AgentContext.model_validate({"model_usage": {"main": _AGENT_USAGE}})
    assert context.model_usage == {"main": ModelUsage(**_AGENT_USAGE)}
    assert AgentContext.model_validate_json(context.model_dump_json()) == context
    context.model_usage = None
    context.model_usage = {"main": _AGENT_USAGE}
    assert context.model_usage == {"main": ModelUsage(**_AGENT_USAGE)}
    invalid = {"main": {"cost_usd": True}}
    with pytest.raises(ValidationError, match="cost_usd"):
        AgentContext.model_validate({"model_usage": invalid})
    with pytest.raises(ValidationError, match="cost_usd"):
        context.model_usage = invalid
    assert context.model_usage == {"main": ModelUsage(**_AGENT_USAGE)}


def test_usage_info_preserves_zero_and_accepts_valid_updates():
    usage = UsageInfo(prompt_tokens=0, cache_tokens=0, completion_tokens=0, cost_usd=0)
    usage.prompt_tokens += 10
    usage.cache_tokens += 3
    usage.completion_tokens += 5
    usage.cost_usd += 0.25
    assert usage.model_dump() == _CALL_USAGE


@pytest.mark.parametrize(
    ("model", "valid"),
    [
        (ModelUsage, _AGENT_USAGE),
        (AgentContext, _AGENT_USAGE),
        (UsageInfo, _CALL_USAGE),
    ],
)
def test_usage_preserves_numeric_string_validation(model, valid):
    usage = model.model_validate({field: str(value) for field, value in valid.items()})
    assert usage.model_dump(include=set(valid)) == valid
