"""Hostile configuration: every setting the code reads, given values nobody
should set. The app must still start, serve its page and API without a server
error, keep scripts out of the page, and say what it ignored.

The setting list comes from the same scan the Unraid drift check uses, so a new
setting is covered the day it's added.
"""
import importlib.util
import logging
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from tests.test_http_surface import build

ROOT = Path(__file__).resolve().parents[1]


def _code_env() -> list[str]:
    spec = importlib.util.spec_from_file_location("utc", ROOT / ".github/scripts/unraid_template_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return sorted(mod.code_env())


SETTINGS = _code_env()
SCRIPT = "<script>alert(1)</script>"
HOSTILE = {
    "empty": "",
    "spaces": "   ",
    "newlines": "a\nb\r\nc",
    "markup": f'"\'>{SCRIPT}<img src=x onerror=alert(2)>',
    "js-url": "javascript:alert(1)",
    "long": "x" * 100_000,
    "unicode": "ⓟⓘ-\U0001F47E-‮evil​",
    "regex-junk": "([unclosed,*bad,(?P<x>",
    "numbers": "-1e309",
    "placeholder": "CHANGE.ME",
}


def _get_all(app):
    with TestClient(app.app, raise_server_exceptions=False) as c:
        return [c.get(p) for p in ("/", "/api/pihole/stats", "/api/pihole2/stats", "/api/2p/status")]


@pytest.fixture
def errors(caplog):
    caplog.set_level(logging.WARNING)
    yield lambda: [r for r in caplog.records if r.exc_info]   # a refused setting is an error by design; a traceback never is


def test_the_scan_sees_the_settings():
    for name in ("RETURN_URL", "BG_IMAGE", "BG_MODE", "BLOCKER_URL", "BLOCKER2_IGNORE_DOMAINS", "IGNORE_CLIENTS",
                 "PIHOLE_PASSWORD", "BLOCKY_LOG_DIR", "TECHNITIUM_TOTP", "READ_ONLY"):
        assert name in SETTINGS, name


@pytest.mark.parametrize("kind", HOSTILE, ids=list(HOSTILE))
def test_every_setting_survives_hostile_values(kind, tmp_path, errors):
    # All at once: a hostile value in every setting the app reads, on top of a working Pi-hole + AdGuard pair.
    env = {name: HOSTILE[kind] for name in SETTINGS if not name.endswith("_FILE")}
    for keep in ("PIHOLE_URL", "PIHOLE_PASSWORD", "BLOCKER2_URL", "BLOCKER2_TYPE", "BLOCKER2_USERNAME",
                 "BLOCKER2_PASSWORD", "PROVIDER"):
        env.pop(keep, None)
    app = build(tmp_path, **env)
    for r in _get_all(app):
        assert r.status_code < 500, (kind, r.request.url, r.status_code)
        assert SCRIPT not in r.text and "<img src=x" not in r.text, (kind, r.request.url)
    assert not errors(), [r.getMessage()[:200] for r in errors()]


@pytest.mark.parametrize("name", SETTINGS)
def test_each_setting_alone_never_breaks_startup(name, tmp_path, errors):
    # One hostile value at a time, so a crash names the setting that caused it.
    for value in (HOSTILE["markup"], HOSTILE["long"], HOSTILE["newlines"]):
        app = build(tmp_path, **{name: value})
        for r in _get_all(app):
            assert r.status_code < 500, (name, r.request.url)
            assert SCRIPT not in r.text, (name, r.request.url)
    assert not errors(), [r.getMessage()[:200] for r in errors()]


# ── RETURN_URL: ESC can't be turned into a script ────────────────────────────

SCRIPT_URLS = [
    "javascript:alert(1)", "JaVaScRiPt:alert(1)", " javascript:alert(1)", "\tjavascript:alert(1)",
    "java\tscript:alert(1)", "java\nscript:alert(1)", "\x01javascript:alert(1)",
    "vbscript:msgbox(1)", "data:text/html,<script>alert(1)</script>", "blob:http://x/1",
]


@pytest.mark.parametrize("url", SCRIPT_URLS, ids=range(len(SCRIPT_URLS)))
def test_return_url_refuses_script_schemes(url, tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    app = build(tmp_path, RETURN_URL=url)
    assert app.RETURN_URL == ""
    assert "ESC is off" in caplog.text


@pytest.mark.parametrize("url", ["https://home.example/", "http://192.168.1.10:8123", "//dash.example",
                                 "/", "../back", "homeassistant://navigate/lovelace", "  https://padded.example  "])
def test_return_url_keeps_what_the_docs_promise(url, tmp_path):
    assert build(tmp_path, RETURN_URL=url).RETURN_URL == url.strip()


def test_escape_handler_normalizes_like_the_server():
    # The page re-checks the URL before navigating; it must strip what browsers strip, like the server does.
    js = (ROOT / "static/js/game.js").read_text()
    assert "/^(javascript|vbscript|data|blob):/i.test(ret.replace(/[\\t\\n\\r]/g, '').replace(/^[\\x00-\\x20]+/, ''))" in js


# ── Background settings ──────────────────────────────────────────────────────

@pytest.mark.parametrize("value,image,mode", [
    ("   ", "", "starfield"), ("", "", "starfield"), ("/bg/sky.jpg", "/bg/sky.jpg", "image"),
    (" https://x.example/a.png ", "https://x.example/a.png", "image"), ("javascript:alert(1)", "", "starfield"),
    ("sky.jpg", "", "starfield"), ("file:///etc/passwd", "", "starfield"),
])
def test_bg_image(value, image, mode, tmp_path):
    app = build(tmp_path, BG_IMAGE=value)
    assert (app.BG_IMAGE, app.BG_MODE) == (image, mode)


@pytest.mark.parametrize("name,value,expect", [
    ("BG_MODE", " Nebula ", "nebula"), ("BG_MODE", "plaid", "starfield"), ("BG_MODE", "image", "starfield"),
    ("SKY_PRESET", "ORION", "orion"), ("SKY_PRESET", "andromeda", "summer_triangle"),
])
def test_choices_are_checked(name, value, expect, tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    app = build(tmp_path, **{name: value})
    assert getattr(app, name) == expect
    assert (expect == value.strip().lower()) or f"{name}=" in caplog.text


# ── Ignore lists ─────────────────────────────────────────────────────────────

def test_bad_ignore_patterns_are_skipped_and_named(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    app = build(tmp_path, IGNORE_DOMAINS="good\\.example,([broken,,  ,*", BLOCKER2_IGNORE_CLIENTS="(?P<")
    from core import config
    domains, clients = config.ignore_patterns("pihole", 1)
    assert [p.pattern for p in domains] == ["good\\.example"]
    assert config.ignore_patterns("adguard", 2)[1] == []
    assert "IGNORE_DOMAINS: invalid pattern" in caplog.text and "BLOCKER2_IGNORE_CLIENTS: invalid pattern" in caplog.text
    assert app.app is not None


def test_echoed_values_are_capped(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    build(tmp_path, PROVIDER="y" * 100_000, BLOCKER2_TYPE="z" * 100_000, BG_MODE="w" * 100_000)
    with TestClient(build(tmp_path, BLOCKER_URL="http://h", BLOCKER_TYPE="q" * 100_000).app):
        pass
    assert caplog.records and max(len(r.getMessage()) for r in caplog.records) < 1000


@pytest.mark.parametrize("value", ["junk", " PiHole ", "", "   "])
def test_legacy_provider_falls_back_to_pihole(value, tmp_path):
    app = build(tmp_path, PROVIDER=value)
    assert app.PROVIDER == "pihole"
    with TestClient(app.app) as c:
        assert c.get("/").status_code == 200
