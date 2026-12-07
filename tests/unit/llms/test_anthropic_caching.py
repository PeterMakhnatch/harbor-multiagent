"""Tests for ``add_anthropic_caching`` cache_control breakpoint capping.

Anthropic (and Bedrock) reject requests carrying more than 4 ``cache_control``
breakpoints. Multimodal computer-use messages (``[text, image]``) carry
multiple content items each, so the helper must cap the total at 4 by tagging
content blocks newest-first.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from litellm import Message

from harbor.llms.utils import add_anthropic_caching


def _count_cache_blocks(messages: list[Any]) -> int:
    total = 0
    pending: list[Any] = [messages]
    while pending:
        current = pending.pop()
        if isinstance(current, Message) and not isinstance(current, dict):
            pending.append(current.content)
        elif isinstance(current, dict):
            total += "cache_control" in current
            pending.extend(
                nested for key, nested in current.items() if key != "cache_control"
            )
        elif isinstance(current, list):
            pending.extend(current)
    return total


def _multimodal_user_message() -> dict[str, Any]:
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": "look at this"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/webp;base64,AAAA"},
            },
        ],
    }


def test_non_anthropic_model_is_untouched() -> None:
    messages = [{"role": "user", "content": "hello"}]
    result = add_anthropic_caching(messages, "openai/gpt-4o")
    assert result is messages
    assert result[0]["content"] == "hello"


def test_caps_multimodal_messages_at_four_blocks() -> None:
    # 3 multimodal messages = 6 content items; the old behaviour tagged all of
    # them and 400'd. The cap keeps it at exactly 4.
    messages = [_multimodal_user_message() for _ in range(3)]
    result = add_anthropic_caching(messages, "anthropic/claude-opus-4-1")
    assert _count_cache_blocks(result) == 4


def test_tags_newest_blocks_first() -> None:
    messages = [_multimodal_user_message() for _ in range(3)]
    result = add_anthropic_caching(messages, "bedrock/claude-opus-4-1")

    # The two items of the last two messages are tagged (4 total); the oldest
    # message keeps no breakpoints.
    assert _count_cache_blocks([result[0]]) == 0
    assert _count_cache_blocks([result[1]]) == 2
    assert _count_cache_blocks([result[2]]) == 2


def test_string_content_is_promoted_to_text_block() -> None:
    messages = [{"role": "user", "content": "hello"}]
    result = add_anthropic_caching(messages, "claude-3-5-sonnet")
    assert result[0]["content"] == [
        {
            "type": "text",
            "text": "hello",
            "cache_control": {"type": "ephemeral"},
        }
    ]


def test_original_messages_are_not_mutated() -> None:
    messages = [_multimodal_user_message()]
    add_anthropic_caching(messages, "anthropic/claude-opus-4-1")
    for item in messages[0]["content"]:
        assert "cache_control" not in item


def test_handles_litellm_message_objects() -> None:
    messages = [Message(role="user", content="hello")]
    result = add_anthropic_caching(messages, "anthropic/claude-opus-4-1")
    assert _count_cache_blocks(result) == 1
    assert result[0].content[0]["cache_control"] == {"type": "ephemeral"}


def test_total_never_exceeds_four_across_many_messages() -> None:
    messages = [_multimodal_user_message() for _ in range(10)]
    result = add_anthropic_caching(messages, "anthropic/claude-opus-4-1")
    assert _count_cache_blocks(result) == 4


def test_existing_markers_consume_budget_and_are_preserved() -> None:
    marker = {"type": "ephemeral", "ttl": "1h"}
    messages = [
        _multimodal_user_message(),
        _multimodal_user_message(),
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "cached", "cache_control": marker}],
        },
    ]

    result = add_anthropic_caching(messages, "anthropic/claude-opus-4-1")

    assert _count_cache_blocks(result) == 4
    assert _count_cache_blocks([result[0]]) == 1
    assert _count_cache_blocks([result[1]]) == 2
    assert result[2]["content"][0]["cache_control"] == marker


def test_existing_markers_at_cap_prevent_new_markers() -> None:
    messages = [
        {
            "role": "user",
            "content": f"cached {index}",
            "cache_control": {"type": "ephemeral"},
        }
        for index in range(4)
    ]
    messages.append({"role": "user", "content": "new"})

    result = add_anthropic_caching(messages, "anthropic/claude-opus-4-1")

    assert result == messages
    assert result is not messages
    assert _count_cache_blocks(result) == 4


def test_excess_existing_markers_trim_oldest_without_mutating_input() -> None:
    messages = [_multimodal_user_message() for _ in range(3)]
    for item in messages[0]["content"]:
        item["metadata"] = {"cache_control": {"type": "ephemeral"}}
    for message in messages[1:]:
        for item in message["content"]:
            item["cache_control"] = {"type": "ephemeral"}
    original = copy.deepcopy(messages)

    result = add_anthropic_caching(messages, "anthropic/claude-opus-4-1")

    assert _count_cache_blocks(result) == 4
    assert _count_cache_blocks([result[0]]) == 0
    assert _count_cache_blocks([result[1]]) == 2
    assert _count_cache_blocks([result[2]]) == 2
    assert messages == original


@pytest.mark.parametrize(
    "model_name",
    ["", None, 42, False, ["anthropic"]],
    ids=["empty", "none", "integer", "boolean", "list"],
)
def test_invalid_model_names_are_no_ops(model_name: Any) -> None:
    messages = [_multimodal_user_message()]
    original = copy.deepcopy(messages)

    result = add_anthropic_caching(messages, model_name)

    assert result is messages
    assert messages == original


def test_nested_markers_on_dict_and_message_objects_consume_budget() -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "old",
                    "metadata": {"cache_control": {"type": "ephemeral"}},
                }
            ],
        },
        Message.model_construct(
            role="assistant",
            content=[
                {
                    "type": "text",
                    "text": "cached",
                    "metadata": {"cache_control": {"type": "ephemeral"}},
                }
            ],
        ),
        _multimodal_user_message(),
        _multimodal_user_message(),
    ]
    original = copy.deepcopy(messages)

    result = add_anthropic_caching(messages, "anthropic/claude-opus-4-1")

    assert _count_cache_blocks(result) == 4
    assert _count_cache_blocks([result[0]]) == 1
    assert _count_cache_blocks([result[1]]) == 1
    assert _count_cache_blocks([result[2]]) == 0
    assert _count_cache_blocks([result[3]]) == 2
    assert messages == original
