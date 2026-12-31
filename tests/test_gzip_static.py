"""Gzipped static text assets (_GzipStaticFiles) and the plain ASGI header middleware around them:
the bytes a browser ends up with are the file's bytes, conditional requests answer 304 only for the
representation the client holds, small and binary files go out as they are, a changed file is never
served from a stale cache, and every response still carries the security and cache headers.
"""
import gzip
import os
from pathlib import Path

from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from tests.test_http_surface import build

ROOT = Path(__file__).resolve().parents[1]
GAME_JS = ROOT / "static" / "js" / "game.js"
GZ = {"Accept-Encoding": "gzip"}
PLAIN = {"Accept-Encoding": "identity"}


def client(tmp_path):
    return TestClient(build(tmp_path).app)


def test_text_asset_is_gzipped_and_decodes_to_the_file(tmp_path):
    r = client(tmp_path).get("/static/js/game.js", headers=GZ)
    assert r.status_code == 200
    assert r.headers["content-encoding"] == "gzip"
    assert r.headers["vary"] == "Accept-Encoding"
    assert r.headers["etag"].endswith('-gz"')
    assert r.content == GAME_JS.read_bytes()
    assert int(r.headers["content-length"]) < GAME_JS.stat().st_size // 2
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "content-security-policy" in r.headers
    assert r.headers["cache-control"] == "public, max-age=3600"
    assert r.headers["content-type"].startswith(("text/javascript", "application/javascript"))


def test_without_gzip_the_file_goes_out_plain_with_its_own_etag(tmp_path):
    c = client(tmp_path)
    plain = c.get("/static/js/game.js", headers=PLAIN)
    gz = c.get("/static/js/game.js", headers=GZ)
    assert "content-encoding" not in plain.headers
    assert plain.headers["vary"] == "Accept-Encoding"
    assert plain.content == GAME_JS.read_bytes()
    assert plain.headers["etag"] != gz.headers["etag"]
    assert not plain.headers["etag"].endswith('-gz"')


def test_conditional_requests_match_only_their_own_representation(tmp_path):
    c = client(tmp_path)
    gz_etag = c.get("/static/js/game.js", headers=GZ).headers["etag"]
    plain_etag = c.get("/static/js/game.js", headers=PLAIN).headers["etag"]
    hit = c.get("/static/js/game.js", headers={**GZ, "If-None-Match": gz_etag})
    assert hit.status_code == 304 and hit.content == b""
    assert hit.headers["etag"] == gz_etag
    assert "content-security-policy" in hit.headers
    # A gzip-capable client still holding the plain copy (say, cached before gzip existed) is told
    # it's current: same file, same bytes once decoded.
    kept = c.get("/static/js/game.js", headers={**GZ, "If-None-Match": plain_etag})
    assert kept.status_code == 304 and kept.headers["etag"] == plain_etag
    # And a plain client holding the gzip etag gets the plain file.
    miss = c.get("/static/js/game.js", headers={**PLAIN, "If-None-Match": gz_etag})
    assert miss.status_code == 200 and "content-encoding" not in miss.headers
    assert c.get("/static/js/game.js", headers={**PLAIN, "If-None-Match": plain_etag}).status_code == 304


def test_small_and_binary_files_are_not_gzipped(tmp_path):
    c = client(tmp_path)
    font = next((ROOT / "static" / "fonts").glob("*.woff2"))
    r = c.get(f"/static/fonts/{font.name}", headers=GZ)
    assert r.status_code == 200 and "content-encoding" not in r.headers
    assert r.content == font.read_bytes()
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    small = next(p for p in sorted((ROOT / "static").rglob("*"))
                 if p.suffix in (".js", ".css", ".svg", ".json") and p.stat().st_size < 1024)
    r = c.get("/static/" + small.relative_to(ROOT / "static").as_posix(), headers=GZ)
    assert r.status_code == 200 and "content-encoding" not in r.headers
    assert r.content == small.read_bytes()


