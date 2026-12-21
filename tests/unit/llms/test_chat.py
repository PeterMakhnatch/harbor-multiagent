import pytest

from harbor.llms.base import BaseLLM, LLMResponse
from harbor.llms.chat import Chat
from harbor.models.metric import UsageInfo


class FakeLLM(BaseLLM):
    """Minimal BaseLLM stub for testing Chat."""

    def __init__(self, responses: list[LLMResponse] | None = None):
        self._responses = responses or []
        self._call_index = 0
        self.call_kwargs_history: list[dict] = []

    async def call(self, prompt, **kwargs) -> LLMResponse:
        self.call_kwargs_history.append({"prompt": prompt, **kwargs})
        if self._call_index < len(self._responses):
            resp = self._responses[self._call_index]
            self._call_index += 1
            return resp
        return LLMResponse(content="default response")

    def get_model_context_limit(self) -> int:
        return 100000

    def get_model_output_limit(self) -> int | None:
        return 4096


@pytest.mark.asyncio
async def test_chat_tracks_response_id():
    """Verify _last_response_id is set from LLMResponse.response_id."""
    fake_llm = FakeLLM(
        responses=[
            LLMResponse(
                content="first",
                usage=UsageInfo(
                    prompt_tokens=10,
                    completion_tokens=5,
                    cache_tokens=0,
                    cost_usd=0.0,
                ),
                response_id="resp_001",
            ),
        ]
    )
    chat = Chat(model=fake_llm)

    assert chat._last_response_id is None
    await chat.chat("hello")
    assert chat._last_response_id == "resp_001"


@pytest.mark.asyncio
async def test_chat_passes_previous_response_id():
    """Verify previous_response_id is passed as kwarg to model.call()."""
    fake_llm = FakeLLM(
        responses=[
            LLMResponse(
                content="first",
                usage=UsageInfo(
                    prompt_tokens=10,
                    completion_tokens=5,
                    cache_tokens=0,
                    cost_usd=0.0,
                ),
                response_id="resp_001",
            ),
            LLMResponse(
                content="second",
                usage=UsageInfo(
                    prompt_tokens=20,
                    completion_tokens=10,
                    cache_tokens=0,
                    cost_usd=0.0,
                ),
                response_id="resp_002",
            ),
        ]
    )
    chat = Chat(model=fake_llm)

    await chat.chat("first message")
    # First call should have previous_response_id=None
    assert fake_llm.call_kwargs_history[0]["previous_response_id"] is None

    await chat.chat("second message")
    # Second call should have previous_response_id="resp_001"
    assert fake_llm.call_kwargs_history[1]["previous_response_id"] == "resp_001"
    assert chat._last_response_id == "resp_002"


@pytest.mark.asyncio
async def test_chat_reset_response_chain():
    """Verify reset_response_chain() clears _last_response_id."""
    fake_llm = FakeLLM(
        responses=[
            LLMResponse(
                content="first",
                usage=UsageInfo(
                    prompt_tokens=10,
                    completion_tokens=5,
                    cache_tokens=0,
                    cost_usd=0.0,
                ),
                response_id="resp_001",
            ),
            LLMResponse(
                content="after reset",
                usage=UsageInfo(
                    prompt_tokens=10,
                    completion_tokens=5,
                    cache_tokens=0,
                    cost_usd=0.0,
                ),
                response_id="resp_002",
            ),
        ]
    )
    chat = Chat(model=fake_llm)

    await chat.chat("hello")
    assert chat._last_response_id == "resp_001"

    chat.reset_response_chain()
    assert chat._last_response_id is None

    await chat.chat("after reset")
    # After reset, previous_response_id should be None
    assert fake_llm.call_kwargs_history[1]["previous_response_id"] is None


@pytest.mark.asyncio
async def test_chat_no_response_id_when_none():
    """Verify _last_response_id stays None when response has no response_id."""
    fake_llm = FakeLLM(
        responses=[
            LLMResponse(
                content="no id",
                usage=UsageInfo(
                    prompt_tokens=10,
                    completion_tokens=5,
                    cache_tokens=0,
                    cost_usd=0.0,
                ),
                # response_id defaults to None
            ),
        ]
    )
    chat = Chat(model=fake_llm)

    await chat.chat("hello")
    assert chat._last_response_id is None


def _usage() -> UsageInfo:
    return UsageInfo(
        prompt_tokens=10, completion_tokens=5, cache_tokens=0, cost_usd=0.0
    )


