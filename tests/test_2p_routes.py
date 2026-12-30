"""Integration tests for 2P API routes (/api/2p/*, /api/pihole2/*)."""

import asyncio
import json
import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient


# ── App factories ─────────────────────────────────────────────────────────────

def _make_2p_app(tmp_path: Path, pihole2_url: str = "", pihole2_password: str = ""):
    """Build the app. When pihole2_url is empty, TWO_PLAYER_LOCAL_CONFIGURED=False."""
    mods = [k for k in sys.modules if k in ("app", "core.config", "core.pihole", "core.multiplayer")
            or k.startswith("core")]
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
        "PIHOLE2_URL": pihole2_url,
        "PIHOLE2_PASSWORD": pihole2_password,
    }

    with patch.dict(os.environ, env, clear=True):
        with patch("core.pihole.query_poller", new_callable=AsyncMock), \
             patch("core.pihole.drop_session", new_callable=AsyncMock), \
             patch("core.pihole.get_pihole_stats", new_callable=AsyncMock), \
             patch("core.pihole.toggle_blocking", new_callable=AsyncMock), \
             patch("core.pihole.trigger_gravity_update", new_callable=AsyncMock):
            import core.multiplayer as mp
            mp._SESSION_FILE = tmp_path / ".2p_session"
            import app as app_module
            return app_module.app


def _make_2p_app_configured(tmp_path: Path, pihole2_url: str, pihole2_password: str = "test-pw"):
    """Build the app with TWO_PLAYER_LOCAL_CONFIGURED=True and all p2 functions mocked."""
    mods = [k for k in sys.modules if k in ("app", "core.config", "core.pihole", "core.multiplayer")
            or k.startswith("core")]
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
        "PIHOLE2_URL": pihole2_url,
        "PIHOLE2_PASSWORD": pihole2_password,
    }

    p2_stats = {
        "percent": 10.0, "queries": 200, "blocked": 20,
        "gravity": 50000, "blocking": True, "block_timer": None,
    }

    with patch.dict(os.environ, env, clear=True):
        with patch("core.pihole.query_poller", new_callable=AsyncMock), \
             patch("core.pihole.drop_session", new_callable=AsyncMock), \
             patch("core.pihole.get_pihole_stats", new_callable=AsyncMock), \
             patch("core.pihole.toggle_blocking", new_callable=AsyncMock), \
             patch("core.pihole.trigger_gravity_update", new_callable=AsyncMock), \
             patch("core.pihole.query_p2_poller", new_callable=AsyncMock), \
             patch("core.pihole.drop_p2_session", new_callable=AsyncMock), \
             patch("core.pihole.get_p2_pihole_stats", new_callable=AsyncMock) as mock_p2_stats, \
             patch("core.pihole.add_p2_ws_client"), \
             patch("core.pihole.remove_p2_ws_client"), \
             patch("core.pihole.reset_p2_watermark"):
            mock_p2_stats.return_value = p2_stats
            import core.multiplayer as mp
            mp._SESSION_FILE = tmp_path / ".2p_session"
            import app as app_module
            return app_module.app, mock_p2_stats


def _mock_clients(auth_valid=True, auth_raises=False):
    """Return (mock_client1, mock_client2, patch_ctx) for httpx.AsyncClient mocking."""
    mock_client1 = AsyncMock(spec=httpx.AsyncClient)
    mock_client2 = AsyncMock(spec=httpx.AsyncClient)
    if auth_raises:
        mock_client2.post.side_effect = Exception("connection refused")
    else:
        mock_auth_resp = MagicMock()
        mock_auth_resp.json.return_value = {"session": {"valid": auth_valid}}
        mock_client2.post.return_value = mock_auth_resp
    return mock_client1, mock_client2


# ── /api/2p/status ────────────────────────────────────────────────────────────

