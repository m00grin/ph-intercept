"""Blocky, exactly: log discovery and tailing, row parsing, the REST calls, the
second-instance check, and the log scan. Written from the mutmut survivors of
2026-11-24."""
import asyncio
import calendar
import logging
import os
import sys
import time
from unittest.mock import patch

import httpx
import pytest

API = "http://blocky.test:4000"


def _fresh(**env):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    base = {"PROVIDER": "blocky", "BLOCKY_URL": API, "BLOCKY2_URL": "http://blocky2.test:4000",
            "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    base.update(env)
    with patch.dict(os.environ, base, clear=True):
        import core.blocky as bl
        return bl


@pytest.fixture
def bl():
    return _fresh()


def inst(bl, log_dir, slot=1, base=API):
    label = "Blocky" if slot == 1 else "Blocky 2"
    return bl._Instance(label, "BLOCKY" if slot == 1 else "BLOCKY2", base, str(log_dir), slot=slot)


def notices():
    return sys.modules["core.notice"]._active


def line(t="2026-11-23 05:00:00", ip="10.0.0.1", names="pc", ms="12", reason="RESOLVED (tcp+udp:1.1.1.1)",
         qname="a.example.", rtype="RESOLVED"):
    return "\t".join([t, ip, names, ms, reason, qname, "A", "NOERROR", rtype, "x"]) + "\n"


def write(path, *lines, mtime=None):
    with open(path, "a") as f:
        f.write("".join(lines))
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return str(path)


# ── Instance ──────────────────────────────────────────────────────────────────

def test_instance_starts_clean(bl, tmp_path):
    i = inst(bl, tmp_path, slot=2)
    assert (i.label, i.log_env, i.path, i.offset, i.partial, i.warm, i.from_empty, i.last_scan, i.sizes) == \
        ("Blocky 2", "BLOCKY2", None, 0, b"", False, False, 0.0, {})
    assert inst(bl, tmp_path).log_env == "BLOCKY"


def test_reset(bl, tmp_path):
    i = inst(bl, tmp_path)
    i.warm, i.from_empty, i.partial = True, True, b"x"
    bl._reset(i)
    assert (i.warm, i.from_empty, i.partial) == (False, False, b"")


# ── Finding the log ───────────────────────────────────────────────────────────

def test_scan_logs_messages(bl, tmp_path):
    two = inst(bl, tmp_path / "missing", slot=2)
    assert bl._scan_logs(two) is None
    assert notices()["Blocky 2 query log"] == (
        f"Blocky 2 query log: {tmp_path / 'missing'} not found. Mount Blocky's queryLog.target "
        "directory there read-only, or set BLOCKY2_LOG_DIR")
    afile = tmp_path / "file"
    afile.write_text("x")
    assert bl._scan_logs(inst(bl, afile)) is None
    assert notices()["Blocky query log"] == f"Blocky query log: cannot read {afile} (Not a directory)"
    d = tmp_path / "logs"
    d.mkdir()
    assert bl._scan_logs(inst(bl, d)) is None
    assert notices()["Blocky query log"] == (
        f"Blocky query log: no log files in {d} yet. "
        "Check that Blocky has queryLog.type: csv and that its queryLog.target is mounted here")
    (d / "2026-11-23_10.0.0.1.log").write_text("x")
    assert bl._scan_logs(inst(bl, d)) is None
    assert notices()["Blocky query log"] == (
        f"Blocky query log: only per-client files in {d}. Set queryLog.type to csv (not csv-client) in Blocky's config")
    p = write(d / "2026-11-23_ALL.log", "abc")
    (d / "2026-11-24_ALL.log.bak").write_text("x")
    assert bl._scan_logs(inst(bl, d)) == {p: 3} and "Blocky query log" not in notices()


# ── Reading ───────────────────────────────────────────────────────────────────

def test_read_from(bl, tmp_path):
    p = write(tmp_path / "f", "0123456789")
    assert bl._read_from(p, 4) == (b"456789", 10, False)
    assert bl._read_from(p, 50) == (b"0123456789", 10, False)
    with patch.object(bl, "_MAX_READ", 6):
        assert bl._read_from(p, 4) == (b"456789", 10, False)
        assert bl._read_from(p, 3) == (b"456789", 10, True)


def test_complete_lines(bl, tmp_path):
    i = inst(bl, tmp_path)
    assert bl._complete_lines(i, b"ab", False) == [] and i.partial == b"ab"
    assert bl._complete_lines(i, b"c\nde\nf", False) == [b"abc", b"de"] and i.partial == b"f"
    assert bl._complete_lines(i, b"\n", False) == [b"f"] and i.partial == b""
    i.partial = b""
    assert bl._complete_lines(i, b"\n", False) == [b""] and i.partial == b""
    i.partial = b"old"
    assert bl._complete_lines(i, b"\nx\ny", True) == [b"x"] and i.partial == b"y"
    i.partial = b"old"
    assert bl._complete_lines(i, b"half-line", True) == [] and i.partial == b""
    i.partial = b""
    assert bl._complete_lines(i, b"cut\nkeep\n", True) == [b"keep"]


def test_likely_active(bl, tmp_path):
    now = time.time()
    a = write(tmp_path / "2026-11-22_ALL.log", "x", mtime=now - 100)
    b = write(tmp_path / "2026-11-23_ALL.log", "x", mtime=now - 50)
    future = write(tmp_path / "2026-11-30_ALL.log", "x", mtime=now + 3600)
    gone = str(tmp_path / "2026-12-31_ALL.log")
    with patch.object(bl.time, "time", return_value=now):
        assert bl._likely_active({gone: 1, a: 1, b: 1, future: 1}) == b
        os.utime(future, (now + 60, now + 60))
        assert bl._likely_active({a: 1, future: 1}) == future
        assert bl._likely_active({gone: 1, str(tmp_path / "2026-01-01_ALL.log"): 1}) == gone


def test_pick_log(bl, tmp_path):
    i = inst(bl, tmp_path)
    i.path, i.sizes = "A", {"A": 10}
    assert bl._pick_log(i, {"A": 12}) is None
    assert bl._pick_log(i, {"A": 10, "B": 1}) == ("B", 0)
    i.sizes = {"A": 10, "B": 5}
    assert bl._pick_log(i, {"A": 10, "B": 7}) == ("B", 5)
    assert bl._pick_log(i, {"A": 11, "B": 6, "C": 1}) == ("C", 0)
    assert bl._pick_log(i, {"B": 5, "C": 3}) == ("C", 0)
    i.sizes = {"B": 5, "C": 3}
    assert bl._pick_log(i, {"B": 5, "C": 3}) == ("C", 3)


def test_tail_flow(bl, tmp_path):
    i = inst(bl, tmp_path)
    clock = [100.0]
    with patch.object(bl.time, "monotonic", lambda: clock[0]):
        assert bl._tail(i) == [] and i.from_empty is True and i.path is None
        p = write(tmp_path / "2026-11-23_ALL.log", "first\nsecond\npart")
        clock[0] = 100.5
        assert bl._tail(i) == [b"first", b"second"] and i.partial == b"part"
        assert i.warm is True and i.from_empty is False
        write(p, "ial\n")
        clock[0] = 101.0
        assert bl._tail(i) == [b"partial"]
        last = i.last_scan
        clock[0] = last + 5.0
        q = write(tmp_path / "2026-11-24_ALL.log", "new day\n")
        write(p, "end of old\n")
        assert bl._tail(i) == [b"end of old", b"new day"] and i.path == q and i.last_scan == last + 5.0


def test_tail_warm_start_skips_the_backlog(bl, tmp_path):
    i = inst(bl, tmp_path)
    p = write(tmp_path / "2026-11-23_ALL.log", "old\n")
    with patch.object(bl.time, "monotonic", return_value=50.0):
        i.partial = b"stale"
        assert bl._tail(i) == [] and i.offset == 4 and i.partial == b"" and i.path == p
        write(p, "new\n")
        assert bl._tail(i) == [b"new"]


def test_tail_switch_clears_the_partial_line(bl, tmp_path):
    i = inst(bl, tmp_path)
    clock = [0.0]
    with patch.object(bl.time, "monotonic", lambda: clock[0]):
        p = write(tmp_path / "2026-11-23_ALL.log", "x\n")
        bl._tail(i)
        write(p, "half")
        clock[0] = 10.0
        write(tmp_path / "2026-11-24_ALL.log", "next\n")
        assert bl._tail(i) == [b"next"] and i.partial == b""


def test_tail_lost_and_unreadable_files(bl, tmp_path):
    i = inst(bl, tmp_path)
    p = write(tmp_path / "2026-11-23_ALL.log", "x\n")
    with patch.object(bl.time, "monotonic", return_value=50.0):
        bl._tail(i)
        os.remove(p)
        i.last_scan = 49.0
        assert bl._tail(i) == [] and i.path is None and i.last_scan == 0.0
    i = inst(bl, tmp_path)
    p = write(tmp_path / "2026-11-25_ALL.log", "x\n")
    with patch.object(bl.time, "monotonic", return_value=50.0):
        bl._tail(i)
        i.last_scan = 49.0
        with patch.object(bl, "_read_from", side_effect=PermissionError(13, "Permission denied")):
            assert bl._tail(i) == []
    assert notices()["Blocky query log"] == f"Blocky query log: cannot read {p} (Permission denied)"


# ── Rows and events ───────────────────────────────────────────────────────────

def row(bl, **kw):
    return bl._row(line(**kw).rstrip("\n").encode())


def test_row_needs_nine_columns(bl):
    assert bl._row(b"\t".join([b"x"] * 9)) == ["x"] * 9
    assert bl._row(b"\t".join([b"x"] * 8)) is None


def test_row_to_event_fields(bl, tmp_path):
    i = inst(bl, tmp_path)
    assert bl._row_to_event(row(bl, qname="BOX.", names="tv; tv.lan", rtype="BLOCKED"), i) == \
        {"domain": "BOX", "status": "blocked", "source": "blocked", "client": "tv"}
    assert bl._row_to_event(row(bl, qname=".", names="none", ip="10.0.0.2", rtype="cached"), i) == \
        {"domain": "unknown", "status": "allowed", "source": "cache", "client": "10.0.0.2"}
    assert bl._row_to_event(row(bl, names="a;b;c"), i)["client"] == "a"


def test_fetch_events_newest_twenty_oldest_first(bl, tmp_path):
    i = inst(bl, tmp_path)
    lines = [line(qname=f"d{n}.example.").rstrip("\n").encode() for n in range(25)] + [b"short"]
    with patch.object(bl, "_tail", return_value=lines):
        out = bl._fetch_events(i)
    assert [e["domain"] for e in out] == [f"d{n}.example" for n in range(5, 25)]


def test_poller(bl, tmp_path, caplog):
    i = inst(bl, tmp_path)
    sleeps, sent = [], []
    results = [[{"domain": "a"}], ValueError("boom"), []]

    def fake_fetch(x):
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    async def fake_bcast(x, events):
        sent.append(events)

    real = asyncio.sleep

    async def fake_sleep(d):
        sleeps.append(d)
        if len(sleeps) == 2:
            i.ws_clients.add("w")
        if not results:
            raise asyncio.CancelledError
        await real(0)

    async def main():
        with patch.object(bl, "_fetch_events", fake_fetch), patch.object(bl, "_broadcast", fake_bcast), \
                patch("asyncio.sleep", fake_sleep):
            with pytest.raises(asyncio.CancelledError):
                await bl._run_poller(i)
    with caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        asyncio.run(main())
    assert set(sleeps) == {0.5} and sent == [[{"domain": "a"}], []]
    rec = [x for x in caplog.records if x.getMessage() == "Blocky poller tick error"]
    assert len(rec) == 1 and rec[0].exc_info[0] is ValueError


# ── REST API ──────────────────────────────────────────────────────────────────

class Api:
    def __init__(self, routes):
        self.routes, self.seen = routes, []
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.handle), timeout=9.0)

    def handle(self, r):
        self.seen.append(r)
        v = self.routes.get(r.url.path.split("/api/", 1)[1], (200, {}))
        if isinstance(v, Exception):
            raise v
        code, body = v
        return httpx.Response(code, json=body) if not isinstance(body, bytes) else httpx.Response(code, content=body)


