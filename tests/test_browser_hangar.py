"""The HANGAR window in a real browser: Tab stays inside it, the color row is one tab stop that
arrow keys move through (with spoken names), and a ship goes out as a file and comes back in only
after the server's check. Nothing is saved: export and import write nothing on the server, and
drafts stay in this test browser. Sound stays off.

Requires the dev server running on http://localhost:8005.
"""
import json

import pytest
from playwright.sync_api import Page, expect

BASE = "http://localhost:8005"


@pytest.fixture
def errors(page: Page):
    seen = []
    # WebKit reports a request cut off by leaving the page this way; every request here is to our own server.
    page.on("pageerror", lambda e: None if str(e).endswith("due to access control checks.") else seen.append(str(e)))
    page.add_init_script("localStorage.setItem('ph_sound', JSON.stringify({on: false, db: -12}));")
    return seen


def open_hangar(page: Page):
    page.goto(BASE + "/")
    # The game takes the keyboard once, as the splash ends; nobody can open the hangar before that.
    page.wait_for_function("() => window.Ships && window.Ships.openEditor && !document.getElementById('splash-canvas')"
                           " && document.getElementById('pihole-canvas').hasAttribute('tabindex')", timeout=15000)
    page.evaluate("() => window.Ships.openEditor({})")
    page.wait_for_selector("#hangar-overlay.open #hangar-win")
    page.wait_for_function("() => document.querySelectorAll('#hangar-win .hg-swatch').length > 20")


def inside_window(page: Page) -> bool:
    return page.evaluate("() => document.getElementById('hangar-win').contains(document.activeElement)")


def test_tab_and_shift_tab_stay_inside_the_window(page: Page, errors):
    open_hangar(page)
    for _ in range(40):
        page.keyboard.press("Tab")
        assert inside_window(page)
    for _ in range(40):
        page.keyboard.press("Shift+Tab")
        assert inside_window(page)
    assert not errors


def test_colors_are_one_tab_stop_and_arrows_pick(page: Page, errors):
    open_hangar(page)
    radios = page.locator("#hangar-win .hg-swatches [role=radio]")
    assert page.evaluate("() => [...document.querySelectorAll('#hangar-win .hg-swatches [role=radio]')]"
                         ".filter(b => b.tabIndex === 0).length") == 1
    checked = page.locator("#hangar-win .hg-swatches [aria-checked=true]")
    checked.focus()
    before = checked.get_attribute("aria-label")
    assert "color" in before and not before.startswith("Color ")
    page.keyboard.press("ArrowRight")
    after = page.locator("#hangar-win .hg-swatches [aria-checked=true]")
    assert after.get_attribute("aria-label") != before
    assert page.evaluate("() => document.activeElement.getAttribute('aria-checked')") == "true"
    assert radios.count() > 20 and not errors


def draw_a_ship(page: Page, name: str):
    grid = page.locator("#hangar-win .hg-grid")
    box = grid.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.click(x, y)
    page.keyboard.press("g")
    page.mouse.click(x, y)
    page.keyboard.press("e")
    page.mouse.click(x, y)
    page.locator("#hangar-win .hg-input").fill(name)


def test_export_then_import_comes_back_checked(page: Page, errors, tmp_path):
    open_hangar(page)
    draw_a_ship(page, "Tripper")
    page.locator("#hangar-win .hg-more summary").click()
    with page.expect_download() as dl:
        page.get_by_role("button", name="Save this ship as a file to share").click()
    path = tmp_path / dl.value.suggested_filename
    dl.value.save_as(path)
    assert path.name == "tripper.ship.json"
    data = json.loads(path.read_text())
    assert data["kind"] == "ph-intercept ship" and data["ship"]["name"] == "TRIPPER" and "id" not in data["ship"]

    page.locator("#hangar-win input[type=file]").set_input_files(str(path))
    expect(page.locator("#hangar-win .hg-status")).to_contain_text("Checked: TRIPPER passed every rule")
    assert not errors