def test_head_and_missing_files(tmp_path):
    c = client(tmp_path)
    h = c.head("/static/js/game.js", headers=GZ)
    assert h.status_code == 200 and h.headers["content-encoding"] == "gzip"
    assert "content-security-policy" in h.headers
    missing = c.get("/static/js/nope.js", headers=GZ)
    assert missing.status_code == 404
    assert missing.headers["x-content-type-options"] == "nosniff"
    traversal = c.get("/static/../app.py", headers=GZ)
    assert traversal.status_code == 404


def test_a_changed_file_is_never_served_from_the_cache(tmp_path):
    build(tmp_path)
    import app as app_module
    static = tmp_path / "static"
    static.mkdir()
    f = static / "a.js"
    f.write_text("// one\n" + "x = 1;\n" * 400)
    c = TestClient(Starlette(routes=[Mount("/static", app_module._GzipStaticFiles(directory=static))]))
    first = c.get("/static/a.js", headers=GZ)
    assert first.headers["content-encoding"] == "gzip" and first.content == f.read_bytes()
    f.write_text("// two\n" + "y = 2;\n" * 500)
    st = f.stat()
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    second = c.get("/static/a.js", headers=GZ)
    assert second.content == f.read_bytes()
    assert second.headers["etag"] != first.headers["etag"]


def test_gzip_body_is_deterministic(tmp_path):
    c = client(tmp_path)
    a = c.get("/static/js/game.js", headers=GZ)
    b = c.get("/static/js/game.js", headers=GZ)
    assert a.headers["etag"] == b.headers["etag"]
    assert gzip.decompress(gzip.compress(a.content, mtime=0)) == a.content


def test_page_and_api_still_carry_the_security_headers(tmp_path):
    c = client(tmp_path)
    for path in ("/", "/api/2p/status"):
        r = c.get(path, headers=GZ)
        assert r.status_code == 200, path
        assert r.headers["x-content-type-options"] == "nosniff", path
        assert r.headers["referrer-policy"] == "no-referrer", path
        assert "content-security-policy" in r.headers, path
        assert "cache-control" not in r.headers, path


def test_compressing_never_holds_up_other_requests(tmp_path, monkeypatch):
    """Compressing a big file on a Pi Zero takes a noticeable fraction of a second. It runs in a
    worker thread, so the event loop (pollers, live events, stats) never stalls behind it."""
    import asyncio
    import time
    import httpx
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route
    build(tmp_path)
    import app as app_module
    static = tmp_path / "static"
    static.mkdir()
    (static / "big.js").write_text("z = 3;\n" * 2000)
    real = app_module._GzipStaticFiles._compress

    def slow(full_path):
        time.sleep(0.6)
        return real(full_path)
    monkeypatch.setattr(app_module._GzipStaticFiles, "_compress", staticmethod(slow))
    asgi = Starlette(routes=[Mount("/static", app_module._GzipStaticFiles(directory=static)),
                             Route("/ping", lambda r: PlainTextResponse("pong"))])

    async def main():
        gaps, done = [], asyncio.Event()

        async def ticker():   # stands in for the pollers and live events sharing the loop
            last = time.monotonic()
            while not done.is_set():
                await asyncio.sleep(0.01)
                now = time.monotonic()
                gaps.append(now - last)
                last = now
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=asgi), base_url="http://t") as c:
            tick = asyncio.ensure_future(ticker())
            await asyncio.sleep(0.05)
            r = await c.get("/static/big.js", headers=GZ)
            pong = await c.get("/ping")
            done.set()
            await tick
        return max(gaps), r, pong
    worst, r, pong = asyncio.run(main())
    assert worst < 0.3, f"the event loop stalled for {worst:.2f} s"
    assert pong.text == "pong"
    assert r.headers["content-encoding"] == "gzip" and r.content == (static / "big.js").read_bytes()


def _static_client(tmp_path, files):
    build(tmp_path)
    import app as app_module
    static = tmp_path / "static"
    static.mkdir()
    for name, text in files.items():
        (static / name).write_text(text)
    gz = app_module._GzipStaticFiles(directory=static)
    return app_module, static, gz, TestClient(Starlette(routes=[Mount("/static", gz)]))


