"""Technitium, exactly: messages, login and back-off, the API call wrapper, stats, the
blocking toggle, the query log, the second-instance check, and the scan. Written from
the mutmut survivors of 2026-11-24."""
import asyncio
import json
import logging
import os
import re
import sys
from urllib.parse import parse_qs
from unittest.mock import patch

import httpx
import pytest

BASE = "http://t.test"


def _fresh(**env):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    base = {"PROVIDER": "technitium", "TECHNITIUM_URL": BASE, "TECHNITIUM_TOKEN": "",
            "TECHNITIUM_USER": "admin", "TECHNITIUM_PASSWORD": "pw",
            "TECHNITIUM2_URL": "http://t2.test", "TECHNITIUM2_USER": "admin2", "TECHNITIUM2_PASSWORD": "pw2",
            "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    base.update(env)
    with patch.dict(os.environ, base, clear=True):
        import core.technitium as tc
        return tc


@pytest.fixture
def tc():
    return _fresh()


def make(tc, slot=1, *, token=None, user="admin", password="pw", totp="", base=BASE, env=None):
    label = "Technitium" if slot == 1 else "Technitium 2"
    env = env or ("TECHNITIUM" if slot == 1 else "TECHNITIUM2")
    return tc._Instance(label, env, base, token, user, password, totp, "App", "Cls", slot=slot)


def notices():
    return sys.modules["core.notice"]._active


class Api:
    """A fake Technitium: answers by API path, records every request."""

    def __init__(self, routes=None, default=None):
        self.routes = routes or {}
        self.default = default if default is not None else {"status": "ok", "response": {}}
        self.seen = []
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.handle), timeout=1.0)

    def handle(self, r):
        self.seen.append(r)
        path = r.url.path.split("/api/", 1)[1]
        v = self.routes.get(path, self.default)
        if callable(v):
            v = v(r)
        if isinstance(v, httpx.Response):
            return v
        if isinstance(v, Exception):
            raise v
        return httpx.Response(200, json=v)

    def paths(self):
        return [r.url.path.split("/api/", 1)[1] for r in self.seen]


def form(r):
    return {k: v[0] for k, v in parse_qs(r.content.decode()).items()}


def run(coro):
    return asyncio.run(coro)


# ── Instance and names ────────────────────────────────────────────────────────

def test_instance_starts_clean(tc):
    i = make(tc, token=None)
    assert (i.log_app, i.log_class, i.token, i.login_token, i.reenable_task, i.last_error,
            i.login_retry_at, i.login_delay, i.static_token) == ("App", "Cls", None, False, None, None, 0.0, 0.0, None)
    assert make(tc, token="T").token == "T" and make(tc, token="T").static_token == "T"


def test_names(tc):
    one, two = make(tc), make(tc, 2)
    assert [tc._name(one, s) for s in ("TOTP", "QUERY_LOG_APP", "QUERY_LOG_CLASS", "USER", "URL")] == \
        ["TECHNITIUM_TOTP", "TECHNITIUM_QUERY_LOG_APP", "TECHNITIUM_QUERY_LOG_CLASS", "TECHNITIUM_USER", "TECHNITIUM_URL"]
    assert tc._name(two, "QUERY_LOG_CLASS") == "TECHNITIUM2_QUERY_LOG_CLASS"
    new = make(tc, env="BLOCKER")
    assert (tc._name(new, "USER"), tc._name(new, "TOTP"), tc._name(new, "TOKEN")) == \
        ("BLOCKER_USERNAME", "TECHNITIUM_TOTP", "BLOCKER_TOKEN")
    assert (tc._the("Technitium 2"), tc._the("player 2's Technitium")) == ("the Technitium 2", "player 2's Technitium")


def test_problem_messages(tc):
    i = make(tc)
    expect = {
        "auth_required": "Technitium: set TECHNITIUM_TOKEN, or TECHNITIUM_USER and TECHNITIUM_PASSWORD",
        "auth_failed": f"Technitium: could not reach {BASE}. Check TECHNITIUM_URL",
        "unreachable": f"Technitium: could not reach {BASE}. Check TECHNITIUM_URL",
        "invalid-token": "Technitium: token rejected. Check TECHNITIUM_TOKEN",
        "weird": "Technitium: API returned 'weird'. Check TECHNITIUM_USER / TECHNITIUM_PASSWORD / TECHNITIUM_TOTP",
    }
    for code, msg in expect.items():
        tc._problem(i, "", code)
        assert notices()["Technitium"] == msg, code
    tc._problem(i, "logs/query", "error")
    assert notices()["Technitium query log"] == (
        "Technitium query log: API returned 'error'. Install the 'Query Logs (Sqlite)' DNS app, "
        "or check TECHNITIUM_QUERY_LOG_APP / TECHNITIUM_QUERY_LOG_CLASS")
    assert notices()["Technitium"] == expect["weird"]


# ── Login ─────────────────────────────────────────────────────────────────────

def login_ok(r):
    return {"status": "ok", "token": "SESSION"}


