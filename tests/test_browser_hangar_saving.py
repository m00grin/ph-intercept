"""Saving and trashing ships in the HANGAR, against a stand-in for the server's hangar: a normal
server, one with nowhere to keep ships, one that can't be reached, a READ_ONLY one, and one that
says no. Nothing reaches the real /api/ships. Sound stays off.

Requires the dev server running on http://localhost:8005.
"""
import json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.test_browser_hangar import BASE, draw_a_ship, errors, open_hangar  # noqa: F401


class Hangar:
    """What the server would hold. `down` drops every request; `refuse` answers a save with (status, message)."""

    def __init__(self, writable=True, read_only=False):
        self.ships, self.trash, self.saves = [], [], []
        self.writable, self.read_only, self.down, self.refuse = writable, read_only, False, None

    def answer(self, route):
        if self.down:
            return route.abort()
        path = route.request.url.split("?")[0].rsplit("/api/ships", 1)[1]
        body = json.loads(route.request.post_data) if route.request.post_data else {}
        status, out = 200, {"ok": True}
        if path == "":
            out = {"ships": self.ships, "trash": self.trash, "versions": {}, "writable": self.writable,
                   "limits": {"ships": 12, "palette": 24, "cols": 29, "rows": 40}, "read_only": self.read_only}
        elif path == "/save":
            self.saves.append(body["ship"])
            if self.refuse:
                status, out = self.refuse[0], {"error": self.refuse[1]}
            else:
                ship = {**body["ship"], "savedAt": 1}
                self.ships = [s for s in self.ships if s["id"] != ship["id"]] + [ship]
                out = {"ship": ship}
        elif path == "/delete":
            gone = [s for s in self.ships if s["id"] == body["id"]]
            self.ships = [s for s in self.ships if s["id"] != body["id"]]
            self.trash += [{"id": s["id"], "name": s["name"], "deletedAt": 1} for s in gone]
        route.fulfill(status=status, content_type="application/json", body=json.dumps(out))


def serve(page: Page, **kw) -> Hangar:
    hangar = Hangar(**kw)
    page.route(re.compile(r"/api/ships(/|\?|$)"), hangar.answer)
    return hangar


def names(page: Page):
    return page.locator("#hangar-win .hg-ship .hg-ship-name")


def status(page: Page):
    return page.locator("#hangar-win .hg-status")


def save(page: Page):
    page.locator("#hangar-win .hg-btn.go").click()


def trash(page: Page):
    more = page.locator("#hangar-win .hg-more")
    if more.get_attribute("open") is None:
        more.locator("summary").click()
    button = page.locator("#hangar-win .hg-btn.danger", has_text=re.compile("TRASH|SURE"))
    button.click()
    expect(button).to_have_text("SURE?")
    button.click()


def stored(page: Page):
    return page.evaluate("() => JSON.parse(localStorage.getItem('ph_hangar_local') || '[]').map(s => s.name)")


def test_save_then_trash(page: Page, errors):  # noqa: F811
    server = serve(page)
    open_hangar(page)
    draw_a_ship(page, "Keeper")
    save(page)
    expect(status(page)).to_have_text("Saved.")
    assert [s["name"] for s in server.ships] == ["KEEPER"]
    expect(names(page).filter(has_text="KEEPER")).to_have_count(1)
    trash(page)
    expect(status(page)).to_have_text("Moved to the trash.")
    expect(names(page).filter(has_text="KEEPER")).to_have_count(0)
    assert not server.ships and [t["name"] for t in server.trash] == ["KEEPER"]
    assert not errors


def test_trash_needs_a_second_tap(page: Page, errors):  # noqa: F811
    server = serve(page)
    open_hangar(page)
    draw_a_ship(page, "Keeper")
    save(page)
    expect(status(page)).to_have_text("Saved.")
    page.locator("#hangar-win .hg-more summary").click()
    page.locator("#hangar-win .hg-btn.danger", has_text="TRASH").click()
    expect(page.locator("#hangar-win .hg-btn.danger", has_text="TRASH")).to_be_visible(timeout=5000)
    assert len(server.ships) == 1 and not errors


def test_a_saved_ship_is_there_after_a_reload(page: Page, errors):  # noqa: F811
    serve(page)
    open_hangar(page)
    draw_a_ship(page, "Keeper")
    save(page)
    expect(status(page)).to_have_text("Saved.")
    open_hangar(page)
    expect(names(page).filter(has_text="KEEPER")).to_have_count(1)
    assert not errors


