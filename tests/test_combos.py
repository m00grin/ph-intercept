"""Every pairwise settings combination from tests/combos.yaml, end to end in-process:
settings resolve, both sides start with the right ad-blocker, the startup report never
shows a secret, the page and routes honour READ_ONLY, HIDE_*, RETURN_URL, and the
dashboard and ignore settings."""
import asyncio
import importlib
import logging
import os
import sys
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, os.path.dirname(__file__))
from combos import all_combos, env_for, pairwise, allowed, DIMS, NAMES  # noqa: E402

COMBOS = all_combos()


def test_the_set_is_stable_and_covers_every_allowed_pair():
    a, b = pairwise(), pairwise()
    assert a == b and 20 <= len(a) <= 80
    import itertools
    covered = {((x, c[x]), (y, c[y])) for c in a for x, y in itertools.combinations(NAMES, 2)}
    for x, y in itertools.combinations(NAMES, 2):
        for vx in DIMS[x]:
            for vy in DIMS[y]:
                if allowed({x: vx, y: vy}):
                    assert ((x, vx), (y, vy)) in covered
    assert all(allowed(c) for c in a) and all(allowed(c) for _, c in COMBOS)


def _app(env):
    for m in [k for k in sys.modules if k.startswith("core") or k == "app"]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=True):
        return importlib.import_module("app")


@pytest.mark.parametrize("name,combo", COMBOS, ids=[n for n, _ in COMBOS])
def test_combination(name, combo, tmp_path, caplog):
    env = env_for(combo, tmp_path)
    caplog.set_level(logging.DEBUG, logger="ph-intercept")
    app = _app(env)
    p1, p2 = combo["p1"], (None if combo["p2"] == "none" else combo["p2"])

    # Settings resolve to the intended sides, without errors.
    for slot in (1, 2):
        assert app.RESOLVED.sides[slot].error is None, (slot, app.RESOLVED.sides[slot].error)

    # Startup: new-style sides are confirmed by a fake detector; then both report.
    async def found(slot):
        async def identify(client, root):
            return (p1 if slot == 1 else p2), ""
        with patch.object(app, "identify", identify):
            await app._settle(slot, None)
    with patch.dict(os.environ, env, clear=True):
        if app.SIDE1.style == "new":
            asyncio.run(found(1))
        else:
            app._report_side(1)
        if p2 and app.SIDE2.style == "new":
            asyncio.run(found(2))
        elif not (app.SIDE1.style == "new" and isinstance(app._P2, app.Slot) and app.SIDE2.style == "legacy"):
            app._report_side(2)
    assert app._side_provider(1) == p1
    if p2:
        assert app._side_provider(2) == p2
    else:
        assert app._side_provider(2) in ("", p1) and not app.TWO_PLAYER_LOCAL_CONFIGURED
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "Sw0rdfish" not in text, "a secret reached the log"
    assert "not started" not in text, text

    c = TestClient(app.app, raise_server_exceptions=False)
    seen = {}
    real = app.templates.TemplateResponse

    def capture(request, tpl, ctx):
        seen.update(ctx)
        return real(request, tpl, ctx)
    with patch.object(app.templates, "TemplateResponse", capture):
        page = c.get("/")
    assert page.status_code == 200 and "Sw0rdfish" not in page.text
    assert seen["read_only"] is combo["read_only"]
    assert seen["hide_client"] is combo["hide_client"] and seen["hide_domain"] is combo["hide_domain"]
    assert seen["bg_config"]["return_url"] == {"none": "", "https": "https://home.example/", "script": ""}[combo["return_url"]]
    assert seen["bg_mode"] == ("starfield" if combo["background"] == "starfield" else "image")
    if combo["dashboard"] == "set" and app.SIDE1.style == "new":
        assert seen["pihole_dashboard"] == "https://dash1.example/"

    # Writes are refused in read-only mode, and allowed (to the fake) otherwise.
    async def fake(*a):
        return {"ok": True}
    with patch.object(app, "toggle_blocking", fake), patch.object(app, "trigger_filter_update", fake):
        r = c.post("/api/pihole/toggle", json={"enable": True})
    assert r.status_code == (403 if combo["read_only"] else 200)

    # Scans: off in read-only; with HIDE_DOMAIN a plain domain is refused.
    app._http_client = "C"
    r = c.get("/api/pihole/scan?domain=a.example")
    if combo["read_only"]:
        assert r.status_code == 403
    elif combo["hide_domain"]:
        assert r.json() == {"error": "target no longer tracked"}

    # Ignore lists reach the provider that will use them.
    from core.config import ignore_patterns
    d1, c1 = ignore_patterns(p1, 1)
    if combo["ignore"] == "shared":
        assert any(p.pattern == r"\.lan$" for p in d1)
    if combo["ignore"] == "per_side" and app.SIDE1.style == "new":
        assert any(p.pattern == r"^10\.0\.0\.1$" for p in c1)

    # TLS: an "off" setting turns verification off for that side.
    if combo["tls"] == "https_noverify":
        assert app._VERIFY_SSL is False


