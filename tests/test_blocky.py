"""Blocky provider: CSV query-log tailing, REST API calls, config, and app wiring."""
import asyncio
import importlib
import json
import logging
import os
import sys
from unittest.mock import AsyncMock, patch

import httpx
import pytest

DAY1, DAY2 = "2026-11-20_ALL.log", "2026-11-21_ALL.log"


def _line(domain="example.com.", rtype="RESOLVED", ip="10.0.0.5", names="phone.lan",
          reason=None, answer="A (1.2.3.4)", ts="2026-11-20 10:00:00"):
    reason = reason if reason is not None else rtype
    return "\t".join([ts, ip, names, "1", reason, domain, answer, "NOERROR", rtype, "A", "inst"]) + "\n"


def _fresh(env: dict):
    for m in [k for k in sys.modules if k == "app" or k == "core" or k.startswith("core.")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=True):
        return importlib.import_module("core.blocky")


@pytest.fixture
def logdir(tmp_path):
    d = tmp_path / "logs"
    d.mkdir()
    return d


@pytest.fixture
def bl(logdir):
    return _fresh({"PROVIDER": "blocky", "BLOCKY_URL": "http://blocky:4000", "BLOCKY_LOG_DIR": str(logdir)})


def _append(path, text):
    with open(path, "a", encoding="utf-8") as f:
        f.write(text)


def _warm(bl, logdir, name=DAY1, existing=""):
    p = logdir / name
    _append(p, existing)
    assert bl._fetch_events(bl._p1) == []
    return p


# ── Config ───────────────────────────────────────────────────────────────────

def test_config_defaults():
    _fresh({"PROVIDER": "blocky"})
    from core import config as c
    assert c.PROVIDER == "blocky"
    assert c.BLOCKY_BASE == "http://blocky:4000"
    assert c.BLOCKY_LOG_DIR == "/blocky-logs"
    assert c.BLOCKY_VERIFY_SSL is True
    assert c.BLOCKY_DASHBOARD == "http://blocky:4000/"   # Blocky's own page: API docs and version
    assert c.P2_CONFIGURED is False


@pytest.mark.parametrize("url,base", [
    ("http://b:4000/api", "http://b:4000"),
    ("http://b:4000/api/", "http://b:4000"),
    ("https://b.lan/blocky/", "https://b.lan/blocky"),
    ("  http://b:4000  ", "http://b:4000"),
])
def test_url_normalised(url, base):
    _fresh({"PROVIDER": "blocky", "BLOCKY_URL": url})
    from core import config as c
    assert c.BLOCKY_BASE == base


def test_second_instance_config():
    _fresh({"PROVIDER": "blocky", "BLOCKY2_URL": "http://b2:4000/api", "BLOCKY2_VERIFY_SSL": "false",
            "BLOCKY2_DASHBOARD": "http://grafana:3000/d/blocky"})
    from core import config as c
    assert c.P2_CONFIGURED is True
    assert c.BLOCKY2_BASE == "http://b2:4000"
    assert c.P2_VERIFY_SSL is False
    assert c.P2_DASHBOARD == "http://grafana:3000/d/blocky"
    assert c.BLOCKY2_LOG_DIR == "/blocky2-logs"


def test_second_instance_placeholder_not_configured():
    _fresh({"PROVIDER": "blocky", "BLOCKY2_URL": "http://CHANGE.ME:4000"})
    from core import config as c
    assert c.P2_CONFIGURED is False


def test_registry_surfaces():
    _fresh({"PROVIDER": "blocky", "BLOCKY2_URL": "http://b2:4000"})
    from core.providers import p2_config_error, surface
    import core.blocky as b
    s1, s2 = surface("blocky", 1), surface("blocky", 2)
    assert s1.get_stats.__self__._fetch is b.get_stats and s2.get_stats.__self__._fetch is b.get_p2_stats
    assert s1.query_poller is b.query_poller and s2.query_poller is b.query_p2_poller
    assert p2_config_error("blocky") is b.p2_config_error


# ── Tailing ──────────────────────────────────────────────────────────────────

def test_backlog_skipped_on_connect(bl, logdir):
    p = _warm(bl, logdir, existing=_line("old.com.") * 5)
    _append(p, _line("new.com."))
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["new.com"]


