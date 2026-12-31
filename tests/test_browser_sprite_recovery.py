"""
Playwright tests for sprite cache recovery.

Three mechanisms clear the stale sprite cache:
  1. visibilitychange to visible (tab hidden/shown or OS screen lock)
  2. window 'focus' (window regains focus after alt-tab or browser app focus)
  3. Sleep-detection setInterval: fires late when machine sleeps with the tab
     already focused, the only mechanism that catches that case.

Scenarios covered:
  - visibilitychange hidden -> visible clears cache
  - visibilitychange to hidden does NOT clear cache
  - window focus clears cache
  - blur then focus (alt-tab out of entire browser, back in)
  - repeated focus/blur cycles
  - all three listeners torn down on exitPiholeMode
  - sleep-detection timer triggers on Date.now jump (no events dispatched)
  - sleep-detection timer does NOT trigger below threshold
  - sleep-detection timer torn down on exitPiholeMode
  - x-frame embed: focus and visibilitychange clear cache inside iframe

Run with:
  python3 -m pytest tests/test_browser_sprite_recovery.py -v --timeout=30
"""

import json

import pytest
from playwright.sync_api import BrowserContext, Page, Route


BASE = "http://localhost:8005"


# ── fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def mock_pihole_api(page: Page):
    def handle_stats(route: Route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "percent": 18.5, "queries": 2000, "blocked": 370,
                "gravity": 120000, "blocking": True, "block_timer": None,
            }),
        )

    def handle_events(route: Route):
        route.fulfill(
            status=200,
            headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"},
            body=": ok\n\n",
        )

    def handle_toggle(route: Route):
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"blocking": True}),
        )

    def handle_gravity(route: Route):
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True}),
        )

    page.route("**/api/pihole/stats",          handle_stats)
    page.route("**/api/pihole/events",         handle_events)
    page.route("**/api/pihole/toggle",         handle_toggle)
    page.route("**/api/pihole/gravity-update", handle_gravity)


def _wait_for_game(page: Page) -> None:
    page.goto(BASE)
    page.wait_for_function(
        "() => !document.getElementById('splash-canvas')", timeout=6000
    )
    page.wait_for_timeout(400)


def _install_spy(page: Page) -> None:
    """Wrap clearSpriteCache to count invocations."""
    page.evaluate("""() => {
        window.__clearCount = 0;
        const orig = window.clearSpriteCache;
        if (typeof orig !== 'function') return;
        window.clearSpriteCache = function () {
            window.__clearCount++;
            return orig.apply(this, arguments);
        };
    }""")


def _clear_count(page: Page) -> int:
    return page.evaluate("() => window.__clearCount || 0")


def _fire_focus(page: Page) -> None:
    page.evaluate("() => window.dispatchEvent(new Event('focus'))")


def _fire_visible(page: Page) -> None:
    page.evaluate("""() => {
        Object.defineProperty(document, 'visibilityState',
            { configurable: true, get: () => 'visible' });
        document.dispatchEvent(new Event('visibilitychange'));
    }""")


def _fire_hidden(page: Page) -> None:
    page.evaluate("""() => {
        Object.defineProperty(document, 'visibilityState',
            { configurable: true, get: () => 'hidden' });
        document.dispatchEvent(new Event('visibilitychange'));
    }""")


# ── listener registration ─────────────────────────────────────────────────────

def test_window_focus_listener_registered(page: Page):
    """window 'focus' triggers clearSpriteCache after enterPiholeMode."""
    _wait_for_game(page)
    triggered = page.evaluate("""() => {
        let called = false;
        const orig = window.clearSpriteCache;
        if (typeof orig !== 'function') return false;
        window.clearSpriteCache = () => { called = true; };
        window.dispatchEvent(new Event('focus'));
        window.clearSpriteCache = orig;
        return called;
    }""")
    assert triggered, "window 'focus' did not trigger clearSpriteCache"


def test_visibilitychange_listener_registered(page: Page):
    """visibilitychange to visible triggers clearSpriteCache."""
    _wait_for_game(page)
    triggered = page.evaluate("""() => {
        let called = false;
        const orig = window.clearSpriteCache;
        if (typeof orig !== 'function') return false;
        window.clearSpriteCache = () => { called = true; };
        Object.defineProperty(document, 'visibilityState',
            { configurable: true, get: () => 'visible' });
        document.dispatchEvent(new Event('visibilitychange'));
        window.clearSpriteCache = orig;
        return called;
    }""")
    assert triggered, "visibilitychange did not trigger clearSpriteCache"


