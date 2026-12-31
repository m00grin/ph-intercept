"""1.6 settings: BLOCKER_* resolution, legacy precedence, secrets, detection, ignore lists, Slot."""
import asyncio
import importlib
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import settings as S  # noqa: E402
from core.detect import identify  # noqa: E402


def _fresh_config(env):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=True):
        return importlib.import_module("core.config")


# ── URL normalization ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("pasted,root", [
    ("http://10.0.0.2", "http://10.0.0.2"),
    ("http://10.0.0.2/", "http://10.0.0.2"),
    ("http://10.0.0.2/admin/", "http://10.0.0.2"),
    ("http://10.0.0.2/admin/index.html", "http://10.0.0.2"),
    ("http://10.0.0.2/api", "http://10.0.0.2"),
    ("http://10.0.0.2:3000/#/dashboard", "http://10.0.0.2:3000"),
    ("http://10.0.0.2:3000/control/", "http://10.0.0.2:3000"),
    ("http://10.0.0.2:3000/login.html", "http://10.0.0.2:3000"),
    ("https://proxy.lan/pihole/admin", "https://proxy.lan/pihole"),
    ("  http://10.0.0.2:4000/api?x=1  ", "http://10.0.0.2:4000"),
])
def test_root_url(pasted, root):
    assert S.root_url(pasted) == root


def test_api_url_per_provider():
    assert S.api_url("pihole", "http://h/admin") == "http://h/api"
    assert S.api_url("adguard", "http://h:3000/#/") == "http://h:3000/control"
    assert S.api_url("technitium", "http://h:5380/") == "http://h:5380"
    assert S.api_url("blocky", "http://h:4000/api") == "http://h:4000"


# ── Legacy precedence and style ───────────────────────────────────────────────

def test_legacy_only_env_is_untouched():
    env = {"PROVIDER": "adguard", "ADGUARD_URL": "http://a/control", "ADGUARD_PASSWORD": "p", "X": "y"}
    r = S.resolve(env)
    assert r.env == env
    assert r.sides[1].style == "legacy" and r.sides[2].style == "legacy"


def test_empty_env_is_legacy_pihole_default():
    c = _fresh_config({})
    assert c.PROVIDER == "pihole" and c.PIHOLE_BASE == "http://pihole:8053/api"
    assert c.SIDE1.style == "legacy" and c.P2_CONFIGURED is False


def test_blank_neutral_values_are_unset():
    env = {"BLOCKER_URL": "", "BLOCKER_PASSWORD": "  ", "PIHOLE_URL": "http://p/api"}
    r = S.resolve(env)
    assert r.sides[1].style == "legacy"
    assert r.env["PIHOLE_URL"] == "http://p/api"


def test_new_style_fills_every_provider_slot():
    r = S.resolve({"BLOCKER_URL": "http://10.0.0.2/admin", "BLOCKER_PASSWORD": "pw", "BLOCKER_USERNAME": "u"})
    side = r.sides[1]
    assert side.style == "new" and side.provider is None and side.root == "http://10.0.0.2"
    assert r.env["PIHOLE_URL"] == "http://10.0.0.2/api"
    assert r.env["ADGUARD_URL"] == "http://10.0.0.2/control"
    assert r.env["TECHNITIUM_URL"] == "http://10.0.0.2"
    assert r.env["BLOCKY_URL"] == "http://10.0.0.2"
    assert r.env["PIHOLE_PASSWORD"] == "pw" and r.env["ADGUARD_USERNAME"] == "u" and r.env["TECHNITIUM_USER"] == "u"


def test_legacy_name_wins_over_new_and_is_noted():
    r = S.resolve({"BLOCKER_URL": "http://h", "BLOCKER_TYPE": "adguard", "BLOCKER_PASSWORD": "new",
                   "ADGUARD_PASSWORD": "old"})
    assert r.env["ADGUARD_PASSWORD"] == "old"
    assert any("ADGUARD_PASSWORD is set" in n for n in r.sides[1].notes)


def test_legacy_url_for_pinned_type_keeps_side_legacy():
    r = S.resolve({"BLOCKER_URL": "http://new", "PROVIDER": "adguard", "ADGUARD_URL": "http://old/control"})
    assert r.sides[1].style == "legacy" and r.sides[1].provider == "adguard"
    c = _fresh_config({"BLOCKER_URL": "http://new", "PROVIDER": "adguard", "ADGUARD_URL": "http://old/control"})
    assert c.PROVIDER == "adguard" and c.ADGUARD_BASE == "http://old/control"


def test_pihole_url_without_provider_stays_legacy():
    r = S.resolve({"BLOCKER_URL": "http://new", "PIHOLE_URL": "http://old/api"})
    assert r.sides[1].style == "legacy" and r.sides[1].provider == "pihole"


def test_provider_pins_new_style_type():
    r = S.resolve({"BLOCKER_URL": "http://h:3000", "PROVIDER": "adguard"})
    assert r.sides[1].style == "new" and r.sides[1].provider == "adguard" and r.sides[1].explicit


def test_provider_and_type_disagree_provider_wins():
    r = S.resolve({"BLOCKER_URL": "http://h", "PROVIDER": "pihole", "BLOCKER_TYPE": "blocky"})
    assert r.sides[1].provider == "pihole"
    assert any("disagree" in n for n in r.sides[1].notes)


