"""TelltaleDNS provider: requests, stats, blocking, list refresh, the live stream,
the poller, the second-instance check, and the scan. Replies are shaped like a real
TelltaleDNS 0.11.0 (captured 2026-12-13)."""

import asyncio
import json
import logging
import os
import sys
from unittest.mock import patch

import httpx
import pytest
from hypothesis import given, strategies as st

BASE = "http://tt.test"
TOKEN = "tt_1_secretsecret"


def _fresh(**env):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    base = {"BLOCKER_TYPE": "telltale", "BLOCKER_URL": BASE, "BLOCKER_TOKEN": TOKEN,
            "BLOCKER2_TYPE": "telltale", "BLOCKER2_URL": "http://tt2.test", "BLOCKER2_TOKEN": "tt_2_other",
            "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    base.update(env)
    with patch.dict(os.environ, base, clear=True):
        import core.telltale as tt
        return tt


@pytest.fixture
def tt():
    return _fresh()


def _row(name="example.com", status="forwarded", client="192.168.1.20", **extra):
    row = {"time": "2026-12-14T05:52:34.753Z", "tsUnixMicros": 1797227554753118, "client": client,
           "group": "default", "name": name, "qtype": "A", "status": status, "rcode": "NOERROR",
           "proto": "udp", "totalMs": 4.4, "upstreamMs": 4.3, "responseBytes": 117, "answers": 1}
    row.update(extra)
    return row


def _sse(*rows, event="query") -> bytes:
    out = [b": connected\n\n"]
    for r in rows:
        out.append(f"event: {event}\nid: 1\ndata: {json.dumps(r)}\n\n".encode())
    return b"".join(out)


class Fake:
    """A TelltaleDNS that records what it was asked. Override any reply by path."""

    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.summary = {"fromUnixSeconds": 1, "toUnixSeconds": 2, "queries": 200, "blocked": 30,
                        "blockedPercent": 15.0, "cached": 50, "refreshed": 0, "cacheHitPercent": 25.0,
                        "forwarded": 100, "nxdomain": 3, "servfail": 0, "activeClients": 4, "latency": []}
        self.pauses: list = []
        self.lists = [{"name": "hagezi-pro", "kind": "block", "enabled": True, "entries": 233904},
                      {"name": "extra", "kind": "block", "enabled": True, "entries": 1000},
                      {"name": "off", "kind": "block", "enabled": False, "entries": 999},
                      {"name": "mine", "kind": "allow", "enabled": True, "entries": 7}]
        self.rows: list = [_row()]
        self.stream: list[bytes] = [_sse(_row())]
        self.override: dict = {}

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        path = req.url.path.removeprefix("/api/v1/")
        if path in self.override:
            r = self.override[path]
            return r(req) if callable(r) else r
        if path == "stats/summary":
            return httpx.Response(200, json=self.summary)
        if path == "blocking":
            return httpx.Response(200, json={"items": [{"node": None, "pauses": self.pauses, "error": None}]})
        if path == "blocking/pause":
            mins = json.loads(req.content)["minutes"]
            self.pauses = [{"group": None, "until": "x", "secondsLeft": mins * 60}]
            return httpx.Response(200, json={"items": [{"node": None, "pauses": self.pauses, "error": None}]})
        if path == "blocking/resume":
            self.pauses = []
            return httpx.Response(200, json={"items": [{"node": None, "pauses": [], "error": None}]})
        if path == "lists":
            return httpx.Response(200, json={"items": self.lists})
        if path.startswith("lists/") and path.endswith("/refresh"):
            return httpx.Response(200, json={"list": path.split("/")[1], "ok": True, "outcome": "unchanged"})
        if path == "queries":
            return httpx.Response(200, json={"items": self.rows, "scanned": len(self.rows)})
        if path == "queries/stream":
            chunks = list(self.stream)

            async def body():
                for c in chunks:
                    yield c
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())
        return httpx.Response(404, json={"code": "not_found"})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def run(coro):
    return asyncio.run(coro)


async def _with(fake, fn):
    async with fake.client() as c:
        return await fn(c)


# ── Requests ────────────────────────────────────────────────────────────────

def test_every_call_sends_the_token_as_a_header_never_in_the_url(tt):
    f = Fake()
    run(_with(f, lambda c: tt.get_stats(c)))
    assert f.calls
    for req in f.calls:
        assert req.headers["authorization"] == f"Bearer {TOKEN}"
        assert TOKEN not in str(req.url)
        assert str(req.url).startswith(f"{BASE}/api/v1/")


def test_instances_use_their_own_url_and_token(tt):
    f = Fake()
    run(_with(f, lambda c: tt.get_p2_stats(c)))
    assert all(r.url.host == "tt2.test" and r.headers["authorization"] == "Bearer tt_2_other" for r in f.calls)


def test_no_token_or_url_makes_no_request(caplog):
    tt = _fresh(BLOCKER_TOKEN="")
    f = Fake()
    with caplog.at_level(logging.WARNING):
        assert run(_with(f, lambda c: tt.get_stats(c))) is None
    assert not f.calls
    assert "BLOCKER_TOKEN" in caplog.text and "API token" in caplog.text
    inst = tt._Instance("TelltaleDNS", "BLOCKER", "", TOKEN)
    assert run(_with(f, lambda c: tt._call(c, inst, "GET", "lists"))) is None
    assert inst.last_error == "url_missing" and not f.calls


@pytest.mark.parametrize("status,code,words", [
    (401, "unauthorized", "token rejected"),
    (403, "forbidden", "can only read"),
    (500, "500", "API answered 500"),
])
def test_http_errors_are_named(tt, caplog, status, code, words):
    f = Fake()
    f.override["lists"] = httpx.Response(status, json={"detail": "nope"})
    with caplog.at_level(logging.WARNING):
        assert run(_with(f, lambda c: tt._call(c, tt._p1, "GET", "lists"))) is None
    assert tt._p1.last_error.startswith(code)
    assert words in caplog.text


@pytest.mark.parametrize("reply", [
    httpx.Response(200, text="<html>proxy page</html>"),
    httpx.Response(200, json=["not", "an", "object"]),
    httpx.Response(200, json=None),
])
def test_replies_that_are_not_json_objects_fail_cleanly(tt, reply):
    f = Fake()
    f.override["lists"] = reply
    assert run(_with(f, lambda c: tt._call(c, tt._p1, "GET", "lists"))) is None


