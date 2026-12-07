import pytest
from pydantic import TypeAdapter, ValidationError

from harbor.models.agent.context import AgentContext
from harbor.models.agent.rollout_detail import RolloutDetail
from harbor.models.agent.trajectory_config import TrajectoryConfig


@pytest.mark.parametrize(
    "details",
    [
        {},
        {"extra": {}},
        {"completion_token_ids": []},
        {
            "prompt_token_ids": [[0, 1], [2, 3]],
            "completion_token_ids": [[4, 5], []],
            "logprobs": [[0.0, -0.5]],
            "extra": {
                "routed_experts": [[[0, 1], [2, 3]], None],
                "provider_data": [{"value": True}, "text"],
            },
        },
    ],
)
def test_rollout_detail_preserves_partial_nested_data(details):
    validated = TypeAdapter(RolloutDetail).validate_python(details)
    assert validated == details
    context = AgentContext.model_validate({"rollout_details": [details]})
    assert context.rollout_details == [details]
    restored = AgentContext.model_validate_json(context.model_dump_json())
    assert restored.rollout_details == [details]


@pytest.mark.parametrize("field", ["prompt_token_ids", "completion_token_ids"])
@pytest.mark.parametrize("token_id", [-1, True, 1.0, "1", None])
def test_rollout_detail_rejects_invalid_token_ids(field, token_id):
    with pytest.raises(ValidationError):
        AgentContext.model_validate({"rollout_details": [{field: [[token_id]]}]})


@pytest.mark.parametrize(
    "logprob", [0.1, float("nan"), float("inf"), -float("inf"), True, "0.0"]
)
def test_rollout_detail_rejects_invalid_logprobs(logprob):
    with pytest.raises(ValidationError):
        AgentContext.model_validate({"rollout_details": [{"logprobs": [[logprob]]}]})


@pytest.mark.parametrize(
    "details",
    [
        {"prompt_token_ids": [0, 1]},
        {"completion_token_ids": ([1],)},
        {"logprobs": [(-0.5,)]},
        {"extra": {"provider_data": "value"}},
        {"extra": {1: ["value"]}},
        {"unknown_field": []},
    ],
)
def test_rollout_detail_rejects_invalid_shapes_and_unknown_fields(details):
    with pytest.raises(ValidationError):
        TypeAdapter(RolloutDetail).validate_python(details)


@pytest.mark.parametrize(
    "config",
    [None, {}, {"raw_content": False}, {"raw_content": True, "linear_history": True}],
)
def test_trajectory_config_preserves_optional_flags(config):
    adapter = TypeAdapter(TrajectoryConfig | None)
    assert adapter.validate_python(config) == config
    assert adapter.validate_json(adapter.dump_json(config)) == config


@pytest.mark.parametrize("field", ["raw_content", "linear_history"])
@pytest.mark.parametrize("value", [0, 1, "true", "false", None])
def test_trajectory_config_rejects_non_boolean_flags(field, value):
    with pytest.raises(ValidationError):
        TypeAdapter(TrajectoryConfig).validate_python({field: value})


def test_trajectory_config_rejects_unknown_flags():
    with pytest.raises(ValidationError):
        TypeAdapter(TrajectoryConfig).validate_python({"unknown_field": False})
