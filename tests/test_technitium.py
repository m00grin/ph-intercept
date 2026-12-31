"""Tests for core/technitium.py: auth, stats, blocking, query-log events, poller."""

import asyncio
import os
import sys
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import httpx


# ── Helpers ─────────────────────────────────────────────────────────────────

def _fresh_technitium(**extra_env):
    """Return a freshly imported core.technitium with clean global state.

    Both instances default to a permanent API token so most tests skip the login
    round-trip; auth-specific tests override the token to exercise login."""
    mods = [k for k in sys.modules if k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    env = {
        "PROVIDER": "technitium",
        "TECHNITIUM_URL": "http://tech:5380",
        "TECHNITIUM_TOKEN": "tok",
        "TECHNITIUM2_URL": "http://tech2:5380",
        "TECHNITIUM2_TOKEN": "tok2",
        "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle",
    }
    env.update(extra_env)
    with patch.dict(os.environ, env, clear=True):
        import core.technitium as t
        return t


def _resp(body: dict, status_code: int = 200) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = body
    return resp


def _ok(response: dict | None = None) -> dict:
    body = {"status": "ok"}
    if response is not None:
        body["response"] = response
    return body


# ── Auth ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_static_token_skips_login():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    assert await t._ensure_auth(client, t._p1) is True
    client.get.assert_not_called()
    assert t._p1.token == "tok"


@pytest.mark.asyncio
async def test_login_success_sets_session_token():
    t = _fresh_technitium(TECHNITIUM_TOKEN="", TECHNITIUM_USER="admin", TECHNITIUM_PASSWORD="pw")
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp({"status": "ok", "token": "sess123"})
    assert await t._ensure_auth(client, t._p1) is True
    assert t._p1.token == "sess123"
    assert t._p1.login_token is True
    # credentials go in the form body, never the URL; TOTP omitted when unset
    form = client.post.call_args.kwargs["data"]
    assert form["user"] == "admin" and form["pass"] == "pw" and "totp" not in form
    assert "params" not in client.post.call_args.kwargs and not client.get.called


@pytest.mark.asyncio
async def test_login_includes_totp_when_set():
    t = _fresh_technitium(TECHNITIUM_TOKEN="", TECHNITIUM_USER="admin",
                          TECHNITIUM_PASSWORD="pw", TECHNITIUM_TOTP="999111")
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp({"status": "ok", "token": "sess"})
    await t._ensure_auth(client, t._p1)
    assert client.post.call_args.kwargs["data"]["totp"] == "999111"


@pytest.mark.asyncio
async def test_login_rejected_sets_error():
    t = _fresh_technitium(TECHNITIUM_TOKEN="", TECHNITIUM_USER="admin", TECHNITIUM_PASSWORD="bad")
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp({"status": "invalid-user"})
    assert await t._ensure_auth(client, t._p1) is False
    assert t._p1.token is None
    assert t._p1.last_error == "invalid-user"


@pytest.mark.asyncio
async def test_login_network_error():
    t = _fresh_technitium(TECHNITIUM_TOKEN="", TECHNITIUM_USER="admin", TECHNITIUM_PASSWORD="pw")
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = httpx.ConnectError("down")
    client.get.side_effect = httpx.ConnectError("down")
    assert await t._ensure_auth(client, t._p1) is False
    assert t._p1.last_error == "auth_failed"
    assert client.post.await_count + client.get.await_count >= 1


@pytest.mark.asyncio
async def test_no_credentials_reports_auth_required():
    t = _fresh_technitium(TECHNITIUM_TOKEN="", TECHNITIUM_USER="", TECHNITIUM_PASSWORD="")
    client = AsyncMock(spec=httpx.AsyncClient)
    assert await t._ensure_auth(client, t._p1) is False
    assert t._p1.last_error == "auth_required"


@pytest.mark.asyncio
async def test_auth_lock_prevents_double_login():
    t = _fresh_technitium(TECHNITIUM_TOKEN="", TECHNITIUM_USER="admin", TECHNITIUM_PASSWORD="pw")
    client = AsyncMock(spec=httpx.AsyncClient)
    calls = 0

    async def slow(*a, **k):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return _resp({"status": "ok", "token": "sess"})

    client.post.side_effect = slow
    await asyncio.gather(t._ensure_auth(client, t._p1), t._ensure_auth(client, t._p1))
    assert calls == 1


# ── _api_call ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_api_call_invalid_token_reauths_once():
    t = _fresh_technitium(TECHNITIUM_TOKEN="", TECHNITIUM_USER="admin", TECHNITIUM_PASSWORD="pw")
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = [
        _resp({"status": "ok", "token": "sess1"}),         # initial login
        _resp({"status": "ok", "token": "sess2"}),         # re-login
    ]
    client.get.side_effect = [
        _resp({"status": "invalid-token"}),                # expired session
        _resp(_ok({"value": 1})),                          # retried call succeeds
    ]
    data = await t._api_call(client, t._p1, "settings/get")
    assert data == _ok({"value": 1})
    assert t._p1.token == "sess2"


@pytest.mark.asyncio
async def test_api_call_error_status_returns_none():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp({"status": "error", "errorMessage": "boom"})
    assert await t._api_call(client, t._p1, "settings/get") is None
    assert t._p1.last_error == "error"


@pytest.mark.asyncio
async def test_api_call_network_error_returns_none():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = httpx.ConnectError("down")
    assert await t._api_call(client, t._p1, "settings/get") is None
    assert t._p1.last_error == "unreachable"


# ── Stats ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_stats_happy_path():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [
        _resp(_ok({"stats": {"totalQueries": 1000, "totalBlocked": 250,
                             "totalNoError": 700, "blockListZones": 5000, "blockedZones": 3}})),
        _resp(_ok({"enableBlocking": True})),
    ]
    data = await t.get_stats(client)
    assert data["queries"] == 1000
    assert data["blocked"] == 250
    assert data["no_error"] == 700
    assert data["percent"] == 25.0
    assert data["gravity"] == 5003
    assert data["blocking"] is True
    assert data["block_timer"] is None


