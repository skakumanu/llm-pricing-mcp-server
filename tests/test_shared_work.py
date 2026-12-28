"""Requests that arrive together share one build of the price list (v1.122.1)."""
import asyncio

import pytest

from src.services.shared_work import SharedWork


def _counting(fail=False):
    calls = []

    async def work():
        calls.append(1)
        await asyncio.sleep(0.02)
        if fail:
            raise ValueError("no prices")
        return [len(calls)]

    return SharedWork(work), calls


async def test_callers_at_the_same_time_share_one_run_and_the_next_gets_a_fresh_one():
    shared, calls = _counting()
    assert await asyncio.gather(*[shared.get() for _ in range(6)]) == [[1]] * 6
    assert await shared.get() == [2] and len(calls) == 2


async def test_a_caller_that_hangs_up_does_not_stop_the_others():
    shared, calls = _counting()
    gone, waiting = asyncio.ensure_future(shared.get()), asyncio.ensure_future(shared.get())
    await asyncio.sleep(0)
    gone.cancel()
    assert await waiting == [1] and len(calls) == 1


async def test_a_failure_reaches_every_caller_and_is_not_kept():
    shared, calls = _counting(fail=True)
    assert [type(e) for e in await asyncio.gather(shared.get(), shared.get(), return_exceptions=True)] == [ValueError] * 2
    with pytest.raises(ValueError):
        await shared.get()
    assert len(calls) == 2