def test_login_request_and_success(tc):
    i = make(tc, totp="123456")
    i.login_delay, i.login_retry_at, i.last_error = 4.0, 0.0, "x"
    api = Api({"user/login": login_ok})
    assert run(tc._ensure_auth(api.client, i)) is True
    (r,) = api.seen
    assert r.method == "POST" and str(r.url) == f"{BASE}/api/user/login" and r.url.query == b""
    assert form(r) == {"user": "admin", "pass": "pw", "includeInfo": "false", "totp": "123456"}
    assert r.extensions["timeout"]["read"] == 10.0
    assert (i.token, i.login_token, i.last_error, i.login_retry_at, i.login_delay) == ("SESSION", True, None, 0.0, 0.0)
    i2 = make(tc)
    api = Api({"user/login": login_ok})
    run(tc._ensure_auth(api.client, i2))
    assert "totp" not in form(api.seen[0])


def test_login_preconditions(tc):
    api = Api()
    i = make(tc, token="T")
    assert run(tc._ensure_auth(api.client, i)) is True and api.seen == []
    i = make(tc, base="")
    assert run(tc._ensure_auth(api.client, i)) is False and i.last_error == "url_missing"
    for user, pw in (("", "pw"), ("admin", "")):
        notices().clear()
        i = make(tc, user=user, password=pw)
        assert run(tc._ensure_auth(api.client, i)) is False and i.last_error == "auth_required"
        assert notices()["Technitium"].startswith("Technitium: set TECHNITIUM_TOKEN")
    assert api.seen == []


def test_login_back_off_window(tc):
    i = make(tc)
    api = Api({"user/login": login_ok})
    with patch.object(tc.time, "monotonic", return_value=100.0):
        i.login_retry_at = 100.5
        assert run(tc._ensure_auth(api.client, i)) is False and api.seen == []
        i.login_retry_at = 100.0
        assert run(tc._ensure_auth(api.client, i)) is True and len(api.seen) == 1


@pytest.mark.parametrize("what", ["token", "back-off"])
def test_login_lock_rechecks(tc, what):
    i = make(tc)
    api = Api({"user/login": login_ok})

    async def race():
        await i.auth_lock.acquire()
        t = asyncio.create_task(tc._ensure_auth(api.client, i))
        await asyncio.sleep(0)
        if what == "token":
            i.token = "OTHER"
        else:
            i.login_retry_at = 1e12
        i.auth_lock.release()
        return await t
    assert run(race()) is (what == "token") and api.seen == []


def test_login_failures(tc, caplog):
    i = make(tc)
    with caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        assert run(tc._ensure_auth(Api({"user/login": ["not", "a", "dict"]}).client, i)) is False
    assert i.last_error == "auth_failed" and notices()["Technitium"] == f"Technitium: could not reach {BASE}. Check TECHNITIUM_URL"
    recs = [x for x in caplog.records if x.getMessage() == "Technitium login failed"]
    assert len(recs) == 1 and recs[0].exc_info[0] is ValueError and str(recs[0].exc_info[1]) == "reply is not a JSON object"
    assert i.login_delay == 2.0
    i = make(tc)
    run(tc._ensure_auth(Api({"user/login": httpx.Response(429, content=b"x")}).client, i))
    assert i.login_delay == 60.0
    i = make(tc)
    assert run(tc._ensure_auth(Api({"user/login": {"status": "invalid-credentials"}}).client, i)) is False
    assert i.last_error == "invalid-credentials" and i.token is None
    assert notices()["Technitium"].startswith("Technitium: API returned 'invalid-credentials'")
    i = make(tc)
    run(tc._ensure_auth(Api({"user/login": httpx.Response(429, json={"status": "error"})}).client, i))
    assert i.login_delay == 60.0
    i = make(tc)
    run(tc._ensure_auth(Api({"user/login": {}}).client, i))
    assert i.last_error == "auth_rejected" and notices()["Technitium"].startswith("Technitium: API returned 'auth_rejected'")
    i = make(tc)
    run(tc._ensure_auth(Api({"user/login": {"token": "T"}}).client, i))
    assert i.token is None
    i = make(tc)
    run(tc._ensure_auth(Api({"user/login": {"status": "ok"}}).client, i))
    assert i.token is None and i.last_error == "ok"


def test_login_back_off_steps(tc):
    i = make(tc)
    seen = []
    with patch.object(tc.time, "monotonic", return_value=10.0):
        for _ in range(6):
            tc._login_failed(i, None)
            seen.append(i.login_delay)
        assert i.login_retry_at == 40.0
        tc._login_failed(i, httpx.Response(500))
        assert i.login_delay == 30.0
        tc._login_failed(i, httpx.Response(429))
        assert i.login_delay == 60.0
    assert seen == [2.0, 4.0, 8.0, 16.0, 30.0, 30.0]


# ── Logout and sending ────────────────────────────────────────────────────────

def test_drop_session(tc):
    i = make(tc, token="STATIC")
    i.token, i.login_token = "SESSION", True
    api = Api()
    run(tc._drop_session(api.client, i))
    (r,) = api.seen
    assert str(r.url) == f"{BASE}/api/user/logout" and r.headers["Authorization"] == "Bearer SESSION"
    assert r.extensions["timeout"]["read"] == 1.0
    assert (i.token, i.login_token) == ("STATIC", False)
    i = make(tc, token="STATIC")
    i.login_token = True
    i.token = None
    run(tc._drop_session(api.client, i))
    assert (i.token, i.login_token) == ("STATIC", False) and len(api.seen) == 1


