"""Read time (#64), auto-hide when the cursor leaves the window (#77), and the settings menu on
short screens. Every API is mocked; needs the dev server on http://localhost:8005.
"""
import json

import pytest
from playwright.sync_api import Page, Route

BASE = "http://localhost:8005"
PORTRAIT = {"width": 900, "height": 1000}


def _open(page: Page, display=None, two_player=False, size=PORTRAIT, events=(), read_only=False, blocking=True):
    page.set_viewport_size(size)
    if read_only:
        def html(route: Route):
            body = route.fetch().text()
            assert "window.READ_ONLY = false" in body
            route.fulfill(status=200, content_type="text/html",
                          body=body.replace("window.READ_ONLY = false", "window.READ_ONLY = true"))
        page.route(BASE + "/", html)
    stats = json.dumps({"percent": 20, "queries": 100, "blocked": 20, "no_error": 80, "gravity": 5000,
                        "blocking": blocking, "block_timer": None})
    sse = "".join(f"data: {json.dumps(batch)}\n\n" for batch in events) or ": ok\n\n"

    def feed(body):
        """The events once; later reconnects get an empty stream, not the same ships again."""
        sent = []

        def go(route: Route):
            route.fulfill(status=200, headers={"Content-Type": "text/event-stream"}, body=": ok\n\n" if sent else body)
            sent.append(1)
        return go

    for api in ("pihole", "pihole2"):
        page.route(f"**/api/{api}/stats", lambda r: r.fulfill(status=200, content_type="application/json", body=stats))
        page.route(f"**/api/{api}/events", feed(sse))
    page.route("**/api/2p/status", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(
        {"mode": "local" if two_player else "off", "local_configured": two_player})))
    saved = "" if display is None else (
        f"if (!localStorage.getItem('ph_display')) localStorage.setItem('ph_display', {json.dumps(json.dumps(display))});")
    page.add_init_script("window.__PH_TEST = true; window.TWO_PLAYER_ENABLED = true;"
                         "try { sessionStorage.setItem('ph_splash_t', String(Date.now()));" + saved + "} catch (e) {}")
    page.goto(BASE)
    page.wait_for_function("() => window.__phTest && !document.getElementById('splash-canvas')", timeout=10000)
    if two_player:
        page.wait_for_function("() => window.__phTest.state().twoPlayerMode === 'local'", timeout=8000)


def _state(page):
    return page.evaluate("() => window.__phTest.state()")


def _frames(page, n=6):
    page.evaluate(f"() => new Promise(r => {{ let k = 0; const f = () => ++k >= {n} ? r() : requestAnimationFrame(f); f(); }})")


def _hud(page):
    """On-screen HUD height in px; 0 once it has slid away."""
    return page.evaluate("() => parseInt(getComputedStyle(document.documentElement).getPropertyValue('--hud-h'))")


def _blocked(n, prefix="ad"):
    return [[{"domain": f"{prefix}{i}.example", "status": "blocked", "source": "blocked", "client": "tv"} for i in range(n)]]


def _ships(page, want, side=1):
    page.wait_for_function(f"() => window.__phTest.ships({side}).length >= {want}", timeout=8000)
    return page.evaluate(f"() => window.__phTest.ships({side})")


def _heard(page, want):
    """Ships that have made their entrance: a reply is timed from there, and its delay is set then."""
    page.wait_for_function(f"() => window.__phTest.ships(1).filter(s => s.heard !== null).length >= {want}", timeout=8000)
    return [s for s in page.evaluate("() => window.__phTest.ships(1)") if s["heard"] is not None]


def _menu(page):
    page.evaluate("() => window.__phTest.openMenu('settings')")
    page.wait_for_function("() => window.__phTest.state().settingsItems.length > 0", timeout=4000)
    _frames(page)
    return _state(page)


def _click(page, hb):
    page.mouse.click(hb["x"] + hb["w"] / 2, hb["y"] + hb["h"] / 2)
    _frames(page)


def _saved(page):
    return page.evaluate("() => JSON.parse(localStorage.getItem('ph_display') || '{}').read")


