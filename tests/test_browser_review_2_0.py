"""Moments between two things: a window closed while it loads, blocking that goes off behind the hangar, a key the
system never says was let go, a second tab, storage that's blocked. Sound stays off.

Requires the dev server running on http://localhost:8005.
"""
import json

import pytest
from playwright.sync_api import Page

from tests.test_browser_admin import LOCKED, OPEN, open_admin, reply, serve_page
from tests.test_browser_gunner import BASE, errors, play  # noqa: F401  (errors is a fixture)

SHIP = {"id": "", "name": "TESTER", "rows": ["0011100", "0111110", "1111111", "1101011", "1100011"],
        "guns": [{"c": 3, "r": 0, "type": "laser"}], "flares": [{"c": 3, "r": 4, "size": 1.5, "len": 1.5, "shape": "arch"}],
        "split": None, "quotes": []}


@pytest.fixture
def ship():
    import urllib.request

    def post(path, body):
        r = urllib.request.Request(BASE + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(r))
    s = post("/api/ships/save", {"ship": SHIP})["ship"]
    yield s
    post("/api/ships/delete", {"id": s["id"]})


def test_keys_still_fly_after_a_scan_is_closed_with_its_x(page: Page, errors):  # noqa: F811
    play(page)
    page.evaluate("() => { __t.clear(); __t.put(120, 200); }")
    page.evaluate("() => { const r = document.querySelector('.scan-root'); window.__scan = !!r; }")
    x, y = page.evaluate("() => { const e = __t.P1.entities[0]; return [e.x, e.y]; }")
    page.mouse.click(x, y)
    page.wait_for_selector(".scan-root.open", timeout=5000)
    page.locator(".scan-root button").first.focus()
    page.locator(".scan-root button[aria-label*='lose']").first.click()
    page.wait_for_function("() => !document.querySelector('.scan-root.open')")
    page.wait_for_timeout(300)
    page.keyboard.down("KeyD")
    page.wait_for_timeout(200)
    assert page.evaluate("() => __t.gunner.keys.has('KeyD')")
    assert page.evaluate("() => getComputedStyle(document.querySelector('.scan-root')).visibility") == "hidden"
    assert not errors


def test_fly_it_while_blocking_is_off_only_changes_the_ship(page: Page, errors):  # noqa: F811
    play(page, on=False)
    page.evaluate("() => { Ships.openEditor = o => { window.__fly = o.fly; }; __t.hangar(); }")
    out = page.evaluate("""() => { const [a, b] = Object.keys(Ships.configs()).filter(k => k !== __t.P1.currentShip);
      __t.power('down'); __t.P1.blockingEnabled = false; window.__fly(a);
      const docked = [__t.P1.currentShip === a, __t.warp(), localStorage.getItem('ph_ship') === a];
      __t.power('up'); __t.P1.blockingEnabled = true; window.__fly(b);
      return [docked, __t.warp()]; }""")
    assert out == [[True, "none", True], "out"]
    assert not errors


def test_cmd_lets_go_of_every_key(page: Page, errors):  # noqa: F811
    play(page)
    page.keyboard.down("KeyD")
    page.wait_for_timeout(100)
    assert page.evaluate("() => __t.gunner.keys.size") == 1
    page.keyboard.down("Meta")
    assert page.evaluate("() => __t.gunner.keys.size") == 0
    page.keyboard.up("Meta")
    assert not errors


def test_the_ship_never_jumps_sideways_at_launch(page: Page, errors):  # noqa: F811
    play(page)
    page.evaluate("() => { __t.power('up'); __t.P1.launchAt = performance.now(); __t.P1.shipX = __t.line(); }")
    page.keyboard.down("KeyD")
    # Speed on the game's own clock (px per ms, full speed is 1.3), so a slow frame doesn't look like a jump.
    worst = page.evaluate("""() => new Promise(done => { let last = __t.P1.shipX, worst = 0, was = 0, t0 = 0;
      const f = t => { const x = __t.P1.shipX; if (was && t > was) worst = Math.max(worst, Math.abs(x - last) / (t - was)); last = x; was = t; t0 = t0 || t;
        if (t - t0 > 550 + 700) done(worst); else requestAnimationFrame(f); }; requestAnimationFrame(f); })""")
    page.keyboard.up("KeyD")
    assert worst < 2
    assert not errors


def test_a_lock_in_one_tab_locks_the_others(page: Page, context, errors):  # noqa: F811
    serve_page(page, True, OPEN, [])
    page.route("**/api/admin/lock", reply(200, LOCKED))
    other = context.new_page()
    serve_page(other, True, OPEN, [])
    other.goto(BASE + "/")
    other.wait_for_function("() => window.PhSettings && window._gameApplyView")
    assert other.evaluate("() => window.ADMIN && !window.HIDE_DOMAIN")
    open_admin(page)
    page.locator("#settings-win .set-btn", has_text="LOCK").click()
    other.wait_for_function("() => !window.ADMIN && window.HIDE_DOMAIN && window.HIDE_CLIENT && window.READ_ONLY", timeout=5000)
    assert not errors


