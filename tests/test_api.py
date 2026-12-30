"""Integration tests for Starlette routes and middleware."""

import asyncio
import json
import os
import re
import sys
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from starlette.testclient import TestClient


# ── App factory ─────────────────────────────────────────────────────────────
# Patch pihole module before importing app so no real connections are made.

def _make_app(
    stats_return=None,
    toggle_return=None,
    gravity_return=None,
):
    mods = [k for k in sys.modules if k in ("app", "core.config", "core.pihole") or k.startswith("core")]
    for m in mods:
        del sys.modules[m]

    env = {
        "PIHOLE_URL": "http://pihole:8053/api",
        "PIHOLE_PASSWORD": "test",
        "PIHOLE_VERIFY_SSL": "true",
        "RETURN_URL": "",
        "BG_IMAGE": "",
        "BG_MODE": "starfield",
        "SKY_PRESET": "summer_triangle",
    }

    _stats = stats_return or {
        "percent": 15.5, "queries": 1000, "blocked": 155,
        "gravity": 90000, "blocking": True, "block_timer": None,
    }
    _toggle = toggle_return or {"blocking": True}
    _gravity = gravity_return or {"ok": True}

    with patch.dict(os.environ, env, clear=True):
        with patch("core.pihole.query_poller", new_callable=AsyncMock) as mock_poller, \
                patch("core.pihole.drop_session", new_callable=AsyncMock), \
                patch("core.pihole.get_pihole_stats", new_callable=AsyncMock) as mock_stats, \
                patch("core.pihole.toggle_blocking", new_callable=AsyncMock) as mock_toggle, \
                patch("core.pihole.trigger_gravity_update", new_callable=AsyncMock) as mock_gravity:

            mock_stats.return_value = _stats
            mock_toggle.return_value = _toggle
            mock_gravity.return_value = _gravity

            import app as app_module
            return app_module.app


# ── Index route ──────────────────────────────────────────────────────────────

def test_index_returns_html():
    _app = _make_app()
    with TestClient(_app, raise_server_exceptions=True) as client:
        resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "ph-intercept" in resp.text


def test_index_contains_bg_config_json():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/")
    assert 'id="bg-config"' in resp.text
    assert '"bg_mode"' in resp.text


def test_index_starfield_preload_present():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/")
    assert "stars-lite.json" in resp.text


