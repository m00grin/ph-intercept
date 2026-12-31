"""Target scan: the shared layer (validation, shared lookups, summary, redaction)
and each provider's parser, fed the response shapes captured from real Pi-hole
2026.11.0, AdGuard Home v1.0.0, Technitium 15.6.2, and Blocky v0.37.0."""
import asyncio
import importlib
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from starlette.testclient import TestClient


def fresh(name: str, **env):
    for m in [k for k in sys.modules if k == "app" or k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=False):
        return importlib.import_module(name)


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# ── Shared layer ──────────────────────────────────────────────────────────────

def test_summary_counts_and_tallies():
    scan = fresh("core.scan")
    now = time.time()
    raw = {"records": [
        {"t": now - 30, "kind": "blocked", "client": "pc"},
        {"t": now - 10, "kind": "cache", "client": "pc", "upstream": ""},
        {"t": now - 5, "kind": "upstream", "client": "tv", "upstream": "1.1.1.1", "ms": 4.0, "cname": "edge.x"},
        {"t": now - 1, "kind": "upstream", "client": "tv", "upstream": "1.1.1.1", "ms": 6.0},
    ], "total": 40, "since": now - 3600, "matches": [{"label": "L", "allow": False}]}
    out = scan.summarize(raw)
    q = out["queries"]
    assert (q["total"], q["sampled"], q["blocked"], q["cache"], q["upstream"]) == (40, 4, 1, 1, 2)
    assert q["last"] == now - 1 and q["reply_ms"] == 5.0
    assert q["upstreams"] == [["1.1.1.1", 2]] and q["cnames"] == [["edge.x", 1]]
    assert q["clients"] == [["pc", 2], ["tv", 2]] and q["client_count"] == 2
    assert out["matches"] == [{"label": "L", "url": "", "pattern": "", "comment": "", "note": "", "cname": "",
                               "allow": False, "mine": False}]
    assert "hidden" not in out


def test_reply_time_is_the_upstreams_alone():
    """199 cached answers and one real lookup read as 0.05 ms: cache hits hid the upstream's speed."""
    scan = fresh("core.scan")
    cached = [{"t": 1.0, "kind": "cache", "ms": 0.03}] * 199
    fast = [{"t": 1.0, "kind": "blocked", "ms": 0.01}]
    summary = lambda recs: scan.summarize({"records": recs})["queries"]["reply_ms"]
    assert summary(cached + fast + [{"t": 2.0, "kind": "upstream", "ms": 4.99}]) == 4.99
    assert summary(cached + fast) is None


def test_reply_time_near_the_float_limit_is_dropped_not_inf():
    """Found by the Technitium fuzzer: three replies near the float limit averaged to inf, and the
    scan couldn't be sent as JSON. The average is left out instead."""
    import json
    scan = fresh("core.scan")
    big = 1.7976931348623157e308
    out = scan.summarize({"records": [{"t": 1.0, "kind": "upstream", "ms": big} for _ in range(3)]})
    assert out["queries"]["reply_ms"] is None
    json.dumps(out, allow_nan=False)
    assert scan.summarize({"records": [{"t": 1.0, "kind": "upstream", "ms": big}] * 2})["queries"]["reply_ms"] == round(big, 2)


def test_total_falls_back_to_the_sample_and_errors_pass_through():
    scan = fresh("core.scan")
    assert scan.summarize({"records": [{"kind": "cache"}]})["queries"]["total"] == 1
    assert scan.summarize({"error": "nope"}) == {"error": "nope"}


def test_hide_client_keeps_only_the_device_count():
    scan = fresh("core.scan", HIDE_CLIENT="true", HIDE_DOMAIN="false")
    full = scan.summarize({"records": [{"kind": "cache", "client": "kids-laptop"}]})
    out = scan.view(full)
    assert out["queries"]["clients"] == [] and out["queries"]["client_count"] == 1
    assert "kids-laptop" not in repr(out)
    # An ADMIN_KEY browser gets the full result; the shared cached copy is never changed.
    assert scan.view(full, admin=True)["queries"]["clients"] == [["kids-laptop", 1]]


def test_hide_domain_strips_patterns_comments_and_cnames():
    scan = fresh("core.scan", HIDE_DOMAIN="true", HIDE_CLIENT="false")
    full = scan.summarize({"records": [{"kind": "upstream", "cname": "secret.cdn"}],
                           "matches": [{"label": "Your denylist", "pattern": "secret.example", "comment": "about secret"}]})
    out = scan.view(full)
    assert out["hidden"] is True and out["queries"]["cnames"] == []
    assert "secret" not in repr(out)
    assert "hidden" not in scan.view(full, admin=True) and "secret" in repr(full)