def test_event_shape_and_mapping(bl, logdir):
    p = _warm(bl, logdir)
    _append(p, _line("ok.com.", "RESOLVED") + _line("c.com.", "CACHED") + _line("ad.com.", "BLOCKED")
            + _line("rb.com.", "REBIND") + _line("f.com.", "FILTERED") + _line("h.lan.", "HOSTSFILE")
            + _line("x.lan.", "CUSTOMDNS"))
    ev = bl._fetch_events(bl._p1)
    assert [(e["domain"], e["status"], e["source"]) for e in ev] == [
        ("ok.com", "allowed", "upstream"), ("c.com", "allowed", "cache"), ("ad.com", "blocked", "blocked"),
        ("rb.com", "blocked", "blocked"), ("f.com", "allowed", "upstream"), ("h.lan", "allowed", "upstream"),
        ("x.lan", "allowed", "upstream"),
    ]
    assert ev[0]["client"] == "phone.lan"


def test_reason_column_never_used(bl, logdir):
    p = _warm(bl, logdir)
    _append(p, _line("***.*******.***.", "BLOCKED", ip="0.0.0.0", names="none", reason="BLOCKED (ads: secret.example.com)"))
    ev = bl._fetch_events(bl._p1)
    assert ev == [{"domain": "***.*******.***", "status": "blocked", "source": "blocked", "client": ""}]
    assert "secret" not in json.dumps(ev)


@pytest.mark.parametrize("ip,names,want", [
    ("10.0.0.5", "phone.lan; phone", "phone.lan"),
    ("10.0.0.5", "10.0.0.5", "10.0.0.5"),
    ("10.0.0.5", "none", "10.0.0.5"),
    ("0.0.0.0", "none", ""),
    ("", "", ""),
    ("fd00::5", "", "fd00::5"),
])
def test_client_label(bl, logdir, ip, names, want):
    p = _warm(bl, logdir)
    _append(p, _line(ip=ip, names=names))
    assert bl._fetch_events(bl._p1)[0]["client"] == want


def test_partial_line_held_until_complete(bl, logdir):
    p = _warm(bl, logdir)
    line = _line("half.com.")
    _append(p, line[:20])
    assert bl._fetch_events(bl._p1) == []
    _append(p, line[20:])
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["half.com"]


def test_rollover_drains_old_file_first(bl, logdir):
    p1 = _warm(bl, logdir)
    _append(p1, _line("last-of-day.com."))
    _append(logdir / DAY2, _line("first-of-day.com."))
    bl._p1.last_scan = 0.0
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["last-of-day.com", "first-of-day.com"]
    _append(logdir / DAY2, _line("second.com."))
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["second.com"]


def test_rollover_not_noticed_until_rescan(bl, logdir):
    p1 = _warm(bl, logdir)
    _append(logdir / DAY2, _line("tomorrow.com."))
    _append(p1, _line("today.com."))
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["today.com"]
    bl._p1.last_scan = 0.0
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["tomorrow.com"]


def test_truncated_file_restarts_from_zero(bl, logdir):
    p = _warm(bl, logdir, existing=_line("a.com.") * 50)
    p.write_text(_line("after-truncate.com."))
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["after-truncate.com"]


def test_deleted_file_recovers(bl, logdir):
    p = _warm(bl, logdir)
    p.unlink()
    assert bl._fetch_events(bl._p1) == []
    _append(logdir / DAY2, _line("x.com."))
    assert bl._fetch_events(bl._p1) == []  # re-warms at the end of the new file
    _append(logdir / DAY2, _line("y.com."))
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["y.com"]


def test_burst_capped_to_newest(bl, logdir):
    p = _warm(bl, logdir)
    _append(p, "".join(_line(f"d{i}.com.") for i in range(500)))
    ev = bl._fetch_events(bl._p1)
    assert len(ev) == 20
    assert ev[0]["domain"] == "d480.com" and ev[-1]["domain"] == "d499.com"


