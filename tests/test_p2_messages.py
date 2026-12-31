"""Turning on 2-player without a second side names the setting that fits the user's
compose: BLOCKER2_URL next to BLOCKER_* settings, the ad-blocker's own *2_URL next to
older ones, and whatever the user did set for player 2, exactly as set."""
import importlib
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

SETTING = re.compile(r"\b[A-Z0-9]+_(?:URL|PASSWORD|USERNAME|TOKEN)\b")


def enable(env, tmp_path):
    for m in [k for k in sys.modules if k == "app" or k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=True):
        app = importlib.import_module("app")
    app.mp_set_mode.__globals__["_SESSION_FILE"] = tmp_path / "2p"
    with TestClient(app.app) as c:
        r = c.post("/api/2p/mode", json={"mode": "local"})
    return r.status_code, r.json().get("error", "")


@pytest.mark.parametrize("env,named", [
    ({"BLOCKER_URL": "http://192.0.2.1"}, "BLOCKER2_URL"),
    ({"BLOCKER_URL": "http://192.0.2.1", "BLOCKER_TYPE": "adguard"}, "BLOCKER2_URL"),
    ({"BLOCKER_URL": "http://192.0.2.1", "BLOCKER_TYPE": "blocky"}, "BLOCKER2_URL"),
    ({}, "PIHOLE2_URL"),
    ({"PIHOLE_URL": "http://192.0.2.1/api"}, "PIHOLE2_URL"),
    ({"PROVIDER": "adguard", "ADGUARD_URL": "http://192.0.2.1/control"}, "ADGUARD2_URL"),
    ({"PROVIDER": "technitium", "TECHNITIUM_URL": "http://192.0.2.1:5380"}, "TECHNITIUM2_URL"),
    ({"PROVIDER": "blocky", "BLOCKY_URL": "http://192.0.2.1:4000"}, "BLOCKY2_URL"),
    ({"BLOCKER_URL": "http://192.0.2.1", "BLOCKER_TYPE": "telltale", "BLOCKER_TOKEN": "tt_1_x"}, "BLOCKER2_URL"),
    ({"PROVIDER": "telltale", "TELLTALE_URL": "http://192.0.2.1:8053", "TELLTALE_TOKEN": "tt_1_x"}, "TELLTALE2_URL"),
], ids=["new", "new-typed-adguard", "new-typed-blocky", "empty", "legacy-pihole", "legacy-adguard",
        "legacy-technitium", "legacy-blocky", "new-typed-telltale", "legacy-telltale"])
def test_unconfigured_player_2_names_the_matching_setting(env, named, tmp_path):
    status, error = enable(env, tmp_path)
    assert status == 400 and named in error, error
    assert set(SETTING.findall(error)) <= {named}, error


@pytest.mark.parametrize("env,named", [
    ({"BLOCKER_URL": "http://192.0.2.1", "BLOCKER2_URL": "http://CHANGE.ME"}, "BLOCKER2_URL"),
    ({"BLOCKER_URL": "http://192.0.2.1", "PIHOLE2_URL": "http://CHANGE.ME/api"}, "PIHOLE2_URL"),
    ({"PIHOLE_URL": "http://192.0.2.1/api", "PIHOLE2_URL": "192.0.2.2/api"}, "PIHOLE2_URL"),
    ({"PROVIDER": "adguard", "ADGUARD_URL": "http://192.0.2.1/control", "ADGUARD2_URL": "http://CHANGE.ME/control"},
     "ADGUARD2_URL"),
], ids=["new-placeholder", "new-p1-legacy-p2", "legacy-bad-scheme", "legacy-adguard-placeholder"])
def test_a_set_player_2_is_named_as_set(env, named, tmp_path):
    status, error = enable(env, tmp_path)
    assert status == 400 and named in error, error


# ── Naming player 2's ad-blocker ─────────────────────────────────────────────

@pytest.mark.parametrize("p1,provider,short,expected", [
    ("pihole", "pihole", "Pi-hole", "Pi-hole 2"),
    ("adguard", "adguard", "AdGuard", "AdGuard 2"),
    ("pihole", "adguard", "AdGuard", "player 2's AdGuard Home"),
    ("technitium", "blocky", "Blocky", "player 2's Blocky"),
    (None, "technitium", "Technitium", "player 2's Technitium"),
    ("telltale", "telltale", "TelltaleDNS", "TelltaleDNS 2"),
    ("blocky", "telltale", "TelltaleDNS", "player 2's TelltaleDNS"),
])
def test_player_2_is_a_second_one_only_beside_the_same_kind(p1, provider, short, expected):
    from core import config
    saved = config.SIDES[1].provider
    config.SIDES[1].provider = p1
    try:
        assert config.p2_name(provider, short) == expected
        assert config.p2_name_cap(provider, short) == expected[0].upper() + expected[1:]
    finally:
        config.SIDES[1].provider = saved


def test_the_2_player_panel_and_menu_follow_the_same_rule():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    # 2.0: the 2-player switch lives in the settings window's PLAYERS tab (settings.js).
    panel = (root / "static/js/settings.js").read_text()
    assert "p2 === (window.PROVIDER || 'pihole') ? `A second ${name} is connected.` : `Player 2: ${name} is connected.`" in panel
    # 2.0: the menu's dashboard row is logos with no text. In local 2P there's always a logo for
    # player 2, and both carry the player number, since two logos of the same kind look alike.
    menu = (root / "static/js/hud.js").read_text()
    assert "if (S.twoPlayerMode === 'local') _links.push({ side: 2," in menu
    assert "const _numbered = _links.length > 1;" in menu
    assert "ctx.fillText(String(L.side)," in menu
