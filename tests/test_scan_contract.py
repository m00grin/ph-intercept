"""Exact contracts for each provider's scan: the requests it sends (path, params, headers,
timeouts) and the result it builds, field by field. Written from the mutmut survivors of
2026-11-24: the parser tests checked the interesting fields, these pin all of them."""
import asyncio
import importlib
import os
import sys
from unittest.mock import patch

import httpx


def fresh(name: str, **env):
    for m in [k for k in sys.modules if k == "app" or k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=False):
        return importlib.import_module(name)


def recorder(handler):
    """A client whose own timeout (1 s) differs from every timeout the code sets, so a
    dropped timeout= argument shows up."""
    seen = []

    def wrapped(r):
        seen.append(r)
        return handler(r)
    return httpx.AsyncClient(transport=httpx.MockTransport(wrapped), timeout=1.0), seen


def timeout_of(r):
    return r.extensions["timeout"]["read"]


# ── Pi-hole ───────────────────────────────────────────────────────────────────

PH_BASE = "http://p.test/api"


def _ph_auth(log):
    async def ok(c):
        log.append(c)
        return True
    return ok


def _ph_queries(queries, **extra):
    return httpx.Response(200, json={"queries": queries, **extra})


def test_pihole_scan_requests_exactly():
    ph = fresh("core.pihole")
    cnames = ["c1.example", "c2.example", "c3.example", "c4.example"]

    def handler(r):
        if r.url.path == "/api/queries":
            return _ph_queries([{"time": 1.0, "status": "GRAVITY_CNAME", "domain": "a/b.example", "cname": c}
                                for c in cnames + ["c1.example"]])
        return httpx.Response(200, json={"search": {}})
    c, seen = recorder(handler)
    asyncio.run(ph._scan(c, "a/b.example", PH_BASE, _ph_auth([]), lambda: "S1", _ph_auth([])))
    first = {r.url.raw_path.decode().split("?")[0]: r for r in seen[:2]}
    q = first["/api/queries"]
    assert dict(q.url.params) == {"domain": "a/b.example", "length": "200"}
    s = first["/api/search/a%2Fb.example"]
    assert dict(s.url.params) == {"partial": "false", "N": "20"}
    follow = seen[2:]
    assert [r.url.path for r in follow] == ["/api/search/c1.example", "/api/search/c2.example", "/api/search/c3.example"]
    for r in seen:
        assert r.headers["X-FTL-SID"] == "S1"
        assert timeout_of(r) == 5.0
    for r in follow:
        assert dict(r.url.params) == {"partial": "false", "N": "20"}


def test_pihole_scan_follow_quotes_the_cname():
    ph = fresh("core.pihole")

    def handler(r):
        if r.url.path == "/api/queries":
            return _ph_queries([{"time": 1.0, "status": "GRAVITY_CNAME", "domain": "a.example", "cname": "x/y.example"}])
        return httpx.Response(200, json={"search": {}})
    c, seen = recorder(handler)
    asyncio.run(ph._scan(c, "a.example", PH_BASE, _ph_auth([]), lambda: "", _ph_auth([])))
    assert seen[-1].url.raw_path.decode().startswith("/api/search/x%2Fy.example?")


def test_pihole_scan_without_a_session_sends_no_sid_header():
    ph = fresh("core.pihole")
    c, seen = recorder(lambda r: _ph_queries([]) if r.url.path == "/api/queries"
                       else httpx.Response(200, json={"search": {}}))
    asyncio.run(ph._scan(c, "a.example", PH_BASE, _ph_auth([]), lambda: "", _ph_auth([])))
    assert seen and all("X-FTL-SID" not in r.headers for r in seen)