@pytest.mark.parametrize("env,needle", [
    ({"BLOCKER_URL": "http://h", "BLOCKER_TYPE": "unbound"}, "is not one of"),
    ({"BLOCKER_URL": "http://CHANGE.ME"}, "placeholder"),
    ({"BLOCKER_URL": "192.168.1.2"}, "must start with http"),
    ({"BLOCKER_URL": "http://192.168.1.2:53"}, "port 53"),
    ({"BLOCKER2_URL": "http://h", "BLOCKER2_TYPE": "nope"}, "BLOCKER2_TYPE"),
])
def test_config_errors(env, needle):
    r = S.resolve(env)
    slot = 2 if "BLOCKER2_URL" in env else 1
    assert needle in (r.sides[slot].error or "")


def test_legacy_invalid_provider_runs_as_pihole():
    c = _fresh_config({"PROVIDER": "bogus"})
    assert c.PROVIDER == "pihole" and c.SIDE1.provider == "pihole" and c.P2_PROVIDER == "pihole"


# ── Docker secrets ────────────────────────────────────────────────────────────

def test_secret_files(tmp_path):
    (tmp_path / "pw").write_text("s3cret\n")
    (tmp_path / "tok").write_text("tok\r\n")
    r = S.resolve({"BLOCKER_URL": "http://h", "BLOCKER_PASSWORD_FILE": str(tmp_path / "pw"),
                   "BLOCKER2_URL": "http://h2", "BLOCKER2_TOKEN_FILE": str(tmp_path / "tok"),
                   "PIHOLE2_PASSWORD_FILE": str(tmp_path / "pw")})
    assert r.env["PIHOLE_PASSWORD"] == "s3cret"
    assert r.env["TECHNITIUM2_TOKEN"] == "tok"
    assert r.env["PIHOLE2_PASSWORD"] == "s3cret"


def test_legacy_secret_file_fills_blank_legacy(tmp_path):
    (tmp_path / "pw").write_text("fromfile")
    r = S.resolve({"PIHOLE_PASSWORD": "", "PIHOLE_PASSWORD_FILE": str(tmp_path / "pw")})
    assert r.env["PIHOLE_PASSWORD"] == "fromfile"
    r = S.resolve({"PIHOLE_PASSWORD": "inline", "PIHOLE_PASSWORD_FILE": str(tmp_path / "pw")})
    assert r.env["PIHOLE_PASSWORD"] == "inline"


def test_missing_secret_file_is_noted_never_crashes(tmp_path):
    r = S.resolve({"BLOCKER_URL": "http://h", "BLOCKER_PASSWORD_FILE": str(tmp_path / "nope")})
    assert any("could not read" in n for n in r.notes)
    assert "PIHOLE_PASSWORD" not in r.env


# ── Strict credentials, unused fields ─────────────────────────────────────────

def test_technitium_credentials_strict():
    def side(env):
        r = S.resolve(env)
        s = r.sides[1]
        s.provider = "technitium"
        return S.credential_error(s, r.env)
    assert side({"BLOCKER_URL": "http://h", "BLOCKER_TOKEN": "t"}) is None
    assert side({"BLOCKER_URL": "http://h", "BLOCKER_USERNAME": "u", "BLOCKER_PASSWORD": "p"}) is None
    assert "not both" in side({"BLOCKER_URL": "http://h", "BLOCKER_TOKEN": "t", "BLOCKER_PASSWORD": "p"})
    assert "needs BLOCKER_TOKEN" in side({"BLOCKER_URL": "http://h", "BLOCKER_PASSWORD": "p"})


def test_other_providers_have_no_strict_credentials():
    r = S.resolve({"BLOCKER_URL": "http://h"})
    for p in ("pihole", "adguard", "blocky"):
        r.sides[1].provider = p
        assert S.credential_error(r.sides[1], r.env) is None


def test_unused_fields_logged_not_errors():
    env = {"BLOCKER_URL": "http://h", "BLOCKER_USERNAME": "u", "BLOCKER_TOKEN": "t", "BLOCKER_PASSWORD": "p"}
    r = S.resolve(env)
    r.sides[1].provider = "pihole"
    assert S.unused_fields(r.sides[1], env) == ["BLOCKER_USERNAME", "BLOCKER_TOKEN"]
    r.sides[1].provider = "blocky"
    assert S.unused_fields(r.sides[1], env) == ["BLOCKER_USERNAME", "BLOCKER_PASSWORD", "BLOCKER_TOKEN"]


# ── Second side ───────────────────────────────────────────────────────────────

def test_legacy_second_side_mirrors():
    c = _fresh_config({"PROVIDER": "technitium", "TECHNITIUM2_URL": "http://t2:5380"})
    assert c.P2_PROVIDER == "technitium" and c.P2_CONFIGURED


def test_mixed_second_side_from_blocker2():
    c = _fresh_config({"PIHOLE_URL": "http://p/api", "BLOCKER2_URL": "http://a:3000", "BLOCKER2_TYPE": "adguard"})
    assert c.PROVIDER == "pihole" and c.P2_PROVIDER == "adguard" and c.P2_CONFIGURED
    assert c.ADGUARD2_BASE == "http://a:3000/control"


def test_lone_other_provider_2_url_is_not_inferred():
    c = _fresh_config({"PROVIDER": "pihole", "ADGUARD2_URL": "http://a:3000/control"})
    assert c.P2_PROVIDER == "pihole" and c.P2_CONFIGURED is False


def test_second_side_detect_pending():
    c = _fresh_config({"PIHOLE_URL": "http://p/api", "BLOCKER2_URL": "http://x"})
    assert c.P2_PROVIDER == "" and c.P2_CONFIGURED