def test_domains_are_validated():
    scan = fresh("core.scan", HIDE_DOMAIN="false")
    assert scan.resolve("ads.example.com") == "ads.example.com"
    for bad in ("", "a/b", "a b", "x" * 254, "../etc", "a?b=c"):
        assert scan.resolve(bad) is None, bad


def test_hide_domain_takes_only_tokens_the_server_issued():
    scan = fresh("core.scan", HIDE_DOMAIN="true")
    redact = sys.modules["core.redact"]
    token = redact.public_domain("tracker.example")
    assert token != "tracker.example" and scan.resolve(token) == "tracker.example"
    assert scan.resolve("tracker.example") is None
    assert scan.resolve("0123456789abcdef") is None


def test_token_memory_is_bounded():
    fresh("core.scan", HIDE_DOMAIN="true")
    redact = sys.modules["core.redact"]
    first = redact.public_domain("d0.example")
    for i in range(1, redact._RECENT_MAX + 10):
        redact.public_domain(f"d{i}.example")
    assert len(redact._recent) == redact._RECENT_MAX and redact.real_domain(first) is None


def test_one_lookup_is_shared_between_tabs_and_repeat_clicks():
    scan = fresh("core.scan", HIDE_DOMAIN="false")
    calls = []

    async def fetch(_c, domain):
        calls.append(domain)
        await asyncio.sleep(0.01)
        return {"records": []}

    async def go():
        a, b = await asyncio.gather(scan.scan(1, fetch, None, "x.example"), scan.scan(1, fetch, None, "X.example"))
        c = await scan.scan(1, fetch, None, "x.example")
        await scan.scan(2, fetch, None, "x.example")   # the other side is its own ad-blocker
        return a, b, c
    a, b, c = asyncio.run(go())
    assert calls == ["x.example", "x.example"] and a == b == c


def test_a_failing_provider_answers_with_an_error_not_a_crash():
    scan = fresh("core.scan", HIDE_DOMAIN="false")

    async def boom(_c, _d):
        raise RuntimeError("ad-blocker exploded")
    out = asyncio.run(scan.scan(1, boom, None, "x.example"))
    assert out == {"error": "scan failed"}
    assert asyncio.run(scan.scan(1, boom, None, "a/b")) == {"error": "bad domain"}


# ── Routes ────────────────────────────────────────────────────────────────────

def test_read_only_turns_scan_off_on_both_sides(tmp_path):
    from tests.test_http_surface import build
    app = build(tmp_path, READ_ONLY="true")
    with TestClient(app.app) as c:
        for path in ("/api/pihole/scan", "/api/pihole2/scan"):
            r = c.get(path, params={"domain": "example.com"})
            assert r.status_code == 403 and r.json() == {"error": "scan is off in read-only mode"}


def test_a_bad_domain_is_refused_before_any_lookup(tmp_path):
    from tests.test_http_surface import build
    app = build(tmp_path)
    with TestClient(app.app) as c:
        r = c.get("/api/pihole/scan", params={"domain": "a/b"})
        assert r.status_code == 400 and r.json() == {"error": "bad domain"}


def test_scan_page_wiring():
    page = Path("templates/index.html").read_text()
    assert "/static/js/scan.js" in page and "/static/css/scan.css" in page
    js = Path("static/js/scan.js").read_text()
    assert "innerHTML" not in js   # everything goes in as text


# ── Providers ─────────────────────────────────────────────────────────────────