def stats_api(status=(200, {"enabled": True}), stats=(200, {})):
    return Api({"blocking/status": status, "stats": stats})


def test_get_json(bl, tmp_path):
    i = inst(bl, tmp_path)
    api = Api({"x": (200, b"not json"), "y": (200, [1]), "z": (201, {"a": 1})})
    assert asyncio.run(bl._get_json(api.client, i, "x", 2.5)) == (200, None)
    assert asyncio.run(bl._get_json(api.client, i, "y", 2.5)) == (200, None)
    assert asyncio.run(bl._get_json(api.client, i, "z", 2.5)) == (201, {"a": 1})
    assert all(r.extensions["timeout"]["read"] == 2.5 for r in api.seen)


def test_stats_every_field(bl, tmp_path):
    i = inst(bl, tmp_path)
    notices().update({"Blocky": "x", "Blocky stats": "y"})
    api = stats_api((200, {"enabled": False, "autoEnableInSec": 42.7}),
                    (200, {"summary": {"queries": 200, "blocked": 9}, "lists": {"denylist": {"ads": 100, "x": "y", "b": 5}}}))
    assert asyncio.run(bl._fetch_stats(api.client, i)) == \
        {"queries": 200, "blocked": 9, "percent": 4.5, "gravity": 105, "blocking": False, "block_timer": 42}
    assert all(r.extensions["timeout"]["read"] == 1.2 for r in api.seen) and not notices()


