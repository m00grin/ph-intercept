"""1.5.5: one-time setup warnings."""

import json
import logging
import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

SECRET = "hunter2-super-secret"


def _fresh(modname, env):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=False):
        __import__(modname)
    return sys.modules[modname]


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING and r.name == "ph-intercept"]


def _resp(status, body=None, raises=False):
    r = MagicMock(spec=httpx.Response)
    r.status_code = status
    if raises:
        r.json.side_effect = ValueError("not json")
    else:
        r.json.return_value = body
    return r


@pytest.mark.asyncio
async def test_pihole_bad_password_warns_once_and_never_logs_secret(caplog):
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:8053/api", "PIHOLE_PASSWORD": SECRET})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp(401, {"session": {"valid": False}, "error": {"message": "password incorrect"}})
    caplog.set_level(logging.WARNING)
    for _ in range(20):
        assert await ph._pihole_ensure_auth(client) is False
    w = _warnings(caplog)
    assert w == ["  P1  Pi-hole: login rejected (password incorrect). Check PIHOLE_PASSWORD"]
    assert all(SECRET not in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_pihole_unreachable_then_recovers(caplog):
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:8053/api", "PIHOLE_PASSWORD": SECRET})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = httpx.ConnectError("refused")
    caplog.set_level(logging.WARNING)
    for _ in range(5):
        await ph._pihole_ensure_auth(client)
    client.post.side_effect = None
    client.post.return_value = _resp(200, {"session": {"valid": True, "sid": "abc"}})
    ph._login_backoff.clear()
    assert await ph._pihole_ensure_auth(client) is True
    assert _warnings(caplog) == [
        "  P1  Pi-hole: could not reach http://pi:8053/api. Check PIHOLE_URL",
        "  P1  Pi-hole: connection OK again",
    ]


@pytest.mark.asyncio
async def test_pihole_wrong_url_html_reply(caplog):
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:80/admin", "PIHOLE_PASSWORD": "x"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp(404, raises=True)
    caplog.set_level(logging.WARNING)
    await ph._pihole_ensure_auth(client)
    assert _warnings(caplog) == [
        "  P1  Pi-hole: unexpected HTTP 404 reply from http://pi:80/admin/auth. Check PIHOLE_URL points at the Pi-hole v6 API (ends in /api)"
    ]


@pytest.mark.asyncio
async def test_pihole_healthy_logs_nothing(caplog):
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:8053/api", "PIHOLE_PASSWORD": "x"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp(200, {"session": {"valid": True, "sid": "abc"}})
    caplog.set_level(logging.WARNING)
    assert await ph._pihole_ensure_auth(client) is True
    assert _warnings(caplog) == []


@pytest.mark.asyncio
async def test_pihole2_uses_its_own_label(caplog):
    ph = _fresh("core.pihole", {"PIHOLE2_URL": "http://pi2:8053/api", "PIHOLE2_PASSWORD": SECRET})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp(401, {"session": {"valid": False}})
    caplog.set_level(logging.WARNING)
    for _ in range(3):
        await ph._p2_ensure_auth(client)
    assert _warnings(caplog) == ["  P2  Pi-hole: login rejected. Check PIHOLE2_PASSWORD"]


@pytest.mark.asyncio
async def test_adguard_401_warns_once_across_stats_polls(caplog):
    ag = _fresh("core.adguard", {"ADGUARD_URL": "http://ag:3000/control", "ADGUARD_USERNAME": "u", "ADGUARD_PASSWORD": SECRET})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(401, {})
    caplog.set_level(logging.WARNING)
    for _ in range(10):
        assert await ag.get_stats(client) is None
    assert _warnings(caplog) == [
        "  P1  AdGuard Home: login rejected (HTTP 401). Check ADGUARD_USERNAME and ADGUARD_PASSWORD"
    ]
    assert all(SECRET not in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_adguard_unreachable_stats_returns_none_as_before(caplog):
    ag = _fresh("core.adguard", {"ADGUARD_URL": "http://ag:3000/control"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = httpx.ConnectError("refused")
    caplog.set_level(logging.WARNING)
    for _ in range(4):
        assert await ag.get_stats(client) is None
    assert _warnings(caplog) == ["  P1  AdGuard Home: could not reach http://ag:3000/control. Check ADGUARD_URL"]


@pytest.mark.asyncio
async def test_adguard_querylog_problem_keyed_separately(caplog):
    ag = _fresh("core.adguard", {"ADGUARD_URL": "http://ag:3000/control"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(500, {})
    caplog.set_level(logging.WARNING)
    for _ in range(5):
        wm, ev = await ag._poll_tick(client, ag.ADGUARD_BASE, ("u", "p"), 1.0)
        assert ev is None and wm == 1.0
    assert _warnings(caplog) == [
        "  P1  AdGuard Home query log: unexpected HTTP 500 from http://ag:3000/control. Check ADGUARD_URL points at the control API (ends in /control)"
    ]


@pytest.mark.asyncio
async def test_adguard_querylog_transport_error_still_raises(caplog):
    ag = _fresh("core.adguard", {"ADGUARD_URL": "http://ag:3000/control"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = httpx.ConnectError("refused")
    with pytest.raises(httpx.ConnectError):
        await ag._poll_tick(client, ag.ADGUARD_BASE, ("u", "p"), 1.0)


def _tech_env(**kw):
    env = {"TECHNITIUM_URL": "http://tech:5380", "TECHNITIUM_TOKEN": "", "TECHNITIUM_USER": "", "TECHNITIUM_PASSWORD": ""}
    env.update(kw)
    return env


@pytest.mark.asyncio
async def test_technitium_missing_credentials_warns_once(caplog):
    te = _fresh("core.technitium", _tech_env())
    client = AsyncMock(spec=httpx.AsyncClient)
    caplog.set_level(logging.WARNING)
    for _ in range(10):
        assert await te.get_stats(client) is None
    assert _warnings(caplog) == [
        "  P1  Technitium: set TECHNITIUM_TOKEN, or TECHNITIUM_USER and TECHNITIUM_PASSWORD"
    ]
    client.get.assert_not_called()


@pytest.mark.asyncio
async def test_technitium_stats_ok_but_log_app_missing_does_not_flap(caplog):
    te = _fresh("core.technitium", _tech_env(TECHNITIUM_TOKEN=SECRET))

    async def fake_get(url, params=None, headers=None, timeout=None):
        if "logs/query" in url:
            return _resp(200, {"status": "error", "errorMessage": "app not found"})
        if "settings/get" in url:
            return _resp(200, {"status": "ok", "response": {"enableBlocking": True}})
        return _resp(200, {"status": "ok", "response": {"stats": {"totalQueries": 1}}})

    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = fake_get
    te._p1.warm = True
    caplog.set_level(logging.WARNING)
    for _ in range(10):
        assert await te.get_stats(client) is not None
        assert await te._fetch_events(client, te._p1) == []
    assert _warnings(caplog) == [
        "  P1  Technitium query log: API returned 'error'. Install the 'Query Logs (Sqlite)' DNS app, or check TECHNITIUM_QUERY_LOG_APP / TECHNITIUM_QUERY_LOG_CLASS"
    ]
    assert all(SECRET not in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_technitium_unreachable_then_recovers(caplog):
    te = _fresh("core.technitium", _tech_env(TECHNITIUM_TOKEN="tok"))
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = httpx.ConnectError("refused")
    caplog.set_level(logging.WARNING)
    for _ in range(5):
        await te.get_stats(client)
    client.get.side_effect = None
    client.get.return_value = _resp(200, {"status": "ok", "response": {"stats": {}, "enableBlocking": True}})
    assert await te.get_stats(client) is not None
    assert _warnings(caplog) == [
        "  P1  Technitium: could not reach http://tech:5380. Check TECHNITIUM_URL",
        "  P1  Technitium: connection OK again",
    ]


@pytest.mark.parametrize("value", ["adgaurd", "PiHole6", "unbound"])
def test_unknown_provider_warns_and_falls_back(caplog, value):
    caplog.set_level(logging.WARNING)
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"PROVIDER": value}):
        import core.config as cfg
    assert cfg.PROVIDER == "pihole"
    assert any("is not recognised" in m and "running as pihole" in m for m in _warnings(caplog))


@pytest.mark.parametrize("value", ["pihole", "adguard", "technitium", "AdGuard", "PIHOLE"])
def test_known_provider_no_warning(caplog, value):
    caplog.set_level(logging.WARNING)
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"PROVIDER": value}):
        import core.config  # noqa: F401
    assert _warnings(caplog) == []


def test_unset_provider_no_warning(caplog):
    caplog.set_level(logging.WARNING)
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    env = {k: v for k, v in os.environ.items() if k != "PROVIDER"}
    with patch.dict(os.environ, env, clear=True):
        import core.config as cfg
    assert cfg.PROVIDER == "pihole"
    assert _warnings(caplog) == []


@pytest.mark.asyncio
async def test_pihole_rate_limited_warning_does_not_blame_password(caplog):
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:8053/api", "PIHOLE_PASSWORD": SECRET})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp(429, {"error": {"key": "rate_limiting", "message": "Rate-limiting login attempts"}})
    caplog.set_level(logging.WARNING)
    for _ in range(5):
        await ph._pihole_ensure_auth(client)
    assert _warnings(caplog) == ["  P1  Pi-hole: login refused by rate limiting (Rate-limiting login attempts), retrying"]


@pytest.mark.asyncio
async def test_pihole_real_wrong_password_shape_includes_reason(caplog):
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:8053/api", "PIHOLE_PASSWORD": SECRET})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp(401, {"session": {"valid": False, "totp": False, "sid": None, "validity": -1, "message": "password incorrect"}, "took": 0.29})
    caplog.set_level(logging.WARNING)
    await ph._pihole_ensure_auth(client)
    assert _warnings(caplog) == ["  P1  Pi-hole: login rejected (password incorrect). Check PIHOLE_PASSWORD"]


def _clock(ph, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(ph.time, "monotonic", lambda: now[0])
    return now


@pytest.mark.asyncio
async def test_pihole_failed_login_is_not_retried_inside_backoff(monkeypatch):
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:8053/api", "PIHOLE_PASSWORD": "x"})
    now = _clock(ph, monkeypatch)
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = httpx.ReadTimeout("slow")
    for _ in range(50):
        assert await ph._pihole_ensure_auth(client) is False
    assert client.post.await_count == 1
    now[0] += 2.1
    assert await ph._pihole_ensure_auth(client) is False
    assert client.post.await_count == 2


@pytest.mark.asyncio
async def test_pihole_backoff_doubles_and_caps(monkeypatch):
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:8053/api", "PIHOLE_PASSWORD": "x"})
    now = _clock(ph, monkeypatch)
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp(401, {"session": {"valid": False}, "error": {"message": "password incorrect"}})
    waits = []
    for _ in range(7):
        await ph._pihole_ensure_auth(client)
        waits.append(ph._login_backoff["Pi-hole"][1])
        now[0] += waits[-1] + 0.1
    assert waits == [2.0, 4.0, 8.0, 16.0, 30.0, 30.0, 30.0]


@pytest.mark.asyncio
async def test_pihole_rate_limited_waits_longer(monkeypatch):
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:8053/api", "PIHOLE_PASSWORD": "x"})
    now = _clock(ph, monkeypatch)
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp(429, {"error": {"message": "rate limit"}})
    await ph._pihole_ensure_auth(client)
    now[0] += 59
    assert await ph._pihole_ensure_auth(client) is False
    assert client.post.await_count == 1
    now[0] += 2
    await ph._pihole_ensure_auth(client)
    assert client.post.await_count == 2


@pytest.mark.asyncio
async def test_pihole_success_clears_backoff(monkeypatch):
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:8053/api", "PIHOLE_PASSWORD": "x"})
    now = _clock(ph, monkeypatch)
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = httpx.ConnectError("refused")
    await ph._pihole_ensure_auth(client)
    now[0] += 2.1
    client.post.side_effect = None
    client.post.return_value = _resp(200, {"session": {"valid": True, "sid": "abc"}})
    assert await ph._pihole_ensure_auth(client) is True
    assert "Pi-hole" not in ph._login_backoff


@pytest.mark.asyncio
async def test_pihole_login_uses_long_timeout():
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:8053/api", "PIHOLE_PASSWORD": "x"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp(200, {"session": {"valid": True, "sid": "abc"}})
    await ph._pihole_ensure_auth(client)
    assert client.post.await_args.kwargs["timeout"] == 10.0


@pytest.mark.asyncio
async def test_pihole2_backoff_is_independent(monkeypatch):
    ph = _fresh("core.pihole", {"PIHOLE_URL": "http://pi:8053/api", "PIHOLE_PASSWORD": "x"})
    _clock(ph, monkeypatch)
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = httpx.ConnectError("refused")
    for _ in range(10):
        await ph._p2_ensure_auth(client)
    assert client.post.await_count == 1
    assert "Pi-hole 2" in ph._login_backoff and "Pi-hole" not in ph._login_backoff
