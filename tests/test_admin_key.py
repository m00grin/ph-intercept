"""ADMIN_KEY (issue #68): a browser that types the key sees and does what HIDE_CLIENT, HIDE_DOMAIN,
and READ_ONLY keep from everyone else; every other browser is unchanged.

Covers the key policy (blank is off and quiet, weak keys are refused and logged without the key,
nothing ever falls back to no key), the unlock and lock routes, the cookie (HttpOnly, SameSite,
a token never the key, a name per key so two copies on one host don't collide, Secure only over
HTTPS), wrong-key slowdown, and every place the per-browser view applies: the page flags, the
READ_ONLY guard, scans, the hangar, and the live stream."""
import asyncio
import importlib
import logging
import os
import re
import sys
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from tests.test_http_surface import build

GOOD = "correct horse battery"
LOCKED_UP = {"READ_ONLY": "true", "HIDE_CLIENT": "true", "HIDE_DOMAIN": "true"}


def config_with(raw, caplog):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    env = {"RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    if raw is not None:
        env["ADMIN_KEY"] = raw
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="ph-intercept"), patch.dict(os.environ, env, clear=True):
        cfg = importlib.import_module("core.config")
    return cfg.ADMIN_KEY, caplog.text


# ── Key policy ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw", [None, "", " ", "   ", "\t", "\n "])
def test_unset_blank_and_whitespace_are_off_and_quiet(raw, caplog):
    key, log = config_with(raw, caplog)
    assert key == "" and "ADMIN_KEY" not in log


@pytest.mark.parametrize("raw, why", [
    (".", "1 characters"), ("x", "1 characters"), ("1234", "4 characters"), ("abc def", "7 characters"),
    ("aaaaaaaa", "one character repeated"), ("........", "one character repeated"),
    ("password", "common"), ("PASSWORD", "common"), ("Password1!", "common"), ("password123", "common"),
    ("12345678", "common"), ("qwertyuiop", "common"), ("iloveyou", "common"), ("Sunshine2026", "common"),
    ("pihole2024", "anyone would try"), ("Pi-hole!", "anyone would try"), ("ph-intercept", "anyone would try"),
    ("AdGuardHome", "anyone would try"), ("technitium1", "anyone would try"), ("Admin2026!!", "anyone would try"),
    ("administrator", "anyone would try"), ("blocky123", "anyone would try"),
])
def test_weak_keys_turn_admin_off_and_say_why(raw, why, caplog):
    key, log = config_with(raw, caplog)
    assert key == "", raw
    assert "ADMIN_KEY ignored" in log and why in log and "openssl rand" in log
    # The whole message is one of a few fixed sentences, so the key can't be in it.
    lines = [ln for ln in log.splitlines() if "ADMIN_KEY" in ln]
    assert len(lines) == 1 and re.search(
        r"ADMIN_KEY ignored \((\d+ characters, needs at least 8|one character repeated|it's on the list of the "
        r"most common passwords|it's a word anyone would try first here)\); admin unlock is off\. Pick another "
        r"key, for example the output of: openssl rand -base64 24$", lines[0]), lines


@pytest.mark.parametrize("raw", ["poopbutt", "abcd1235", "  poopbutt  ", GOOD, "Zq8!vX2#", "9f86d081884c7d65"])
def test_keys_of_eight_or_more_that_are_not_on_the_lists_work(raw, caplog):
    key, log = config_with(raw, caplog)
    assert key == raw.strip() and "ADMIN_KEY" not in log


def test_seven_characters_is_one_short(caplog):
    assert config_with("abcdefz", caplog)[0] == ""
    assert config_with("abcdefzz", caplog)[0] == "abcdefzz"


def file_config(tmp_path, caplog, **env):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    base = {"RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle", **env}
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="ph-intercept"), patch.dict(os.environ, base, clear=True):
        return importlib.import_module("core.config").ADMIN_KEY, caplog.text