def test_a_bad_file_is_refused_with_the_reason(page: Page, errors, tmp_path):
    open_hangar(page)
    page.locator("#hangar-win .hg-more summary").click()
    bad = tmp_path / "bad.ship.json"
    bad.write_text(json.dumps({"kind": "ph-intercept ship", "version": 1,
                               "ship": {"name": "<b>x</b>", "rows": ["010", "111", "101"], "guns": [{"c": 1, "r": 0}]}}))
    page.locator("#hangar-win input[type=file]").set_input_files(str(bad))
    expect(page.locator("#hangar-win .hg-status")).to_contain_text("Not imported: name must be")
    junk = tmp_path / "junk.json"
    junk.write_text("not json at all")
    page.locator("#hangar-win input[type=file]").set_input_files(str(junk))
    expect(page.locator("#hangar-win .hg-status")).to_contain_text("isn't a ship file")
    assert not errors


def cell_xy(page: Page, c: int, r: int):
    box = page.locator("#hangar-win .hg-grid").bounding_box()
    size = (box["width"] - 1) / 23
    return box["x"] + (c + 0.5) * size, box["y"] + (r + 0.5) * size


def exported(page: Page, tmp_path) -> dict:
    if not page.locator("#hangar-win .hg-more").get_attribute("open") == "":
        page.locator("#hangar-win .hg-more summary").click()
    with page.expect_download() as dl:
        page.get_by_role("button", name="Save this ship as a file to share").click()
    path = tmp_path / "out.json"
    dl.value.save_as(path)
    return json.loads(path.read_text())["ship"]


def test_a_ship_needs_a_gun_and_an_engine(page: Page, errors):
    open_hangar(page)
    status = page.locator("#hangar-win .hg-status")
    save = page.get_by_role("button", name="SAVE", exact=True)
    page.locator("#hangar-win .hg-input").fill("BARE")
    page.mouse.click(*cell_xy(page, 11, 15))
    save.click()
    expect(status).to_contain_text("needs a gun")
    page.locator("#hangar-win .hg-title").click()
    page.keyboard.press("g")
    page.mouse.click(*cell_xy(page, 11, 15))
    save.click()
    expect(status).to_contain_text("needs an engine")
    assert not errors


def test_tapping_a_gun_picks_it_up_and_dragging_moves_it_with_its_twin(page: Page, errors, tmp_path):
    open_hangar(page)
    page.keyboard.press("f")
    page.mouse.click(*cell_xy(page, 11, 15))
    page.keyboard.press("e")
    page.mouse.click(*cell_xy(page, 11, 30))
    page.keyboard.press("g")
    page.mouse.click(*cell_xy(page, 2, 8))
    page.mouse.click(*cell_xy(page, 2, 8))
    page.locator("#hangar-win .hg-input").fill("MOVER")
    ship = exported(page, tmp_path)
    assert [(g["c"], g["r"], g["type"]) for g in ship["guns"]] == [(2, 8, "laser"), (20, 8, "laser")]

    page.get_by_role("button", name="BEAM").click()
    page.mouse.move(*cell_xy(page, 2, 8))
    page.mouse.down()
    page.mouse.move(*cell_xy(page, 5, 14), steps=6)
    page.mouse.up()
    ship = exported(page, tmp_path)
    assert [(g["c"], g["r"], g["type"]) for g in ship["guns"]] == [(5, 14, "beam"), (17, 14, "beam")]
    page.get_by_role("button", name="Take the picked gun off (Delete)").click()
    expect(page.get_by_role("button", name="Take the picked gun off (Delete)")).to_be_disabled()
    page.get_by_role("button", name="Undo (Ctrl+Z)").click()
    assert len(exported(page, tmp_path)["guns"]) == 2
    assert not errors


def test_the_eraser_empties_what_it_crosses(page: Page, errors, tmp_path):
    open_hangar(page)
    page.keyboard.press("f")
    page.mouse.click(*cell_xy(page, 11, 15))
    for key in ("g", "e"):
        page.keyboard.press(key)
        page.mouse.click(*cell_xy(page, 11, 0 if key == "g" else 30))
    page.keyboard.press("x")
    expect(page.get_by_role("radio", name="Eraser")).to_have_attribute("aria-checked", "true")
    page.mouse.move(*cell_xy(page, 2, 20))
    page.mouse.down()
    page.mouse.move(*cell_xy(page, 8, 20), steps=3)
    page.mouse.up()
    page.locator("#hangar-win .hg-input").fill("HOLEY")
    assert exported(page, tmp_path)["rows"][20] == "11" + "0" * 7 + "1" * 5 + "0" * 7 + "11"
    assert not errors


