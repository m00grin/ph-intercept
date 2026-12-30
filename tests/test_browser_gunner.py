"""Gunner mode in a real browser: off until it's turned on, the same aim on every ship, shots that take turns
between the guns, a clear gap over the HUD, and keys that belong to an open window. Sound stays off.

Requires the dev server running on http://localhost:8005.
"""
import pytest
from playwright.sync_api import Page

BASE = "http://localhost:8005"
HOOK = "  const _gunnerHeld = action"
PROBE = """  window.__t = { hangar: () => _openHangar(P1, P2), warp: () => P1.warpState, gunner, P1, P2, line: () => W / 2, half: () => bmpW(_SHIP_CONFIGS[P1.currentShip].bmp) * PX / 2 * shipEggScale,
    GUNNER_IDLE_MS, bottom: () => _gunnerBottomY(), reach: () => _gunnerReach(), hud: () => H - hudSH - safeBottom,
    rank: () => _gunnerRank(), drones: () => [...droneMissiles, ...drone2Missiles], bump: e => _gunnerBump(e, performance.now()), power: v => { shipPowerState = v; }, aim: () => _gunnerAim().hit, fire: () => _gunnerFire(performance.now()),
    put: (dx, y) => { spawnEntity(P1, { status: 'blocked', domain: 'b' + Math.random() + '.example', client: 'x' });
      const e = P1.entities[P1.entities.length - 1]; e.count = 1; e.design = 0; e.x = P1.shipX + dx; e.y = y; return e; },
    clear: () => { P1.entities.length = 0; P1.lasers.length = 0; explosions.length = 0; gunner.power = 1; gunner.charge = gunner.streak = gunner.sats.length = 0; } };
"""


@pytest.fixture
def errors(page: Page):
    seen = []
    page.on("pageerror", lambda e: seen.append(str(e)))
    page.on("console", lambda m: seen.append(m.text) if "Render error" in m.text else None)
    page.add_init_script("localStorage.setItem('ph_sound', JSON.stringify({on: false, db: -12}));")

    def game(route):
        js = route.fetch().text()
        assert js.count(HOOK) == 1
        route.fulfill(body=js.replace(HOOK, PROBE + HOOK), content_type="text/javascript")
    page.route("**/static/js/game.js*", game)
    return seen


def play(page: Page, on=True):
    if on:
        page.add_init_script("localStorage.setItem('ph_display', JSON.stringify({gunner: true}))")
    page.goto(BASE + "/")
    page.wait_for_function("() => window.__t")
    page.wait_for_timeout(5500)


def test_off_by_default_and_keys_do_nothing(page: Page, errors):
    play(page, on=False)
    page.keyboard.down("ArrowRight")
    page.wait_for_timeout(300)
    page.keyboard.up("ArrowRight")
    assert page.evaluate("() => !__t.gunner.flying && __t.gunner.keys.size === 0")
    assert not errors


def test_keys_fly_the_ship_and_idling_with_enemies_hands_it_back(page: Page, errors):
    play(page)
    x = page.evaluate("() => __t.P1.shipX")
    page.keyboard.down("KeyD")
    page.wait_for_timeout(400)
    page.keyboard.up("KeyD")
    assert page.evaluate("() => __t.gunner.flying") and page.evaluate("() => __t.P1.shipX") > x + 50
    page.evaluate("() => { __t.gunner.power = 3; __t.put(300, 60); __t.gunner.inputAt = performance.now() - __t.GUNNER_IDLE_MS - 50; }")
    page.wait_for_timeout(150)
    assert page.evaluate("() => !__t.gunner.flying && __t.gunner.power === 3")
    assert not errors


def test_every_ship_aims_from_its_middle(page: Page, errors):
    play(page)
    reach = page.evaluate("""() => { const out = {}, was = __t.P1.currentShip;
      for (const key of Object.keys(Ships.configs())) { __t.P1.currentShip = key; const hits = [];
        for (let dx = -110; dx <= 110; dx += 2) { __t.clear(); const e = __t.put(dx, 200); __t.fire(); if (e.state === 'shot') hits.push(dx); }
        out[key] = [hits[0], hits[hits.length - 1]]; }
      __t.clear(); __t.P1.currentShip = was; return out; }""")
    assert len(reach) >= 9
    assert len({tuple(r) for r in reach.values()}) == 1, reach
    left, right = next(iter(reach.values()))
    assert left == -right
    assert not errors


