import asyncio
from copy import deepcopy
from typing import Any

import pytest
from test_compaction import (
    StubChat,
    StubLLM,
    assistant_turn,
    make_compactor,
    user_turn,
)

from harbor.agents.computer_1 import compaction

pytestmark = pytest.mark.unit


def tool_turn(*ids: str) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": "observe", "arguments": "{}"},
            }
            for call_id in ids
        ],
    }


def tool_result(call_id: Any) -> dict[str, Any]:
    return {"role": "tool", "content": "result", "tool_call_id": call_id}


@pytest.mark.parametrize("value", [True, False, 0, -1, 1.5, float("inf"), float("nan")])
@pytest.mark.parametrize("name", ["proactive_free_tokens", "unwind_target_free_tokens"])
def test_invalid_thresholds(name: str, value: Any) -> None:
    with pytest.raises(ValueError, match=name):
        make_compactor(StubLLM(), **{name: value})


@pytest.mark.parametrize("value", [True, 0, -1, float("nan"), float("inf")])
def test_invalid_unwind_target_does_not_change_history(value: Any) -> None:
    history = [user_turn("instructions"), assistant_turn("reply")]
    chat = StubChat(history)
    compactor = make_compactor(StubLLM())
    with pytest.raises(ValueError, match="target_free_tokens"):
        compactor._unwind_messages_to_free_tokens(chat, value)
    assert chat.messages is history
    assert chat.reset_calls == 0


@pytest.mark.parametrize("value", [True, -1, float("inf"), float("nan")])
def test_bad_token_counter_cannot_report_spare_capacity(
    monkeypatch, value: Any
) -> None:
    monkeypatch.setattr(compaction, "token_counter", lambda **kwargs: value)
    chat = StubChat([user_turn("instructions")])
    with pytest.raises(ValueError, match="text_tokens"):
        make_compactor(StubLLM())._count_total_tokens(chat)


@pytest.mark.parametrize("limit", [True, float("nan"), float("inf"), -1, 0])
def test_invalid_runtime_budget_fails_before_history_changes(limit: Any) -> None:
    llm = StubLLM(context_limit=limit)
    history = [user_turn("instructions")] * 5
    chat = StubChat(history)
    compactor = make_compactor(llm)
    with pytest.raises(ValueError, match="context_limit"):
        asyncio.run(compactor.maybe_proactively_compact(chat, "next", "task"))
    with pytest.raises(ValueError, match="context_limit"):
        asyncio.run(compactor.reactive_compaction(chat, "next", "task"))
    assert chat.messages is history
    assert llm.calls == []


def test_trim_does_not_mutate_caller_history() -> None:
    history = [user_turn("instructions"), user_turn("latest")]
    original = deepcopy(history)
    chat = StubChat(history)
    removed = make_compactor(StubLLM())._trim_old_screenshots(chat, keep_last=1)
    assert removed == 1
    assert history == original
    assert chat.messages[0]["content"] == original[0]["content"][:1]
    assert chat.messages[1] == original[1]


def test_unwind_preserves_newest_complete_parallel_call_turn() -> None:
    initial = user_turn("instructions")
    old_turn = [tool_turn("old1", "old2"), tool_result("old2"), tool_result("old1")]
    recent_turn = [tool_turn("a", "b"), tool_result("a"), tool_result("b")]
    history = [initial, *old_turn, *recent_turn]
    original = deepcopy(history)
    chat = StubChat(history)
    make_compactor(StubLLM(context_limit=0))._unwind_messages_to_free_tokens(chat, 100)
    assert chat.messages == [initial, *recent_turn]
    assert history == original
    assert chat.reset_calls == 1


def test_summary_preserves_complete_calls_and_omits_pending_call() -> None:
    class SummaryLLM(StubLLM):
        seen: list[Any]

        async def call(self, prompt: Any, message_history: Any = None) -> Any:
            self.seen = deepcopy(message_history)
            message_history[0]["content"] = "changed by caller"
            return await super().call(prompt, message_history)

    initial = user_turn("instructions", with_image=False)
    valid = [tool_turn("a", "b"), tool_result("b"), tool_result("a")]
    history = [initial, *valid, tool_turn("pending")]
    original = deepcopy(history)
    llm = SummaryLLM()
    chat = StubChat(history)
    result = asyncio.run(make_compactor(llm)._build_summary_from_history(chat, "task"))
    assert result == "summary text"
    assert llm.seen == [initial, *valid]
    assert history == original


@pytest.mark.parametrize(
    "malformed",
    [
        [None],
        [{"role": "user", "content": 42}],
        [{"role": "user", "content": [{"type": "image_url", "image_url": {}}]}],
        [tool_result(["bad-id"])],
        [tool_turn("duplicate", "duplicate"), tool_result("duplicate")],
        [tool_turn("missing", "one-result"), tool_result("one-result")],
        [tool_turn("a"), tool_result("b")],
        [tool_turn("a"), user_turn("unexpected")],
        [tool_turn("a"), tool_result("a"), tool_result("a")],
    ],
)
def test_rejects_malformed_history_without_mutation_or_summary(
    malformed: list[Any],
) -> None:
    history = [user_turn("instructions"), *malformed]
    original = deepcopy(history)
    chat = StubChat(history)
    llm = StubLLM()
    compactor = make_compactor(llm)
    with pytest.raises(ValueError):
        compactor._count_total_tokens(chat)
    with pytest.raises(ValueError):
        compactor._unwind_messages_to_free_tokens(chat, 100)
    with pytest.raises(ValueError):
        asyncio.run(compactor._build_summary_from_history(chat, "task"))
    assert chat.messages is history
    assert history == original
    assert chat.reset_calls == 0
    assert llm.calls == []