def test_unreachable_names_the_url_setting(tt, caplog):
    def boom(req):
        raise httpx.ConnectError("refused")
    f = Fake()
    f.override["lists"] = boom
    with caplog.at_level(logging.WARNING):
        assert run(_with(f, lambda c: tt._call(c, tt._p1, "GET", "lists"))) is None
    assert "could not reach" in caplog.text and "BLOCKER_URL" in caplog.text


def test_a_good_call_reports_the_connection_back(tt, caplog):
    f = Fake()
    f.override["lists"] = httpx.Response(401)
    with caplog.at_level(logging.WARNING):
        run(_with(f, lambda c: tt._call(c, tt._p1, "GET", "lists")))
        del f.override["lists"]
        run(_with(f, lambda c: tt._call(c, tt._p1, "GET", "lists")))
    assert "connection OK again" in caplog.text
    assert tt._p1.last_error is None


def test_a_read_only_token_is_not_reported_fixed_by_a_good_read(tt, caplog):
    f = Fake()
    f.override["blocking/pause"] = httpx.Response(403, json={"code": "forbidden"})
    with caplog.at_level(logging.WARNING):
        assert run(_with(f, lambda c: tt.toggle_blocking(c, False, 60))) == {"error": "api request failed"}
        assert run(_with(f, lambda c: tt.get_stats(c))) is not None
    assert "can only read" in caplog.text
    assert "connection OK again" not in caplog.text


# ── Stats ───────────────────────────────────────────────────────────────────

def test_stats_fields(tt):
    f = Fake()
    stats = run(_with(f, lambda c: tt.get_stats(c)))
    assert stats == {"queries": 200, "blocked": 30, "percent": 15.0,
                     "gravity": 233904 + 1000, "blocking": True, "block_timer": None}
    summary = next(r for r in f.calls if r.url.path.endswith("stats/summary"))
    assert summary.url.params["from"] == "-24h"


def test_stats_while_paused(tt):
    f = Fake()
    f.pauses = [{"group": None, "until": "x", "secondsLeft": 290}]
    stats = run(_with(f, lambda c: tt.get_stats(c)))
    assert stats["blocking"] is False and stats["block_timer"] == 290


def test_a_pause_for_one_group_is_not_blocking_off(tt):
    f = Fake()
    f.pauses = [{"group": "kids", "until": "x", "secondsLeft": 600}]
    assert run(_with(f, lambda c: tt.get_stats(c)))["blocking"] is True


def test_cluster_pauses_take_the_longest(tt):
    f = Fake()
    f.override["blocking"] = httpx.Response(200, json={"items": [
        {"node": "a", "pauses": [{"group": None, "secondsLeft": 100}]},
        {"node": "b", "pauses": [{"group": None, "secondsLeft": 300}]}]})
    assert run(_with(f, lambda c: tt.get_stats(c)))["block_timer"] == 300


def test_blocking_unknown_when_its_call_fails(tt):
    f = Fake()
    f.override["blocking"] = httpx.Response(500)
    stats = run(_with(f, lambda c: tt.get_stats(c)))
    assert stats["blocking"] is None and stats["queries"] == 200


def test_no_stats_when_the_summary_fails(tt):
    f = Fake()
    f.override["stats/summary"] = httpx.Response(503)
    assert run(_with(f, lambda c: tt.get_stats(c))) is None


def test_zero_queries_is_zero_percent(tt):
    f = Fake()
    f.summary.update(queries=0, blocked=0)
    assert run(_with(f, lambda c: tt.get_stats(c)))["percent"] == 0.0


@pytest.mark.parametrize("bad", [-5, True, "12", None, 1.5, [], {}])
def test_odd_counts_read_as_zero(tt, bad):
    f = Fake()
    f.summary.update(queries=bad, blocked=bad)
    f.lists = [{"name": "x", "enabled": True, "entries": bad}]
    stats = run(_with(f, lambda c: tt.get_stats(c)))
    assert stats["queries"] == 0 and stats["blocked"] == 0 and stats["gravity"] == 0


def test_a_failing_server_gets_one_stats_request_not_three(tt):
    f = Fake()
    f.override["stats/summary"] = httpx.Response(500)
    assert run(_with(f, lambda c: tt.get_stats(c))) is None
    assert [r.url.path for r in f.calls] == ["/api/v1/stats/summary"]


def test_failed_list_sizes_wait_before_the_next_try(tt):
    f = Fake()
    f.override["lists"] = httpx.Response(500)

    async def twice(c):
        await tt.get_stats(c)
        await tt.get_stats(c)
    run(_with(f, twice))
    assert sum(r.url.path.endswith("/lists") for r in f.calls) == 1
    tt._p1.gravity_at -= tt._GRAVITY_RETRY + 1
    run(_with(f, lambda c: tt.get_stats(c)))
    assert sum(r.url.path.endswith("/lists") for r in f.calls) == 2


def test_list_sizes_are_cached_for_a_minute(tt):
    f = Fake()

    async def twice(c):
        await tt.get_stats(c)
        await tt.get_stats(c)
    run(_with(f, twice))
    assert sum(r.url.path.endswith("/lists") for r in f.calls) == 1
    tt._p1.gravity_at -= tt._GRAVITY_TTL + 1
    run(_with(f, lambda c: tt.get_stats(c)))
    assert sum(r.url.path.endswith("/lists") for r in f.calls) == 2


# ── Blocking ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("timer,minutes", [
    (60, 1), (1, 1), (61, 2), (300, 5), (1800, 30), (3600, 60), (86400, 1440),
    (10**9, 1440), (None, 1440), (0, 1440), (-5, 1440),
])
def test_pause_minutes(tt, timer, minutes):
    f = Fake()
    out = run(_with(f, lambda c: tt.toggle_blocking(c, False, timer)))
    pause = next(r for r in f.calls if r.url.path.endswith("blocking/pause"))
    assert pause.method == "POST" and json.loads(pause.content) == {"minutes": minutes}
    assert out == {"blocking": False, "block_timer": minutes * 60}


def test_resume(tt):
    f = Fake()
    f.pauses = [{"group": None, "secondsLeft": 60}]
    assert run(_with(f, lambda c: tt.toggle_blocking(c, True))) == {"blocking": True}
    req = f.calls[-1]
    assert req.method == "POST" and req.url.path.endswith("blocking/resume") and json.loads(req.content) == {}