def test_dashboard_override_new_style_only():
    c = _fresh_config({"BLOCKER_URL": "http://h", "BLOCKER_TYPE": "pihole", "BLOCKER_DASHBOARD": "https://grafana"})
    assert c.DASHBOARD_OVERRIDE[1] == "https://grafana"
    c = _fresh_config({"PIHOLE_URL": "http://p/api", "BLOCKER_DASHBOARD": "https://grafana"})
    assert c.DASHBOARD_OVERRIDE[1] == ""


# ── Ignore lists ──────────────────────────────────────────────────────────────

def _matches(patterns, value):
    return any(p.search(value) for p in patterns)


def test_ignore_lists_both_side_and_legacy():
    c = _fresh_config({
        "PIHOLE_IGNORE_DOMAINS": r"legacy\.ph$", "ADGUARD_IGNORE_DOMAINS": r"legacy\.ag$",
        "IGNORE_DOMAINS": r"both\.x$", "BLOCKER_IGNORE_DOMAINS": r"one\.x$", "BLOCKER2_IGNORE_DOMAINS": r"two\.x$",
        "IGNORE_CLIENTS": r"^bot$", "BLOCKER2_IGNORE_CLIENTS": r"^tv$",
    })
    d1, c1 = c.ignore_patterns("pihole", 1)
    d2, c2 = c.ignore_patterns("adguard", 2)
    assert _matches(d1, "a.legacy.ph") and _matches(d1, "a.both.x") and _matches(d1, "a.one.x")
    assert not _matches(d1, "a.two.x") and not _matches(d1, "a.legacy.ag")
    assert _matches(d2, "a.legacy.ag") and _matches(d2, "a.both.x") and _matches(d2, "a.two.x")
    assert not _matches(d2, "a.one.x") and not _matches(d2, "a.legacy.ph")
    assert _matches(c1, "bot") and not _matches(c1, "tv")
    assert _matches(c2, "bot") and _matches(c2, "tv")


def test_legacy_ignore_lists_identical_without_new_names():
    c = _fresh_config({"PIHOLE_IGNORE_DOMAINS": r"x$", "PIHOLE_IGNORE_CLIENTS": r"^y$"})
    assert c.ignore_patterns("pihole", 1) == (c.IGNORE_DOMAIN_PATTERNS, c.IGNORE_CLIENT_PATTERNS)
    assert c.ignore_patterns("pihole", 2) == (c.IGNORE_DOMAIN_PATTERNS, c.IGNORE_CLIENT_PATTERNS)


def test_ignore_applied_per_side_in_modules():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"IGNORE_DOMAINS": r"both\.x$", "BLOCKER2_IGNORE_DOMAINS": r"two\.x$"}, clear=True):
        tech = importlib.import_module("core.technitium")
        blocky = importlib.import_module("core.blocky")
    e = {"qname": "a.two.x", "responseType": "Recursive", "clientIpAddress": "1.2.3.4"}
    assert tech._entry_to_event(e, tech._p1) is not None
    assert tech._entry_to_event(e, tech._p2) is None
    assert tech._entry_to_event({**e, "qname": "a.both.x"}, tech._p1) is None
    row = ["t", "1.2.3.4", "host", "", "", "a.two.x.", "", "", "RESOLVED"]
    assert blocky._row_to_event(row, blocky._p1) is not None
    assert blocky._row_to_event(row, blocky._p2) is None


# ── Messages name the settings the user actually set ──────────────────────────

def test_messages_use_blocker_names_for_new_style():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"BLOCKER_URL": "http://h", "BLOCKER2_URL": "http://h2"}, clear=True):
        ph = importlib.import_module("core.pihole")
        tech = importlib.import_module("core.technitium")
    assert ph._E1 == "BLOCKER" and ph._E2 == "BLOCKER2"
    assert tech._name(tech._p1, "USER") == "BLOCKER_USERNAME"
    assert tech._name(tech._p1, "TOTP") == "TECHNITIUM_TOTP"
    assert tech._name(tech._p2, "QUERY_LOG_APP") == "TECHNITIUM2_QUERY_LOG_APP"


def test_messages_keep_legacy_names_for_legacy():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"PROVIDER": "technitium"}, clear=True):
        tech = importlib.import_module("core.technitium")
        ph = importlib.import_module("core.pihole")
    assert tech._name(tech._p1, "USER") == "TECHNITIUM_USER"
    assert ph._E1 == "PIHOLE" and ph._E2 == "PIHOLE2"


# ── Detection ─────────────────────────────────────────────────────────────────

def _server(routes):
    def handler(req: httpx.Request):
        key = req.url.path
        if key in routes:
            status, body, headers = routes[key]
            if isinstance(body, (dict, list)):
                return httpx.Response(status, json=body, headers=headers or {})
            return httpx.Response(status, text=body or "", headers=headers or {})
        return httpx.Response(404, text="404 page not found")
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


PIHOLE = {"/api/auth": (401, {"session": {"valid": False, "totp": False, "sid": None}, "took": 0.0}, None),
          "/api/user/session/get": (404, {"error": {"key": "not_found"}}, None),
          "/api/blocking/status": (404, {"error": {"key": "not_found"}}, None)}
ADGUARD = {"/api/auth": (401, "", None), "/control/status": (401, "", None),
           "/api/user/session/get": (401, "", None), "/api/blocking/status": (401, "", None),
           "/": (302, "", {"location": "/login.html"})}
