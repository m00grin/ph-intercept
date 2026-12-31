"""Shared stats: one fetch per side, never a stale reply after a toggle.

Driven directly with a controllable fetch and clock, so each race is exact.
"""
import asyncio

import pytest

from core.providers import _SharedStats


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def stats_with(fetch):
    clock = Clock()
    return _SharedStats(fetch, clock), clock


def test_cached_within_ttl_and_fresh_after():
    calls = []

    async def fetch(_c):
        calls.append(1)
        return {"n": len(calls)}
    s, clock = stats_with(fetch)

    async def go():
        a = await s.get(None)
        clock.now += s.TTL - 0.01
        b = await s.get(None)
        clock.now += 0.01
        c = await s.get(None)
        return a, b, c
    assert asyncio.run(go()) == ({"n": 1}, {"n": 1}, {"n": 2})


def test_nothing_is_cached_before_the_first_fetch():
    async def fetch(_c):
        return {"ok": True}
    s, clock = stats_with(fetch)
    clock.now = -1e12   # even at the very start of the clock
    assert asyncio.run(s.get(None)) == {"ok": True}


@pytest.mark.parametrize("toggles", [1, 2, 3])
def test_a_fetch_started_before_a_toggle_is_never_cached(toggles):
    # A slow fetch begins, the user toggles (once or more) mid-fetch, the old reply lands: the next ask must fetch again.
    gate, calls = asyncio.Event(), []

    async def fetch(_c):
        calls.append(1)
        if len(calls) == 1:
            await gate.wait()
            return {"blocking": True}
        return {"blocking": False}
    s, _ = stats_with(fetch)

    async def go():
        s.clear()   # an earlier toggle, so the counter isn't at its starting value
        slow = asyncio.create_task(s.get(None))
        await asyncio.sleep(0)
        for _ in range(toggles):
            s.clear()
        gate.set()
        old = await slow
        new = await s.get(None)
        return old, new
    old, new = asyncio.run(go())
    assert old == {"blocking": True} and new == {"blocking": False} and len(calls) == 2


def test_asks_after_a_toggle_dont_join_the_old_fetch():
    gate, calls = asyncio.Event(), []

    async def fetch(_c):
        calls.append(1)
        if len(calls) == 1:
            await gate.wait()
        return {"call": len(calls)}
    s, _ = stats_with(fetch)

    async def go():
        before = asyncio.create_task(s.get(None))
        await asyncio.sleep(0)
        s.clear()
        after = await s.get(None)
        gate.set()
        return await before, after
    before, after = asyncio.run(go())
    assert after == {"call": 2} and len(calls) == 2


def test_a_failed_fetch_releases_the_slot():
    calls = []

    async def fetch(_c):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return {"ok": True}
    s, _ = stats_with(fetch)

    async def go():
        with pytest.raises(RuntimeError):
            await s.get(None)
        return await s.get(None)
    assert asyncio.run(go()) == {"ok": True}