def test_stats_edges(bl, tmp_path):
    i = inst(bl, tmp_path)
    run = lambda api: asyncio.run(bl._fetch_stats(api.client, i))
    assert run(stats_api((200, {"enabled": False, "autoEnableInSec": 0})))["block_timer"] is None
    assert run(stats_api((200, {"enabled": True, "autoEnableInSec": 30})))["block_timer"] is None
    assert run(stats_api((200, {"enabled": False, "autoEnableInSec": "30"})))["block_timer"] is None
    assert run(stats_api((200, {"enabled": "yes"})))["blocking"] is None
    assert run(stats_api(stats=(200, {"summary": {"queries": 0, "blocked": 0}})))["percent"] == 0.0
    assert run(stats_api(stats=(200, {"summary": {"queries": "x"}})))["percent"] is None
    notices()["Blocky stats"] = "old"
    out = run(stats_api(stats=(500, {"summary": {"queries": 5, "blocked": 1}})))
    assert (out["queries"], out["blocked"]) == (None, None) and notices()["Blocky stats"] == "old"
    out = run(stats_api(stats=(200, b"x")))
    assert out["queries"] is None and notices()["Blocky stats"] == "old"
    run(stats_api(stats=(503, {})))
    assert notices()["Blocky stats"] == ("Blocky: query counts need statistics.enable: true in Blocky's config "
                                         "(the HUD shows blocking state only until then)")