def test_small_misses_take_turns_between_the_guns(page: Page, errors):
    play(page)
    fired = page.evaluate("""() => { __t.clear(); __t.P1.currentShip = 'protector'; const out = [];
      for (let i = 0; i < 4; i++) { __t.P1.lasers.length = 0; __t.fire(); out.push(__t.P1.lasers[0].gun); }
      __t.clear(); return [out, Ships.get('protector').fire.laser.length]; }""")
    guns, count = fired
    assert count == 2 and guns[0] == guns[2] and guns[1] == guns[3] and guns[0] != guns[1]
    assert not errors


@pytest.mark.parametrize("size", [(1600, 900), (1280, 560), (390, 844)])
def test_the_ship_stays_clear_of_the_hud(page: Page, errors, size):
    page.set_viewport_size({"width": size[0], "height": size[1]})
    play(page)
    page.keyboard.down("KeyS")
    page.wait_for_timeout(1500)
    y, reach, hud, bottom = page.evaluate("() => [__t.P1.shipY, __t.reach(), __t.hud(), __t.bottom()]")
    page.keyboard.up("KeyS")
    assert y <= bottom + 1 and y + reach <= hud
    assert not errors


def test_an_open_window_keeps_the_keys_and_the_ship_its_spot(page: Page, errors):
    play(page)
    page.keyboard.down("KeyA")
    page.wait_for_timeout(500)
    page.keyboard.up("KeyA")
    page.wait_for_function("() => Math.abs(__t.gunner.vx) < 0.001", timeout=5000)
    x = page.evaluate("() => __t.gunner.x")
    page.evaluate("() => PhSettings.open()")
    page.wait_for_timeout(100)
    page.keyboard.press("KeyD")
    page.wait_for_timeout(700)
    assert page.evaluate("() => __t.gunner.keys.size === 0 && !__t.gunner.flying && __t.gunner.parked")
    assert abs(page.evaluate("() => __t.P1.shipX") - x) < 2
    assert not errors


RUN = """n => { for (let i = 0; i < n; i++) { __t.P1.entities.length = 0; __t.put(0, 200); __t.fire(); } __t.P1.entities.length = 0; }"""
MISS = "() => { __t.gunner.savedAt = -Infinity; __t.P1.entities.length = 0; __t.fire(); return [__t.gunner.sats.length, __t.gunner.streak]; }"


def test_each_streak_level_brings_a_satellite_that_saves_it_once(page: Page, errors):
    play(page)
    page.keyboard.press("KeyD")
    page.evaluate("() => __t.clear()")
    seen = []
    for n in (9, 1, 15, 25, 50):
        page.evaluate(RUN, n)
        seen.append(page.evaluate("() => [__t.gunner.streak, __t.gunner.sats.length, __t.rank()]"))
    assert seen == [[9, 0, 0], [10, 1, 1], [25, 2, 2], [50, 3, 3], [100, 3, 3]]
    assert [page.evaluate(MISS) for _ in range(4)] == [[2, 100], [1, 100], [0, 100], [0, 0]]
    # A level fills up to its own count, whatever was lost below it.
    page.evaluate("() => { __t.clear(); __t.gunner.savedAt = -Infinity; }")
    page.evaluate(RUN, 10)
    assert page.evaluate(MISS) == [0, 10]
    page.evaluate(RUN, 15)
    assert page.evaluate(MISS) == [1, 25]
    page.evaluate(RUN, 25)
    assert page.evaluate("() => [__t.gunner.sats.length, __t.gunner.streak]") == [3, 50]
    # A held trigger's next misses cost nothing.
    page.evaluate("() => { __t.clear(); __t.gunner.savedAt = -Infinity; }")
    page.evaluate(RUN, 10)
    assert page.evaluate("() => { __t.gunner.savedAt = -Infinity; for (let i = 0; i < 3; i++) __t.fire(); return [__t.gunner.sats.length, __t.gunner.streak]; }") == [0, 10]
    # With none to give, one miss ends it.
    page.evaluate("() => { __t.clear(); __t.gunner.savedAt = -Infinity; }")
    page.evaluate(RUN, 5)
    assert page.evaluate(MISS) == [0, 0]
    assert not errors


