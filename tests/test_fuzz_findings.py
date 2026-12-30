"""What fuzzing (tests/fuzz) found, one regression test each."""
import asyncio
import importlib
import json
import os
import sys
from unittest.mock import patch

import httpx
import pytest
from starlette.testclient import TestClient

from tests.test_http_surface import build


def _load(*names):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    env = {"RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle",
           "PIHOLE2_URL": "http://p2/api", "ADGUARD2_URL": "http://a2/control"}
    with patch.dict(os.environ, env, clear=True):
        return [importlib.import_module(n) for n in names]


ph, ag, bl, sc, S = _load("core.pihole", "core.adguard", "core.blocky", "core.scan", "core.settings")


class NoAuth(httpx.Auth):
    def auth_flow(self, request):
        yield request


def _adguard_tick(rows, wm):
    c = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": rows})))
    return asyncio.run(ag._poll_tick(c, "http://ag/control", NoAuth(), wm))


# AdGuard writes times in its own zone (-08:00 with TZ set) and the offset was dropped
@pytest.mark.parametrize("local, utc", [
    ("2026-12-01T21:04:24.324876553-08:00", "2026-12-02T05:04:24.324876Z"),
    ("2026-12-02T10:34:24.5+05:30", "2026-12-02T05:04:24.5Z"),
    ("2026-12-01T21:04:24-08:00", "2026-12-02T05:04:24Z"),   # a whole second: RFC3339Nano writes no fraction
])
def test_finding_adguard_time_keeps_its_offset(local, utc):
    assert ag._parse_time(local) == ag._parse_time(utc) != 0.0


def test_finding_adguard_feed_keeps_going_after_the_clocks_go_back():
    wm = ag._parse_time("2026-11-01T01:59:59.9-07:00")
    new_wm, events = _adguard_tick([{"time": "2026-11-01T01:00:00.5-08:00", "question": {"name": "a.example"}}], wm)
    assert [e["domain"] for e in events] == ["a.example"] and new_wm > wm


# One unbalanced [ or ] in a URL setting stopped the app at startup
@pytest.mark.parametrize("env", [{"PIHOLE_URL": "http://[pihole1.test/api"},
                                 {"BLOCKER2_URL": "http://adguard2.test]:3000"}])
def test_finding_bracket_in_a_url_never_stops_startup(env, tmp_path, caplog):
    app = build(tmp_path, **env)
    with TestClient(app.app, raise_server_exceptions=False) as c:
        assert all(c.get(p).status_code < 500 for p in ("/", "/api/pihole/stats", "/api/pihole2/stats"))
    name = next(iter(env))
    said = [r.getMessage() for r in caplog.records] + [app._config.SIDE2.error or ""]
    assert any(f"{name} isn't a valid address" in m for m in said)


def test_finding_url_helpers_take_a_broken_host():
    assert S.display_url("http://u:pw@[h/api") == "http://[h/api"
    assert S.root_url("http://[h/admin/") == "http://[h/admin"


# A URL with user:password@ but no http:// showed the password in the page
@pytest.mark.parametrize("env", [
    {"PIHOLE_URL": "", "BLOCKER_URL": "admin:FakePw123@pihole1.test", "BLOCKER_TYPE": "pihole"},
    {"PIHOLE_URL": "admin:FakePw123@pihole1.test/api"},
    {"PIHOLE_URL": "", "ADGUARD_URL": "admin:FakePw123@adguard1.test/control", "PROVIDER": "adguard"},
    {"PIHOLE_URL": "", "PROVIDER": "technitium", "TECHNITIUM_URL": "admin:FakePw123@tc1.test"},
    {"PIHOLE_URL": "", "PROVIDER": "blocky", "BLOCKY_URL": "admin:FakePw123@blocky1.test"},
    {"BLOCKER2_URL": "", "BLOCKER2_TYPE": "", "BLOCKER2_USERNAME": "", "BLOCKER2_PASSWORD": "",
     "PIHOLE2_URL": "admin:FakePw123@pihole2.test/api"},
    {"BLOCKER2_URL": "admin:FakePw123@adguard2.test:3000"},
])
def test_finding_password_without_a_scheme_stays_out_of_the_page(env, tmp_path):
    app = build(tmp_path, **env)
    with TestClient(app.app, raise_server_exceptions=False) as c:
        assert not any("FakePw123" in c.get(p).text for p in ("/", "/api/pihole/stats", "/api/2p/status"))


@pytest.mark.parametrize("url, shown", [
    ("admin:pw@host/api", "host/api"), ("http://admin:pw@host/api", "http://host/api"),
    ("host/a@b", "host/a@b"), ("http:admin:pw@host", "host"), ("", ""),
    ("http://u:pw@[h/api", "http://[h/api"), ("u:pw@https:///api", "https:///api"), ("http://h/p@x", "http://h/p@x"), ("u:pw@]http://@/admin/", "/admin/"),
])
def test_finding_display_url_without_a_scheme(url, shown):
    assert S.display_url(url) == shown


