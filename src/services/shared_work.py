"""Requests that arrive together share one piece of work (v1.122.1)."""
import asyncio
from typing import Any, Awaitable, Callable, Optional


class SharedWork:
    """
    Runs `work` once for all the callers that wait for it at the same time.

    Nothing is kept once it is done, so the next caller gets fresh figures. The callers get the same
    object, so they must not change it.
    """

    def __init__(self, work: Callable[[], Awaitable[Any]]):
        self._work = work
        self._running: Optional[asyncio.Task] = None

    async def get(self) -> Any:
        if self._running is None:
            self._running = asyncio.ensure_future(self._work())
            self._running.add_done_callback(self._finished)
        # Shielded: one caller that hangs up must not cancel the work for the others
        return await asyncio.shield(self._running)

    def _finished(self, task: asyncio.Task) -> None:
        self._running = None