def test_pihole_scan_builds_every_field():
    ph = fresh("core.pihole")

    def handler(r):
        if r.url.path == "/api/queries":
            return _ph_queries([
                {"time": 5.0, "status": "CACHE", "domain": "other.example", "client": {}},
                {"time": 10.0, "status": 2, "domain": "a.example", "upstream": "9.9.9.9#53",
                 "reply": {"time": 0.25}, "client": {"name": "pc", "ip": "10.0.0.1"}, "cname": "z.example"},
                {"time": 11.0, "status": "GRAVITY", "domain": "a.example", "upstream": None,
                 "reply": "nope", "client": "10.0.0.9", "cname": None},
                {"time": 12.0, "status": "CACHE", "domain": "a.example", "client": {"ip": "10.0.0.2"}},
                {"time": 13.0, "status": "CACHE", "domain": "a.example", "client": {}},
            ], recordsFiltered=4, earliest_timestamp=3.0)
        return httpx.Response(200, json={"search": {}})
    c, _ = recorder(handler)
    raw = asyncio.run(ph._scan(c, "a.example", PH_BASE, _ph_auth([]), lambda: "", _ph_auth([])))
    assert raw == {
        "records": [
            {"t": 10.0, "kind": "upstream", "client": "pc", "upstream": "9.9.9.9#53", "ms": 250.0, "cname": "z.example"},
            {"t": 11.0, "kind": "blocked", "client": "10.0.0.9", "upstream": "", "ms": None, "cname": ""},
            {"t": 12.0, "kind": "cache", "client": "10.0.0.2", "upstream": "", "ms": None, "cname": ""},
            {"t": 13.0, "kind": "cache", "client": "", "upstream": "", "ms": None, "cname": ""},
        ],
        "total": 4, "since": 3.0, "matches": [],
    }


def test_pihole_scan_keeps_the_name_match_and_adds_cname_matches():
    ph = fresh("core.pihole")

    def handler(r):
        if r.url.path == "/api/queries":
            return _ph_queries([{"time": 1.0, "status": "GRAVITY_CNAME", "domain": "a.example", "cname": "t.example"}])
        if r.url.path == "/api/search/a.example":
            return httpx.Response(200, json={"search": {"domains": [{"domain": "a.example", "type": "deny"}]}})
        return httpx.Response(200, json={"search": {"gravity": [{"domain": "t.example", "type": "block", "address": "L"}]}})
    c, _ = recorder(handler)
    raw = asyncio.run(ph._scan(c, "a.example", PH_BASE, _ph_auth([]), lambda: "", _ph_auth([])))
    assert raw["matches"] == [
        {"allow": False, "mine": True, "label": "Your denylist", "pattern": "a.example", "comment": ""},
        {"allow": False, "url": "L", "pattern": "t.example", "comment": "", "cname": "t.example"},
    ]


def test_pihole_scan_ignores_a_failed_cname_lookup():
    ph = fresh("core.pihole")

    def handler(r):
        if r.url.path == "/api/queries":
            return _ph_queries([{"time": 1.0, "status": "GRAVITY_CNAME", "domain": "a.example", "cname": "t.example"}])
        if r.url.path == "/api/search/t.example":
            return httpx.Response(500, json={"search": {"gravity": [{"domain": "t.example", "type": "block"}]}})
        return httpx.Response(200, json={"search": {}})
    c, _ = recorder(handler)
    raw = asyncio.run(ph._scan(c, "a.example", PH_BASE, _ph_auth([]), lambda: "", _ph_auth([])))
    assert raw["matches"] == []


def test_pihole_scan_errors_exactly():
    ph = fresh("core.pihole")
    c, seen = recorder(lambda r: _ph_queries([]))
    used = []

    async def no(cl):
        used.append(cl)
        return False
    assert asyncio.run(ph._scan(c, "a.example", PH_BASE, no, lambda: "", no)) == {"error": "not signed in to Pi-hole"}
    assert used == [c] and seen == []

    def down(r):
        raise httpx.ConnectError("down")
    c2, _ = recorder(down)
    assert asyncio.run(ph._scan(c2, "a.example", PH_BASE, _ph_auth([]), lambda: "", _ph_auth([]))) == \
        {"error": "Pi-hole unreachable"}

    dropped = []
    c3, _ = recorder(lambda r: httpx.Response(401 if r.url.path == "/api/queries" else 200, json={}))
    assert asyncio.run(ph._scan(c3, "a.example", PH_BASE, _ph_auth([]), lambda: "", _ph_auth(dropped))) == \
        {"error": "session expired, try again"}
    assert dropped == [c3]