def test_stats_failures(bl, tmp_path, caplog):
    i = inst(bl, tmp_path)
    assert asyncio.run(bl._fetch_stats(Api({}).client, inst(bl, tmp_path, base=""))) is None
    with caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        assert asyncio.run(bl._fetch_stats(Api({"blocking/status": httpx.ConnectError("x")}).client, i)) is None
    rec = [x for x in caplog.records if x.getMessage() == "Blocky stats failed"]
    assert len(rec) == 1 and rec[0].exc_info[0] is httpx.ConnectError
    assert notices()["Blocky"] == (f"Blocky: could not reach {API}/api. Check BLOCKY_URL points at "
                                   "Blocky's HTTP port (ports.http), not its DNS port")
    notices().clear()
    assert asyncio.run(bl._fetch_stats(stats_api((404, {})).client, i)) is None and "Blocky" in notices()
    notices().clear()
    assert asyncio.run(bl._fetch_stats(stats_api((200, b"x")).client, i)) is None and "Blocky" in notices()


def test_set_blocking(bl, tmp_path, caplog):
    i = inst(bl, tmp_path)
    api = Api({})
    run = lambda *a: asyncio.run(bl._set_blocking(api.client, i, *a))
    assert run(False, 1) == {"blocking": False, "block_timer": 1}
    r = api.seen[-1]
    assert r.url.path == "/api/blocking/disable" and dict(r.url.params) == {"duration": "1s"}
    assert r.extensions["timeout"]["read"] == 5.0
    assert run(False, 0) == {"blocking": False} and dict(api.seen[-1].url.params) == {}
    assert run(True, 30) == {"blocking": True} and api.seen[-1].url.path == "/api/blocking/enable"
    assert asyncio.run(bl._set_blocking(Api({"blocking/enable": (500, {})}).client, i, True, None)) == \
        {"error": "api request failed"}
    with caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        assert asyncio.run(bl._set_blocking(Api({"blocking/enable": httpx.ConnectError("x")}).client, i, True, None)) == \
            {"error": "api request failed"}
    rec = [x for x in caplog.records if x.getMessage() == "Blocky blocking toggle failed"]
    assert len(rec) == 1 and rec[0].exc_info[0] is httpx.ConnectError and "Blocky" in notices()