def test_huge_backlog_bounded_read(bl, logdir):
    p = _warm(bl, logdir)
    _append(p, "".join(_line(f"d{i}.com.") for i in range(20000)))
    assert os.path.getsize(p) > bl._MAX_READ * 4
    ev = bl._fetch_events(bl._p1)
    assert len(ev) == 20 and ev[-1]["domain"] == "d19999.com"
    assert bl._p1.offset == os.path.getsize(p)


def test_malformed_rows_skipped(bl, logdir):
    p = _warm(bl, logdir)
    with open(p, "ab") as f:
        f.write(b"garbage\n\n")
        f.write(b"a\tb\tc\n")
        f.write(b"2026\t1\tn\t1\tR\tnul\x00.com.\t\tNOERROR\tRESOLVED\tA\ti\n")
        f.write(b"2026\t1\tn\t1\tR\tbad\xff\xfe.com.\t\tNOERROR\tRESOLVED\tA\ti\n")
        f.write(_line("good.com.").encode())
    domains = [e["domain"] for e in bl._fetch_events(bl._p1)]
    assert domains[-1] == "good.com"
    assert "garbage" not in domains


def test_quoted_fields(bl, logdir):
    p = _warm(bl, logdir)
    _append(p, '2026-11-20 10:00:00\t10.0.0.5\t"we\t""ird"\t1\tRESOLVED\tq.com.\t"TXT (a\tb)"\tNOERROR\tRESOLVED\tTXT\ti\n')
    ev = bl._fetch_events(bl._p1)
    assert ev[0]["domain"] == "q.com" and ev[0]["client"] == 'we\t"ird'


def test_extra_future_columns_tolerated(bl, logdir):
    p = _warm(bl, logdir)
    _append(p, _line("future.com.").rstrip("\n") + "\textra\tcols\n")
    assert bl._fetch_events(bl._p1)[0]["domain"] == "future.com"


def test_only_matching_filenames(bl, logdir):
    (logdir / "notes.txt").write_text("x")
    (logdir / "2026-11-20_phone.log").write_text(_line())
    p = _warm(bl, logdir)
    _append(p, _line("all.com."))
    assert bl._fetch_events(bl._p1)[0]["domain"] == "all.com"


def test_reset_rewarms_at_end(bl, logdir):
    p = _warm(bl, logdir)
    _append(p, _line("missed.com."))
    bl.reset_watermark()
    assert bl._fetch_events(bl._p1) == []
    _append(p, _line("seen.com."))
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["seen.com"]


def test_ignore_patterns_and_hide(logdir):
    bl = _fresh({"PROVIDER": "blocky", "BLOCKY_LOG_DIR": str(logdir), "BLOCKY_IGNORE_DOMAINS": r"\.local$",
                 "BLOCKY_IGNORE_CLIENTS": r"^kuma$,^10\.0\.0\.9$", "HIDE_CLIENT": "true", "HIDE_DOMAIN": "true"})
    p = _warm(bl, logdir)
    _append(p, _line("nas.local.") + _line("a.com.", names="kuma") + _line("b.com.", ip="10.0.0.9", names="x")
            + _line("keep.com."))
    ev = bl._fetch_events(bl._p1)
    assert len(ev) == 1 and ev[0]["domain"] == "keep.com"
    # End to end through the send step: a locked tab gets the hidden copy, an ADMIN_KEY tab the real one.
    import asyncio, json, sys
    fo = sys.modules["core.fanout"]
    locked, unlocked = asyncio.Queue(), asyncio.Queue()
    bl._p1.ws_clients.update({locked, unlocked})
    fo.ADMIN_QUEUES.add(unlocked)
    try:
        asyncio.run(bl._broadcast(bl._p1, ev))
    finally:
        fo.ADMIN_QUEUES.discard(unlocked)
        bl._p1.ws_clients.difference_update({locked, unlocked})
    hidden, real = json.loads(locked.get_nowait())[0], json.loads(unlocked.get_nowait())[0]
    assert hidden["client"] == "" and hidden["domain"] != "keep.com" and len(hidden["domain"]) == 16
    assert real == ev[0]


# ── Mount / config warnings ──────────────────────────────────────────────────