@pytest.mark.parametrize("path,enable", [("blocking/pause", False), ("blocking/resume", True)])
def test_blocking_failures(tt, path, enable):
    f = Fake()
    f.override[path] = httpx.Response(500)
    assert run(_with(f, lambda c: tt.toggle_blocking(c, enable, 60))) == {"error": "api request failed"}


def test_pause_reply_without_a_pause_still_reports_the_asked_time(tt):
    f = Fake()
    f.override["blocking/pause"] = httpx.Response(200, json={"items": []})
    assert run(_with(f, lambda c: tt.toggle_blocking(c, False, 300))) == {"blocking": False, "block_timer": 300}


# ── List refresh ────────────────────────────────────────────────────────────

def test_refresh_every_enabled_list(tt):
    f = Fake()
    assert run(_with(f, lambda c: tt.trigger_filter_update(c))) == {"ok": True}
    refreshed = sorted(r.url.path for r in f.calls if r.url.path.endswith("/refresh"))
    assert refreshed == ["/api/v1/lists/extra/refresh", "/api/v1/lists/hagezi-pro/refresh",
                         "/api/v1/lists/mine/refresh"]
    assert all(r.method == "POST" for r in f.calls if r.url.path.endswith("/refresh"))


def test_refresh_escapes_list_names(tt):
    f = Fake()
    f.lists = [{"name": "a/b c?d", "enabled": True}]
    run(_with(f, lambda c: tt.trigger_filter_update(c)))
    req = next(r for r in f.calls if r.method == "POST")
    assert req.url.raw_path == b"/api/v1/lists/a%2Fb%20c%3Fd/refresh"


def test_refresh_failures(tt):
    f = Fake()
    f.override["lists/extra/refresh"] = httpx.Response(200, json={"ok": False})
    assert run(_with(f, lambda c: tt.trigger_filter_update(c))) == {"error": "api request failed"}
    f2 = Fake()
    f2.override["lists"] = httpx.Response(500)
    assert run(_with(f2, lambda c: tt.trigger_filter_update(c))) == {"error": "api request failed"}


def test_refresh_is_capped_and_resets_the_list_size_cache(tt):
    f = Fake()
    f.lists = [{"name": f"l{i}", "enabled": True} for i in range(100)]
    tt._p1.gravity_at = 1e18
    run(_with(f, lambda c: tt.trigger_filter_update(c)))
    assert sum(r.method == "POST" for r in f.calls) == 32
    assert tt._p1.gravity_at == float("-inf")


def test_refresh_skips_odd_list_entries(tt):
    f = Fake()
    f.lists = [{"name": 5}, {"enabled": True}, "junk", {"name": "ok"}]
    assert run(_with(f, lambda c: tt.trigger_filter_update(c))) == {"ok": True}
    assert [r.url.path for r in f.calls if r.method == "POST"] == ["/api/v1/lists/ok/refresh"]


# ── Rows -> events ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("status,source", [
    ("blocked", "blocked"), ("cached", "cache"), ("stale", "cache"), ("refreshed", "cache"),
    ("forwarded", "upstream"), ("local", "upstream"), ("special", "upstream"),
    ("refused", "upstream"), ("servfail", "upstream"), ("rate_limited", "upstream"),
    ("malformed", "upstream"), ("something_new", "upstream"),
])
def test_status_to_source(tt, status, source):
    ev = tt._row_to_event(_row(status=status))
    assert ev["source"] == source
    assert ev["status"] == ("blocked" if source == "blocked" else "allowed")


@pytest.mark.parametrize("status", ["dropped", "drilled"])
def test_unanswered_queries_are_not_ships(tt, status):
    assert tt._row_to_event(_row(status=status)) is None


def test_event_fields(tt):
    assert tt._row_to_event(_row(name="ads.example.", status="blocked", clientName="living-room-tv")) == {
        "domain": "ads.example", "status": "blocked", "source": "blocked", "client": "living-room-tv"}
    assert tt._row_to_event(_row(clientName=None))["client"] == "192.168.1.20"
    assert tt._row_to_event(_row(name=""))["domain"] == "unknown"
    assert tt._row_to_event(_row(name=None))["domain"] == "unknown"
    assert tt._row_to_event(_row(client=None, clientName=None))["client"] == ""
    assert tt._row_to_event(_row(status=None)) is None


def test_hide_client_and_hide_domain():
    # Events carry the real name and client; the shared send hides them per browser, so a
    # browser unlocked with ADMIN_KEY sees TelltaleDNS names like every other provider's.
    tt = _fresh(HIDE_CLIENT="true", HIDE_DOMAIN="true")
    fanout = sys.modules["core.fanout"]
    ev = tt._row_to_event(_row(name="secret.example", clientName="dads-laptop"))
    assert ev["domain"] == "secret.example" and ev["client"] == "dads-laptop"
    locked, admin = asyncio.Queue(maxsize=5), asyncio.Queue(maxsize=5)
    fanout.ADMIN_QUEUES.add(admin)
    tt.send({locked, admin}, [ev])
    seen = json.loads(locked.get_nowait())[0]
    assert seen["client"] == "" and "secret" not in seen["domain"]
    assert json.loads(admin.get_nowait()) == [ev]


def test_ignore_lists_match_the_address_or_the_name():
    tt = _fresh(BLOCKER_IGNORE_CLIENTS=r"^192\.168\.1\.5$,printer", BLOCKER_IGNORE_DOMAINS=r"\.lan$")
    assert tt._row_to_event(_row(client="192.168.1.5")) is None
    assert tt._row_to_event(_row(client="10.0.0.9", clientName="office-printer")) is None
    assert tt._row_to_event(_row(name="nas.lan")) is None
    assert tt._row_to_event(_row(client="192.168.1.50")) is not None


def test_ignore_lists_are_per_side():
    tt = _fresh(BLOCKER2_IGNORE_DOMAINS="example")
    assert tt._row_to_event(_row(), tt._p1) is not None
    assert tt._row_to_event(_row(), tt._p2) is None


@given(st.recursive(st.none() | st.booleans() | st.integers() | st.floats() | st.text(),
                    lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=8), c, max_size=4),
                    max_leaves=12))
