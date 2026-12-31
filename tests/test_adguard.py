"""Tests for core/adguard.py — stats, toggle, filter refresh, broadcast, poller."""

import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import httpx


# ── Helpers ──────────────────────────────────────────────────────────────────

def _fresh_adguard(**extra_env):
    """Return a freshly imported core.adguard with clean global state."""
    mods = [k for k in sys.modules if k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    env = {
        "PROVIDER": "adguard",
        "ADGUARD_URL": "http://adguard:3000/control",
        "ADGUARD_USERNAME": "admin",
        "ADGUARD_PASSWORD": "testpass",
        "ADGUARD_VERIFY_SSL": "true",
        "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle",
    }
    env.update(extra_env)
    with patch.dict(os.environ, env, clear=True):
        import core.adguard as ag
        return ag


def _fresh_adguard2(**extra_env):
    """Fresh core.adguard with a second AdGuard instance (2-player) configured."""
    env = {
        "ADGUARD2_URL": "http://adguard2:3000/control",
        "ADGUARD2_USERNAME": "admin2",
        "ADGUARD2_PASSWORD": "testpass2",
    }
    env.update(extra_env)
    return _fresh_adguard(**env)


def _make_response(status_code: int, body: dict) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = body
    return resp


def _iso(ts: float) -> str:
    """Convert a Unix timestamp to AdGuard-style ISO 8601 string."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


# ── Auth ─────────────────────────────────────────────────────────────────────

def test_auth_reads_from_env():
    ag = _fresh_adguard(ADGUARD_USERNAME="myadmin", ADGUARD_PASSWORD="secret")
    with patch.dict(os.environ, {"ADGUARD_USERNAME": "myadmin", "ADGUARD_PASSWORD": "secret"}):
        assert ag._auth() == ("myadmin", "secret")


def test_auth_defaults_empty_when_missing():
    ag = _fresh_adguard(ADGUARD_USERNAME="", ADGUARD_PASSWORD="")
    user, pw = ag._auth()
    assert user == ""
    assert pw == ""


def test_auth_is_read_once_at_startup():
    ag = _fresh_adguard()
    with patch.dict(os.environ, {"ADGUARD_USERNAME": "changed", "ADGUARD_PASSWORD": "changed"}):
        assert ag._auth() == ("admin", "testpass")


# ── Time parsing ──────────────────────────────────────────────────────────────

def test_parse_time_standard_iso():
    ag = _fresh_adguard()
    ts = 1000000.0
    result = ag._parse_time(_iso(ts))
    assert abs(result - ts) < 1.0


def test_parse_time_nanoseconds_truncated():
    ag = _fresh_adguard()
    result = ag._parse_time("2026-05-11T12:34:56.123456789Z")
    assert result > 0


def test_parse_time_no_fraction():
    ag = _fresh_adguard()
    result = ag._parse_time("2026-05-11T12:34:56Z")
    assert result > 0


def test_parse_time_invalid_returns_zero():
    ag = _fresh_adguard()
    assert ag._parse_time("not-a-time") == 0.0
    assert ag._parse_time("") == 0.0


# ── Stats ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_stats_happy_path():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [
        _make_response(200, {
            "num_dns_queries": 2000,
            "num_blocked_filtering": 300,
            "num_replaced_safebrowsing": 20,
            "num_replaced_parental": 10,
            "num_replaced_safesearch": 5,
        }),
        _make_response(200, {"protection_enabled": True, "protection_disabled_duration": 0}),
        _make_response(200, {"filters": [{"rules_count": 50000}, {"rules_count": 12345}]}),
    ]

    data = await ag.get_stats(client)

    assert data["queries"] == 2000
    assert data["blocked"] == 335
    assert data["percent"] == round(335 / 2000 * 100, 1)
    assert data["gravity"] == 62345
    assert data["blocking"] is True
    assert data["block_timer"] is None


@pytest.mark.asyncio
async def test_get_stats_blocking_disabled_no_timer():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [
        _make_response(200, {"num_dns_queries": 500, "num_blocked_filtering": 50,
                             "num_replaced_safebrowsing": 0, "num_replaced_parental": 0,
                             "num_replaced_safesearch": 0}),
        _make_response(200, {"protection_enabled": False, "protection_disabled_duration": 0}),
        _make_response(200, {"filters": []}),
    ]

    data = await ag.get_stats(client)

    assert data["blocking"] is False
    assert data["block_timer"] is None


@pytest.mark.asyncio
async def test_get_stats_blocking_disabled_with_timer():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [
        _make_response(200, {"num_dns_queries": 1000, "num_blocked_filtering": 100,
                             "num_replaced_safebrowsing": 0, "num_replaced_parental": 0,
                             "num_replaced_safesearch": 0}),
        _make_response(200, {"protection_enabled": False, "protection_disabled_duration": 300000}),
        _make_response(200, {"filters": []}),
    ]

    data = await ag.get_stats(client)

    assert data["blocking"] is False
    assert data["block_timer"] == 300


@pytest.mark.asyncio
async def test_get_stats_401_returns_none():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [
        _make_response(401, {}),
        _make_response(200, {"protection_enabled": True, "protection_disabled_duration": 0}),
        _make_response(200, {"filters": []}),
    ]

    data = await ag.get_stats(client)

    assert data is None


@pytest.mark.asyncio
async def test_get_stats_network_error_returns_none():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = httpx.ConnectError("down")

    data = await ag.get_stats(client)

    assert data is None


@pytest.mark.asyncio
async def test_get_stats_zero_queries_no_division_error():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [
        _make_response(200, {"num_dns_queries": 0, "num_blocked_filtering": 0,
                             "num_replaced_safebrowsing": 0, "num_replaced_parental": 0,
                             "num_replaced_safesearch": 0}),
        _make_response(200, {"protection_enabled": True, "protection_disabled_duration": 0}),
        _make_response(200, {"filters": []}),
    ]

    data = await ag.get_stats(client)

    assert data["percent"] == 0.0


# ── Toggle blocking ────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_toggle_blocking_enable():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})

    result = await ag.toggle_blocking(client, True, None)

    assert result == {"blocking": True}


@pytest.mark.asyncio
async def test_toggle_blocking_disable_with_timer():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})

    result = await ag.toggle_blocking(client, False, 300)

    assert result == {"blocking": False}
    body = json.loads(client.post.call_args.kwargs["content"])
    assert body["enabled"] is False
    assert body["duration"] == 300000
    assert "duration_ms" not in body
    assert ag._reenable_task is not None
    assert not ag._reenable_task.done()
    ag._reenable_task.cancel()


@pytest.mark.asyncio
async def test_toggle_blocking_new_toggle_cancels_pending_reenable():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})

    await ag.toggle_blocking(client, False, 300)
    first_task = ag._reenable_task

    await ag.toggle_blocking(client, True, None)
    await asyncio.sleep(0)  # let cancellation propagate

    assert first_task.cancelled()
    assert ag._reenable_task is None


@pytest.mark.asyncio
async def test_toggle_blocking_204_accepted():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(204, {})

    result = await ag.toggle_blocking(client, True, None)

    assert result == {"blocking": True}


@pytest.mark.asyncio
async def test_toggle_blocking_401_returns_error():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(401, {})

    result = await ag.toggle_blocking(client, True, None)

    assert result == {"error": "auth failed"}


@pytest.mark.asyncio
async def test_toggle_blocking_non_200_returns_error():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(500, {})

    result = await ag.toggle_blocking(client, True, None)

    assert "error" in result
    assert "500" in result["error"]


@pytest.mark.asyncio
async def test_toggle_blocking_network_error():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = Exception("network failure")

    result = await ag.toggle_blocking(client, True, None)

    assert "error" in result


@pytest.mark.asyncio
async def test_toggle_sends_zero_duration_when_no_timer():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})

    await ag.toggle_blocking(client, False, None)

    body = json.loads(client.post.call_args.kwargs["content"])
    assert body == {"enabled": False, "duration": 0}


# ── Filter refresh ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_trigger_filter_update_success():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})

    result = await ag.trigger_filter_update(client)

    assert result == {"ok": True}


@pytest.mark.asyncio
async def test_trigger_filter_update_204_accepted():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(204, {})

    result = await ag.trigger_filter_update(client)

    assert result == {"ok": True}


@pytest.mark.asyncio
async def test_trigger_filter_update_401_returns_error():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(401, {})

    result = await ag.trigger_filter_update(client)

    assert result == {"error": "auth failed"}


@pytest.mark.asyncio
async def test_trigger_filter_update_non_200_returns_error():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(500, {})

    result = await ag.trigger_filter_update(client)

    assert "error" in result
    assert "500" in result["error"]


@pytest.mark.asyncio
async def test_trigger_filter_update_timeout():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = httpx.TimeoutException("timed out")

    result = await ag.trigger_filter_update(client)

    assert result == {"error": "timeout"}


# ── Broadcast ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_broadcast_delivers_to_clients():
    ag = _fresh_adguard()
    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    events = [{"domain": "ads.example.com", "status": "blocked", "source": "blocked", "client": ""}]
    await ag._broadcast(events)

    assert not q.empty()
    payload = json.loads(q.get_nowait())
    assert payload[0]["domain"] == "ads.example.com"

    ag.remove_ws_client(q)


@pytest.mark.asyncio
async def test_broadcast_no_clients_is_noop():
    ag = _fresh_adguard()
    await ag._broadcast([{"domain": "test.com", "status": "allowed"}])


@pytest.mark.asyncio
async def test_broadcast_empty_events_is_noop():
    ag = _fresh_adguard()
    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    await ag._broadcast([])

    assert q.empty()
    ag.remove_ws_client(q)


@pytest.mark.asyncio
async def test_broadcast_full_queue_removes_client():
    ag = _fresh_adguard()
    q = asyncio.Queue(maxsize=1)
    q.put_nowait("existing_item")
    ag.add_ws_client(q)

    await ag._broadcast([{"domain": "x.com", "status": "blocked"}])

    assert q not in ag._adguard_ws_clients


@pytest.mark.asyncio
async def test_broadcast_multiple_clients():
    ag = _fresh_adguard()
    q1 = asyncio.Queue(maxsize=60)
    q2 = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q1)
    ag.add_ws_client(q2)

    await ag._broadcast([{"domain": "a.com", "status": "allowed"}])

    assert not q1.empty()
    assert not q2.empty()

    ag.remove_ws_client(q1)
    ag.remove_ws_client(q2)


# ── drop_session (no-op) ───────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_drop_session_without_login_is_noop():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    await ag.drop_session(client)
    client.get.assert_not_called()


# ── Session-cookie auth (issue #58: Basic Auth costs a bcrypt check per request) ──

class _FakeAdGuard:
    """Minimal AdGuard control API: /login issues a cookie, other paths need it."""

    def __init__(self, login_ok=True, issue_cookie=True):
        self.login_ok = login_ok
        self.issue_cookie = issue_cookie
        self.valid = set()
        self.logins = 0
        self.basic = 0
        self.seen = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.seen.append((path, request.headers.get("cookie"), request.headers.get("authorization")))
        if path.endswith("/login"):
            self.logins += 1
            body = json.loads(request.content)
            if not self.login_ok or body != {"name": "admin", "password": "testpass"}:
                return httpx.Response(403)
            if not self.issue_cookie:
                return httpx.Response(200)
            token = f"{self.logins:032x}"
            self.valid.add(token)
            return httpx.Response(200, headers={"Set-Cookie": f"agh_session={token}; Path=/; HttpOnly"})
        if path.endswith("/logout"):
            self.valid.discard((request.headers.get("cookie") or "").removeprefix("agh_session="))
            return httpx.Response(302)
        cookie = (request.headers.get("cookie") or "").removeprefix("agh_session=")
        if cookie in self.valid:
            return httpx.Response(200, json={"data": []})
        if request.headers.get("authorization") == httpx.BasicAuth("admin", "testpass")._auth_header:
            self.basic += 1
            return httpx.Response(200, json={"data": []})
        return httpx.Response(401)


def _client(fake):
    return httpx.AsyncClient(transport=httpx.MockTransport(fake))


@pytest.fixture
def creds():
    with patch.dict(os.environ, {"ADGUARD_USERNAME": "admin", "ADGUARD_PASSWORD": "testpass"}):
        yield


@pytest.mark.asyncio
async def test_session_logs_in_once_and_reuses_cookie(creds):
    ag = _fresh_adguard()
    fake = _FakeAdGuard()
    async with _client(fake) as c:
        for _ in range(5):
            r = await c.get(f"{ag.ADGUARD_BASE}/querylog", auth=ag._p1_auth())
            assert r.status_code == 200
    assert fake.logins == 1
    assert fake.basic == 0
    assert all(a is None for p, _, a in fake.seen if not p.endswith("/login"))


@pytest.mark.asyncio
async def test_session_concurrent_first_requests_share_one_login(creds):
    ag = _fresh_adguard()
    fake = _FakeAdGuard()
    async with _client(fake) as c:
        rs = await asyncio.gather(*(c.get(f"{ag.ADGUARD_BASE}/stats", auth=ag._p1_auth()) for _ in range(3)))
    assert [r.status_code for r in rs] == [200, 200, 200]
    assert fake.logins == 1


def _slow_login(fake, delay=0.05):
    async def handler(request):
        if request.url.path.endswith("/login"):
            await asyncio.sleep(delay)   # a real login takes a while; others arrive meanwhile
        return fake(request)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_session_requests_during_a_slow_login_wait_for_its_cookie(creds):
    # 1.6.0 bug: the stats fetch's three requests raced one login; the two arriving
    # mid-login saw the back-off and went out without credentials, so stats came back {}.
    ag = _fresh_adguard()
    fake = _FakeAdGuard()
    async with _slow_login(fake) as c:
        rs = await asyncio.gather(*(c.get(f"{ag.ADGUARD_BASE}/{p}", auth=ag._p1_auth())
                                    for p in ("stats", "status", "filtering/status")))
    assert [r.status_code for r in rs] == [200, 200, 200]
    assert fake.logins == 1
    assert all(ck for p, ck, _ in fake.seen if not p.endswith("/login"))


@pytest.mark.asyncio
async def test_session_a_failed_slow_login_still_backs_off(creds):
    ag = _fresh_adguard()
    fake = _FakeAdGuard(login_ok=False)
    auth = ag._p1_auth()
    async with _slow_login(fake) as c:
        rs = await asyncio.gather(*(c.get(f"{ag.ADGUARD_BASE}/stats", auth=auth) for _ in range(3)))
        again = await c.get(f"{ag.ADGUARD_BASE}/stats", auth=auth)
    assert [r.status_code for r in rs] + [again.status_code] == [401] * 4
    assert fake.logins == 1   # the waiters and the retry respect the back-off instead of logging in again


@pytest.mark.asyncio
async def test_session_expired_cookie_logs_in_again(creds):
    ag = _fresh_adguard()
    fake = _FakeAdGuard()
    async with _client(fake) as c:
        await c.get(f"{ag.ADGUARD_BASE}/status", auth=ag._p1_auth())
        fake.valid.clear()
        r = await c.get(f"{ag.ADGUARD_BASE}/status", auth=ag._p1_auth())
    assert r.status_code == 200
    assert fake.logins == 2


@pytest.mark.asyncio
async def test_session_falls_back_to_basic_auth_without_cookie(creds):
    ag = _fresh_adguard()
    fake = _FakeAdGuard(issue_cookie=False)
    async with _client(fake) as c:
        for _ in range(3):
            r = await c.get(f"{ag.ADGUARD_BASE}/status", auth=ag._p1_auth())
            assert r.status_code == 200
    assert fake.logins == 1
    assert fake.basic == 3


@pytest.mark.asyncio
async def test_session_wrong_password_still_reports_401():
    ag = _fresh_adguard(ADGUARD_PASSWORD="wrong")
    fake = _FakeAdGuard()
    async with _client(fake) as c:
        with patch.dict(os.environ, {"ADGUARD_USERNAME": "admin", "ADGUARD_PASSWORD": "wrong"}):
            r1 = await c.get(f"{ag.ADGUARD_BASE}/status", auth=ag._p1_auth())
            r2 = await c.get(f"{ag.ADGUARD_BASE}/status", auth=ag._p1_auth())
    assert (r1.status_code, r2.status_code) == (401, 401)
    assert fake.logins == 1


@pytest.mark.asyncio
async def test_session_new_credentials_get_new_session():
    ag = _fresh_adguard()
    a = ag._p1_auth()
    assert ag._p1_auth() is a
    assert ag._session(ag.ADGUARD_BASE, ("admin", "other")) is not a


@pytest.mark.asyncio
async def test_drop_session_logs_out():
    ag = _fresh_adguard()
    fake = _FakeAdGuard()
    with patch.dict(os.environ, {"ADGUARD_USERNAME": "admin", "ADGUARD_PASSWORD": "testpass"}):
        async with _client(fake) as c:
            await c.get(f"{ag.ADGUARD_BASE}/status", auth=ag._p1_auth())
            assert len(fake.valid) == 1
            await ag.drop_session(c)
    assert fake.valid == set()
    assert ag._p1_auth().cookie is None


# ── WS client management ───────────────────────────────────────────────────────

def test_add_and_remove_ws_client():
    ag = _fresh_adguard()
    q = asyncio.Queue()
    ag.add_ws_client(q)
    assert q in ag._adguard_ws_clients
    ag.remove_ws_client(q)
    assert q not in ag._adguard_ws_clients


def test_remove_nonexistent_client_is_safe():
    ag = _fresh_adguard()
    q = asyncio.Queue()
    ag.remove_ws_client(q)


# ── Watermark ──────────────────────────────────────────────────────────────────

def test_reset_watermark_sets_to_zero():
    ag = _fresh_adguard()
    ag._adguard_last_q_time = 999.0
    ag.reset_watermark()
    assert ag._adguard_last_q_time == 0.0


# ── Query status classification ────────────────────────────────────────────────

def test_blocked_reasons_set():
    ag = _fresh_adguard()
    assert "FilteredBlackList" in ag._BLOCKED_REASONS
    assert "FilteredSafeBrowsing" in ag._BLOCKED_REASONS
    assert "FilteredParental" in ag._BLOCKED_REASONS
    assert "FilteredSafeSearch" in ag._BLOCKED_REASONS
    assert "FilteredBlockedService" in ag._BLOCKED_REASONS


def test_allowed_reason_not_blocked():
    ag = _fresh_adguard()
    assert "NotFilteredNotFound" not in ag._BLOCKED_REASONS
    assert "NotFilteredWhiteList" not in ag._BLOCKED_REASONS


# ── Query poller ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_query_poller_initialises_watermark_on_first_poll():
    """First poll sets the watermark and broadcasts nothing."""
    ag = _fresh_adguard()
    ag.reset_watermark()

    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    now = 1700000000.0
    queries_resp = _make_response(200, {"data": [
        {"time": _iso(now + 2), "question": {"name": "a.com"}, "reason": "FilteredBlackList",
         "cached": False, "client": "10.0.0.1", "client_info": {"name": ""}},
        {"time": _iso(now + 1), "question": {"name": "b.com"}, "reason": "NotFilteredNotFound",
         "cached": False, "client": "10.0.0.2", "client_info": {"name": ""}},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert q.empty(), "First poll must not broadcast — only sets watermark"
    ag.remove_ws_client(q)


@pytest.mark.asyncio
async def test_query_poller_broadcasts_new_queries():
    """Second poll with newer queries broadcasts events."""
    ag = _fresh_adguard()
    now = 1700000000.0
    ag._adguard_last_q_time = now

    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    queries_resp = _make_response(200, {"data": [
        {"time": _iso(now + 2), "question": {"name": "blocked.com"}, "reason": "FilteredBlackList",
         "cached": False, "client": "10.0.0.1", "client_info": {"name": "mypc"}},
        {"time": _iso(now + 1), "question": {"name": "allowed.com"}, "reason": "NotFilteredNotFound",
         "cached": False, "client": "10.0.0.2", "client_info": {"name": ""}},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert not q.empty()
    payload = json.loads(q.get_nowait())
    domains = {e["domain"] for e in payload}
    assert "blocked.com" in domains
    assert "allowed.com" in domains

    blocked_ev = next(e for e in payload if e["domain"] == "blocked.com")
    assert blocked_ev["status"] == "blocked"
    assert blocked_ev["source"] == "blocked"
    assert blocked_ev["client"] == "mypc"

    allowed_ev = next(e for e in payload if e["domain"] == "allowed.com")
    assert allowed_ev["status"] == "allowed"
    assert allowed_ev["source"] == "upstream"

    ag.remove_ws_client(q)


@pytest.mark.asyncio
async def test_query_poller_cached_query():
    ag = _fresh_adguard()
    now = 1700000000.0
    ag._adguard_last_q_time = now

    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    queries_resp = _make_response(200, {"data": [
        {"time": _iso(now + 1), "question": {"name": "cached.com"}, "reason": "NotFilteredNotFound",
         "cached": True, "client": "10.0.0.1", "client_info": {"name": ""}},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert not q.empty()
    payload = json.loads(q.get_nowait())
    assert payload[0]["source"] == "cache"
    assert payload[0]["status"] == "allowed"

    ag.remove_ws_client(q)


@pytest.mark.asyncio
async def test_query_poller_empty_response_no_broadcast():
    ag = _fresh_adguard()
    ag._adguard_last_q_time = 1.0

    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _make_response(200, {"data": []})

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert q.empty()
    ag.remove_ws_client(q)


@pytest.mark.asyncio
async def test_query_poller_skips_when_no_clients():
    """Poller must not call the API when no SSE clients are connected."""
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    client.get.assert_not_called()


@pytest.mark.asyncio
async def test_query_poller_401_does_not_broadcast():
    ag = _fresh_adguard()
    ag._adguard_last_q_time = 1.0

    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _make_response(401, {})

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert q.empty()
    ag.remove_ws_client(q)


@pytest.mark.asyncio
async def test_query_poller_client_info_name_preferred():
    """client_info.name takes priority over client IP."""
    ag = _fresh_adguard()
    now = 1700000000.0
    ag._adguard_last_q_time = now

    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    queries_resp = _make_response(200, {"data": [
        {"time": _iso(now + 1), "question": {"name": "test.com"}, "reason": "NotFilteredNotFound",
         "cached": False, "client": "192.168.1.50", "client_info": {"name": "laptop"}},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert not q.empty(), "Expected a broadcast but queue is empty"
    payload = json.loads(q.get_nowait())
    assert payload[0]["client"] == "laptop"

    ag.remove_ws_client(q)


@pytest.mark.asyncio
async def test_query_poller_client_ip_fallback():
    """When client_info has no name, fall back to the client IP string."""
    ag = _fresh_adguard()
    now = 1700000000.0
    ag._adguard_last_q_time = now

    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    queries_resp = _make_response(200, {"data": [
        {"time": _iso(now + 1), "question": {"name": "test.com"}, "reason": "NotFilteredNotFound",
         "cached": False, "client": "192.168.1.99", "client_info": {"name": ""}},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert not q.empty(), "Expected a broadcast but queue is empty"
    payload = json.loads(q.get_nowait())
    assert payload[0]["client"] == "192.168.1.99"

    ag.remove_ws_client(q)


# ── Domain ignore filtering ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_ignore_patterns_suppress_matching_domain():
    ag = _fresh_adguard(ADGUARD_IGNORE_DOMAINS=r".*\.local$")
    now = 1700000000.0
    ag._adguard_last_q_time = now

    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    queries_resp = _make_response(200, {"data": [
        {"time": _iso(now + 1), "question": {"name": "printer.home.local"},
         "reason": "NotFilteredNotFound", "cached": False, "client": "", "client_info": {"name": ""}},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert q.empty(), "Ignored domain must not be broadcast"
    ag.remove_ws_client(q)


@pytest.mark.asyncio
async def test_ignore_patterns_pass_non_matching_domain():
    ag = _fresh_adguard(ADGUARD_IGNORE_DOMAINS=r".*\.local$")
    now = 1700000000.0
    ag._adguard_last_q_time = now

    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    queries_resp = _make_response(200, {"data": [
        {"time": _iso(now + 1), "question": {"name": "example.com"},
         "reason": "NotFilteredNotFound", "cached": False, "client": "", "client_info": {"name": ""}},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert not q.empty(), "Non-ignored domain must be broadcast"
    payload = json.loads(q.get_nowait())
    assert payload[0]["domain"] == "example.com"
    ag.remove_ws_client(q)


@pytest.mark.asyncio
async def test_ignore_patterns_case_insensitive():
    ag = _fresh_adguard(ADGUARD_IGNORE_DOMAINS=r".*\.LOCAL$")
    now = 1700000000.0
    ag._adguard_last_q_time = now

    q = asyncio.Queue(maxsize=60)
    ag.add_ws_client(q)

    queries_resp = _make_response(200, {"data": [
        {"time": _iso(now + 1), "question": {"name": "device.home.local"},
         "reason": "NotFilteredNotFound", "cached": False, "client": "", "client_info": {"name": ""}},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert q.empty(), "Case-insensitive match must suppress domain"
    ag.remove_ws_client(q)


# ══════════════════════════════════════════════════════════════════════════════
# Second AdGuard instance (2-player local mode)
# ══════════════════════════════════════════════════════════════════════════════

def test_auth2_reads_from_env():
    ag = _fresh_adguard2(ADGUARD2_USERNAME="p2user", ADGUARD2_PASSWORD="p2secret")
    assert ag._auth2() == ("p2user", "p2secret")


def test_auth2_defaults_empty_when_missing():
    ag = _fresh_adguard2(ADGUARD2_USERNAME="", ADGUARD2_PASSWORD="")
    assert ag._auth2() == ("", "")


# ── P2 stats ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_p2_stats_happy_path():
    ag = _fresh_adguard2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [
        _make_response(200, {
            "num_dns_queries": 1000, "num_blocked_filtering": 100,
            "num_replaced_safebrowsing": 0, "num_replaced_parental": 0, "num_replaced_safesearch": 0,
        }),
        _make_response(200, {"protection_enabled": True, "protection_disabled_duration": 0}),
        _make_response(200, {"filters": [{"rules_count": 12345}]}),
    ]

    data = await ag.get_p2_stats(client)

    assert data["queries"] == 1000
    assert data["blocked"] == 100
    assert data["gravity"] == 12345
    assert data["blocking"] is True
    # Second instance must be queried, not the primary
    assert client.get.call_args_list[0].args[0].startswith("http://adguard2:3000/control")


@pytest.mark.asyncio
async def test_get_p2_stats_401_returns_none():
    ag = _fresh_adguard2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [
        _make_response(401, {}),
        _make_response(200, {"protection_enabled": True, "protection_disabled_duration": 0}),
        _make_response(200, {"filters": []}),
    ]

    assert await ag.get_p2_stats(client) is None


@pytest.mark.asyncio
async def test_get_p2_stats_network_error_returns_none():
    ag = _fresh_adguard2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = httpx.ConnectError("down")

    assert await ag.get_p2_stats(client) is None


# ── P2 toggle ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_toggle_p2_blocking_enable():
    ag = _fresh_adguard2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})

    result = await ag.toggle_p2_blocking(client, True, None)

    assert result == {"blocking": True}
    assert client.post.call_args.args[0].startswith("http://adguard2:3000/control")


@pytest.mark.asyncio
async def test_toggle_p2_blocking_disable_with_timer_schedules_p2_task():
    ag = _fresh_adguard2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})

    result = await ag.toggle_p2_blocking(client, False, 300)

    assert result == {"blocking": False}
    assert ag._reenable2_task is not None
    assert not ag._reenable2_task.done()
    ag._reenable2_task.cancel()


@pytest.mark.asyncio
async def test_toggle_p2_blocking_401_returns_error():
    ag = _fresh_adguard2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(401, {})

    assert await ag.toggle_p2_blocking(client, True, None) == {"error": "auth failed"}


@pytest.mark.asyncio
async def test_toggle_p2_does_not_cancel_p1_reenable():
    """P1 and P2 re-enable timers are independent."""
    ag = _fresh_adguard2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})

    await ag.toggle_blocking(client, False, 300)
    p1_task = ag._reenable_task

    await ag.toggle_p2_blocking(client, True, None)

    assert ag._reenable_task is p1_task
    assert not p1_task.done()
    p1_task.cancel()


# ── P2 filter refresh ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_trigger_p2_gravity_update_success():
    ag = _fresh_adguard2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})

    result = await ag.trigger_p2_gravity_update(client)

    assert result == {"ok": True}
    assert client.post.call_args.args[0].startswith("http://adguard2:3000/control")


@pytest.mark.asyncio
async def test_trigger_p2_gravity_update_timeout():
    ag = _fresh_adguard2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = httpx.TimeoutException("timed out")

    assert await ag.trigger_p2_gravity_update(client) == {"error": "timeout"}


# ── P2 ws-client isolation ──────────────────────────────────────────────────────

def test_p2_ws_client_isolated_from_p1():
    ag = _fresh_adguard2()
    q = asyncio.Queue()
    ag.add_p2_ws_client(q)
    assert q in ag._adguard2_ws_clients
    assert q not in ag._adguard_ws_clients
    ag.remove_p2_ws_client(q)
    assert q not in ag._adguard2_ws_clients


def test_reset_p2_watermark_sets_to_zero():
    ag = _fresh_adguard2()
    ag._adguard2_last_q_time = 999.0
    ag.reset_p2_watermark()
    assert ag._adguard2_last_q_time == 0.0


@pytest.mark.asyncio
async def test_drop_p2_session_is_noop():
    ag = _fresh_adguard2()
    client = AsyncMock(spec=httpx.AsyncClient)
    await ag.drop_p2_session(client)
    client.delete.assert_not_called()


# ── P2 poller ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_query_p2_poller_broadcasts_new_queries():
    ag = _fresh_adguard2()
    now = 1700000000.0
    ag._adguard2_last_q_time = now

    q = asyncio.Queue(maxsize=60)
    ag.add_p2_ws_client(q)

    queries_resp = _make_response(200, {"data": [
        {"time": _iso(now + 2), "question": {"name": "blocked.com"}, "reason": "FilteredBlackList",
         "cached": False, "client": "10.0.0.1", "client_info": {"name": "pc2"}},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_p2_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert not q.empty()
    payload = json.loads(q.get_nowait())
    ev = payload[0]
    assert ev["domain"] == "blocked.com"
    assert ev["status"] == "blocked"
    assert ev["client"] == "pc2"
    assert client.get.call_args.args[0].startswith("http://adguard2:3000/control")
    ag.remove_p2_ws_client(q)


@pytest.mark.asyncio
async def test_query_p2_poller_skips_when_no_p2_clients_even_if_p1_connected():
    """P2 poller keys off the P2 client set only."""
    ag = _fresh_adguard2()
    ag.add_ws_client(asyncio.Queue())  # a P1 client, but no P2 clients
    client = AsyncMock(spec=httpx.AsyncClient)

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ag.query_p2_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    client.get.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("timer", [None, 0, -5, 30, 86400])
async def test_enable_never_sends_a_duration(timer):
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})
    await ag.toggle_blocking(client, True, timer)
    body = json.loads(client.post.call_args.kwargs["content"])
    assert body == {"enabled": True, "duration": 0}
    assert ag._reenable_task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("timer,ms", [(10, 10000), (30, 30000), (60, 60000), (600, 600000), (3600, 3600000), (86399, 86399000)])
async def test_timed_disable_sends_server_side_duration(timer, ms):
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})
    assert await ag.toggle_blocking(client, False, timer) == {"blocking": False}
    body = json.loads(client.post.call_args.kwargs["content"])
    assert body == {"enabled": False, "duration": ms}
    assert isinstance(body["duration"], int)
    assert ag._reenable_task is not None and not ag._reenable_task.done()
    ag._reenable_task.cancel()


@pytest.mark.asyncio
async def test_p2_timed_disable_sends_server_side_duration():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})
    assert await ag.toggle_p2_blocking(client, False, 600) == {"blocking": False}
    body = json.loads(client.post.call_args.kwargs["content"])
    assert body == {"enabled": False, "duration": 600000}
    ag._reenable2_task.cancel()
    await ag.toggle_p2_blocking(client, True, None)
    assert json.loads(client.post.call_args.kwargs["content"]) == {"enabled": True, "duration": 0}


@pytest.mark.asyncio
async def test_backup_reenable_uses_api_field_name():
    ag = _fresh_adguard()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {})
    with patch("asyncio.sleep", new=AsyncMock()):
        await ag._reenable_after(client, "http://adguard/control", ("u", "p"), 5)
    assert json.loads(client.post.call_args.kwargs["content"]) == {"enabled": True, "duration": 0}