def test_missing_dir_warns(tmp_path, caplog):
    bl = _fresh({"PROVIDER": "blocky", "BLOCKY_LOG_DIR": str(tmp_path / "nope")})
    with caplog.at_level(logging.WARNING):
        assert bl._fetch_events(bl._p1) == []
    assert "not found" in caplog.text and "BLOCKY_LOG_DIR" in caplog.text


def test_csv_client_warns(logdir, caplog):
    bl = _fresh({"PROVIDER": "blocky", "BLOCKY_LOG_DIR": str(logdir)})
    (logdir / "2026-11-20_phone.log").write_text(_line())
    with caplog.at_level(logging.WARNING):
        bl._fetch_events(bl._p1)
    assert "csv-client" in caplog.text


def test_empty_dir_warns_then_clears(logdir, caplog):
    bl = _fresh({"PROVIDER": "blocky", "BLOCKY_LOG_DIR": str(logdir)})
    with caplog.at_level(logging.WARNING):
        bl._fetch_events(bl._p1)
        assert "no log files" in caplog.text
        _append(logdir / DAY1, _line())
        bl._fetch_events(bl._p1)
    assert "connection OK again" in caplog.text


# ── REST API ─────────────────────────────────────────────────────────────────

def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


STATS = {"summary": {"queries": 200, "blocked": 50}, "lists": {"denylist": {"ads": 1000, "trackers": 234}, "allowlist": {}}}


def test_stats_full(bl):
    def h(req):
        if req.url.path == "/api/blocking/status":
            return httpx.Response(200, json={"enabled": True})
        return httpx.Response(200, json=STATS)
    got = asyncio.run(bl.get_stats(_client(h)))
    assert got == {"queries": 200, "blocked": 50, "percent": 25.0, "gravity": 1234, "blocking": True, "block_timer": None}


def test_stats_disabled_timer(bl):
    def h(req):
        if req.url.path == "/api/blocking/status":
            return httpx.Response(200, json={"enabled": False, "autoEnableInSec": 29, "disabledGroups": ["ads"]})
        return httpx.Response(200, json=STATS)
    got = asyncio.run(bl.get_stats(_client(h)))
    assert got["blocking"] is False and got["block_timer"] == 29


def test_stats_endpoint_off_still_reports_blocking(bl, caplog):
    def h(req):
        if req.url.path == "/api/blocking/status":
            return httpx.Response(200, json={"enabled": True})
        return httpx.Response(503, text="statistics disabled")
    with caplog.at_level(logging.WARNING):
        got = asyncio.run(bl.get_stats(_client(h)))
    assert got == {"queries": None, "blocked": None, "percent": None, "gravity": None, "blocking": True, "block_timer": None}
    assert "statistics.enable" in caplog.text


def test_stats_zero_queries(bl):
    def h(req):
        if req.url.path == "/api/blocking/status":
            return httpx.Response(200, json={"enabled": True})
        return httpx.Response(200, json={"summary": {"queries": 0, "blocked": 0}, "lists": {"denylist": {}}})
    got = asyncio.run(bl.get_stats(_client(h)))
    assert got["percent"] == 0.0 and got["gravity"] == 0


def test_stats_unreachable(bl, caplog):
    def h(req):
        raise httpx.ConnectError("refused")
    with caplog.at_level(logging.WARNING):
        assert asyncio.run(bl.get_stats(_client(h))) is None
    assert "ports.http" in caplog.text


@pytest.mark.parametrize("body", [b"not json", b"[1,2]", b'{"enabled": "yes"}'])
def test_stats_odd_bodies(bl, body):
    def h(req):
        return httpx.Response(200, content=body)
    got = asyncio.run(bl.get_stats(_client(h)))
    assert got is None or got["blocking"] is None


def test_toggle_calls(bl):
    seen = []

    def h(req):
        seen.append((req.method, req.url.path, dict(req.url.params)))
        return httpx.Response(200)
    c = _client(h)
    assert asyncio.run(bl.toggle_blocking(c, True)) == {"blocking": True}
    assert asyncio.run(bl.toggle_blocking(c, False, 300)) == {"blocking": False, "block_timer": 300}
    assert asyncio.run(bl.toggle_blocking(c, False)) == {"blocking": False}
    assert seen == [("GET", "/api/blocking/enable", {}), ("GET", "/api/blocking/disable", {"duration": "300s"}),
                    ("GET", "/api/blocking/disable", {})]