@pytest.mark.asyncio
async def test_get_stats_blocking_disabled():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [
        _resp(_ok({"stats": {"totalQueries": 10, "totalBlocked": 0}})),
        _resp(_ok({"enableBlocking": False})),
    ]
    data = await t.get_stats(client)
    assert data["blocking"] is False
    assert data["percent"] == 0.0
    assert data["gravity"] == 0


@pytest.mark.asyncio
async def test_get_stats_reports_temp_disable_countdown_and_skips_settings():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    t._p1.temp_disable_until = time.monotonic() + 42
    client.get.side_effect = [
        _resp(_ok({"stats": {"totalQueries": 10, "totalBlocked": 2}})),
    ]
    data = await t.get_stats(client)
    assert data["blocking"] is False
    assert 40 <= data["block_timer"] <= 42
    assert client.get.call_count == 1  # settings/get skipped while timer runs


@pytest.mark.asyncio
async def test_get_stats_api_unavailable_returns_none():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp({"status": "error"})
    assert await t.get_stats(client) is None


# ── Blocking control ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_toggle_enable():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(_ok())
    t._p1.temp_disable_until = time.monotonic() + 100  # should be cleared on enable
    res = await t.toggle_blocking(client, True)
    assert res == {"blocking": True}
    assert t._p1.temp_disable_until is None
    call = client.get.call_args
    assert call.args[0].endswith("/api/settings/set")
    assert call.kwargs["params"]["enableBlocking"] == "true"


@pytest.mark.asyncio
async def test_toggle_disable_no_timer():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(_ok())
    res = await t.toggle_blocking(client, False)
    assert res == {"blocking": False}
    assert client.get.call_args.kwargs["params"]["enableBlocking"] == "false"


@pytest.mark.asyncio
async def test_toggle_disable_with_timer_uses_temporary_disable():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(_ok({"temporaryDisableBlockingTill": "2030-01-01T00:00:00Z"}))
    res = await t.toggle_blocking(client, False, 90)
    try:
        assert res["blocking"] is False
        assert res["block_timer"] == 90
        assert t._p1.temp_disable_until is not None
        call = client.get.call_args
        assert call.args[0].endswith("/api/settings/temporaryDisableBlocking")
        assert call.kwargs["params"]["minutes"] == "2"  # ceil(90/60)
    finally:
        if t._p1.reenable_task:
            t._p1.reenable_task.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds,minutes", [(1, "1"), (59, "1"), (60, "1"), (61, "2"), (120, "2"), (121, "3")])
async def test_timer_minute_rounding(seconds, minutes):
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(_ok({}))
    await t.toggle_blocking(client, False, seconds)
    try:
        assert client.get.call_args.kwargs["params"]["minutes"] == minutes
    finally:
        if t._p1.reenable_task:
            t._p1.reenable_task.cancel()


@pytest.mark.asyncio
async def test_toggle_api_failure_returns_error():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp({"status": "error"})
    res = await t.toggle_blocking(client, True)
    assert "error" in res


@pytest.mark.asyncio
async def test_trigger_filter_update_success_and_failure():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(_ok())
    assert await t.trigger_filter_update(client) == {"ok": True}
    client.get.return_value = _resp({"status": "error"})
    assert "error" in await t.trigger_filter_update(client)