def test_send_both_ways(tc):
    i = make(tc)
    api = Api()
    run(tc._send(api.client, i, "/dashboard/stats/get", {"a": "1"}, "TOK", 2.5))
    r = api.seen[-1]
    assert r.method == "GET" and str(r.url) == f"{BASE}/api/dashboard/stats/get?a=1"
    assert r.headers["Authorization"] == "Bearer TOK" and r.extensions["timeout"]["read"] == 2.5
    i.token_in_query = True
    run(tc._send(api.client, i, "x/", {"a": "1"}, "TOK", 2.5))
    r = api.seen[-1]
    assert r.method == "POST" and str(r.url) == f"{BASE}/api/x/" and form(r) == {"a": "1", "token": "TOK"}
    assert "Authorization" not in r.headers and r.extensions["timeout"]["read"] == 2.5
    run(tc._send(api.client, i, "y", None, "TOK", 1.0))
    assert form(api.seen[-1]) == {"token": "TOK"}


def test_wants_query_token(tc):
    yes = {"status": "error", "errorMessage": "Parameter 'token' missing."}
    assert tc._wants_query_token(yes) is True
    assert tc._wants_query_token({**yes, "status": "ok"}) is False
    assert tc._wants_query_token({"status": "error"}) is False
    assert tc._wants_query_token({"status": "error", "errorMessage": None}) is False


# ── API call wrapper ──────────────────────────────────────────────────────────

def test_api_call_success_clears_warnings(tc):
    i = make(tc, token="T")
    notices().update({"Technitium": "x", "Technitium query log": "y"})
    api = Api({"logs/query": {"status": "ok", "response": {"entries": []}}})
    assert run(tc._api_call(api.client, i, "logs/query", {"p": "1"})) == {"status": "ok", "response": {"entries": []}}
    assert api.seen[0].extensions["timeout"]["read"] == 3.0 and dict(api.seen[0].url.params) == {"p": "1"}
    assert not notices() and i.last_error is None
    notices().update({"Technitium": "x", "Technitium query log": "y"})
    run(tc._api_call(api.client, i, "settings/get"))
    assert notices() == {"Technitium query log": "y"}
    assert run(tc._api_call(Api({"a": {"response": {}}}).client, i, "a")) == {"response": {}}


def test_api_call_without_url_or_login(tc):
    i = make(tc, base="")
    api = Api()
    assert run(tc._api_call(api.client, i, "a")) is None and i.last_error == "url_missing" and api.seen == []
    i = make(tc, user="")
    assert run(tc._api_call(api.client, i, "a")) is None and api.seen == []


def test_api_call_switches_to_the_token_parameter_once(tc, caplog):
    i = make(tc, token="T")
    calls = []

    def answer(r):
        calls.append(r)
        if r.method == "GET":
            return {"status": "error", "errorMessage": "parameter 'token' missing"}
        return {"status": "ok", "response": {"x": 1}}
    with caplog.at_level(logging.INFO, logger="ph-intercept"):
        assert run(tc._api_call(Api({"a": answer}).client, i, "a", {"k": "v"}, timeout=4.0)) == \
            {"status": "ok", "response": {"x": 1}}
    assert [r.method for r in calls] == ["GET", "POST"] and i.token_in_query is True
    assert form(calls[1]) == {"k": "v", "token": "T"} and calls[1].extensions["timeout"]["read"] == 4.0
    assert any("takes the API token as a form parameter; using that" in x.getMessage() for x in caplog.records)
    i = make(tc, token="T")
    assert run(tc._api_call(Api({"a": lambda r: {"status": "error", "errorMessage": "parameter 'token' missing"}
                                 if r.method == "GET" else ["list"]}).client, i, "a")) is None
    assert i.last_error == "unreachable"


def test_api_call_failures(tc, caplog):
    i = make(tc, token="T")
    with caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        assert run(tc._api_call(Api({"a/b": ["x"]}).client, i, "a/b")) is None
    assert i.last_error == "unreachable" and notices()["Technitium"].startswith("Technitium: could not reach")
    rec = [x for x in caplog.records if x.getMessage() == "Technitium call failed: a/b"]
    assert len(rec) == 1 and rec[0].exc_info[0] is ValueError
    i = make(tc, token="T")
    assert run(tc._api_call(Api({"logs/query": {"status": "error"}}).client, i, "logs/query")) is None
    assert i.last_error == "error" and "Technitium query log" in notices()
    for status in ("", 0):
        i = make(tc, token="T")
        assert run(tc._api_call(Api({"a": {"status": status}}).client, i, "a")) is None and i.last_error == "error"


def test_api_call_invalid_token(tc):
    i = make(tc, token="STATIC")
    notices().clear()
    api = Api({"a": {"status": "invalid-token"}})
    assert run(tc._api_call(api.client, i, "a")) is None
    assert i.last_error == "invalid-token" and notices()["Technitium"] == "Technitium: token rejected. Check TECHNITIUM_TOKEN"
    assert len(api.seen) == 1
    i = make(tc)
    tokens = []

    def answer(r):
        tokens.append(r.headers.get("Authorization"))
        return {"status": "invalid-token"} if len(tokens) == 1 else {"status": "ok", "n": 2}
    api = Api({"user/login": login_ok, "a": answer})
    i.token, i.login_token = "OLD", True
    assert run(tc._api_call(api.client, i, "a", {"q": "1"}, timeout=2.0)) == {"status": "ok", "n": 2}
    assert tokens == ["Bearer OLD", "Bearer SESSION"] and api.paths() == ["a", "user/login", "a"]
    assert dict(api.seen[-1].url.params) == {"q": "1"} and api.seen[-1].extensions["timeout"]["read"] == 2.0
    api = Api({"user/login": login_ok, "a": {"status": "invalid-token"}})
    i.token, i.login_token = "OLD", True
    assert run(tc._api_call(api.client, i, "a")) is None and api.paths() == ["a", "user/login", "a"]


