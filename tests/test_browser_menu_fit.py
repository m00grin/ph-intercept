"""The longest timed-disable menu (AdGuard Home's: six rows) fits on small screens,
for player 1 alone and for both sides of 2-player, at every tested size.

The page is served with AdGuard Home as the ad-blocker by rewriting the provider in
the HTML; every API is mocked. Screenshots go to SHOTS for a human look.

Requires the dev server running on http://localhost:8005.
"""
import json
from pathlib import Path

import pytest
from playwright.sync_api import Page, Route

BASE = "http://localhost:8005"
SHOTS = Path(__file__).resolve().parent / "runs" / "menu-fit"
SIZES = [(568, 320), (640, 360), (780, 360), (660, 480), (800, 480), (1280, 720)]


def _serve(page: Page, two_player: bool):
    def html(route: Route):
        body = route.fetch().text()
        body = body.replace('window.PROVIDER = "pihole"', 'window.PROVIDER = "adguard"')
        body = body.replace('window.P2_PROVIDER = "pihole"', 'window.P2_PROVIDER = "adguard"')
        route.fulfill(status=200, content_type="text/html", body=body)

    def stats(route: Route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(
            {"percent": 20, "queries": 100, "blocked": 20, "no_error": 80, "gravity": 5000, "blocking": True,
             "block_timer": None, "provider": "adguard"}))

    page.route(BASE + "/", html)
    for api in ("pihole", "pihole2"):
        page.route(f"**/api/{api}/stats", stats)
        page.route(f"**/api/{api}/events", lambda r: r.fulfill(status=200, headers={"Content-Type": "text/event-stream"},
                                                               body=": ok\n\n"))
    page.route("**/api/2p/status", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(
        {"mode": "local" if two_player else "off", "local_configured": two_player})))
    # Skip the splash (as a reload within 45 s does), so screenshots show the game.
    page.add_init_script("window.__PH_TEST = true; window.TWO_PLAYER_ENABLED = true;"
                         "try { sessionStorage.setItem('ph_splash_t', String(Date.now())) } catch (e) {}")


def _frames(page: Page, n=8):
    page.evaluate(f"() => new Promise(r => {{ let k = 0; const f = () => ++k >= {n} ? r() : requestAnimationFrame(f); f(); }})")


@pytest.mark.parametrize("width,height", SIZES, ids=[f"{w}x{h}" for w, h in SIZES])
@pytest.mark.parametrize("side", [1, 2], ids=["p1", "p2"])
def test_longest_menu_fits(page: Page, width, height, side):
    page.set_viewport_size({"width": width, "height": height})
    _serve(page, two_player=side == 2)
    page.goto(BASE)
    page.wait_for_function("() => window.__phTest && window.enterPiholeMode && !document.getElementById('splash-canvas')",
                           timeout=8000)
    page.evaluate("() => window.enterPiholeMode()")
    if side == 2:
        page.wait_for_function("() => window.__phTest.state().twoPlayerMode === 'local'", timeout=8000)
    page.evaluate(f"() => window.__phTest.openShieldMenu({side})")
    key = "shieldMenu" if side == 1 else "p2ShieldMenu"
    items = "shieldItems" if side == 1 else "p2ShieldItems"
    page.wait_for_function(f"() => window.__phTest.state().{key} && window.__phTest.state().{items}.length === 6",
                           timeout=5000)
    _frames(page)
    st = page.evaluate("() => window.__phTest.state()")
    box, rows = st[key], st[items]
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / f"p{side}-{width}x{height}.png"))
    assert box["y"] >= 0, f"menu starts {box['y']}px above the top at {width}x{height}"
    assert box["y"] + box["h"] <= height
    assert all(r["h"] >= 18 for r in rows), [r["h"] for r in rows]
    assert all(r["y"] >= 0 and r["y"] + r["h"] <= height for r in rows)


NAME_SIZES = [(500, 700), (568, 320), (660, 480), (800, 480), (1280, 720)]


@pytest.mark.parametrize("width,height", NAME_SIZES, ids=[f"{w}x{h}" for w, h in NAME_SIZES])
@pytest.mark.parametrize("players", [1, 2])
def test_ship_name_has_room_to_click(page: Page, width, height, players):
    """At least 10 px above the letters, SELECT included with one player, and never outside its column or row."""
    page.set_viewport_size({"width": width, "height": height})
    _serve(page, two_player=players == 2)
    page.add_init_script("""let hud; Object.defineProperty(window, 'HUD', { get: () => hud, set: v => {
        const init = v.init; v.init = c => { window.__C = c; return init.call(v, c); }; hud = v; } });
        window.__at = {}; const f = CanvasRenderingContext2D.prototype.fillText;
        CanvasRenderingContext2D.prototype.fillText = function (t, x, y, ...r) {
          (window.__at[t] ||= {})[Math.round(y)] = [x, y, this.measureText(t).width, parseInt(this.font)]; return f.call(this, t, x, y, ...r); };""")
    page.goto(BASE)
    page.wait_for_function("() => window.__phTest && window.enterPiholeMode && !document.getElementById('splash-canvas')", timeout=8000)
    page.evaluate("() => window.enterPiholeMode()")
    if players == 2:
        page.wait_for_function("() => window.__phTest.state().twoPlayerMode === 'local'", timeout=8000)
    page.wait_for_function("() => __C.P1.blockingEnabled === true && __phTest.state().shipPowerState === 'up' && __C.P1.warpState === 'none'", timeout=8000)
    page.wait_for_timeout(1200)
    page.evaluate("() => { window.__at = {}; }")
    _frames(page)
    boxes = []
    for side in range(1, players + 1):
        hit, name = page.evaluate(f"() => [__C.P{side}.shipMenuHitbox, window.Ships.labels()[__C.P{side}.currentShip]]")
        x, y, w, font = [v for v in page.evaluate("n => Object.values(__at[n])", name)][-1]
        cap = y - font * 0.875
        assert cap - hit["y"] >= 9 and hit["y"] + hit["h"] - y >= 9
        col = min(140, max(95, round(width * 0.16)))      # a name wider than its column is cut off there, and so is its click area
        shown = min(w, col)
        assert hit["x"] <= x - shown / 2 and hit["x"] + hit["w"] >= x + shown / 2 and width - col <= hit["x"] and hit["x"] + hit["w"] <= width
        assert hit["y"] + hit["h"] <= height
        boxes.append(hit)
    if players == 1:
        sy = list(page.evaluate("() => Object.values(__at['SELECT'])"))[0][1]
        assert boxes[0]["y"] + boxes[0]["h"] >= sy
    else:
        assert boxes[0]["y"] + boxes[0]["h"] < boxes[1]["y"]
    for side, b in enumerate(boxes, 1):
        for y in (b["y"] + 1, b["y"] + b["h"] - 1):
            page.mouse.click(b["x"] + b["w"] / 2, y)
            assert page.evaluate(f"() => __C.P{side}.shipMenuOpen"), (side, y)
            _frames(page, 3)
            page.mouse.click(b["x"] + b["w"] / 2, y)
            _frames(page, 3)
