"""AdGuard Home stats, query-log polling, protection toggle, filter refresh, logout,
warnings, and the second-instance check, exactly. Written from the mutmut survivors of
2026-11-24."""
import asyncio
import json
import logging
import os
import re
import sys
from unittest.mock import patch

import httpx
import pytest

BASE = "http://ag.test/control"
BASE2 = "http://ag2.test/control"


def _fresh(**env):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    base = {"PROVIDER": "adguard", "ADGUARD_URL": BASE, "ADGUARD_USERNAME": "admin", "ADGUARD_PASSWORD": "pw",
            "ADGUARD2_URL": BASE2, "ADGUARD2_USERNAME": "admin2", "ADGUARD2_PASSWORD": "pw2",
            "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    base.update(env)
    with patch.dict(os.environ, base, clear=True):
        import core.adguard as ag
        return ag


class TagAuth(httpx.Auth):
    def auth_flow(self, request):
        request.headers["X-Test-Auth"] = "yes"
        yield request


def client(handler):
    seen = []

    def wrapped(r):
        seen.append(r)
        return handler(r)
    return httpx.AsyncClient(transport=httpx.MockTransport(wrapped), timeout=1.0), seen


def notices():
    return sys.modules["core.notice"]._active


def route(**parts):
    def h(r):
        part = r.url.path.split("/control/", 1)[1]
        v = parts.get(part, {})
        return v(r) if callable(v) else httpx.Response(200, json=v)
    return h


# ── Stats ─────────────────────────────────────────────────────────────────────

def stats(ag, handler, base=BASE):
    c, seen = client(handler)
    return asyncio.run(ag._fetch_stats(c, base, TagAuth())), seen


def test_stats_requests_and_every_field():
    ag = _fresh()
    out, seen = stats(ag, route(
        stats={"num_dns_queries": 200, "num_blocked_filtering": 10, "num_replaced_safebrowsing": 3,
               "num_replaced_parental": 2, "num_replaced_safesearch": 1},
        status={"protection_enabled": False, "protection_disabled_duration": 90500},
        **{"filtering/status": {"filters": [{"rules_count": 5}, {"rules_count": 7}, {}]}}))
    assert out == {"queries": 200, "blocked": 16, "percent": 8.0, "gravity": 12, "blocking": False, "block_timer": 90}
    assert sorted(r.url.path for r in seen) == ["/control/filtering/status", "/control/stats", "/control/status"]
    assert all(r.headers["X-Test-Auth"] == "yes" for r in seen)


def test_stats_defaults():
    ag = _fresh()
    out, _ = stats(ag, route())
    assert out == {"queries": 0, "blocked": 0, "percent": 0.0, "gravity": 0, "blocking": True, "block_timer": None}
    out, _ = stats(ag, route(stats={"num_dns_queries": 3, "num_blocked_filtering": 1},
                             status={"protection_enabled": False}))
    assert out == {"queries": 3, "blocked": 1, "percent": 33.3, "gravity": 0, "blocking": False, "block_timer": None}
    out, _ = stats(ag, route(status={"protection_enabled": True, "protection_disabled_duration": 5000}))
    assert out["block_timer"] is None


def test_stats_warnings_and_failures():
    ag = _fresh()

    def down(r):
        raise httpx.ConnectError("down")
    assert stats(ag, down)[0] is None
    assert notices()["AdGuard"] == f"AdGuard: could not reach {BASE}. Check ADGUARD_URL"
    assert stats(ag, route(stats=lambda r: httpx.Response(401, json={})))[0] is None
    assert notices()["AdGuard"] == "AdGuard: login rejected (HTTP 401). Check ADGUARD_USERNAME and ADGUARD_PASSWORD"
    assert stats(ag, route())[0] is not None and "AdGuard" not in notices()
    assert stats(ag, route(stats=lambda r: httpx.Response(200, content=b"x")))[0] is None
    stats(ag, down, base=BASE2)
    assert notices()["AdGuard 2"] == f"AdGuard 2: could not reach {BASE2}. Check ADGUARD2_URL"


def test_get_stats_and_get_p2_stats_use_their_own_instance():
    ag = _fresh()
    calls = []

    async def fake(c, base, auth):
        calls.append((c, base, auth))
    with patch.object(ag, "_fetch_stats", fake):
        asyncio.run(ag.get_stats("C"))
        asyncio.run(ag.get_p2_stats("C"))
    assert calls == [("C", BASE, ag._p1_auth()), ("C", BASE2, ag._p2_auth())]


# ── Warnings ──────────────────────────────────────────────────────────────────

def test_report_every_branch():
    ag = _fresh()
    assert ag._report("K", BASE, None) is False and notices()["K"] == f"K: could not reach {BASE}. Check ADGUARD_URL"
    assert ag._report("K", BASE2, httpx.Response(403)) is False
    assert notices()["K"] == "K: login rejected (HTTP 403). Check ADGUARD2_USERNAME and ADGUARD2_PASSWORD"
    assert ag._report("K", BASE, httpx.Response(404)) is False
    assert notices()["K"] == (f"K: unexpected HTTP 404 from {BASE}. "
                              "Check ADGUARD_URL points at the control API (ends in /control)")
    assert ag._report("K", BASE, httpx.Response(200)) is True and "K" not in notices()
    ag2 = _fresh(ADGUARD_URL="", BLOCKER_URL="http://ag.test")
    assert ag2._report("K", ag2.ADGUARD_BASE, httpx.Response(404)) is False
    assert notices()["K"].endswith("Check BLOCKER_URL points at the address of your AdGuard Home web interface")


def test_labels_and_settings_names():
    ag = _fresh()
    assert (ag._label(BASE), ag._label(BASE2), ag._label("http://other")) == ("AdGuard", "AdGuard 2", "AdGuard")
    assert (ag._env(BASE), ag._env(BASE2)) == ("ADGUARD", "ADGUARD2")
    same = _fresh(ADGUARD2_URL=BASE)
    assert same._label(BASE) == "AdGuard"


# ── Query-log polling ─────────────────────────────────────────────────────────

T0 = "2026-11-23T05:00:00Z"


def ts(ag, s):
    return ag._parse_time(s)


def tick(ag, handler, last, base=BASE):
    c, seen = client(handler)
    return asyncio.run(ag._poll_tick(c, base, TagAuth(), last)), seen


def log(*rows):
    return route(**{"querylog": {"data": list(rows)}})


def row(t, name="a.example", **kw):
    r = {"time": t, "question": {"name": name}}
    r.update(kw)
    return r


def test_poll_request():
    ag = _fresh()
    _, seen = tick(ag, log(), 0.0)
    (r,) = seen
    assert str(r.url) == f"{BASE}/querylog?limit=20" and r.headers["X-Test-Auth"] == "yes"
    assert r.extensions["timeout"]["read"] == 1.5


def test_poll_errors_keep_the_watermark_and_warn_under_the_query_log_key(caplog):
    ag = _fresh()

    def down(r):
        raise httpx.ConnectError("down")
    with pytest.raises(httpx.TransportError):
        tick(ag, down, 5.0)
    assert notices()["AdGuard query log"] == f"AdGuard query log: could not reach {BASE}. Check ADGUARD_URL"
    with caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        assert tick(ag, route(querylog=lambda r: httpx.Response(401, json={})), 5.0)[0] == (5.0, None)
    assert "query_poller: 401 from AdGuard; check credentials" in [x.getMessage() for x in caplog.records]
    assert notices()["AdGuard query log"].startswith("AdGuard query log: login rejected (HTTP 401)")
    assert tick(ag, route(querylog=lambda r: httpx.Response(500, json={"data": [row(T0)]})), 5.0)[0] == (5.0, None)


def test_poll_watermarks():
    ag = _fresh()
    assert tick(ag, log(), 0.0)[0] == (ag._EMPTY_LOG, None)
    assert tick(ag, log(), 7.0)[0] == (7.0, None)
    t1, t2 = ts(ag, "2026-11-23T05:00:01Z"), ts(ag, "2026-11-23T05:00:02Z")
    assert tick(ag, log(row("2026-11-23T05:00:01Z"), row("2026-11-23T05:00:02Z")), 0.0)[0] == (t2, None)
    assert tick(ag, log(row("2026-11-23T05:00:01Z")), t1)[0] == (t1, None)
    assert tick(ag, log(row("2026-11-23T05:00:01Z"), row("2026-11-23T05:00:02Z"), {"question": {"name": "x"}}),
                t1)[0][0] == t2


def test_poll_every_event_field():
    ag = _fresh()
    rows = [
        row("2026-11-23T05:00:01Z", "blocked.example", reason="FilteredBlackList", cached=True,
            client="10.0.0.1", client_info={"name": "pc"}),
        row("2026-11-23T05:00:02Z", "cache.example", reason="NotFilteredNotFound", cached=True, client="10.0.0.2"),
        row("2026-11-23T05:00:03Z", "up.example", client="10.0.0.3", client_info={}),
        {"time": "2026-11-23T05:00:04Z", "question": {}},
        {"time": "2026-11-23T05:00:05Z", "question": {"name": "z.example"}, "reason": "FilteredParental"},
    ]
    (wm, events), _ = tick(ag, log(*rows), 1.0)
    assert wm == ts(ag, "2026-11-23T05:00:05Z")
    assert events == [
        {"domain": "blocked.example", "status": "blocked", "source": "blocked", "client": "pc"},
        {"domain": "cache.example", "status": "allowed", "source": "cache", "client": "10.0.0.2"},
        {"domain": "up.example", "status": "allowed", "source": "upstream", "client": "10.0.0.3"},
        {"domain": "unknown", "status": "allowed", "source": "upstream", "client": ""},
        {"domain": "z.example", "status": "blocked", "source": "blocked", "client": ""},
    ]


def test_poll_hide_client_cap_and_ignore_lists():
    # The real client goes on to core.fanout, which applies HIDE_CLIENT per browser.
    ag = _fresh()
    (_, events), _ = tick(ag, log(row(T0, client="10.0.0.1")), 1.0)
    assert events[0]["client"] == "10.0.0.1"
    ag = _fresh()
    rows = [row(f"2026-11-23T05:00:{i:02d}Z", f"d{i}") for i in range(25)]
    (wm, events), _ = tick(ag, log(*rows), 1.0)
    assert [e["domain"] for e in events] == [f"d{i}" for i in range(20)] and wm == ts(ag, "2026-11-23T05:00:24Z")
    for base, side in ((BASE, 1), (BASE2, 2)):
        ag = _fresh()
        ag._IGNORE[side] = ([re.compile(r"^skip\.")], [re.compile(r"^tv$"), re.compile(r"^10\.0\.0\.9$"), re.compile("^$")])
        ag._IGNORE[3 - side] = ([re.compile(".")], [re.compile(".")])
        rows = [row("2026-11-23T05:00:01Z", "skip.example"),
                row("2026-11-23T05:00:02Z", "by-name", client="10.0.0.1", client_info={"name": "tv"}),
                row("2026-11-23T05:00:03Z", "by-ip", client="10.0.0.9", client_info={"name": "laptop"}),
                row("2026-11-23T05:00:04Z", "kept", client="10.0.0.2"),
                row("2026-11-23T05:00:05Z", "kept-blank")]
        (_, events), _ = tick(ag, log(*rows), 1.0, base=base)
        assert [e["domain"] for e in events] == ["kept", "kept-blank"], side


SIDES = {1: ("query_poller", "_adguard_ws_clients", "_adguard_last_q_time", BASE, "_p1_auth"),
         2: ("query_p2_poller", "_adguard2_ws_clients", "_adguard2_last_q_time", BASE2, "_p2_auth")}


@pytest.mark.parametrize("side", [1, 2])
def test_pollers(side, caplog):
    ag = _fresh()
    name, clients, last, base, auth = SIDES[side]
    results = [(3.0, [{"domain": "a"}]), (4.0, []), ValueError("boom"), (5.0, None)]
    calls, sleeps, sent = [], [], []
    watchers = getattr(ag, clients)

    async def fake_tick(c, b, a, wm):
        calls.append((c, b, a, wm))
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    async def fake_bcast(events, cl):
        sent.append((events, cl))

    real_sleep = asyncio.sleep

    async def fake_sleep(d):
        sleeps.append(d)
        if len(sleeps) == 1:
            return
        watchers.add("w")
        if not results:
            raise asyncio.CancelledError
        await real_sleep(0)

    async def main():
        with patch.object(ag, "_poll_tick", fake_tick), patch.object(ag, "_broadcast", fake_bcast), \
                patch("asyncio.sleep", fake_sleep):
            with pytest.raises(asyncio.CancelledError):
                await getattr(ag, name)("C")
    with caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        asyncio.run(main())
    assert set(sleeps) == {0.5} and len(sleeps) == 6
    assert [x[3] for x in calls] == [0.0, 3.0, 4.0, 4.0]
    assert all(x[0] == "C" and x[1] == base and x[2] is getattr(ag, auth)() for x in calls)
    assert sent == [([{"domain": "a"}], watchers)]
    assert getattr(ag, last) == 5.0
    msgs = [x for x in caplog.records if x.getMessage() == f"{name} tick error"]
    assert len(msgs) == 1 and msgs[0].exc_info[0] is ValueError


# ── Protection toggle and filter refresh ──────────────────────────────────────

def test_post_protection_requests_and_replies():
    ag = _fresh()
    c, seen = client(lambda r: httpx.Response(200))
    assert asyncio.run(ag._post_protection(c, BASE, TagAuth(), False, 30)) == {"blocking": False}
    (r,) = seen
    assert r.method == "POST" and str(r.url) == f"{BASE}/protection" and r.headers["X-Test-Auth"] == "yes"
    assert json.loads(r.content) == {"enabled": False, "duration": 30000}
    assert r.headers["Content-Type"] == "application/json"
    for enable, timer in ((True, 30), (False, None), (False, 0), (False, -5)):
        c, seen = client(lambda r: httpx.Response(204))
        assert asyncio.run(ag._post_protection(c, BASE, TagAuth(), enable, timer)) == {"blocking": enable}
        assert json.loads(seen[0].content)["duration"] == 0
    for status, err in ((401, "auth failed"), (500, "status 500"), (202, "status 202")):
        c, _ = client(lambda r, s=status: httpx.Response(s))
        assert asyncio.run(ag._post_protection(c, BASE, TagAuth(), True)) == {"error": err}


@pytest.mark.parametrize("side", [1, 2])
def test_toggle_schedules_and_cancels_the_re_enable(side, caplog):
    ag = _fresh()
    fn = ag.toggle_blocking if side == 1 else ag.toggle_p2_blocking
    task_attr = "_reenable_task" if side == 1 else "_reenable2_task"
    base, auth = (BASE, ag._p1_auth()) if side == 1 else (BASE2, ag._p2_auth())
    posts, scheduled = [], []

    async def fake_post(c, b, a, enable, timer=None):
        posts.append((c, b, a, enable, timer))
        return {"blocking": enable}

    async def fake_reenable(c, b, a, delay):
        scheduled.append((c, b, a, delay))
        await asyncio.sleep(3600)

    async def main():
        with patch.object(ag, "_post_protection", fake_post), patch.object(ag, "_reenable_after", fake_reenable):
            assert await fn("C", False, 30) == {"blocking": False}
            await asyncio.sleep(0)
            first = getattr(ag, task_attr)
            assert first is not None and scheduled == [("C", base, auth, 30)]
            assert await fn("C", True) == {"blocking": True}
            await asyncio.sleep(0)
            assert first.cancelled() and getattr(ag, task_attr) is None
            for enable, timer in ((False, None), (False, 0), (True, 30)):
                await fn("C", enable, timer)
                assert getattr(ag, task_attr) is None
    asyncio.run(main())
    assert posts[0] == ("C", base, auth, False, 30)


@pytest.mark.parametrize("side", [1, 2])
def test_toggle_errors(side, caplog):
    ag = _fresh()
    fn = ag.toggle_blocking if side == 1 else ag.toggle_p2_blocking
    name = "toggle_blocking" if side == 1 else "toggle_p2_blocking"

    async def err(*a, **k):
        return {"error": "auth failed"}

    async def boom(*a, **k):
        raise RuntimeError("boom")
    with patch.object(ag, "_post_protection", err):
        assert asyncio.run(fn("C", False, 30)) == {"error": "auth failed"}
    with patch.object(ag, "_post_protection", boom), caplog.at_level(logging.ERROR, logger="ph-intercept"):
        assert asyncio.run(fn("C", True)) == {"error": "internal error"}
    assert [x.getMessage() for x in caplog.records if x.name == "ph-intercept"] == [f"{name} failed"]


def test_reenable_after(caplog):
    ag = _fresh()
    slept = []

    async def fake_sleep(d):
        slept.append(d)
    c, seen = client(lambda r: httpx.Response(200))
    with patch("asyncio.sleep", fake_sleep):
        asyncio.run(ag._reenable_after(c, BASE, TagAuth(), 45))
    (r,) = seen
    assert slept == [45] and str(r.url) == f"{BASE}/protection" and r.method == "POST"
    assert json.loads(r.content) == {"enabled": True, "duration": 0}
    assert r.headers["Content-Type"] == "application/json" and r.headers["X-Test-Auth"] == "yes"

    def down(r):
        raise httpx.ConnectError("down")
    c, _ = client(down)
    with patch("asyncio.sleep", fake_sleep), caplog.at_level(logging.ERROR, logger="ph-intercept"):
        asyncio.run(ag._reenable_after(c, BASE, TagAuth(), 1))
    assert [x.getMessage() for x in caplog.records if x.name == "ph-intercept"] == ["scheduled re-enable failed"]


def test_filter_refresh(caplog):
    ag = _fresh()
    c, seen = client(lambda r: httpx.Response(200))
    assert asyncio.run(ag._do_filter_update(c, BASE, TagAuth())) == {"ok": True}
    (r,) = seen
    assert r.method == "POST" and str(r.url) == f"{BASE}/filtering/refresh"
    assert json.loads(r.content) == {"whitelist": False} and r.headers["Content-Type"] == "application/json"
    assert r.headers["X-Test-Auth"] == "yes" and r.extensions["timeout"]["read"] == 10.0
    for status, out in ((204, {"ok": True}), (401, {"error": "auth failed"}), (202, {"error": "status 202"})):
        c, _ = client(lambda r, s=status: httpx.Response(s))
        assert asyncio.run(ag._do_filter_update(c, BASE, TagAuth())) == out

    def slow(r):
        raise httpx.ReadTimeout("slow")

    def boom(r):
        raise RuntimeError("boom")
    assert asyncio.run(ag._do_filter_update(client(slow)[0], BASE, TagAuth())) == {"error": "timeout"}
    with caplog.at_level(logging.ERROR, logger="ph-intercept"):
        assert asyncio.run(ag._do_filter_update(client(boom)[0], BASE, TagAuth())) == {"error": "internal error"}
    assert [x.getMessage() for x in caplog.records if x.name == "ph-intercept"] == ["trigger_filter_update failed"]
    calls = []

    async def fake(c, b, a):
        calls.append((c, b, a))
    with patch.object(ag, "_do_filter_update", fake):
        asyncio.run(ag.trigger_filter_update("C"))
        asyncio.run(ag.trigger_p2_gravity_update("C"))
    assert calls == [("C", BASE, ag._p1_auth()), ("C", BASE2, ag._p2_auth())]


# ── Logout ────────────────────────────────────────────────────────────────────

def test_logout_both_sides():
    ag = _fresh()
    ag._p1_auth().cookie, ag._p2_auth().cookie = "c1", "c2"
    c, seen = client(lambda r: httpx.Response(200))
    asyncio.run(ag.drop_session(c))
    asyncio.run(ag.drop_p2_session(c))
    assert [(str(r.url), r.headers["Cookie"], r.extensions["timeout"]["read"]) for r in seen] == [
        (f"{BASE}/logout", "agh_session=c1", 1.5), (f"{BASE2}/logout", "agh_session=c2", 1.5)]
    assert ag._p1_auth().cookie is None and ag._p2_auth().cookie is None
    asyncio.run(ag.drop_session(c))
    assert len(seen) == 2


# ── Second instance check ─────────────────────────────────────────────────────

def test_p2_check():
    def run(handler, **env):
        ag = _fresh(**env)
        c, seen = client(handler)
        return asyncio.run(ag.p2_config_error(c)), seen
    err, seen = run(lambda r: httpx.Response(200))
    (r,) = seen
    assert err is None and str(r.url) == f"{BASE2}/status" and r.extensions["timeout"]["read"] == 10.0
    assert r.headers["Authorization"] == "Basic " + __import__("base64").b64encode(b"admin2:pw2").decode()
    assert run(lambda r: httpx.Response(200), ADGUARD2_URL="https://ag2.test/control")[0] is None
    assert run(lambda r: httpx.Response(200), ADGUARD2_URL="ftp://ag2.test")[0] == \
        "ADGUARD2_URL must start with http:// or https://"
    assert run(lambda r: httpx.Response(401))[0] == \
        "AdGuard 2 authentication failed. Check ADGUARD2_USERNAME and ADGUARD2_PASSWORD"
    assert run(lambda r: httpx.Response(500))[0] == "Could not reach AdGuard 2. Check ADGUARD2_URL"


# ── Second pass on the survivors ──────────────────────────────────────────────

def test_second_instance_warnings_name_its_own_settings():
    ag = _fresh()
    stats(ag, route(stats=lambda r: httpx.Response(401, json={})), base=BASE2)
    assert notices()["AdGuard 2"].endswith("Check ADGUARD2_USERNAME and ADGUARD2_PASSWORD")
    stats(ag, route(), base=BASE2)
    assert "AdGuard 2" not in notices()
    tick(ag, route(querylog=lambda r: httpx.Response(401, json={})), 5.0, base=BASE2)
    assert notices()["AdGuard 2 query log"].endswith("Check ADGUARD2_USERNAME and ADGUARD2_PASSWORD")
    ag = _fresh(ADGUARD2_URL="", BLOCKER2_URL="http://ag2.test")
    assert ag._report("K", ag.ADGUARD2_BASE, httpx.Response(404)) is False
    assert notices()["K"].endswith("Check BLOCKER2_URL points at the address of your AdGuard Home web interface")


def test_stats_edge_values():
    ag = _fresh()
    out, _ = stats(ag, route(stats={"num_dns_queries": 1, "num_blocked_filtering": 1}))
    assert out["percent"] == 100.0
    out, _ = stats(ag, route(status={"protection_enabled": False, "protection_disabled_duration": -5}))
    assert out["block_timer"] is None
    out, _ = stats(ag, route(status={"protection_enabled": False, "protection_disabled_duration": 1}))
    assert out["block_timer"] == 0


def test_poll_row_without_a_question():
    ag = _fresh()
    (_, events), _ = tick(ag, log({"time": "2026-11-23T05:00:01Z"}), 1.0)
    assert [e["domain"] for e in events] == ["unknown"]


def test_one_second_timers():
    ag = _fresh()
    c, seen = client(lambda r: httpx.Response(200))
    asyncio.run(ag._post_protection(c, BASE, TagAuth(), False, 1))
    assert json.loads(seen[0].content)["duration"] == 1000
    scheduled = []

    async def fake_post(*a, **k):
        return {"blocking": False}

    async def fake_reenable(c, b, a, delay):
        scheduled.append(delay)

    async def main():
        with patch.object(ag, "_post_protection", fake_post), patch.object(ag, "_reenable_after", fake_reenable):
            await ag.toggle_blocking("C", False, 1)
            await asyncio.sleep(0)
    asyncio.run(main())
    assert scheduled == [1]


@pytest.mark.parametrize("side", [1, 2])
def test_a_failed_toggle_schedules_nothing(side):
    ag = _fresh()
    fn = ag.toggle_blocking if side == 1 else ag.toggle_p2_blocking

    async def err(*a, **k):
        return {"error": "auth failed"}

    async def main():
        with patch.object(ag, "_post_protection", err):
            await fn("C", False, 30)
            return getattr(ag, "_reenable_task" if side == 1 else "_reenable2_task")
    assert asyncio.run(main()) is None


def test_p2_check_unreachable():
    ag = _fresh()

    def down(r):
        raise httpx.ConnectError("down")
    c, _ = client(down)
    assert asyncio.run(ag.p2_config_error(c)) == "Could not reach AdGuard 2. Check ADGUARD2_URL"