# ── Stats ─────────────────────────────────────────────────────────────────────

STATS = {"totalQueries": 200, "totalBlocked": 9, "totalNoError": 150, "blockListZones": 1000, "blockedZones": 5}


def test_stats_every_field_and_request(tc):
    i = make(tc, token="T")
    api = Api({"dashboard/stats/get": {"status": "ok", "response": {"stats": STATS}},
               "settings/get": {"status": "ok", "response": {"enableBlocking": False}}})
    assert run(tc._fetch_stats(api.client, i)) == {
        "queries": 200, "blocked": 9, "no_error": 150, "percent": 4.5, "gravity": 1005, "blocking": False, "block_timer": None}
    s, g = api.seen
    assert dict(s.url.params) == {"type": "LastHour", "utc": "true"} and s.extensions["timeout"]["read"] == 5.0
    assert g.extensions["timeout"]["read"] == 5.0


def test_stats_defaults_and_unknowns(tc, caplog):
    i = make(tc, token="T")
    api = Api({"dashboard/stats/get": {"status": "ok", "response": {}}, "settings/get": {"status": "ok"}})
    assert run(tc._fetch_stats(api.client, i)) == {
        "queries": 0, "blocked": 0, "no_error": 0, "percent": 0.0, "gravity": 0, "blocking": True, "block_timer": None}
    api = Api({"dashboard/stats/get": {"status": "ok", "response": {"stats": STATS}}, "settings/get": {"status": "error"}})
    assert run(tc._fetch_stats(api.client, i))["blocking"] is None
    assert run(tc._fetch_stats(Api({"dashboard/stats/get": {"status": "error"}}).client, i)) is None
    with caplog.at_level(logging.ERROR, logger="ph-intercept"):
        bad = Api({"dashboard/stats/get": {"status": "ok", "response": {"stats": {"totalQueries": "x"}}}})
        assert run(tc._fetch_stats(bad.client, i)) is None
    assert [x.getMessage() for x in caplog.records if x.levelno == logging.ERROR] == ["Technitium stats failed"]


def test_stats_during_a_timed_disable(tc):
    i = make(tc, token="T")
    api = Api({"dashboard/stats/get": {"status": "ok", "response": {"stats": STATS}}})
    with patch.object(tc.time, "monotonic", return_value=100.0):
        i.temp_disable_until = 130.7
        out = run(tc._fetch_stats(api.client, i))
        assert (out["blocking"], out["block_timer"]) == (False, 30) and api.paths() == ["dashboard/stats/get"]
        i.temp_disable_until = 100.0
        assert tc._temp_disable_remaining(i) is None and i.temp_disable_until is None
        i.temp_disable_until = 100.5
        assert tc._temp_disable_remaining(i) == 0


def test_response_unwraps_only_objects(tc):
    assert tc._response(None) == {} and tc._response({}) == {}
    assert tc._response({"response": [1]}) == {} and tc._response({"response": {"a": 1}}) == {"a": 1}


# ── Blocking ──────────────────────────────────────────────────────────────────

def test_set_blocking_on_and_off(tc):
    i = make(tc, token="T")
    i.temp_disable_until = 5.0
    api = Api()
    assert run(tc._set_blocking(api.client, i, False, None)) == {"blocking": False}
    assert dict(api.seen[-1].url.params) == {"enableBlocking": "false"} and api.paths()[-1] == "settings/set"
    assert api.seen[-1].extensions["timeout"]["read"] == 5.0 and i.temp_disable_until is None
    assert run(tc._set_blocking(api.client, i, True, 30)) == {"blocking": True}
    assert dict(api.seen[-1].url.params) == {"enableBlocking": "true"}
    assert run(tc._set_blocking(Api(default={"status": "error"}).client, i, True, None)) == {"error": "api request failed"}


def test_set_blocking_timed(tc):
    i = make(tc, token="T")
    api = Api()
    scheduled = []

    async def fake_reenable(c, inst, delay):
        scheduled.append((c, inst, delay))
        await asyncio.sleep(3600)

    async def main():
        with patch.object(tc, "_reenable_after", fake_reenable), patch.object(tc.time, "monotonic", return_value=50.0):
            out = await tc._set_blocking(api.client, i, False, 61)
            await asyncio.sleep(0)
            first = i.reenable_task
            assert out == {"blocking": False, "block_timer": 61} and i.temp_disable_until == 111.0
            assert scheduled == [(api.client, i, 61)]
            assert await tc._set_blocking(api.client, i, False, 1) == {"blocking": False, "block_timer": 1}
            await asyncio.sleep(0)
            assert first.cancelled()
            await tc._set_blocking(api.client, i, True, None)
            assert i.reenable_task is None
    run(main())
    timed = [r for r in api.seen if r.url.path.endswith("temporaryDisableBlocking")]
    assert [dict(r.url.params) for r in timed] == [{"minutes": "2"}, {"minutes": "1"}]
    assert all(r.extensions["timeout"]["read"] == 5.0 for r in timed)
    assert run(tc._set_blocking(Api(default={"status": "error"}).client, i, False, 60)) == {"error": "api request failed"}