def test_a_crash_costs_a_satellite_or_the_streak(page: Page, errors):
    play(page)
    page.keyboard.press("KeyD")
    crash = "() => { __t.gunner.savedAt = -Infinity; const e = __t.put(0, __t.P1.shipY); __t.bump(e); return [e.state, __t.gunner.sats.length, __t.gunner.streak]; }"
    page.evaluate("() => __t.clear()")
    page.evaluate(RUN, 12)
    page.wait_for_timeout(50)
    assert page.evaluate(crash) == ["shot", 0, 12]
    page.evaluate("() => { __t.P1.entities.length = 0; }")
    page.wait_for_timeout(1500)   # past the moment two crashes count as one
    assert page.evaluate(crash) == ["shot", 0, 0]
    assert page.evaluate("() => __t.gunner.hurtText") == "HULL HIT  STREAK LOST"
    assert not errors


def test_the_beam_fades_in_quiet_and_marks_targets_from_the_second_level(page: Page, errors):
    play(page)
    page.keyboard.press("KeyD")
    still = """n => { __t.clear(); __t.gunner.streak = n; __t.gunner.power = 4; __t.gunner.inputAt = performance.now();
      for (const dx of [0, 60]) { const e = __t.put(dx, 220); e.vx = e.vy = 0; } }"""
    marks = {}
    for n in (10, 25, 50):
        page.evaluate(still, n)
        page.wait_for_timeout(700)
        marks[n] = page.evaluate("() => [__t.gunner.beamOn > 0.8, ...__t.P1.entities.map(e => Math.round((e.aim || 0) * 10) / 10)]")
    assert marks[10] == [True, 0, 0]
    assert marks[25][0] and 0.1 < marks[25][1] < 0.3 and marks[25][2] == 0
    assert marks[50][0] and marks[50][1] > 0.8 and 0.2 < marks[50][2] < 0.5
    page.evaluate("() => { __t.P1.entities.length = 0; }")
    page.wait_for_function("() => { __t.P1.entities.length = 0; __t.gunner.inputAt = performance.now(); return __t.gunner.beamOn < 0.05; }", timeout=5000)
    assert page.evaluate("() => __t.gunner.streak") == 50
    assert not errors


def test_turning_blocking_off_keeps_the_streak_and_fades_its_lights(page: Page, errors):
    play(page)
    page.keyboard.press("KeyD")
    page.evaluate("() => { __t.gunner.streak = 25; __t.gunner.sats.push({ off: 0 }, { off: 3 }); }")
    page.wait_for_timeout(900)
    assert page.evaluate("() => __t.gunner.lights") > 0.8
    page.evaluate("() => __t.power('down')")
    page.wait_for_timeout(1000)
    assert page.evaluate("() => [__t.gunner.flying, __t.rank(), __t.gunner.lights < 0.1]") == [False, 2, True]
    page.evaluate("() => __t.power('up')")
    page.keyboard.press("KeyD")
    page.wait_for_timeout(900)
    assert page.evaluate("() => [__t.gunner.flying, __t.rank(), __t.gunner.lights > 0.8]") == [True, 2, True]
    assert not errors


def test_the_aim_beam_picks_what_the_shot_hits(page: Page, errors):
    play(page)
    wrong = page.evaluate("""() => { let wrong = 0, hits = 0;
      for (let i = 0; i < 300; i++) { __t.clear(); for (let k = 0; k < 4; k++) __t.put((Math.random() - 0.5) * 240, 40 + Math.random() * 300);
        const e = __t.aim(), all = [...__t.P1.entities]; __t.fire(); const first = all.filter(x => x.state !== 'alive');
        if (e ? !first.includes(e) : first.length) wrong++; if (e) hits++; }
      __t.clear(); return [wrong, hits > 50 && hits < 300]; }""")
    assert wrong == [0, True]
    assert not errors