# Fixed 2026-11-24. Finding 4: older side-2 names for another ad-blocker than side 1 are dropped without a word
def test_finding_mismatched_older_side_two_names_are_explained(caplog):
    env = {"BLOCKER_URL": "http://a:3000", "BLOCKER_TYPE": "adguard", "BLOCKER_USERNAME": "u", "BLOCKER_PASSWORD": "p",
           "TECHNITIUM2_URL": "http://t2:5380", "TECHNITIUM2_TOKEN": "tok", "RETURN_URL": "", "BG_IMAGE": ""}
    caplog.set_level(logging.INFO, logger="ph-intercept")
    app = _app(env)

    async def identify(client, root):
        return "adguard", ""
    with patch.object(app, "identify", identify), patch.dict(os.environ, env, clear=True):
        asyncio.run(app._settle(1, None))
        app._report_side(2)
    assert any("TECHNITIUM2_URL" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("env", [
    {"BLOCKER_URL": "http://a:3000", "BLOCKER_TYPE": "adguard", "BLOCKER_USERNAME": "u", "BLOCKER_PASSWORD": "p"},
    {"PROVIDER": "adguard", "ADGUARD_URL": "http://a:3000/control", "ADGUARD_PASSWORD": "p"},
])
def test_mismatched_older_side_two_names_say_what_to_use(env, caplog):
    from core import banner as B
    env = {**env, "TECHNITIUM2_URL": "http://t2:5380", "TECHNITIUM2_TOKEN": "tok", "RETURN_URL": "", "BG_IMAGE": ""}
    caplog.set_level(logging.INFO, logger="ph-intercept")
    app = _app(env)
    if app.SIDE1.style == "new":
        async def identify(client, root):
            return "adguard", ""
        with patch.object(app, "identify", identify):
            asyncio.run(app._settle(1, None))
    with patch.object(app, "_COLOR", True):
        app._report_side(2)
    msg = ("not started: TECHNITIUM2_URL is set, but player 1 uses AdGuard Home. Player 2's older settings only work "
           "with the same ad-blocker as player 1; for a different one, use BLOCKER2_URL and BLOCKER2_TYPE")
    assert (logging.WARNING, B.problem(2, msg, True)) in [(r.levelno, r.getMessage()) for r in caplog.records]


def test_no_stray_settings_means_a_plain_not_configured(caplog):
    caplog.set_level(logging.INFO, logger="ph-intercept")
    app = _app({"PROVIDER": "adguard", "ADGUARD_URL": "http://a/control", "RETURN_URL": "", "BG_IMAGE": ""})
    app._report_side(2)
    assert [r.levelno for r in caplog.records if r.name == "ph-intercept"] == [logging.INFO]


def test_a_broken_same_type_side_two_is_not_called_a_mismatch(caplog):
    caplog.set_level(logging.INFO, logger="ph-intercept")
    app = _app({"PROVIDER": "adguard", "ADGUARD_URL": "http://a/control", "ADGUARD2_URL": "http://CHANGE.ME/control",
                "RETURN_URL": "", "BG_IMAGE": ""})
    assert not app.TWO_PLAYER_LOCAL_CONFIGURED
    app._report_side(2)
    assert [r.levelno for r in caplog.records if r.name == "ph-intercept"] == [logging.INFO]
