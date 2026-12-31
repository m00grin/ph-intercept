"""Resource bounds: nothing ph-intercept holds may grow without limit, whatever
the ad-blocker, the network, or the browsers do.

Covered: reply size from the ad-blocker (including one that never ends), live
connections per side, cleanup when a tab closes, slow tabs, Blocky's log growing
faster than it's read, and memory over a long run. Every loop here ends on a
count or a cap, never on "until something happens", and the endless reply is
lazy, so a failure is a fast assertion, not a stuck machine.
"""
import asyncio
import contextlib
import gc
import importlib
import json
import os
import sys
import tracemalloc
from unittest.mock import patch

import httpx
import pytest

from tests.test_contract import SIDES, SIDE_IDS, Side
from tests.test_http_surface import build

MB = 1024 * 1024


@contextlib.contextmanager
def _tracing():
    # Peak counts only what this block allocates, and tracing someone else started (PYTHONTRACEMALLOC) stays on.
    ours = not tracemalloc.is_tracing()
    if ours:
        tracemalloc.start()
    base = tracemalloc.get_traced_memory()[0]
    tracemalloc.reset_peak()
    box = {}
    try:
        yield box
    finally:
        box["peak"] = tracemalloc.get_traced_memory()[1] - base
        if ours:
            tracemalloc.stop()


def _endless(chunk=b"x" * 65536):
    async def body():
        while True:
            yield chunk
    return body()


def _capped(app, handler):
    return httpx.AsyncClient(transport=app._CappedTransport(httpx.MockTransport(handler)))


# ── Replies from the ad-blocker ──────────────────────────────────────────────

def test_the_real_client_is_capped():
    for m in [k for k in sys.modules if k == "app" or k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"PIHOLE_URL": "http://h/api"}, clear=True):
        app = importlib.import_module("app")
    client = app._client(True)
    assert isinstance(client._transport, app._CappedTransport)
    asyncio.run(client.aclose())


