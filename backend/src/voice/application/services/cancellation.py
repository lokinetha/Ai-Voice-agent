"""
Helper for steps that must not be cut in half when their task is cancelled.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any


async def finish_even_if_cancelled[T](step: Coroutine[Any, Any, T]) -> T:
    """Await ``step``; a cancellation takes effect only after it has completed."""
    task = asyncio.ensure_future(step)
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError as exc:
            cancelled = exc  # may arrive repeatedly, e.g. from an anyio cancel scope
    if cancelled is not None:
        if not task.cancelled():
            task.exception()  # mark a failure as seen: the cancellation takes precedence
        raise cancelled
    return task.result()