def test_fly_it_saves_first(page: Page, errors):  # noqa: F811
    server = serve(page)
    page.goto(BASE + "/")
    page.wait_for_function("() => window.Ships && window.Ships.openEditor")
    page.evaluate("() => Ships.openEditor({fly: k => { window.__flown = k; }})")
    page.wait_for_function("() => document.querySelectorAll('#hangar-win .hg-swatch').length > 20")
    draw_a_ship(page, "Flyer")
    page.get_by_role("button", name="FLY IT", exact=True).click()
    page.wait_for_function("() => window.__flown")
    assert page.evaluate("() => window.__flown") == "custom:" + server.ships[0]["id"]
    expect(page.locator("#hangar-overlay.open")).to_have_count(0)
    assert not errors


def test_nowhere_to_keep_ships_keeps_them_in_the_browser(page: Page, errors):  # noqa: F811
    server = serve(page, writable=False)
    open_hangar(page)
    expect(status(page)).to_contain_text("give /app/data a volume")
    draw_a_ship(page, "Local")
    save(page)
    expect(status(page)).to_have_text("Saved in this browser only.")
    assert stored(page) == ["LOCAL"] and not server.saves
    open_hangar(page)
    expect(names(page).filter(has_text="LOCAL")).to_have_count(1)
    names(page).filter(has_text="LOCAL").click()
    trash(page)
    expect(status(page)).to_have_text("Moved to the trash.")
    assert stored(page) == [] and not server.saves
    open_hangar(page)
    expect(names(page).filter(has_text="LOCAL")).to_have_count(0)
    assert not errors


def test_a_ship_saved_offline_goes_up_when_the_server_is_back(page: Page, errors):  # noqa: F811
    server = serve(page)
    server.down = True
    open_hangar(page)
    expect(status(page)).to_contain_text("Can't reach the server")
    draw_a_ship(page, "Later")
    save(page)
    expect(status(page)).to_have_text("Saved in this browser only.")
    server.down = False
    open_hangar(page)
    expect(names(page).filter(has_text="LATER")).to_have_count(1)
    assert [s["name"] for s in server.ships] == ["LATER"]
    assert stored(page) == [] and not errors


def test_a_server_ship_cannot_be_trashed_offline(page: Page, errors):  # noqa: F811
    server = serve(page)
    open_hangar(page)
    draw_a_ship(page, "Keeper")
    save(page)
    expect(status(page)).to_have_text("Saved.")
    server.down = True
    open_hangar(page)
    names(page).filter(has_text="KEEPER").click()
    trash(page)
    expect(status(page)).to_contain_text("Not moved: the server can't be reached")
    expect(names(page).filter(has_text="KEEPER")).to_have_count(1)
    assert len(server.ships) == 1 and not errors


def test_a_refused_ship_stays_here_with_the_reason(page: Page, errors):  # noqa: F811
    server = serve(page)
    server.refuse = (400, "the hangar is full (12 ships)")
    open_hangar(page)
    draw_a_ship(page, "Extra")
    save(page)
    expect(status(page)).to_contain_text("The server said: the hangar is full (12 ships)")
    expect(names(page).filter(has_text="EXTRA")).to_have_count(1)
    tries = len(server.saves)
    open_hangar(page)
    expect(names(page).filter(has_text="EXTRA")).to_have_count(1)
    assert len(server.saves) == tries, "a ship the server refused isn't sent again until it changes"
    assert not errors


def test_a_server_error_is_tried_again(page: Page, errors):  # noqa: F811
    server = serve(page)
    server.refuse = (500, "could not write the hangar")
    open_hangar(page)
    draw_a_ship(page, "Retry")
    save(page)
    expect(status(page)).to_have_text("Saved in this browser only.")
    server.refuse = None
    open_hangar(page)
    expect(names(page).filter(has_text="RETRY")).to_have_count(1)
    assert [s["name"] for s in server.ships] == ["RETRY"] and not errors


SHARED = {"id": "shared123", "name": "SHARED", "rows": ["010", "111", "101"], "quotes": [], "split": None,
          "savedAt": 1, "guns": [{"c": 1, "r": 0, "type": "laser"}],
          "flares": [{"c": 1, "r": 2, "size": 1, "len": 1, "shape": "arch", "fire": False}]}