def test_toggle_errors(bl):
    assert asyncio.run(bl.toggle_blocking(_client(lambda r: httpx.Response(400)), False, 10)) == {"error": "api request failed"}

    def boom(req):
        raise httpx.ReadTimeout("slow")
    assert asyncio.run(bl.toggle_blocking(_client(boom), True)) == {"error": "api request failed"}


def test_refresh(bl):
    seen = []

    def h(req):
        seen.append((req.method, req.url.path))
        return httpx.Response(200)
    assert asyncio.run(bl.trigger_filter_update(_client(h))) == {"ok": True}
    assert seen == [("POST", "/api/lists/refresh")]
    assert asyncio.run(bl.trigger_filter_update(_client(lambda r: httpx.Response(500)))) == {"error": "api request failed"}


# ── Second-instance validation ───────────────────────────────────────────────

@pytest.mark.parametrize("url,msg", [
    ("", "BLOCKY2_URL is not set"),
    ("http://CHANGE.ME:4000", "placeholder"),
    ("blocky2:4000", "must start with http"),
])
def test_p2_static_errors(url, msg):
    bl = _fresh({"PROVIDER": "blocky", "BLOCKY2_URL": url})
    assert msg in asyncio.run(bl.p2_config_error(None))


def test_p2_probe(tmp_path):
    bl = _fresh({"PROVIDER": "blocky", "BLOCKY2_URL": "http://b2:4000", "BLOCKY2_LOG_DIR": str(tmp_path)})
    ok = _client(lambda r: httpx.Response(200, json={"enabled": True}))
    assert asyncio.run(bl.p2_config_error(ok)) is None
    down = _client(lambda r: httpx.Response(502))
    assert "Could not reach Blocky 2" in asyncio.run(bl.p2_config_error(down))
    bl2 = _fresh({"PROVIDER": "blocky", "BLOCKY2_URL": "http://b2:4000", "BLOCKY2_LOG_DIR": str(tmp_path / "nope")})
    assert "query log not found" in asyncio.run(bl2.p2_config_error(ok))


# ── Poller ───────────────────────────────────────────────────────────────────

def test_poller_idle_without_clients_and_broadcasts(bl, logdir):
    p = logdir / DAY1
    _append(p, "")
    calls = {"n": 0}
    real_sleep = asyncio.sleep

    async def fake_sleep(_):
        calls["n"] += 1
        if calls["n"] == 3:
            bl.add_ws_client(q)
        if calls["n"] == 4:
            _append(p, _line("live.com."))
        if calls["n"] > 6:
            raise asyncio.CancelledError
        await real_sleep(0)

    async def run():
        with patch("asyncio.sleep", side_effect=fake_sleep):
            with pytest.raises(asyncio.CancelledError):
                await bl.query_poller(None)

    q = asyncio.Queue(maxsize=60)
    asyncio.run(run())
    assert calls["n"] > 6
    payload = q.get_nowait()
    assert json.loads(payload)[0]["domain"] == "live.com"


# ── App wiring ───────────────────────────────────────────────────────────────

def _app(env):
    for m in [k for k in sys.modules if k == "app" or k == "core" or k.startswith("core.")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=True):
        with patch("core.blocky.query_poller", new_callable=AsyncMock), \
             patch("core.blocky.get_stats", new_callable=AsyncMock) as gs:
            gs.return_value = {"queries": 10, "blocked": 2, "percent": 20.0, "gravity": 5, "blocking": True, "block_timer": None}
            import app as app_module
            return app_module


def test_app_index_branding_and_stats():
    from starlette.testclient import TestClient
    m = _app({"PROVIDER": "blocky", "BLOCKY_DASHBOARD": "http://grafana:3000/d/x"})
    with TestClient(m.app) as client:
        html = client.get("/").text
        stats = client.get("/api/pihole/stats").json()
    assert "/static/icons/blocky.svg" in html and 'content="Blocky network' in html
    assert 'window.PROVIDER = "blocky"' in html
    assert 'data-href="http://grafana:3000/d/x"' in html
    assert stats["queries"] == 10 and stats["gravity"] == 5