# ── Read time ────────────────────────────────────────────────────────────────

def test_first_level_is_the_original_timing(page: Page):
    _open(page, events=_blocked(4))
    assert {s["reply"] for s in _heard(page, 3)} == {2800}
    assert abs(_state(page)["shipY"] - PORTRAIT["height"] * 0.65) < 60


@pytest.mark.parametrize("level,k", [(1, 1.6), (2, 2.2)])
def test_higher_levels_keep_ships_longer_and_never_let_one_reach_ours(page: Page, level, k):
    _open(page, {"read": level}, events=_blocked(6))
    ships = _heard(page, 5)
    assert all(2800 < s["reply"] <= 2800 * k + 1 for s in ships), [s["reply"] for s in ships]
    # Sampled every frame until all are gone: none is still flying at our ship's height, and
    # none is shot before its time.
    out = page.evaluate("""() => new Promise(done => {
      const last = new Map(); let deepest = -Infinity, gap = 0, was = performance.now(); const t0 = was;
      const f = () => {
        const n = performance.now(); gap = Math.max(gap, n - was); was = n;
        const s = window.__phTest.ships(1), y = window.__phTest.state().shipY;
        for (const e of s) { last.set(e.domain, e); deepest = Math.max(deepest, e.y - y); }
        if ((last.size && !s.length) || performance.now() - t0 > 12000) done({ gap, left: s.length, deepest, last: [...last.values()] });
        else requestAnimationFrame(f);
      }; f(); })""")
    assert out["left"] == 0
    assert out["deepest"] < -40, "a ship came down to ours before it was shot"
    early = [e for e in out["last"] if (e["heard"] or 0) < e["reply"] - 200 - out["gap"]]   # a stalled frame on a busy machine
    assert not early, f"shot well before due: {early}"


def test_ship_rests_lower_but_clear_of_the_hud(page: Page):
    rest = []
    for level in (0, 1, 2):
        page.unroute_all()
        page.context.clear_cookies()
        _open(page, {"read": level})
        page.evaluate(f"() => localStorage.setItem('ph_display', JSON.stringify({{read: {level}}}))")
        page.reload()
        page.wait_for_function("() => window.__phTest && !document.getElementById('splash-canvas')", timeout=10000)
        page.wait_for_timeout(400)
        rest.append(_state(page)["shipY"])
    assert rest[0] < rest[1] < rest[2]
    assert rest[2] <= PORTRAIT["height"] - 108 - 80 + 1


def test_labels_last_longer(page: Page):
    ev = [[{"domain": "friend.example", "status": "allowed", "source": "upstream", "client": "tv"}]]
    _open(page, {"read": 2}, events=ev)
    _ships(page, 1)
    page.wait_for_function("() => { const s = window.__phTest.ships(1)[0]; return s && s.age > 3500 }", timeout=8000)
    s = page.evaluate("() => window.__phTest.ships(1)[0]")
    assert s["label"] >= 1, "the first level's label would be gone by 3.4 s"


def test_busy_network_eases_back(page: Page):
    _open(page, {"read": 2}, size={"width": 1600, "height": 1400}, events=_blocked(45))
    page.wait_for_function("() => window.__phTest.ships(1).length >= 38", timeout=9000)
    replies = [s["reply"] for s in _heard(page, 38)]
    assert max(replies) > 5800 and min(replies) == 2800


def test_no_effect_where_there_is_no_room(page: Page):
    _open(page, {"read": 2}, size={"width": 780, "height": 360}, events=_blocked(3))
    assert all(s["reply"] < 3300 for s in _heard(page, 2))
    assert _state(page)["shipY"] <= 360 * 0.65 + 1


@pytest.mark.parametrize("bad", [99, -4, 1.5, "2", None, [], {}, True])
def test_odd_saved_values_are_safe(page: Page, bad):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    _open(page, {"read": bad}, events=_blocked(2))
    fire = [s["reply"] for s in _heard(page, 1)]
    assert all(isinstance(f, (int, float)) and 2800 <= f <= 6161 for f in fire)
    assert not errors