ADGUARD_OPEN = {"/control/status": (200, {"version": "v0.107.80", "protection_enabled": True}, None)}
ADGUARD_OLD = {**ADGUARD, "/control/status": (403, "Forbidden", None)}
TECHNITIUM = {"/api/auth": (200, {"status": "invalid-token"}, None),
              "/api/user/session/get": (200, {"server": "x", "status": "invalid-token"}, None),
              "/api/blocking/status": (200, {"status": "invalid-token"}, None)}
BLOCKY = {"/api/blocking/status": (200, {"enabled": True}, None)}


@pytest.mark.parametrize("routes,expected", [
    (PIHOLE, "pihole"), (ADGUARD, "adguard"), (ADGUARD_OPEN, "adguard"), (ADGUARD_OLD, "adguard"),
    (TECHNITIUM, "technitium"), (BLOCKY, "blocky"),
])
def test_identify(routes, expected):
    async def go():
        async with _server(routes) as c:
            return await identify(c, "http://h")
    assert asyncio.run(go()) == (expected, "")


def test_identify_nothing_and_ambiguous():
    async def go(routes):
        async with _server(routes) as c:
            return await identify(c, "http://h")
    assert asyncio.run(go({}))[0] is None
    both = {**PIHOLE, **BLOCKY}
    provider, reason = asyncio.run(go(both))
    assert provider is None and "more than one" in reason


def test_identify_unreachable():
    def boom(req):
        raise httpx.ConnectError("refused")
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(boom)) as c:
            return await identify(c, "http://h")
    assert asyncio.run(go()) == (None, "unreachable")


def test_generic_401_server_is_not_adguard():
    routes = {p: (401, "", None) for p in ("/api/auth", "/control/status", "/api/user/session/get",
                                            "/api/blocking/status", "/")}
    async def go():
        async with _server(routes) as c:
            return await identify(c, "http://h")
    assert asyncio.run(go())[0] is None


# ── Slot dispatcher ───────────────────────────────────────────────────────────

def test_slot_before_and_after_bind():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {}, clear=True):
        providers = importlib.import_module("core.providers")
        blocky = importlib.import_module("core.blocky")

    async def go():
        slot = providers.Slot(2)
        q = asyncio.Queue()
        slot.add_ws_client(q)
        assert await slot.get_stats(None) is None
        assert (await slot.toggle_blocking(None, False))["error"]
        assert (await slot.trigger_filter_update(None))["error"]
        slot.fail("nope")
        assert (await slot.toggle_blocking(None, True)) == {"error": "nope"}
        slot.bind("blocky")
        assert slot.provider == "blocky" and q in blocky._p2.ws_clients
        slot.remove_ws_client(q)
        assert q not in blocky._p2.ws_clients
    asyncio.run(go())


# ── Unraid: env exactly as Unraid builds it from a template ───────────────────

def _unraid_env(template_text: str, values: dict) -> dict:
    root = ET.fromstring(template_text)
    env = {}
    for c in root.findall("Config"):
        if c.get("Type") == "Variable":
            env[c.get("Target")] = values.get(c.get("Target"), (c.text or "").strip())
    return env


def test_new_unraid_template_resolves_new_style():
    tpl = Path.home() / "unraid-templates/templates/ph-intercept.xml"
    if not tpl.exists():
        pytest.skip("no local unraid-templates clone")
    env = _unraid_env(tpl.read_text(), {"BLOCKER_URL": "http://192.168.1.5:3000", "BLOCKER_USERNAME": "admin",
                                        "BLOCKER_PASSWORD": "pw"})
    r = S.resolve(env)
    assert r.sides[1].style == "new" and r.sides[1].provider is None and r.sides[1].error is None
    assert r.sides[2].style == "legacy"
    c = _fresh_config(env)
    assert c.P2_CONFIGURED is False and c.BLOCKY_LOG_DIR == "/blocky-logs" and c.BLOCKY2_LOG_DIR == "/blocky2-logs"


def test_installed_pre_16_unraid_template_unchanged():
    old = subprocess.run(["git", "-C", str(Path.home() / "unraid-templates"), "show", "6e56d2a:templates/ph-intercept.xml"],
                         capture_output=True, text=True)
    if old.returncode != 0:
        pytest.skip("unraid-templates history not available")
    for values in ({"PROVIDER": "pihole", "PIHOLE_URL": "http://p/api", "PIHOLE_PASSWORD": "pw"},
                   {"PROVIDER": "adguard", "ADGUARD_URL": "http://a:3000/control", "ADGUARD_USERNAME": "u",
                    "ADGUARD_PASSWORD": "pw", "ADGUARD2_URL": "http://a2:3000/control"},
                   {"PROVIDER": "technitium", "TECHNITIUM_URL": "http://t:5380", "TECHNITIUM_TOKEN": "tok"}):
        env = _unraid_env(old.stdout, values)
        r = S.resolve(env)
        assert r.env == env
        assert r.sides[1].style == "legacy" and r.sides[2].style == "legacy"


# ── App: settling a BLOCKER_* side ────────────────────────────────────────────

def _fresh_app(env):
    for m in [k for k in sys.modules if k.startswith("core") or k == "app"]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=True):
        return importlib.import_module("app")


def _run_settle(app, slot, answers, caplog):
    seq = list(answers)
    sleeps = []

    async def fake_identify(client, root):
        return seq.pop(0)

    async def fake_sleep(d):
        sleeps.append(d)

    # Time passes only in the retry sleeps, so elapsed times in the messages are exact.
    with patch.object(app, "identify", fake_identify), patch.object(app.asyncio, "sleep", fake_sleep), \
            patch.object(app, "_monotonic", lambda: 1000.0 + sum(sleeps)):
        asyncio.run(app._settle(slot, None))
    return sleeps


