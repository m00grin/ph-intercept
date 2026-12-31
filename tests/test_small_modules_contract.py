"""notice, log, multiplayer, detect, redact, and settings edges, exactly. Written from
the mutmut survivors of 2026-11-24."""
import asyncio
import importlib
import logging
import os
import sys
from unittest.mock import patch

import httpx
import pytest


def mod(name, env=None):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    base = {"RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    base.update(env or {})
    with patch.dict(os.environ, base, clear=True):
        return importlib.import_module(name)


# ── notice ────────────────────────────────────────────────────────────────────

def test_shape_styles_in_color():
    n = mod("core.notice")
    b = n.banner
    with patch.object(b, "COLOR", True):
        assert n.shape("AdGuard 2: down") == b.problem(2, "AdGuard Home: down", True)
        assert n.shape("AdGuard 2: up", "ok") == b.ok(2, "AdGuard Home: up", True)
        assert n.shape("Pi-hole query log: x", "info") == b.side(1, "Pi-hole query log: x", color=True)
        assert n.shape("other text") == "other text"


def test_clear_logs_an_ok_line(caplog):
    n = mod("core.notice")
    n._active["Technitium 2"] = "x"
    with patch.object(n.banner, "COLOR", True), caplog.at_level(logging.WARNING, logger="ph-intercept"):
        n.clear("Technitium 2")
        n.clear("Technitium 2")
    assert [r.getMessage() for r in caplog.records] == [n.banner.ok(2, "Technitium: connection OK again", True)]


# ── log ───────────────────────────────────────────────────────────────────────

def test_configure_adds_one_plain_handler_to_stderr(caplog):
    lg = mod("core.log")
    saved = list(lg.logger.handlers)
    for h in saved:
        lg.logger.removeHandler(h)
    try:
        assert lg.configure("  DEBUG ") == "debug" and lg.logger.level == logging.DEBUG
        (h,) = lg.logger.handlers
        assert isinstance(h, logging.StreamHandler) and h.stream is sys.stderr
        assert h.formatter._fmt == "%(message)s"
        assert lg.configure(None) == "info" and len(lg.logger.handlers) == 1
        with caplog.at_level(logging.WARNING, logger="ph-intercept"):
            assert lg.configure("loud" * 20) == "info"
        assert caplog.records[-1].getMessage() == \
            f"LOG_LEVEL={('loud' * 20)[:40]!r} is not one of debug, info, warning, error; using info"
    finally:
        for h in list(lg.logger.handlers):
            lg.logger.removeHandler(h)
        for h in saved:
            lg.logger.addHandler(h)


def test_a_preset_handler_is_kept():
    lg = mod("core.log")
    keep = logging.NullHandler()
    saved = list(lg.logger.handlers)
    lg.logger.handlers[:] = [keep]
    try:
        lg.configure("info")
        assert lg.logger.handlers == [keep]
    finally:
        lg.logger.handlers[:] = saved


# ── multiplayer ───────────────────────────────────────────────────────────────

def test_save_makes_missing_folders_and_warns_once_by_key(tmp_path):
    mp = mod("core.multiplayer")
    mp._SESSION_FILE = tmp_path / "a" / "b" / ".2p_session"
    mp._save({"mode": "local"})
    assert mp._SESSION_FILE.read_text() == '{"mode": "local"}' and (mp._SESSION_FILE.stat().st_mode & 0o777) == 0o600
    blocker = tmp_path / "file"
    blocker.write_text("x")
    mp._SESSION_FILE = blocker / ".2p_session"
    mp._save({"mode": "off"})
    msg = mp.notice._active["2p-mode"]
    assert msg == (f"2-player mode can't be saved to {blocker} (File exists), so the choice lasts until "
                   "the next restart. Mount a volume the app user (UID 1000) can write there to keep it.")


def test_set_mode_messages():
    mp = mod("core.multiplayer")
    with pytest.raises(ValueError) as e:
        mp.set_mode("local", False)
    assert str(e.value) == "local mode requires a configured second instance"


# ── detect ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_adguard_setup_redirects(status):
    d = mod("core.detect")
    assert d._adguard_setting_up(httpx.Response(status, headers={"location": "/install.html"})) is True
    assert d._adguard_setting_up(httpx.Response(status)) is False


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_adguard_login_redirect_is_not_followed(status):
    d = mod("core.detect")
    seen = []

    def handler(r):
        seen.append(r.url.path)
        if r.url.path == "/":
            return httpx.Response(status, headers={"location": "/login.html"})
        return httpx.Response(200, text="login page")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await d._is_adguard(c, "http://h", httpx.Response(401))
    assert asyncio.run(go()) is True and seen == ["/"]


def test_identify_never_follows_redirects():
    d = mod("core.detect")
    seen = []

    def handler(r):
        seen.append(r.url.path)
        if r.url.path == "/elsewhere":
            return httpx.Response(200, json={"protection_enabled": True, "version": "x"})
        return httpx.Response(302, headers={"location": "/elsewhere"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await d.identify(c, "http://h")
    asyncio.run(go())
    assert "/elsewhere" not in seen


# ── redact ────────────────────────────────────────────────────────────────────

def test_hidden_domain_tokens_ignore_case():
    r = mod("core.redact", {"HIDE_DOMAIN": "true"})
    assert r.public_domain("Ads.Example") == r.public_domain("ads.example")


# ── settings ──────────────────────────────────────────────────────────────────

def S():
    return mod("core.settings")


def test_second_side_legacy_secret_files_are_read(tmp_path):
    s = S()
    (tmp_path / "pw").write_text("secretX\r\n")
    r = s.resolve({"PIHOLE2_URL": "http://p2/api", "PIHOLE2_PASSWORD_FILE": str(tmp_path / "pw")})
    assert r.env["PIHOLE2_PASSWORD"] == "secretX"


def test_resolve_side_notes_and_errors():
    s = S()
    r = s.resolve({"BLOCKER_URL": "http://h", "BLOCKER_TYPE": "x" * 50})
    assert r.sides[1].error == f"BLOCKER_TYPE={'x' * 40!r} is not one of {', '.join(s.PROVIDERS)}"
    r = s.resolve({"BLOCKER2_URL": "http://h2", "ADGUARD2_URL": "http://a2/control"})
    assert r.sides[2].slot == 2 and r.sides[2].notes == ["ADGUARD2_URL is set, so BLOCKER2_URL is ignored"]
    r = s.resolve({"BLOCKER_URL": "http://h", "PROVIDER": "adguard", "ADGUARD_URL": "http://a/control"})
    assert r.sides[1].slot == 1 and r.sides[1].notes == ["ADGUARD_URL is set, so BLOCKER_URL is ignored"]
    r = s.resolve({"BLOCKER_URL": "http://h", "PIHOLE_URL": "http://p/api"})
    assert r.sides[1].slot == 1 and r.sides[1].notes == ["PIHOLE_URL is set, so BLOCKER_URL is ignored"]


def test_legacy_value_wins_with_a_note():
    s = S()
    r = s.resolve({"BLOCKER_URL": "http://h:3000", "BLOCKER_TYPE": "adguard", "BLOCKER_PASSWORD": "new",
                   "ADGUARD_PASSWORD": "old", "PIHOLE_PASSWORD": "other", "ADGUARD_URL": ""})
    assert r.env["ADGUARD_PASSWORD"] == "old"
    assert r.sides[1].notes == ["ADGUARD_PASSWORD is set, so BLOCKER_PASSWORD is ignored for AdGuard Home"]


def test_unused_fields_reads_the_environment_and_skips_the_dashboard():
    s = S()
    side = s.resolve({"BLOCKER_URL": "http://h", "BLOCKER_TYPE": "blocky"}).sides[1]
    with patch.dict(os.environ, {"BLOCKER_PASSWORD": "x", "BLOCKER_DASHBOARD": "http://d"}, clear=True):
        assert s.unused_fields(side) == ["BLOCKER_PASSWORD"]


def test_root_url_and_secret_trim(tmp_path):
    s = S()
    assert s.root_url("http://h/admin/X/") == "http://h/admin/X"
    notes = []
    (tmp_path / "f").write_text("tokX\n")
    assert s._read_secret("N", str(tmp_path / "f"), notes) == "tokX"


# ── Second pass ───────────────────────────────────────────────────────────────

def test_shared_stats_expire_exactly_at_the_ttl():
    p = mod("core.providers")
    t = [0.0]
    calls = []

    async def fetch(c):
        calls.append(c)
        return {"n": len(calls)}

    async def main():
        s = p._SharedStats(fetch, lambda: t[0])
        await s.get("C")
        t[0] = s.TTL - 0.01
        await s.get("C")
        t[0] = s.TTL
        await s.get("C")
    asyncio.run(main())
    assert calls == ["C", "C"]


def test_slot_drops_a_waiting_client():
    p = mod("core.providers")
    s = p.Slot(1)
    q = object()
    s.add_ws_client(q)
    s.remove_ws_client(q)
    assert q not in s._clients


def test_scan_hands_its_client_to_the_provider():
    sc = mod("core.scan")
    seen = []

    async def fetch(c, d):
        seen.append(c)
        return {"records": []}
    asyncio.run(sc.scan(1, fetch, "CLIENT", "a.example"))
    assert seen == ["CLIENT"]


def test_urls_keep_a_trailing_capital_x():
    c = mod("core.config")
    assert c._browser_url(" http://BOX ") == "http://BOX"
    assert c._blocky_root("http://BOX/") == "http://BOX" and c._blocky_root("http://BOX/X/api/") == "http://BOX/X"
    s = mod("core.settings")
    assert s.root_url("http://h/base//admin") == "http://h/base"
    assert s.root_url("http://h/X/admin") == "http://h/X"


def test_configure_is_quiet_for_an_empty_level(caplog):
    lg = mod("core.log")
    with caplog.at_level(logging.WARNING, logger="ph-intercept"):
        assert lg.configure(None) == "info" and lg.configure("  ") == "info"
    assert not [r for r in caplog.records if r.name == "ph-intercept"]