def test_any_json_row_never_raises(row):
    tt = sys.modules.get("core.telltale") or _fresh()
    if isinstance(row, dict):
        ev = tt._row_to_event(row)
        assert ev is None or set(ev) == {"domain", "status", "source", "client"}
    tt._take(tt._p1, "query", json.dumps(row))
    tt._p1.pending.clear()


# ── The live stream ─────────────────────────────────────────────────────────

def _watch(tt, inst):
    q = asyncio.Queue(maxsize=50)
    inst.ws_clients.add(q)
    return q


def test_stream_reads_query_events(tt):
    f = Fake()
    f.stream = [_sse(_row(name="a.example"), _row(name="b.example", status="blocked"))]
    _watch(tt, tt._p1)
    assert run(_with(f, lambda c: tt._stream(c, tt._p1))) is True
    assert [e["domain"] for e in tt._p1.pending] == ["a.example", "b.example"]
    req = f.calls[0]
    assert req.headers["accept"] == "text/event-stream" and req.url.params["rate"] == str(tt._STREAM_RATE)


def test_stream_survives_split_chunks_and_crlf(tt):
    f = Fake()
    raw = _sse(_row(name="split.example")).replace(b"\n", b"\r\n")
    f.stream = [raw[i:i + 7] for i in range(0, len(raw), 7)]
    _watch(tt, tt._p1)
    run(_with(f, lambda c: tt._stream(c, tt._p1)))
    assert [e["domain"] for e in tt._p1.pending] == ["split.example"]


def test_stream_skips_other_events_comments_and_junk(tt):
    f = Fake()
    f.stream = [b": keepalive\n\n",
                b"event: dropped\ndata: {\"dropped\": 4, \"reason\": \"rate\"}\n\n",
                b"event: query\ndata: not json\n\n",
                b"event: query\ndata: [1, 2]\n\n",
                b"data: " + json.dumps(_row(name="no-event-name.example")).encode() + b"\n\n",
                _sse(_row(name="good.example"))]
    _watch(tt, tt._p1)
    run(_with(f, lambda c: tt._stream(c, tt._p1)))
    assert [e["domain"] for e in tt._p1.pending] == ["good.example"]


def test_stream_joins_multi_line_data(tt):
    f = Fake()
    body = json.dumps(_row(name="multi.example"), indent=1).splitlines()
    f.stream = [b"event: query\n" + b"".join(b"data: " + l.encode() + b"\n" for l in body) + b"\n"]
    _watch(tt, tt._p1)
    run(_with(f, lambda c: tt._stream(c, tt._p1)))
    assert [e["domain"] for e in tt._p1.pending] == ["multi.example"]


def test_stream_drops_oversized_events_and_keeps_going(tt):
    f = Fake()
    huge = _row(name="huge.example", pad="x" * (tt._MAX_EVENT_BYTES + 10))
    f.stream = [_sse(huge), _sse(_row(name="after.example"))]
    _watch(tt, tt._p1)
    run(_with(f, lambda c: tt._stream(c, tt._p1)))
    assert [e["domain"] for e in tt._p1.pending] == ["after.example"]


def test_stream_pending_is_bounded(tt):
    f = Fake()
    f.stream = [_sse(*[_row(name=f"n{i}.example") for i in range(tt._MAX_PENDING + 50)])]
    _watch(tt, tt._p1)
    run(_with(f, lambda c: tt._stream(c, tt._p1)))
    assert len(tt._p1.pending) == tt._MAX_PENDING
    assert tt._p1.pending[-1]["domain"] == f"n{tt._MAX_PENDING + 49}.example"


def test_stream_stops_when_nobody_watches(tt):
    f = Fake()
    f.stream = [_sse(*[_row(name=f"n{i}.example") for i in range(5)])]
    assert run(_with(f, lambda c: tt._stream(c, tt._p1))) is True
    assert tt._p1.pending == []


@pytest.mark.parametrize("status,code", [(401, "unauthorized"), (403, "forbidden"), (502, "502")])
def test_stream_refused(tt, status, code):
    f = Fake()
    f.override["queries/stream"] = httpx.Response(status)
    _watch(tt, tt._p1)
    assert run(_with(f, lambda c: tt._stream(c, tt._p1))) is False
    assert tt._p1.last_error == code


def test_stream_connection_errors(tt, caplog):
    def boom(req):
        raise httpx.ReadTimeout("gone quiet")
    f = Fake()
    f.override["queries/stream"] = boom
    _watch(tt, tt._p1)
    with caplog.at_level(logging.WARNING):
        assert run(_with(f, lambda c: tt._stream(c, tt._p1))) is False
    assert "could not reach" in caplog.text and BASE in caplog.text


def test_stream_without_settings():
    tt = _fresh(BLOCKER_TOKEN="")
    f = Fake()
    _watch(tt, tt._p1)
    assert run(_with(f, lambda c: tt._stream(c, tt._p1))) is False
    assert not f.calls


def test_stream_has_a_read_timeout_longer_than_the_keepalive(tt):
    assert tt._STREAM_TIMEOUT.read > 15


# ── Poller and broadcast ────────────────────────────────────────────────────

def test_broadcast_drops_a_stuck_browser(tt):
    stuck = asyncio.Queue(maxsize=1)
    stuck.put_nowait("old")
    ok = asyncio.Queue(maxsize=5)
    tt._p1.ws_clients |= {stuck, ok}
    tt.send(tt._p1.ws_clients, [{"domain": "a"}])
    assert json.loads(ok.get_nowait()) == [{"domain": "a"}]
    assert stuck.get_nowait() is None and stuck not in tt._p1.ws_clients


def test_poller_streams_and_batches_the_newest(tt, monkeypatch):
    monkeypatch.setattr(tt, "_FLUSH_S", 0.01)
    f = Fake()
    f.stream = [_sse(*[_row(name=f"n{i}.example") for i in range(30)])]

    async def go(c):
        q = asyncio.Queue(maxsize=100)
        tt.add_ws_client(q)
        task = asyncio.create_task(tt.query_poller(c))
        try:
            batch = json.loads(await asyncio.wait_for(q.get(), 2))
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return batch
    batch = run(_with(f, go))
    assert len(batch) == tt._BURST
    assert batch[-1]["domain"] == "n29.example" and batch[0]["domain"] == "n10.example"