def test_reenable_task_does_not_cancel_itself(tc, caplog):
    i = make(tc, token="T")
    api = Api()

    async def fake_sleep(d):
        pass

    async def main():
        with patch("asyncio.sleep", fake_sleep):
            i.reenable_task = asyncio.current_task()
            await tc._reenable_after(api.client, i, 5)
            assert not asyncio.current_task().cancelling()
    run(main())
    assert dict(api.seen[-1].url.params) == {"enableBlocking": "true"}

    async def boom(*a):
        raise RuntimeError("boom")
    with patch.object(tc, "_set_blocking", boom), patch("asyncio.sleep", fake_sleep), \
            caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        run(tc._reenable_after(api.client, i, 5))
    rec = [x for x in caplog.records if x.getMessage() == "Technitium scheduled re-enable failed"]
    assert len(rec) == 1 and rec[0].exc_info[0] is RuntimeError


def test_force_update(tc):
    i = make(tc, token="T")
    api = Api()
    assert run(tc._force_update(api.client, i)) == {"ok": True}
    assert api.paths() == ["settings/forceUpdateBlockLists"] and api.seen[0].extensions["timeout"]["read"] == 10.0
    assert run(tc._force_update(Api(default={"status": "error"}).client, i)) == {"error": "api request failed"}


def test_public_wrappers_pick_their_instance(tc):
    calls = []

    async def rec(*a):
        calls.append(a)
    with patch.object(tc, "_fetch_stats", rec), patch.object(tc, "_set_blocking", rec), \
            patch.object(tc, "_force_update", rec), patch.object(tc, "_run_poller", rec), \
            patch.object(tc, "_drop_session", rec), patch.object(tc, "_scan", rec):
        run(tc.get_stats("C")); run(tc.get_p2_stats("C"))
        run(tc.toggle_blocking("C", False, 5)); run(tc.toggle_p2_blocking("C", True))
        run(tc.trigger_filter_update("C")); run(tc.trigger_p2_gravity_update("C"))
        run(tc.query_poller("C")); run(tc.query_p2_poller("C"))
        run(tc.drop_session("C")); run(tc.drop_p2_session("C"))
        run(tc.scan("C", "a")); run(tc.scan_p2("C", "b"))
    p1, p2 = tc._p1, tc._p2
    assert calls == [("C", p1), ("C", p2), ("C", p1, False, 5), ("C", p2, True, None), ("C", p1), ("C", p2),
                     ("C", p1), ("C", p2), ("C", p1), ("C", p2), ("C", p1, "a"), ("C", p2, "b")]
    q = asyncio.Queue()
    tc.add_ws_client(q); tc.add_p2_ws_client(q)
    assert q in p1.ws_clients and q in p2.ws_clients
    tc.remove_ws_client(q)
    assert q not in p1.ws_clients and q in p2.ws_clients
    tc.remove_p2_ws_client(q)
    assert q not in p2.ws_clients
    p1.warm = p2.warm = True
    tc.reset_watermark()
    assert (p1.warm, p2.warm) == (False, True)
    tc.reset_p2_watermark()
    assert p2.warm is False


# ── Query log ─────────────────────────────────────────────────────────────────

def entry(n, **kw):
    e = {"timestamp": f"2026-11-23T05:00:{n:02d}Z", "clientIpAddress": "10.0.0.1", "protocol": "Udp",
         "responseType": "Recursive", "rcode": "NoError", "qname": f"d{n}.example", "qtype": "A",
         "qclass": "IN", "answer": "1.2.3.4"}
    e.update(kw)
    return e


def logs(entries):
    return {"status": "ok", "response": {"entries": entries}}


def test_entry_key_uses_every_field(tc):
    e = entry(1)
    assert tc._entry_key(e) == "2026-11-23T05:00:01Z|10.0.0.1|Udp|Recursive|NoError|d1.example|A|IN|1.2.3.4"
    assert tc._entry_key({"timestamp": 0}) == "0||||||||"


def test_sources(tc):
    assert [tc._source_for(x) for x in ("Blocked", " UpstreamBlocked ", "Dropped", "Cached", "Recursive", "", None)] == \
        ["blocked", "blocked", "blocked", "cache", "upstream", "upstream", "upstream"]


def test_fetch_events_request_baseline_and_order(tc):
    i = make(tc, token="T")
    api = Api({"logs/query": logs([entry(2), entry(1)])})
    assert run(tc._fetch_events(api.client, i)) == [] and i.warm is True
    assert dict(api.seen[0].url.params) == {"name": "App", "classPath": "Cls", "pageNumber": "1",
                                            "entriesPerPage": "50", "descendingOrder": "true"}
    assert api.seen[0].extensions["timeout"]["read"] == 5.0
    api.routes["logs/query"] = logs([entry(4, responseType="Blocked"), entry(3, responseType="Cached", clientIpAddress=None),
                                     entry(2)])
    assert run(tc._fetch_events(api.client, i)) == [
        {"domain": "d3.example", "status": "allowed", "source": "cache", "client": ""},
        {"domain": "d4.example", "status": "blocked", "source": "blocked", "client": "10.0.0.1"},
    ]
    assert run(tc._fetch_events(api.client, i)) == []


def test_fetch_events_empty_and_failed(tc):
    i = make(tc, token="T")
    assert run(tc._fetch_events(Api({"logs/query": logs([])}).client, i)) == [] and i.warm is True
    i = make(tc, token="T")
    assert run(tc._fetch_events(Api({"logs/query": {"status": "ok", "response": {"entries": "x"}}}).client, i)) == []
    assert i.warm is True
    i = make(tc, token="T")
    assert run(tc._fetch_events(Api({"logs/query": {"status": "error"}}).client, i)) == [] and i.warm is False


