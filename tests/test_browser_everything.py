"""The long scenes and rare corners, played to the end: the repair crews and the refueling on both sides, every
menu and fly-out, every sky, every ship, every sound in every mood. Nothing here checks how it looks (that's
visual_baseline.py); it checks that each one runs, finishes, and leaves nothing behind.

Requires the dev server running on http://localhost:8005.
"""
import json

import pytest
from playwright.sync_api import Page

from tests.test_browser_sound import MOODS, switch, visit, wait_on

pytestmark = pytest.mark.timeout(120)   # whole scenes, played through

BASE = "http://localhost:8005"
HOOK = "  const _gunnerHeld = action"
PROBE = """  window.__t = { P1, P2, gravity: P => triggerGravityUpdate(P), hud: HUD, fly: (P, key) => _flyOrSwitch(P, key),
    click: (x, y) => canvas.dispatchEvent(new MouseEvent('click', { clientX: x, clientY: y, bubbles: true })),
    put: (P, status) => spawnEntity(P, { status, domain: 'x' + Math.random() + '.example', client: 'tv' }) };
"""
QUIET = "localStorage.setItem('ph_sound', JSON.stringify({on: false, db: -12}));"


@pytest.fixture
def server():
    return {"blocking": True, "blocking2": True, "timer": None, "gravity": 1000, "scans": 0}


@pytest.fixture
def errors(page: Page, server):
    seen = []
    page.on("pageerror", lambda e: seen.append(str(e)))
    page.on("console", lambda m: seen.append(m.text) if "Render error" in m.text else None)
    page.add_init_script(QUIET + "window.__PH_TEST = true; window.TWO_PLAYER_ENABLED = true;")

    def game(route):
        js = route.fetch().text()
        assert js.count(HOOK) == 1
        route.fulfill(body=js.replace(HOOK, PROBE + HOOK), content_type="text/javascript")

    def api(route):
        url, side = route.request.url, "blocking2" if "pihole2" in route.request.url else "blocking"
        if url.endswith("/stats"):
            body = {"percent": 20, "queries": 100, "blocked": 20, "no_error": 80, "gravity": server["gravity"],
                    "blocking": server[side], "block_timer": server["timer"], "provider": "pihole"}
        elif url.endswith("/toggle"):
            server[side] = json.loads(route.request.post_data)["enable"]
            body = {"ok": True, "blocking": server[side]}
        elif url.endswith("/gravity-update"):
            body = {"ok": True}
        elif url.endswith("/events"):
            return route.fulfill(status=200, content_type="text/event-stream", body=": keepalive\n\n")
        else:
            return route.fallback()
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/static/js/game.js*", game)
    page.route("**/api/pihole*/**", api)
    return seen


def play(page: Page, two=False, display=None):
    page.add_init_script(f"localStorage.setItem('ph_display', JSON.stringify({json.dumps(display or {})}));")
    if two:
        page.route("**/api/2p/status", lambda r: r.fulfill(json={"mode": "local", "local_configured": True}))
    page.goto(BASE + "/")
    page.wait_for_function("() => window.__t && !document.getElementById('splash-canvas')", timeout=20000)
    page.wait_for_function("() => __phTest.state().blockingEnabled === true", timeout=10000)
    if two:
        page.wait_for_function("() => __phTest.state().twoPlayerMode !== 'off' && __phTest.state().p2BlockingEnabled === true", timeout=10000)


@pytest.mark.parametrize("two", [False, True])
def test_the_whole_repair_from_power_down_to_launch(page: Page, errors, two):
    """Blocking goes off: the carrier comes, every crew member gets to work, and all of it clears once it's back on."""
    play(page, two)
    page.evaluate("two => { __phTest.setBlocking(false); if (two) __phTest.setP2Blocking(false); }", two)
    side = "[__t.P1, __t.P2]" if two else "[__t.P1]"
    page.evaluate("() => { window.__jobs = [new Set(), new Set()]; }")
    page.wait_for_function("() => __t.P1.carrierState === 'present'", timeout=15000)
    # The crew comes out after half a minute, and the next one some seconds later: neither is worth sitting through.
    page.wait_for_function(f"""() => {{ {side}.forEach(P => {{ P.blockingOffSince = performance.now() - 31000;
        P.crewNextSpawn = Math.min(P.crewNextSpawn, performance.now() + 300); P.crewMembers.forEach(c => {{ c.lifetime = Math.min(c.lifetime, 2500); }}); }});
      {side}.forEach((P, i) => P.crewMembers.forEach(c => __jobs[i].add(c.type + ' ' + c.state)));
      return {side}.every((P, i) => [...__jobs[i]].filter(j => j.endsWith('at_post')).length >= 3 && [...__jobs[i]].some(j => j.endsWith('returning'))); }}""", timeout=45000)
    page.evaluate("two => { __phTest.setBlocking(true); if (two) __phTest.setP2Blocking(true); }", two)
    page.wait_for_function(f"() => {side}.every(P => P.crewMembers.length === 0) && __phTest.state().carrierState !== 'docked'"
                           " && __phTest.state().shipPowerState === 'up'", timeout=30000)
    assert not errors


