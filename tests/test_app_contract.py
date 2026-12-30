"""app.py, exactly: the startup report (with color on, so every argument shows), the
response headers and error bodies, the stats and scan routes, the HTTP client, and the
page context. Written from the mutmut survivors of 2026-11-24."""
import asyncio
import importlib
import logging
import os
import sys
from unittest.mock import patch

import httpx
import pytest
from starlette.testclient import TestClient

from core import banner as B


def fresh(env):
    for m in [k for k in sys.modules if k.startswith("core") or k == "app"]:
        del sys.modules[m]
    base = {"RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    base.update(env)
    with patch.dict(os.environ, base, clear=True):
        return importlib.import_module("app")


def settle(app, slot, answers, *, reminder=None):
    seq = list(answers)
    sleeps = []

    async def fake_identify(client, root):
        return seq.pop(0)

    async def fake_sleep(d):
        sleeps.append(d)
    patches = [patch.object(app, "identify", fake_identify), patch.object(app.asyncio, "sleep", fake_sleep),
               patch.object(app, "_monotonic", lambda: 1000.0 + sum(sleeps)), patch.object(app, "_COLOR", True)]
    if reminder is not None:
        patches.append(patch.object(app, "_FIRST_REMINDER", reminder))
    for p in patches:
        p.start()
    try:
        asyncio.run(app._settle(slot, None))
    finally:
        for p in patches:
            p.stop()
    return sleeps


def story(caplog):
    return [(r.levelno, r.getMessage()) for r in caplog.records if r.name == "ph-intercept"]


@pytest.fixture(autouse=True)
def _info(caplog):
    caplog.set_level(logging.INFO, logger="ph-intercept")


I, E, W = logging.INFO, logging.ERROR, logging.WARNING
TWO = {"BLOCKER_URL": "http://h1", "BLOCKER_TYPE": "blocky"}


# ── Startup report ────────────────────────────────────────────────────────────

def test_a_config_error_is_reported_on_its_own_side(caplog):
    app = fresh({"BLOCKER_URL": "http://h:53"})
    settle(app, 1, [])
    (lvl, msg), *_ = story(caplog)
    assert lvl == E and msg == B.problem(1, f"not started: {app.SIDE1.error}", True)
    assert app._P1.error == app.SIDE1.error and app._P1_SPOKE.is_set()


def test_side_two_errors_name_side_two(caplog):
    app = fresh({**TWO, "BLOCKER2_URL": "https://h2", "BLOCKER2_TYPE": "pihole"})
    settle(app, 2, [("blocky", "")])
    msg = "BLOCKER2_TYPE says pihole, but https://h2 answers like Blocky"
    assert story(caplog) == [(E, B.problem(2, f"not started: {msg}", True))]
    assert app._P2.error == msg and not app._P1_SPOKE.is_set()


def test_side_two_certificate_and_unknown_server(caplog):
    app = fresh({**TWO, "BLOCKER2_URL": "https://h2"})
    settle(app, 2, [(None, "certificate")])
    msg = ("https://h2 has an HTTPS certificate this container doesn't trust. For a self-signed "
           "certificate, set BLOCKER2_VERIFY_SSL to false")
    assert story(caplog) == [(E, B.problem(2, f"not started: {msg}", True))]
    caplog.clear()
    app = fresh({**TWO, "BLOCKER2_URL": "https://h2"})
    settle(app, 2, [(None, "weird")])
    msg = "could not tell which ad-blocker is at https://h2: weird. Check BLOCKER2_URL, or set BLOCKER2_TYPE"
    assert story(caplog) == [(E, B.problem(2, f"not started: {msg}", True))]


def test_slot_one_problems_mark_player_one_as_spoken(caplog):
    for answers in ([("blocky", "")], [(None, "certificate")], [(None, "weird")]):
        app = fresh({"BLOCKER_URL": "https://h", "BLOCKER_TYPE": "pihole"} if answers[0][0] else {"BLOCKER_URL": "https://h"})
        settle(app, 1, answers)
        assert app._P1_SPOKE.is_set()
        assert story(caplog)[-1][1].startswith(B.problem(1, "not started: ", True)[:20])
        caplog.clear()


def test_an_unconfirmed_type_is_used_as_configured(caplog):
    app = fresh({"BLOCKER_URL": "http://h", "BLOCKER_TYPE": "blocky"})
    settle(app, 1, [(None, "unreachable")])
    s = story(caplog)
    assert s[0] == (I, B.side(1, "could not confirm Blocky at http://h (unreachable); using it as configured", color=True))
    assert s[1] == (I, B.side(1, "Blocky", "http://h", "", color=True))


def test_a_confirmed_type_says_so(caplog):
    app = fresh({"BLOCKER_URL": "http://h", "BLOCKER_TYPE": "blocky"})
    settle(app, 1, [("blocky", "")])
    assert story(caplog)[0] == (I, B.side(1, "Blocky", "http://h", "confirmed", color=True))


def test_waiting_and_reminders(caplog):
    app = fresh({"BLOCKER_URL": "http://h"})
    settle(app, 1, [(None, "unreachable")] * 3 + [("blocky", "")], reminder=2.5)
    s = story(caplog)
    assert s[0] == (I, B.side(1, "waiting for http://h to answer", color=True))
    assert s[1] == (W, B.problem(1, f"still no answer from http://h after {B.elapsed(2.5)}", True))
    assert s[2] == (I, B.side(1, "Blocky", "http://h", f"detected after {B.elapsed(1 + 1.5 + 2.25)}", color=True))


def test_waiting_for_adguard_setup(caplog):
    app = fresh({"BLOCKER_URL": "http://h:3000"})
    seen = []
    real = app._P1.fail
    with patch.object(app._P1, "fail", lambda m: (seen.append(m), real(m))):
        settle(app, 1, [(None, "adguard-setup")] * 3 + [(None, "unreachable"), ("adguard", "")], reminder=2.5)
    s = story(caplog)
    what = "AdGuard Home at http://h:3000 to finish its setup (open it in a browser)"
    assert s[0] == (I, B.side(1, f"waiting for {what}", color=True))
    assert s[1] == (W, B.problem(1, f"AdGuard Home at http://h:3000 still hasn't finished its setup after {B.elapsed(2.5)}", True))
    assert s[2] == (I, B.side(1, "waiting for http://h:3000 to answer", color=True))
    assert seen[0] == f"waiting for {what}" and seen[-1] == "waiting for http://h:3000 to answer"


def test_credentials_missing_after_detection(caplog):
    app = fresh({"BLOCKER_URL": "http://h:5380"})
    settle(app, 1, [("technitium", "")])
    err = app._P1.error
    assert story(caplog) == [(E, B.problem(1, f"not started: {err}", True))] and app._P1_SPOKE.is_set()


def test_side_two_binds_its_own_dashboard(caplog):
    app = fresh({**TWO, "BLOCKER2_URL": "http://h2:3000", "BLOCKER2_USERNAME": "u", "BLOCKER2_PASSWORD": "p"})
    settle(app, 2, [("adguard", "")])
    assert app._P2.provider == "adguard" and app._P2_DASHBOARD == "http://h2:3000/"
    assert story(caplog)[0] == (I, B.side(2, "AdGuard Home", "http://h2:3000/control", "detected", color=True))


def test_side_one_mirrors_a_legacy_side_two(caplog):
    app = fresh({"BLOCKER_URL": "http://h:5380", "BLOCKER_TOKEN": "t", "TECHNITIUM2_URL": "http://t2:5380"})
    settle(app, 1, [("technitium", "")])
    assert app.SIDE2.provider == "technitium" and app._P2.provider == "technitium"
    lines = [m for _, m in story(caplog)]
    assert B.side(1, "Technitium", "http://h:5380", "detected", color=True) in lines
    assert B.side(2, "Technitium", "http://t2:5380", "", color=True) in lines


def test_report_side_lines(caplog):
    app = fresh({"PROVIDER": "pihole", "PIHOLE_URL": "http://p/api", "PIHOLE_PASSWORD": "x"})
    with patch.object(app, "_COLOR", True):
        app._report_side(1, "ok")
        app._report_side(2)
    assert story(caplog) == [
        (I, B.side(1, "Pi-hole", "http://p/api", "ok", color=True)),
        (I, B.detail("PIHOLE_* settings, password set", color=True)),
        (I, B.side(2, "not configured", color=True)),
    ]


def test_report_side_legacy_second_and_tokens(caplog):
    app = fresh({"PROVIDER": "technitium", "TECHNITIUM_URL": "http://t:5380", "TECHNITIUM_USER": "u",
                 "TECHNITIUM_PASSWORD": "p", "TECHNITIUM2_URL": "http://t2:5380", "TECHNITIUM2_TOKEN": "tok"})
    with patch.object(app, "_COLOR", True):
        app._report_side(2)
    assert story(caplog) == [
        (I, B.side(2, "Technitium", "http://t2:5380", "", color=True)),
        (I, B.detail("TECHNITIUM2_* settings, username not set, password not set, token set", color=True)),
    ]


def test_report_side_new_style_notes_and_unused(caplog):
    app = fresh({"BLOCKER_URL": "http://h:3000", "BLOCKER_USERNAME": "u", "BLOCKER_PASSWORD": "p", "BLOCKER_TOKEN": "t"})
    app.SIDE1.provider = "adguard"
    app._P1.bind("adguard")
    app.SIDE1.notes.append("a note")
    with patch.object(app, "_COLOR", True):
        app._report_side(1, "detected")
    s = [m for _, m in story(caplog)]
    assert s[0] == B.side(1, "AdGuard Home", "http://h:3000/control", "detected", color=True)
    assert s[1] == B.detail("BLOCKER_* settings, username set, password set", color=True)
    assert B.detail("a note", color=True) in s
    assert s[-1] == B.detail("BLOCKER_TOKEN isn't needed for AdGuard Home, so it's ignored", color=True)


def test_report_side_before_detection(caplog):
    app = fresh({"BLOCKER_URL": "http://h", "BLOCKER2_URL": "http://h2"})
    app._P2.fail("boom")
    with patch.object(app, "_COLOR", True):
        app._report_side(1)
        app._report_side(2)
    assert story(caplog) == [(I, B.side(1, "waiting for the ad-blocker", color=True)),
                             (I, B.side(2, "not started: boom", color=True))]
    assert app._P1_SPOKE.is_set()


# ── Middleware and routes ─────────────────────────────────────────────────────

def client_for(app):
    return TestClient(app.app, raise_server_exceptions=False)


def test_refusals_have_exact_bodies():
    app = fresh({"PROVIDER": "pihole", "PIHOLE_URL": "http://p/api"})
    c = client_for(app)
    r = c.post("/api/pihole/toggle", headers={"sec-fetch-site": "cross-site"}, content=b"{}")
    assert r.status_code == 403 and r.json() == {"error": "cross-site request refused"}
    r = c.post("/api/pihole/toggle", headers={"content-length": str(64 * 1024 + 1)}, content=b"{}")
    assert r.status_code == 413 and r.json() == {"error": "request body too large"}


def test_an_unhandled_error_is_logged_and_hidden(caplog):
    app = fresh({"PROVIDER": "pihole", "PIHOLE_URL": "http://p/api"})

    async def boom(*a):
        raise RuntimeError("boom")
    with patch.object(app, "get_stats", boom), caplog.at_level(logging.ERROR, logger="ph-intercept"):
        r = client_for(app).get("/api/pihole/stats")
    assert r.status_code == 500 and r.text == "Internal Server Error"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert [x.getMessage() for x in caplog.records if x.levelno == logging.ERROR] == \
        ["Unhandled error on GET /api/pihole/stats"]


@pytest.mark.parametrize("name,cache", [("x.woff2", "public, max-age=31536000, immutable"),
                                        ("x.woff", "public, max-age=31536000, immutable"),
                                        ("x.ttf", "public, max-age=31536000, immutable"),
                                        ("x.otf", "public, max-age=31536000, immutable"),
                                        ("x.css", "public, max-age=3600")])
def test_static_cache_headers(name, cache):
    app = fresh({"PROVIDER": "pihole", "PIHOLE_URL": "http://p/api"})
    r = client_for(app).get(f"/static/{name}")
    assert r.headers["Cache-Control"] == cache


def _stats_payload():
    return {"percent": 1.5, "queries": 10, "blocked": 2, "no_error": 7, "gravity": 99, "blocking": True,
            "block_timer": 30, "extra": "dropped"}


def test_p1_and_p2_stats_payloads():
    app = fresh({"PROVIDER": "pihole", "PIHOLE_URL": "http://p/api", "PIHOLE2_URL": "http://p2/api",
                 "PIHOLE2_PASSWORD": "x"})
    seen = []

    async def stats(client):
        seen.append(client)
        return _stats_payload()
    app._http_client, app._http_client2 = "C1", "C2"
    with patch.object(app, "get_stats", stats), patch.object(app, "get_p2_stats", stats):
        c = client_for(app)
        want = {k: v for k, v in _stats_payload().items() if k != "extra"}
        assert c.get("/api/pihole/stats").json() == want
        assert c.get("/api/pihole2/stats").json() == want
    assert seen == ["C1", "C2"]
    app._http_client2 = None
    assert client_for(app).get("/api/pihole2/stats").json() == {}


def test_p2_stats_report_the_detected_provider():
    app = fresh({"BLOCKER_URL": "http://h", "BLOCKER2_URL": "http://h2"})
    app._P2.bind("blocky")
    app._http_client2 = "C2"

    async def none(c):
        return None

    async def some(c):
        return {"queries": 1}
    with patch.object(app, "get_p2_stats", none):
        assert client_for(app).get("/api/pihole2/stats").json() == {"provider": "blocky"}
    with patch.object(app, "get_p2_stats", some):
        assert client_for(app).get("/api/pihole2/stats").json()["provider"] == "blocky"


def test_scan_side_passes_its_slot_and_client():
    app = fresh({"PROVIDER": "pihole", "PIHOLE_URL": "http://p/api", "PIHOLE2_URL": "http://p2/api",
                 "PIHOLE2_PASSWORD": "x"})
    calls = []

    async def fake_scan(slot, fn, client, domain, admin=False):
        assert admin is False, "no ADMIN_KEY set, so no browser is unlocked"
        calls.append((slot, fn, client, domain))
        return {"error": "bad domain"} if domain == "bad" else {"ok": slot}
    app._http_client, app._http_client2 = "C1", "C2"
    with patch.object(app, "run_scan", fake_scan):
        c = client_for(app)
        assert c.get("/api/pihole/scan?domain=a.example").json() == {"ok": 1}
        assert c.get("/api/pihole2/scan?domain=b.example").json() == {"ok": 2}
        r = c.get("/api/pihole/scan?domain=bad")
        assert r.status_code == 400
        c.get("/api/pihole/scan")
    assert calls[0] == (1, app._P1.scan, "C1", "a.example") and calls[1] == (2, app._P2.scan, "C2", "b.example")
    assert calls[-1][3] == ""
    app._http_client2 = None
    r = client_for(app).get("/api/pihole2/scan?domain=a")
    assert r.status_code == 400 and r.json() == {"error": "not configured"}


def test_http_client_settings():
    app = fresh({"PROVIDER": "pihole", "PIHOLE_URL": "http://p/api"})
    c = app._client(False)
    assert c.timeout == httpx.Timeout(1.5) and c.headers["User-Agent"] == "ph-intercept"
    assert isinstance(c._transport, app._CappedTransport)
    inner = c._transport._inner
    assert isinstance(inner, httpx.AsyncHTTPTransport)
    assert inner._pool._ssl_context.verify_mode.name == "CERT_NONE"
    strict = app._client(True)._transport._inner._pool._ssl_context
    assert strict.verify_mode.name == "CERT_REQUIRED"


def test_page_context(tmp_path):
    app = fresh({"PROVIDER": "pihole", "PIHOLE_URL": "http://p/api", "SKY_PRESET": "nope",
                 "RETURN_URL": "http://home.example/", "PIHOLE2_URL": "http://p2/api", "PIHOLE2_PASSWORD": "x"})
    seen = {}
    real = app.templates.TemplateResponse

    def capture(request, name, ctx):
        seen.update(ctx)
        return real(request, name, ctx)
    with patch.object(app.templates, "TemplateResponse", capture):
        assert client_for(app).get("/").status_code == 200
    assert seen["provider"] == "pihole" and seen["p2_provider"] == "pihole"
    assert seen["bg_config"]["return_url"] == "http://home.example/"
    assert (seen["bg_config"]["sky_ra"], seen["bg_config"]["sky_dec"]) == \
        (app.SKY_PRESETS["summer_triangle"]["ra"], app.SKY_PRESETS["summer_triangle"]["dec"])


def test_page_waits_for_both_slots():
    app = fresh({"BLOCKER_URL": "http://h", "BLOCKER2_URL": "http://h2"})
    waited = []

    async def fake_wait(target, seconds=3.0):
        waited.append(target)
    with patch.object(app, "_await_settled", fake_wait):
        client_for(app).get("/")
    assert waited == [app._P1, app._P2]


def test_p2_provider_comes_from_side_two():
    app = fresh({"PROVIDER": "pihole", "PIHOLE_URL": "http://p/api", "BLOCKER2_URL": "http://h2"})
    app._P2.bind("blocky")
    seen = {}
    real = app.templates.TemplateResponse

    def capture(request, name, ctx):
        seen.update(ctx)
        return real(request, name, ctx)
    with patch.object(app.templates, "TemplateResponse", capture), patch.object(app, "_await_settled", lambda *a, **k: asyncio.sleep(0)):
        client_for(app).get("/")
    assert (seen["provider"], seen["p2_provider"]) == ("pihole", "blocky")
