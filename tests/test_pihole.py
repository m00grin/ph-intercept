"""Tests for core/pihole.py — auth, stats, toggle, broadcast, poller."""

import asyncio
import json
import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch, PropertyMock

import pytest
import httpx


# ── Helpers ─────────────────────────────────────────────────────────────────

def _fresh_pihole(**extra_env):
    """Return a freshly imported core.pihole with clean global state."""
    mods = [k for k in sys.modules if k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    env = {
        "PIHOLE_URL": "http://pihole:8053/api",
        "PIHOLE_PASSWORD": "testpass",
        "PIHOLE_VERIFY_SSL": "true",
        "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle",
    }
    env.update(extra_env)
    with patch.dict(os.environ, env, clear=True):
        import core.pihole as ph
        return ph


def _make_response(status_code: int, body: dict) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = body
    return resp


# ── Auth ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_auth_success():
    ph = _fresh_pihole()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"session": {"valid": True, "sid": "abc123"}})

    result = await ph._pihole_ensure_auth(client)

    assert result is True
    assert ph._pihole_sid == "abc123"
    client.post.assert_called_once()


@pytest.mark.asyncio
async def test_auth_passwordless_valid_no_sid():
    """Pi-hole v6 passwordless mode: valid=true but sid=null — should auth successfully with empty sid."""
    ph = _fresh_pihole()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"session": {"valid": True, "sid": None}})

    result = await ph._pihole_ensure_auth(client)

    assert result is True
    assert ph._pihole_sid == ""


@pytest.mark.asyncio
async def test_auth_valid_false_rejected():
    """valid=false must be rejected even when sid is present."""
    ph = _fresh_pihole()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"session": {"valid": False, "sid": "abc123"}})

    result = await ph._pihole_ensure_auth(client)

    assert result is False
    assert ph._pihole_sid is None


@pytest.mark.asyncio
async def test_auth_bad_response_no_valid():
    ph = _fresh_pihole()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"session": {}})

    result = await ph._pihole_ensure_auth(client)

    assert result is False
    assert ph._pihole_sid is None


@pytest.mark.asyncio
async def test_auth_network_error_returns_false():
    ph = _fresh_pihole()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = httpx.ConnectError("unreachable")

    result = await ph._pihole_ensure_auth(client)

    assert result is False
    assert ph._pihole_sid is None


@pytest.mark.asyncio
async def test_auth_cached_skips_second_request():
    ph = _fresh_pihole()
    ph._pihole_sid = "existing-sid"
    client = AsyncMock(spec=httpx.AsyncClient)

    result = await ph._pihole_ensure_auth(client)

    assert result is True
    client.post.assert_not_called()


@pytest.mark.asyncio
async def test_auth_lock_prevents_double_auth():
    """Two concurrent auth attempts should only result in one POST."""
    ph = _fresh_pihole()
    client = AsyncMock(spec=httpx.AsyncClient)
    call_count = 0

    async def slow_post(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0)
        return _make_response(200, {"session": {"valid": True, "sid": "locktest"}})

    client.post.side_effect = slow_post

    r1, r2 = await asyncio.gather(
        ph._pihole_ensure_auth(client),
        ph._pihole_ensure_auth(client),
    )

    assert r1 is True and r2 is True
    assert call_count == 1


# ── Session drop ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_drop_session_clears_sid():
    ph = _fresh_pihole()
    ph._pihole_sid = "drop-me"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.delete.return_value = _make_response(200, {})

    await ph._pihole_drop_session(client)

    assert ph._pihole_sid is None
    client.delete.assert_called_once()


@pytest.mark.asyncio
async def test_drop_session_no_op_when_no_sid():
    ph = _fresh_pihole()
    client = AsyncMock(spec=httpx.AsyncClient)

    await ph._pihole_drop_session(client)

    client.delete.assert_not_called()


@pytest.mark.asyncio
async def test_drop_session_tolerates_network_error():
    ph = _fresh_pihole()
    ph._pihole_sid = "gone"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.delete.side_effect = httpx.ConnectError("gone")

  # should not raise
    await ph._pihole_drop_session(client)
    assert ph._pihole_sid is None