def test_2p_status_default_is_off(tmp_path):
    _app = _make_2p_app(tmp_path)
    with TestClient(_app) as client:
        resp = client.get("/api/2p/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "off"
    assert "local_configured" in data


def test_2p_status_local_configured_false_when_no_pihole2_url(tmp_path):
    _app = _make_2p_app(tmp_path, pihole2_url="")
    with TestClient(_app) as client:
        resp = client.get("/api/2p/status")
    assert resp.json()["local_configured"] is False


def test_2p_status_local_configured_true_when_pihole2_url_set(tmp_path):
    _app, _ = _make_2p_app_configured(tmp_path, pihole2_url="http://pihole2:8053/api")
    c1, c2 = _mock_clients()
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.get("/api/2p/status")
    assert resp.json()["local_configured"] is True


# ── /api/2p/mode ─────────────────────────────────────────────────────────────

def test_2p_set_mode_off(tmp_path):
    _app = _make_2p_app(tmp_path)
    with TestClient(_app) as client:
        resp = client.post("/api/2p/mode", json={"mode": "off"})
    assert resp.status_code == 200
    assert resp.json()["mode"] == "off"


def test_2p_set_mode_invalid_returns_400(tmp_path):
    _app = _make_2p_app(tmp_path)
    with TestClient(_app) as client:
        resp = client.post("/api/2p/mode", json={"mode": "bogus"})
    assert resp.status_code == 400
    assert "error" in resp.json()


def test_2p_set_mode_get_not_allowed(tmp_path):
    _app = _make_2p_app(tmp_path)
    with TestClient(_app) as client:
        resp = client.get("/api/2p/mode")
    assert resp.status_code == 405


# Local mode — validation errors (all before any HTTP call, so no client mock needed)

def test_2p_set_mode_local_no_url_returns_400(tmp_path):
    _app = _make_2p_app(tmp_path, pihole2_url="")
    with TestClient(_app) as client:
        resp = client.post("/api/2p/mode", json={"mode": "local"})
    assert resp.status_code == 400
    assert "PIHOLE2_URL" in resp.json()["error"]


def test_2p_set_mode_local_placeholder_url_returns_400(tmp_path):
    _app = _make_2p_app(tmp_path, pihole2_url="http://CHANGE.ME.2:8053/api")
    with TestClient(_app) as client:
        resp = client.post("/api/2p/mode", json={"mode": "local"})
    assert resp.status_code == 400
    assert "placeholder" in resp.json()["error"].lower()


def test_2p_set_mode_local_bad_scheme_returns_400(tmp_path):
    _app = _make_2p_app(tmp_path, pihole2_url="ftp://pihole2:8053/api")
    with TestClient(_app) as client:
        resp = client.post("/api/2p/mode", json={"mode": "local"})
    assert resp.status_code == 400
    assert "http" in resp.json()["error"].lower()


def test_2p_set_mode_local_no_password_returns_400(tmp_path):
    """Valid URL but missing PIHOLE2_PASSWORD must be caught before auth call."""
    _app, _ = _make_2p_app_configured(tmp_path, pihole2_url="http://pihole2:8053/api", pihole2_password="")
    with TestClient(_app) as client:
        resp = client.post("/api/2p/mode", json={"mode": "local"})
    assert resp.status_code == 400
    assert "PIHOLE2_PASSWORD" in resp.json()["error"]


# Local mode — HTTP auth check scenarios

def test_2p_set_mode_local_auth_valid_returns_200(tmp_path):
    _app, _ = _make_2p_app_configured(tmp_path, pihole2_url="http://pihole2:8053/api")
    c1, c2 = _mock_clients(auth_valid=True)
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.post("/api/2p/mode", json={"mode": "local"})
    assert resp.status_code == 200
    assert resp.json()["mode"] == "local"


def test_2p_set_mode_local_auth_invalid_returns_400(tmp_path):
    _app, _ = _make_2p_app_configured(tmp_path, pihole2_url="http://pihole2:8053/api")
    c1, c2 = _mock_clients(auth_valid=False)
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.post("/api/2p/mode", json={"mode": "local"})
    assert resp.status_code == 400
    assert "auth" in resp.json()["error"].lower() or "password" in resp.json()["error"].lower()


def test_2p_set_mode_local_unreachable_returns_400(tmp_path):
    _app, _ = _make_2p_app_configured(tmp_path, pihole2_url="http://pihole2:8053/api")
    c1, c2 = _mock_clients(auth_raises=True)
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.post("/api/2p/mode", json={"mode": "local"})
    assert resp.status_code == 400
    assert "reach" in resp.json()["error"].lower() or "url" in resp.json()["error"].lower()


# ── /api/pihole2/toggle & /api/pihole2/gravity-update ────────────────────────

def _make_2p_app_toggle_configured(tmp_path: Path, toggle_return=None, gravity_return=None):
    """Build the app with TWO_PLAYER_LOCAL_CONFIGURED=True and toggle_p2_blocking /
    trigger_p2_gravity_update mocked directly (no httpx client mocking needed)."""
    mods = [k for k in sys.modules if k in ("app", "core.config", "core.pihole", "core.multiplayer")
            or k.startswith("core")]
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
        "PIHOLE2_URL": "http://pihole2:8053/api",
        "PIHOLE2_PASSWORD": "test-pw",
    }

    with patch.dict(os.environ, env, clear=True):
        with patch("core.pihole.query_poller", new_callable=AsyncMock), \
             patch("core.pihole.drop_session", new_callable=AsyncMock), \
             patch("core.pihole.get_pihole_stats", new_callable=AsyncMock), \
             patch("core.pihole.toggle_blocking", new_callable=AsyncMock), \
             patch("core.pihole.trigger_gravity_update", new_callable=AsyncMock), \
             patch("core.pihole.query_p2_poller", new_callable=AsyncMock), \
             patch("core.pihole.drop_p2_session", new_callable=AsyncMock), \
             patch("core.pihole.get_p2_pihole_stats", new_callable=AsyncMock), \
             patch("core.pihole.add_p2_ws_client"), \
             patch("core.pihole.remove_p2_ws_client"), \
             patch("core.pihole.reset_p2_watermark"), \
             patch("core.pihole.toggle_p2_blocking", new_callable=AsyncMock) as mock_toggle, \
             patch("core.pihole.trigger_p2_gravity_update", new_callable=AsyncMock) as mock_gravity:
            mock_toggle.return_value = toggle_return or {"blocking": True}
            mock_gravity.return_value = gravity_return or {"ok": True}
            import core.multiplayer as mp
            mp._SESSION_FILE = tmp_path / ".2p_session"
            import app as app_module
            return app_module.app, mock_toggle, mock_gravity