@pytest.mark.parametrize("read_only", [False, True])
def test_menu_sets_and_saves_a_level(page: Page, read_only):
    _open(page, read_only=read_only)
    items = _menu(page)["settingsItems"]
    bars = [i for i in items if i["key"] == "read-time" and i["level"] is not None]
    row = next(i for i in items if i["key"] == "read-time" and i["level"] is None)["hitbox"]
    assert len(bars) == 3
    for i in (2, 1, 0):
        _click(page, bars[i]["hitbox"])
        assert _saved(page) == i
    for want in (1, 2, 0):          # the label cycles
        page.mouse.click(row["x"] + 20, row["y"] + row["h"] / 2)
        _frames(page)
        assert _saved(page) == want
    _click(page, bars[2]["hitbox"])
    page.reload()
    page.wait_for_function("() => window.__phTest", timeout=8000)
    assert _saved(page) == 2


def test_other_settings_survive_a_level_change(page: Page):
    _open(page, {"friendlies": False, "domain": False, "client": True, "autohide": False, "crt": False})
    bars = [i for i in _menu(page)["settingsItems"] if i["key"] == "read-time" and i["level"] == 1]
    _click(page, bars[0]["hitbox"])
    d = page.evaluate("() => JSON.parse(localStorage.getItem('ph_display'))")
    assert d == {"friendlies": False, "domain": False, "client": True, "autohide": False, "crt": False, "read": 1, "gunner": False}


def test_player_two_glides_on_tall_screens(page: Page):
    """Resting below 80% of the height used to put player 2 at its fast arrival speed, so it
    jumped each time enemies showed up instead of drifting up."""
    _open(page, {"read": 2}, two_player=True, size={"width": 1200, "height": 1600}, events=_blocked(4))
    step = page.evaluate("""() => new Promise(done => {
      const ys = []; const f = () => {
        const s = window.__phTest.state();
        if (window.__phTest.ships(2).length && s.p2ShipY > 1200) ys.push(s.p2ShipY);
        if (ys.length > 25) done(Math.max(...ys.slice(1).map((y, i) => Math.abs(y - ys[i]))));
        else requestAnimationFrame(f);
      }; f(); })""")
    assert 0 < step < 4, f"moved {step:.1f}px in one frame"


# ── Settings menu on short screens ───────────────────────────────────────────

@pytest.mark.parametrize("two_player", [False, True], ids=["1p", "2p"])
@pytest.mark.parametrize("w,h", [(568, 320), (640, 360), (780, 360), (844, 390), (660, 480), (390, 844), (1280, 720)])
def test_settings_menu_stays_on_screen(page: Page, w, h, two_player):
    _open(page, two_player=two_player, size={"width": w, "height": h})
    st = _menu(page)
    box, items = st["settingsMenu"], st["settingsItems"]
    assert box["y"] >= 0 and box["y"] + box["h"] <= h
    rows = [i["hitbox"] for i in items if i["level"] is None]
    assert all(r["y"] >= box["y"] and r["y"] + r["h"] <= box["y"] + box["h"] + 0.5 for r in rows)
    assert all(r["h"] >= 18 for r in rows)
    # The logos and SETTINGS can share the bottom row, side by side.
    apart = lambda a, b: a["y"] + a["h"] <= b["y"] + 0.5 or a["x"] + a["w"] <= b["x"] + 0.5
    rows.sort(key=lambda r: (r["y"], r["x"]))
    assert all(apart(a, b) for a, b in zip(rows, rows[1:])), "rows overlap"
    if h >= 700:
        assert next(i for i in items if i["key"] == "bg-mode")["hitbox"]["h"] == 28, "roomy screens keep the usual size"