# ── Source mapping ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("rt,expected", [
    ("Blocked", "blocked"),
    ("UpstreamBlocked", "blocked"),
    ("UpstreamBlockedCached", "blocked"),
    ("CacheBlocked", "blocked"),
    ("Dropped", "blocked"),
    ("Cached", "cache"),
    ("Recursive", "upstream"),
    ("Authoritative", "upstream"),
    ("", "upstream"),
])
def test_source_for(rt, expected):
    t = _fresh_technitium()
    assert t._source_for(rt) == expected


# ── Query log -> events ──────────────────────────────────────────────────────

def _entry(qname, rt="Recursive", client="1.1.1.1", ts="t"):
    return {"timestamp": ts, "qname": qname, "responseType": rt,
            "clientIpAddress": client, "qtype": "A"}


@pytest.mark.asyncio
async def test_events_warmup_emits_nothing_then_new_only():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    entries = [_entry("b.com", "Blocked", ts="2"), _entry("a.com", "Recursive", ts="1")]
    client.get.return_value = _resp(_ok({"entries": entries}))

    first = await t._fetch_events(client, t._p1)
    assert first == []
    assert t._p1.warm is True

    entries2 = [_entry("c.com", "Blocked", client="9.9.9.9", ts="3")] + entries
    client.get.return_value = _resp(_ok({"entries": entries2}))
    second = await t._fetch_events(client, t._p1)
    assert [e["domain"] for e in second] == ["c.com"]
    assert second[0]["status"] == "blocked"
    assert second[0]["source"] == "blocked"
    assert second[0]["client"] == "9.9.9.9"


@pytest.mark.asyncio
async def test_events_emitted_oldest_first():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    t._p1.warm = True  # skip baseline
    # API returns newest-first; events should come out oldest-first
    entries = [_entry("new.com", ts="3"), _entry("mid.com", ts="2"), _entry("old.com", ts="1")]
    client.get.return_value = _resp(_ok({"entries": entries}))
    events = await t._fetch_events(client, t._p1)
    assert [e["domain"] for e in events] == ["old.com", "mid.com", "new.com"]


@pytest.mark.asyncio
async def test_events_dedup_not_re_emitted():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    t._p1.warm = True
    entries = [_entry("x.com", ts="1")]
    client.get.return_value = _resp(_ok({"entries": entries}))
    assert len(await t._fetch_events(client, t._p1)) == 1
    assert await t._fetch_events(client, t._p1) == []  # same entry, deduped


@pytest.mark.asyncio
async def test_events_ignore_domains_filtered():
    t = _fresh_technitium(TECHNITIUM_IGNORE_DOMAINS=r".*\.local$")
    client = AsyncMock(spec=httpx.AsyncClient)
    t._p1.warm = True
    entries = [_entry("host.local", ts="2"), _entry("real.com", ts="1")]
    client.get.return_value = _resp(_ok({"entries": entries}))
    events = await t._fetch_events(client, t._p1)
    assert [e["domain"] for e in events] == ["real.com"]


@pytest.mark.asyncio
async def test_events_empty_marks_warm():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(_ok({"entries": []}))
    assert await t._fetch_events(client, t._p1) == []
    assert t._p1.warm is True


def test_seen_limit_is_bounded():
    t = _fresh_technitium()
    for i in range(t._SEEN_LIMIT + 50):
        t._remember(t._p1, f"key-{i}")
    assert len(t._p1.seen_keys) == t._SEEN_LIMIT
    assert len(t._p1.seen_set) == t._SEEN_LIMIT


# ── Broadcast / SSE plumbing ─────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_broadcast_delivers_to_clients():
    t = _fresh_technitium()
    q = asyncio.Queue(maxsize=60)
    t.add_ws_client(q)
    await t._broadcast(t._p1, [{"domain": "x.com", "status": "allowed", "source": "upstream", "client": ""}])
    assert not q.empty()


@pytest.mark.asyncio
async def test_broadcast_no_clients_is_noop():
    t = _fresh_technitium()
    await t._broadcast(t._p1, [{"domain": "x.com"}])  # no raise


@pytest.mark.asyncio
async def test_broadcast_empty_events_is_noop():
    t = _fresh_technitium()
    q = asyncio.Queue(maxsize=60)
    t.add_ws_client(q)
    await t._broadcast(t._p1, [])
    assert q.empty()


@pytest.mark.asyncio
async def test_broadcast_full_queue_sends_sentinel_and_drops_client():
    t = _fresh_technitium()
    q = asyncio.Queue(maxsize=1)
    q.put_nowait("filler")  # queue now full
    t.add_ws_client(q)
    await t._broadcast(t._p1, [{"domain": "x.com"}])
    assert q not in t._p1.ws_clients


