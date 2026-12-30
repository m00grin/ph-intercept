"""READ_ONLY on a wall display: controls that can't be used aren't drawn as if they could."""
from pathlib import Path

HUD = (Path(__file__).resolve().parents[1] / "static/js/hud.js").read_text()


def test_list_update_arrows_are_hidden_in_read_only():
    assert HUD.count("if (!window.READ_ONLY) {") == 2, "both players' list-update arrows are drawn only when writable"
    assert "C.P1.arrowHitbox = window.READ_ONLY ? { x: 0, y: 0, w: 0, h: 0 }" in HUD
    assert "C.P2.arrowHitbox = window.READ_ONLY ? { x: 0, y: 0, w: 0, h: 0 }" in HUD


SETTINGS = (Path(__file__).resolve().parents[1] / "static/js/settings.js").read_text()


def test_2_player_switch_is_left_out_in_read_only():
    # 2.0: the 2-player entry moved from the corner panel to the SETTINGS window's PLAYERS tab.
    assert "'2p-mode'" not in HUD
    assert "...(window.TWO_PLAYER_ENABLED !== false && !window.READ_ONLY ? [['players', 'PLAYERS']] : [])" in SETTINGS