def test_pihole_scan_and_scan_p2_pass_their_own_instance():
    ph = fresh("core.pihole", BLOCKER2_URL="http://p2.test", BLOCKER2_PASSWORD="x")
    calls = []

    async def fake(http_client, domain, base, ensure_auth, sid, drop):
        calls.append((http_client, domain, base, ensure_auth, sid(), drop))
        return {"ok": base}
    ph._pihole_sid, ph._p2_pihole_sid = "S1", "S2"
    with patch.object(ph, "_scan", fake):
        assert asyncio.run(ph.scan("C", "a.example")) == {"ok": ph.PIHOLE_BASE}
        assert asyncio.run(ph.scan_p2("C", "b.example")) == {"ok": ph.PIHOLE2_URL}
    assert calls == [
        ("C", "a.example", ph.PIHOLE_BASE, ph._pihole_ensure_auth, "S1", ph._pihole_drop_session),
        ("C", "b.example", ph.PIHOLE2_URL, ph._p2_ensure_auth, "S2", ph._p2_drop_session),
    ]


# ── AdGuard Home ──────────────────────────────────────────────────────────────

AG_BASE = "http://ag.test/control"


class TagAuth(httpx.Auth):
    def auth_flow(self, request):
        request.headers["X-Test-Auth"] = "yes"
        yield request


def _ag_row(name="a.example", **kw):
    row = {"question": {"name": name}, "time": "2026-11-23T05:00:00.5Z", "reason": "NotFilteredNotFound"}
    row.update(kw)
    return row


def _ag(handler_map):
    def handler(r):
        part = r.url.path.rsplit("/control/", 1)[1]
        return handler_map.get(part, lambda r: httpx.Response(200, json={}))(r)
    return handler


def _ag_scan(ag, handler, domain="a.example"):
    c, seen = recorder(handler)
    return asyncio.run(ag._scan(c, AG_BASE, TagAuth(), domain)), seen


def test_adguard_scan_requests_exactly():
    ag = fresh("core.adguard")
    raw, seen = _ag_scan(ag, _ag({}))
    by = {r.url.path: r for r in seen}
    assert dict(by["/control/querylog"].url.params) == {"search": "a.example", "limit": "200"}
    assert dict(by["/control/filtering/check_host"].url.params) == {"name": "a.example"}
    assert dict(by["/control/filtering/status"].url.params) == {}
    for r in seen:
        assert r.headers["X-Test-Auth"] == "yes" and timeout_of(r) == 5.0


def test_adguard_scan_errors_exactly():
    ag = fresh("core.adguard")

    def down(r):
        raise httpx.ConnectError("down")
    assert _ag_scan(ag, down)[0] == {"error": "AdGuard Home unreachable"}
    assert _ag_scan(ag, _ag({"querylog": lambda r: httpx.Response(401, json={})}))[0] == \
        {"error": "not signed in to AdGuard Home"}
    raw, _ = _ag_scan(ag, _ag({"querylog": lambda r: httpx.Response(402, json={"data": []})}))
    assert "error" not in raw