def test_settle_detects_and_binds(caplog):
    app = _fresh_app({"BLOCKER_URL": "http://h:3000", "BLOCKER_USERNAME": "u", "BLOCKER_PASSWORD": "p"})
    assert app._side_provider(1) == ""
    _run_settle(app, 1, [("adguard", "")], caplog)
    assert app._P1.provider == "adguard" and app._side_provider(1) == "adguard"
    assert app._DASHBOARD == "http://h:3000/"


def test_settle_retries_only_when_unreachable(caplog):
    app = _fresh_app({"BLOCKER_URL": "http://h"})
    sleeps = _run_settle(app, 1, [(None, "unreachable")] * 5 + [("blocky", "")], caplog)
    assert sleeps == [1.0, 1.5, 2.25, 3.375, 5.0625]
    assert app._P1.provider == "blocky"


def test_settle_no_match_is_reported_not_guessed(caplog):
    app = _fresh_app({"BLOCKER_URL": "http://h"})
    sleeps = _run_settle(app, 1, [(None, "no Pi-hole, AdGuard Home, Technitium, or Blocky answered there")], caplog)
    assert sleeps == [] and app._P1.provider is None and "could not tell" in app._P1.error


def test_settle_type_mismatch_refused(caplog):
    app = _fresh_app({"BLOCKER_URL": "http://h", "BLOCKER_TYPE": "pihole"})
    _run_settle(app, 1, [("blocky", "")], caplog)
    assert app._P1.provider is None and "answers like Blocky" in app._P1.error


def test_settle_type_trusted_when_inconclusive(caplog):
    app = _fresh_app({"BLOCKER_URL": "http://h", "BLOCKER_TYPE": "pihole"})
    _run_settle(app, 1, [(None, "unreachable")], caplog)
    assert app._P1.provider == "pihole"


def test_settle_strict_technitium_credentials(caplog):
    app = _fresh_app({"BLOCKER_URL": "http://h:5380", "BLOCKER_PASSWORD": "p"})
    _run_settle(app, 1, [("technitium", "")], caplog)
    assert app._P1.provider is None and "needs BLOCKER_TOKEN" in app._P1.error


def test_settle_config_error_never_probes(caplog):
    app = _fresh_app({"BLOCKER_URL": "http://h:53"})
    _run_settle(app, 1, [], caplog)
    assert "port 53" in app._P1.error


def test_settle_side1_binds_legacy_mirror_side2(caplog):
    app = _fresh_app({"BLOCKER_URL": "http://h:5380", "BLOCKER_TOKEN": "t", "TECHNITIUM2_URL": "http://t2:5380"})
    assert app.TWO_PLAYER_LOCAL_CONFIGURED and app._P2.provider is None
    _run_settle(app, 1, [("technitium", "")], caplog)
    assert app._P2.provider == "technitium"


def test_legacy_app_wiring_has_no_slots():
    app = _fresh_app({"PROVIDER": "adguard", "ADGUARD_URL": "http://a/control", "ADGUARD2_URL": "http://a2/control"})
    from core.providers import Slot
    assert not isinstance(app._P1, Slot) and not isinstance(app._P2, Slot)
    assert app._side_provider(1) == "adguard" and app._side_provider(2) == "adguard"


def test_startup_report_never_prints_secrets(caplog):
    import logging
    app = _fresh_app({"BLOCKER_URL": "http://h:3000", "BLOCKER_USERNAME": "admin", "BLOCKER_PASSWORD": "hunter2-secret",
                      "BLOCKER_TOKEN": "tok-secret"})
    caplog.set_level(logging.INFO, logger="ph-intercept")
    _run_settle(app, 1, [("adguard", "")], caplog)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "  P1  AdGuard Home  http://h:3000/control   ● detected" in text
    assert "BLOCKER_TOKEN isn't needed for AdGuard Home" in text
    assert "hunter2" not in text and "tok-secret" not in text and "admin" not in text


def test_identify_untrusted_certificate():
    def boom(req):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate")
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(boom)) as c:
            return await identify(c, "https://h")
    assert asyncio.run(go()) == (None, "certificate")


def test_settle_untrusted_certificate_is_a_config_error(caplog):
    app = _fresh_app({"BLOCKER_URL": "https://h"})
    sleeps = _run_settle(app, 1, [(None, "certificate")], caplog)
    assert sleeps == [] and "VERIFY_SSL to false" in app._P1.error


def test_p2_probes_give_slow_boards_time_to_log_in():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"PIHOLE2_URL": "http://p2/api", "PIHOLE2_PASSWORD": "x",
                                 "ADGUARD2_URL": "http://a2/control", "ADGUARD2_PASSWORD": "x"}, clear=True):
        ph = importlib.import_module("core.pihole")
        ag = importlib.import_module("core.adguard")
    from unittest.mock import AsyncMock
    c = AsyncMock(spec=httpx.AsyncClient)
    c.post.return_value = httpx.Response(200, json={"session": {"valid": True, "sid": None}})
    asyncio.run(ph.p2_config_error(c))
    assert c.post.await_args.kwargs["timeout"] == 10.0
    c.get.return_value = httpx.Response(200, json={})
    asyncio.run(ag.p2_config_error(c))
    assert c.get.await_args.kwargs["timeout"] == 10.0