@pytest.mark.parametrize("read_only", [False, True])
@pytest.mark.parametrize("two_player", [False, True], ids=["1p", "2p"])
def test_logos_open_the_dashboards(page: Page, two_player, read_only):
    """READ_ONLY only stops changes, so the logos still open each ad-blocker's web page, as in 1.8.0."""
    _open(page, two_player=two_player, read_only=read_only)
    page.evaluate("""() => { document.getElementById('pihole-link').dataset.href = 'http://one.example/';
      window.P2_DASHBOARD = 'http://two.example/'; window.opened = []; window.open = url => { window.opened.push(url); return null; }; }""")
    want = {"pihole-link": "http://one.example/", **({"pihole-link-2": "http://two.example/"} if two_player else {})}
    for key, url in want.items():
        items = _menu(page)["settingsItems"]
        assert [i["key"] for i in items if i["key"].startswith("pihole-link")] == list(want)
        _click(page, next(i for i in items if i["key"] == key)["hitbox"])
        assert page.evaluate("() => window.opened.pop()") == url


def test_top_row_works_on_a_sideways_phone(page: Page):
    _open(page, {"friendlies": True}, size={"width": 780, "height": 360})
    hb = next(i for i in _menu(page)["settingsItems"] if i["key"] == "friendlies")["hitbox"]
    _click(page, hb)
    assert page.evaluate("() => JSON.parse(localStorage.getItem('ph_display')).friendlies") is False


# ── Auto-hide (#77) ──────────────────────────────────────────────────────────

def _leave(page):
    page.evaluate("() => document.documentElement.dispatchEvent(new MouseEvent('mouseleave'))")


def test_hud_hides_after_the_cursor_leaves_the_window(page: Page):
    _open(page, {"autohide": True})
    page.mouse.move(450, PORTRAIT["height"] - 20)
    page.wait_for_timeout(5000)
    assert _hud(page) == 108, "a cursor resting on the HUD keeps it up"
    _leave(page)
    page.wait_for_function("() => parseInt(getComputedStyle(document.documentElement).getPropertyValue('--hud-h')) === 0",
                           timeout=7000)
    page.mouse.move(450, PORTRAIT["height"] - 20)
    page.wait_for_function("() => parseInt(getComputedStyle(document.documentElement).getPropertyValue('--hud-h')) === 108",
                           timeout=4000)


def test_resting_on_the_menu_button_keeps_the_hud(page: Page):
    _open(page, {"autohide": True})
    b = page.locator("#settings-btn").bounding_box()
    page.mouse.move(450, 900)
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
    page.wait_for_timeout(5500)
    assert _hud(page) == 108


def test_open_menu_keeps_the_hud_with_the_cursor_gone(page: Page):
    _open(page, {"autohide": True})
    page.mouse.move(450, 980)
    _menu(page)
    _leave(page)
    page.wait_for_timeout(5500)
    assert _hud(page) == 108


# ── settings button tap area ─────────────────────────────────────────────────

@pytest.mark.parametrize("two_player", [False, True])
@pytest.mark.parametrize("size", [PORTRAIT, {"width": 390, "height": 844}, {"width": 844, "height": 390},
                                  {"width": 1920, "height": 1080}])
def test_settings_button_has_a_little_room_around_it(page: Page, size, two_player):
    _open(page, two_player=two_player, size=size)
    b = page.locator("#settings-btn").bounding_box()
    assert (b["width"], b["height"]) == (24, 20), "the icon itself stays the same size"
    left, top, right, bottom = b["x"], b["y"], b["x"] + 24, b["y"] + 20
    cx, cy = left + 12, top + 10
    assert top - 6 > size["height"] - _hud(page), "stays inside the HUD, off the play area"
    for x, y in ((cx, top - 5), (cx, bottom + 5), (left - 1, cy), (right + 1, cy)):
        page.mouse.click(x, y)
        assert page.locator("#settings-btn.menu-open").count() == 1, (x - left, y - top)
        page.mouse.click(x, y)
        assert page.locator("#settings-btn.menu-open").count() == 0, (x - left, y - top)
    page.wait_for_timeout(400)   # the bars fly back for 200 ms after closing, and they are clickable too
    for x, y in ((cx, top - 8), (cx, bottom + 8), (left - 4, cy), (right + 4, cy)):
        page.mouse.click(x, y)
        assert page.locator("#settings-btn.menu-open").count() == 0, "no bigger than that"