def test_flush_sends_the_newest_twenty_and_empties_pending(tt, monkeypatch):
    monkeypatch.setattr(tt, "_FLUSH_S", 0.01)
    q = asyncio.Queue(maxsize=5)
    tt._p1.ws_clients.add(q)
    tt._p1.pending.extend({"domain": f"n{i}"} for i in range(30))

    async def go():
        task = asyncio.create_task(tt._flush_loop(tt._p1))
        batch = json.loads(await asyncio.wait_for(q.get(), 1))
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return batch
    batch = run(go())
    assert [e["domain"] for e in batch] == [f"n{i}" for i in range(10, 30)]
    assert tt._p1.pending == []


def test_poller_backs_off_and_recovers(tt, monkeypatch):
    monkeypatch.setattr(tt, "_FLUSH_S", 0.01)
    monkeypatch.setattr(tt, "_RETRY_FIRST", 0.01)
    monkeypatch.setattr(tt, "_RETRY_MAX", 0.04)
    monkeypatch.setattr(tt, "_HEALTHY_STREAM_S", 0.0)
    f = Fake()
    results = iter([False, False, False, True])
    delays = []

    async def fake_stream(c, inst):
        delays.append(inst.retry_delay)
        try:
            return next(results)
        except StopIteration:
            await asyncio.sleep(1)
            return True

    async def go(c):
        tt._p1.retry_delay = tt._RETRY_FIRST
        tt._p1.ws_clients.add(asyncio.Queue())
        monkeypatch.setattr(tt, "_stream", fake_stream)
        task = asyncio.create_task(tt.query_poller(c))
        await asyncio.sleep(0.3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run(_with(f, go))
    assert delays[:5] == [0.01, 0.02, 0.04, 0.04, 0.01]


def test_a_stream_that_ends_at_once_backs_off(tt, monkeypatch):
    monkeypatch.setattr(tt, "_FLUSH_S", 0.01)
    f = Fake()
    f.stream = [b""]

    async def go(c):
        tt._p1.ws_clients.add(asyncio.Queue())
        task = asyncio.create_task(tt.query_poller(c))
        await asyncio.sleep(0.5)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run(_with(f, go))
    assert len(f.calls) == 1 and tt._p1.retry_delay == 2 * tt._RETRY_FIRST


def test_poller_idles_without_browsers(tt, monkeypatch):
    monkeypatch.setattr(tt, "_FLUSH_S", 0.01)
    f = Fake()
    tt._p1.pending.append({"domain": "stale"})

    async def go(c):
        task = asyncio.create_task(tt.query_poller(c))
        await asyncio.sleep(0.1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run(_with(f, go))
    assert not f.calls and tt._p1.pending == []


def test_reset_and_sessions(tt):
    tt._p1.pending.append({"x": 1})
    tt._p2.pending.append({"x": 2})
    tt.reset_watermark()
    tt.reset_p2_watermark()
    assert tt._p1.pending == [] == tt._p2.pending
    assert run(tt.drop_session(None)) is None and run(tt.drop_p2_session(None)) is None


def test_public_wrappers_pick_their_instance(tt):
    q1, q2 = asyncio.Queue(), asyncio.Queue()
    tt.add_ws_client(q1)
    tt.add_p2_ws_client(q2)
    assert tt._p1.ws_clients == {q1} and tt._p2.ws_clients == {q2}
    tt.remove_ws_client(q1)
    tt.remove_p2_ws_client(q2)
    assert not tt._p1.ws_clients and not tt._p2.ws_clients


# ── Second instance check ───────────────────────────────────────────────────

@pytest.mark.parametrize("env,words", [
    ({"BLOCKER2_URL": "", "BLOCKER2_TYPE": "", "BLOCKER2_TOKEN": ""}, "_URL is not set"),
    ({"BLOCKER2_URL": "http://CHANGE.ME:8053"}, "placeholder"),
    ({"BLOCKER2_TOKEN": ""}, "needs BLOCKER2_TOKEN"),
])
def test_p2_config_errors(env, words):
    tt = _fresh(**env)
    assert words in run(tt.p2_config_error(None))


def test_p2_legacy_url_scheme():
    tt = _fresh(BLOCKER_TYPE="", BLOCKER_URL="", BLOCKER2_TYPE="", BLOCKER2_URL="",
                TELLTALE2_URL="tt2.test:8053", TELLTALE2_TOKEN="x")
    assert "must start with http" in run(tt.p2_config_error(None))


def test_p2_probe(tt):
    f = Fake()
    assert run(_with(f, lambda c: tt.p2_config_error(c))) is None
    assert f.calls[-1].url.host == "tt2.test" and f.calls[-1].url.params["limit"] == "1"
    f.override["queries"] = httpx.Response(401)
    assert "rejected the token" in run(_with(f, lambda c: tt.p2_config_error(c)))
    f.override["queries"] = httpx.Response(500)
    assert "Could not reach" in run(_with(f, lambda c: tt.p2_config_error(c)))


def test_p2_names_follow_player_one():
    tt = _fresh()
    f = Fake()
    f.override["queries"] = httpx.Response(401)
    assert run(_with(f, lambda c: tt.p2_config_error(c))).startswith("TelltaleDNS 2 rejected")
    mixed = _fresh(BLOCKER_TYPE="pihole")
    assert run(_with(f, lambda c: mixed.p2_config_error(c))).startswith("Player 2's TelltaleDNS rejected")


# ── Scan ────────────────────────────────────────────────────────────────────

def test_scan_request(tt):
    f = Fake()
    run(_with(f, lambda c: tt.scan(c, "ads.example")))
    p = f.calls[-1].url.params
    assert (p["name"], p["match"], p["from"]) == ("ads.example", "exact", "-7d")
    from core.scan import SAMPLE
    assert p["limit"] == str(SAMPLE)


def test_scan_records_and_matches(tt):
    f = Fake()
    f.rows = [
        _row(name="ads.example", status="blocked", list="hagezi-pro", rule="domain", totalMs=0.01),
        _row(name="ads.example", status="blocked", list="hagezi-pro", rule="domain"),
        _row(name="ads.example", status="forwarded", list="mine", rule="allow", upstream="quad9",
             clientName="tv"),
        _row(name="ads.example", status="blocked", rule="regex"),
        _row(name="ads.example", status="cached"),
        _row(name="ads.example", status="dropped"),
    ]
    out = run(_with(f, lambda c: tt.scan(c, "ads.example")))
    assert [r["kind"] for r in out["records"]] == ["blocked", "blocked", "upstream", "blocked", "cache"]
    assert out["records"][0] == {"t": 1797227554.753118, "kind": "blocked", "client": "192.168.1.20",
                                 "upstream": "", "ms": 0.01, "cname": ""}
    assert out["records"][2]["upstream"] == "quad9" and out["records"][2]["client"] == "tv"
    assert out["matches"] == [
        {"allow": False, "label": "hagezi-pro", "note": ""},
        {"allow": True, "label": "mine", "note": ""},
        {"allow": False, "label": "Your block rule", "note": "matched by a pattern"},
    ]
    assert out["total"] is None and out["since"] is None and out["more"] is False


def test_scan_more_and_failure(tt):
    f = Fake()
    f.override["queries"] = httpx.Response(200, json={"items": [], "scanned": 0, "nextCursor": "abc"})
    assert run(_with(f, lambda c: tt.scan(c, "x.example")))["more"] is True
    f.override["queries"] = httpx.Response(500)
    assert run(_with(f, lambda c: tt.scan_p2(c, "x.example"))) == {"error": "TelltaleDNS query log unavailable"}


def test_scan_odd_rows(tt):
    f = Fake()
    f.rows = [{"status": "blocked"}, {"status": 5}, "junk",
              _row(tsUnixMicros=None, time="2026-12-14T05:52:34.753Z", totalMs=True),
              _row(tsUnixMicros=None, time="nonsense")]
    out = run(_with(f, lambda c: tt.scan(c, "x.example")))
    assert len(out["records"]) == 3
    assert out["records"][1]["t"] == pytest.approx(1797227554.753) and out["records"][1]["ms"] is None
    assert out["records"][2]["t"] is None


def _heard(tt, *rows, inst=None):
    for r in rows:
        tt._take(inst or tt._p1, "query", json.dumps(r))


def test_scan_adds_what_the_log_has_not_caught_up_with(tt):
    """TelltaleDNS writes its log about every 10 s; the ship you click is newer than that."""
    f = Fake()
    _heard(tt, _row(name="Ads.Example.", status="blocked", list="hagezi-pro", rule="domain", tsUnixMicros=2_000_000),
           _row(name="other.example", status="blocked", tsUnixMicros=2_100_000),
           _row(name="ads.example", status="cached", tsUnixMicros=3_000_000))
    f.rows = []
    out = run(_with(f, lambda c: tt.scan(c, "ads.example")))
    assert [(r["t"], r["kind"]) for r in out["records"]] == [(3.0, "cache"), (2.0, "blocked")]
    assert out["matches"][0]["label"] == "hagezi-pro"


def test_scan_never_counts_a_query_twice(tt):
    f = Fake()
    row = _row(name="ads.example", status="blocked", tsUnixMicros=2_000_000)
    twin = _row(name="ads.example", status="blocked", tsUnixMicros=2_000_000, client="10.9.9.9")
    _heard(tt, row, twin)
    f.rows = [row]
    out = run(_with(f, lambda c: tt.scan(c, "ads.example")))
    assert len(out["records"]) == 2, "one from the log, plus the other device's, still unlogged"


def test_recent_rows_expire_stay_bounded_and_belong_to_their_side(tt, monkeypatch):
    f = Fake()
    f.rows = []
    now = [1000.0]
    monkeypatch.setattr(tt.time, "monotonic", lambda: now[0])
    _heard(tt, _row(name="ads.example", tsUnixMicros=5), inst=tt._p2)
    assert run(_with(f, lambda c: tt.scan(c, "ads.example")))["records"] == []
    assert len(run(_with(f, lambda c: tt.scan_p2(c, "ads.example")))["records"]) == 1
    now[0] += tt._RECENT_S + 1
    assert run(_with(f, lambda c: tt.scan_p2(c, "ads.example")))["records"] == []
    _heard(tt, *[_row(name=f"n{i}.example", tsUnixMicros=i + 1, list="x" * 5000, extra="y" * 5000)
                 for i in range(tt._MAX_RECENT + 50)])
    assert len(tt._p1.recent) == tt._MAX_RECENT
    assert all("list" not in r and "extra" not in r for _, _, r in tt._p1.recent)


@pytest.mark.parametrize("row", [{"name": 5, "tsUnixMicros": 1}, {"name": "ads.example"},
                                 {"name": "ads.example", "tsUnixMicros": "1"},
                                 {"name": "a" * 300, "tsUnixMicros": 1}])
def test_rows_that_cannot_be_matched_are_not_remembered(tt, row):
    _heard(tt, row)
    assert not tt._p1.recent


def test_odd_recent_rows_never_break_a_scan(tt):
    f = Fake()
    f.rows = [{"tsUnixMicros": [1], "client": {"a": 1}, "status": "blocked"}]
    _heard(tt, {"name": "ads.example", "tsUnixMicros": 7, "client": ["x"], "status": {"a": 1}},
           {"name": "ads.example", "tsUnixMicros": 8, "status": "blocked", "list": ["x"], "rule": 5, "totalMs": "x"})
    out = run(_with(f, lambda c: tt.scan(c, "ads.example")))
    assert len(out["records"]) == 2


def test_scan_through_the_scan_module():
    _fresh()
    import core.scan as scan
    import core.telltale as tt
    f = Fake()
    f.rows = [_row(name="ads.example", status="blocked", list="hagezi-pro", rule="domain")]

    async def go(c):
        return await scan.scan(1, tt.scan, c, "ads.example")
    out = run(_with(f, go))
    assert "error" not in out


# ── Settings and detection ──────────────────────────────────────────────────

def _settings():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    import core.settings as s
    return s


def test_blocker_names_fill_the_telltale_ones():
    s = _settings()
    r = s.resolve({"BLOCKER_TYPE": "telltale", "BLOCKER_URL": "http://tt.lan:8053/", "BLOCKER_TOKEN": "tt_1_x"})
    assert r.env["TELLTALE_URL"] == "http://tt.lan:8053" and r.env["TELLTALE_TOKEN"] == "tt_1_x"
    assert r.sides[1].provider == "telltale" and r.sides[1].error is None


def test_token_from_a_secret_file(tmp_path):
    s = _settings()
    (tmp_path / "tok").write_text("tt_1_fromfile\n")
    r = s.resolve({"BLOCKER_TYPE": "telltale", "BLOCKER_URL": "http://tt.lan:8053",
                   "BLOCKER_TOKEN_FILE": str(tmp_path / "tok")})
    assert r.env["TELLTALE_TOKEN"] == "tt_1_fromfile"
    r = s.resolve({"PROVIDER": "telltale", "TELLTALE_TOKEN_FILE": str(tmp_path / "tok")})
    assert r.env["TELLTALE_TOKEN"] == "tt_1_fromfile"


def test_credential_check_wants_a_token():
    s = _settings()
    r = s.resolve({"BLOCKER_TYPE": "telltale", "BLOCKER_URL": "http://tt.lan:8053"})
    assert "needs BLOCKER_TOKEN" in s.credential_error(r.sides[1], r.env)
    r = s.resolve({"BLOCKER_TYPE": "telltale", "BLOCKER_URL": "http://tt.lan:8053", "BLOCKER_TOKEN": "x"})
    assert s.credential_error(r.sides[1], r.env) is None
    r = s.resolve({"BLOCKER2_TYPE": "telltale", "BLOCKER2_URL": "http://tt.lan:8053",
                   "BLOCKER_URL": "http://ph.lan", "BLOCKER_TYPE": "pihole"})
    assert "needs BLOCKER2_TOKEN" in s.credential_error(r.sides[2], r.env)


def test_username_and_password_are_reported_unused():
    s = _settings()
    env = {"BLOCKER_TYPE": "telltale", "BLOCKER_URL": "http://tt.lan:8053", "BLOCKER_TOKEN": "x",
           "BLOCKER_USERNAME": "admin", "BLOCKER_PASSWORD": "pw"}
    r = s.resolve(env)
    assert s.unused_fields(r.sides[1], env) == ["BLOCKER_USERNAME", "BLOCKER_PASSWORD"]


def test_port_53_is_refused():
    s = _settings()
    r = s.resolve({"BLOCKER_TYPE": "telltale", "BLOCKER_URL": "http://tt.lan:53", "BLOCKER_TOKEN": "x"})
    assert "port 53" in r.sides[1].error


def test_legacy_provider_name():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"PROVIDER": "telltale", "TELLTALE_URL": "http://tt.lan:8053/",
                                 "TELLTALE_TOKEN": "t"}, clear=True):
        import core.config as cfg
    assert cfg.PROVIDER == "telltale" and cfg.TELLTALE_BASE == "http://tt.lan:8053"
    assert cfg.TELLTALE_DASHBOARD == "http://tt.lan:8053/" and cfg.TELLTALE_VERIFY_SSL is True