def test_listeners_removed_after_exit(page: Page):
    """Both listeners are torn down when exitPiholeMode is called."""
    _wait_for_game(page)
    page.evaluate("() => window.exitPiholeMode && window.exitPiholeMode()")
    page.wait_for_timeout(750)  # past the 650ms cleanup window

    still_active = page.evaluate("""() => {
        let called = false;
        const orig = window.clearSpriteCache;
        if (typeof orig !== 'function') return false;
        window.clearSpriteCache = () => { called = true; };
        window.dispatchEvent(new Event('focus'));
        Object.defineProperty(document, 'visibilityState',
            { configurable: true, get: () => 'visible' });
        document.dispatchEvent(new Event('visibilitychange'));
        window.clearSpriteCache = orig;
        return called;
    }""")
    assert not still_active, "Listeners still active after exitPiholeMode"


# ── event path: window focus only (tab stays visible) ────────────────────────

def test_window_focus_clears_cache(page: Page):
    """Firing window 'focus' calls clearSpriteCache."""
    _wait_for_game(page)
    _install_spy(page)
    before = _clear_count(page)
    _fire_focus(page)
    assert _clear_count(page) > before, "clearSpriteCache not called on window focus"


# ── event path: visibilitychange ──────────────────────────────────────────────

def test_tab_visible_clears_cache(page: Page):
    """visibilitychange to visible calls clearSpriteCache."""
    _wait_for_game(page)
    _install_spy(page)
    before = _clear_count(page)
    _fire_visible(page)
    assert _clear_count(page) > before, "clearSpriteCache not called on visibilitychange"


def test_tab_hidden_does_not_clear_cache(page: Page):
    """visibilitychange to hidden must NOT clear the sprite cache."""
    _wait_for_game(page)
    _install_spy(page)
    before = _clear_count(page)
    _fire_hidden(page)
    assert _clear_count(page) == before, \
        "clearSpriteCache incorrectly called when tab became hidden"


# ── no-tab-switch (only window focus path) ───────────────────────────────────

def test_no_tab_switch_only_window_focus_fires(page: Page):
    """
    Tab stayed visible the entire time (machine slept, woke).
    visibilitychange never fired, only window 'focus' can clear the cache.
    This is the exact scenario the 1.1.6 fix addresses.
    """
    _wait_for_game(page)
    _install_spy(page)
    # Do NOT fire visibilitychange: only focus
    before = _clear_count(page)
    _fire_focus(page)
    assert _clear_count(page) > before, \
        "window focus (v1.1.6 fix) did not clear sprite cache"


def test_window_focus_independent_of_visibility(page: Page):
    """focus and visibilitychange are orthogonal, both independently clear."""
    _wait_for_game(page)
    _install_spy(page)

    before = _clear_count(page)
    _fire_focus(page)
    after_focus = _clear_count(page)
    assert after_focus > before, "window focus alone did not clear cache"

    _fire_visible(page)
    after_vis = _clear_count(page)
    assert after_vis > after_focus, "visibilitychange alone did not clear cache"


# ── browser app focus (alt-tab away from entire browser, then back) ───────────

def test_browser_app_blur_then_focus_clears_cache(page: Page):
    """
    Alt-tab away from the browser application and back.
    Simulated as window blur then window focus.
    """
    _wait_for_game(page)
    _install_spy(page)

    page.evaluate("() => window.dispatchEvent(new Event('blur'))")
    before = _clear_count(page)
    _fire_focus(page)
    assert _clear_count(page) > before, \
        "Regaining browser app focus did not clear sprite cache"


def test_repeated_browser_app_focus_each_clears(page: Page):
    """User alt-tabs in and out multiple times (e.g. during a long session)."""
    _wait_for_game(page)
    _install_spy(page)

    for _ in range(4):
        page.evaluate("() => window.dispatchEvent(new Event('blur'))")
        _fire_focus(page)

    assert _clear_count(page) >= 4, \
        f"Expected >=4 clearSpriteCache calls, got {_clear_count(page)}"


# ── x-frame embed scenarios ───────────────────────────────────────────────────