def test_admin_key_file_reads_a_docker_secret(tmp_path, caplog):
    secret = tmp_path / "admin_key"
    secret.write_text(GOOD + "\n")
    assert file_config(tmp_path, caplog, ADMIN_KEY_FILE=str(secret)) == (GOOD, "")
    # ADMIN_KEY wins when both are set, like the other *_FILE settings.
    assert file_config(tmp_path, caplog, ADMIN_KEY="from the env var", ADMIN_KEY_FILE=str(secret))[0] == "from the env var"
    # The file's key goes through the same policy.
    secret.write_text("password")
    key, log = file_config(tmp_path, caplog, ADMIN_KEY_FILE=str(secret))
    assert key == "" and "ADMIN_KEY ignored" in log


def test_an_unreadable_admin_key_file_is_off_and_says_so(tmp_path, caplog):
    key, log = file_config(tmp_path, caplog, ADMIN_KEY_FILE=str(tmp_path / "missing"))
    assert key == "" and "ADMIN_KEY_FILE: could not read" in log and "admin unlock is off" in log


def test_the_common_list_ships_in_the_image_folder():
    from pathlib import Path
    words = (Path(__file__).resolve().parents[1] / "core" / "common_keys.txt").read_text().split()
    assert len(words) >= 150 and "password" in words and "12345678" in words
    assert words == [w.lower() for w in words], "the list is compared lowercased"
    assert all(len(w) >= 7 for w in words), "shorter ones are already refused by length"


# ── Off unless set ────────────────────────────────────────────────────────────

def test_without_a_key_nothing_changes(tmp_path):
    app = build(tmp_path, **LOCKED_UP)
    with TestClient(app.app) as c:
        assert c.post("/api/admin/unlock", json={"key": GOOD}).status_code == 404
        page = c.get("/").text
        assert "window.ADMIN_ENABLED = false" in page and "window.READ_ONLY = true" in page
        assert c.post("/api/pihole/toggle", json={"enable": True}).json() == {"error": "read-only mode"}
        assert c.post("/api/admin/lock").status_code == 200


def test_a_weak_key_fails_closed(tmp_path):
    app = build(tmp_path, ADMIN_KEY="password", **LOCKED_UP)
    with TestClient(app.app) as c:
        assert c.post("/api/admin/unlock", json={"key": "password"}).status_code == 404
        assert "window.ADMIN_ENABLED = false" in c.get("/").text
        assert c.post("/api/pihole/toggle", json={"enable": True}).status_code == 403


# ── Unlock, the cookie, and lock ──────────────────────────────────────────────

@pytest.fixture
def admin_app(tmp_path):
    return build(tmp_path, ADMIN_KEY=GOOD, **LOCKED_UP)


def unlock(c, key=GOOD):
    return c.post("/api/admin/unlock", json={"key": key})


def test_a_wrong_key_is_refused_and_sets_nothing(admin_app):
    with TestClient(admin_app.app) as c:
        for bad in ("nope nope nope", GOOD + "x", GOOD.upper(), "", None, 123, ["x"]):
            r = c.post("/api/admin/unlock", json={"key": bad})
            assert r.status_code == 403 and r.json() == {"error": "wrong key"} and "set-cookie" not in r.headers
        assert c.post("/api/admin/unlock", content=b"not json", headers={"Content-Type": "application/json"}).status_code == 400


def test_the_right_key_sets_a_cookie_that_holds_a_token_not_the_key(admin_app):
    admin = admin_app._admin
    with TestClient(admin_app.app) as c:
        r = unlock(c, "  " + GOOD + " ")
        # The page applies this view in place, without a reload.
        assert r.status_code == 200 and r.json() == {"admin": True, "read_only": False, "hide_client": False, "hide_domain": False}
        cookie = r.headers["set-cookie"]
        assert cookie.startswith(admin.COOKIE + "=") and admin.COOKIE.startswith("phi_admin_")
        low = cookie.lower()
        assert "httponly" in low and "samesite=lax" in low and "path=/" in low and "max-age=" in low
        assert "secure" not in low, "plain http on a home network must still work"
        assert GOOD not in cookie and GOOD.replace(" ", "") not in cookie
        assert len(c.cookies.get(admin.COOKIE)) == 64


