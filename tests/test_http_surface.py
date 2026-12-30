"""The HTTP surface, enumerated from the live route table so a new route can't
slip past: methods, the cross-site guard, read-only mode, request bodies,
path traversal, security headers on every response, error hygiene, and SSE
framing. The app runs against the contract suite's fake ad-blockers.
"""
import importlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from tests.test_contract import FakeAdguard, FakePihole

ROOT = Path(__file__).resolve().parents[1]
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
SECURITY_HEADERS = {"x-content-type-options": "nosniff", "referrer-policy": "no-referrer"}


def build(tmp_path, **extra_env):
    fakes = {"pihole1.test": FakePihole(tmp_path), "adguard2.test": FakeAdguard(tmp_path)}
    env = {"PIHOLE_URL": "http://pihole1.test/api", "PIHOLE_PASSWORD": "x",
           "BLOCKER2_URL": "http://adguard2.test:3000", "BLOCKER2_TYPE": "adguard",
           "BLOCKER2_USERNAME": "admin", "BLOCKER2_PASSWORD": "x", **extra_env}
    for m in [k for k in sys.modules if k == "app" or k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=True):
        app = importlib.import_module("app")
    app._client = lambda verify: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: fakes[r.url.host].handler(r)))
    app.mp_set_mode.__globals__["_SESSION_FILE"] = tmp_path / "2p_session"
    return app


@pytest.fixture
def app(tmp_path):
    return build(tmp_path)


def api_routes(app):
    """(path, methods) for every API route, straight from the route table."""
    return [(r.path, set(r.methods)) for r in app.app.routes if isinstance(r, Route) and r.path.startswith("/api/")]


def post_routes(app):
    return [p for p, m in api_routes(app) if "POST" in m]


VALID_BODY = {"/api/2p/mode": {"mode": "off"}}


def body_for(path):
    return VALID_BODY.get(path, {"enable": True})


def test_route_table_is_what_we_think():
    # A new route fails this on purpose: decide its method, guard, and read-only behavior, then add it here.
    app = build(Path("/tmp"))
    assert sorted(api_routes(app)) == sorted([
        ("/api/pihole/stats", {"GET", "HEAD"}), ("/api/pihole/toggle", {"POST"}),
        ("/api/pihole/gravity-update", {"POST"}), ("/api/2p/status", {"GET", "HEAD"}),
        ("/api/2p/mode", {"POST"}), ("/api/pihole/events", {"GET", "HEAD"}),
        ("/api/pihole2/stats", {"GET", "HEAD"}), ("/api/pihole2/toggle", {"POST"}),
        ("/api/pihole2/gravity-update", {"POST"}), ("/api/pihole2/events", {"GET", "HEAD"}),
        # Read-only lookups, refused outright when READ_ONLY is on.
        ("/api/pihole/scan", {"GET", "HEAD"}), ("/api/pihole2/scan", {"GET", "HEAD"}),
        # 2.0 hangar: the server copy of player-drawn ships. READ_ONLY refuses every write
        # except save, which then always lands as a new ship (nothing existing changes), and
        # check, which runs an imported ship file through the save checks and writes nothing.
        ("/api/ships", {"GET", "HEAD"}), ("/api/ships/versions", {"GET", "HEAD"}),
        ("/api/ships/save", {"POST"}), ("/api/ships/check", {"POST"}), ("/api/ships/delete", {"POST"}), ("/api/ships/restore", {"POST"}),
        ("/api/ships/revert", {"POST"}), ("/api/ships/order", {"POST"}),
        # ADMIN_KEY: unlock and lock this browser. Allowed under READ_ONLY (that's what they're for);
        # unlock is 404 when no key is set and slowed after wrong keys.
        ("/api/admin/unlock", {"POST"}), ("/api/admin/lock", {"POST"}),
    ])
    mounts = sorted(r.path for r in app.app.routes if isinstance(r, Mount))
    assert mounts == ["/bg", "/static"]


# ── Methods ───────────────────────────────────────────────────────────────────

def test_every_other_method_is_refused_cleanly(app):
    with TestClient(app.app) as c:
        for path, allowed in api_routes(app):
            if path.endswith("/events"):
                continue
            for method in set(METHODS) - allowed - {"HEAD"}:
                r = c.request(method, path)
                assert r.status_code == 405, (method, path, r.status_code)
                assert "Traceback" not in r.text


def test_method_override_headers_are_ignored(app):
    with TestClient(app.app) as c:
        for header in ("X-HTTP-Method-Override", "X-HTTP-Method", "X-Method-Override"):
            r = c.get("/api/pihole/toggle", headers={header: "POST"})
            assert r.status_code == 405


# ── Cross-site guard and read-only, for every POST route ─────────────────────