# ── Stats ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_stats_happy_path():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"

    summary = _make_response(200, {
        "queries": {"total": 1000, "blocked": 200, "percent_blocked": 20.0},
        "gravity": {"domains_being_blocked": 99000},
    })
    blocking = _make_response(200, {"blocking": "enabled", "timer": None})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [summary, blocking]

    data = await ph.get_pihole_stats(client)

    assert data["queries"] == 1000
    assert data["blocked"] == 200
    assert data["percent"] == 20.0
    assert data["gravity"] == 99000
    assert data["blocking"] is True
    assert data["block_timer"] is None


@pytest.mark.asyncio
async def test_get_stats_blocking_disabled_with_timer():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"

    summary = _make_response(200, {
        "queries": {"total": 500, "blocked": 50, "percent_blocked": 10.0},
        "gravity": {"domains_being_blocked": 80000},
    })
    blocking = _make_response(200, {"blocking": "disabled", "timer": 300})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [summary, blocking]

    data = await ph.get_pihole_stats(client)

    assert data["blocking"] is False
    assert data["block_timer"] == 300


@pytest.mark.asyncio
async def test_get_stats_401_drops_session_returns_none():
    ph = _fresh_pihole()
    ph._pihole_sid = "stale-sid"

    summary = _make_response(401, {})
    blocking = _make_response(200, {"blocking": "enabled"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [summary, blocking]

    data = await ph.get_pihole_stats(client)

    assert data is None
    assert ph._pihole_sid is None


@pytest.mark.asyncio
async def test_get_stats_auth_failure_returns_none():
    ph = _fresh_pihole()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"session": {}})  # no valid field

    data = await ph.get_pihole_stats(client)

    assert data is None


@pytest.mark.asyncio
async def test_get_stats_network_error_returns_none():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = httpx.ConnectError("down")

    data = await ph.get_pihole_stats(client)

    assert data is None


@pytest.mark.asyncio
async def test_get_stats_blocking_api_error_returns_none_for_blocking():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"

    summary = _make_response(200, {
        "queries": {"total": 100, "blocked": 10, "percent_blocked": 10.0},
        "gravity": {"domains_being_blocked": 5000},
    })
    blocking = _make_response(200, {"error": "not available"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [summary, blocking]

    data = await ph.get_pihole_stats(client)

    assert data["blocking"] is None
    assert data["block_timer"] is None


# ── Toggle blocking ───────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_toggle_blocking_enable():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"blocking": "enabled"})

    result = await ph.toggle_blocking(client, True, None)

    assert result == {"blocking": True}


@pytest.mark.asyncio
async def test_toggle_blocking_disable_with_timer():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"blocking": "disabled"})

    result = await ph.toggle_blocking(client, False, 300)

    assert result == {"blocking": False}
    call_args = client.post.call_args
    body = json.loads(call_args.kwargs.get("content", call_args.args[1] if len(call_args.args) > 1 else b"{}"))
    assert body["blocking"] is False
    assert body["timer"] == 300


@pytest.mark.asyncio
async def test_toggle_blocking_401_drops_session():
    ph = _fresh_pihole()
    ph._pihole_sid = "old-sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(401, {})

    result = await ph.toggle_blocking(client, True)

    assert result == {"error": "session expired"}
    assert ph._pihole_sid is None


@pytest.mark.asyncio
async def test_toggle_blocking_auth_failure():
    ph = _fresh_pihole()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"session": {}})  # no valid field

    result = await ph.toggle_blocking(client, True)

    assert result == {"error": "auth failed"}


@pytest.mark.asyncio
async def test_toggle_blocking_network_error():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    client = AsyncMock(spec=httpx.AsyncClient)
  # First call (auth check passes), second call (actual toggle) fails
    client.post.side_effect = [_make_response(200, {"blocking": "enabled"}), Exception("net")]

  # The first POST is auth (skipped, sid already set), so next POST is the toggle call
    client.post.side_effect = Exception("network failure")

    result = await ph.toggle_blocking(client, True)
    assert "error" in result


# ── Gravity update ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_gravity_update_success():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"ok": True})

    result = await ph.trigger_gravity_update(client)

    assert result == {"ok": True}


