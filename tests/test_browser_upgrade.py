"""Someone who used 1.8.0 opens 2.0: the choices saved in their browser still hold, nothing new turns itself on, and no
sound is downloaded or played. Damaged saved settings never stop the page.

Requires the dev server on http://localhost:8005.
"""
import json

import pytest
from playwright.sync_api import Page

BASE = "http://localhost:8005"
HOOK = "  const _gunnerHeld = action"
PROBE = """  window.__u = () => ({ ship: P1.currentShip, p2: P2.currentShip, friendlies: showFriendlies, domain: showDomain, client: showClient, autohide: hudAutoHide, crt: crtEnabled, read: readLevel, gunner: gunnerMode, bg: bgMode });
"""
OLD = {"friendlies": False, "domain": False, "client": True, "autohide": True, "crt": True, "read": 2}   # what 1.8.0 writes
KEYS = ["ph_display", "ph_bg", "ph_ship", "ph_p2_ship", "ph_sound", "ph_sound_mix", "ph_hangar_local", "ph_splash_t"]
DAMAGE = ["", "null", "[]", "{", "0", '"x"', '{"x":', "NaN", '{"mode":5,"preset":{},"on":"yes","db":"loud","scape":"gone","read":99,"gunner":"no"}', '[null,1,{"id":"abcdef","name":"X","rows":[]}]', "[1e999]"]


def _open(page: Page, storage: dict):
    errors, sound = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if "Render error" in m.text else None)
    page.on("request", lambda r: sound.append(r.url) if "/sound/" in r.url else None)
    page.add_init_script("for (const [k, v] of Object.entries(%s)) localStorage.setItem(k, v);" % json.dumps(storage))

    def game(route):
        js = route.fetch().text()
        assert js.count(HOOK) == 1
        route.fulfill(body=js.replace(HOOK, PROBE + HOOK), content_type="text/javascript")
    page.route("**/static/js/game.js*", game)
    page.goto(BASE + "/")
    page.wait_for_function("() => window.__u && !document.getElementById('splash-canvas')", timeout=10000)
    page.wait_for_timeout(700)
    return errors, sound


def test_a_1_8_browser_keeps_its_choices_and_nothing_new_turns_on(page: Page):
    errors, sound = _open(page, {"ph_display": json.dumps(OLD), "ph_ship": "serenity", "ph_p2_ship": "pes",
                                 "ph_bg": json.dumps({"mode": "outrun", "preset": "nebula"})})
    now = page.evaluate("() => __u()")
    assert now == {"ship": "serenity", "p2": "pes", **OLD, "gunner": False, "bg": "outrun"}
    page.mouse.click(400, 300)
    page.keyboard.press("Space")
    page.wait_for_timeout(600)
    assert not sound and not errors


def test_a_new_browser_is_quiet_too(page: Page):
    errors, sound = _open(page, {})
    page.mouse.click(400, 300)
    page.wait_for_timeout(600)
    assert page.evaluate("() => __u().gunner") is False
    assert not sound and not errors


@pytest.mark.parametrize("bad", DAMAGE, ids=range(len(DAMAGE)))
def test_damaged_saved_settings_never_stop_the_page(page: Page, bad):
    errors, _ = _open(page, {k: bad for k in KEYS})
    now = page.evaluate("() => __u()")
    assert page.evaluate("k => !!Ships.get(k)", now["ship"]) and page.evaluate("k => !!Ships.get(k)", now["p2"])
    page.evaluate("() => window.PhSettings.open()")
    page.wait_for_timeout(300)
    assert not errors, errors[:3]


def test_a_ship_that_no_longer_exists_falls_back(page: Page):
    errors, _ = _open(page, {"ph_ship": "custom:zzzzzz", "ph_p2_ship": "custom:yyyyyy"})
    assert page.evaluate("() => [__u().ship, __u().p2]") == ["protector", "falcon"]
    assert not errors
