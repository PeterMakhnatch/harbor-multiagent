"""Keep cancellation visible to task groups and timeout scopes."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import NoReturn


def raise_cleanup_error(
    message: str, original: BaseException, cleanup: BaseException
) -> NoReturn:
    if isinstance(original, asyncio.CancelledError):
        raise original from cleanup
    if isinstance(cleanup, asyncio.CancelledError):
        raise cleanup from original
    raise BaseExceptionGroup(message, [original, cleanup]) from None


class InfrastructureTimeout(RuntimeError):
    """An SBX operation expired independently of Harbor's phase deadline."""


def validate_timeout(seconds: float | None) -> None:
    if seconds is None:
        return
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise TypeError("Invalid SBX timeout")
    if not 0 <= seconds <= 2**31 - 1:
        raise ValueError("SBX timeout must be finite and nonnegative (max 2147483647s)")


@asynccontextmanager
async def operation_timeout(
    seconds: float | None, operation: str
) -> AsyncIterator[None]:
    validate_timeout(seconds)
    scope = asyncio.timeout(seconds)
    try:
        async with scope:
            yield
    except TimeoutError as error:
        if scope.expired():
            raise InfrastructureTimeout(
                f"SBX {operation} exceeded its {seconds:g}s budget"
            ) from error
        raise


async def settle[T](worker: asyncio.Task[T]) -> T:
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError as cancelled:
        try:
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
            worker.result()
        except Exception as error:
            raise_cleanup_error(
                "Operation cancelled and worker failed", cancelled, error
            )
        raise