def test_refresh_lists(bl, tmp_path, caplog):
    i = inst(bl, tmp_path)
    api = Api({})
    assert asyncio.run(bl._refresh_lists(api.client, i)) == {"ok": True}
    (r,) = api.seen
    assert r.method == "POST" and str(r.url) == f"{API}/api/lists/refresh" and r.extensions["timeout"]["read"] == 30.0
    assert asyncio.run(bl._refresh_lists(Api({"lists/refresh": (500, {})}).client, i)) == {"error": "api request failed"}
    with caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        assert asyncio.run(bl._refresh_lists(Api({"lists/refresh": httpx.ConnectError("x")}).client, i)) == \
            {"error": "api request failed"}
    rec = [x for x in caplog.records if x.getMessage() == "Blocky list refresh failed"]
    assert len(rec) == 1 and rec[0].exc_info[0] is httpx.ConnectError


def test_p2_check(tmp_path):
    d = tmp_path / "logs2"
    d.mkdir()

    def run(api=None, **env):
        b = _fresh(BLOCKY2_LOG_DIR=str(d), **env)
        return asyncio.run(b.p2_config_error(api.client if api else None)), api
    assert run(BLOCKY2_URL="https://b2.test")[0] is None
    assert run(BLOCKY2_URL="ftp://b2.test")[0] == "BLOCKY2_URL must start with http:// or https://"
    err, api = run(Api({"blocking/status": (200, {"enabled": True})}))
    assert err is None and api.seen[0].url.path == "/api/blocking/status"
    assert api.seen[0].extensions["timeout"]["read"] == 3.0
    reach = "Could not reach Blocky 2. Check BLOCKY2_URL points at its HTTP port (ports.http)"
    assert run(Api({"blocking/status": (200, b"x")}))[0] == reach
    assert run(Api({"blocking/status": (500, {"a": 1})}))[0] == reach
    assert run(Api({"blocking/status": httpx.ConnectError("x")}))[0] == reach
    b = _fresh(BLOCKY2_LOG_DIR=str(tmp_path / "nope"))
    assert asyncio.run(b.p2_config_error(None)) == \
        f"Blocky 2 query log not found at {tmp_path / 'nope'}. Mount its queryLog.target there read-only"