def test_read_only_keeps_a_visitors_ships_in_their_browser(page: Page, errors):  # noqa: F811
    server = serve(page, read_only=True)
    server.ships = [SHARED]
    open_hangar(page)
    expect(status(page)).to_contain_text("ships you save stay in this browser")
    names(page).filter(has_text="SHARED").click()
    copy = page.get_by_role("button", name="SAVE COPY", exact=True)
    expect(copy).to_be_visible()
    page.locator("#hangar-win .hg-more summary").click()
    expect(page.locator("#hangar-win .hg-btn.danger", has_text="TRASH")).to_be_disabled()
    page.locator("#hangar-win .hg-input").fill("Mine")
    copy.click()
    expect(status(page)).to_have_text("Saved in this browser.")
    assert not server.saves and [s["name"] for s in server.ships] == ["SHARED"] and stored(page) == ["MINE"]
    open_hangar(page)
    expect(names(page)).to_have_text(["SHARED", "MINE"])
    names(page).filter(has_text="MINE").click()   # their own can go
    trash(page)
    expect(status(page)).to_have_text("Moved to the trash.")
    assert stored(page) == [] and len(server.ships) == 1 and not errors


def test_ships_go_to_the_server_once_it_is_unlocked(page: Page, errors):  # noqa: F811
    server = serve(page, read_only=True)
    open_hangar(page)
    draw_a_ship(page, "Mine")
    save(page)
    expect(status(page)).to_have_text("Saved in this browser.")
    server.read_only = False
    open_hangar(page)
    expect(names(page)).to_have_text(["MINE"])
    assert [s["name"] for s in server.ships] == ["MINE"] and stored(page) == [] and not errors


def test_the_hangar_is_full_at_twelve_without_a_server_too(page: Page, errors):  # noqa: F811
    serve(page, writable=False)
    open_hangar(page)
    page.evaluate("""async s => { await HangarStore.list(); for (let i = 0; i < 12; i++) await HangarStore.save({...s, id: 'mine' + String(i).padStart(3, '0'), name: 'S' + i}); }""", SHARED)
    open_hangar(page)
    expect(names(page)).to_have_count(12)
    draw_a_ship(page, "Extra")
    save(page)
    expect(status(page)).to_contain_text("Not saved: the hangar is full (12 ships)")
    assert len(stored(page)) == 12
    page.evaluate("s => HangarStore.save({...s, id: 'mine003', name: 'AGAIN'})", SHARED)   # one it already has can still change
    assert "AGAIN" in stored(page) and len(stored(page)) == 12
    page.wait_for_timeout(600)
    open_hangar(page)
    expect(names(page).filter(has_text="EXTRA")).to_have_count(1)   # still there as a draft
    assert not errors


def test_unsaved_changes_can_be_thrown_away(page: Page, errors):  # noqa: F811
    serve(page)
    open_hangar(page)
    draw_a_ship(page, "Keeper")
    save(page)
    expect(status(page)).to_have_text("Saved.")
    page.locator("#hangar-win .hg-input").fill("Changed")
    page.wait_for_timeout(700)
    page.locator("#hangar-win .hg-new").click()
    names(page).filter(has_text="KEEPER").click()
    expect(page.locator("#hangar-win .hg-input")).to_have_value(re.compile("^changed$", re.I))
    page.get_by_role("button", name="USE SAVED").click()
    expect(page.locator("#hangar-win .hg-input")).to_have_value(re.compile("^keeper$", re.I))
    assert not errors


def test_duplicate_gets_the_next_number_and_stays_a_draft(page: Page, errors):  # noqa: F811
    server = serve(page)
    open_hangar(page)
    draw_a_ship(page, "Twin")
    save(page)
    expect(status(page)).to_have_text("Saved.")
    page.locator("#hangar-win .hg-more summary").click()
    for n in (2, 3):
        page.get_by_role("button", name=re.compile("DUPLICATE|Start a new ship from this one")).click()
        expect(page.locator("#hangar-win .hg-input")).to_have_value(re.compile(f"^twin {n}$", re.I))
    assert [s["name"] for s in server.ships] == ["TWIN"] and not errors


@pytest.mark.parametrize("name, says", [("", "Give it a name"), ("bad/name", "Names can use letters")])
def test_a_ship_needs_a_proper_name(page: Page, errors, name, says):  # noqa: F811
    server = serve(page)
    open_hangar(page)
    draw_a_ship(page, name)
    page.locator("#hangar-win .hg-btn.go").click(force=True)
    expect(status(page)).to_contain_text(says)
    assert not server.saves and not errors