def test_secure_is_added_over_https(admin_app):
    with TestClient(admin_app.app, base_url="https://testserver") as c:
        assert "secure" in unlock(c).headers["set-cookie"].lower()


def test_unlocked_sees_and_does_everything_and_locked_is_unchanged(admin_app):
    with TestClient(admin_app.app) as locked:
        mine = TestClient(admin_app.app)   # a second browser on the same running app
        mine.portal = locked.portal
        assert unlock(mine).status_code == 200
        page = mine.get("/").text
        for flag in ("READ_ONLY", "HIDE_CLIENT", "HIDE_DOMAIN"):
            assert f"window.{flag} = false" in page
        assert "window.ADMIN = true" in page and "window.ADMIN_ENABLED = true" in page
        assert mine.post("/api/pihole/toggle", json={"enable": True}).status_code == 200
        assert mine.get("/api/ships").json()["read_only"] is False

        page = locked.get("/").text
        for flag in ("READ_ONLY", "HIDE_CLIENT", "HIDE_DOMAIN"):
            assert f"window.{flag} = true" in page
        assert "window.ADMIN = false" in page and "window.ADMIN_ENABLED = true" in page
        assert locked.post("/api/pihole/toggle", json={"enable": True}).json() == {"error": "read-only mode"}
        assert locked.get("/api/ships").json()["read_only"] is True
        assert locked.get("/api/pihole/scan", params={"domain": "a.example"}).status_code == 403


def test_a_forged_or_old_cookie_is_turned_away(tmp_path):
    old = build(tmp_path, ADMIN_KEY="the old key here", **LOCKED_UP)
    with TestClient(old.app) as c:
        unlock(c, "the old key here")
        old_name, old_value = old._admin.COOKIE, c.cookies.get(old._admin.COOKIE)
    new = build(tmp_path, ADMIN_KEY=GOOD, **LOCKED_UP)
    assert new._admin.COOKIE != old_name, "each key gets its own cookie name"
    with TestClient(new.app) as c:
        for name, value in ((old_name, old_value), (new._admin.COOKIE, old_value),
                            (new._admin.COOKIE, "0" * 64), (new._admin.COOKIE, GOOD), (new._admin.COOKIE, "")):
            c.cookies.clear()
            c.cookies.set(name, value)
            assert "window.ADMIN = false" in c.get("/").text, (name, value)
            assert c.post("/api/pihole/toggle", json={"enable": True}).status_code == 403


def test_two_copies_on_one_host_keep_separate_unlocks(tmp_path):
    a = build(tmp_path, ADMIN_KEY="first copy key", **LOCKED_UP)
    name_a = a._admin.COOKIE
    b = build(tmp_path, ADMIN_KEY="second copy key", **LOCKED_UP)
    assert name_a != b._admin.COOKIE


def test_lock_clears_this_browser_only(admin_app):
    # One app, two browsers: two running apps in one process would share its event-loop objects.
    with TestClient(admin_app.app) as c:
        unlock(c)
        other = dict(c.cookies)
        c.cookies.clear()
        unlock(c)
        r = c.post("/api/admin/lock")
        assert r.status_code == 200 and r.json() == {"admin": False, "read_only": True, "hide_client": True, "hide_domain": True}
        assert admin_app._admin.COOKIE in r.headers["set-cookie"] and "max-age=0" in r.headers["set-cookie"].lower()
        assert "window.ADMIN = false" in c.get("/").text
        c.cookies.clear()
        c.cookies.update(other)
        assert "window.ADMIN = true" in c.get("/").text