def test_painting_a_cell_its_own_color_leaves_it_painted(page: Page, errors, tmp_path):
    open_hangar(page)
    page.keyboard.press("f")
    page.mouse.click(*cell_xy(page, 11, 15))
    for key in ("g", "e"):
        page.keyboard.press(key)
        page.mouse.click(*cell_xy(page, 11, 0 if key == "g" else 30))
    page.keyboard.press("p")
    for _ in range(2):
        page.mouse.click(*cell_xy(page, 5, 20))
    page.locator("#hangar-win .hg-input").fill("SOLID")
    assert exported(page, tmp_path)["rows"][20] == "1" * 23
    assert not errors


def test_the_drawing_stays_put_when_the_tool_changes(page: Page, errors):
    open_hangar(page)
    tops = set()
    for key in "pfgex":
        page.keyboard.press(key)
        tops.add(round(page.locator("#hangar-win .hg-grid").bounding_box()["y"]))
    assert len(tops) == 1 and not errors


def test_a_removed_ship_is_never_left_flying(page: Page, errors):
    """Its owner moves to a stock ship, and a ship with no lines says nothing."""
    ship = {"id": "goner123", "name": "GONER", "rows": ["010", "111", "101"], "quotes": [],
            "guns": [{"c": 1, "r": 0, "type": "laser"}], "flares": [{"c": 1, "r": 2, "size": 1, "len": 1}]}
    page.add_init_script("localStorage.setItem('ph_ship', 'custom:goner123');"
                         f"localStorage.setItem('ph_hangar_local', JSON.stringify([{json.dumps(ship)}]));")
    page.goto(BASE + "/")
    page.wait_for_function("() => window.HUD && HUD.settingsMenuItems !== undefined")
    assert page.evaluate("() => Ships.get('custom:goner123').quotes.length") == 0
    page.wait_for_timeout(5000)
    assert page.evaluate("() => localStorage.ph_ship") == "custom:goner123"
    page.evaluate("() => Ships.apply(Ships.custom().filter(s => s.id !== 'goner123'))")
    page.wait_for_function("() => localStorage.ph_ship === 'protector'", timeout=4000)
    assert page.evaluate("() => Ships.labels()['custom:goner123']") == "GONER"
    assert not errors


def test_the_ship_being_flown_is_marked_and_cannot_be_trashed(page: Page, errors):
    def ship(sid, name):
        return {"id": sid, "name": name, "rows": ["010", "111", "101"], "quotes": [], "split": None, "savedAt": 1,
                "guns": [{"c": 1, "r": 0, "type": "laser"}], "flares": [{"c": 1, "r": 2, "size": 1, "len": 1, "shape": "arch", "fire": False}]}
    body = {"ships": [ship("flown123", "FLOWN"), ship("spare123", "SPARE")], "trash": [], "versions": {}, "writable": True,
            "limits": {"ships": 12, "palette": 24, "cols": 29, "rows": 40}, "read_only": False}
    sent = []
    page.route("**/api/ships", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(body)))
    page.route("**/api/ships/*", lambda r: (sent.append(r.request.url), r.fulfill(status=200, content_type="application/json", body='{"ok": true}')))
    page.goto(BASE + "/")
    page.wait_for_function("() => window.Ships && window.Ships.openEditor")
    page.evaluate("() => Ships.openEditor({current: 'custom:flown123', fly() {}, flying: k => k === 'custom:flown123'})")
    expect(page.locator("#hangar-win .hg-ship.flying .hg-ship-name")).to_have_text("FLOWN")
    expect(page.locator("#hangar-win .hg-ship.on .hg-ship-name")).to_have_text("FLOWN")
    expect(page.get_by_role("button", name="FLYING", exact=True)).to_be_disabled()
    page.locator("#hangar-win .hg-more summary").click()
    trash = page.locator("#hangar-win .hg-btn.danger", has_text="TRASH")
    trash.click(force=True)
    expect(page.locator("#hangar-win .hg-status")).to_contain_text("You're flying this one")
    trash.click(force=True)
    assert not sent
    page.locator("#hangar-win .hg-ship", has_text="SPARE").click()
    expect(page.get_by_role("button", name="FLY IT", exact=True)).to_be_enabled()
    trash.click()
    expect(page.locator("#hangar-win .hg-btn.danger", has_text="SURE?")).to_be_visible()
    assert not sent and not errors