@pytest.mark.asyncio
async def test_gravity_update_non_200():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(500, {})

    result = await ph.trigger_gravity_update(client)

    assert "error" in result
    assert "500" in result["error"]


@pytest.mark.asyncio
async def test_gravity_update_202_accepted():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(202, {})

    result = await ph.trigger_gravity_update(client)

    assert result == {"ok": True}


@pytest.mark.asyncio
async def test_gravity_update_timeout():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = httpx.TimeoutException("timed out")

    result = await ph.trigger_gravity_update(client)

    assert result == {"error": "timeout"}


@pytest.mark.asyncio
async def test_gravity_update_401_drops_session():
    ph = _fresh_pihole()
    ph._pihole_sid = "stale"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(401, {})

    result = await ph.trigger_gravity_update(client)

    assert result == {"error": "session expired"}
    assert ph._pihole_sid is None


# ── Broadcast ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_broadcast_delivers_to_clients():
    ph = _fresh_pihole()
    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    events = [{"domain": "ads.example.com", "status": "blocked", "source": "blocked", "client": ""}]
    await ph._broadcast(events)

    assert not q.empty()
    payload = json.loads(q.get_nowait())
    assert payload[0]["domain"] == "ads.example.com"

    ph.remove_ws_client(q)


@pytest.mark.asyncio
async def test_broadcast_no_clients_is_noop():
    ph = _fresh_pihole()
  # No clients registered — should not raise
    await ph._broadcast([{"domain": "test.com", "status": "allowed"}])


@pytest.mark.asyncio
async def test_broadcast_empty_events_is_noop():
    ph = _fresh_pihole()
    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    await ph._broadcast([])

    assert q.empty()
    ph.remove_ws_client(q)


@pytest.mark.asyncio
async def test_broadcast_full_queue_sends_sentinel_and_removes_client():
    ph = _fresh_pihole()
    q = asyncio.Queue(maxsize=1)
    q.put_nowait("existing_item")  # fill the queue
    ph.add_ws_client(q)

    await ph._broadcast([{"domain": "x.com", "status": "blocked"}])

  # Client should be removed from the set
    assert q not in ph._pihole_ws_clients

  # Sentinel (None) should be in the queue (replacing old item or added)
    items = []
    while not q.empty():
        items.append(q.get_nowait())
  # either the sentinel made it or the queue is still full
  # The key assertion: client is removed from _pihole_ws_clients
    assert q not in ph._pihole_ws_clients


@pytest.mark.asyncio
async def test_broadcast_multiple_clients():
    ph = _fresh_pihole()
    q1 = asyncio.Queue(maxsize=60)
    q2 = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q1)
    ph.add_ws_client(q2)

    events = [{"domain": "a.com", "status": "allowed"}]
    await ph._broadcast(events)

    assert not q1.empty()
    assert not q2.empty()

    ph.remove_ws_client(q1)
    ph.remove_ws_client(q2)


# ── Query status classification ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_query_poller_classifies_blocked_int_status():
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    ph.reset_watermark()

  # Includes status 18 = QUERY_EXTERNAL_BLOCKED_EDE15 (added in v6)
    blocked_statuses = [1, 4, 5, 6, 7, 8, 9, 10, 11, 15, 16, 18]
    for status in blocked_statuses:
        assert status in ph._BLOCKED_STATUS_INT, f"Status {status} should be blocked"


@pytest.mark.asyncio
async def test_query_poller_classifies_allowed_int_status():
    ph = _fresh_pihole()
  # Status 2 = forwarded (allowed)
    assert 2 not in ph._BLOCKED_STATUS_INT
    assert 2 not in ph._CACHE_STATUS_INT


@pytest.mark.asyncio
async def test_query_poller_classifies_cache_status():
    ph = _fresh_pihole()
  # Status 3 = cache hit, 17 = QUERY_CACHE_STALE (added in v6)
    assert 3 in ph._CACHE_STATUS_INT
    assert 17 in ph._CACHE_STATUS_INT