@pytest.mark.parametrize("trick", [
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
    {"Sec-Fetch-Site": " CROSS-SITE "},
    {"Origin": "https://evil.example", "Content-Type": "text/plain"},
    {"Origin": "https://evil.example", "Content-Type": "application/x-www-form-urlencoded"},
    {"Origin": "https://evil.example", "Content-Type": "multipart/form-data; boundary=x"},
    {"Origin": "null", "Content-Type": "text/plain;charset=UTF-8"},
])
def test_cross_site_writes_refused_on_every_post_route(app, trick):
    with TestClient(app.app) as c:
        for path in post_routes(app):
            r = c.post(path, content=json.dumps(body_for(path)), headers=trick)
            assert r.status_code == 403, (path, trick)
            assert r.headers.get("x-content-type-options") == "nosniff"


def test_read_only_refuses_every_post_route_and_keeps_reads(tmp_path):
    app = build(tmp_path, READ_ONLY="true")
    with TestClient(app.app) as c:
        for path in post_routes(app):
            if path in app._READ_ONLY_POST_ALLOWED:   # hangar save (always a new ship) and the admin unlock
                continue
            r = c.post(path, json=body_for(path))
            assert r.status_code == 403 and r.json() == {"error": "read-only mode"}, path
        assert c.get("/api/pihole/stats").status_code == 200
        assert c.get("/api/2p/status").status_code == 200
        assert c.get("/").status_code == 200


def test_no_cors_on_any_route(app):
    with TestClient(app.app) as c:
        for path, methods in api_routes(app):
            if path.endswith("/events"):
                continue
            r = c.request("GET" if "GET" in methods else "POST", path,
                          headers={"Origin": "https://evil.example"},
                          **({} if "GET" in methods else {"json": body_for(path)}))
            assert not any(h.startswith("access-control-") for h in r.headers), path


# ── Request bodies ────────────────────────────────────────────────────────────

BAD_BODIES = {
    "not-json": b"enable=1",
    "truncated": b'{"enable": tr',
    "array": b"[1, 2, 3]",
    "string": b'"enable"',
    "null": b"null",
    "deeply-nested": b"[" * 100_000 + b"]" * 100_000,
    "huge-number": b'{"enable": true, "timer": 1' + b"0" * 5000 + b"}",
    "nan": b'{"enable": true, "timer": NaN}',
    "bad-utf8": b'{"enable": "\xff\xfe"}',
}


@pytest.mark.parametrize("kind", BAD_BODIES, ids=list(BAD_BODIES))
def test_bad_bodies_never_500(app, kind):
    with TestClient(app.app, raise_server_exceptions=False) as c:
        for path in post_routes(app):
            r = c.post(path, content=BAD_BODIES[kind], headers={"Content-Type": "application/json"})
            assert r.status_code < 500, (path, kind, r.status_code)


def test_oversized_bodies_refused_before_parsing(app):
    big = b'{"enable": true, "pad": "' + b"x" * (2 * 1024 * 1024) + b'"}'
    with TestClient(app.app) as c:
        for path in post_routes(app):
            r = c.post(path, content=big, headers={"Content-Type": "application/json"})
            assert r.status_code == 413, (path, r.status_code)


# ── Static files: no way out of /static or /bg ────────────────────────────────

TRAVERSALS = [
    "/static/../app.py", "/static/%2e%2e/app.py", "/static/..%2fapp.py", "/static/%2e%2e%2fapp.py",
    "/static/%252e%252e/app.py", "/static/..\\app.py", "/static/..%5capp.py", "/static/.%2e/app.py",
    "/static//../app.py", "/static/js/../../app.py", "/bg/../app.py", "/bg/%2e%2e/%2e%2e/etc/passwd",
    "/static/app.py%00.js", "/static/%00", "/bg/..%c0%afapp.py",
]


@pytest.mark.parametrize("path", TRAVERSALS)
def test_no_path_traversal(app, path):
    secret_marker = "def _report_side"   # text that only exists in app.py
    with TestClient(app.app, raise_server_exceptions=False) as c:
        r = c.get(path)
    assert r.status_code in (400, 404, 405), (path, r.status_code)
    assert secret_marker not in r.text and "root:x:" not in r.text


def test_bg_symlinks_are_not_followed(tmp_path):
    from starlette.staticfiles import StaticFiles
    bg = tmp_path / "bg"
    bg.mkdir()
    (tmp_path / "outside.txt").write_text("outside the folder")
    (bg / "link.txt").symlink_to(tmp_path / "outside.txt")
    app_mod = build(tmp_path)
    mount = next(r for r in app_mod.app.routes if isinstance(r, Mount) and r.path == "/bg")
    files = StaticFiles(directory=bg, check_dir=False, follow_symlink=getattr(mount.app, "follow_symlink", False))
    from starlette.applications import Starlette
    with TestClient(Starlette(routes=[Mount("/bg", files)])) as c:
        assert c.get("/bg/link.txt").status_code == 404