def _finite(total, chunk=b"x" * 65536):
    async def body():
        for _ in range(total // len(chunk)):
            yield chunk
    return body()


SHAPES = {
    "endless": lambda: httpx.Response(200, content=_endless()),
    "oversized": lambda: httpx.Response(200, content=_finite(3 * MB)),
    "lying-length": lambda: httpx.Response(200, headers={"Content-Length": "10"}, content=_endless()),
}


@pytest.mark.parametrize("shape", SHAPES)
def test_huge_replies_are_cut_off(shape, tmp_path):
    app = build(tmp_path)
    app._MAX_REPLY = 2 * MB

    async def go():
        async with _capped(app, lambda _r: SHAPES[shape]()) as c:
            with pytest.raises(httpx.ReadError, match="larger than"):
                await asyncio.wait_for(c.get("http://dns.test/api"), 10)
    with _tracing() as t:
        asyncio.run(go())
    peak = t["peak"]
    assert peak < 6 * MB, f"peak {peak / MB:.1f} MB for a 2 MB cap"


def test_normal_replies_pass_untouched(tmp_path):
    app = build(tmp_path)
    body = json.dumps({"queries": [{"domain": f"d{i}.example"} for i in range(5000)]}).encode()

    async def go():
        async with _capped(app, lambda r: httpx.Response(200, content=body)) as c:
            return (await c.get("http://dns.test/api")).content
    assert asyncio.run(go()) == body


@pytest.mark.parametrize("provider,slot", SIDES, ids=SIDE_IDS)
def test_an_endless_reply_never_hangs_a_side(provider, slot, tmp_path):
    # The whole provider surface on a capped client, against a server that streams forever.
    app = build(tmp_path)
    app._MAX_REPLY = 1 * MB
    s = Side(provider, slot, tmp_path)
    inner = s.fake.handler

    def endless(r):
        resp = inner(r)
        return httpx.Response(resp.status_code, headers={"Content-Type": "application/json"}, content=_endless())
    s.client = _capped(app, endless)

    async def go():
        await asyncio.wait_for(s.surface.get_stats(s.client), 15)
        await asyncio.wait_for(s.surface.toggle_blocking(s.client, False, 30), 15)
        await asyncio.wait_for(s.ticks(3), 15)
        await s.client.aclose()
    asyncio.run(go())


# ── Live connections ─────────────────────────────────────────────────────────

def _fake_side():
    clients = set()
    return clients, clients.add, clients.discard, lambda: None


def test_live_connections_are_capped_per_side(tmp_path):
    app = build(tmp_path)
    clients, add, remove, reset = _fake_side()

    async def go():
        streams = []
        for _ in range(app._SSE_MAX):
            r = app._event_stream(type("Req", (), {"cookies": {}})(), 1, add, remove, reset)
            gen = r.body_iterator
            assert await gen.__anext__() == ": ok\n\n"
            streams.append(gen)
        refused = app._event_stream(type("Req", (), {"cookies": {}})(), 1, add, remove, reset)
        assert refused.status_code == 503
        other_side = app._event_stream(type("Req", (), {"cookies": {}})(), 2, add, remove, reset)
        assert other_side.status_code == 200
        await streams.pop().aclose()
        again = app._event_stream(type("Req", (), {"cookies": {}})(), 1, add, remove, reset)
        assert again.status_code == 200
        for g in streams:
            await g.aclose()
        return len(clients), len(app._SSE_OPEN[1])
    assert asyncio.run(go()) == (0, 0)


def test_a_closed_tab_is_forgotten(tmp_path):
    # Through the real ASGI app: connect, read the greeting, disconnect; nothing may stay registered.
    app = build(tmp_path)

    async def one_tab(path):
        sent, done = [], asyncio.Event()
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
                 "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
                 "headers": [(b"host", b"testserver")], "client": ("127.0.0.1", 1), "server": ("testserver", 80)}
        disconnect = asyncio.Event()
        delivered = []

        async def receive():
            # Like uvicorn: the (empty) body once, then nothing until the client goes away.
            if not delivered:
                delivered.append(1)
                return {"type": "http.request", "body": b"", "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(msg):
            sent.append(msg)
            if msg["type"] == "http.response.body" and b": ok" in msg.get("body", b""):
                disconnect.set()
            if msg["type"] == "http.response.body" and not msg.get("more_body", False):
                done.set()
        await asyncio.wait_for(app.app(scope, receive, send), 10)

    async def go():
        for _ in range(50):
            await one_tab("/api/pihole/events")
            await one_tab("/api/pihole2/events")
        return len(app._SSE_OPEN[1]), len(app._SSE_OPEN[2])
    assert asyncio.run(go()) == (0, 0)


@pytest.mark.parametrize("provider,slot", SIDES, ids=SIDE_IDS)
def test_a_tab_that_stops_reading_is_dropped(provider, slot, tmp_path):
    # A frozen tab's queue fills; the side must drop it (sentinel), not buffer forever or stall the others.
    s = Side(provider, slot, tmp_path)

    async def go():
        healthy = await s.connect()
        stuck = asyncio.Queue(maxsize=2)
        s.surface.add_ws_client(stuck)
        got = []
        for i in range(12):
            s.fake.add(f"q{i}.example.com")
            await s.ticks(2)
            got += s.drain(healthy)
        await s.client.aclose()
        return stuck, got
    stuck, got = asyncio.run(go())
    items = []
    while not stuck.empty():
        items.append(stuck.get_nowait())
    assert len(items) <= 2 and None in items, "a stuck tab must get the close sentinel"
    assert len(got) >= 6, f"the healthy tab stalled: {len(got)} events"


# ── Blocky's log growing faster than it's read ──────────────────────────────

def test_blocky_reads_a_bounded_slice_of_a_runaway_log(tmp_path):
    s = Side("blocky", 1, tmp_path)

    async def go():
        q = await s.connect()
        line = "\t".join(["2026-11-22 10:00:00", "10.0.0.9", "pc", "1", "RESOLVED", "flood.example.", "A (1.2.3.4)",
                          "NOERROR", "RESOLVED", "A", "blocky"]) + "\n"
        with open(s.fake.logfile, "a", encoding="utf-8") as f:
            f.write(line * (40 * MB // len(line)))
        with _tracing() as t:
            await s.ticks(2)
        peak = t["peak"]
        await s.client.aclose()
        return peak, s.drain(q)
    peak, events = asyncio.run(go())
    assert peak < 16 * MB, f"read {peak / MB:.1f} MB at once from a 40 MB burst"
    assert 0 < len(events) <= 20 * 3


# ── Memory over a long run ───────────────────────────────────────────────────

@pytest.mark.parametrize("provider,slot", SIDES, ids=SIDE_IDS)
def test_memory_is_flat_on_a_busy_network(provider, slot, tmp_path):
    # A full page of new queries every poll (a very busy network), three open tabs. The warm-up fills every
    # bounded buffer (Technitium's 500 seen entries take 10 polls); after it, what core/ retains must not climb, and no reading tab may be dropped.
    s = Side(provider, slot, tmp_path)
    n = 0

    async def run(tabs, polls):
        nonlocal n
        got = 0
        for _ in range(polls):
            for _ in range(50):
                s.fake.add(f"r{n}.example.com")
                n += 1
            await s.ticks(1)
            for q in tabs:
                events = s.drain(q)
                got += len(events)
            await s.surface.get_stats(s.client)
        return got

    async def go():
        tabs = [await s.connect()] + [asyncio.Queue(maxsize=60) for _ in range(2)]
        for q in tabs[1:]:
            s.surface.add_ws_client(q)
        with _tracing():   # before the warm-up, so a bounded buffer swapping old entries for new nets to zero
            await run(tabs, 20)
            gc.collect()
            before = tracemalloc.take_snapshot()
            got = await run(tabs, 60)
            gc.collect()
            after = tracemalloc.take_snapshot()
        await s.client.aclose()
        grown = sum(st.size_diff for st in after.compare_to(before, "filename") if "/core/" in st.traceback[0].filename)
        return grown, got, [q for q in tabs if not q.empty() and None in list(q._queue)]
    grown, got, dropped = asyncio.run(go())
    assert not dropped, "a tab that was reading got dropped on a busy network"
    assert got >= 3 * 60, f"tabs saw only {got} events over 60 busy polls"
    assert grown < 32 * 1024, f"core/ retained {grown / 1024:.0f} KB more over 60 busy polls"   # one leaked event per query would be ~600 KB