def test_a_save_before_the_server_has_answered_waits_for_it(page: Page, errors):  # noqa: F811
    """A slow server: the first save knows where it went, and goes there once."""
    server = serve(page)
    held = []
    page.route(re.compile(r"/api/ships$"), lambda r: held.append(r) if not held else r.fallback())
    open_hangar(page)
    draw_a_ship(page, "Quick")
    save(page)
    page.wait_for_timeout(500)
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    server.answer(held[0])
    expect(status(page)).to_have_text("Saved.")
    assert [s["name"] for s in server.saves] == ["QUICK"] and len(server.ships) == 1
    assert not errors


def test_a_late_answer_does_not_interrupt_typing_a_name(page: Page, errors):  # noqa: F811
    server = serve(page)
    held = []
    page.route(re.compile(r"/api/ships$"), lambda r: held.append(r) if not held else r.fallback())
    open_hangar(page)
    name = page.locator("#hangar-win .hg-input")
    name.click()
    page.keyboard.type("Ge")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    server.answer(held[0])
    page.wait_for_timeout(400)
    page.keyboard.type("Mini")
    expect(name).to_have_value(re.compile("^gemini$", re.I))
    assert not errors


def hold_the_list(page: Page):
    """Keep the first answer to the ship list until the test lets it go."""
    held = []
    page.route(re.compile(r"/api/ships$"), lambda r: held.append(r) if not held else r.fallback())
    return held


def until(page: Page, true):
    for _ in range(100):
        if true():
            return
        page.wait_for_timeout(50)
    raise AssertionError("it never happened")


def let_go(page: Page, server, held):
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    server.answer(held[0])


def open_flying(page: Page, ship_id):
    page.goto(BASE + "/")
    page.wait_for_function("() => window.Ships && window.Ships.openEditor")
    page.evaluate("id => Ships.openEditor({current: 'custom:' + id})", ship_id)
    page.wait_for_function("() => document.querySelectorAll('#hangar-win .hg-swatch').length > 20")


def test_a_new_ship_saved_early_is_not_mixed_up_with_the_one_being_flown(page: Page, errors):  # noqa: F811
    server = serve(page)
    server.ships = [SHARED]
    held = hold_the_list(page)
    open_flying(page, "shared123")
    draw_a_ship(page, "Fresh")
    save(page)
    page.wait_for_timeout(300)
    let_go(page, server, held)
    expect(status(page)).to_have_text("Saved.")
    page.wait_for_timeout(300)
    expect(page.locator("#hangar-win .hg-input")).to_have_value(re.compile("^fresh$", re.I))
    fresh = next(s for s in server.ships if s["name"] == "FRESH")
    page.locator("#hangar-win .hg-input").fill("Fresher")
    save(page)
    until(page, lambda: any(s["name"] == "FRESHER" for s in server.ships))
    after = {s["id"]: s for s in server.ships}
    assert len(after) == 2 and after["shared123"] == SHARED
    assert after[fresh["id"]]["name"] == "FRESHER" and after[fresh["id"]]["rows"] == fresh["rows"]
    assert not errors


def test_a_late_answer_does_not_swap_a_drawing_that_was_started(page: Page, errors):  # noqa: F811
    server = serve(page)
    server.ships = [SHARED]
    held = hold_the_list(page)
    open_flying(page, "shared123")
    draw_a_ship(page, "Fresh")
    let_go(page, server, held)
    expect(names(page).filter(has_text="SHARED")).to_have_count(1)
    page.wait_for_timeout(300)
    expect(page.locator("#hangar-win .hg-input")).to_have_value(re.compile("^fresh$", re.I))
    assert not errors


def test_a_change_made_while_saving_is_still_unsaved(page: Page, errors):  # noqa: F811
    server = serve(page)
    open_hangar(page)
    held = []
    page.route(re.compile(r"/api/ships/save$"), lambda r: held.append(r) if not held else r.fallback())
    draw_a_ship(page, "First")
    save(page)
    page.wait_for_timeout(200)
    page.locator("#hangar-win .hg-input").fill("Second")
    let_go(page, server, held)
    until(page, lambda: [s["name"] for s in server.ships] == ["FIRST"])
    expect(status(page)).to_have_text("Saved.")
    expect(page.locator("#hangar-win .hg-input")).to_have_value(re.compile("^second$", re.I))
    save(page)
    until(page, lambda: [s["name"] for s in server.ships] == ["SECOND"])
    assert [s["name"] for s in server.ships] == ["SECOND"] and not errors


