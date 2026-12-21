from unittest.mock import AsyncMock

import pytest
from daytona.common.errors import (
    DaytonaAuthenticationError,
    DaytonaForbiddenError,
    DaytonaNotFoundError,
)
from tenacity import retry, wait_none

from harbor.environments.daytona.utils import SNAPSHOT_CREATE_RETRY, SNAPSHOT_GET_RETRY


@pytest.mark.parametrize(
    ("predicate", "failure"),
    [
        (SNAPSHOT_GET_RETRY, DaytonaNotFoundError("snapshot missing")),
        (SNAPSHOT_GET_RETRY, DaytonaAuthenticationError("unauthenticated")),
        (SNAPSHOT_CREATE_RETRY, DaytonaForbiddenError("not permitted")),
        (SNAPSHOT_CREATE_RETRY, ValueError("invalid input")),
        (SNAPSHOT_CREATE_RETRY, FileNotFoundError("missing context file")),
        (SNAPSHOT_CREATE_RETRY, PermissionError("unreadable context")),
    ],
)
async def test_permanent_failures_do_not_repeat_daytona_request(predicate, failure):
    request = AsyncMock(side_effect=failure)

    @retry(retry=predicate, wait=wait_none(), reraise=True)
    async def call():
        await request()

    with pytest.raises(type(failure)) as raised:
        await call()

    assert raised.value is failure
    request.assert_awaited_once()