def test_fetch_events_keeps_the_newest_twenty(tc):
    i = make(tc, token="T")
    i.warm = True
    newest_first = [entry(n) for n in range(25, 0, -1)]
    out = run(tc._fetch_events(Api({"logs/query": logs(newest_first)}).client, i))
    assert [e["domain"] for e in out] == [f"d{n}.example" for n in range(6, 26)]


def test_events_ignore_lists_and_hidden_clients(tc):
    i = make(tc, token="T")
    i.ignore_domains, i.ignore_clients = [re.compile(r"^skip")], [re.compile(r"^10\.0\.0\.9$"), re.compile("^$")]
    assert tc._entry_to_event({"qname": "skip.example"}, i) is None
    assert tc._entry_to_event({"qname": "a", "clientIpAddress": "10.0.0.9"}, i) is None
    assert tc._entry_to_event({"qname": "a"}, i) == {"domain": "a", "status": "allowed", "source": "upstream", "client": ""}
    assert tc._entry_to_event({}, i)["domain"] == "unknown"
    # The real client goes on to core.fanout, which applies HIDE_CLIENT per browser.
    assert tc._entry_to_event({"qname": "a", "clientIpAddress": "1.1.1.1"}, i)["client"] == "1.1.1.1"
    tc._p1.ignore_domains = [re.compile("p1-only")]
    assert tc._entry_to_event({"qname": "p1-only"}) is None


def test_seen_keys_are_bounded(tc):
    i = make(tc)
    for n in range(tc._SEEN_LIMIT + 3):
        assert tc._remember(i, str(n)) is True
    assert len(i.seen_keys) == tc._SEEN_LIMIT and "0" not in i.seen_set and str(tc._SEEN_LIMIT + 2) in i.seen_set
    assert tc._remember(i, "5") is False


def test_poller(tc, caplog):
    i = make(tc, token="T")
    sleeps, fetched, sent = [], [], []
    results = [[{"domain": "a"}], ValueError("boom"), []]

    async def fake_fetch(c, inst):
        fetched.append((c, inst))
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    async def fake_bcast(inst, events):
        sent.append((inst, events))

    real = asyncio.sleep

    async def fake_sleep(d):
        sleeps.append(d)
        if len(sleeps) == 2:
            i.ws_clients.add("w")
        if not results:
            raise asyncio.CancelledError
        await real(0)

    async def main():
        with patch.object(tc, "_fetch_events", fake_fetch), patch.object(tc, "_broadcast", fake_bcast), \
                patch("asyncio.sleep", fake_sleep):
            with pytest.raises(asyncio.CancelledError):
                await tc._run_poller("C", i)
    with caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        run(main())
    assert set(sleeps) == {0.5} and len(fetched) == 3 and fetched[0] == ("C", i)
    assert sent == [(i, [{"domain": "a"}]), (i, [])]
    rec = [x for x in caplog.records if x.getMessage() == "Technitium poller tick error"]
    assert len(rec) == 1 and rec[0].exc_info[0] is ValueError


# ── Second instance check ─────────────────────────────────────────────────────

def test_p2_config_checks(tc):
    t = _fresh(TECHNITIUM2_URL="ftp://t2")
    assert run(t.p2_config_error(None)) == "TECHNITIUM2_URL must start with http:// or https://"
    assert run(_fresh(TECHNITIUM2_URL="https://t2").p2_config_error(None)) is None
    t = _fresh(TECHNITIUM2_USER="", TECHNITIUM2_PASSWORD="pw2", TECHNITIUM2_TOKEN="")
    assert run(t.p2_config_error(None)) == "Technitium 2 needs TECHNITIUM2_TOKEN, or TECHNITIUM2_USER and TECHNITIUM2_PASSWORD"
    t = _fresh(TECHNITIUM2_USER="u", TECHNITIUM2_PASSWORD="", TECHNITIUM2_TOKEN="")
    assert run(t.p2_config_error(None)) is not None
    assert run(_fresh(TECHNITIUM2_USER="", TECHNITIUM2_PASSWORD="", TECHNITIUM2_TOKEN="tok").p2_config_error(None)) is None
    t = _fresh()
    api = Api({"user/login": login_ok, "logs/query": logs([])})
    assert run(t.p2_config_error(api.client)) is None
    assert api.paths() == ["user/login", "logs/query"]


def test_probe_p2(tc):
    t = _fresh()
    api = Api({"user/login": login_ok, "logs/query": logs([])})
    assert run(t.probe_p2(api.client)) is None
    q = api.seen[-1]
    assert dict(q.url.params) == {"name": t._p2.log_app, "classPath": t._p2.log_class, "pageNumber": "1", "entriesPerPage": "1"}
    assert q.extensions["timeout"]["read"] == 5.0
    t = _fresh()
    assert run(t.probe_p2(Api({"user/login": {"status": "invalid"}}).client)) == \
        "Technitium 2 authentication failed. Check TECHNITIUM2_TOKEN or TECHNITIUM2_USER / TECHNITIUM2_PASSWORD"
    t = _fresh()
    assert run(t.probe_p2(Api({"user/login": login_ok, "logs/query": {"status": "invalid-token"}}).client)) == \
        "Could not reach or authenticate with Technitium 2. Check TECHNITIUM2_URL and credentials"
    t = _fresh()
    assert run(t.probe_p2(Api({"user/login": login_ok, "logs/query": {"status": "error"}}).client)) == (
        "Could not read the Technitium 2 query log. Install the 'Query Logs (Sqlite)' DNS app "
        "and check TECHNITIUM2_QUERY_LOG_APP / TECHNITIUM2_QUERY_LOG_CLASS")
    t = _fresh(PROVIDER="pihole")
    msg = run(t.probe_p2(Api({"user/login": login_ok, "logs/query": {"status": "error"}}).client))
    assert msg.startswith("Could not read player 2's Technitium query log.")
    assert t._AUTH_ERRORS == {"url_missing", "auth_required", "auth_failed", "auth_rejected", "invalid-token", "unreachable"}