# root_url wasn't stable on a host ending in a control character
def test_finding_root_url_control_character_host():
    once = S.root_url("https://\x00\x1c/admin")
    assert S.root_url(once) == once


# Values of the wrong type or inf in a scan made the scan route 500
def test_finding_scan_summary_drops_what_it_cannot_show():
    recs = [{"t": "yesterday", "kind": "upstream", "client": {"name": "pc"}, "upstream": ["1.1.1.1"],
             "cname": 7, "ms": float("inf")},
            {"t": 1.7e9, "kind": "upstream", "client": "pc", "upstream": "9.9.9.9", "cname": "cdn.example", "ms": 12.0}]
    out = sc.summarize({"records": recs, "total": "lots", "since": [1], "matches": [{"pattern": 5, "label": "L"}]})
    json.dumps(out, allow_nan=False)
    q = out["queries"]
    assert q["total"] == 2 and q["since"] is None and q["last"] == 1.7e9 and q["reply_ms"] == 12.0
    assert q["clients"] == [["pc", 1]] and q["upstreams"] == [["9.9.9.9", 1]] and q["cnames"] == [["cdn.example", 1]]
    assert out["matches"][0]["pattern"] == "" and out["matches"][0]["label"] == "L"


def test_finding_reply_average_never_overflows():
    out = sc.summarize({"records": [{"kind": "upstream", "ms": 1.7e308}, {"kind": "upstream", "ms": 1.7e308}]})
    json.dumps(out, allow_nan=False)


def test_finding_blocky_scan_with_inf_durations(tmp_path):
    (tmp_path / "2026-11-23_ALL.log").write_bytes(
        b"2026-11-23 05:00:00\t10.0.0.1\tpc\tinf\tRESOLVED (1.1.1.1)\tads.example.\tA\tNOERROR\tRESOLVED\t1.2.3.4\n")
    inst = bl._Instance("Blocky", "BLOCKY", "http://b", str(tmp_path))
    json.dumps(sc.summarize(bl._scan_files(inst, "ads.example")), allow_nan=False)


# Stats passed non-numbers and inf to the HUD, and some Blocky replies made it 500
def test_finding_stats_payload_is_numbers_or_none(tmp_path):
    app = build(tmp_path)
    out = app._stats_payload({"percent": float("inf"), "queries": "12", "blocked": True, "no_error": [1],
                              "gravity": 10**30, "blocking": "enabled", "block_timer": 30})
    assert out == {"percent": None, "queries": None, "blocked": None, "no_error": None, "gravity": 10**30,
                   "blocking": None, "block_timer": 30}
    assert list(out) == ["percent", "queries", "blocked", "no_error", "gravity", "blocking", "block_timer"]


@pytest.mark.parametrize("status, stats", [
    ({"enabled": False, "autoEnableInSec": float("inf")}, {}),
    ({"enabled": True}, {"summary": [1], "lists": "x"}),
    ({"enabled": True}, {"summary": {"queries": True, "blocked": 1}, "lists": {"denylist": {"ads": False, "m": 3}}}),
])
def test_finding_blocky_stats_survive_odd_replies(status, stats):
    def reply(r):
        body = status if r.url.path.endswith("/blocking/status") else stats
        return httpx.Response(200, content=json.dumps(body).replace("Infinity", "1e999"))
    c = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    s = asyncio.run(bl._fetch_stats(c, bl._Instance("Blocky", "BLOCKY", "http://b", "/nope")))
    assert s["queries"] in (None, 0) or isinstance(s["queries"], int)
    assert s["queries"] is not True and s["block_timer"] is None


# Live events with a domain or client that isn't text
@pytest.mark.parametrize("q", [{"domain": 5, "name": "b.example", "client": {"name": 3, "ip": "10.0.0.2"}},
                               {"domain": ["x"], "client": 7}])
def test_finding_pihole_event_text(q):
    assert isinstance(ph._event_domain(q), str) and ph._event_domain(q)
    label, ids = ph._event_client(q["client"])
    assert isinstance(label, str) and all(isinstance(i, str) for i in ids)


def test_finding_adguard_event_text():
    rows = [{"time": "2026-11-23T05:00:01.5Z", "question": {"name": 5}, "client": None, "client_info": {"name": [1]}},
            {"time": "2026-11-23T05:00:02.5Z", "question": "x", "client": 7, "client_info": "pc"}]
    _, events = _adguard_tick(rows, 1.0)
    assert [(e["domain"], e["client"]) for e in events] == [("unknown", ""), ("unknown", "")]