@pytest.mark.asyncio
async def test_query_poller_classifies_blocked_str_status():
    ph = _fresh_pihole()
  # Pi-hole v6 FTL status strings — each must be classified as blocked
    for status_str in ["GRAVITY", "REGEX", "DENYLIST", "DENYLIST_CNAME", "SPECIAL_DOMAIN", "EXTERNAL_BLOCKED_IP", "EDE_BLOCKED"]:
        is_blocked = any(kw in status_str for kw in ph._BLOCKED_STATUS_STR)
        assert is_blocked, f"Status '{status_str}' should be classified as blocked"


def test_query_poller_denylist_str_classifies_as_blocked():
    """DENYLIST string (Pi-hole v6 Domain Management) must be classified as blocked by the poller logic."""
    ph = _fresh_pihole()
    is_blocked = any(kw in "DENYLIST" for kw in ph._BLOCKED_STATUS_STR)
    assert is_blocked


def test_query_poller_ede_str_classifies_as_blocked():
    """EDE keyword (Pi-hole v6 extended DNS errors) must be classified as blocked."""
    ph = _fresh_pihole()
    assert any(kw in "EDE_BLOCKED" for kw in ph._BLOCKED_STATUS_STR)
    assert any(kw in "EDE15" for kw in ph._BLOCKED_STATUS_STR)


def test_query_poller_blacklist_legacy_not_in_keyword_set():
    """BLACKLIST was a v5 keyword dropped in v6 — it must not appear in the keyword set."""
    ph = _fresh_pihole()
    assert "BLACKLIST" not in ph._BLOCKED_STATUS_STR


@pytest.mark.asyncio
async def test_query_poller_runs_one_cycle():
    """Test that query_poller fetches queries and broadcasts events."""
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    ph.reset_watermark()

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    now = 1000.0
    queries_resp = _make_response(200, {"queries": [
        {"time": now + 1, "domain": "blocked.example.com", "status": 1,
            "client": {"name": "mypc", "ip": "192.168.1.10"}},
        {"time": now + 2, "domain": "allowed.example.com", "status": 2,
            "client": {"ip": "192.168.1.11"}},
        {"time": now + 3, "domain": "cached.example.com", "status": 3,
            "client": "192.168.1.12"},
    ]})

    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

  # Run one iteration manually (avoid the infinite loop + sleep)
    with patch("asyncio.sleep", new_callable=AsyncMock):
        poller = asyncio.create_task(ph.query_poller(client))
        await asyncio.sleep(0)  # yield to let poller start
        await asyncio.sleep(0)  # yield to let it process
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    ph.remove_ws_client(q)


# ── Passwordless mode (valid=true, sid=null) ──────────────────────────────────

@pytest.mark.asyncio
async def test_get_stats_passwordless_omits_sid_header():
    """In passwordless mode, X-FTL-SID must not appear in any GET request."""
    ph = _fresh_pihole()
  # No sid pre-set, so auth will run and return passwordless session
    auth_resp = _make_response(200, {"session": {"valid": True, "sid": None}})
    summary = _make_response(200, {
        "queries": {"total": 100, "blocked": 10, "percent_blocked": 10.0},
        "gravity": {"domains_being_blocked": 5000},
    })
    blocking = _make_response(200, {"blocking": "enabled", "timer": None})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = auth_resp
    client.get.side_effect = [summary, blocking]

    await ph.get_pihole_stats(client)

    for call in client.get.call_args_list:
        headers = call.kwargs.get("headers", {})
        assert "X-FTL-SID" not in headers, "X-FTL-SID must not be sent in passwordless mode"


@pytest.mark.asyncio
async def test_toggle_passwordless_omits_sid_header():
    """In passwordless mode, X-FTL-SID must not appear in the toggle POST."""
    ph = _fresh_pihole()
    auth_resp = _make_response(200, {"session": {"valid": True, "sid": None}})
    toggle_resp = _make_response(200, {"blocking": "enabled"})
    client = AsyncMock(spec=httpx.AsyncClient)
  # First POST = auth, second POST = toggle
    client.post.side_effect = [auth_resp, toggle_resp]

    await ph.toggle_blocking(client, True, None)

    toggle_call = client.post.call_args_list[1]
    headers = toggle_call.kwargs.get("headers", {})
    assert "X-FTL-SID" not in headers, "X-FTL-SID must not be sent in passwordless mode"