# ── Scan ──────────────────────────────────────────────────────────────────────

def test_iso_time(tc):
    assert tc._iso_time("2026-11-23T05:00:00Z") == 1795410000.0
    assert tc._iso_time("2026-11-23T05:00:00.1234567Z") == pytest.approx(1795410000.123456)
    assert tc._iso_time(None) is None and tc._iso_time("garbage") is None


def test_zone_hit_and_match(tc):
    assert tc._zone_hit({"response": {"records": [{"name": "A.example"}]}}, "a.example") is True
    assert tc._zone_hit({"response": {"records": [{}]}}, "") is True
    assert tc._zone_hit({"response": {}}, "a") is False
    i = make(tc, token="T")

    def zone(r):
        d = r.url.params["domain"]
        return {"status": "ok", "response": {"records": [{"name": d}] if d in ("c.d.example", "example") else []}}
    api = Api({"blocked/list": zone})
    assert run(tc._zone_match(api.client, i, "blocked", "A.B.C.D.Example")) == "c.d.example"
    assert [r.url.params["domain"] for r in api.seen] == ["a.b.c.d.example", "b.c.d.example", "c.d.example", "d.example"]
    assert all(r.extensions["timeout"]["read"] == 5.0 for r in api.seen)
    api = Api({"allowed/list": zone})
    long = "a.b.c.d.e.f.g.h.example"
    assert run(tc._zone_match(api.client, i, "allowed", long)) is None
    assert [r.url.params["domain"] for r in api.seen] == \
        [long, "d.e.f.g.h.example", "e.f.g.h.example", "f.g.h.example", "g.h.example", "h.example"]
    api = Api({"allowed/list": zone})
    assert run(tc._zone_match(api.client, i, "allowed", "example")) == "example"


def scan_api(entries, *, first=None, zones=None, lists=None, total=None):
    zones = zones or {}

    def log(r):
        if r.url.params["descendingOrder"] == "false":
            return first if first is not None else logs([{"timestamp": "2026-11-20T00:00:00Z"}])
        body = {"entries": entries}
        if total is not None:
            body["totalEntries"] = total
        return {"status": "ok", "response": body}

    def zone(kind):
        def h(r):
            d = r.url.params["domain"]
            return {"status": "ok", "response": {"records": [{"name": d}] if zones.get(kind) == d else []}}
        return h
    return Api({"logs/query": log, "allowed/list": zone("allowed"), "blocked/list": zone("blocked"),
                "settings/get": {"status": "ok", "response": {"blockListUrls": lists or []}}})


def test_scan_requests(tc):
    i = make(tc, token="T")
    api = scan_api([])
    run(tc._scan(api.client, i, "a.example"))
    q = [r for r in api.seen if r.url.path.endswith("logs/query")]
    by = {r.url.params["descendingOrder"]: dict(r.url.params) for r in q}
    assert by["true"] == {"name": "App", "classPath": "Cls", "pageNumber": "1", "qname": "a.example",
                          "entriesPerPage": "200", "descendingOrder": "true"}
    assert by["false"] == {"name": "App", "classPath": "Cls", "pageNumber": "1", "entriesPerPage": "1",
                           "descendingOrder": "false"}
    assert all(r.extensions["timeout"]["read"] == 5.0 for r in q)
    assert sorted(set(api.paths())) == ["allowed/list", "blocked/list", "logs/query"]


def test_scan_records_every_field(tc):
    i = make(tc, token="T")
    entries = [
        {"timestamp": "2026-11-23T05:00:00Z", "responseType": "Recursive", "clientIpAddress": "10.0.0.1",
         "responseRtt": 12, "answer": "CNAME edge.example., 1.2.3.4"},
        {"timestamp": "2026-11-23T05:00:01Z", "responseType": "Cached", "responseRtt": "x",
         "answer": "A 1.2.3.4, cname  Other.Example. "},
        {"responseType": "Blocked", "answer": None},
    ]
    out = run(tc._scan(scan_api(entries, total=77).client, i, "a.example"))
    assert out["records"] == [
        {"t": 1795410000.0, "kind": "upstream", "client": "10.0.0.1", "ms": 12.0, "cname": "edge.example"},
        {"t": 1795410001.0, "kind": "cache", "client": "", "ms": None, "cname": "Other.Example"},
        {"t": None, "kind": "blocked", "client": "", "ms": None, "cname": ""},
    ]
    assert out["total"] == 77 and out["since"] == tc._iso_time("2026-11-20T00:00:00Z")