def test_reset_watermark_clears_warm_and_seen():
    t = _fresh_technitium()
    t._p1.warm = True
    t._remember(t._p1, "k")
    t.reset_watermark()
    assert t._p1.warm is False
    assert not t._p1.seen_set
    assert not t._p1.seen_keys


# ── drop_session ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_drop_session_static_token_no_logout_call():
    t = _fresh_technitium()  # static token "tok", login_token False
    client = AsyncMock(spec=httpx.AsyncClient)
    await t.drop_session(client)
    client.get.assert_not_called()
    assert t._p1.token == "tok"  # reverts to static


@pytest.mark.asyncio
async def test_drop_session_login_token_logs_out_and_reverts():
    t = _fresh_technitium(TECHNITIUM_TOKEN="", TECHNITIUM_USER="admin", TECHNITIUM_PASSWORD="pw")
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _resp({"status": "ok", "token": "sess"})
    await t._ensure_auth(client, t._p1)
    client.get.reset_mock()
    await t.drop_session(client)
    assert client.get.call_args.args[0].endswith("/api/user/logout")
    assert t._p1.token is None  # no static token to revert to
    assert t._p1.login_token is False


# ── Second-instance independence + probe ─────────────────────────────────────

def test_p2_ws_clients_are_independent():
    t = _fresh_technitium()
    q = asyncio.Queue()
    t.add_p2_ws_client(q)
    assert q in t._p2.ws_clients
    assert q not in t._p1.ws_clients


@pytest.mark.asyncio
async def test_get_p2_stats_uses_second_instance():
    """get_p2_stats must read/write _p2 state, not _p1."""
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [
        _resp(_ok({"stats": {"totalQueries": 42, "totalBlocked": 7}})),
        _resp(_ok({"enableBlocking": True})),
    ]
    data = await t.get_p2_stats(client)
    assert data["queries"] == 42
    assert data["blocked"] == 7
    call = client.get.call_args_list[0]
    assert "tech2" in call.args[0]
    assert t._p1.warm is False  # p1 state untouched


@pytest.mark.asyncio
async def test_toggle_p2_blocking_uses_second_instance():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(_ok())
    t._p2.temp_disable_until = time.monotonic() + 100  # should be cleared on enable
    res = await t.toggle_p2_blocking(client, True)
    assert res == {"blocking": True}
    assert t._p2.temp_disable_until is None
    call = client.get.call_args
    assert "tech2" in call.args[0]


@pytest.mark.asyncio
async def test_trigger_p2_gravity_update_uses_second_instance():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(_ok())
    res = await t.trigger_p2_gravity_update(client)
    assert res == {"ok": True}
    call = client.get.call_args
    assert "tech2" in call.args[0]


@pytest.mark.asyncio
async def test_probe_p2_success():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _resp(_ok({"entries": []}))
    assert await t.probe_p2(client) is None


@pytest.mark.asyncio
async def test_probe_p2_auth_failure_message():
    t = _fresh_technitium(TECHNITIUM2_TOKEN="", TECHNITIUM2_USER="", TECHNITIUM2_PASSWORD="")
    client = AsyncMock(spec=httpx.AsyncClient)
    err = await t.probe_p2(client)
    assert err and "authentication failed" in err


@pytest.mark.asyncio
async def test_probe_p2_missing_query_log_app_message():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    # auth ok (static token), but logs/query rejects: app not installed
    client.get.return_value = _resp({"status": "error", "errorMessage": "no such app"})
    err = await t.probe_p2(client)
    assert err and "Query Logs (Sqlite)" in err


@pytest.mark.asyncio
async def test_probe_p2_unreachable_reports_auth_bucket():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = httpx.ConnectError("down")
    err = await t.probe_p2(client)
    assert err and "Could not reach or authenticate" in err


# ── Poller (safe yielding-sleep; never a bare AsyncMock sleep) ────────────────

@pytest.mark.asyncio
async def test_query_poller_broadcasts_new_events():
    t = _fresh_technitium()
    client = AsyncMock(spec=httpx.AsyncClient)
    t._p1.warm = True  # so the first fetch emits instead of baselining
    q = asyncio.Queue(maxsize=60)
    t.add_ws_client(q)
    client.get.return_value = _resp(_ok({"entries": [_entry("live.com", "Blocked", "9.9.9.9", ts="1")]}))

    real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_k):
        await real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        task = asyncio.create_task(t.query_poller(client))
        await real_sleep(0.02)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    t.remove_ws_client(q)
    assert not q.empty()
    assert "live.com" in q.get_nowait()
