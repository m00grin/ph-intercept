"""Pi-hole login, logout, back-off, and the login warnings, exactly, for both sides.
Written from the mutmut survivors of 2026-11-24."""
import asyncio
import json
import os
import sys
import time
from unittest.mock import patch

import httpx
import pytest

SIDES = {
    1: dict(label="Pi-hole", auth="_pihole_ensure_auth", drop="_pihole_drop_session", sid="_pihole_sid",
            lock="_pihole_auth_lock", base="PIHOLE_BASE", pw="pw1", env="PIHOLE"),
    2: dict(label="Pi-hole 2", auth="_p2_ensure_auth", drop="_p2_drop_session", sid="_p2_pihole_sid",
            lock="_p2_pihole_auth_lock", base="PIHOLE2_URL", pw="pw2", env="PIHOLE2"),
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


def recorder(handler):
    seen = []

    def wrapped(r):
        seen.append(r)
        return handler(r)
    return httpx.AsyncClient(transport=httpx.MockTransport(wrapped), timeout=1.0), seen


def notices():
    return sys.modules["core.notice"]._active


def login(ph, s, c):
    return asyncio.run(getattr(ph, s["auth"])(c))


@side
def test_login_request_and_success(side):
    ph, s = _fresh(), SIDES[side]
    c, seen = recorder(lambda r: httpx.Response(200, json={"session": {"valid": True, "sid": "NEW"}}))
    ph._login_backoff[s["label"]] = (0.0, 4.0)
    notices()[s["label"]] = "old problem"
    assert login(ph, s, c) is True
    (r,) = seen
    assert r.method == "POST" and str(r.url) == f"{getattr(ph, s['base'])}/auth"
    assert json.loads(r.content) == {"password": s["pw"]}
    assert r.headers["Content-Type"] == "application/json"
    assert r.extensions["timeout"]["read"] == 10.0
    assert getattr(ph, s["sid"]) == "NEW"
    assert s["label"] not in ph._login_backoff and s["label"] not in notices()


@side
def test_open_pihole_without_a_sid_is_an_empty_session(side):
    ph, s = _fresh(), SIDES[side]
    c, _ = recorder(lambda r: httpx.Response(200, json={"session": {"valid": True}}))
    assert login(ph, s, c) is True and getattr(ph, s["sid"]) == ""


@side
def test_a_reply_without_a_session_is_a_rejected_login(side):
    ph, s = _fresh(), SIDES[side]
    c, _ = recorder(lambda r: httpx.Response(200, json={}))
    assert login(ph, s, c) is False and getattr(ph, s["sid"]) is None
    assert notices()[s["label"]] == f"{s['label']}: login rejected. Check {s['env']}_PASSWORD"
    assert ph._login_backoff[s["label"]][1] == 2.0


@side
def test_a_rate_limited_login_backs_off_a_minute(side):
    ph, s = _fresh(), SIDES[side]
    c, _ = recorder(lambda r: httpx.Response(429, json={"error": {"message": "Too many"}}))
    assert login(ph, s, c) is False
    assert notices()[s["label"]] == f"{s['label']}: login refused by rate limiting (Too many), retrying"
    assert ph._login_backoff[s["label"]][1] == 60.0


@side
def test_unreachable_login_names_the_url_setting(side):
    ph, s = _fresh(), SIDES[side]

    def down(r):
        raise httpx.ConnectError("down")
    c, _ = recorder(down)
    assert login(ph, s, c) is False
    url = getattr(ph, s["base"])
    assert notices()[s["label"]] == f"{s['label']}: could not reach {url}. Check {s['env']}_URL"
    assert s["label"] in ph._login_backoff


@side
def test_a_bad_reply_names_the_url_setting(side):
    ph, s = _fresh(), SIDES[side]
    c, _ = recorder(lambda r: httpx.Response(404, content=b"<html>"))
    assert login(ph, s, c) is False
    url = getattr(ph, s["base"])
    assert notices()[s["label"]] == (f"{s['label']}: unexpected HTTP 404 reply from {url}/auth. "
                                     f"Check {s['env']}_URL points at the Pi-hole v6 API (ends in /api)")


def test_a_bad_reply_with_the_new_setting_names_the_web_address():
    ph = _fresh(PIHOLE_URL="", BLOCKER_URL="http://pihole:8053")
    c, _ = recorder(lambda r: httpx.Response(404, content=b"<html>"))
    assert login(ph, SIDES[1], c) is False
    msg = notices()["Pi-hole"]
    assert msg.endswith("Check BLOCKER_URL points at the address of your Pi-hole web interface"), msg


@side
def test_while_backing_off_no_login_is_tried(side):
    ph, s = _fresh(), SIDES[side]
    c, seen = recorder(lambda r: httpx.Response(200, json={"session": {"valid": True, "sid": "x"}}))
    ph._login_backoff[s["label"]] = (time.monotonic() + 30, 2.0)
    assert login(ph, s, c) is False and seen == []
    other = SIDES[3 - side]["label"]
    ph._login_backoff.clear()
    ph._login_backoff[other] = (time.monotonic() + 30, 2.0)
    assert login(ph, s, c) is True


@side
@pytest.mark.parametrize("what", ["session", "back-off"])
def test_the_lock_rechecks_the_session_and_the_back_off(side, what):
    ph, s = _fresh(), SIDES[side]
    c, seen = recorder(lambda r: httpx.Response(200, json={"session": {"valid": True, "sid": "x"}}))
    lock = getattr(ph, s["lock"])

    def change():
        if what == "session":
            setattr(ph, s["sid"], "OTHER")
        else:
            ph._login_backoff[s["label"]] = (time.monotonic() + 30, 2.0)

    async def race():
        await lock.acquire()
        t = asyncio.create_task(getattr(ph, s["auth"])(c))
        await asyncio.sleep(0)
        change()
        lock.release()
        return await t
    assert asyncio.run(race()) is (what == "session") and seen == []


def test_the_back_off_ends_exactly_at_its_deadline():
    ph = _fresh()
    ph._login_backoff["Pi-hole"] = (100.0, 2.0)
    with patch.object(ph.time, "monotonic", return_value=100.0):
        assert ph._login_blocked("Pi-hole") is False
    with patch.object(ph.time, "monotonic", return_value=99.9):
        assert ph._login_blocked("Pi-hole") is True


@side
def test_logout(side):
    ph, s = _fresh(), SIDES[side]
    c, seen = recorder(lambda r: httpx.Response(200, json={}))
    setattr(ph, s["sid"], "OLD")
    asyncio.run(getattr(ph, s["drop"])(c))
    (r,) = seen
    assert r.method == "DELETE" and str(r.url) == f"{getattr(ph, s['base'])}/auth"
    assert r.headers["X-FTL-SID"] == "OLD" and r.extensions["timeout"]["read"] == 0.5
    assert getattr(ph, s["sid"]) is None


def test_login_problem_detail_sources():
    ph = _fresh()

    def warn(resp):
        notices().clear()
        ph._login_problem("Pi-hole", "http://p/api", "PIHOLE", resp, None)
        return notices()["Pi-hole"]
    assert warn(httpx.Response(401, json={"session": {"message": "password incorrect"}})) == \
        "Pi-hole: login rejected (password incorrect). Check PIHOLE_PASSWORD"
    assert warn(httpx.Response(401, json=["odd"])) == "Pi-hole: login rejected. Check PIHOLE_PASSWORD"
    assert warn(httpx.Response(401, json={"session": "odd", "error": "odd"})) == \
        "Pi-hole: login rejected. Check PIHOLE_PASSWORD"
    assert warn(httpx.Response(429, json={})) == "Pi-hole: login refused by rate limiting, retrying"