def test_technitium_falls_back_to_query_token_for_old_releases():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"PROVIDER": "technitium", "TECHNITIUM_URL": "http://t:5380", "TECHNITIUM_TOKEN": "tok"},
                    clear=True):
        tech = importlib.import_module("core.technitium")
    seen = []

    def handler(req):
        seen.append(req)
        if "authorization" in req.headers:
            return httpx.Response(200, json={"status": "error", "errorMessage": "Parameter 'token' missing."})
        assert req.method == "POST" and "token" not in req.url.params
        assert httpx.QueryParams(req.content.decode())["token"] == "tok"
        return httpx.Response(200, json={"status": "ok", "response": {"x": 1}})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            first = await tech._api_call(c, tech._p1, "settings/get")
            second = await tech._api_call(c, tech._p1, "settings/get")
            return first, second
    first, second = asyncio.run(go())
    assert first["response"] == {"x": 1} and second["response"] == {"x": 1}
    assert tech._p1.token_in_query is True
    assert len(seen) == 3  # header try, query retry, then query straight away


def test_technitium_15_keeps_the_header():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"PROVIDER": "technitium", "TECHNITIUM_URL": "http://t:5380", "TECHNITIUM_TOKEN": "tok"},
                    clear=True):
        tech = importlib.import_module("core.technitium")

    def handler(req):
        assert req.headers["authorization"] == "Bearer tok" and "token" not in req.url.params
        return httpx.Response(200, json={"status": "ok", "response": {}})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await tech._api_call(c, tech._p1, "settings/get")
    assert asyncio.run(go()) is not None and tech._p1.token_in_query is False


# ── Edges found by mutation testing ──────────────────────────────────────────

@pytest.mark.parametrize("content,expected", [
    ("pa ss \n", "pa ss "), ("\tpw\t\r\n", "\tpw\t"), ("pw", "pw"), ("pw\n\n", "pw"), ("pässwörd✓\n", "pässwörd✓"),
], ids=["trailing-space", "tabs", "no-newline", "blank-lines", "unicode"])
def test_secret_files_keep_everything_but_line_endings(tmp_path, content, expected):
    # A password may end in a space; only the file's own line ending is dropped.
    (tmp_path / "pw").write_text(content, encoding="utf-8")
    r = S.resolve({"PIHOLE_PASSWORD_FILE": str(tmp_path / "pw")})
    assert r.env["PIHOLE_PASSWORD"] == expected


def test_missing_secret_file_says_why(tmp_path):
    r = S.resolve({"BLOCKER_URL": "http://h", "BLOCKER_PASSWORD_FILE": str(tmp_path / "nope")})
    assert f"BLOCKER_PASSWORD_FILE: could not read {tmp_path / 'nope'} (No such file or directory)" in r.notes


@pytest.mark.parametrize("url,root", [
    ("http://h/admin/", "http://h"), ("http://h/admin/index.html", "http://h"), ("http://h/proxy/control//", "http://h/proxy"),
    ("http://h:5380/login.html?x=1#y", "http://h:5380"), ("http://h/API/", "http://h"), ("http://h/apis", "http://h/apis"),
    ("http://h///", "http://h"), ("http://h/pihole", "http://h/pihole"),
])
def test_root_url(url, root):
    assert S.root_url(url) == root


@pytest.mark.parametrize("url", ["http://h:99999", "http://h:port", "http://h:53x"])
def test_unparseable_port_is_not_called_port_53(url):
    side = S.resolve({"BLOCKER_URL": url}).sides[1]
    assert "port 53" not in (side.error or "")


def test_port_53_is_refused():
    assert "port 53" in S.resolve({"BLOCKER_URL": "http://h:53"}).sides[1].error


def test_unused_fields_details():
    def unused(env, provider):
        side = S.resolve(env).sides[1]
        side.provider = provider
        return S.unused_fields(side, env)
    base = {"BLOCKER_URL": "http://h"}
    assert unused({**base, "BLOCKER_TOKEN_FILE": "/run/secrets/t"}, "pihole") == ["BLOCKER_TOKEN"]
    assert unused({**base, "BLOCKER_DASHBOARD": "http://grafana"}, "blocky") == []   # a dashboard link is never "unused"
    assert unused({**base, "BLOCKER_USERNAME": "u"}, "technitium") == []
    legacy = S.resolve({"PIHOLE_URL": "http://h/api", "BLOCKER_TOKEN": "t"}).sides[1]
    assert S.unused_fields(legacy, {"BLOCKER_TOKEN": "t"}) == []
    undecided = S.resolve({**base, "BLOCKER_TOKEN": "t"}).sides[1]
    assert undecided.provider is None and S.unused_fields(undecided, {**base, "BLOCKER_TOKEN": "t"}) == []


def test_unknown_provider_falls_back_to_pihole():
    from core.providers import p2_config_error, surface
    import core.pihole as ph
    assert surface("bogus", 1).provider == "pihole"
    assert p2_config_error("bogus") is ph.p2_config_error



# ── First boot: calm while the ad-blocker starts ─────────────────────────────

def _story(caplog):
    import logging
    return [(r.levelno, r.getMessage()) for r in caplog.records if r.name == "ph-intercept"]


