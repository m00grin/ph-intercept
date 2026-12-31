"""Pi-hole stats, blocking toggle, gravity update, second-instance check, and the scan
helpers, exactly, for both sides. Written from the mutmut survivors of 2026-11-24."""
import asyncio
import json
import logging
import os
import sys
from unittest.mock import patch

import httpx
import pytest

SIDES = {
    1: dict(auth="_pihole_ensure_auth", drop="_pihole_drop_session", sid="_pihole_sid", base="PIHOLE_BASE",
            stats="get_pihole_stats", toggle="toggle_blocking", gravity="trigger_gravity_update"),
    2: dict(auth="_p2_ensure_auth", drop="_p2_drop_session", sid="_p2_pihole_sid", base="PIHOLE2_URL",
            stats="get_p2_pihole_stats", toggle="toggle_p2_blocking", gravity="trigger_p2_gravity_update"),
}
side = pytest.mark.parametrize("side", [1, 2])


def _fresh(**env):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    base = {"PIHOLE_URL": "http://pihole:8053/api", "PIHOLE_PASSWORD": "pw1",
            "PIHOLE2_URL": "http://pihole2:8053/api", "PIHOLE2_PASSWORD": "pw2",
            "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    base.update(env)
    with patch.dict(os.environ, base, clear=True):
        import core.pihole as ph
        return ph


class Call:
    def __init__(self, side, handler, *, sid="SID", auth=True):
        self.ph = _fresh()
        self.s = SIDES[side]
        self.seen, self.drops = [], []
        setattr(self.ph, self.s["sid"], sid)
        self.auth_ok = auth

        def wrapped(r):
            self.seen.append(r)
            return handler(r)
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(wrapped), timeout=1.0)

    def __call__(self, fn, *args):
        async def auth(c):
            assert c is self.client
            return self.auth_ok

        async def drop(c):
            self.drops.append(c)

        async def main():
            with patch.object(self.ph, self.s["auth"], auth), patch.object(self.ph, self.s["drop"], drop):
                return await getattr(self.ph, self.s[fn])(self.client, *args)
        return asyncio.run(main())

    @property
    def base(self):
        return getattr(self.ph, self.s["base"])


def _stats_handler(summary, blocking, summary_status=200):
    def h(r):
        if r.url.path.endswith("/stats/summary"):
            return httpx.Response(summary_status, json=summary)
        return httpx.Response(200, json=blocking)
    return h


# ── Stats ─────────────────────────────────────────────────────────────────────

@side
def test_stats_requests_and_every_field(side):
    c = Call(side, _stats_handler(
        {"queries": {"total": 100, "blocked": 7, "percent_blocked": 7.04}, "gravity": {"domains_being_blocked": 900}},
        {"blocking": "enabled", "timer": 30}))
    assert c("stats") == {"queries": 100, "blocked": 7, "percent": 7.0, "gravity": 900, "blocking": True, "block_timer": 30}
    assert sorted(str(r.url) for r in c.seen) == [f"{c.base}/dns/blocking", f"{c.base}/stats/summary"]
    assert all(r.headers["X-FTL-SID"] == "SID" for r in c.seen)


@side
def test_stats_without_a_session_send_no_sid(side):
    c = Call(side, _stats_handler({}, {}), sid="")
    c("stats")
    assert c.seen and all("X-FTL-SID" not in r.headers for r in c.seen)


@side
def test_stats_defaults_for_missing_fields(side):
    c = Call(side, _stats_handler({}, {"blocking": "disabled"}))
    assert c("stats") == {"queries": 0, "blocked": 0, "percent": 0, "gravity": 0, "blocking": False, "block_timer": None}
    c = Call(side, _stats_handler({"queries": {"percent_blocked": 1.26}}, {"error": {"key": "x"}, "blocking": "enabled", "timer": 5}))
    assert c("stats") == {"queries": 0, "blocked": 0, "percent": 1.3, "gravity": 0, "blocking": None, "block_timer": None}


@side
def test_stats_401_drops_the_session(side):
    c = Call(side, _stats_handler({}, {}, summary_status=401))
    assert c("stats") is None and c.drops == [c.client]
    assert Call(side, _stats_handler({}, {}), auth=False)("stats") is None


# ── Blocking toggle ───────────────────────────────────────────────────────────

@side
def test_toggle_request_and_reply(side):
    c = Call(side, lambda r: httpx.Response(200, json={"blocking": "disabled"}))
    assert c("toggle", False, 60) == {"blocking": False}
    (r,) = c.seen
    assert r.method == "POST" and str(r.url) == f"{c.base}/dns/blocking"
    assert json.loads(r.content) == {"blocking": False, "timer": 60}
    assert r.headers["X-FTL-SID"] == "SID" and r.headers["Content-Type"] == "application/json"
    c = Call(side, lambda r: httpx.Response(200, json={"blocking": "enabled"}), sid="")
    assert c("toggle", True) == {"blocking": True}
    assert "X-FTL-SID" not in c.seen[0].headers and c.seen[0].headers["Content-Type"] == "application/json"
    assert Call(side, lambda r: httpx.Response(200, json={"blocking": "disabled"}))("toggle", True) == {"blocking": False}
    assert Call(side, lambda r: httpx.Response(200, json={}))("toggle", False) == {"blocking": False}
    assert Call(side, lambda r: httpx.Response(200, json={}))("toggle", True) == {"blocking": True}