def test_adguard_scan_builds_every_record_field():
    ag = fresh("core.adguard")
    rows = [
        _ag_row("other.example"),
        _ag_row("A.Example.", upstream="9.9.9.9:53", elapsedMs="1.5", client="10.0.0.1", client_info={"name": "pc"}),
        _ag_row(cached=True, upstream="9.9.9.9:53", elapsedMs="x", client="10.0.0.2"),
        _ag_row(reason="FilteredBlackList", upstream="1.1.1.1:53", client_info={}, time="bad"),
        _ag_row(upstream=None),
        {"question": {}, "time": "2026-11-23T04:00:00Z"},
        {"time": "2026-11-23T03:00:00Z"},
        {"question": {"name": ".a.example"}},
        {},
    ]
    raw, _ = _ag_scan(ag, _ag({"querylog": lambda r: httpx.Response(200, json={"data": rows})}))
    t = ag._parse_time("2026-11-23T05:00:00.5Z")
    assert raw["records"] == [
        {"t": t, "kind": "upstream", "client": "pc", "upstream": "9.9.9.9:53", "ms": 1.5},
        {"t": t, "kind": "cache", "client": "10.0.0.2", "upstream": "", "ms": None},
        {"t": 0.0, "kind": "blocked", "client": "", "upstream": "", "ms": None},
        {"t": t, "kind": "upstream", "client": "", "upstream": "", "ms": None},
    ]
    assert raw["total"] == 4 and raw["more"] is False
    assert raw["since"] == ag._parse_time("2026-11-23T03:00:00Z")


def test_adguard_scan_reasonless_rows_are_answered_upstream():
    ag = fresh("core.adguard")
    row = {"question": {"name": "a.example"}, "time": "2026-11-23T05:00:00Z"}
    raw, _ = _ag_scan(ag, _ag({"querylog": lambda r: httpx.Response(200, json={"data": [row]})}))
    assert raw["records"][0]["kind"] == "upstream"


def test_adguard_scan_a_full_page_has_no_total_and_no_times_no_since():
    ag = fresh("core.adguard")
    rows = [_ag_row(time="") for _ in range(200)]
    raw, _ = _ag_scan(ag, _ag({"querylog": lambda r: httpx.Response(200, json={"data": rows})}))
    assert raw["total"] is None and raw["more"] is True and raw["since"] is None


def test_adguard_scan_matches_from_check_host_and_list_names():
    ag = fresh("core.adguard")
    status = {"filters": [{"id": 2, "name": "Big list", "url": "https://l/2"}, {"id": 3, "url": "https://l/3"}],
              "whitelist_filters": [{"id": 4, "name": "Allow list", "url": "https://l/4"}, {"id": 5}]}
    check = {"reason": "FilteredBlackList", "rules": [
        {"filter_list_id": 0, "text": "||a.example^"}, {"filter_list_id": 0, "text": "@@||a.example^"},
        {"filter_list_id": 2, "text": "||example^"}, {"filter_list_id": 3, "text": "||x^"},
        {"filter_list_id": 4, "text": "@@||y^"}, {"filter_list_id": 5, "text": "z"}, {"filter_list_id": 9},
    ]}
    raw, _ = _ag_scan(ag, _ag({"filtering/check_host": lambda r: httpx.Response(200, json=check),
                               "filtering/status": lambda r: httpx.Response(200, json=status)}))
    assert raw["matches"] == [
        {"allow": False, "mine": True, "pattern": "||a.example^", "label": "Your custom rule"},
        {"allow": True, "mine": True, "pattern": "@@||a.example^", "label": "Your custom rule (allow)"},
        {"allow": False, "label": "Big list", "url": "", "pattern": "||example^"},
        {"allow": False, "label": "", "url": "https://l/3", "pattern": "||x^"},
        {"allow": True, "label": "Allow list", "url": "", "pattern": "@@||y^"},
        {"allow": False, "label": "", "url": "", "pattern": "z"},
        {"allow": False, "label": "", "url": "", "pattern": ""},
    ]