# ── Scan ──────────────────────────────────────────────────────────────────────

def naive(s):
    return calendar.timegm(time.strptime(s, "%Y-%m-%d %H:%M:%S"))


def test_read_tail(bl, tmp_path):
    p = write(tmp_path / "f", "one\ntwo\nthree\n")
    assert bl._read_tail(p, 100) == b"one\ntwo\nthree\n"
    assert bl._read_tail(p, 10) == b"three\n"
    assert bl._read_tail(p, 11) == b"two\nthree\n"


def test_scan_records_offsets_and_groups(bl, tmp_path):
    t_last = "2026-11-23 05:10:00"
    p = write(tmp_path / "2026-11-23_ALL.log",
              line(t="2026-11-23 05:00:00", qname="other.example."),
              line(t="2026-11-23 05:01:00", qname="A.Example.", names="pc; pc.lan", ms="12.5"),
              line(t="2026-11-23 05:02:00", ip="0.0.0.0", names="none", rtype="CACHED", ms="0.1", reason="CACHED"),
              line(t="2026-11-23 05:03:00", names="none", ip="10.0.0.7", rtype="BLOCKED", ms="1",
                   reason="BLOCKED (ads, trackers, bad.example)"),
              line(t="2026-11-23 05:04:00", rtype="REBIND", reason="BLOCKED (ads)"),
              line(t="garbage", ms="x", reason="RESOLVED (9.9.9.9)", names="", ip="::"),
              "short\ta.example.\tx\n",
              line(t=t_last, qname="z.example."),
              mtime=naive(t_last) + 3600 + 100)
    i = inst(bl, tmp_path)
    out = bl._scan_files(i, "a.example")
    off = 3600
    assert out["records"] == [
        {"t": None, "kind": "upstream", "client": "", "upstream": "9.9.9.9", "ms": None},
        {"t": naive("2026-11-23 05:04:00") + off, "kind": "blocked", "client": "pc", "upstream": "", "ms": None},
        {"t": naive("2026-11-23 05:03:00") + off, "kind": "blocked", "client": "10.0.0.7", "upstream": "", "ms": None},
        {"t": naive("2026-11-23 05:02:00") + off, "kind": "cache", "client": "", "upstream": "", "ms": None},
        {"t": naive("2026-11-23 05:01:00") + off, "kind": "upstream", "client": "pc", "upstream": "1.1.1.1", "ms": 12.5},
    ]
    assert out["total"] == 6 and out["since"] == naive("2026-11-23 05:00:00") + off
    assert out["matches"] == [{"label": "Denylist group: ads"}, {"label": "Denylist group: trackers"}]
    assert p


def test_scan_group_counts_only_blocked_rows(bl, tmp_path):
    write(tmp_path / "2026-11-23_ALL.log",
          line(rtype="RESOLVED", reason="BLOCKED (ads)"),
          line(rtype="BLOCKED", reason="something else"),
          line(rtype="BLOCKED", reason="BLOCKED DENYLIST (kids)"))
    out = bl._scan_files(inst(bl, tmp_path), "a.example")
    assert out["matches"] == [{"label": "Denylist group: kids"}]


def test_scan_reads_the_two_newest_files_newest_first(bl, tmp_path):
    now = time.time()
    write(tmp_path / "2026-11-21_ALL.log", line(t="2026-11-21 01:00:00"), mtime=now - 300)
    write(tmp_path / "2026-11-22_ALL.log", line(t="2026-11-22 01:00:00"), line(t="2026-11-22 02:00:00"), mtime=now - 200)
    write(tmp_path / "2026-11-23_ALL.log", line(t="2026-11-23 01:00:00"), mtime=now - 100)
    out = bl._scan_files(inst(bl, tmp_path), "a.example")
    assert out["total"] == 3 and len(out["records"]) == 3