def test_index_nebula_no_stars_preload():
    """When BG_MODE=nebula, stars-lite.json preload should be absent."""
    mods = [k for k in sys.modules if k in ("app", "core.config", "core.pihole") or k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    env = {
        "PIHOLE_URL": "http://pihole:8053/api", "PIHOLE_PASSWORD": "test",
        "PIHOLE_VERIFY_SSL": "true", "RETURN_URL": "", "BG_IMAGE": "",
        "BG_MODE": "nebula", "SKY_PRESET": "summer_triangle",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch("core.pihole.query_poller", new_callable=AsyncMock), \
                patch("core.pihole.drop_session", new_callable=AsyncMock), \
                patch("core.pihole.get_pihole_stats", new_callable=AsyncMock), \
                patch("core.pihole.toggle_blocking", new_callable=AsyncMock), \
                patch("core.pihole.trigger_gravity_update", new_callable=AsyncMock):
            import app as app_module
            _app = app_module.app
    with TestClient(_app) as client:
        resp = client.get("/")
  # No preload for stars-lite.json in nebula mode
    assert 'as="fetch"' not in resp.text or "stars-lite" not in resp.text


def test_index_pihole_dashboard_link_in_html():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/")
    assert "admin" in resp.text  # pihole_dashboard contains /admin


# ── Background config injection ──────────────────────────────────────────────
# The in-app background picker is client-side; these cover what the server injects
# so the picker + renderers can work (sky presets table, resolved config, scripts).

def _make_app_bg(bg_mode="starfield", bg_image="", sky_preset="summer_triangle"):
    """Build the app with specific background env for template-injection tests."""
    mods = [k for k in sys.modules if k in ("app", "core.config", "core.pihole") or k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    env = {
        "PIHOLE_URL": "http://pihole:8053/api", "PIHOLE_PASSWORD": "test",
        "PIHOLE_VERIFY_SSL": "true", "RETURN_URL": "",
        "BG_IMAGE": bg_image, "BG_MODE": bg_mode, "SKY_PRESET": sky_preset,
    }
    with patch.dict(os.environ, env, clear=True):
        with patch("core.pihole.query_poller", new_callable=AsyncMock), \
                patch("core.pihole.drop_session", new_callable=AsyncMock), \
                patch("core.pihole.get_pihole_stats", new_callable=AsyncMock), \
                patch("core.pihole.toggle_blocking", new_callable=AsyncMock), \
                patch("core.pihole.trigger_gravity_update", new_callable=AsyncMock):
            import app as app_module
            return app_module.app


def _bg_config(html):
    """Parse the JSON out of the <script id="bg-config"> block."""
    m = re.search(r'id="bg-config"[^>]*>(.*?)</script>', html, re.S)
    assert m, "bg-config script block not found"
    return json.loads(m.group(1))


def test_index_injects_sky_presets_table():
    _app = _make_app_bg()
    with TestClient(_app) as client:
        resp = client.get("/")
    assert "window.SKY_PRESETS" in resp.text
    for preset in ("summer_triangle", "orion", "scorpius", "southern_cross"):
        assert preset in resp.text


def test_index_bg_config_carries_sky_preset_and_coords():
    _app = _make_app_bg(sky_preset="orion")
    with TestClient(_app) as client:
        resp = client.get("/")
    cfg = _bg_config(resp.text)
    assert cfg["sky_preset"] == "orion"
    # Orion preset resolves to its RA/Dec so the client can aim the starfield.
    assert cfg["sky_ra"] == 5.60
    assert cfg["sky_dec"] == 0.00


def test_index_loads_bg_renderer_scripts():
    _app = _make_app_bg()
    with TestClient(_app) as client:
        resp = client.get("/")
    assert "bg-nebula.js" in resp.text
    assert "bg-outrun.js" in resp.text


def test_index_has_bg_mode_override_script():
    _app = _make_app_bg()
    with TestClient(_app) as client:
        resp = client.get("/")
    # The inline override sets the live source of truth the renderers gate on.
    assert "window._bgMode" in resp.text


def test_index_outrun_mode_resolves():
    _app = _make_app_bg(bg_mode="outrun")
    with TestClient(_app) as client:
        resp = client.get("/")
    assert _bg_config(resp.text)["bg_mode"] == "outrun"


def test_index_image_mode_when_bg_image_set():
    _app = _make_app_bg(bg_mode="starfield", bg_image="/bg/cabin.png")
    with TestClient(_app) as client:
        resp = client.get("/")
    cfg = _bg_config(resp.text)
    assert cfg["bg_mode"] == "image"        # BG_IMAGE forces image mode
    assert cfg["bg_image"] == "/bg/cabin.png"


def test_index_no_bg_image_leaves_it_blank():
    _app = _make_app_bg(bg_mode="dark")
    with TestClient(_app) as client:
        resp = client.get("/")
    cfg = _bg_config(resp.text)
    assert cfg["bg_mode"] == "dark"
    assert cfg["bg_image"] == ""            # CUSTOM stays disabled client-side


# ── Stats endpoint ────────────────────────────────────────────────────────────

def test_stats_returns_correct_shape():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/api/pihole/stats")
    assert resp.status_code == 200
    data = resp.json()
    assert set(data.keys()) == {"percent", "queries", "blocked", "no_error", "gravity", "blocking", "block_timer"}


def test_stats_returns_values():
    _app = _make_app(stats_return={
        "percent": 22.3, "queries": 500, "blocked": 111,
        "gravity": 75000, "blocking": True, "block_timer": None,
    })
    with TestClient(_app) as client:
        resp = client.get("/api/pihole/stats")
    data = resp.json()
    assert data["percent"] == 22.3
    assert data["queries"] == 500
    assert data["blocked"] == 111


def test_stats_returns_empty_dict_when_none():
    _app = _make_app(stats_return=None)
  # Override the mock to return None
    mods = [k for k in sys.modules if k in ("app", "core.config", "core.pihole") or k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    env = {
        "PIHOLE_URL": "http://pihole:8053/api", "PIHOLE_PASSWORD": "test",
        "PIHOLE_VERIFY_SSL": "true", "RETURN_URL": "", "BG_IMAGE": "",
        "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch("core.pihole.query_poller", new_callable=AsyncMock), \
                patch("core.pihole.drop_session", new_callable=AsyncMock), \
                patch("core.pihole.get_pihole_stats", return_value=None) as mock_stats, \
                patch("core.pihole.toggle_blocking", new_callable=AsyncMock), \
                patch("core.pihole.trigger_gravity_update", new_callable=AsyncMock):
            import app as app_module
            _app2 = app_module.app
    with TestClient(_app2) as client:
        resp = client.get("/api/pihole/stats")
    assert resp.status_code == 200
    assert resp.json() == {}


# ── Toggle endpoint ───────────────────────────────────────────────────────────

def test_toggle_enable():
    _app = _make_app(toggle_return={"blocking": True})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole/toggle", json={"enable": True})
    assert resp.status_code == 200
    assert resp.json() == {"blocking": True}


def test_toggle_disable():
    _app = _make_app(toggle_return={"blocking": False})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole/toggle", json={"enable": False})
    assert resp.status_code == 200
    assert resp.json()["blocking"] is False


def test_toggle_with_timer():
    _app = _make_app(toggle_return={"blocking": False})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole/toggle", json={"enable": False, "timer": 300})
    assert resp.status_code == 200


def test_toggle_empty_body_defaults_enable_true():
    _app = _make_app(toggle_return={"blocking": True})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole/toggle", json={})
    assert resp.status_code == 200


def test_toggle_error_response_forwarded():
    _app = _make_app(toggle_return={"error": "auth failed"})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole/toggle", json={"enable": True})
    assert resp.status_code == 200
    assert resp.json() == {"error": "auth failed"}


# ── Gravity update endpoint ───────────────────────────────────────────────────

def test_gravity_update_success():
    _app = _make_app(gravity_return={"ok": True})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole/gravity-update")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_gravity_update_error_forwarded():
    _app = _make_app(gravity_return={"error": "timeout"})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole/gravity-update")
    assert resp.status_code == 200
    assert resp.json() == {"error": "timeout"}


# ── Static file serving ───────────────────────────────────────────────────────

def test_static_css_served():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/static/css/game.css")
    assert resp.status_code == 200
    assert "text/css" in resp.headers["content-type"]


def test_static_js_served():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/static/js/game.js")
    assert resp.status_code == 200


def test_static_font_has_long_cache_header():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/static/fonts/Orbitron-Variable.woff2")
    assert resp.status_code == 200
    cc = resp.headers.get("cache-control", "")
    assert "immutable" in cc
    assert "31536000" in cc


def test_static_js_has_short_cache_header():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/static/js/game.js")
    cc = resp.headers.get("cache-control", "")
    assert "max-age=3600" in cc


def test_static_favicon_served():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/static/icons/favicon.ico")
    assert resp.status_code == 200


def test_static_stars_json_served():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/static/stars-lite.json")
    assert resp.status_code == 200


@pytest.mark.parametrize("path,ctype", [
    ("/static/icons/favicon.ico", "image/vnd.microsoft.icon"),
    ("/static/icons/apple-touch-icon.png", "image/png"),
    # Not linked from the page since 1.5.7, but dashboards (Homepage, Homarr...) may point at it.
    ("/static/icons/favicon.svg", "image/svg+xml"),
])
def test_icons_served(path, ctype):
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get(path)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith(ctype)


def test_static_nonexistent_returns_404():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/static/js/nonexistent.js")
    assert resp.status_code == 404


# ── SSE events endpoint ───────────────────────────────────────────────────────
# The SSE generator blocks on `await q.get()` once it starts streaming.
# We patch `add_ws_client` to intercept the queue and immediately put the
# `None` sentinel so the generator exits cleanly after the keepalive line,
# letting `client.get()` return a finite response we can inspect.

def _make_app_sse():
    """App variant where the SSE generator terminates after the keepalive."""
    mods = [k for k in sys.modules if k in ("app", "core.config", "core.pihole") or k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    env = {
        "PIHOLE_URL": "http://pihole:8053/api", "PIHOLE_PASSWORD": "test",
        "PIHOLE_VERIFY_SSL": "true", "RETURN_URL": "", "BG_IMAGE": "",
        "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch("core.pihole.query_poller", new_callable=AsyncMock), \
                patch("core.pihole.drop_session", new_callable=AsyncMock), \
                patch("core.pihole.get_pihole_stats", new_callable=AsyncMock), \
                patch("core.pihole.toggle_blocking", new_callable=AsyncMock), \
                patch("core.pihole.trigger_gravity_update", new_callable=AsyncMock):

  # Patch add_ws_client to immediately enqueue the terminal sentinel
            import core.pihole as _ph
            _orig_add = _ph.add_ws_client
            def _auto_close(q):
                _orig_add(q)
                q.put_nowait(None)  # sentinel → generator exits after keepalive

            with patch.object(_ph, "add_ws_client", side_effect=_auto_close):
                import app as app_module
                return app_module.app


def test_events_endpoint_returns_event_stream():
    _app = _make_app_sse()
    with TestClient(_app) as client:
        resp = client.get("/api/pihole/events")
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]
    assert b": ok" in resp.content


def test_events_no_accel_buffering():
    _app = _make_app_sse()
    with TestClient(_app) as client:
        resp = client.get("/api/pihole/events")
    assert resp.headers.get("x-accel-buffering") == "no"
    assert "no-cache" in resp.headers.get("cache-control", "")


# ── Middleware: cache headers ─────────────────────────────────────────────────

def test_non_static_path_has_no_cache_header():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/")
  # The index route should NOT have the static cache header
    cc = resp.headers.get("cache-control", "")
    assert "31536000" not in cc
    assert "immutable" not in cc


# ── Middleware: security headers ──────────────────────────────────────────────

def test_security_headers_on_index():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/")
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert "x-frame-options" not in resp.headers


def test_security_headers_on_static():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/static/js/game.js")
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert "x-frame-options" not in resp.headers


def test_security_headers_on_api():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/api/pihole/stats")
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert "x-frame-options" not in resp.headers


def test_csp_header_present():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/")
    csp = resp.headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    assert "frame-ancestors" in csp


def test_referrer_policy_no_referrer():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/")
    assert resp.headers.get("referrer-policy") == "no-referrer"


def test_csp_present_on_api_and_static():
    """CSP must be applied to all routes, not just the index."""
    _app = _make_app()
    with TestClient(_app) as client:
        api_resp = client.get("/api/pihole/stats")
        static_resp = client.get("/static/js/game.js")
    assert "content-security-policy" in api_resp.headers
    assert "content-security-policy" in static_resp.headers


# ── Toggle timer validation ───────────────────────────────────────────────────

def test_toggle_string_timer_sanitized():
    """A non-numeric timer string must be coerced to None before toggle_blocking is called."""
    _app = _make_app()
    import app as app_module
    with patch.object(app_module, "toggle_blocking", new_callable=AsyncMock) as mock_toggle:
        mock_toggle.return_value = {"blocking": False}
        with TestClient(_app) as client:
            resp = client.post("/api/pihole/toggle", json={"enable": False, "timer": "not-a-number"})
    assert resp.status_code == 200
  # toggle_blocking(http_client, enable, timer) — timer is 3rd positional arg
    assert mock_toggle.call_args[0][2] is None


def test_toggle_negative_timer_sanitized():
    """A negative timer must be coerced to None."""
    _app = _make_app()
    import app as app_module
    with patch.object(app_module, "toggle_blocking", new_callable=AsyncMock) as mock_toggle:
        mock_toggle.return_value = {"blocking": False}
        with TestClient(_app) as client:
            resp = client.post("/api/pihole/toggle", json={"enable": False, "timer": -60})
    assert resp.status_code == 200
    assert mock_toggle.call_args[0][2] is None


def test_toggle_zero_timer_sanitized():
    """Timer of 0 must be coerced to None (not a valid duration)."""
    _app = _make_app()
    import app as app_module
    with patch.object(app_module, "toggle_blocking", new_callable=AsyncMock) as mock_toggle:
        mock_toggle.return_value = {"blocking": False}
        with TestClient(_app) as client:
            resp = client.post("/api/pihole/toggle", json={"enable": False, "timer": 0})
    assert resp.status_code == 200
    assert mock_toggle.call_args[0][2] is None


def test_toggle_valid_timer_passed_through():
    """A positive integer timer must be passed to toggle_blocking as-is."""
    _app = _make_app()
    import app as app_module
    with patch.object(app_module, "toggle_blocking", new_callable=AsyncMock) as mock_toggle:
        mock_toggle.return_value = {"blocking": False}
        with TestClient(_app) as client:
            client.post("/api/pihole/toggle", json={"enable": False, "timer": 300})
    assert mock_toggle.call_args[0][2] == 300


# ── BG image config ───────────────────────────────────────────────────────────

def test_bg_image_injected_into_html():
    mods = [k for k in sys.modules if k in ("app", "core.config", "core.pihole") or k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    env = {
        "PIHOLE_URL": "http://pihole:8053/api", "PIHOLE_PASSWORD": "test",
        "PIHOLE_VERIFY_SSL": "true", "RETURN_URL": "",
        "BG_IMAGE": "/bg/my-space.jpg",
        "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch("core.pihole.query_poller", new_callable=AsyncMock), \
                patch("core.pihole.drop_session", new_callable=AsyncMock), \
                patch("core.pihole.get_pihole_stats", new_callable=AsyncMock), \
                patch("core.pihole.toggle_blocking", new_callable=AsyncMock), \
                patch("core.pihole.trigger_gravity_update", new_callable=AsyncMock):
            import app as app_module
            _app = app_module.app
    with TestClient(_app) as client:
        resp = client.get("/")
    assert "/bg/my-space.jpg" in resp.text
    assert '"bg_mode": "image"' in resp.text or '"bg_mode":"image"' in resp.text


# ── Return URL ────────────────────────────────────────────────────────────────

# ── HTML content ─────────────────────────────────────────────────────────────

def test_index_has_meta_description():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/")
    assert 'name="description"' in resp.text
    assert 'content="' in resp.text


def test_static_css_has_short_cache_not_immutable():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/static/css/game.css")
    cc = resp.headers.get("cache-control", "")
    assert "max-age=3600" in cc
    assert "immutable" not in cc


def test_toggle_float_timer_coerced_to_int():
    """A float timer like 300.5 should be truncated to int 300 via int()."""
    _app = _make_app()
    import app as app_module
    with patch.object(app_module, "toggle_blocking", new_callable=AsyncMock) as mock_toggle:
        mock_toggle.return_value = {"blocking": False}
        with TestClient(_app) as client:
            client.post("/api/pihole/toggle", json={"enable": False, "timer": 300.5})
    assert mock_toggle.call_args[0][2] == 300


def test_return_url_passed_to_template():
    mods = [k for k in sys.modules if k in ("app", "core.config", "core.pihole") or k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    env = {
        "PIHOLE_URL": "http://pihole:8053/api", "PIHOLE_PASSWORD": "test",
        "PIHOLE_VERIFY_SSL": "true", "RETURN_URL": "http://homepage.local",
        "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch("core.pihole.query_poller", new_callable=AsyncMock), \
                patch("core.pihole.drop_session", new_callable=AsyncMock), \
                patch("core.pihole.get_pihole_stats", new_callable=AsyncMock), \
                patch("core.pihole.toggle_blocking", new_callable=AsyncMock), \
                patch("core.pihole.trigger_gravity_update", new_callable=AsyncMock):
            import app as app_module
            _app = app_module.app
    with TestClient(_app) as client:
        resp = client.get("/")
    assert "homepage.local" in resp.text


# ── Starlette HTTP behaviour ──────────────────────────────────────────────────

def test_unknown_route_returns_404():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/nonexistent")
    assert resp.status_code == 404


def test_post_to_toggle_route_allowed():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.post("/api/pihole/toggle", json={"enable": True})
    assert resp.status_code == 200


def test_get_to_toggle_route_returns_405():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/api/pihole/toggle")
    assert resp.status_code == 405


def test_get_to_gravity_route_returns_405():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.get("/api/pihole/gravity-update")
    assert resp.status_code == 405


def test_post_to_gravity_route_allowed():
    _app = _make_app()
    with TestClient(_app) as client:
        resp = client.post("/api/pihole/gravity-update")
    assert resp.status_code == 200