def test_two_players_each_keep_to_their_own_side(page: Page, errors):
    page.route("**/api/2p/status", lambda r: r.fulfill(json={"mode": "local", "local_configured": True}))
    page.route("**/api/pihole2/events", lambda r: r.fulfill(body=": ok\n\n", content_type="text/event-stream"))
    play(page)
    page.keyboard.down("KeyD")
    page.wait_for_timeout(1800)
    page.keyboard.up("KeyD")
    # Every ship's wing stops at the line, even held against it.
    edges = page.evaluate("""async () => { const out = {}, was = __t.P1.currentShip;
      for (const key of Object.keys(Ships.configs())) { __t.P1.currentShip = key; __t.gunner.x = 1e5; __t.gunner.inputAt = performance.now();
        await new Promise(r => setTimeout(r, 120)); out[key] = __t.line() - (__t.P1.shipX + __t.half()); }
      __t.P1.currentShip = was; return out; }""")
    assert len(edges) >= 9 and all(0 <= gap < 60 for gap in edges.values()), edges
    # Pressed against the line, with player 2's enemies right in front: every gun leaves them alone, alone or as neighbors of a hit.
    got = page.evaluate("""() => { __t.clear(); __t.P2.entities.length = 0; let theirs = 0, mine = 0, shots = 0;
      const enemy = dx => { const e = __t.put(dx, 200); return e; };
      for (let i = 0; i < 200; i++) {
        __t.P1.entities.length = 0; __t.P2.entities.length = 0; __t.gunner.power = 1 + i % 4;
        for (const dx of [-20, 0, 30, 70]) { const e = enemy(dx); __t.P1.entities.pop(); __t.P2.entities.push(e); }
        const own = i % 2 ? enemy(-30) : null;
        __t.fire(); shots++;
        theirs += __t.P2.entities.filter(e => e.state !== 'alive').length;
        if (own && own.state !== 'alive') mine++;
      }
      __t.clear(); __t.P2.entities.length = 0; return [theirs, mine, shots]; }""")
    assert got == [0, 100, 200]
    assert not errors


@pytest.mark.only_browser("chromium")
def test_phones_are_not_offered_it_even_if_it_was_saved(browser):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    page = ctx.new_page()
    seen = []
    page.on("pageerror", lambda e: seen.append(str(e)))
    page.route("**/static/js/game.js*", lambda r: r.fulfill(
        body=r.fetch().text().replace(HOOK, "  window.__on = () => [gunnerMode, GUNNER_OFFERED];\n" + HOOK), content_type="text/javascript"))
    page.add_init_script("localStorage.setItem('ph_display', JSON.stringify({gunner: true}))")
    page.goto(BASE + "/")
    page.wait_for_function("() => window.__on")
    assert page.evaluate("() => __on()") == [False, False]
    assert not seen
    ctx.close()