def test_unlock_and_lock_work_under_read_only_but_not_cross_site(admin_app):
    with TestClient(admin_app.app) as c:
        assert unlock(c).status_code == 200
        r = c.post("/api/admin/unlock", json={"key": GOOD}, headers={"Sec-Fetch-Site": "cross-site"})
        assert r.status_code == 403 and r.json() == {"error": "cross-site request refused"}


def test_the_key_never_reaches_the_log(admin_app, caplog):
    with caplog.at_level(logging.DEBUG), TestClient(admin_app.app) as c:
        unlock(c, "a wrong key value")
        unlock(c)
        c.get("/")
    assert GOOD not in caplog.text and "a wrong key value" not in caplog.text


# ── Wrong-key slowdown ────────────────────────────────────────────────────────

def test_ten_wrong_keys_from_one_address_pause_it_even_for_the_right_key(admin_app):
    admin = admin_app._admin
    with TestClient(admin_app.app) as c:
        for _ in range(admin.PER_ADDRESS):
            assert unlock(c, "wrong wrong wrong").status_code == 403
        r = unlock(c)
        assert r.status_code == 429 and "set-cookie" not in r.headers
        later = admin.time.monotonic() + admin.WINDOW + 1
        with patch.object(admin.time, "monotonic", return_value=later):
            assert unlock(c).status_code == 200


def test_guesses_sent_all_at_once_still_get_only_ten(admin_app):
    import httpx
    admin = admin_app._admin
    real_body = admin_app._json_body

    async def slow_body(request):
        await asyncio.sleep(0.05)
        return await real_body(request)

    async def burst():
        transport = httpx.ASGITransport(app=admin_app.app, client=("10.9.9.9", 5000))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            return await asyncio.gather(*(
                c.post("/api/admin/unlock", json={"key": "wrong wrong wrong"})
                for _ in range(admin.PER_ADDRESS * 4)))

    with patch.object(admin_app, "_json_body", slow_body):
        codes = [r.status_code for r in asyncio.run(burst())]
    assert codes.count(403) <= admin.PER_ADDRESS
    assert codes.count(429) >= admin.PER_ADDRESS * 3


def test_many_addresses_together_hit_the_overall_ceiling(admin_app):
    admin = admin_app._admin
    for n in range(admin.OVERALL):
        assert admin.check(f"10.0.{n // 250}.{n % 250}", "wrong wrong wrong") is None
    assert admin.blocked("192.168.1.50")
    assert not admin.blocked("192.168.1.50", now=admin.time.monotonic() + admin.WINDOW + 1)


def test_right_keys_never_count_against_anyone(admin_app):
    admin = admin_app._admin
    for _ in range(admin.PER_ADDRESS * 3):
        assert admin.check("10.0.0.5", GOOD) is not None
    assert not admin.blocked("10.0.0.5")


def test_the_miss_table_stays_bounded(admin_app):
    admin = admin_app._admin
    for n in range(5000):
        admin.check(f"a{n}", "wrong wrong wrong", now=0.0)
    assert len(admin._misses) <= 4097


def _cookie_parts(header):
    first, *rest = [x.strip().lower() for x in header.split(";")]
    return first.split("=")[0], sorted(x for x in rest if not x.startswith("expires="))


@pytest.mark.parametrize("scheme, secure", [("http", []), ("https", ["secure"])])
def test_the_cookie_word_for_word(admin_app, scheme, secure):
    """Lock has to name the cookie exactly as unlock set it, or a browser keeps the old one."""
    name = admin_app._admin.COOKIE
    with TestClient(admin_app.app, base_url=f"{scheme}://testserver") as c:
        assert _cookie_parts(unlock(c).headers["set-cookie"]) == \
            (name, sorted(["httponly", "max-age=34560000", "path=/", "samesite=lax", *secure]))
        assert _cookie_parts(c.post("/api/admin/lock").headers["set-cookie"]) == \
            (name, sorted(["httponly", "max-age=0", "path=/", "samesite=lax", *secure]))


