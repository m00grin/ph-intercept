"""Corners the other browser tests don't reach: steering by touch, each row of the settings menu, the pause menu
each ad-blocker gets, satellites and shooting stars, and coming back to a page while blocking is paused.

Requires the dev server running on http://localhost:8005.
"""
import json

import pytest
from playwright.sync_api import Page

from tests.test_browser_everything import errors, play, server  # noqa: F401

PRESS = """k => { const i = __t.hud.settingsMenuItems.find(i => i.key === k), h = i.hitbox;
  __t.click(h.x + h.w / 2, h.y + h.h / 2); }"""


def settings(page: Page):
    return page.evaluate("() => JSON.parse(localStorage.getItem('ph_display') || '{}')")


def test_each_switch_in_the_menu_flips_saves_and_flips_back(page: Page, errors):  # noqa: F811
    page.set_viewport_size({"width": 1400, "height": 860})
    play(page)
    page.evaluate("() => __phTest.openMenu('settings')")
    page.wait_for_function("() => (__t.hud.settingsMenuItems || []).length > 4")
    keys = page.evaluate("() => __t.hud.settingsMenuItems.filter(i => !i.disabled).map(i => i.key)")
    switches = [k for k in ("friendlies", "domain", "client", "crt", "autohide", "gunner") if k in keys]
    assert {"friendlies", "domain", "crt", "autohide", "gunner"} <= set(switches)
    for key in switches:
        before = settings(page)
        page.evaluate(PRESS, key)
        page.wait_for_timeout(250)
        after = settings(page)
        assert after != before, f"{key} wasn't saved"
        if key == "crt":
            assert page.evaluate("() => document.body.classList.contains('crt-on')") is not page.evaluate(
                "() => document.body.classList.contains('crt-cooling')")
        page.evaluate(PRESS, key)
        page.wait_for_timeout(250)
        again = settings(page)
        assert {k: v for k, v in again.items() if k in before} == before, f"{key} didn't flip back"
    assert not errors


def test_a_finger_steers_the_ship(page: Page, errors, browser_name):  # noqa: F811
    """A touchscreen laptop: the ship follows the drag from anywhere, and the lift isn't taken for a tap."""
    if browser_name != "chromium":
        pytest.skip("real touches come from Chromium's own tools")
    page.set_viewport_size({"width": 1200, "height": 800})
    play(page, display={"gunner": True})
    cdp = page.context.new_cdp_session(page)

    def touch(kind, *points):
        cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [{"x": x, "y": y} for x, y in points]})
    start = page.evaluate("() => __t.P1.shipX")
    touch("touchStart", (500, 300))
    for i in range(1, 21):
        touch("touchMove", (500 + i * 12, 300 + i * 2))
        page.wait_for_timeout(16)
    page.wait_for_timeout(400)
    moved = page.evaluate("() => __t.P1.shipX") - start
    assert moved > 150, moved
    for i in range(1, 61):   # far past the edge: it stops there, and turning back answers at once
        touch("touchMove", (740 + i * 7, 340))
    page.wait_for_timeout(600)
    edge = page.evaluate("() => __t.P1.shipX")
    assert edge <= 1200
    touch("touchMove", (1060, 340))
    page.wait_for_timeout(300)
    assert page.evaluate("() => __t.P1.shipX") < edge - 40
    touch("touchEnd")
    assert page.evaluate("() => __phTest.state().settingsMenu") is None
    assert not errors


@pytest.mark.parametrize("provider, rows, first", [("pihole", 4, 10), ("adguard", 6, 30), ("technitium", 5, 60),
                                                   ("telltale", 5, 60), ("blocky", 4, 10)])
def test_each_ad_blocker_gets_its_own_pause_menu(page: Page, errors, provider, rows, first):  # noqa: F811
    sent = []
    page.on("request", lambda r: sent.append(json.loads(r.post_data)) if r.url.endswith("/toggle") else None)
    page.add_init_script(f"Object.defineProperty(window, 'PROVIDER', {{ get: () => '{provider}', set() {{}} }});")
    page.set_viewport_size({"width": 1400, "height": 860})
    play(page)
    page.evaluate("() => __phTest.openMenu('shield')")
    page.wait_for_function("() => (__t.P1.shieldMenuItems || []).length > 2")
    assert page.evaluate("() => __t.P1.shieldMenuItems.length") == rows
    page.evaluate("() => { const h = __t.P1.shieldMenuItems[0].hitbox; __t.click(h.x + h.w / 2, h.y + h.h / 2); }")
    page.wait_for_function("() => __phTest.state().blockingEnabled === false", timeout=5000)
    assert sent and sent[-1]["enable"] is False and sent[-1]["timer"] == first
    assert not errors


def test_satellites_and_shooting_stars(page: Page, errors):  # noqa: F811
    play(page, display={"bg": "starfield", "bgMode": "starfield"})
    page.evaluate("""() => { window.applyBgMode('starfield'); transients.length = 0;
      const t = performance.now(), real = Math.random;
      for (let i = 0; i < 40; i++) { spawnSatellite(t - 9000 * (i % 9)); spawnMeteor(t + i * 40); }
      Math.random = () => 0.05; spawnSatellite(t); Math.random = real; }""")
    assert page.evaluate("() => new Set(transients.map(t => t.type || t.kind)).size") >= 3
    page.wait_for_function("() => !transients.some(t => t.kind === 'meteor')", timeout=8000)
    page.evaluate("() => { for (const s of transients) s.start = performance.now() - s.dur + 200; }")
    page.wait_for_function("() => transients.length === 0", timeout=8000)
    page.evaluate("() => { nextSatDelay = 0; nextMeteorDelay = 0; }")
    page.wait_for_function("() => lastSatSpawn > 0 && lastMeteorSpawn > 0 && nextSatDelay > 0 && nextMeteorDelay > 0", timeout=5000)
    assert not errors


@pytest.mark.parametrize("gone, docked", [(5_000, True), (900_000, False)])
def test_coming_back_while_blocking_is_paused(page: Page, errors, server, gone, docked):  # noqa: F811
    server["blocking"] = not docked
    server["timer"] = 55 if docked else None
    page.add_init_script(f"sessionStorage.setItem('ph_block_timer', JSON.stringify({{wallOffAt: Date.now() - {gone}, duration: 60000}}));")
    page.goto("http://localhost:8005/")
    page.wait_for_function("() => window.__t && !document.getElementById('splash-canvas')", timeout=20000)
    page.wait_for_function("want => __phTest.state().blockingEnabled === want", arg=not docked, timeout=10000)
    if docked:
        assert page.evaluate("() => __phTest.state().carrierState") == "present"
        assert 0 < page.evaluate("() => __t.P1.blockingDuration") <= 60000
    else:
        assert page.evaluate("() => sessionStorage.getItem('ph_block_timer')") is None
    assert not errors