def test_the_top_of_the_screen_fades_and_the_key_hint_shows_once(page: Page, errors):
    play(page)
    page.evaluate("""() => { __t.gunner.hintEnd = performance.now() + 9000; __t.log = []; let last = performance.now();
      const step = () => { const g = __t.gunner, now = performance.now(); __t.log.push([now - last, g.title, g.bars, g.note, g.noteText, now]); last = now; requestAnimationFrame(step); }; requestAnimationFrame(step); }""")
    page.wait_for_timeout(500)
    page.keyboard.press("KeyD")
    page.wait_for_timeout(450)
    assert page.evaluate("() => __t.gunner.title < 0.2 && __t.gunner.bars > 0 && __t.gunner.note > 0.9 && __t.gunner.noteText.startsWith('ARROWS')")
    page.evaluate("() => { __t.gunner.hintEnd = __t.gunner.firstAt + 1500; __t.gunner.firstAt -= 3500; }")
    page.wait_for_timeout(2600)
    assert page.evaluate("() => [__t.gunner.title, __t.gunner.bars, __t.gunner.note]") == [0, 0, 0]
    # The bars and the text left together.
    assert page.evaluate("() => Math.max(...__t.log.filter(l => l[1] === 0 && l[2] > 0 && l[2] < 1 && l[3] < 1 && l[4].startsWith('ARROWS')).map(l => Math.abs(l[2] - l[3])))") < 0.1
    # The autopilot takes over, then the player comes back: a word each way, no bars, no key hint.
    page.evaluate("() => { __t.log.length = 0; __t.gunner.inputAt = -Infinity; for (const dx of [-200, 200]) { const e = __t.put(dx, 200); e.vx = e.vy = 0; } }")
    page.wait_for_function("() => __t.log.some(l => l[4] === 'AUTOPILOT ON' && l[3] > 0.5)", timeout=5000)
    page.evaluate("() => __t.clear()")
    page.keyboard.press("KeyD")
    page.wait_for_function("() => __t.log.some(l => l[4] === 'AUTOPILOT OFF' && l[3] > 0.5)", timeout=5000)
    page.wait_for_timeout(300)
    assert page.evaluate("() => __t.log.every(l => l[2] === 0 && l[1] === 0 && !(l[3] > 0 && l[4].startsWith('ARROWS')))")
    # Nothing ever jumps by more than a frame's worth of fade.
    assert page.evaluate("() => { let worst = 0; for (let i = 1; i < __t.log.length; i++) { const a = __t.log[i - 1], b = __t.log[i]; if (a[4] === b[4]) worst = Math.max(worst, Math.abs(b[3] - a[3]) - (b[0] + 20) / 120); } return worst; }") <= 0
    assert not errors


def test_quiet_engines_fly_slowly_until_an_enemy_shows_up(page: Page, errors):
    play(page)
    top = """quiet => new Promise(done => { const g = __t.gunner; __t.clear(); g.x = __t.P1.shipX = 60; g.vx = 0;
      let best = 0; const from = performance.now();
      const step = () => { __t.P1.lastEnemyAt = performance.now() - (quiet ? 60000 : 0); best = Math.max(best, Math.abs(g.vx)); if (performance.now() - from < 800) requestAnimationFrame(step); else done(best); }; step(); })"""
    page.evaluate("() => { __t.P1.lastEnemyAt = performance.now() - 60000; }")
    page.keyboard.down("KeyD")
    page.wait_for_timeout(4200)
    quiet = page.evaluate(top, True)
    page.keyboard.up("KeyD")
    page.evaluate("() => { __t.P1.lastEnemyAt = performance.now(); }")
    page.wait_for_timeout(1500)
    page.keyboard.down("KeyD")
    awake = page.evaluate(top, False)
    page.keyboard.up("KeyD")
    assert 0.38 < quiet < 0.45 and 1.15 < awake < 1.32, (quiet, awake)
    # A real enemy wakes them.
    page.evaluate("() => { __t.P1.lastEnemyAt = performance.now() - 60000; }")
    page.wait_for_timeout(300)
    assert 0 < page.evaluate("() => __t.P1.idleBlend") < 0.6   # it eases down
    page.wait_for_function("() => { __t.gunner.inputAt = performance.now(); return __t.P1.idleBlend === 1; }", timeout=6000)
    page.evaluate("() => { const e = __t.put(0, 200); e.vx = e.vy = 0; }")
    page.wait_for_timeout(300)
    assert 0.4 < page.evaluate("() => __t.P1.idleBlend") < 1   # and back up
    page.wait_for_function("() => __t.P1.idleBlend === 0", timeout=4000)
    assert not errors