def test_scan_order_and_since_follow_the_newest_file(bl, tmp_path):
    a = write(tmp_path / "2026-11-22_ALL.log", line(t="2026-11-22 01:00:00", ms="1"), mtime=naive("2026-11-22 01:00:00"))
    b = write(tmp_path / "2026-11-23_ALL.log", line(t="2026-11-23 01:00:00", ms="2"), mtime=naive("2026-11-23 01:00:00"))
    out = bl._scan_files(inst(bl, tmp_path), "a.example")
    assert [r["ms"] for r in out["records"]] == [2.0, 1.0]
    assert out["since"] == naive("2026-11-22 01:00:00")
    assert a and b


def test_scan_skips_an_unreadable_file(bl, tmp_path):
    now = time.time()
    bad = write(tmp_path / "2026-11-23_ALL.log", line(ms="1"), mtime=now)
    write(tmp_path / "2026-11-22_ALL.log", line(ms="2"), mtime=now - 10)
    real = bl._read_tail

    def flaky(path, budget):
        if path == bad:
            raise PermissionError(13, "no")
        return real(path, budget)
    with patch.object(bl, "_read_tail", flaky):
        out = bl._scan_files(inst(bl, tmp_path), "a.example")
    assert [r["ms"] for r in out["records"]] == [2.0]


def test_scan_budget(bl, tmp_path):
    now = time.time()
    newest = write(tmp_path / "2026-11-23_ALL.log", line(ms="1"), line(ms="2"), mtime=now)
    write(tmp_path / "2026-11-22_ALL.log", line(ms="3"), mtime=now - 10)
    size = os.path.getsize(newest)
    with patch.object(bl, "_SCAN_BUDGET", size):
        out = bl._scan_files(inst(bl, tmp_path), "a.example")
    assert [r["ms"] for r in out["records"]] == [2.0, 1.0]
    with patch.object(bl, "_SCAN_BUDGET", size + 1):
        out = bl._scan_files(inst(bl, tmp_path), "a.example")
    assert [r["ms"] for r in out["records"]] == [2.0, 1.0]
    with patch.object(bl, "_SCAN_BUDGET", size + len(line(ms="3"))):
        out = bl._scan_files(inst(bl, tmp_path), "a.example")
    assert [r["ms"] for r in out["records"]] == [2.0, 1.0, 3.0]


def test_scan_sample_limit_and_bad_rows(bl, tmp_path):
    rows = [line(ms=str(n)) for n in range(205)] + ["bad\ta.example.\t\n"]
    write(tmp_path / "2026-11-23_ALL.log", *rows)
    out = bl._scan_files(inst(bl, tmp_path), "a.example")
    assert out["total"] == 206 and len(out["records"]) == 200
    assert out["records"][0]["ms"] == 204.0 and out["records"][-1]["ms"] == 5.0


def test_scan_match_at_the_very_start_and_end(bl, tmp_path):
    p = tmp_path / "2026-11-23_ALL.log"
    p.write_text(line(ms="1") + line(ms="2").rstrip("\n"))
    out = bl._scan_files(inst(bl, tmp_path), "a.example")
    assert [r["ms"] for r in out["records"]] == [2.0, 1.0]


def test_scan_without_logs(bl, tmp_path):
    assert bl._scan_files(inst(bl, tmp_path / "none"), "a") == {"error": "Blocky query log not readable"}


def test_naive_time(bl):
    assert bl._naive_time(" 2026-11-23 05:00:00.123 ") == naive("2026-11-23 05:00:00")
    assert bl._naive_time("nope") is None


# ── Second pass on the survivors ──────────────────────────────────────────────