def test_scan_since(tc):
    i = make(tc, token="T")
    assert run(tc._scan(scan_api([], first={"status": "error"}).client, i, "a"))["since"] is None
    assert run(tc._scan(scan_api([], first=logs([])).client, i, "a"))["since"] is None


def test_scan_failed_log(tc):
    i = make(tc, token="T")
    assert run(tc._scan(Api(default={"status": "error"}).client, i, "a")) == {"error": "Technitium query log unavailable"}


def test_scan_zone_lookups_follow_the_rows(tc):
    i = make(tc, token="T")
    api = scan_api([{"responseType": "Blocked"}])
    run(tc._scan(api.client, i, "a.example"))
    assert "allowed/list" not in api.paths() and "blocked/list" in api.paths()
    api = scan_api([{"responseType": "Recursive"}])
    run(tc._scan(api.client, i, "a.example"))
    assert "allowed/list" in api.paths() and "blocked/list" not in api.paths()


def test_scan_matches(tc):
    i = make(tc, token="T")
    out = run(tc._scan(scan_api([], zones={"allowed": "x.a.example", "blocked": "a.example"}).client, i, "x.a.example"))
    assert out["matches"] == [{"allow": True, "mine": True, "label": "Your allowed zone", "pattern": "x.a.example"},
                              {"mine": True, "label": "Your blocked zone", "pattern": "a.example"}]
    out = run(tc._scan(scan_api([{"responseType": "UpstreamBlocked"}]).client, i, "a.example"))
    assert out["matches"] == [{"label": "Blocked by the upstream server"}]
    note = "Technitium doesn't say which list"
    out = run(tc._scan(scan_api([{"responseType": "Blocked"}], lists=["L1"]).client, i, "a.example"))
    assert out["matches"] == [{"label": "A block list", "note": note, "url": "L1"}]
    out = run(tc._scan(scan_api([{"responseType": "Blocked"}], lists=["L1", "L2"]).client, i, "a.example"))
    assert out["matches"] == [{"label": "One of your 2 block lists", "note": note, "url": ""}]
    out = run(tc._scan(scan_api([{"responseType": "Blocked"}]).client, i, "a.example"))
    assert out["matches"] == [{"label": "A block list", "note": note, "url": ""}]
    api = scan_api([{"responseType": "Blocked"}], zones={"blocked": "a.example"})
    out = run(tc._scan(api.client, i, "a.example"))
    assert out["matches"] == [{"mine": True, "label": "Your blocked zone", "pattern": "a.example"}]
    assert "settings/get" not in api.paths()
    api = scan_api([{"responseType": "UpstreamBlocked"}, {"responseType": "Blocked"}], lists=["L1"])
    out = run(tc._scan(api.client, i, "a.example"))
    assert out["matches"] == [{"label": "Blocked by the upstream server"}, {"label": "A block list", "note": note, "url": "L1"}]
    s = [r for r in api.seen if r.url.path.endswith("settings/get")]
    assert s[0].extensions["timeout"]["read"] == 5.0


# ── Second pass on the survivors ──────────────────────────────────────────────

def test_technitium_only_names_keep_their_own_prefix(tc):
    new = make(tc, 2, env="BLOCKER2")
    assert [tc._name(new, s) for s in ("TOTP", "QUERY_LOG_APP", "QUERY_LOG_CLASS", "URL")] == \
        ["TECHNITIUM2_TOTP", "TECHNITIUM2_QUERY_LOG_APP", "TECHNITIUM2_QUERY_LOG_CLASS", "BLOCKER2_URL"]


def test_p2_placeholder_message():
    t = _fresh()
    t2 = _fresh(TECHNITIUM2_URL=f"http://{t.P2_PLACEHOLDER}:5380")
    assert run(t2.p2_config_error(None)) == \
        "TECHNITIUM2_URL still has the default placeholder value. Update it in your compose.yaml"


def test_api_call_error_details(tc, caplog):
    i = make(tc, token="T")
    with caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        run(tc._api_call(Api({"a": ["x"]}).client, i, "a"))
        i2 = make(tc, token="T")
        run(tc._api_call(Api({"b": lambda r: {"status": "error", "errorMessage": "parameter 'token' missing"}
                              if r.method == "GET" else ["list"]}).client, i2, "b"))
    errs = [str(x.exc_info[1]) for x in caplog.records if x.getMessage().startswith("Technitium call failed")]
    assert errs == ["reply is not a JSON object", "reply is not a JSON object"]
    info = [x.getMessage() for x in caplog.records if x.levelno == logging.INFO]
    assert info == [tc.shape("Technitium: this release takes the API token as a form parameter; using that", "info")]
    i = make(tc, token="T")
    run(tc._api_call(Api({"a": {"status": "denied"}}).client, i, "a"))
    assert i.last_error == "denied"


def test_small_details(tc):
    i = make(tc, token="T")
    api = Api({"dashboard/stats/get": {"status": "ok", "response": {"stats": {"totalQueries": 3, "totalBlocked": 1}}},
               "settings/get": {"status": "ok", "response": {}}})
    assert run(tc._fetch_stats(api.client, i))["percent"] == 33.3
    slept = []

    async def fake_sleep(d):
        slept.append(d)
    with patch("asyncio.sleep", fake_sleep):
        run(tc._reenable_after(Api({}).client, i, 7))
    assert slept == [7]
    out = run(tc._scan(scan_api([{"responseType": "Recursive", "answer": "CNAME BOX."}]).client, i, "a"))
    assert out["records"][0]["cname"] == "BOX"