def test_pihole2_toggle_not_configured_returns_400(tmp_path):
    _app = _make_2p_app(tmp_path, pihole2_url="")
    with TestClient(_app) as client:
        resp = client.post("/api/pihole2/toggle", json={"enable": True})
    assert resp.status_code == 400
    assert resp.json() == {"error": "not configured"}


def test_pihole2_toggle_enable(tmp_path):
    _app, mock_toggle, _ = _make_2p_app_toggle_configured(tmp_path, toggle_return={"blocking": True})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole2/toggle", json={"enable": True})
    assert resp.status_code == 200
    assert resp.json() == {"blocking": True}
    mock_toggle.assert_called_once()
    assert mock_toggle.call_args.args[1] is True
    assert mock_toggle.call_args.args[2] is None


def test_pihole2_toggle_disable_with_timer(tmp_path):
    _app, mock_toggle, _ = _make_2p_app_toggle_configured(tmp_path, toggle_return={"blocking": False})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole2/toggle", json={"enable": False, "timer": 300})
    assert resp.status_code == 200
    assert mock_toggle.call_args.args[1] is False
    assert mock_toggle.call_args.args[2] == 300


def test_pihole2_toggle_invalid_timer_sanitized_to_none(tmp_path):
    _app, mock_toggle, _ = _make_2p_app_toggle_configured(tmp_path)
    with TestClient(_app) as client:
        resp = client.post("/api/pihole2/toggle", json={"enable": False, "timer": "not-a-number"})
    assert resp.status_code == 200
    assert mock_toggle.call_args.args[2] is None


def test_pihole2_toggle_zero_timer_sanitized_to_none(tmp_path):
    _app, mock_toggle, _ = _make_2p_app_toggle_configured(tmp_path)
    with TestClient(_app) as client:
        resp = client.post("/api/pihole2/toggle", json={"enable": False, "timer": 0})
    assert resp.status_code == 200
    assert mock_toggle.call_args.args[2] is None


def test_pihole2_toggle_error_response_forwarded(tmp_path):
    _app, mock_toggle, _ = _make_2p_app_toggle_configured(tmp_path, toggle_return={"error": "auth failed"})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole2/toggle", json={"enable": True})
    assert resp.status_code == 200
    assert resp.json() == {"error": "auth failed"}


def test_pihole2_gravity_update_not_configured_returns_400(tmp_path):
    _app = _make_2p_app(tmp_path, pihole2_url="")
    with TestClient(_app) as client:
        resp = client.post("/api/pihole2/gravity-update")
    assert resp.status_code == 400
    assert resp.json() == {"error": "not configured"}


def test_pihole2_gravity_update_success(tmp_path):
    _app, _, mock_gravity = _make_2p_app_toggle_configured(tmp_path, gravity_return={"ok": True})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole2/gravity-update")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    mock_gravity.assert_called_once()


def test_pihole2_gravity_update_error_forwarded(tmp_path):
    _app, _, mock_gravity = _make_2p_app_toggle_configured(tmp_path, gravity_return={"error": "timeout"})
    with TestClient(_app) as client:
        resp = client.post("/api/pihole2/gravity-update")
    assert resp.status_code == 200
    assert resp.json() == {"error": "timeout"}