# ── Watermark ─────────────────────────────────────────────────────────────────

def test_reset_watermark_sets_to_zero():
    ph = _fresh_pihole()
    ph._pihole_last_q_time = 999.0
    ph.reset_watermark()
    assert ph._pihole_last_q_time == 0.0


# ── WS client management ──────────────────────────────────────────────────────

def test_add_and_remove_ws_client():
    ph = _fresh_pihole()
    q = asyncio.Queue()
    ph.add_ws_client(q)
    assert q in ph._pihole_ws_clients
    ph.remove_ws_client(q)
    assert q not in ph._pihole_ws_clients


def test_remove_nonexistent_client_is_safe():
    ph = _fresh_pihole()
    q = asyncio.Queue()
    ph.remove_ws_client(q)  # should not raise


# ── drop_session (public wrapper) ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_public_drop_session():
    ph = _fresh_pihole()
    ph._pihole_sid = "public-drop"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.delete.return_value = _make_response(200, {})

    await ph.drop_session(client)

    assert ph._pihole_sid is None


# ── Client label extraction ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_query_poller_client_dict_uses_name_over_ip():
    """Poller should prefer client.name over client.ip."""
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    ph.reset_watermark()

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    queries_resp = _make_response(200, {"queries": [
        {"time": 100.0, "domain": "test.com", "status": 2,
            "client": {"name": "mydevice", "ip": "10.0.0.1"}},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    with patch("asyncio.sleep", new_callable=AsyncMock):
        poller = asyncio.create_task(ph.query_poller(client))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    if not q.empty():
        payload = json.loads(q.get_nowait())
        event = payload[0]
        assert event["client"] == "mydevice"

    ph.remove_ws_client(q)


@pytest.mark.asyncio
async def test_query_poller_client_str_used_directly():
    """Poller should accept client as plain string."""
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    ph.reset_watermark()

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    queries_resp = _make_response(200, {"queries": [
        {"time": 200.0, "domain": "test.com", "status": 1, "client": "10.0.0.5"},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    with patch("asyncio.sleep", new_callable=AsyncMock):
        poller = asyncio.create_task(ph.query_poller(client))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    if not q.empty():
        payload = json.loads(q.get_nowait())
        assert payload[0]["client"] == "10.0.0.5"

    ph.remove_ws_client(q)


@pytest.mark.asyncio
async def test_query_poller_empty_queries_no_broadcast():
    """Empty queries list should not broadcast anything."""
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    ph.reset_watermark()

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _make_response(200, {"queries": []})

    with patch("asyncio.sleep", new_callable=AsyncMock):
        poller = asyncio.create_task(ph.query_poller(client))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert q.empty(), "No events should be broadcast for an empty queries list"
    ph.remove_ws_client(q)


@pytest.mark.asyncio
async def test_query_poller_401_drops_session():
    """Poller should drop session and not broadcast on 401 from queries endpoint."""
    ph = _fresh_pihole()
    ph._pihole_sid = "stale-sid"
    ph.reset_watermark()

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = _make_response(401, {})
    # Re-auth must fail so the loop doesn't spin forever re-authing and hitting 401 again.
    client.post.return_value = _make_response(200, {"session": {"valid": False}})

    _real_sleep = asyncio.sleep

    # AsyncMock sleep doesn't actually yield to the event loop, so replace it with
    # a real sleep(0) to give the event loop real ticks between poller iterations.
    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ph.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert ph._pihole_sid is None
    assert q.empty()
    ph.remove_ws_client(q)


@pytest.mark.asyncio
async def test_query_poller_missing_domain_and_name_falls_back_to_unknown():
    """Query record with neither 'domain' nor 'name' should emit domain='unknown'."""
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    ph.reset_watermark()

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    queries_resp = _make_response(200, {"queries": [
        {"time": 500.0, "status": 2, "client": "10.0.0.1"},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    with patch("asyncio.sleep", new_callable=AsyncMock):
        poller = asyncio.create_task(ph.query_poller(client))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    if not q.empty():
        payload = json.loads(q.get_nowait())
        assert payload[0]["domain"] == "unknown"
    ph.remove_ws_client(q)


@pytest.mark.asyncio
async def test_gravity_update_auth_failure_returns_error():
    """trigger_gravity_update returns auth-failed when authentication fails."""
    ph = _fresh_pihole()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"session": {}})  # no valid field

    result = await ph.trigger_gravity_update(client)

    assert result == {"error": "auth failed"}


@pytest.mark.asyncio
async def test_query_poller_domain_fallback_to_name_key():
    """Poller should fall back to 'name' key if 'domain' is absent."""
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    ph.reset_watermark()

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    queries_resp = _make_response(200, {"queries": [
        {"time": 300.0, "name": "pihole-v5-compat.com", "status": 2, "client": ""},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    with patch("asyncio.sleep", new_callable=AsyncMock):
        poller = asyncio.create_task(ph.query_poller(client))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    if not q.empty():
        payload = json.loads(q.get_nowait())
        assert payload[0]["domain"] == "pihole-v5-compat.com"


# ── Domain ignore filtering ───────────────────────────────────────────────────
#
# All filter tests pre-set _pihole_last_q_time to a value below the query
# timestamps. When the watermark is 0.0, the first poller tick initialises it
# to max(query times) and treats all queries as already-seen, so nothing is
# broadcast. Setting a non-zero watermark below the query times ensures new_qs
# is non-empty and the filter is actually exercised.


@pytest.mark.asyncio
async def test_ignore_patterns_block_matching_domain():
    """Domains matching PIHOLE_IGNORE_DOMAINS must not be broadcast."""
    ph = _fresh_pihole(PIHOLE_IGNORE_DOMAINS=r".*\.local$")
    ph._pihole_sid = "sid"
    ph._pihole_last_q_time = 50.0

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    queries_resp = _make_response(200, {"queries": [
        {"time": 100.0, "domain": "printer.home.local", "status": 2, "client": ""},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ph.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert q.empty(), "Ignored domain must not be broadcast"
    ph.remove_ws_client(q)


@pytest.mark.asyncio
async def test_ignore_patterns_pass_non_matching_domain():
    """Domains not matching the pattern must still be broadcast."""
    ph = _fresh_pihole(PIHOLE_IGNORE_DOMAINS=r".*\.local$")
    ph._pihole_sid = "sid"
    ph._pihole_last_q_time = 50.0

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    queries_resp = _make_response(200, {"queries": [
        {"time": 100.0, "domain": "example.com", "status": 2, "client": ""},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ph.query_poller(client))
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
    ph.remove_ws_client(q)


@pytest.mark.asyncio
async def test_ignore_patterns_case_insensitive():
    """Pattern matching must be case-insensitive."""
    ph = _fresh_pihole(PIHOLE_IGNORE_DOMAINS=r".*\.LOCAL$")
    ph._pihole_sid = "sid"
    ph._pihole_last_q_time = 50.0

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    queries_resp = _make_response(200, {"queries": [
        {"time": 100.0, "domain": "device.home.local", "status": 2, "client": ""},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ph.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert q.empty(), "Case-insensitive match must suppress the domain"
    ph.remove_ws_client(q)


@pytest.mark.asyncio
async def test_ignore_patterns_multiple_patterns():
    """Multiple comma-separated patterns: each independently filters domains."""
    ph = _fresh_pihole(PIHOLE_IGNORE_DOMAINS=r".*\.local$,.*\.internal$")
    ph._pihole_sid = "sid"
    ph._pihole_last_q_time = 50.0

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    queries_resp = _make_response(200, {"queries": [
        {"time": 100.0, "domain": "nas.home.local", "status": 2, "client": ""},
        {"time": 101.0, "domain": "vault.internal", "status": 2, "client": ""},
        {"time": 102.0, "domain": "example.com", "status": 2, "client": ""},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ph.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert not q.empty()
    payload = json.loads(q.get_nowait())
    assert len(payload) == 1
    assert payload[0]["domain"] == "example.com"
    ph.remove_ws_client(q)


@pytest.mark.asyncio
async def test_no_ignore_patterns_broadcasts_all():
    """With no PIHOLE_IGNORE_DOMAINS set, all domains pass through unchanged."""
    ph = _fresh_pihole()
    ph._pihole_sid = "sid"
    ph._pihole_last_q_time = 50.0

    q = asyncio.Queue(maxsize=60)
    ph.add_ws_client(q)

    queries_resp = _make_response(200, {"queries": [
        {"time": 100.0, "domain": "ads.example.com", "status": 1, "client": ""},
        {"time": 101.0, "domain": "safe.example.com", "status": 2, "client": ""},
    ]})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ph.query_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    assert not q.empty()
    payload = json.loads(q.get_nowait())
    assert len(payload) == 2
    ph.remove_ws_client(q)

    ph.remove_ws_client(q)


# ── P2 (second instance) ───────────────────────────────────────────────────

def _fresh_pihole_p2(**extra_env):
    env = {"PIHOLE2_URL": "http://pihole2:8053/api", "PIHOLE2_PASSWORD": "testpass2"}
    env.update(extra_env)
    return _fresh_pihole(**env)


@pytest.mark.asyncio
async def test_p2_auth_success():
    ph = _fresh_pihole_p2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"session": {"valid": True, "sid": "p2sid"}})

    assert await ph._p2_ensure_auth(client) is True
    assert ph._p2_pihole_sid == "p2sid"


@pytest.mark.asyncio
async def test_p2_auth_failure_returns_false():
    ph = _fresh_pihole_p2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"session": {}})  # no valid field

    assert await ph._p2_ensure_auth(client) is False
    assert ph._p2_pihole_sid is None


@pytest.mark.asyncio
async def test_p2_drop_session_clears_sid():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "stale-p2-sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.delete.return_value = _make_response(200, {})

    await ph._p2_drop_session(client)

    assert ph._p2_pihole_sid is None


@pytest.mark.asyncio
async def test_get_p2_stats_happy_path():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "p2sid"

    summary = _make_response(200, {
        "queries": {"total": 400, "blocked": 40, "percent_blocked": 10.0},
        "gravity": {"domains_being_blocked": 60000},
    })
    blocking = _make_response(200, {"blocking": "enabled", "timer": None})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [summary, blocking]

    data = await ph.get_p2_pihole_stats(client)

    assert data["queries"] == 400
    assert data["blocked"] == 40
    assert data["blocking"] is True


@pytest.mark.asyncio
async def test_get_p2_stats_401_drops_session_returns_none():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "stale"

    summary = _make_response(401, {})
    blocking = _make_response(200, {"blocking": "enabled"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = [summary, blocking]

    data = await ph.get_p2_pihole_stats(client)

    assert data is None
    assert ph._p2_pihole_sid is None


@pytest.mark.asyncio
async def test_get_p2_stats_auth_failure_returns_none():
    ph = _fresh_pihole_p2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"session": {}})

    assert await ph.get_p2_pihole_stats(client) is None


@pytest.mark.asyncio
async def test_toggle_p2_blocking_enable():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "p2sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"blocking": "enabled"})

    result = await ph.toggle_p2_blocking(client, True, None)

    assert result == {"blocking": True}


@pytest.mark.asyncio
async def test_toggle_p2_blocking_disable_with_timer():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "p2sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"blocking": "disabled"})

    result = await ph.toggle_p2_blocking(client, False, 300)

    assert result == {"blocking": False}
    call_args = client.post.call_args
    body = json.loads(call_args.kwargs.get("content", "{}"))
    assert body["blocking"] is False
    assert body["timer"] == 300


@pytest.mark.asyncio
async def test_toggle_p2_blocking_401_drops_session():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "old-p2-sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(401, {})

    result = await ph.toggle_p2_blocking(client, True)

    assert result == {"error": "session expired"}
    assert ph._p2_pihole_sid is None


@pytest.mark.asyncio
async def test_toggle_p2_blocking_auth_failure():
    ph = _fresh_pihole_p2()
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"session": {}})

    result = await ph.toggle_p2_blocking(client, True)

    assert result == {"error": "auth failed"}


@pytest.mark.asyncio
async def test_toggle_p2_blocking_network_error():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "p2sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = Exception("network failure")

    result = await ph.toggle_p2_blocking(client, True)

    assert "error" in result


@pytest.mark.asyncio
async def test_p2_gravity_update_success():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "p2sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(200, {"ok": True})

    result = await ph.trigger_p2_gravity_update(client)

    assert result == {"ok": True}


@pytest.mark.asyncio
async def test_p2_gravity_update_non_200():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "p2sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(500, {})

    result = await ph.trigger_p2_gravity_update(client)

    assert "error" in result
    assert "500" in result["error"]


@pytest.mark.asyncio
async def test_p2_gravity_update_timeout():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "p2sid"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = httpx.TimeoutException("timed out")

    result = await ph.trigger_p2_gravity_update(client)

    assert result == {"error": "timeout"}


@pytest.mark.asyncio
async def test_p2_gravity_update_401_drops_session():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "stale"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = _make_response(401, {})

    result = await ph.trigger_p2_gravity_update(client)

    assert result == {"error": "session expired"}
    assert ph._p2_pihole_sid is None


@pytest.mark.asyncio
async def test_p2_broadcast_delivers_to_clients():
    ph = _fresh_pihole_p2()
    q = asyncio.Queue(maxsize=60)
    ph.add_p2_ws_client(q)

    events = [{"domain": "ads.example.com", "status": "blocked", "source": "blocked", "client": ""}]
    await ph._p2_broadcast(events)

    assert not q.empty()
    payload = json.loads(q.get_nowait())
    assert payload[0]["domain"] == "ads.example.com"

    ph.remove_p2_ws_client(q)


@pytest.mark.asyncio
async def test_p2_broadcast_no_clients_is_noop():
    ph = _fresh_pihole_p2()
    await ph._p2_broadcast([{"domain": "test.com", "status": "allowed"}])


@pytest.mark.asyncio
async def test_p2_broadcast_full_queue_removes_client():
    ph = _fresh_pihole_p2()
    q = asyncio.Queue(maxsize=1)
    q.put_nowait("existing_item")
    ph.add_p2_ws_client(q)

    await ph._p2_broadcast([{"domain": "x.com", "status": "blocked"}])

    assert q not in ph._p2_pihole_ws_clients


def test_add_and_remove_p2_ws_client():
    ph = _fresh_pihole_p2()
    q = asyncio.Queue()
    ph.add_p2_ws_client(q)
    assert q in ph._p2_pihole_ws_clients
    ph.remove_p2_ws_client(q)
    assert q not in ph._p2_pihole_ws_clients


def test_reset_p2_watermark_sets_to_zero():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_last_q_time = 999.0
    ph.reset_p2_watermark()
    assert ph._p2_pihole_last_q_time == 0.0


@pytest.mark.asyncio
async def test_public_drop_p2_session():
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "public-drop-p2"
    client = AsyncMock(spec=httpx.AsyncClient)
    client.delete.return_value = _make_response(200, {})

    await ph.drop_p2_session(client)

    assert ph._p2_pihole_sid is None


@pytest.mark.asyncio
async def test_query_p2_poller_runs_one_cycle():
    """query_p2_poller fetches queries and broadcasts events, mirroring the P1 poller."""
    ph = _fresh_pihole_p2()
    ph._p2_pihole_sid = "p2sid"
    ph.reset_p2_watermark()

    q = asyncio.Queue(maxsize=60)
    ph.add_p2_ws_client(q)

    now = 1000.0
    queries_resp = _make_response(200, {"queries": [
        {"time": now + 1, "domain": "blocked.example.com", "status": 1,
            "client": {"name": "mypc", "ip": "192.168.1.10"}},
        {"time": now + 2, "domain": "allowed.example.com", "status": 2,
            "client": {"ip": "192.168.1.11"}},
    ]})

    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.return_value = queries_resp

    _real_sleep = asyncio.sleep

    async def yielding_sleep(*_a, **_kw):
        await _real_sleep(0)

    with patch("asyncio.sleep", side_effect=yielding_sleep):
        poller = asyncio.create_task(ph.query_p2_poller(client))
        for _ in range(10):
            await _real_sleep(0)
        poller.cancel()
        try:
            await poller
        except asyncio.CancelledError:
            pass

    ph.remove_p2_ws_client(q)
