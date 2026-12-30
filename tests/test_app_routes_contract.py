"""app.py routes and plumbing, exactly: which client each route uses, timers, the 2-player
guards, live-event streams, body limits, the reply cap, and the last startup-report
details. Written from the second mutmut pass of 2026-11-24."""
import asyncio
import importlib
import json
import logging
import os
import sys
from unittest.mock import patch

import httpx
import pytest
from starlette.testclient import TestClient

from core import banner as B

P1 = {"PROVIDER": "pihole", "PIHOLE_URL": "http://p/api", "PIHOLE_PASSWORD": "x"}
P2 = {**P1, "PIHOLE2_URL": "http://p2/api", "PIHOLE2_PASSWORD": "y"}


def fresh(env):
    for m in [k for k in sys.modules if k.startswith("core") or k == "app"]:
        del sys.modules[m]
    base = {"RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    base.update(env)
    with patch.dict(os.environ, base, clear=True):
        return importlib.import_module("app")


def tc(app):
    return TestClient(app.app, raise_server_exceptions=False)


def recorder():
    calls = []

    async def fn(*a):
        calls.append(a)
        return {"ok": True}
    return fn, calls


# ── Routes use their own side's client ───────────────────────────────────────

def test_toggles_and_updates_use_the_right_client_and_timer():
    app = fresh(P2)
    app._http_client, app._http_client2 = "C1", "C2"
    t1, c1 = recorder()
    t2, c2 = recorder()
    g1, cg1 = recorder()
    g2, cg2 = recorder()
    with patch.object(app, "toggle_blocking", t1), patch.object(app, "toggle_p2_blocking", t2), \
            patch.object(app, "trigger_filter_update", g1), patch.object(app, "trigger_p2_gravity_update", g2):
        c = tc(app)
        for url in ("/api/pihole/toggle", "/api/pihole2/toggle"):
            c.post(url, json={"enable": False, "timer": 1})
            c.post(url, json={"timer": 0})
            c.post(url, json={"enable": False, "timer": "x"})
        c.post("/api/pihole/gravity-update")
        c.post("/api/pihole2/gravity-update")
    assert c1 == [("C1", False, 1), ("C1", True, None), ("C1", False, None)]
    assert c2 == [("C2", False, 1), ("C2", True, None), ("C2", False, None)]
    assert cg1 == [("C1",)] and cg2 == [("C2",)]


def test_second_side_routes_need_its_client():
    app = fresh(P2)
    app._http_client2 = None
    c = tc(app)
    for url in ("/api/pihole2/toggle", "/api/pihole2/gravity-update"):
        r = c.post(url, json={})
        assert (r.status_code, r.json()) == (400, {"error": "not configured"})
    assert c.get("/api/pihole2/stats").json() == {}


def test_second_side_routes_without_a_second_side():
    app = fresh(P1)
    app._http_client2 = "C2"
    c = tc(app)
    r = c.get("/api/pihole2/scan?domain=a")
    assert (r.status_code, r.json()) == (400, {"error": "not configured"})
    r = c.get("/api/pihole2/events")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream") and r.text == ""


def test_p1_stats_report_the_detected_provider():
    app = fresh({"BLOCKER_URL": "http://h"})
    app._P1.bind("blocky")

    async def none(c):
        return None
    with patch.object(app, "get_stats", none):
        assert tc(app).get("/api/pihole/stats").json() == {"provider": "blocky"}


# ── Live events ───────────────────────────────────────────────────────────────

def test_event_stream_framing_and_cleanup():
    app = fresh(P1)
    log = []
    holder = {}

    def add(q):
        log.append("add")
        holder["q"] = q

    async def main():
        resp = app._event_stream(type("Req", (), {"cookies": {}})(), 1, add, lambda q: log.append("remove"), lambda: log.append("reset"))
        assert resp.media_type == "text/event-stream"
        assert resp.headers["X-Accel-Buffering"] == "no" and resp.headers["Cache-Control"] == "no-cache"
        it = resp.body_iterator
        assert await it.__anext__() == ": ok\n\n"
        assert len(app._SSE_OPEN[1]) == 1 and not app._SSE_OPEN[2]
        holder["q"].put_nowait('[{"d": 1}]')
        assert await it.__anext__() == 'data: [{"d": 1}]\n\n'
        assert holder["q"].maxsize == 60
        holder["q"].put_nowait(None)
        with pytest.raises(StopAsyncIteration):
            await it.__anext__()
        assert not app._SSE_OPEN[1]
    asyncio.run(main())
    assert log == ["add", "reset", "remove"]


def test_event_stream_limit():
    app = fresh(P1)
    app._SSE_OPEN[1].update(object() for _ in range(app._SSE_MAX))
    r = app._event_stream(type("Req", (), {"cookies": {}})(), 1, None, None, None)
    assert r.status_code == 503 and json.loads(r.body) == {"error": "too many live connections"}
    assert app._event_stream(type("Req", (), {"cookies": {}})(), 2, None, None, None).status_code == 200


def test_pihole_events_uses_side_one():
    app = fresh(P1)
    seen = []
    with patch.object(app, "_event_stream", lambda *a: seen.append(a) or app.JSONResponse({})):
        tc(app).get("/api/pihole/events")
    assert [a[1:] for a in seen] == [(1, app.add_ws_client, app.remove_ws_client, app.reset_watermark)]


# ── 2-player mode ─────────────────────────────────────────────────────────────

def test_set_mode_errors(tmp_path):
    app = fresh(P2)
    import core.multiplayer as mp
    mp._SESSION_FILE = tmp_path / "s"
    c = tc(app)
    r = c.post("/api/2p/mode", json={})
    assert (r.status_code, r.json()) == (400, {"error": "invalid mode: ''"})

    async def bad():
        return "nope"
    with patch.object(app, "_p2_config_error", bad):
        r = c.post("/api/2p/mode", json={"mode": "local"})
    assert (r.status_code, r.json()) == (400, {"error": "nope"})


def test_p2_validate():
    app = fresh({"BLOCKER_URL": "http://h", "BLOCKER2_URL": "http://h2"})
    assert asyncio.run(app._p2_validate("C")) == "Player 2 isn't ready: waiting for the ad-blocker"
    app._P2.fail("boom")
    assert asyncio.run(app._p2_validate("C")) == "Player 2 isn't ready: boom"
    app._P2.bind("blocky")
    seen = []

    def pick(provider):
        seen.append(provider)

        async def check(c):
            return f"checked {c}"
        return check
    with patch.object(app, "p2_config_error", pick):
        assert asyncio.run(app._p2_validate("C")) == "checked C"
        app2 = fresh(P1)
        with patch.object(app2, "p2_config_error", pick):
            asyncio.run(app2._p2_validate("C"))
    assert seen == ["blocky", "pihole"]


# ── Waiting for a side ────────────────────────────────────────────────────────

def test_await_settled_only_waits_for_an_undecided_slot():
    app = fresh({"BLOCKER_URL": "http://h"})
    waits = []

    async def fake_wait_for(aw, timeout):
        waits.append(timeout)
        aw.close()
        raise TimeoutError
    with patch.object(app.asyncio, "wait_for", fake_wait_for):
        asyncio.run(app._await_settled(app._P1, 2.5))
        app._P1.fail("x")
        asyncio.run(app._await_settled(app._P1))
        app._P1.error = None
        app._P1.bind("blocky")
        asyncio.run(app._await_settled(app._P1))
        asyncio.run(app._await_settled(None))
    assert waits == [2.5]


def test_after_p1_waits_five_seconds():
    app = fresh(P1)
    waits, ran = [], []

    async def fake_wait_for(aw, timeout):
        waits.append(timeout)
        aw.close()
        raise TimeoutError
    with patch.object(app.asyncio, "wait_for", fake_wait_for):
        asyncio.run(app._after_p1(lambda: ran.append(1)))
    assert waits == [5.0] and ran == [1]


# ── Limits ────────────────────────────────────────────────────────────────────

def test_body_limits_at_the_edge():
    app = fresh(P1)
    t, calls = recorder()
    pad = app._MAX_BODY - len('{"enable": false, "x": ""}')
    body = json.dumps({"enable": False, "x": "a" * pad}, separators=(", ", ": ")).encode()
    assert len(body) == app._MAX_BODY
    with patch.object(app, "toggle_blocking", t):
        c = tc(app)
        assert c.post("/api/pihole/toggle", content=body, headers={"content-type": "application/json"}).status_code == 200
        r = c.post("/api/pihole/toggle", content=b"{}", headers={"content-length": "abc"})
        assert r.status_code == 413
    assert len(calls) == 1


def test_reply_cap():
    app = fresh(P1)
    mb = b"x" * (1024 * 1024)

    class Src(httpx.AsyncByteStream):
        def __init__(self, n, extra=b""):
            self.n, self.extra = n, extra

        async def __aiter__(self):
            for _ in range(self.n):
                yield mb
            if self.extra:
                yield self.extra

    async def drain(stream):
        total = 0
        async for chunk in app._CappedStream(stream):
            total += len(chunk)
        return total
    assert asyncio.run(drain(Src(64))) == 64 * 1024 * 1024
    with pytest.raises(httpx.ReadError) as e:
        asyncio.run(drain(Src(64, b"y")))
    assert str(e.value) == "reply larger than 64 MB"


def test_dashboard_override_and_fallback():
    app = fresh({"BLOCKER_URL": "http://h:3000", "BLOCKER_TYPE": "adguard", "BLOCKER_DASHBOARD": "http://mine",
                 "BLOCKER2_DASHBOARD": "http://other", "BLOCKER2_URL": "http://h2"})
    assert app._p1_settings("adguard")[0] == "http://mine"
    app = fresh(P1)
    assert app._p1_settings("bogus") == app._p1_settings("pihole")


# ── Startup report details ────────────────────────────────────────────────────

def settle(app, slot, answers):
    seq, sleeps = list(answers), []

    async def fake_identify(client, root):
        return seq.pop(0)

    async def fake_sleep(d):
        sleeps.append(d)
    with patch.object(app, "identify", fake_identify), patch.object(app.asyncio, "sleep", fake_sleep), \
            patch.object(app, "_monotonic", lambda: 1000.0 + sum(sleeps)), patch.object(app, "_COLOR", True):
        asyncio.run(app._settle(slot, None))


@pytest.fixture
def info(caplog):
    caplog.set_level(logging.INFO, logger="ph-intercept")
    return caplog


def msgs(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "ph-intercept"]


def test_slot_one_messages_name_slot_one(info):
    cases = [
        ({"BLOCKER_URL": "https://h", "BLOCKER_TYPE": "pihole"}, [("blocky", "")],
         "BLOCKER_TYPE says pihole, but https://h answers like Blocky"),
        ({"BLOCKER_URL": "https://h"}, [(None, "certificate")],
         "https://h has an HTTPS certificate this container doesn't trust. For a self-signed certificate, "
         "set BLOCKER_VERIFY_SSL to false"),
        ({"BLOCKER_URL": "https://h"}, [(None, "weird")],
         "could not tell which ad-blocker is at https://h: weird. Check BLOCKER_URL, or set BLOCKER_TYPE"),
    ]
    for env, answers, msg in cases:
        info.clear()
        app = fresh(env)
        settle(app, 1, answers)
        assert msgs(info) == [B.problem(1, f"not started: {msg}", True)]


def test_waiting_marks_player_one_as_spoken(info):
    app = fresh({"BLOCKER_URL": "http://h"})
    seen = []

    async def watch():
        seen.append(app._P1_SPOKE.is_set())
    settle(app, 1, [(None, "unreachable"), ("blocky", "")])
    assert app._P1_SPOKE.is_set()
    app = fresh({"BLOCKER_URL": "http://h"})
    with patch.object(app, "_report_side", lambda *a: None):
        settle(app, 1, [(None, "unreachable"), ("blocky", "")])
    assert app._P1_SPOKE.is_set()


def test_a_typed_side_that_waited_for_setup_has_no_status(info):
    app = fresh({"BLOCKER_URL": "http://h:3000", "BLOCKER_TYPE": "adguard", "BLOCKER_USERNAME": "u",
                 "BLOCKER_PASSWORD": "p"})
    settle(app, 1, [(None, "adguard-setup"), (None, "unreachable")])
    assert B.side(1, "AdGuard Home", "http://h:3000/control", "", color=True) in msgs(info)


def test_mirrored_side_two_gets_its_dashboard(info):
    app = fresh({"BLOCKER_URL": "http://h:5380", "BLOCKER_TOKEN": "t", "TECHNITIUM2_URL": "http://t2:5380"})
    settle(app, 1, [("technitium", "")])
    assert app._P2_DASHBOARD == "http://t2:5380/"


def test_report_side_default_url_and_missing_second_provider(info):
    app = fresh({"PROVIDER": "pihole", "PIHOLE_PASSWORD": "x"})
    with patch.object(app, "_COLOR", True):
        app._report_side(1)
    assert msgs(info)[0] == B.side(1, "Pi-hole", "(default)", "", color=True)
    assert app._side_provider(2) == "pihole"
    app = fresh({"BLOCKER_URL": "http://h"})
    assert app._side_provider(2) == ""