@pytest.mark.asyncio
async def test_chat_accumulates_extra_in_rollout_details():
    """Verify extra provider-specific fields are accumulated and pivoted by field name."""
    fake_llm = FakeLLM(
        responses=[
            LLMResponse(
                content="turn1",
                usage=_usage(),
                completion_token_ids=[1, 2, 3],
                extra={"routed_experts": [[0, 1], [2, 3]], "router_logits": [0.5, 0.8]},
            ),
            LLMResponse(
                content="turn2",
                usage=_usage(),
                completion_token_ids=[4, 5, 6],
                extra={"routed_experts": [[4, 5], [6, 7]], "router_logits": [0.1, 0.9]},
            ),
        ]
    )
    chat = Chat(model=fake_llm)
    await chat.chat("msg1")
    await chat.chat("msg2")

    details = chat.rollout_details
    assert len(details) == 1
    assert "extra" in details[0]
    extra = details[0]["extra"]
    assert extra["routed_experts"] == [[[0, 1], [2, 3]], [[4, 5], [6, 7]]]
    assert extra["router_logits"] == [[0.5, 0.8], [0.1, 0.9]]


@pytest.mark.asyncio
async def test_chat_rollout_details_no_extra_when_absent():
    """Verify 'extra' key is absent from RolloutDetail when no response has extra."""
    fake_llm = FakeLLM(
        responses=[
            LLMResponse(
                content="turn1",
                usage=_usage(),
                completion_token_ids=[1, 2, 3],
            ),
        ]
    )
    chat = Chat(model=fake_llm)
    await chat.chat("msg1")

    details = chat.rollout_details
    assert len(details) == 1
    assert "extra" not in details[0]
    assert "completion_token_ids" in details[0]


@pytest.mark.asyncio
async def test_chat_rollout_details_mixed_extra():
    """Verify None fills for turns missing a given extra key."""
    fake_llm = FakeLLM(
        responses=[
            LLMResponse(
                content="turn1",
                usage=_usage(),
                completion_token_ids=[1, 2],
                extra={"routed_experts": [[0, 1]], "field_a": "val1"},
            ),
            LLMResponse(
                content="turn2",
                usage=_usage(),
                completion_token_ids=[3, 4],
                extra={"routed_experts": [[2, 3]]},
            ),
        ]
    )
    chat = Chat(model=fake_llm)
    await chat.chat("msg1")
    await chat.chat("msg2")

    details = chat.rollout_details
    extra = details[0]["extra"]
    # field_a only present in turn 1
    assert extra["field_a"] == ["val1", None]
    # routed_experts present in both turns
    assert extra["routed_experts"] == [[[0, 1]], [[2, 3]]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field", ["prompt_tokens", "completion_tokens", "cache_tokens", "cost_usd"]
)
@pytest.mark.parametrize(
    "invalid_value",
    [True, False, -1, float("nan"), float("inf"), float("-inf"), "10", None],
)
async def test_chat_ignores_invalid_usage_fields(field, invalid_value):
    usage_values = {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "cache_tokens": 3,
        "cost_usd": 0.25,
    }
    usage_values[field] = invalid_value
    chat = Chat(
        model=FakeLLM(
            responses=[
                LLMResponse(
                    content="response",
                    usage=UsageInfo.model_construct(**usage_values),
                )
            ]
        )
    )

    await chat.chat("hello")

    usage_values[field] = 0.0 if field == "cost_usd" else 0
    assert chat.total_input_tokens == usage_values["prompt_tokens"]
    assert chat.total_output_tokens == usage_values["completion_tokens"]
    assert chat.total_cache_tokens == usage_values["cache_tokens"]
    assert chat.total_cost == usage_values["cost_usd"]
    assert isinstance(chat.total_input_tokens, int)
    assert isinstance(chat.total_output_tokens, int)
    assert isinstance(chat.total_cache_tokens, int)


@pytest.mark.asyncio
async def test_chat_accumulates_only_valid_usage_across_calls():
    fake_llm = FakeLLM(
        responses=[
            LLMResponse(
                content="first",
                usage=UsageInfo(
                    prompt_tokens=1,
                    completion_tokens=2,
                    cache_tokens=3,
                    cost_usd=0.1,
                ),
            ),
            LLMResponse(
                content="second",
                usage=UsageInfo.model_construct(
                    prompt_tokens=float("nan"),
                    completion_tokens=7,
                    cache_tokens=-4,
                    cost_usd=0.2,
                ),
            ),
            LLMResponse(
                content="third",
                usage=UsageInfo.model_construct(
                    prompt_tokens=8,
                    completion_tokens=True,
                    cache_tokens=6,
                    cost_usd="invalid",
                ),
            ),
        ]
    )
    chat = Chat(model=fake_llm)

    for prompt in ["first", "second", "third"]:
        await chat.chat(prompt)

    assert chat.total_input_tokens == 9
    assert chat.total_output_tokens == 9
    assert chat.total_cache_tokens == 9
    assert chat.total_cost == pytest.approx(0.3)
