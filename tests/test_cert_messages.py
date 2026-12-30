"""An untrusted HTTPS certificate names the certificate and *_VERIFY_SSL, not the URL.

Until 1.7.0 every provider said "could not reach ... Check
BLOCKER_URL" for a self-signed or expired certificate. Other connection errors keep the
"could not reach" wording."""
import asyncio
import os
import ssl
import sys
from unittest.mock import AsyncMock, patch

import httpx
import pytest


def _fresh(modname, env):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=True):
        __import__(modname)
    return sys.modules[modname]


def _notices():
    return sys.modules["core.notice"]._active


def cert_error(reason="self-signed certificate"):
    """What httpx raises for a failed verification: ConnectError wrapping the ssl error."""
    inner = ssl.SSLCertVerificationError(1, f"[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: {reason} (_ssl.c:1032)")
    inner.verify_message = reason
    try:
        try:
            raise inner
        except ssl.SSLError as e:
            raise httpx.ConnectError(str(e)) from e
    except httpx.ConnectError as outer:
        return outer


# ── The helper ───────────────────────────────────────────────────────────────

def test_certificate_problem_reads_the_reason_through_the_chain():
    n = _fresh("core.notice", {})
    assert n.certificate_problem(cert_error()) == "self-signed certificate"
    assert n.certificate_problem(cert_error("certificate has expired")) == "certificate has expired"
    bare = httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate (_ssl.c:1032)")
    assert n.certificate_problem(bare) == "unable to get local issuer certificate"
    assert n.certificate_problem(httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]")) == "not trusted"
    for other in (None, httpx.ConnectError("Connection refused"), httpx.ReadTimeout("slow"), ValueError("x"),
                  ssl.SSLError(1, "[SSL: WRONG_VERSION_NUMBER] wrong version number")):
        assert n.certificate_problem(other) is None


def test_certificate_problem_survives_a_cycle():
    n = _fresh("core.notice", {})
    a, b = ValueError("a"), ValueError("b")
    a.__context__, b.__context__ = b, a
    assert n.certificate_problem(a) is None


def test_unreachable_wording():
    n = _fresh("core.notice", {})
    assert n.unreachable("Pi-hole", "https://pi/api", "BLOCKER", httpx.ConnectError("refused")) == \
        "Pi-hole: could not reach https://pi/api. Check BLOCKER_URL"
    assert n.unreachable("Pi-hole", "https://pi/api", "BLOCKER", cert_error()) == (
        "Pi-hole: the HTTPS certificate at https://pi/api isn't trusted (self-signed certificate). "
        "If it's self-signed, set BLOCKER_VERIFY_SSL to false")
    assert n.unreachable("Blocky", "http://b/api", "BLOCKY", None, " points at X") == \
        "Blocky: could not reach http://b/api. Check BLOCKY_URL points at X"


# ── Each provider ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("env,label,want_env", [
    ({"BLOCKER_URL": "https://pi", "BLOCKER_TYPE": "pihole", "BLOCKER_PASSWORD": "x"}, "Pi-hole", "BLOCKER"),
    ({"PIHOLE_URL": "https://pi/api", "PIHOLE_PASSWORD": "x"}, "Pi-hole", "PIHOLE"),
])
def test_pihole_login(env, label, want_env):
    ph = _fresh("core.pihole", env)
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = cert_error("certificate has expired")
    assert asyncio.run(ph._pihole_ensure_auth(client)) is False
    msg = _notices()[label]
    assert "isn't trusted (certificate has expired)" in msg and f"set {want_env}_VERIFY_SSL to false" in msg
    assert "could not reach" not in msg


def test_adguard_stats_and_query_log():
    ag = _fresh("core.adguard", {"BLOCKER_URL": "https://ag:3000", "BLOCKER_TYPE": "adguard",
                                  "BLOCKER_USERNAME": "u", "BLOCKER_PASSWORD": "p"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = cert_error()
    assert asyncio.run(ag._fetch_stats(client, ag.ADGUARD_BASE, ag._p1_auth())) is None
    assert "set BLOCKER_VERIFY_SSL to false" in _notices()["AdGuard"]
    with pytest.raises(httpx.ConnectError):
        asyncio.run(ag._poll_tick(client, ag.ADGUARD_BASE, ag._p1_auth(), 0.0))
    assert "isn't trusted (self-signed certificate)" in _notices()["AdGuard query log"]
    client.get.side_effect = httpx.ConnectError("refused")
    asyncio.run(ag._fetch_stats(client, ag.ADGUARD_BASE, ag._p1_auth()))
    assert _notices()["AdGuard"].endswith("Check BLOCKER_URL")


def test_technitium_login_and_calls():
    t = _fresh("core.technitium", {"BLOCKER_URL": "https://tech:5380", "BLOCKER_TYPE": "technitium",
                                    "BLOCKER_USERNAME": "admin", "BLOCKER_PASSWORD": "p"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.side_effect = cert_error()
    assert asyncio.run(t._ensure_auth(client, t._p1)) is False
    assert t._p1.last_error == "auth_failed"
    assert _notices()["Technitium"] == (f"Technitium: the HTTPS certificate at https://tech:5380 isn't trusted "
                                        "(self-signed certificate). If it's self-signed, set BLOCKER_VERIFY_SSL to false")
    t2 = _fresh("core.technitium", {"BLOCKER_URL": "https://tech:5380", "BLOCKER_TYPE": "technitium",
                                     "BLOCKER_TOKEN": "tok"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = cert_error("certificate has expired")
    client.post.side_effect = cert_error("certificate has expired")
    asyncio.run(t2.get_stats(client))
    assert t2._p1.last_error == "unreachable"
    assert "isn't trusted (certificate has expired)" in _notices()["Technitium"]


def test_blocky_stats_and_toggle():
    bl = _fresh("core.blocky", {"BLOCKER_URL": "https://blocky:4000", "BLOCKER_TYPE": "blocky"})
    client = AsyncMock(spec=httpx.AsyncClient)
    client.get.side_effect = cert_error()
    assert asyncio.run(bl._fetch_stats(client, bl._p1)) is None
    msg = _notices()["Blocky"]
    assert "isn't trusted" in msg and "BLOCKER_VERIFY_SSL" in msg and "DNS port" not in msg
    _notices().clear()
    assert asyncio.run(bl._set_blocking(client, bl._p1, False, None)) == {"error": "api request failed"}
    assert "isn't trusted" in _notices()["Blocky"]
    client.get.side_effect = httpx.ConnectError("refused")
    asyncio.run(bl._fetch_stats(client, bl._p1))
    assert _notices()["Blocky"].endswith("not its DNS port")


def test_telltale_stats_and_toggle():
    tt = _fresh("core.telltale", {"BLOCKER_URL": "https://tt:8053", "BLOCKER_TYPE": "telltale", "BLOCKER_TOKEN": "tt_1_x"})
    tt._p1.gravity_at = float("-inf")
    client = AsyncMock(spec=httpx.AsyncClient)
    client.request.side_effect = cert_error()
    assert asyncio.run(tt.get_stats(client)) is None
    msg = _notices()["TelltaleDNS"]
    assert "isn't trusted (self-signed certificate)" in msg and "BLOCKER_VERIFY_SSL to false" in msg, msg
    _notices().clear()
    assert "error" in asyncio.run(tt.toggle_blocking(client, False, 60))
    assert "isn't trusted" in _notices()["TelltaleDNS"]