# ── /api/pihole2/stats ────────────────────────────────────────────────────────

def test_pihole2_stats_empty_when_not_configured(tmp_path):
    _app = _make_2p_app(tmp_path, pihole2_url="")
    with TestClient(_app) as client:
        resp = client.get("/api/pihole2/stats")
    assert resp.status_code == 200
    assert resp.json() == {}


def test_pihole2_stats_returns_data_when_configured(tmp_path):
    _app, mock_p2_stats = _make_2p_app_configured(tmp_path, pihole2_url="http://pihole2:8053/api")
    c1, c2 = _mock_clients()
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.get("/api/pihole2/stats")
    assert resp.status_code == 200
    data = resp.json()
    assert set(data.keys()) == {"percent", "queries", "blocked", "no_error", "gravity", "blocking", "block_timer"}


def test_pihole2_stats_empty_when_p2_returns_none(tmp_path):
    _app, mock_p2_stats = _make_2p_app_configured(tmp_path, pihole2_url="http://pihole2:8053/api")
    mock_p2_stats.return_value = None
    c1, c2 = _mock_clients()
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.get("/api/pihole2/stats")
    assert resp.status_code == 200
    assert resp.json() == {}


# ── /api/pihole2/events ───────────────────────────────────────────────────────

def _make_2p_app_local_sse(tmp_path: Path):
    """Build the local-configured app, terminating the P2 SSE stream immediately."""
    mods = [k for k in sys.modules if k in ("app", "core.config", "core.pihole", "core.multiplayer")
            or k.startswith("core")]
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
        "PIHOLE2_URL": "http://pihole2:8053/api",
        "PIHOLE2_PASSWORD": "test-pw",
    }

    with patch.dict(os.environ, env, clear=True):
        with patch("core.pihole.query_poller", new_callable=AsyncMock), \
             patch("core.pihole.drop_session", new_callable=AsyncMock), \
             patch("core.pihole.get_pihole_stats", new_callable=AsyncMock), \
             patch("core.pihole.toggle_blocking", new_callable=AsyncMock), \
             patch("core.pihole.trigger_gravity_update", new_callable=AsyncMock), \
             patch("core.pihole.query_p2_poller", new_callable=AsyncMock), \
             patch("core.pihole.drop_p2_session", new_callable=AsyncMock), \
             patch("core.pihole.get_p2_pihole_stats", new_callable=AsyncMock), \
             patch("core.pihole.reset_p2_watermark"):

            import core.pihole as _ph
            _orig_add = _ph.add_p2_ws_client

            def _auto_close(q):
                _orig_add(q)
                q.put_nowait(None)

            with patch.object(_ph, "add_p2_ws_client", side_effect=_auto_close), \
                 patch.object(_ph, "remove_p2_ws_client"):
                import core.multiplayer as mp
                mp._SESSION_FILE = tmp_path / ".2p_session"
                import app as app_module
                return app_module.app


def test_pihole2_events_empty_stream_when_not_configured(tmp_path):
    _app = _make_2p_app(tmp_path, pihole2_url="")
    with TestClient(_app) as client:
        resp = client.get("/api/pihole2/events")
    assert resp.status_code == 200


def test_pihole2_events_returns_event_stream_when_configured(tmp_path):
    _app = _make_2p_app_local_sse(tmp_path)
    c1, c2 = _mock_clients()
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.get("/api/pihole2/events")
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers["content-type"]
    assert b": ok" in resp.content


# ── PIHOLE2_DASHBOARD injected into HTML ──────────────────────────────────────

def test_pihole2_dashboard_injected_into_html(tmp_path):
    _app, _ = _make_2p_app_configured(tmp_path, pihole2_url="http://pihole2:8053/api")
    c1, c2 = _mock_clients()
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.get("/")
    assert "P2_DASHBOARD" in resp.text


def test_pihole2_dashboard_empty_when_not_configured(tmp_path):
    _app = _make_2p_app(tmp_path, pihole2_url="")
    with TestClient(_app) as client:
        resp = client.get("/")
    assert '""' in resp.text


# ── AdGuard second instance (PROVIDER=adguard) ────────────────────────────────

