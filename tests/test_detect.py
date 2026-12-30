"""Strict detection: the edges mutation testing found unguarded.

Each test here kills mutants of core/detect.py that the main detection tests in
test_settings let survive: timeouts, redirects, AdGuard's login-redirect path,
the guards that keep one provider from looking like another, and the exact
messages the startup report shows.
"""
import asyncio
import time

import httpx
import pytest

from core import detect
from core.detect import identify
from tests.test_settings import ADGUARD, BLOCKY, PIHOLE, TECHNITIUM, _server


def run(routes, root="http://h"):
    async def go():
        async with _server(routes) as c:
            return await identify(c, root)
    return asyncio.run(go())


# ── A server that accepts and never answers ──────────────────────────────────

async def _silent_server(answers: dict):
    """Real TCP: replies to the paths in answers, and holds every other request open forever.
    Every connection is kept in held, so the test can close them all (3.12's wait_closed waits for them)."""
    held = []

    async def handle(reader, writer):
        held.append(writer)
        line = await reader.readline()
        while (await reader.readline()) not in (b"\r\n", b""):
            pass
        path = line.split()[1].decode() if line else ""
        if path in answers:
            status, extra = answers[path]
            writer.write(f"HTTP/1.1 {status} X\r\nContent-Length: 0\r\n{extra}\r\n".encode())
            await writer.drain()
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1], held


@pytest.mark.parametrize("answers", [{}, {"/control/status": (401, "")}], ids=["silent", "silent-after-401"])
def test_a_server_that_never_answers_cannot_hang_detection(answers, monkeypatch):
    # The client has no timeout of its own, so only detection's own timeout can end this.
    monkeypatch.setattr(detect, "_TIMEOUT", 0.3)

    async def go():
        server, port, held = await _silent_server(answers)
        try:
            async with httpx.AsyncClient(timeout=None) as c:
                start = time.monotonic()
                result = await asyncio.wait_for(identify(c, f"http://127.0.0.1:{port}"), 5)
                return result, time.monotonic() - start
        finally:
            for w in held:
                w.close()
            server.close()
            await server.wait_closed()
    (provider, _), took = asyncio.run(go())
    assert provider is None and took < 2


# ── Redirects are never followed ─────────────────────────────────────────────

def test_a_redirect_to_a_real_provider_is_not_a_match():
    # A proxy that redirects every probe to a working Blocky elsewhere: strict detection reports, it doesn't follow.
    def handler(req):
        if req.url.host == "elsewhere":
            return httpx.Response(200, json={"enabled": True})
        return httpx.Response(302, headers={"location": f"http://elsewhere{req.url.path}"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await identify(c, "http://h")
    assert asyncio.run(go()) == (None, "no Pi-hole, AdGuard Home, Technitium, Blocky, or TelltaleDNS answered there")


# ── AdGuard Home's login path ────────────────────────────────────────────────

@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_adguard_login_redirect_every_code(code):
    assert run({**ADGUARD, "/": (code, "", {"location": "/login.html"})}) == ("adguard", "")


@pytest.mark.parametrize("home", [
    (302, "", {"location": "/somewhere-else"}), (302, "", None), (200, "<html>", None), (304, "", {"location": "/login.html"}),
], ids=["other-target", "no-location", "plain-page", "not-a-redirect"])
def test_a_401_without_adguards_login_page_is_not_adguard(home):
    assert run({**ADGUARD, "/": home})[0] is None


def test_adguard_home_page_unreachable_is_not_adguard():
    def handler(req):
        if req.url.path == "/":
            raise httpx.ConnectError("gone")
        return httpx.Response(401, text="")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await identify(c, "http://h")
    assert asyncio.run(go())[0] is None


@pytest.mark.parametrize("body", [{"version": "v0.107.80"}, {"protection_enabled": True}, ["version", "protection_enabled"]],
                         ids=["version-only", "protection-only", "a-list"])
def test_open_adguard_needs_both_fields(body):
    assert run({"/control/status": (200, body, None)})[0] is None


def test_adguard_status_unreachable_alone_is_no_match():
    def handler(req):
        if req.url.path == "/control/status":
            raise httpx.ReadTimeout("slow")
        return httpx.Response(404, text="404 page not found")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await identify(c, "http://h")
    assert asyncio.run(go()) == (None, "no Pi-hole, AdGuard Home, Technitium, Blocky, or TelltaleDNS answered there")


# ── One provider never passes for another ────────────────────────────────────

def test_passwordless_pihole_answers_200():
    assert run({**PIHOLE, "/api/auth": (200, {"session": {"valid": True, "totp": False, "sid": None}}, None)}) == ("pihole", "")


@pytest.mark.parametrize("status", [201, 403, 500])
def test_pihole_auth_with_other_codes_is_not_pihole(status):
    assert run({**PIHOLE, "/api/auth": (status, {"session": {"valid": False}}, None)})[0] is None


def test_technitium_shape_with_a_session_object_is_not_technitium():
    assert run({"/api/user/session/get": (200, {"status": "ok", "session": {}}, None)})[0] is None


def test_blocky_shape_with_a_status_field_is_not_blocky():
    assert run({"/api/blocking/status": (200, {"enabled": True, "status": "ok"}, None)})[0] is None


@pytest.mark.parametrize("path", ["/api/auth", "/control/status", "/api/user/session/get", "/api/blocking/status"])
def test_json_that_is_not_an_object_never_matches_or_crashes(path):
    assert run({path: (200, [{"status": "ok", "enabled": True, "session": {"valid": True}}], None)})[0] is None


# ── What the startup report says ─────────────────────────────────────────────

def test_ambiguous_names_every_match_in_order():
    assert run({**PIHOLE, **BLOCKY, **{k: v for k, v in TECHNITIUM.items() if k == "/api/user/session/get"}}) == (
        None, "it answered like more than one of pihole, technitium, blocky")
