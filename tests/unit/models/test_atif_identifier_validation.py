import pytest
from pydantic import ValidationError

from harbor.models.trajectories import Agent, ObservationResult, ToolCall, Trajectory


@pytest.mark.parametrize(
    ("model", "payload", "field"),
    [
        (Agent, {"name": "agent", "version": "1.0"}, "name"),
        (Agent, {"name": "agent", "version": "1.0"}, "version"),
        (Agent, {"name": "agent", "version": "1.0"}, "model_name"),
        (
            ToolCall,
            {"tool_call_id": "call_1", "function_name": "search", "arguments": {}},
            "tool_call_id",
        ),
        (
            ToolCall,
            {"tool_call_id": "call_1", "function_name": "search", "arguments": {}},
            "function_name",
        ),
        (ObservationResult, {}, "source_call_id"),
    ],
)
@pytest.mark.parametrize(
    "value", ["", " \u2003 ", "id\x00", "id\n", "id\t", "id\x7f", "id\x85"]
)
def test_rejects_invalid_identifiers(model, payload, field, value):
    with pytest.raises(ValidationError) as exc:
        model.model_validate({**payload, field: value})

    assert exc.value.errors()[0]["loc"] == (field,)


@pytest.mark.parametrize("value", [None, "vendor/model:2026-12"])
def test_optional_model_name_is_preserved(value):
    agent = Agent(name="agent", version="1.0", model_name=value)
    assert agent.model_dump()["model_name"] == value


@pytest.mark.parametrize("schema_version", ["ATIF-v1.0", "ATIF-v1.8"])
def test_round_trip_preserves_valid_identifiers_and_sparse_results(schema_version):
    call_id = " tool:调用/1 "
    payload = {
        "schema_version": schema_version,
        "session_id": "session-1",
        "agent": {"name": "Local Agent", "version": "v1.0+dev"},
        "steps": [
            {
                "step_id": 1,
                "source": "agent",
                "message": "text\n\t\x00",
                "tool_calls": [
                    {
                        "tool_call_id": call_id,
                        "function_name": "mcp.search",
                        "arguments": {},
                    }
                ],
                "observation": {
                    "results": [
                        {"source_call_id": call_id, "content": "output\r\n\t\x00"},
                        {},
                    ]
                },
            }
        ],
    }
    if schema_version == "ATIF-v1.8":
        payload["agent"]["extra"] = {}
        payload["agent"]["tool_definitions"] = []
        payload["steps"][0]["tool_calls"][0]["extra"] = {}
        payload["steps"][0]["observation"]["results"][0]["extra"] = {}

    assert Trajectory.model_validate(payload).to_json_dict() == payload