def test_a_lost_streak_shows_and_sounds_once(page: Page, errors):
    play(page)
    page.keyboard.press("KeyD")
    page.evaluate("() => { __t.clear(); __t.fx = []; const f = window.PhSound.fx; window.PhSound.fx = (k, o) => { __t.fx.push(k); return f && f(k, o); }; }")
    page.evaluate(RUN, 10)
    page.evaluate(MISS)   # the satellite takes this one
    assert page.evaluate("() => [__t.gunner.lost, __t.fx.includes('gunLost'), __t.fx.includes('gunSave')]") == [None, False, True]
    page.evaluate(MISS)
    assert page.evaluate("() => [!!__t.gunner.lost, __t.rank(), __t.fx.filter(k => k === 'gunLost').length]") == [True, 0, 1]
    page.wait_for_timeout(600)
    assert page.evaluate("() => [__t.gunner.noteText, __t.gunner.note > 0.9]") == ["STREAK LOST", True]
    page.wait_for_function("() => __t.gunner.note === 0", timeout=5000)
    page.evaluate(MISS)   # nothing to lose: no fuss
    assert page.evaluate("() => [__t.gunner.lost, __t.fx.filter(k => k === 'gunLost').length]") == [None, 1]
    assert not errors


def test_a_shot_takes_exactly_what_the_reticles_mark(page: Page, errors):
    play(page)
    page.keyboard.press("KeyD")
    got = page.evaluate("""() => { const out = {}; for (const [n, power] of [[0, 4], [12, 4], [30, 4], [60, 4], [60, 1]]) { const hits = new Set();
      for (let i = 0; i < 60; i++) { __t.clear(); __t.gunner.streak = n; __t.gunner.power = power; for (const dx of [0, 60, -60, 100]) __t.put(dx, 200); const all = [...__t.P1.entities]; __t.fire(); hits.add(all.filter(e => e.state !== 'alive').length); }
      out[n + '/' + power] = [...hits]; } __t.clear(); return out; }""")
    assert got == {"0/4": [1], "12/4": [1], "30/4": [1], "60/4": [3], "60/1": [2]}
    assert not errors


def test_satellites_wind_down_with_the_engines(page: Page, errors):
    play(page)
    page.keyboard.press("KeyD")
    turn = """quiet => new Promise(ok => { __t.clear(); __t.gunner.sats.push({ off: 0 }); let from = 0, was, at, sum = 0, time = 0;   // the game counts 100 ms of a frame at most
      const s = t => { const g = __t.gunner; g.inputAt = performance.now(); __t.P1.entities.length = 0; __t.P1.lastEnemyAt = quiet ? -1e9 : performance.now(); __t.P1.idleBlend = quiet ? 1 : 0;
        if (!from) from = t; else { let d = g.spin - was; if (d < 0) d += Math.PI * 2; sum += d; time += Math.min(100, t - at); }
        was = g.spin; at = t; if (t - from < 1500) requestAnimationFrame(s); else ok(sum / time); }; requestAnimationFrame(s); })"""
    awake, quiet = page.evaluate(turn, False), page.evaluate(turn, True)
    assert awake > 0 and 0.25 < quiet / awake < 0.42, (awake, quiet)
    assert not errors


def test_the_beam_never_reaches_past_an_enemy_it_just_lost(page: Page, errors):
    play(page)
    page.keyboard.press("KeyD")
    page.evaluate("() => { __t.clear(); __t.gunner.streak = 50; const e = __t.put(45, 200); e.vx = e.vy = 0; }")
    page.wait_for_function("() => { __t.gunner.inputAt = performance.now(); __t.gunner.streak = 50; return __t.gunner.beamLock > 0.95; }", timeout=5000)
    gone, lean, ex, ey = page.evaluate("""() => new Promise(ok => { const e = __t.P1.entities[0]; __t.P1.entities.length = 0;
      requestAnimationFrame(() => requestAnimationFrame(() => ok([__t.gunner.beamGone, __t.gunner.beamLean, e.x, e.y]))); })""")
    assert gone["pin"] and abs(gone["x"] - ex) < 8 and abs(gone["y"] - ey) < 8 and lean == 0, (gone, lean, ex, ey)
    page.wait_for_function("() => __t.gunner.beamGone === null", timeout=2000)
    assert not errors