def test_first_boot_reads_like_a_story(caplog):
    import logging
    app = _fresh_app({"BLOCKER_URL": "http://pihole", "BLOCKER_PASSWORD": "p"})
    caplog.set_level(logging.INFO, logger="ph-intercept")
    sleeps = _run_settle(app, 1, [(None, "unreachable")] * 6 + [("pihole", "")], caplog)
    story = _story(caplog)
    assert story[0] == (logging.INFO, "  P1  waiting for http://pihole to answer")
    assert sum(1 for _, m in story if "waiting for" in m) == 1, "one waiting line, not one per retry"
    assert (logging.INFO, f"  P1  Pi-hole       http://pihole/api   ● detected after {round(sum(sleeps))} s") in story
    assert not [m for lvl, m in story if lvl >= logging.WARNING]


def test_a_long_wait_reminds_at_1_2_4_8_minutes_then_every_15(caplog):
    import logging
    app = _fresh_app({"BLOCKER_URL": "http://pihole"})
    caplog.set_level(logging.INFO, logger="ph-intercept")
    sleeps = _run_settle(app, 1, [(None, "unreachable")] * 200 + [("pihole", "")], caplog)
    reminders = [m for lvl, m in _story(caplog) if lvl == logging.WARNING]
    waited = sum(sleeps)
    expected = [60, 120, 240, 480, 960, 1860, 2760]
    expected = [t for t in expected if t <= waited]
    assert reminders == [f"  P1  still no answer from http://pihole after {_fmt(t)}" for t in expected]
    assert max(sleeps) == 15.0


def _fmt(t):
    from core.banner import elapsed
    return elapsed(t)


@pytest.mark.parametrize("seconds,text", [(0, "0 s"), (14.4, "14 s"), (59.6, "1 min"), (90, "1 min 30 s"),
                                          (600, "10 min"), (725, "12 min"), (3600, "60 min")])
def test_elapsed(seconds, text):
    from core.banner import elapsed
    assert elapsed(seconds) == text


# ── More edges found by mutation testing ─────────────────────────────────────

@pytest.mark.parametrize("url,shown", [
    ("http://admin:p@ss@h:3000/control", "http://h:3000/control"),
    ("http://a:b@c@d@h/api", "http://h/api"),
    ("http://h/api", "http://h/api"),
])
def test_display_url_never_shows_any_part_of_a_password_with_an_at_sign(url, shown):
    assert S.display_url(url) == shown


def test_passwords_and_tokens_keep_their_spaces_other_settings_are_trimmed():
    r = S.resolve({"BLOCKER_URL": " http://h:3000 ", "BLOCKER_USERNAME": " admin ", "BLOCKER_PASSWORD": " pw ",
                   "BLOCKER2_URL": "http://t:5380", "BLOCKER2_TOKEN": " tok "})
    assert r.env["ADGUARD_PASSWORD"] == " pw " and r.env["PIHOLE_PASSWORD"] == " pw "
    assert r.env["TECHNITIUM2_TOKEN"] == " tok "
    assert r.env["ADGUARD_USERNAME"] == "admin"


def test_inline_neutral_secret_wins_over_its_file(tmp_path):
    (tmp_path / "pw").write_text("fromfile")
    r = S.resolve({"BLOCKER_URL": "http://h", "BLOCKER_PASSWORD": "inline", "BLOCKER_PASSWORD_FILE": str(tmp_path / "pw")})
    assert "inline" in r.env.values() and "fromfile" not in r.env.values()


def test_missing_legacy_secret_file_is_named(tmp_path):
    r = S.resolve({"PIHOLE_PASSWORD_FILE": str(tmp_path / "nope")})
    assert any(n.startswith("PIHOLE_PASSWORD_FILE: could not read") for n in r.notes)


def test_both_slots_resolve_with_their_own_slot_numbers():
    r = S.resolve({"PIHOLE_URL": "http://p/api", "PIHOLE2_URL": "http://p2/api"})
    assert (r.sides[1].slot, r.sides[2].slot) == (1, 2)
    r = S.resolve({"BLOCKER_URL": "http://h", "BLOCKER2_URL": "http://h2"})
    assert (r.sides[1].slot, r.sides[2].slot) == (1, 2)


@pytest.mark.parametrize("legacy", ["PIHOLE2_URL", "ADGUARD2_URL", "TECHNITIUM2_URL", "BLOCKY2_URL"])
def test_legacy_url_beats_neutral_url_with_a_note_naming_both(legacy):
    # The README promises old names win when both are set; player 2 then mirrors player 1, as before 1.6.
    r = S.resolve({legacy: "http://p2", "BLOCKER2_URL": "http://other"})
    assert r.sides[2].style == "legacy" and f"{legacy} is set, so BLOCKER2_URL is ignored" in r.sides[2].notes


def test_typed_neutral_side_2_still_uses_the_neutral_url():
    r = S.resolve({"PIHOLE2_URL": "http://p2/api", "BLOCKER2_URL": "http://t:5380", "BLOCKER2_TYPE": "technitium"})
    assert r.sides[2].style == "new" and r.sides[2].provider == "technitium"


@pytest.mark.parametrize("env,disagree", [
    ({"PROVIDER": "pihole", "BLOCKER_TYPE": "pihole", "BLOCKER_URL": "http://h"}, False),
    ({"PROVIDER": "pihole", "BLOCKER_URL": "http://h"}, False),
    ({"BLOCKER_TYPE": "adguard", "BLOCKER_URL": "http://h"}, False),
    ({"PROVIDER": "pihole", "BLOCKER_TYPE": "adguard", "BLOCKER_URL": "http://h"}, True),
])
def test_provider_and_type_disagreement_note(env, disagree):
    notes = S.resolve(env).sides[1].notes
    assert any("disagree" in n for n in notes) == disagree