def test_refusals_word_for_word(admin_app, tmp_path):
    slow_down = {"error": "too many wrong keys; try again in a few minutes"}
    with TestClient(admin_app.app) as c:
        with patch.object(admin_app._admin, "blocked", return_value=True):
            assert unlock(c).json() == slow_down
        with patch.object(admin_app._admin, "blocked", side_effect=[False, True]):     # used up while the body arrived
            r = unlock(c)
            assert r.status_code == 429 and r.json() == slow_down


def test_no_key_set_word_for_word(tmp_path):
    app = build(tmp_path, **LOCKED_UP)
    with TestClient(app.app) as c:
        assert unlock(c).json() == {"error": "no admin key is set"}


def test_wrong_keys_pause_only_the_address_that_sent_them(admin_app):
    with TestClient(admin_app.app, client=("10.0.0.1", 5000)) as c:
        for _ in range(admin_app._admin.PER_ADDRESS):
            assert unlock(c, "wrong wrong wrong").status_code == 403
        assert unlock(c).status_code == 429
        c._transport.client = ("10.0.0.2", 5000)
        assert unlock(c).status_code == 200


def test_a_browser_with_no_cookie_or_an_empty_one_is_locked(admin_app):
    admin = admin_app._admin
    assert not admin.is_admin({}) and not admin.is_admin({admin.COOKIE: ""}) and not admin.is_admin({admin.COOKIE: "XXXX"})


# ── Scans and the live stream follow the browser ─────────────────────────────

# One client per test here: scans share asyncio objects that belong to one running app.

def test_scans_follow_the_browser(admin_app):
    with TestClient(admin_app.app) as c:
        assert c.get("/api/pihole/scan", params={"domain": "tracker.example"}).status_code == 403
        unlock(c)
        r = c.get("/api/pihole/scan", params={"domain": "tracker.example"})
        assert r.status_code == 200 and "error" not in r.json() and "hidden" not in r.json()


def test_hidden_domain_scans_by_token_for_locked_and_by_name_for_unlocked(tmp_path):
    app = build(tmp_path, ADMIN_KEY=GOOD, HIDE_DOMAIN="true", HIDE_CLIENT="true")
    with TestClient(app.app) as c:
        assert c.get("/api/pihole/scan", params={"domain": "tracker.example"}).json() == {"error": "target no longer tracked"}
        token = sys.modules["core.redact"].public_domain("tracker.example")
        locked = c.get("/api/pihole/scan", params={"domain": token}).json()
        assert locked.get("hidden") is True and locked["queries"]["clients"] == []
        unlock(c)
        r = c.get("/api/pihole/scan", params={"domain": "tracker.example"})
        assert r.status_code == 200 and "error" not in r.json() and "hidden" not in r.json()


class Req:
    def __init__(self, cookies):
        self.cookies = cookies


def open_stream(app, cookies):
    added = []
    resp = app._event_stream(Req(cookies), 1, added.append, lambda q: None, lambda: None)
    gen = resp.body_iterator
    asyncio.run(gen.__anext__())
    return added[0], gen


def test_the_live_stream_marks_only_unlocked_tabs(admin_app):
    fo = sys.modules["core.fanout"]
    fo.ADMIN_QUEUES.clear()
    with TestClient(admin_app.app) as c:
        unlock(c)
        token = c.cookies.get(admin_app._admin.COOKIE)
    q_locked, g1 = open_stream(admin_app, {})
    q_mine, g2 = open_stream(admin_app, {admin_app._admin.COOKIE: token})
    q_forged, g3 = open_stream(admin_app, {admin_app._admin.COOKIE: "f" * 64})
    assert fo.ADMIN_QUEUES == {q_mine}
    for g in (g1, g2, g3):
        asyncio.run(g.aclose())
    assert not fo.ADMIN_QUEUES, "a closed tab is forgotten"