def test_pihole_parser():
    ph = fresh("core.pihole")

    def handler(r):
        if r.url.path == "/api/queries":
            assert r.url.params["domain"] == "ads.example" and r.url.params["length"] == "200"
            return httpx.Response(200, json={"recordsFiltered": 812, "earliest_timestamp": 1000.0, "queries": [
                {"time": 2000.0, "status": "GRAVITY", "domain": "ads.example", "upstream": None,
                 "reply": {"type": "IP", "time": 2e-05}, "client": {"ip": "192.168.1.5", "name": "pc"}, "cname": None},
                {"time": 2001.0, "status": "FORWARDED", "domain": "ads.example", "upstream": "1.1.1.1#53",
                 "reply": {"type": "IP", "time": 0.004}, "client": {"ip": "192.168.1.6", "name": None}, "cname": "cdn.x"},
                {"time": 2002.0, "status": "CACHE", "domain": "other.example", "client": {}},
            ]})
        assert r.url.path == "/api/search/ads.example" and r.url.params["partial"] == "false"
        return httpx.Response(200, json={"search": {
            "domains": [{"domain": "ads.example", "type": "allow", "kind": "exact", "comment": "work", "enabled": True},
                        {"domain": "(^|\\.)ads", "type": "deny", "kind": "regex", "comment": None, "enabled": False}],
            "gravity": [{"domain": "||example^", "type": "block", "address": "https://lists.test/a.txt", "enabled": True}],
        }})

    async def ok(_c):
        return True

    async def drop(_c):
        pass
    raw = asyncio.run(ph._scan(client(handler), "ads.example", "http://p.test/api", ok, lambda: "sid", drop))
    assert raw["total"] == 812 and raw["since"] == 1000.0
    assert [r["kind"] for r in raw["records"]] == ["blocked", "upstream"]
    assert raw["records"][1]["client"] == "192.168.1.6" and raw["records"][1]["ms"] == 4.0
    assert raw["records"][1]["cname"] == "cdn.x"
    assert raw["matches"] == [
        {"allow": True, "mine": True, "label": "Your allowlist", "pattern": "ads.example", "comment": "work"},
        {"allow": False, "url": "https://lists.test/a.txt", "pattern": "||example^", "comment": ""},
    ]


def test_pihole_expired_session_is_dropped():
    ph = fresh("core.pihole")
    dropped = []

    async def ok(_c):
        return True

    async def drop(_c):
        dropped.append(1)
    raw = asyncio.run(ph._scan(client(lambda r: httpx.Response(401, json={})), "a.example",
                               "http://p.test/api", ok, lambda: "sid", drop))
    assert raw == {"error": "session expired, try again"} and dropped == [1]


AG_ITEM = {"cached": False, "client": "10.0.0.2", "client_info": {"name": "tv"}, "elapsedMs": "0.5",
           "question": {"name": "blocked.example", "type": "A"}, "reason": "FilteredBlackList",
           "rules": [{"filter_list_id": 0, "text": "||blocked.example^"}], "time": "2026-11-23T05:59:26.585832372Z",
           "upstream": ""}


def test_adguard_parser_and_list_names():
    ag = fresh("core.adguard")

    def handler(r):
        if r.url.path == "/control/querylog":
            assert r.url.params["search"] == "blocked.example"
            sub = {**AG_ITEM, "question": {"name": "sub.blocked.example"}}
            return httpx.Response(200, json={"data": [AG_ITEM, sub, {**AG_ITEM, "reason": "NotFilteredNotFound", "cached": True}]})
        if r.url.path == "/control/filtering/check_host":
            return httpx.Response(200, json={"reason": "FilteredBlackList", "rules": [
                {"filter_list_id": 0, "text": "||blocked.example^"}, {"filter_list_id": 2, "text": "||example^"}]})
        return httpx.Response(200, json={"filters": [{"id": 2, "name": "AdAway Default Blocklist", "url": "https://a.test/l"}],
                                         "whitelist_filters": []})
    raw = asyncio.run(ag._scan(client(handler), "http://ag.test/control", None, "blocked.example"))
    assert [r["kind"] for r in raw["records"]] == ["blocked", "cache"]   # the subdomain row is not this domain
    assert raw["total"] == 2 and raw["more"] is False and raw["since"]
    assert raw["records"][0]["client"] == "tv" and raw["records"][0]["ms"] == 0.5
    assert raw["matches"] == [
        {"allow": False, "mine": True, "pattern": "||blocked.example^", "label": "Your custom rule"},
        {"allow": False, "label": "AdAway Default Blocklist", "url": "", "pattern": "||example^"},
    ]


def test_adguard_full_page_means_more_and_allow_rules_and_services():
    ag = fresh("core.adguard")

    def handler(r):
        if r.url.path == "/control/querylog":
            return httpx.Response(200, json={"data": [AG_ITEM] * 200})
        if r.url.path == "/control/filtering/check_host":
            return httpx.Response(200, json={"reason": "NotFilteredWhiteList", "rules": [{"filter_list_id": 0, "text": "@@||blocked.example^"}]})
        return httpx.Response(200, json={"filters": [], "whitelist_filters": []})
    raw = asyncio.run(ag._scan(client(handler), "http://ag.test/control", None, "blocked.example"))
    assert raw["more"] is True and raw["total"] is None
    assert raw["matches"] == [{"allow": True, "mine": True, "pattern": "@@||blocked.example^", "label": "Your custom rule (allow)"}]

    def service(r):
        if r.url.path == "/control/filtering/check_host":
            return httpx.Response(200, json={"reason": "FilteredBlockedService", "service_name": "tiktok", "rules": []})
        return httpx.Response(200, json={"data": [], "filters": []})
    raw = asyncio.run(ag._scan(client(service), "http://ag.test/control", None, "tiktok.com"))
    assert raw["matches"] == [{"label": "Blocked service: tiktok"}]