def test_user_facing_error_texts():
    assert S.resolve({"BLOCKER_URL": "http://h", "BLOCKER_TYPE": "unbound"}).sides[1].error == (
        "BLOCKER_TYPE='unbound' is not one of pihole, adguard, technitium, blocky, telltale")
    assert S.resolve({"BLOCKER_URL": "http://h:53"}).sides[1].error == (
        "BLOCKER_URL points at port 53, the DNS port. Use the address of the web interface instead "
        "(the one you open in a browser)")


def test_a_bound_slot_forwards_every_call_exactly():
    from core.providers import Slot, Surface
    calls = []

    def rec(name):
        async def op(*args):
            calls.append((name, *args))
            return {"op": name}
        return op
    fake = Surface(provider="pihole", get_stats=rec("stats"), toggle_blocking=rec("toggle"),
                   trigger_filter_update=rec("update"), query_poller=rec("poller"),
                   add_ws_client=lambda q: calls.append(("add", q)), remove_ws_client=lambda q: calls.append(("remove", q)),
                   reset_watermark=lambda: calls.append(("reset",)), drop_session=rec("drop"),
                   scan=rec("scan"))
    slot = Slot(1)
    assert asyncio.run(slot.toggle_blocking("c", False)) == {"error": "waiting for the ad-blocker"}
    slot.add_ws_client("early")
    slot.target = fake
    slot.bound.set()

    async def go():
        await slot.get_stats("c")
        await slot.toggle_blocking("c", False, 30)
        await slot.trigger_filter_update("c")
        await slot.query_poller("c")
        slot.add_ws_client("q")
        slot.remove_ws_client("q")
        await slot.drop_session("c")
        await slot.scan("c", "example.com")
    asyncio.run(go())
    assert calls == [("stats", "c"), ("toggle", "c", False, 30), ("update", "c"), ("poller", "c"), ("add", "q"),
                     ("remove", "q"), ("drop", "c"), ("scan", "c", "example.com")]


# ── AdGuard Home that hasn't finished its setup ──────────────────────────────

AGH_SETUP = {p: (302, "", {"location": p.rsplit("/", 1)[0] + "/install.html"})
             for p in ("/", "/control/status", "/api/auth", "/api/user/session/get", "/api/blocking/status")}


def test_identify_recognizes_adguard_setup():
    async def go():
        async with _server(AGH_SETUP) as c:
            return await identify(c, "http://h:3000")
    assert asyncio.run(go()) == (None, "adguard-setup")


@pytest.mark.parametrize("typed", [False, True], ids=["detected", "typed"])
def test_settle_waits_for_adguard_setup_then_detects(typed, caplog):
    import logging
    env = {"BLOCKER_URL": "http://h:3000", "BLOCKER_USERNAME": "u", "BLOCKER_PASSWORD": "p"}
    if typed:
        env["BLOCKER_TYPE"] = "adguard"
    app = _fresh_app(env)
    caplog.set_level(logging.INFO, logger="ph-intercept")
    sleeps = _run_settle(app, 1, [(None, "adguard-setup")] * 4 + [("adguard", "")], caplog)
    story = _story(caplog)
    assert story[0] == (logging.INFO, "  P1  waiting for AdGuard Home at http://h:3000 to finish its setup (open it in a browser)")
    assert app._P1.provider == "adguard" and len(sleeps) == 4
    assert any(f"● {'confirmed' if typed else 'detected'} after" in m for _, m in story)


def test_a_changed_reason_is_logged_once_more(caplog):
    import logging
    app = _fresh_app({"BLOCKER_URL": "http://h:3000"})
    caplog.set_level(logging.INFO, logger="ph-intercept")
    _run_settle(app, 1, [(None, "unreachable")] * 2 + [(None, "adguard-setup")] * 2 + [("adguard", "")], caplog)
    waits = [m for _, m in _story(caplog) if "waiting for" in m]
    assert waits == ["  P1  waiting for http://h:3000 to answer",
                     "  P1  waiting for AdGuard Home at http://h:3000 to finish its setup (open it in a browser)"]


# ── Startup report order: player 1 first ─────────────────────────────────────

@pytest.mark.parametrize("env", [
    {"BLOCKER_URL": "http://h1"},
    {"BLOCKER_URL": "http://h1", "BLOCKER2_URL": "http://h2"},
    {"BLOCKER_URL": "http://h1", "PIHOLE2_URL": "http://h2/api"},
], ids=["p2-not-configured", "both-detected", "p2-mirrors-p1"])
def test_player_1_reports_before_player_2(env, caplog, tmp_path):
    import logging
    from starlette.testclient import TestClient
    app = _fresh_app(env)
    app.mp_set_mode.__globals__["_SESSION_FILE"] = tmp_path / "2p"
    calls = {"n": 0}

    async def slow_p1(client, root):
        if "h1" in root:
            calls["n"] += 1
            await asyncio.sleep(0.2 if calls["n"] == 1 else 0)   # player 1 answers later than player 2
        return ("pihole", "")
    caplog.set_level(logging.INFO, logger="ph-intercept")
    with patch.object(app, "identify", slow_p1), TestClient(app.app):
        import time
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not any("  P2  " in r.getMessage() for r in caplog.records):
            time.sleep(0.05)
    lines = [r.getMessage() for r in caplog.records if r.name == "ph-intercept"]
    first_p1 = next(i for i, l in enumerate(lines) if l.startswith("  P1  "))
    first_p2 = next(i for i, l in enumerate(lines) if l.startswith("  P2  "))
    assert first_p1 < first_p2, lines