FILL = """async ([s, n]) => { await HangarStore.list();
  for (let i = 0; i < n; i++) await HangarStore.save({...s, id: 'mine' + String(i).padStart(3, '0'), name: 'S' + i}); }"""


def test_a_copy_that_does_not_fit_leaves_the_picked_ship_alone(page: Page, errors):  # noqa: F811
    server = serve(page, read_only=True)
    server.ships = [SHARED]
    open_hangar(page)
    page.evaluate(FILL, [SHARED, 11])
    page.evaluate("() => localStorage.setItem('ph_ship', 'custom:shared123')")
    said = page.evaluate("s => HangarStore.save({...s, name: 'MINE'}).then(() => '', e => e.message)", SHARED)
    assert said == "the hangar is full (12 ships)"
    assert page.evaluate("() => localStorage.getItem('ph_ship')") == "custom:shared123" and not errors


def test_trash_during_a_sync_takes_the_ship_off_the_server_too(page: Page, errors):  # noqa: F811
    server = serve(page, read_only=True)
    open_hangar(page)
    page.evaluate(FILL, [SHARED, 1])
    server.read_only = False
    out = page.evaluate("async () => { const l = HangarStore.list(); const r = await HangarStore.remove('mine000'); await l; return r.where; }")
    assert out == "server" and server.ships == [] and [t["id"] for t in server.trash] == ["mine000"] and not errors


@pytest.mark.parametrize("how", ["locked since the list", "offline, then locked"])
def test_a_change_to_a_shared_ship_becomes_a_copy_when_it_gets_locked(page: Page, errors, how):  # noqa: F811
    server = serve(page)
    server.ships = [SHARED]
    open_hangar(page)
    page.evaluate("() => HangarStore.list()")
    if how == "locked since the list":
        server.read_only, server.refuse = True, (403, "read-only mode")
        got = page.evaluate("s => HangarStore.save({...s, name: 'MINE'}).then(r => r.ship.id)", SHARED)
        assert got != "shared123"
    else:
        server.down = True
        page.evaluate("async s => { await HangarStore.list(); await HangarStore.save({...s, name: 'MINE'}); }", SHARED)
        server.down, server.read_only = False, True
    ships = page.evaluate("() => HangarStore.list().then(l => l.ships.map(s => [s.name, s.local]))")
    assert ships == [["SHARED", False], ["MINE", True]] and stored(page) == ["MINE"]
    server.read_only, server.refuse = False, None
    page.evaluate("() => HangarStore.list()")
    assert sorted(s["name"] for s in server.ships) == ["MINE", "SHARED"]
    assert SHARED in server.ships and not errors


def test_a_visitors_ships_stay_when_the_server_fills_up(page: Page, errors):  # noqa: F811
    server = serve(page, read_only=True)
    open_hangar(page)
    page.evaluate(FILL, [SHARED, 3])
    server.ships = [{**SHARED, "id": f"shared{i:03d}", "name": f"T{i}"} for i in range(12)]
    page.evaluate("() => localStorage.setItem('ph_ship', 'custom:mine001')")
    open_hangar(page)
    expect(names(page)).to_have_count(15)
    assert page.evaluate("() => Object.keys(Ships.bmps()).filter(k => k.startsWith('custom:mine')).length") == 3
    # Unlocked with no room: kept, no error, and it goes up as soon as there's room.
    server.read_only, server.refuse = False, (409, "the hangar holds 12 ships; move one to the trash first")
    assert page.evaluate("() => HangarStore.list().then(l => l.ships.filter(s => s.error).length)") == 0
    server.refuse, server.trash = None, [{"id": s["id"], "name": s["name"], "deletedAt": 1} for s in server.ships[9:]]
    server.ships = server.ships[:9]
    page.evaluate("() => HangarStore.list()")
    assert len(server.ships) == 12 and stored(page) == [] and not errors


def test_a_ship_with_no_room_on_the_server_says_so(page: Page, errors):  # noqa: F811
    server = serve(page)
    server.refuse = (409, "the hangar holds 12 ships; move one to the trash first")
    open_hangar(page)
    draw_a_ship(page, "Extra")
    save(page)
    expect(status(page)).to_have_text("Saved in this browser only: the hangar on the server is full.")
    assert stored(page) == ["EXTRA"] and not errors