def _make_2p_adguard_app(tmp_path: Path, adguard2_url: str = "", adguard2_password: str = "pw2"):
    """Build the app in AdGuard mode with all provider functions mocked."""
    mods = [k for k in sys.modules if k.startswith("core") or k == "app"]
    for m in mods:
        del sys.modules[m]

    env = {
        "PROVIDER": "adguard",
        "ADGUARD_URL": "http://adguard:3000/control",
        "ADGUARD_USERNAME": "admin",
        "ADGUARD_PASSWORD": "pw",
        "ADGUARD2_URL": adguard2_url,
        "ADGUARD2_USERNAME": "admin2",
        "ADGUARD2_PASSWORD": adguard2_password,
        "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle",
    }

    with patch.dict(os.environ, env, clear=True):
        with patch("core.adguard.query_poller", new_callable=AsyncMock), \
             patch("core.adguard.drop_session", new_callable=AsyncMock), \
             patch("core.adguard.get_stats", new_callable=AsyncMock), \
             patch("core.adguard.toggle_blocking", new_callable=AsyncMock), \
             patch("core.adguard.trigger_filter_update", new_callable=AsyncMock), \
             patch("core.adguard.query_p2_poller", new_callable=AsyncMock), \
             patch("core.adguard.drop_p2_session", new_callable=AsyncMock), \
             patch("core.adguard.get_p2_stats", new_callable=AsyncMock), \
             patch("core.adguard.add_p2_ws_client"), \
             patch("core.adguard.remove_p2_ws_client"), \
             patch("core.adguard.reset_p2_watermark"):
            import core.multiplayer as mp
            mp._SESSION_FILE = tmp_path / ".2p_session"
            import app as app_module
            return app_module.app


def _mock_adguard_clients(status_code=200, get_raises=False):
    c1 = AsyncMock(spec=httpx.AsyncClient)
    c2 = AsyncMock(spec=httpx.AsyncClient)
    if get_raises:
        c2.get.side_effect = Exception("connection refused")
    else:
        c2.get.return_value = _make_response(status_code, {})
    return c1, c2


def _make_response(status_code, body):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = body
    return resp


def test_adguard_2p_status_configured_true(tmp_path):
    _app = _make_2p_adguard_app(tmp_path, adguard2_url="http://adguard2:3000/control")
    c1, c2 = _mock_adguard_clients()
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.get("/api/2p/status")
    assert resp.json()["local_configured"] is True


def test_adguard_2p_set_mode_no_url_returns_400(tmp_path):
    _app = _make_2p_adguard_app(tmp_path, adguard2_url="")
    with TestClient(_app) as client:
        resp = client.post("/api/2p/mode", json={"mode": "local"})
    assert resp.status_code == 400
    assert "ADGUARD2_URL" in resp.json()["error"]


def test_adguard_2p_set_mode_reachable_returns_200(tmp_path):
    _app = _make_2p_adguard_app(tmp_path, adguard2_url="http://adguard2:3000/control")
    c1, c2 = _mock_adguard_clients(status_code=200)
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.post("/api/2p/mode", json={"mode": "local"})
    assert resp.status_code == 200
    assert resp.json()["mode"] == "local"


def test_adguard_2p_set_mode_auth_failed_returns_400(tmp_path):
    _app = _make_2p_adguard_app(tmp_path, adguard2_url="http://adguard2:3000/control")
    c1, c2 = _mock_adguard_clients(status_code=401)
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.post("/api/2p/mode", json={"mode": "local"})
    assert resp.status_code == 400
    assert "auth" in resp.json()["error"].lower()


def test_adguard_2p_set_mode_unreachable_returns_400(tmp_path):
    _app = _make_2p_adguard_app(tmp_path, adguard2_url="http://adguard2:3000/control")
    c1, c2 = _mock_adguard_clients(get_raises=True)
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.post("/api/2p/mode", json={"mode": "local"})
    assert resp.status_code == 400
    assert "reach" in resp.json()["error"].lower()


def test_adguard2_dashboard_injected_into_html(tmp_path):
    _app = _make_2p_adguard_app(tmp_path, adguard2_url="http://adguard2:3000/control")
    c1, c2 = _mock_adguard_clients()
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(_app) as client:
            resp = client.get("/")
    assert "http://adguard2:3000/" in resp.text


def test_2p_set_mode_with_an_unwritable_data_folder_is_not_a_server_error(tmp_path):
    # A read-only container without a writable /app/data (or a host folder owned by another user)
    # used to make this a 500; the choice now holds in memory until the next restart.
    _app = _make_2p_app(tmp_path)
    (tmp_path / "data").write_text("")
    sys.modules["core.multiplayer"]._SESSION_FILE = tmp_path / "data" / ".2p_session"
    with TestClient(_app, raise_server_exceptions=False) as client:
        resp = client.post("/api/2p/mode", json={"mode": "off"})
        status = client.get("/api/2p/status")
    assert resp.status_code == 200 and resp.json()["mode"] == "off"
    assert status.json()["mode"] == "off"