def test_technitium_parser_zones_and_lists():
    te = fresh("core.technitium")
    inst = te._p1
    inst.base, inst.token = "http://te.test", "t"

    def handler(r):
        p = r.url.path
        if p == "/api/logs/query":
            if r.url.params.get("qname"):
                return httpx.Response(200, json={"status": "ok", "response": {"totalEntries": 85, "entries": [
                    {"timestamp": "2026-11-23T05:59:24.9802814Z", "clientIpAddress": "10.0.0.2", "responseType": "Blocked", "qname": "ads.x.example"},
                    {"timestamp": "2026-11-23T05:59:25.1Z", "clientIpAddress": "10.0.0.3", "responseType": "Recursive",
                     "responseRtt": 7.5, "answer": "CNAME edge.cdn.test., A 1.2.3.4", "qname": "ads.x.example"},
                ]}})
            return httpx.Response(200, json={"status": "ok", "response": {"entries": [{"timestamp": "2026-11-22T00:00:00Z"}]}})
        if p == "/api/blocked/list":
            d = r.url.params["domain"]
            recs = [{"name": "x.example", "type": "NS"}] if d == "x.example" else []
            return httpx.Response(200, json={"status": "ok", "response": {"records": recs}})
        if p == "/api/allowed/list":
            return httpx.Response(200, json={"status": "ok", "response": {"records": []}})
        raise AssertionError(p)
    raw = asyncio.run(te._scan(client(handler), inst, "ads.x.example"))
    assert raw["total"] == 85 and raw["since"] == te._iso_time("2026-11-22T00:00:00Z")
    assert [r["kind"] for r in raw["records"]] == ["blocked", "upstream"]
    assert raw["records"][1]["ms"] == 7.5 and raw["records"][1]["cname"] == "edge.cdn.test"
    assert raw["matches"] == [{"mine": True, "label": "Your blocked zone", "pattern": "x.example"}]


def test_technitium_block_list_hit_says_it_cannot_name_the_list():
    te = fresh("core.technitium")
    inst = te._p1
    inst.base, inst.token = "http://te.test", "t"

    def handler(r):
        p = r.url.path
        if p == "/api/logs/query":
            return httpx.Response(200, json={"status": "ok", "response": {"totalEntries": 1, "entries": [
                {"timestamp": "2026-11-23T05:59:24Z", "responseType": "Blocked"}]}})
        if p == "/api/settings/get":
            return httpx.Response(200, json={"status": "ok", "response": {"blockListUrls": ["https://a.test/1", "https://a.test/2"]}})
        return httpx.Response(200, json={"status": "ok", "response": {"records": []}})
    raw = asyncio.run(te._scan(client(handler), inst, "ads.example"))
    assert raw["matches"] == [{"label": "One of your 2 block lists", "note": "Technitium doesn't say which list", "url": ""}]


def test_technitium_without_its_query_log_app_says_so():
    te = fresh("core.technitium")
    inst = te._p1
    inst.base, inst.token = "http://te.test", "t"
    raw = asyncio.run(te._scan(client(lambda r: httpx.Response(200, json={"status": "error", "errorMessage": "no app"})),
                               inst, "a.example"))
    assert raw == {"error": "Technitium query log unavailable"}


