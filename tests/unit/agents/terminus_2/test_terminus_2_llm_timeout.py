from unittest.mock import AsyncMock, MagicMock

import pytest

from harbor.agents.terminus_2.terminus_2 import Terminus2
from harbor.llms.base import LLMRequestTimeoutError


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected_attempts"),
    [
        (LLMRequestTimeoutError("request deadline"), 1),
        (RuntimeError("transient failure"), 3),
    ],
)
async def test_query_llm_outer_retry_attempts(error, expected_attempts):
    agent = object.__new__(Terminus2)
    agent.logger = MagicMock()
    agent._llm_call_kwargs = {}
    agent._api_request_times = []
    chat = MagicMock()
    chat.chat = AsyncMock(side_effect=error)

    with pytest.raises(type(error)):
        await agent._query_llm(chat, "prompt")

    assert chat.chat.await_count == expected_attempts