def test_public_wrappers_pick_their_instance(bl, tmp_path):
    calls = []

    def rec(i, d):
        calls.append((i, d))
        return {"ok": d}
    with patch.object(bl, "_scan_files", rec):
        assert asyncio.run(bl.scan("C", "a")) == {"ok": "a"}
        assert asyncio.run(bl.scan_p2("C", "b")) == {"ok": "b"}
    assert calls == [(bl._p1, "a"), (bl._p2, "b")]
    q = asyncio.Queue()
    bl.add_ws_client(q)
    bl.add_p2_ws_client(q)
    bl.remove_ws_client(q)
    assert q not in bl._p1.ws_clients and q in bl._p2.ws_clients
    bl.remove_p2_ws_client(q)
    assert q not in bl._p2.ws_clients


def test_tail_drops_the_cut_line_after_a_big_backlog(bl, tmp_path):
    i = inst(bl, tmp_path)
    clock = [0.0]
    with patch.object(bl.time, "monotonic", lambda: clock[0]), patch.object(bl, "_MAX_READ", 10):
        p = write(tmp_path / "2026-11-23_ALL.log", "x\n")
        bl._tail(i)
        write(p, "aaaaaaaaaaaa\nbbb\nccc\n")
        assert bl._tail(i) == [b"bbb", b"ccc"]
        write(p, "dddddddddddd\neee\n")
        clock[0] = 10.0
        write(tmp_path / "2026-11-24_ALL.log", "fffffffffff\nggg\n")
        assert bl._tail(i) == [b"eee", b"ggg"]


def test_scan_details(bl, tmp_path):
    write(tmp_path / "2026-11-23_ALL.log",
          line(t="2026-11-23 05:00:00", names="a;b;c"),
          "\t".join(["2026-11-23 05:01:00", "10.0.0.1", "pc", "1", "CACHED", "a.example.", "A", "NOERROR", "CACHED"]),
          mtime=naive("2026-11-23 05:01:00"))
    out = bl._scan_files(inst(bl, tmp_path), "a.example")
    assert [r["kind"] for r in out["records"]] == ["cache", "upstream"] and out["records"][1]["client"] == "a"


def test_scan_unparsable_last_time_means_no_offset(bl, tmp_path):
    write(tmp_path / "2026-11-23_ALL.log", line(t="2026-11-23 05:00:00"), "garbage\n", mtime=naive("2026-11-23 09:00:00"))
    out = bl._scan_files(inst(bl, tmp_path), "a.example")
    assert out["records"][0]["t"] == naive("2026-11-23 05:00:00") and out["since"] == naive("2026-11-23 05:00:00")


def test_stats_one_second_left_and_rounding(bl, tmp_path):
    i = inst(bl, tmp_path)
    out = asyncio.run(bl._fetch_stats(stats_api((200, {"enabled": False, "autoEnableInSec": 1}),
                                                 (200, {"summary": {"queries": 3, "blocked": 1}})).client, i))
    assert out["block_timer"] == 1 and out["percent"] == 33.3


def test_likely_active_future_boundary(bl, tmp_path):
    now = time.time()
    a = write(tmp_path / "2026-11-22_ALL.log", "x", mtime=now - 100)
    b = write(tmp_path / "2026-11-30_ALL.log", "x", mtime=now + 60.5)
    with patch.object(bl.time, "time", return_value=now):
        assert bl._likely_active({a: 1, b: 1}) == a


def test_broadcast_drops_a_full_client(bl, tmp_path):
    i = inst(bl, tmp_path)
    full, ok = asyncio.Queue(maxsize=1), asyncio.Queue()
    full.put_nowait("old")
    i.ws_clients |= {full, ok}
    asyncio.run(bl._broadcast(i, [{"domain": "a"}]))
    assert i.ws_clients == {ok} and full.get_nowait() is None and ok.get_nowait() == '[{"domain": "a"}]'