def test_blocky_log_search_with_zone_offset(tmp_path):
    bl = fresh("core.blocky")
    inst = bl._p1
    inst.log_dir = str(tmp_path)
    rows = [
        "2026-11-23 00:23:25\t10.0.0.2\tpc\t0\tBLOCKED (ads: blocked.example)\tblocked.example.\tA (0.0.0.0)\tNOERROR\tBLOCKED\tA\th",
        "2026-11-23 00:23:26\t10.0.0.2\tpc\t6\tRESOLVED (tcp+udp:1.1.1.1)\tmozilla.org.\tA (1.2.3.4)\tNOERROR\tRESOLVED\tA\th",
        "2026-11-23 00:23:27\t10.0.0.3\tnone\t0\tBLOCKED (ads,trackers)\tBLOCKED.example.\tA (0.0.0.0)\tNOERROR\tBLOCKED\tA\th",
        "2026-11-23 00:23:28\t10.0.0.3\t\t5\tRESOLVED (tcp+udp:9.9.9.9)\tnotblocked.example.\tA (1.2.3.4)\tNOERROR\tRESOLVED\tA\th",
    ]
    path = tmp_path / "2026-11-23_ALL.log"
    path.write_text("\n".join(rows) + "\n")
    last_written = bl._naive_time("2026-11-23 00:23:28") + 8 * 3600   # the log's clock is UTC-8
    os.utime(path, (last_written, last_written))
    raw = bl._scan_files(inst, "blocked.example")
    assert raw["total"] == 2
    assert [r["client"] for r in raw["records"]] == ["10.0.0.3", "pc"]   # newest first
    assert raw["records"][1]["t"] == bl._naive_time("2026-11-23 00:23:25") + 8 * 3600
    assert raw["since"] == bl._naive_time("2026-11-23 00:23:25") + 8 * 3600
    assert raw["matches"] == [{"label": "Denylist group: ads"}, {"label": "Denylist group: trackers"}]
    up = bl._scan_files(inst, "mozilla.org")
    assert up["records"][0]["upstream"] == "1.1.1.1" and up["records"][0]["ms"] == 6.0 and up["matches"] == []


def test_blocky_never_echoes_a_domain_out_of_the_reason(tmp_path):
    bl = fresh("core.blocky")
    inst = bl._p1
    inst.log_dir = str(tmp_path)
    (tmp_path / "2026-11-23_ALL.log").write_text(
        "2026-11-23 00:23:25\t1.2.3.4\tpc\t0\tBLOCKED (secret.example)\tx.example.\tA\tNOERROR\tBLOCKED\tA\th\n")
    assert bl._scan_files(inst, "x.example")["matches"] == []