def test_player_2_alone_can_be_down(page: Page, errors):
    play(page, True)
    page.evaluate("() => __phTest.setP2Blocking(false)")
    page.wait_for_function("() => { __t.P2.blockingOffSince = performance.now() - 31000; __t.P2.crewNextSpawn = 0; return __t.P2.crewMembers.length > 1; }", timeout=30000)
    assert page.evaluate("() => __t.P1.crewMembers.length === 0 && __phTest.state().shipPowerState !== 'down'")
    page.evaluate("() => __phTest.setP2Blocking(true)")
    page.wait_for_function("() => __t.P2.crewMembers.length === 0", timeout=30000)
    assert not errors


def test_a_list_update_reports_the_new_count(page: Page, errors, server):
    play(page)
    page.evaluate("() => __t.gravity(__t.P1)")
    assert page.evaluate("() => __t.P1.gravityState") == "updating"
    server["gravity"] = 2000
    page.wait_for_function("() => __t.P1.hudGravity === 2000 && __t.P1.gravityState !== 'updating'", timeout=15000)
    assert not errors


def test_a_refused_list_update_ends_quietly(page: Page, errors):
    page.route("**/gravity-update", lambda r: r.fulfill(json={"error": "no"}))
    play(page)
    page.evaluate("() => __t.gravity(__t.P1)")
    page.wait_for_function("() => __t.P1.gravityState === 'idle'", timeout=5000)
    assert not errors


@pytest.mark.parametrize("two", [False, True])
def test_every_menu_opens_and_every_row_can_be_pointed_at(page: Page, errors, two):
    page.set_viewport_size({"width": 1400, "height": 860})
    play(page, two)
    for name in ("settings", "bg", "ship", "shield"):
        page.evaluate("n => __phTest.openMenu(n)", name)
        page.wait_for_timeout(150)
        for x in range(20, 1400, 90):
            page.mouse.move(x, 860 - (x * 7) % 520 - 10)
        page.wait_for_timeout(50)
        page.evaluate("() => __phTest.openMenu('')")
    if two:
        page.evaluate("() => { __t.P2.shipMenuOpen = true; }")
        page.wait_for_function("() => (__t.P2.shipMenuItems || []).length > 5")
        page.evaluate("() => { __t.P2.shipMenuOpen = false; __phTest.openShieldMenu(2); }")
        page.wait_for_function("() => __phTest.state().p2ShieldItems.length > 1")
    assert not errors


def test_every_background_and_sky_from_the_menu(page: Page, errors):
    """Click each row of the background fly-out and each sky beside it, as a person would."""
    page.set_viewport_size({"width": 1500, "height": 900})
    play(page)
    page.evaluate("() => __phTest.openMenu('bg')")
    page.wait_for_function("() => (__t.hud.bgModeItems || []).length > 1", timeout=5000)
    press = """([list, k]) => { const h = __t.hud[list].find(i => i.key === k).hitbox; __t.click(h.x + h.w / 2, h.y + h.h / 2); }"""
    modes = page.evaluate("() => __t.hud.bgModeItems.filter(i => !i.disabled).map(i => i.key)")
    assert {"starfield", "nebula", "outrun"} <= set(modes)
    for key in [*modes, "starfield"]:
        page.evaluate(press, ["bgModeItems", key])
        page.wait_for_timeout(300)
    page.wait_for_function("() => (__t.hud.bgSkyItems || []).length > 3", timeout=5000)
    skies = page.evaluate("() => __t.hud.bgSkyItems.map(i => i.key)")
    for key in skies:
        page.evaluate(press, ["bgSkyItems", key])
        page.wait_for_timeout(200)
    assert page.evaluate("() => JSON.stringify(Object.values(localStorage))").count(skies[-1]) >= 1
    assert not errors


@pytest.mark.parametrize("two", [False, True])
def test_every_ship_warps_in_and_talks(page: Page, errors, two):
    play(page, two)
    who = "__t.P2" if two else "__t.P1"
    ships = page.evaluate("() => Object.keys(Ships.configs())")
    assert len(ships) >= 9
    for key in ships[:5] if two else ships:
        if page.evaluate(f"() => {who}.currentShip") != key:
            page.evaluate(f"k => __t.fly({who}, k)", key)
            page.wait_for_function(f"k => {who}.currentShip === k && {who}.warpState === 'none'", arg=key, timeout=8000)
        page.evaluate(f"() => {{ {who}.shipQuoteCooldown = 0; {who}.shipQuote = null; const h = {who}.shipBodyHitbox; __t.click(h.x + h.w / 2, h.y + h.h / 2); }}")
        page.wait_for_timeout(60)
    assert not errors