@pytest.fixture()
def iframe_page(page: Page, context: BrowserContext):
    """Navigate to a host page that embeds ph-intercept in an iframe."""

    def handle_stats(route: Route):
        route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({
                "percent": 18.5, "queries": 2000, "blocked": 370,
                "gravity": 120000, "blocking": True, "block_timer": None,
            }),
        )

    def handle_events(route: Route):
        route.fulfill(
            status=200,
            headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"},
            body=": ok\n\n",
        )

    # Use a dedicated page (not the auto-fixture one) so routes don't conflict
    host = context.new_page()
    host.seen_errors = []
    host.on("pageerror", lambda e: host.seen_errors.append(str(e)))      # from the start, so loading counts
    host.route("**/api/pihole/stats",  handle_stats)
    host.route("**/api/pihole/events", handle_events)

    host.set_content(f"""<!DOCTYPE html>
<html><body style="margin:0">
  <iframe id="embed" src="{BASE}"
          width="900" height="600" style="border:none"></iframe>
</body></html>""")

    # Wait for the iframe frame to appear and its page to reach DOMContentLoaded
    host.wait_for_timeout(500)
    frame = next((f for f in host.frames if BASE in f.url), None)
    if frame:
        try:
            frame.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            pass
        try:
            frame.wait_for_function(
                "() => !document.getElementById('splash-canvas')", timeout=7000
            )
        except Exception:
            pass
        frame.wait_for_timeout(300)

    yield host, frame
    host.close()


def test_iframe_loads_without_js_errors(iframe_page):
    """No JS errors when ph-intercept is embedded in an iframe."""
    host, frame = iframe_page
    assert frame and frame.evaluate("() => !!document.getElementById('pihole-canvas')"), "the page never loaded in the iframe"
    host.wait_for_timeout(500)
    assert host.seen_errors == [], f"JS errors in iframe embed: {host.seen_errors}"


def test_iframe_canvas_is_visible(iframe_page):
    """The game canvas exists inside an iframe."""
    _host, frame = iframe_page
    if frame is None:
        pytest.skip("Could not attach to iframe frame")

    # In some headless engines (Chromium, WebKit) set_content() produces a null
    # origin that prevents iframe loading.  Skip rather than fail in that case.
    body_len = frame.evaluate("() => document.body ? document.body.innerHTML.length : 0")
    if body_len == 0:
        pytest.skip("Iframe did not load content in this headless engine")

    count = frame.evaluate("() => document.querySelectorAll('#pihole-canvas').length")
    assert count == 1, "Canvas element not found inside iframe"


def test_iframe_window_focus_clears_cache(iframe_page):
    """
    window 'focus' inside the embedded frame triggers clearSpriteCache.
    Covers the case where the host page regains focus and the frame's
    window also receives a focus event.
    """
    _host, frame = iframe_page
    if frame is None:
        pytest.skip("Could not attach to iframe frame")

    called = frame.evaluate("""() => {
        let cleared = false;
        const orig = window.clearSpriteCache;
        if (typeof orig !== 'function') return null;
        window.clearSpriteCache = () => { cleared = true; if (orig) orig(); };
        window.dispatchEvent(new Event('focus'));
        window.clearSpriteCache = orig;
        return cleared;
    }""")

    if called is None:
        pytest.skip("clearSpriteCache not accessible in iframe context")
    assert called, "window focus in iframe did not trigger clearSpriteCache"


def test_iframe_visibilitychange_clears_cache(iframe_page):
    """
    visibilitychange to visible inside the embedded frame clears the cache.
    Covers the user switching back to a tab that contains the embedded app.
    """
    _host, frame = iframe_page
    if frame is None:
        pytest.skip("Could not attach to iframe frame")

    called = frame.evaluate("""() => {
        let cleared = false;
        const orig = window.clearSpriteCache;
        if (typeof orig !== 'function') return null;
        window.clearSpriteCache = () => { cleared = true; if (orig) orig(); };
        Object.defineProperty(document, 'visibilityState',
            { configurable: true, get: () => 'visible' });
        document.dispatchEvent(new Event('visibilitychange'));
        window.clearSpriteCache = orig;
        return cleared;
    }""")

    if called is None:
        pytest.skip("clearSpriteCache not accessible in iframe context")
    assert called, "visibilitychange in iframe did not trigger clearSpriteCache"