def test_blocky_reads_a_bounded_tail(tmp_path):
    bl = fresh("core.blocky")
    inst = bl._p1
    inst.log_dir = str(tmp_path)
    line = "2026-11-23 00:00:00\t1.2.3.4\tpc\t0\tCACHED\tbusy.example.\tA\tNOERROR\tCACHED\tA\th\n"
    (tmp_path / "2026-11-23_ALL.log").write_text(line * (bl._SCAN_BUDGET // len(line) + 500))
    raw = bl._scan_files(inst, "busy.example")
    assert raw["total"] <= bl._SCAN_BUDGET // len(line) + 1 and len(raw["records"]) == 200


def test_blocky_without_logs_reports_it(tmp_path):
    bl = fresh("core.blocky")
    inst = bl._p1
    inst.log_dir = str(tmp_path / "missing")
    assert bl._scan_files(inst, "x.example") == {"error": "Blocky query log not readable"}


def test_pihole_follows_a_cname_block_to_the_target_s_list():
    ph = fresh("core.pihole")
    searched = []

    def handler(r):
        if r.url.path == "/api/queries":
            return httpx.Response(200, json={"recordsFiltered": 2, "queries": [
                {"time": 1.0, "status": "GRAVITY_CNAME", "domain": "g.live.com", "cname": "g.msn.com", "client": {}},
                {"time": 2.0, "status": "FORWARDED", "domain": "g.live.com", "cname": None, "client": {}},
            ]})
        searched.append(r.url.path)
        if r.url.path == "/api/search/g.msn.com":
            return httpx.Response(200, json={"search": {"domains": [], "gravity": [
                {"domain": "g.msn.com", "type": "block", "address": "https://v.firebog.net/hosts/Easyprivacy.txt"}]}})
        return httpx.Response(200, json={"search": {"domains": [], "gravity": []}})

    async def ok(_c):
        return True
    raw = asyncio.run(ph._scan(client(handler), "g.live.com", "http://p.test/api", ok, lambda: "", ok))
    assert searched == ["/api/search/g.live.com", "/api/search/g.msn.com"]
    assert raw["matches"] == [{"allow": False, "url": "https://v.firebog.net/hosts/Easyprivacy.txt",
                               "pattern": "g.msn.com", "comment": "", "cname": "g.msn.com"}]


def test_pihole_does_not_chase_cnames_of_unblocked_queries():
    ph = fresh("core.pihole")
    searched = []

    def handler(r):
        if r.url.path == "/api/queries":
            return httpx.Response(200, json={"queries": [
                {"time": 1.0, "status": "FORWARDED", "domain": "a.example", "cname": "cdn.example", "client": {}}]})
        searched.append(r.url.path)
        return httpx.Response(200, json={"search": {}})

    async def ok(_c):
        return True
    asyncio.run(ph._scan(client(handler), "a.example", "http://p.test/api", ok, lambda: "", ok))
    assert searched == ["/api/search/a.example"]


def test_adguard_falls_back_to_rules_on_blocked_log_rows():
    ag = fresh("core.adguard")
    row = {**AG_ITEM, "question": {"name": "g.live.com"}, "rules": [{"filter_list_id": 2, "text": "||g.msn.com^"}]}

    def handler(r):
        if r.url.path == "/control/querylog":
            return httpx.Response(200, json={"data": [row, row]})
        if r.url.path == "/control/filtering/check_host":
            return httpx.Response(200, json={"reason": "NotFilteredNotFound", "rules": []})
        return httpx.Response(200, json={"filters": [{"id": 2, "name": "Easyprivacy", "url": "u"}]})
    raw = asyncio.run(ag._scan(client(handler), "http://ag.test/control", None, "g.live.com"))
    assert raw["matches"] == [{"allow": False, "label": "Easyprivacy", "url": "", "pattern": "||g.msn.com^"}]


def test_hide_domain_strips_the_cname_on_a_match():
    scan = fresh("core.scan", HIDE_DOMAIN="true")
    out = scan.view(scan.summarize({"records": [], "matches": [{"url": "https://l.test/x", "pattern": "g.msn.com", "cname": "g.msn.com"}]}))
    assert out["matches"][0]["cname"] == "" and "msn" not in repr(out)


def test_a_failure_is_not_kept_for_the_retry():
    scan = fresh("core.scan", HIDE_DOMAIN="false")
    answers = [{"error": "session expired, try again"}, {"records": []}]

    async def fetch(_c, _d):
        return answers.pop(0)

    async def go():
        first = await scan.scan(1, fetch, None, "x.example")
        second = await scan.scan(1, fetch, None, "x.example")
        return first, second
    first, second = asyncio.run(go())
    assert first == {"error": "session expired, try again"} and "queries" in second


def test_hidden_domains_scan_by_token_through_the_route(tmp_path):
    from tests.test_http_surface import build
    app = build(tmp_path, HIDE_DOMAIN="true")
    token = sys.modules["core.redact"].public_domain("tracker.example")
    with TestClient(app.app) as c:
        r = c.get("/api/pihole/scan", params={"domain": "tracker.example"})
        assert r.json() == {"error": "target no longer tracked"}
        r = c.get("/api/pihole/scan", params={"domain": token})
        assert r.status_code == 200 and "tracker" not in r.text


def test_scan_side_without_a_second_instance():
    app = fresh("app")
    r = asyncio.run(app._scan_side(type("R", (), {"query_params": {"domain": "a.example"}, "cookies": {}})(), None, None))
    assert r.status_code == 400 and b"not configured" in r.body


def _tech_recorder(responses):
    calls = []

    def handler(r):
        calls.append((r.url.path, r.url.params.get("domain")))
        if r.url.path == "/api/logs/query":
            return httpx.Response(200, json={"status": "ok", "response": {"totalEntries": len(responses), "entries": responses}})
        return httpx.Response(200, json={"status": "ok", "response": {"records": [], "blockListUrls": []}})
    return calls, handler


def test_technitium_checks_only_the_zone_that_explains_the_answer():
    te = fresh("core.technitium")
    inst = te._p1
    inst.base, inst.token = "http://te.test", "t"
    calls, handler = _tech_recorder([{"timestamp": "2026-11-23T05:59:24Z", "responseType": "Cached"}])
    asyncio.run(te._scan(client(handler), inst, "a.b.example"))
    zones = {p for p, _ in calls if p.endswith("/list")}
    assert zones == {"/api/allowed/list"}


def test_technitium_zone_walk_is_capped_and_keeps_the_exact_name():
    te = fresh("core.technitium")
    inst = te._p1
    inst.base, inst.token = "http://te.test", "t"
    deep = "a.b.c.d.e.f.g.h.example.com"
    calls, handler = _tech_recorder([{"timestamp": "2026-11-23T05:59:24Z", "responseType": "Blocked"}])
    asyncio.run(te._scan(client(handler), inst, deep))
    asked = [d for p, d in calls if p == "/api/blocked/list"]
    assert len(asked) == te._ZONE_DEPTH and deep in asked and "example.com" in asked