# ── Headers and error hygiene on every response ──────────────────────────────

def test_security_headers_on_every_kind_of_response(app):
    with TestClient(app.app, raise_server_exceptions=False) as c:
        responses = [c.get("/"), c.get("/api/pihole/stats"), c.get("/static/js/game.js"),
                     c.get("/no/such/page"), c.put("/api/pihole/toggle"),
                     c.post("/api/pihole/toggle", content=b"x", headers={"Sec-Fetch-Site": "cross-site"}),
                     c.post("/api/2p/mode", content=b"[1]", headers={"Content-Type": "application/json"})]
    for r in responses:
        for name, value in SECURITY_HEADERS.items():
            assert r.headers.get(name) == value, (r.request.url, name)
        assert "default-src 'self'" in r.headers.get("content-security-policy", ""), r.request.url


def test_a_crash_inside_a_route_reveals_nothing(app):
    async def boom(*_a, **_k):
        raise RuntimeError("secret internal detail at /home/someone/app.py line 42")
    app.get_stats = boom
    with TestClient(app.app, raise_server_exceptions=False) as c:
        r = c.get("/api/pihole/stats")
    assert r.status_code == 500
    assert "secret internal detail" not in r.text and "Traceback" not in r.text and "/home/" not in r.text
    assert r.headers.get("x-content-type-options") == "nosniff"


def test_html_page_escapes_hostile_settings(tmp_path):
    payload = '</script><script>alert(1)</script>"\'<img src=x onerror=alert(2)>'
    app = build(tmp_path, RETURN_URL=payload, BG_IMAGE=payload, BLOCKER_DASHBOARD=payload)
    with TestClient(app.app) as c:
        html = c.get("/").text
    assert "<script>alert(1)</script>" not in html
    assert "<img src=x onerror" not in html


# ── Live events: a hostile domain can't break SSE framing ────────────────────

def test_sse_framing_survives_hostile_domains(app):
    hostile = ["evil\n\ndata: {\"domain\":\"forged\"}", "evil\r\nevent: x", "evil x ", "a" * 300,
               "\x00null", "<script>alert(1)</script>", "emoji-\U0001F47E.example"]
    import asyncio
    from core import pihole

    async def run():
        q = asyncio.Queue()
        pihole.add_ws_client(q)
        await pihole._broadcast([{"domain": d, "status": "allowed", "source": "upstream", "client": ""} for d in hostile])
        return q.get_nowait()
    payload = asyncio.run(run())
    frame = f"data: {payload}\n\n"
    lines = frame.split("\n")
    assert lines[0].startswith("data: ") and lines[1:] == ["", ""], "a domain broke out of its SSE frame"
    assert [e["domain"] for e in json.loads(lines[0][6:])] == hostile


def test_oversized_chunked_bodies_refused_too(app):
    def chunks():
        for _ in range(200):
            yield b"x" * 1024
    with TestClient(app.app) as c:
        for path in ("/api/pihole/toggle", "/api/pihole2/toggle", "/api/2p/mode"):
            r = c.post(path, content=chunks(), headers={"Content-Type": "application/json"})
            assert r.status_code == 413, (path, r.status_code)


def test_bg_without_a_mounted_folder_is_404_not_500(app):
    with TestClient(app.app, raise_server_exceptions=False) as c:
        r = c.get("/bg/sky.jpg")
    assert r.status_code == 404
    assert r.headers.get("x-content-type-options") == "nosniff"


def test_the_deepest_request_that_fits_is_a_plain_400(tmp_path):
    """64 KB of nothing but brackets: turned away like any other bad body, on every processor type."""
    app = build(tmp_path)
    with TestClient(app.app) as c:
        for path in ("/api/ships/check", "/api/ships/save", "/api/pihole/toggle"):
            assert c.post(path, content=b"[" * (64 * 1024), headers={"Content-Type": "application/json"}).status_code == 400
        assert c.get("/api/2p/status").status_code == 200


def test_each_side_names_its_ad_blocker_and_the_page_its_version(tmp_path):
    from core.version import VERSION
    app = build(tmp_path)
    from core.providers import Slot

    async def read(_client):
        return {"queries": 1}
    one, two = (type("Named", (Slot,), {"provider": name})(n) for n, name in ((1, "pihole"), (2, "adguard")))
    with TestClient(app.app) as c, patch.multiple(app, _P1=one, _P2=two, get_stats=read, get_p2_stats=read,
                                                  TWO_PLAYER_LOCAL_CONFIGURED=True, _http_client2=object()):
        assert c.get("/api/pihole/stats").json()["provider"] == "pihole"
        assert c.get("/api/pihole2/stats").json()["provider"] == "adguard"
        page = c.get("/").text
        assert 'window.P2_PROVIDER = "adguard"' in page and f'window.APP_VERSION = "{VERSION}"' in page
        app._http_client2 = None