@pytest.mark.parametrize("day", ["2026-01-03", "2026-01-10", "2026-01-14", "2026-01-18", "2026-01-22", "2026-01-26", "2026-03-20", "2026-08-12"])
def test_the_sky_draws_on_any_night(page: Page, errors, day):
    """The moon's phase and the planets come from the date: through a month's phases, and near an equinox."""
    page.add_init_script(f"{{ const D = Date, off = new D('{day}T06:00:00Z') - D.now(); "
                         "const real = D.now.bind(D); Date.now = () => real() + off; }")
    play(page)
    for sky in page.evaluate("() => (window.SKY_PRESETS ? Object.keys(window.SKY_PRESETS) : [])"):
        page.evaluate("s => window.dispatchEvent(new CustomEvent('ph-sky', { detail: s }))", sky)
    page.evaluate("""() => { const c = document.createElement('canvas').getContext('2d'); computePlanets();
      for (let deg = -30; deg < 400; deg += 7) drawMoonPhase(c, 50, 50, 20, 40, deg); }""")
    assert page.evaluate("() => planets.length === 4 && planets.every(p => Number.isFinite(p.ra) && p.ra >= 0 && p.ra < 24 && Math.abs(p.dec) <= 90)")
    assert not errors


FX = ["carrierIn", "carrierOut", "dock", "gunBump", "gunCheck", "gunHurt", "gunLost", "gunSave", "gunStreak", "gunUp",
      "launch", "powerDown", "quote", "startup", "warpIn", "warpOut"]
UI = ["open", "close", "on", "off", "save", "tick", "tap", "listStart", "listWork", "listDone", "scanStart", "scanDone",
      "scanFail", "crtOn", "crtOff"]


@pytest.mark.parametrize("mood", MOODS)
def test_every_sound_plays_in_every_mood(page: Page, mood):
    seen = []
    page.on("pageerror", lambda e: seen.append(str(e)))
    visit(page)
    switch(page)
    wait_on(page)
    page.evaluate("m => PhSound.setScape(m)", mood)
    page.wait_for_function("m => PhSound.scape() === m && PhSound.state() === 'on' && PhSound.debug().scape === m && PhSound.debug().bedRunning", arg=mood, timeout=30000)
    for kind in FX:
        for n in (1, 2, 3):
            page.evaluate("([k, n]) => PhSound.fx(k, { x: n / 4, n, delayMs: 0 })", [kind, n])
            page.wait_for_timeout(90)
    for kind in UI:
        page.wait_for_timeout(130)
        page.evaluate("k => PhSound.ui(k)", kind)
    ships = page.evaluate("() => Object.keys(Ships.configs())")
    for i, chord in enumerate(["home", "F", "D", "E"]):
        page.evaluate("c => PhSound.tryChord(c)", chord)
        for k, ship in enumerate(ships):
            page.evaluate("""([ship, i, k]) => {
              const x = 0.1 + k * 0.08, d = 'a' + i + k + '.example';
              PhSound.ship(d, k % 2 === 0, x, () => x, 1 + k % 2, 'device' + k);
              PhSound.shot(d, x, { kind: ['single', 'double', 'beam', 'seeker'][(i + k) % 4], ship, side: 1 + k % 2, W: 1000,
                bolts: (i + k) % 4 === 3 ? [{ x: 100, dur: 300 }, { x: 140, dur: 320 }, { x: 180, dur: 340 }] : null });
              PhSound.boom(d, x, 1 + k % 2, k % 3, k % 2 === 1);
              PhSound.missile(d, { x: 300, dur: 300 }, 1000, 1, 1 + k % 2);
              PhSound.drone(k % 2 ? 'dock' : 'deploy', 1 + k % 2, () => x);
              PhSound.engine({ x, speed: k / 8, ship });
            }""", [ship, i, k])
            page.wait_for_timeout(120)
    page.wait_for_timeout(300)
    page.evaluate("() => PhSound.engine(null)")
    d = page.evaluate("() => PhSound.debug()")
    assert d["engine"] == MOODS[mood].lower()
    assert sum(d["sounding"]) > 0 and d["workletVersion"] == d["expected"]
    assert not seen


@pytest.mark.parametrize("mood", MOODS)
def test_a_held_trigger_plays_on(page: Page, mood):
    """The gun's own song through its opening bars, in each mood, on each ship's gun."""
    seen = []
    page.on("pageerror", lambda e: seen.append(str(e)))
    visit(page)
    switch(page)
    wait_on(page)
    page.evaluate("m => PhSound.setScape(m)", mood)
    page.wait_for_function("m => PhSound.scape() === m && PhSound.state() === 'on' && PhSound.debug().bedRunning", arg=mood, timeout=30000)
    for held in range(0, 30000, 200):
        page.evaluate("held => PhSound.shot('', 0.5, { ship: 'protector', gunner: 1 + (held / 200) % 2, held, gap: 200, miss: held % 600 !== 0, kind: held % 1800 ? 'single' : 'seeker' })", held)
        page.wait_for_timeout(12)
    page.wait_for_timeout(200)
    assert page.evaluate("() => PhSound.debug().sounding.reduce((a, b) => a + b)") > 0
    assert not seen