@side
def test_toggle_errors(side, caplog):
    c = Call(side, lambda r: httpx.Response(401, json={}))
    assert c("toggle", True) == {"error": "session expired"} and c.drops == [c.client]
    assert Call(side, lambda r: httpx.Response(200), auth=False)("toggle", True) == {"error": "auth failed"}
    with caplog.at_level(logging.ERROR, logger="ph-intercept"):
        assert Call(side, lambda r: httpx.Response(200, content=b"x"))("toggle", True) == {"error": "internal error"}
    name = SIDES[side]["toggle"]
    assert [x.getMessage() for x in caplog.records if x.name == "ph-intercept"] == [f"{name} failed"]


# ── Gravity ───────────────────────────────────────────────────────────────────

@side
def test_gravity_request_and_accepted_statuses(side):
    for status in (200, 202, 204):
        c = Call(side, lambda r, st=status: httpx.Response(st))
        assert c("gravity") == {"ok": True}
    (r,) = c.seen
    assert r.method == "POST" and str(r.url) == f"{c.base}/action/gravity"
    assert r.headers["X-FTL-SID"] == "SID" and r.extensions["timeout"]["read"] == 10.0
    c = Call(side, lambda r: httpx.Response(200), sid="")
    c("gravity")
    assert "X-FTL-SID" not in c.seen[0].headers
    for status in (203, 205, 500):
        assert Call(side, lambda r, st=status: httpx.Response(st))("gravity") == {"error": f"status {status}"}


@side
def test_gravity_errors(side, caplog):
    c = Call(side, lambda r: httpx.Response(401))
    assert c("gravity") == {"error": "session expired"} and c.drops == [c.client]
    assert Call(side, lambda r: httpx.Response(200), auth=False)("gravity") == {"error": "auth failed"}

    def slow(r):
        raise httpx.ReadTimeout("slow")
    assert Call(side, slow)("gravity") == {"error": "timeout"}

    def broken(r):
        raise RuntimeError("boom")
    with caplog.at_level(logging.ERROR, logger="ph-intercept"):
        assert Call(side, broken)("gravity") == {"error": "internal error"}
    name = SIDES[side]["gravity"]
    assert [x.getMessage() for x in caplog.records if x.name == "ph-intercept"] == [f"{name} failed"]


# ── Second instance check ─────────────────────────────────────────────────────

def _p2(handler, **env):
    ph = _fresh(**env)
    seen = []

    def wrapped(r):
        seen.append(r)
        return handler(r)
    c = httpx.AsyncClient(transport=httpx.MockTransport(wrapped), timeout=1.0)
    return asyncio.run(ph.p2_config_error(c)), seen


def test_p2_check_url_schemes():
    ok = lambda r: httpx.Response(200, json={"session": {"valid": True}})
    assert _p2(ok, PIHOLE2_URL="https://pihole2:443/api")[0] is None
    assert _p2(ok, PIHOLE2_URL="http://pihole2/api")[0] is None
    assert _p2(ok, PIHOLE2_URL="ftp://pihole2/api")[0] == "PIHOLE2_URL must start with http:// or https://"


def test_p2_check_login_request_and_logout():
    err, seen = _p2(lambda r: httpx.Response(200, json={"session": {"valid": True, "sid": "S"}}))
    assert err is None
    login, logout = seen
    assert login.method == "POST" and str(login.url) == "http://pihole2:8053/api/auth"
    assert json.loads(login.content) == {"password": "pw2"}
    assert logout.method == "DELETE" and str(logout.url) == "http://pihole2:8053/api/auth"
    assert logout.headers["X-FTL-SID"] == "S" and logout.extensions["timeout"]["read"] == 0.5


def test_p2_check_messages():
    assert _p2(lambda r: httpx.Response(429, json={}))[0] == \
        "Pi-hole 2 is rate-limiting logins. Wait a few seconds and try again"
    assert _p2(lambda r: httpx.Response(200, json={"session": {"valid": False}}))[0] == \
        "Pi-hole 2 authentication failed. Check PIHOLE2_PASSWORD"


# ── Scan helpers ──────────────────────────────────────────────────────────────

def test_scan_kind_every_branch():
    ph = _fresh()
    assert [ph._scan_kind(x) for x in (1, 3, 2, "GRAVITY", "CACHE", "FORWARDED")] == \
        ["blocked", "cache", "upstream", "blocked", "cache", "upstream"]


def test_search_matches_every_field():
    ph = _fresh()
    resp = httpx.Response(200, json={"search": {
        "domains": [
            {"domain": "a", "type": "allow", "kind": "regex", "comment": "c1"},
            {"domain": "b", "type": "deny", "kind": "exact"},
            {"type": "deny", "kind": "regex"},
            {"domain": "off", "type": "deny", "enabled": False},
        ],
        "gravity": [
            {"domain": "g1", "type": "allow", "address": "L1", "comment": "gc"},
            {"domain": "g2", "type": "block"},
            {},
            {"domain": "off", "enabled": False},
        ],
    }})
    assert ph._search_matches(resp) == [
        {"allow": True, "mine": True, "label": "Your allowlist regex", "pattern": "a", "comment": "c1"},
        {"allow": False, "mine": True, "label": "Your denylist", "pattern": "b", "comment": ""},
        {"allow": False, "mine": True, "label": "Your denylist regex", "pattern": "", "comment": ""},
        {"allow": True, "url": "L1", "pattern": "g1", "comment": "gc"},
        {"allow": False, "url": "", "pattern": "g2", "comment": ""},
        {"allow": False, "url": "", "pattern": "", "comment": ""},
    ]


def test_p2_broadcast_with_events_but_no_watchers_is_a_no_op():
    ph = _fresh()
    with patch.object(ph.json, "dumps", side_effect=AssertionError("should not encode")):
        asyncio.run(ph._p2_broadcast([{"domain": "a"}]))