def test_app_2p_mode_reports_blocky_errors(tmp_path):
    from starlette.testclient import TestClient
    m = _app({"PROVIDER": "blocky"})
    import core.multiplayer as mp
    mp._SESSION_FILE = tmp_path / ".2p_session"
    with TestClient(m.app) as client:
        r = client.post("/api/2p/mode", json={"mode": "local"})
    assert r.status_code == 400 and "BLOCKY2_URL" in r.json()["error"]


def test_icon_served():
    from starlette.testclient import TestClient
    m = _app({"PROVIDER": "blocky"})
    with TestClient(m.app) as client:
        r = client.get("/static/icons/blocky.svg")
    assert r.status_code == 200 and r.text.startswith("<svg") and len(r.content) < 20000


# ── Clock changes (found in VM testing) ──────────────────────────────────────

def test_clock_set_back_follows_growing_file(bl, logdir):
    """A stale future-dated file must not capture the tailer: after a clock
    correction Blocky writes an older-named file again."""
    stale = logdir / DAY2
    _append(stale, _line("written-while-clock-was-ahead.com."))
    active = logdir / DAY1
    _append(active, _line("old.com."))
    assert bl._fetch_events(bl._p1) == []  # warms on the newest name (the stale one)
    _append(active, _line("after-correction.com."))
    bl._p1.last_scan = 0.0
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["after-correction.com"]
    _append(active, _line("next.com."))
    bl._p1.last_scan = 0.0
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["next.com"]


def test_idle_blocky_stays_put(bl, logdir):
    p = _warm(bl, logdir)
    _append(logdir / "2026-11-19_ALL.log", "")
    bl._p1.last_scan = 0.0
    assert bl._fetch_events(bl._p1) == []
    _append(p, _line("still-here.com."))
    bl._p1.last_scan = 0.0
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["still-here.com"]


def test_rollover_within_one_scan_prefers_new_day(bl, logdir):
    p1 = _warm(bl, logdir)
    for _ in range(3):
        _append(p1, _line("late.com."))
        _append(logdir / DAY2, _line("early.com."))
    bl._p1.last_scan = 0.0
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["late.com"] * 3 + ["early.com"] * 3
    assert bl._p1.path.endswith(DAY2)


def test_first_warm_skips_future_stamped_file(bl, logdir):
    stale = logdir / DAY2
    _append(stale, _line("x.com."))
    future = __import__("time").time() + 86400
    os.utime(stale, (future, future))
    active = logdir / DAY1
    _append(active, _line("y.com."))
    assert bl._fetch_events(bl._p1) == []
    assert bl._p1.path == str(active)
    _append(active, _line("z.com."))
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["z.com"]


def test_reconnect_keeps_followed_file(bl, logdir):
    stale = logdir / DAY2
    _append(stale, _line("x.com."))
    active = logdir / DAY1
    _append(active, _line("y.com."))
    bl._fetch_events(bl._p1)
    _append(active, _line("grow.com."))
    bl._p1.last_scan = 0.0
    bl._fetch_events(bl._p1)
    assert bl._p1.path == str(active)
    bl.reset_watermark()
    assert bl._fetch_events(bl._p1) == []
    assert bl._p1.path == str(active)
    _append(active, _line("after-reconnect.com."))
    assert [e["domain"] for e in bl._fetch_events(bl._p1)] == ["after-reconnect.com"]


def test_blocky_links_to_its_own_page_unless_told_otherwise():
    _fresh({"PROVIDER": "blocky", "BLOCKY_URL": "http://admin:pw@10.0.0.9:4000/api", "BLOCKY2_URL": "http://10.0.0.8:4000"})
    from core import config as c
    assert c.BLOCKY_DASHBOARD == "http://10.0.0.9:4000/"        # password removed, /api dropped
    assert c.BLOCKY2_DASHBOARD == "http://10.0.0.8:4000/"
    _fresh({"PROVIDER": "blocky", "BLOCKY_DASHBOARD": "http://grafana:3000/d/blocky"})
    from core import config as c
    assert c.BLOCKY_DASHBOARD == "http://grafana:3000/d/blocky"