def test_a_request_without_accept_encoding_gets_the_plain_file(tmp_path):
    _, static, _, c = _static_client(tmp_path, {"a.js": "a = 1;\n" * 400})
    r = c.get("/static/a.js", headers={"Accept-Encoding": ""})
    c2 = TestClient(c.app)
    c2.headers.pop("accept-encoding", None)
    r2 = c2.get("/static/a.js")
    for resp in (r, r2):
        assert resp.status_code == 200
        assert "content-encoding" not in resp.headers
        assert resp.headers["vary"] == "Accept-Encoding"
        assert resp.content == (static / "a.js").read_bytes()


def test_gzipped_response_keeps_last_modified_and_a_matching_etag(tmp_path):
    _, _, _, c = _static_client(tmp_path, {"a.js": "a = 1;\n" * 400})
    plain = c.get("/static/a.js", headers=PLAIN)
    gz = c.get("/static/a.js", headers=GZ)
    assert gz.headers["last-modified"] == plain.headers["last-modified"]
    assert gz.headers["etag"] == plain.headers["etag"][:-1] + '-gz"'


def test_two_files_with_the_same_size_and_time_never_share_a_cache_entry(tmp_path):
    _, static, _, c = _static_client(tmp_path, {"a.js": "a = 1;\n" * 400, "b.js": "b = 2;\n" * 400})
    st = (static / "a.js").stat()
    os.utime(static / "b.js", ns=(st.st_atime_ns, st.st_mtime_ns))
    assert (static / "a.js").stat().st_size == (static / "b.js").stat().st_size
    assert c.get("/static/a.js", headers=GZ).content == (static / "a.js").read_bytes()
    assert c.get("/static/b.js", headers=GZ).content == (static / "b.js").read_bytes()


def test_a_file_is_compressed_once_then_served_from_the_cache(tmp_path, monkeypatch):
    app_module, _, gz, c = _static_client(tmp_path, {"a.js": "a = 1;\n" * 400})
    gz._cache.clear()
    calls = []
    real = app_module._GzipStaticFiles._compress
    monkeypatch.setattr(app_module._GzipStaticFiles, "_compress",
                        staticmethod(lambda p: calls.append(p) or real(p)))
    first = c.get("/static/a.js", headers=GZ).content
    second = c.get("/static/a.js", headers=GZ).content
    assert len(calls) == 1 and first == second


def test_compressed_bytes_never_depend_on_the_clock(tmp_path, monkeypatch):
    app_module, static, _, _ = _static_client(tmp_path, {"a.js": "a = 1;\n" * 400})
    import time as _time
    monkeypatch.setattr(gzip.time, "time", lambda: 1_000_000_000.0)
    one = app_module._GzipStaticFiles._compress(static / "a.js")
    monkeypatch.setattr(gzip.time, "time", lambda: 1_900_000_000.0)
    two = app_module._GzipStaticFiles._compress(static / "a.js")
    assert one == two and gzip.decompress(one) == (static / "a.js").read_bytes()


def test_files_from_1_kb_up_are_gzipped_and_smaller_ones_are_not(tmp_path):
    _, _, _, c = _static_client(tmp_path, {"at.js": "x" * 1024, "under.js": "x" * 1023})
    assert c.get("/static/at.js", headers=GZ).headers.get("content-encoding") == "gzip"
    assert "content-encoding" not in c.get("/static/under.js", headers=GZ).headers


def test_an_error_after_the_response_started_is_raised_not_answered_twice(tmp_path):
    """Once headers are out, the middleware can't swap in a 500: it lets the error through so the
    server closes the connection, and the client never sees a second start."""
    import asyncio
    build(tmp_path)
    import app as app_module

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("boom after start")
    mw = app_module.ResponseHeaderMiddleware(inner)
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}
    scope = {"type": "http", "method": "GET", "path": "/x", "raw_path": b"/x", "query_string": b"",
             "headers": [(b"host", b"t")], "scheme": "http", "server": ("t", 80), "client": ("c", 1)}
    try:
        asyncio.run(mw(scope, receive, send))
        raised = False
    except RuntimeError:
        raised = True
    assert raised
    assert [m["type"] for m in sent] == ["http.response.start"]
    assert dict(sent[0]["headers"]).get(b"x-content-type-options") == b"nosniff"