def test_adguard_scan_failed_side_lookups_add_nothing():
    ag = fresh("core.adguard")
    check = {"reason": "FilteredBlackList", "rules": [{"filter_list_id": 2, "text": "r"}]}
    raw, _ = _ag_scan(ag, _ag({"filtering/check_host": lambda r: httpx.Response(500, json=check),
                               "filtering/status": lambda r: httpx.Response(500, json={"filters": [{"id": 2, "name": "N"}]})}))
    assert raw["matches"] == []
    raw, _ = _ag_scan(ag, _ag({"filtering/check_host": lambda r: httpx.Response(200, json=check),
                               "filtering/status": lambda r: httpx.Response(500, json={"filters": [{"id": 2, "name": "N"}]})}))
    assert raw["matches"] == [{"allow": False, "label": "", "url": "", "pattern": "r"}]


def test_adguard_scan_allow_reason_marks_every_rule_allowed():
    ag = fresh("core.adguard")
    check = {"reason": "NotFilteredWhiteList", "rules": [{"filter_list_id": 0, "text": "||a.example^"}]}
    raw, _ = _ag_scan(ag, _ag({"filtering/check_host": lambda r: httpx.Response(200, json=check)}))
    assert raw["matches"] == [{"allow": True, "mine": True, "pattern": "||a.example^", "label": "Your custom rule (allow)"}]


def test_adguard_scan_service_and_special_reasons():
    ag = fresh("core.adguard")

    def run(check):
        return _ag_scan(ag, _ag({"filtering/check_host": lambda r: httpx.Response(200, json=check)}))[0]["matches"]
    assert run({"reason": "FilteredBlockedService", "service_name": "TikTok"}) == [{"label": "Blocked service: TikTok"}]
    assert run({"reason": "FilteredBlockedService"}) == [{"label": "Blocked service: ?"}]
    assert run({"reason": "FilteredParental"}) == [{"label": "Parental control"}]
    assert run({}) == []


def test_adguard_scan_falls_back_to_log_rules_only_for_this_domain_s_blocked_rows():
    ag = fresh("core.adguard")
    rows = [
        _ag_row("other.example", reason="FilteredBlackList", rules=[{"filter_list_id": 0, "text": "other"}]),
        _ag_row(reason="NotFilteredNotFound", rules=[{"filter_list_id": 0, "text": "not-blocked"}]),
        _ag_row("A.example.", reason="FilteredBlackList", rules=[{"filter_list_id": 0, "text": "r1"},
                                                                {"filter_list_id": 2, "text": "r1"}]),
        _ag_row(reason="FilteredBlackList", rules=[{"filter_list_id": 0, "text": "r1"}, {"filter_list_id": 0, "text": "r2"}]),
        {"question": {}, "reason": "FilteredBlackList", "rules": [{"filter_list_id": 0, "text": "nameless"}]},
    ]
    raw, _ = _ag_scan(ag, _ag({"querylog": lambda r: httpx.Response(200, json={"data": rows}),
                               "filtering/check_host": lambda r: httpx.Response(200, json={"reason": "NotFilteredNotFound"})}))
    assert [(m.get("mine"), m["pattern"]) for m in raw["matches"]] == [(True, "r1"), (None, "r1"), (True, "r2")]


def test_adguard_scan_and_scan_p2_pass_their_own_instance():
    ag = fresh("core.adguard", BLOCKER2_URL="http://ag2.test", BLOCKER2_PASSWORD="x")
    calls = []

    async def fake(http_client, base, auth, domain):
        calls.append((http_client, base, auth, domain))
        return {"ok": base}
    with patch.object(ag, "_scan", fake):
        assert asyncio.run(ag.scan("C", "a.example")) == {"ok": ag.ADGUARD_BASE}
        assert asyncio.run(ag.scan_p2("C", "b.example")) == {"ok": ag.ADGUARD2_BASE}
    assert calls == [("C", ag.ADGUARD_BASE, ag._p1_auth(), "a.example"), ("C", ag.ADGUARD2_BASE, ag._p2_auth(), "b.example")]