def test_unlocking_clears_ships_that_only_carry_a_stand_in(page: Page, errors):  # noqa: F811
    serve_page(page, True, LOCKED, [])
    play(page, on=False)
    page.evaluate("() => { __t.put(100, 100); }")
    page.evaluate("v => window._gameApplyView(v)", OPEN)
    assert page.evaluate("() => __t.P1.entities.length") == 0
    assert not errors


def test_two_player_answer_after_the_window_closed_still_counts(page: Page, errors):  # noqa: F811
    held = []
    page.route("**/api/2p/status", reply(200, {"mode": "off", "configured": True, "available": True, "p2_url_set": True}))
    page.route("**/api/2p/mode", lambda r: held.append(r))
    page.goto(BASE + "/")
    page.wait_for_function("() => window.PhSettings && window._game2PReconnect")
    page.evaluate("() => { window.__again = 0; window._game2PReconnect = () => { window.__again++; }; window.PhSettings.open('players'); }")
    page.wait_for_timeout(600)
    page.locator("#settings-win .set-body .set-pill").click()
    page.wait_for_timeout(300)
    if not held:
        pytest.skip("this server has no second ad-blocker to switch on")
    page.evaluate("() => window.PhSettings.close()")
    assert page.evaluate("() => window.__again") == 0
    held[0].fulfill(status=200, content_type="application/json", body=json.dumps({"mode": "local"}))
    page.wait_for_function("() => window.__again === 1", timeout=5000)
    assert not errors


def test_a_hangar_closed_while_loading_stays_quiet(page: Page, errors):  # noqa: F811
    held = []
    page.goto(BASE + "/")
    page.wait_for_function("() => window.Ships && window.Ships.openEditor")
    page.route("**/api/ships", lambda r: held.append(r))
    page.evaluate("() => { window.Ships.openEditor({}); }")
    page.wait_for_selector("#hangar-overlay.open")
    page.wait_for_timeout(400)
    page.keyboard.press("Escape")
    page.wait_for_function("() => !document.querySelector('#hangar-overlay.open')")
    for r in held:
        r.continue_()
    page.wait_for_timeout(500)
    page.evaluate("() => { window.__n = 0; const p = CanvasRenderingContext2D.prototype, c = p.clearRect; p.clearRect = function (...a) { if (this.canvas.closest && this.canvas.closest('#hangar-overlay')) window.__n++; return c.apply(this, a); }; }")
    page.wait_for_timeout(500)
    assert held and page.evaluate("() => window.__n") == 0
    assert not errors


def store(page):
    page.goto(BASE + "/")
    page.wait_for_function("() => window.Ships && window.Ships.openEditor")
    page.evaluate("() => window.Ships.openEditor({})")
    page.wait_for_function("() => window.HangarStore")
    page.keyboard.press("Escape")


def test_blocked_storage_still_saves_to_the_server(page: Page, errors):  # noqa: F811
    page.add_init_script("indexedDB.open = () => { throw new DOMException('blocked', 'SecurityError'); };")
    store(page)
    page.evaluate("() => HangarStore.list()")
    out = page.evaluate("s => HangarStore.save(s)", {**SHIP, "id": "", "name": "NO DB"})
    listed = page.evaluate("() => HangarStore.list()")
    assert out["where"] == "server" and listed["mode"] == "server"
    assert out["ship"]["id"] in [s["id"] for s in listed["ships"]]
    page.evaluate("id => HangarStore.remove(id)", out["ship"]["id"])
    assert not errors


@pytest.mark.parametrize("answer", ["error", "empty", "trashed"])
def test_ships_the_server_lost_come_back_from_this_browser(page: Page, errors, ship, answer):  # noqa: F811
    """A failed answer changes nothing, an empty one (the file was lost) sends the ship back up, and one that says
    'in the trash' takes it away here too."""
    store(page)
    assert ship["id"] in [s["id"] for s in page.evaluate("() => HangarStore.list()")["ships"]]
    lost = {"on": True}
    pushed = []

    def listing(route):
        if not lost["on"]:
            return route.continue_()
        if answer == "error":
            return route.fulfill(status=503, content_type="application/json", body='{"error": "x"}')
        body = route.fetch().json()
        body["ships"] = [s for s in body["ships"] if s["id"] != ship["id"]]
        body["trash"] = [{"id": ship["id"], "name": "TESTER", "deletedAt": 1}] if answer == "trashed" else []
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/ships", listing)
    page.on("request", lambda r: pushed.append(r.post_data_json["ship"]["id"]) if r.url.endswith("/api/ships/save") else None)
    page.evaluate("() => HangarStore.list()")
    lost["on"] = False
    if answer == "empty":
        assert ship["id"] in pushed
    else:
        assert not pushed
    if answer == "error":
        page.route("**/api/ships", lambda r: r.abort())
    if answer != "trashed":
        assert ship["id"] in [s["id"] for s in page.evaluate("() => HangarStore.list()")["ships"]]
    assert not errors


def test_a_second_ship_smaller_than_the_first_keeps_the_keyboard_on_the_grid(page: Page, errors):  # noqa: F811
    store(page)
    page.evaluate("() => window.Ships.openEditor({})")
    page.wait_for_function("() => document.querySelectorAll('#hangar-win .hg-swatch').length > 20")
    page.locator("#hangar-win .hg-grid").focus()
    for _ in range(40):
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowDown")
    page.keyboard.press("Space")
    assert not errors