def test_iframe_sprites_rebuild_after_cache_clear(iframe_page):
    """
    Inside an iframe: getCachedSprite returns a fresh object after clearSpriteCache().
    Verifies the cache/rebuild cycle works in an embedded context.
    """
    _host, frame = iframe_page
    if frame is None:
        pytest.skip("Could not attach to iframe frame")

    result = frame.evaluate("""() => {
        if (typeof clearSpriteCache !== 'function' ||
            typeof getCachedSprite  !== 'function') {
            return { skip: true };
        }
        const bmp   = [[1, 0, 1], [0, 1, 0]];
        const color = 'rgba(50,150,255,1)';
        const glow  = 'rgba(50,150,255,0.3)';
        const px    = 3;

        clearSpriteCache();
        const sp1 = getCachedSprite(bmp, color, glow, px);
        if (!sp1) return { ok: false, reason: 'sp1 null' };

        clearSpriteCache();

        const sp2 = getCachedSprite(bmp, color, glow, px);
        if (!sp2) return { ok: false, reason: 'sp2 null' };

        return { ok: true, isNew: sp2 !== sp1, w: sp2.w, h: sp2.h };
    }""")

    if result.get("skip"):
        pytest.skip("getCachedSprite not accessible in iframe context")
    assert result["ok"],    f"[iframe] rebuild failed: {result.get('reason')}"
    assert result["isNew"],  "[iframe] stale reference returned (not rebuilt)"
    assert result["w"] > 0, "[iframe] rebuilt sprite has zero width"


# ── sleep-detection timer ─────────────────────────────────────────────────────
#
# Previous tests only verified that clearSpriteCache() is called when synthetic
# focus/visibilitychange events are dispatched.  They all passed even though the
# bug was still present, because those events never fire when the machine sleeps
# while the tab stays focused.
#
# The sleep-detection timer is the ONLY mechanism that handles that case.  These
# tests exercise it directly: no focus or visibilitychange events are fired.
# clearSpriteCache() must be called solely because a setInterval callback notices
# that Date.now() jumped by more than the threshold.


def _patch_date_now_plus(page: Page, extra_ms: int) -> None:
    """Add extra_ms to every future Date.now() call on the page."""
    page.evaluate(f"""() => {{
        const _real = Date.now;
        Date.now = () => _real() + {extra_ms};
    }}""")


def test_sleep_detection_timer_clears_cache_on_wake(page: Page):
    """
    Core scenario: machine sleeps while the tab stays focused and visible.
    Neither visibilitychange nor window.focus fires.  The sleep-detection
    setInterval is the only thing that can clear the stale sprite cache.

    We simulate the Date.now jump that the timer sees on wake, then wait one
    real interval (4 s) for the callback to fire naturally.  No synthetic
    events are dispatched.
    """
    _wait_for_game(page)
    _install_spy(page)
    before = _clear_count(page)

    # Simulate machine waking from sleep: Date.now now reports 20 s in the
    # future from the timer's last-check timestamp.  The threshold is 12 s,
    # so the next callback invocation must call clearSpriteCache().
    _patch_date_now_plus(page, 20_000)

    # Wait for one real timer interval to elapse (interval = 4 s).
    page.wait_for_timeout(5_500)

    assert _clear_count(page) > before, (
        "Sleep-detection timer did not call clearSpriteCache() after a "
        "simulated machine-sleep Date.now jump.  "
        "No focus or visibilitychange events were fired, this is the exact "
        "scenario that broke v1.1.6."
    )


def test_sleep_detection_timer_below_threshold_does_not_clear(page: Page):
    """
    A Date.now jump well below the threshold (12 s) must NOT trigger a clear.
    Normal browser jitter or brief tab throttling should not cause a rebuild.

    We use a 4 s jump, half the interval, so every tick sees a gap of
    ~4 s (elapsed) + 4 s (jump) = ~8 s, safely below 12 s regardless of
    timer jitter.  Using 8 s would be unreliable: 8 s + 4.2 s elapsed = 12.2 s,
    which crosses the threshold.
    """
    _wait_for_game(page)
    _patch_date_now_plus(page, 4_000)
    _install_spy(page)
    before = _clear_count(page)

    # Wait for two timer ticks.  Each sees ~(4 s elapsed + 4 s jump) = ~8 s < 12 s.
    page.wait_for_timeout(9_000)

    assert _clear_count(page) == before, (
        "Sleep-detection timer triggered clearSpriteCache() for a sub-threshold "
        f"Date.now gap (4 s jump, threshold 12 s).  count before={before}, "
        f"after={_clear_count(page)}"
    )


def test_sleep_detection_timer_removed_on_exit(page: Page):
    """
    After exitPiholeMode() the sleep-detection timer must be cancelled.
    A subsequent Date.now jump must NOT trigger clearSpriteCache().
    """
    _wait_for_game(page)
    page.evaluate("() => window.exitPiholeMode && window.exitPiholeMode()")
    page.wait_for_timeout(800)  # past the 650 ms exit animation window

    _install_spy(page)
    before = _clear_count(page)

    _patch_date_now_plus(page, 20_000)
    page.wait_for_timeout(5_500)

    assert _clear_count(page) == before, (
        "Sleep-detection timer is still firing after exitPiholeMode(), "
        "clearInterval was not called on exit."
    )
