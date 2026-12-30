"""The ship selector and the hangar with all 12 ships they can hold: on every screen, each ship is on the screen,
clear of its name, and can be picked. On a phone on its side the menu draws smaller to fit.

Requires the dev server running on http://localhost:8005.
"""
import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.test_browser_everything import errors, play, server  # noqa: F401


def ship(i):
    cols, rows = [(29, 40), (29, 12), (15, 15), (3, 3), (11, 40)][i % 5]
    return {"id": f"full{i:03d}x", "name": f"W{i:02d}WWWWWWW", "rows": ["1" * cols] * rows, "quotes": [], "split": None, "savedAt": 1,
            "guns": [{"c": 0, "r": 0, "type": "laser"}],
            "flares": [{"c": 0, "r": rows - 1, "size": 1, "len": 1, "shape": "arch", "fire": False}]}


def fill(page: Page, theirs, own):
    ships = [ship(i) for i in range(theirs + own)]
    body = {"ships": ships[:theirs], "trash": [], "versions": {}, "writable": False, "read_only": False,
            "limits": {"ships": 12, "palette": 24, "cols": 29, "rows": 40}}
    page.route("**/api/ships", lambda r: r.fulfill(json=body))
    page.add_init_script(f"Object.defineProperty(window, 'CUSTOM_SHIPS', {{ value: {json.dumps(ships[:theirs])}, writable: false }});"
                         f"localStorage.setItem('ph_hangar_local', JSON.stringify({json.dumps(ships[theirs:])}));")


FULL_SIZE = [(800, 480), (1024, 600), (800, 600), (768, 1024), (1366, 650), (1440, 900), (3840, 2160)]
SMALLER = [(568, 320), (667, 375), (740, 360), (812, 375), (844, 390), (932, 430)]


@pytest.mark.parametrize("size", FULL_SIZE + SMALLER, ids=lambda s: f"{s[0]}x{s[1]}")
@pytest.mark.parametrize("two", [False, True])
def test_every_ship_is_on_the_screen(page: Page, errors, size, two):  # noqa: F811
    page.set_viewport_size({"width": size[0], "height": size[1]})
    fill(page, 9, 3)
    play(page, two)
    for side in ("P1", "P2") if two else ("P1",):
        got = page.evaluate("""async side => {
          const P = __t[side], frame = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))), off = [];
          P.shipMenuOpen = true; await frame();
          const items = P.shipMenuItems, box = P.shipMenuPopupBox;
          for (const i of items) { const h = i.hitbox;
            if (h.x < 0 || h.y < box.y || box.y < 0 || h.x + h.w > innerWidth || h.y + h.h > innerHeight) off.push(i.ship); }
          P.shipMenuOpen = false; await frame();
          return { off, shown: items.map(i => i.ship), all: Ships.pickerList(), w: items[0].hitbox.w }; }""", side)
        assert not got["off"], got["off"]
        assert got["shown"] == got["all"] and len(got["all"]) == 12 + 10
        assert got["w"] in (85, 90) if size in FULL_SIZE else got["w"] >= 45, got["w"]
    assert not errors


def test_a_ship_in_the_smaller_menu_can_be_flown(page: Page, errors):  # noqa: F811
    page.set_viewport_size({"width": 667, "height": 375})
    fill(page, 12, 0)
    play(page)
    page.evaluate("() => __phTest.openMenu('ship')")
    page.wait_for_function("() => __t.P1.shipMenuItems.length > 5")
    page.evaluate("() => { const h = __t.P1.shipMenuItems.find(i => i.ship === 'custom:full011x').hitbox; __t.click(h.x + h.w / 2, h.y + h.h / 2); }")
    page.wait_for_function("() => __t.P1.currentShip === 'custom:full011x'", timeout=8000)
    assert not errors


@pytest.mark.parametrize("size", [(390, 844), (667, 375), (1440, 900)], ids=lambda s: f"{s[0]}x{s[1]}")
def test_the_hangar_strip_scrolls_to_every_ship(page: Page, errors, size):  # noqa: F811
    page.set_viewport_size({"width": size[0], "height": size[1]})
    fill(page, 12, 0)
    play(page)
    page.evaluate("() => Ships.openEditor({})")
    chips = page.locator("#hangar-win .hg-ship")
    expect(chips).to_have_count(12, timeout=15000)
    for i in (11, 0, 6):
        chips.nth(i).click()
        expect(chips.nth(i)).to_have_class(re.compile(r"\bon\b"))
        expect(chips.nth(i)).to_be_in_viewport(ratio=0.5)
    expect(page.locator("#hangar-win .hg-new")).to_be_in_viewport()
    assert not errors