def test_default_url_and_dashboard_override():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"PROVIDER": "telltale"}, clear=True):
        import core.config as cfg
    assert cfg.TELLTALE_BASE == "http://telltale:8053"


_TT_STATUS = {"setupRequired": False, "authenticated": False, "localLogin": True,
              "passwordLoginRestricted": False, "oidc": []}


def _detect(routes: dict):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    from core.detect import identify

    def handler(req):
        r = routes.get(req.url.path)
        return r if r is not None else httpx.Response(404, json={"code": "not_found"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await identify(c, "http://h")
    return run(go())


def test_detects_telltale():
    assert _detect({"/api/v1/auth/status": httpx.Response(200, json=_TT_STATUS)}) == ("telltale", "")
    first_run = dict(_TT_STATUS, setupRequired=True)
    assert _detect({"/api/v1/auth/status": httpx.Response(200, json=first_run)}) == ("telltale", "")


@pytest.mark.parametrize("reply", [
    httpx.Response(200, json=dict(_TT_STATUS, authenticated="no")),
    httpx.Response(200, json={k: v for k, v in _TT_STATUS.items() if k != "localLogin"}),
    httpx.Response(401, json=_TT_STATUS),
    httpx.Response(200, text="<html>spa</html>"),
    httpx.Response(200, json=[_TT_STATUS]),
])
def test_telltale_fingerprint_is_strict(reply):
    found, _ = _detect({"/api/v1/auth/status": reply})
    assert found is None


def test_telltale_next_to_another_answer_is_ambiguous():
    found, reason = _detect({"/api/v1/auth/status": httpx.Response(200, json=_TT_STATUS),
                             "/api/blocking/status": httpx.Response(200, json={"enabled": True})})
    assert found is None and "telltale" in reason and "blocky" in reason


# ── Found by fuzzing (tests/fuzz/fuzz_telltale.py, 2026-12-13) ──────────────

@pytest.mark.parametrize("pauses", [1.5, "x", {"group": None}, 7, True])
def test_pauses_that_are_not_a_list_read_as_none(tt, caplog, pauses):
    f = Fake()
    f.override["blocking"] = httpx.Response(200, json={"items": [{"node": None, "pauses": pauses}]})
    with caplog.at_level(logging.ERROR):
        stats = run(_with(f, lambda c: tt.get_stats(c)))
    assert stats["blocking"] is True and "Traceback" not in caplog.text and "stats failed" not in caplog.text


@pytest.mark.parametrize("us", [10**400, 2**62, -1])
def test_out_of_range_times_fall_back_to_the_text_time(tt, us):
    assert tt._row_time({"tsUnixMicros": us, "time": "2026-12-14T05:52:34.753Z"}) == pytest.approx(1797227554.753)
    assert tt._row_time({"tsUnixMicros": us, "time": "9999999-01-01T00:00:00Z"}) is None


# ── Requests in detail: method, headers, and a time limit on every one ──────

def test_every_request_has_the_right_method_headers_and_a_time_limit(tt):
    f = Fake()

    async def go(c):
        await tt.get_stats(c)
        await tt.toggle_blocking(c, False, 60)
        await tt.toggle_blocking(c, True, None)
        await tt.trigger_filter_update(c)
        await tt.scan(c, "ads.example")
        await tt.p2_config_error(c)
        tt._p1.ws_clients = {asyncio.Queue()}
        await tt._stream(c, tt._p1)
    run(_with(f, go))
    want = {"stats/summary": ("GET", 5.0), "blocking": ("GET", 5.0), "lists": ("GET", 5.0), "queries": ("GET", 5.0),
            "blocking/pause": ("POST", 5.0), "blocking/resume": ("POST", 5.0),
            "lists/hagezi-pro/refresh": ("POST", 30.0), "queries/stream": ("GET", 40.0)}
    seen = {}
    for req in f.calls:
        path = req.url.path.removeprefix("/api/v1/")
        seen.setdefault(path, set()).add((req.method, req.extensions["timeout"]["read"]))
        assert None not in req.extensions["timeout"].values()
        assert req.headers["accept"] == ("text/event-stream" if path == "queries/stream" else "application/json")
    assert {k: seen.get(k) for k in want} == {k: {v} for k, v in want.items()}


def test_an_api_error_is_logged_with_what_the_server_said(tt, caplog):
    f = Fake()
    f.override["stats/summary"] = httpx.Response(400, json={"detail": "bad range " + "x" * 500})
    with caplog.at_level(logging.WARNING):
        run(_with(f, lambda c: tt.get_stats(c)))
    line = next(r.getMessage() for r in caplog.records if "400" in r.getMessage())
    assert "TelltaleDNS: API answered 400 (bad range xxx" in line and len(line) < 220


def test_an_error_without_a_reason_is_just_the_code(tt, caplog):
    f = Fake()
    f.override["stats/summary"] = httpx.Response(500, text="<html>")
    with caplog.at_level(logging.WARNING):
        run(_with(f, lambda c: tt.get_stats(c)))
    assert any(r.getMessage().endswith("API answered 500") for r in caplog.records)


def test_percent_has_one_decimal(tt):
    f = Fake()
    f.summary.update(queries=3, blocked=1)
    assert run(_with(f, lambda c: tt.get_stats(c)))["percent"] == 33.3


def test_scan_counts_the_same_device_asking_twice(tt):
    """Same name, same device, a second apart: two queries, whether logged or not."""
    f = Fake()
    first = _row(name="ads.example", status="blocked", tsUnixMicros=2_000_000)
    _heard(tt, first, _row(name="ads.example.", status="blocked", tsUnixMicros=3_000_000))
    f.rows = [first]
    out = run(_with(f, lambda c: tt.scan(c, "ads.example.")))
    assert [r["t"] for r in out["records"]] == [3.0, 2.0]


def test_scan_labels_rules_without_a_list(tt):
    f = Fake()
    f.rows = [_row(name="ads.example", status="forwarded", rule="allow", tsUnixMicros=1),
              _row(name="ads.example", status="blocked", rule="domain", tsUnixMicros=2),
              _row(name="ads.example", status="blocked", rule="something-new", tsUnixMicros=3)]
    m = run(_with(f, lambda c: tt.scan(c, "ads.example")))["matches"]
    assert [(x["allow"], x["label"], x["note"]) for x in m] == [
        (True, "Your allow rule", ""), (False, "Your block rule", ""), (False, "Your block rule", "")]


def test_scan_keeps_a_block_and_an_allow_from_one_list_apart(tt):
    f = Fake()
    f.rows = [_row(name="ads.example", status=s, list="mixed", rule="domain", tsUnixMicros=i + 1)
              for i, s in enumerate(("blocked", "forwarded", "blocked"))]
    m = run(_with(f, lambda c: tt.scan(c, "ads.example")))["matches"]
    assert [x["allow"] for x in m] == [False, True]


def test_an_event_without_a_client_has_a_blank_one(tt):
    tt._p1.ignore_clients = [__import__("re").compile("nobody")]
    assert tt._row_to_event(_row(client=None))["client"] == ""
    assert tt._row_to_event(_row(client=["x"]))["client"] == ""


def test_an_event_split_over_many_lines_still_hits_the_size_limit(tt):
    f = Fake()
    half = "x" * (tt._MAX_EVENT_BYTES // 2)
    big = f'event: query\ndata: {{"name": "big.example", "status": "blocked",\ndata: "a": "{half}",\ndata: "b": "{half}"}}\n\n'
    f.stream = [big.encode(), _sse(_row(name="next.example"))]

    async def go(c):
        tt._p1.ws_clients = {asyncio.Queue()}
        await tt._stream(c, tt._p1)
    run(_with(f, go))
    assert [e["domain"] for e in tt._p1.pending] == ["next.example"]


def test_a_working_stream_clears_the_last_problem(tt, caplog):
    f = Fake()

    async def go(c):
        tt._p1.ws_clients = {asyncio.Queue()}
        f.override["queries/stream"] = httpx.Response(401)
        await tt._stream(c, tt._p1)
        assert tt._p1.last_error == "unauthorized"
        del f.override["queries/stream"]
        await tt._stream(c, tt._p1)
        assert tt._p1.last_error is None
        f.override["queries/stream"] = httpx.Response(401)
        await tt._stream(c, tt._p1)
    with caplog.at_level(logging.WARNING):
        run(_with(f, go))
    assert sum("token rejected" in r.getMessage() for r in caplog.records) == 2, "a new outage is logged again"


@pytest.mark.parametrize("env,code", [({"BLOCKER_TOKEN": ""}, "token_missing"), ({}, "url_missing")])
def test_a_stream_without_settings_says_which_one(env, code):
    tt = _fresh(**env)
    if code == "url_missing":
        tt._p1.base = ""
    f = Fake()
    assert run(_with(f, lambda c: tt._stream(c, tt._p1))) is False
    assert tt._p1.last_error == code and not f.calls


def test_the_poller_starts_when_a_browser_comes_back(tt, monkeypatch):
    """Nobody watching for a while must not end the poller: the next browser gets ships."""
    monkeypatch.setattr(tt, "_FLUSH_S", 0.01)
    f = Fake()

    async def go(c):
        task = asyncio.create_task(tt.query_poller(c))
        await asyncio.sleep(0.05)
        assert not f.calls and not task.done()
        q = asyncio.Queue()
        tt.add_ws_client(q)
        got = json.loads(await asyncio.wait_for(q.get(), 3))
        task.cancel()
        return got
    assert run(_with(f, go))[0]["domain"] == "example.com"


def test_second_side_over_https_is_fine():
    tt = _fresh(BLOCKER2_URL="https://tt2.test")
    assert run(_with(Fake(), lambda c: tt.p2_config_error(c))) is None


def test_the_missing_token_message_names_telltaledns():
    import importlib
    _fresh()
    s = importlib.import_module("core.settings")
    env = {"BLOCKER_URL": BASE, "BLOCKER_TYPE": "telltale"}
    r = s.resolve(env)
    assert s.credential_error(r.sides[1], r.env).startswith("TelltaleDNS needs BLOCKER_TOKEN")
