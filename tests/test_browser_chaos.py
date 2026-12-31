"""Everything at once, at random: keys, clicks, touches, window sizes, ships, modes, floods of queries, blocking going
off and on, and the window losing focus, all while the game runs. Seeded, so a failure repeats. After every step the
game must still be drawing, with sane positions, bounded lists, and no error anywhere.

The API is stubbed, so nothing here can reach a real ad-blocker. Requires the dev server on http://localhost:8005.
"""
import json
import random

import pytest
from playwright.sync_api import Page

BASE = "http://localhost:8005"
HOOK = "  const _gunnerHeld = action"
PROBE = """  { let frames = 0; const tick = () => { frames++; requestAnimationFrame(tick); }; requestAnimationFrame(tick);
  window.__c = { put: (two, n, status) => { for (let i = 0; i < n; i++) spawnEntity(two ? P2 : P1, { status, domain: 'd' + Math.floor(Math.random() * 400) + '.example', client: '10.0.0.' + (i % 250), source: 'upstream' }); },
    ship: k => { P1.currentShip = k; }, gunner: on => _setGunnerMode(on), streak: n => { gunner.streak = n; }, wake: () => { gunner.inputAt = performance.now(); },
    look: () => { const bad = [], num = (n, v) => { if (typeof v !== 'number' || !Number.isFinite(v)) bad.push(n + '=' + v); };
      for (const [n, P] of [['P1', P1], ['P2', P2]]) { num(n + '.x', P.shipX); num(n + '.y', P.shipY); num(n + '.idle', P.idleBlend || 0); for (const e of P.entities) { num(n + '.e.x', e.x); num(n + '.e.y', e.y); } }
      for (const k of ['x', 'y', 'vx', 'vy', 'spin', 'beamLen', 'beamLean', 'beamOn', 'power', 'streak']) num('gunner.' + k, gunner[k]);
      if (gunner.flying && (gunner.x < 0 || gunner.x > W || gunner.y < 0 || gunner.y > H)) bad.push('ship off screen ' + [gunner.x, gunner.y, W, H]);
      return { bad, frames, lists: { p1: P1.entities.length, p2: P2.entities.length, q: P1.queue.length, explosions: explosions.length, debris: debris.length, rings: chainRings.length, bits: domainFragments.length, lasers: P1.lasers.length, sats: gunner.sats.length, flew: gunner.flew.length } }; } }; }
"""
KEYS = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "KeyA", "KeyD", "KeyW", "KeyS", "Space", "Escape", "Tab", "Enter"]
SIZES = [(1280, 720), (3440, 1440), (800, 480), (480, 800), (360, 640), (780, 360), (1024, 600)]


def _stub(page: Page):
    ok = {"blocking": True, "percent": 12.5, "queries": 1000, "blocked": 125, "gravity": 100000, "block_timer": None, "provider": "pihole"}
    page.route("**/api/**", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True})))
    for api in ("pihole", "pihole2"):
        page.route(f"**/api/{api}/stats", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(ok)))
        page.route(f"**/api/{api}/events", lambda r: r.fulfill(status=200, content_type="text/event-stream", body=": ok\n\n"))
    page.route("**/api/2p/status", lambda r: r.fulfill(status=200, content_type="application/json", body='{"mode":"local","local_configured":true}'))


@pytest.mark.timeout(100)
@pytest.mark.parametrize("two", [False, True], ids=["1p", "2p"])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_nothing_breaks_when_everything_happens(page: Page, seed, two):
    rnd, errors = random.Random(seed * 10 + two), []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
    page.context.on("page", lambda p: p.close())   # a click on the project's own links
    page.add_init_script("window.__PH_TEST = true; window.TWO_PLAYER_ENABLED = %s;" % json.dumps(two) +
                         "localStorage.setItem('ph_sound', JSON.stringify({on: false, db: -12}));"
                         "localStorage.setItem('ph_display', JSON.stringify({gunner: true, domain: true, client: true}));")
    _stub(page)

    def game(route):
        js = route.fetch().text()
        assert js.count(HOOK) == 1
        route.fulfill(body=js.replace(HOOK, PROBE + HOOK), content_type="text/javascript")
    page.route("**/static/js/game.js*", game)
    page.goto(BASE + "/")
    page.wait_for_function("() => window.__c && !document.getElementById('splash-canvas')", timeout=10000)
    ships = page.evaluate("() => Object.keys(Ships.configs())")
    held, log, last = set(), [], 0

    def step():
        what = rnd.choice(["key", "key", "key", "click", "flood", "flood", "ship", "size", "gunner", "blur", "streak", "power", "window", "drag"])
        log.append(what)
        if what == "key":
            k = rnd.choice(KEYS)
            if k in held:
                page.keyboard.up(k)
                held.discard(k)
            elif k in ("Escape", "Tab", "Enter"):
                page.keyboard.press(k)
            else:
                page.keyboard.down(k)
                held.add(k)
        elif what in ("click", "drag"):
            w, h = page.viewport_size["width"], page.viewport_size["height"]
            page.mouse.move(rnd.randrange(w), rnd.randrange(h))
            page.mouse.down()
            if what == "drag":
                page.mouse.move(rnd.randrange(w), rnd.randrange(h), steps=3)
            page.mouse.up()
        elif what == "flood":
            page.evaluate("([b, n, s]) => __c.put(b, n, s)", [two and rnd.random() < 0.5, rnd.choice([1, 5, 30, 80]), rnd.choice(["blocked", "allowed"])])
        elif what == "ship":
            page.evaluate("k => __c.ship(k)", rnd.choice(ships))
        elif what == "size":
            w, h = rnd.choice(SIZES)
            page.set_viewport_size({"width": w, "height": h})
        elif what == "gunner":
            page.evaluate("on => __c.gunner(on)", rnd.random() < 0.7)
        elif what == "blur":
            page.evaluate("() => { window.dispatchEvent(new Event('blur')); document.dispatchEvent(new Event('visibilitychange')); window.dispatchEvent(new Event('focus')); }")
        elif what == "streak":
            page.evaluate("n => { __c.streak(n); __c.wake(); }", rnd.choice([0, 9, 10, 24, 49, 50, 1000]))
        elif what == "power":
            ok = {"blocking": rnd.random() < 0.6, "percent": 1, "queries": 5, "blocked": 1, "gravity": 9, "block_timer": rnd.choice([None, 30]), "provider": "pihole"}
            page.route("**/api/pihole/stats", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(ok)))
        elif what == "window":
            page.evaluate("() => { const s = window.PhSettings; if (s) (s.isOpen && s.isOpen()) ? s.close() : s.open(); }")

    for i in range(110):
        step()
        page.wait_for_timeout(rnd.choice([10, 60, 120, 250]))
        if i % 10 == 9:
            page.wait_for_timeout(150)
            got = page.evaluate("() => __c.look()")
            assert not errors and not got["bad"], (log[-12:], errors[:3], got["bad"][:5])
            assert got["frames"] > last, ("the game stopped drawing", log[-12:])
            last = got["frames"]
            assert got["lists"]["sats"] <= 3 and got["lists"]["debris"] <= 90 and got["lists"]["q"] <= 200, got["lists"]
    # Left alone, it all drains away.
    for k in list(held):
        page.keyboard.up(k)
    page.wait_for_timeout(3000)
    end = page.evaluate("() => __c.look()")
    assert not errors and not end["bad"], (log[-12:], errors[:3], end["bad"][:5])
    assert end["lists"]["flew"] == 0 and end["lists"]["explosions"] < 80 and end["lists"]["lasers"] < 40, end["lists"]
