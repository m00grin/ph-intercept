"""
Playwright end-to-end browser tests for ph-intercept.

Requires the dev server running on http://localhost:8005.
All Pi-hole API routes are intercepted so no real Pi-hole is needed.

Run with:
  python3 -m pytest tests/test_browser.py -v --timeout=30
"""

import json
import re
import time

import pytest
from playwright.sync_api import Page, Route, expect


BASE = "http://localhost:8005"

# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def mock_pihole_api(page: Page):
    """Intercept all Pi-hole API calls so tests don't need a live Pi-hole."""

    def handle_stats(route: Route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "percent": 18.5,
                "queries": 2000,
                "blocked": 370,
                "gravity": 120000,
                "blocking": True,
                "block_timer": None,
            }),
        )

    def handle_toggle(route: Route):
        body = route.request.post_data_json or {}
        enable = body.get("enable", True)
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"blocking": bool(enable)}),
        )

    def handle_gravity(route: Route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True}),
        )

    def handle_events(route: Route):
        # Return a minimal SSE response with one fake blocked event then close
        events = json.dumps([{
            "domain": "ads.example.com",
            "status": "blocked",
            "source": "blocked",
            "client": "testpc",
        }])
        body = f": ok\n\ndata: {events}\n\n"
        route.fulfill(
            status=200,
            headers={
                "Content-Type": "text/event-stream",
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
            body=body,
        )

    page.route("**/api/pihole/stats", handle_stats)
    page.route("**/api/pihole/toggle", handle_toggle)
    page.route("**/api/pihole/gravity-update", handle_gravity)
    page.route("**/api/pihole/events", handle_events)


# ── Page load & structure ─────────────────────────────────────────────────────

def test_page_title(page: Page):
    page.goto(BASE)
    assert page.title() == "ph-intercept"


def test_page_has_canvases(page: Page):
    page.goto(BASE)
    assert page.locator("#starfield").count() == 1
    assert page.locator("#pihole-canvas").count() == 1


def test_bg_config_injected(page: Page):
    page.goto(BASE)
    cfg = page.evaluate("() => window.BG_CONFIG")
    assert cfg is not None
    assert "bg_mode" in cfg
    assert "sky_ra" in cfg
    assert "sky_dec" in cfg


def test_bg_config_has_correct_defaults(page: Page):
    page.goto(BASE)
    cfg = page.evaluate("() => window.BG_CONFIG")
    assert cfg["bg_mode"] == "starfield"
    assert cfg["bg_image"] == ""


def test_pihole_link_element_present(page: Page):
    page.goto(BASE)
    link = page.locator("#pihole-link")
    assert link.count() == 1
    href = link.get_attribute("data-href")
    assert href and "admin" in href


def test_settings_button_present(page: Page):
    page.goto(BASE)
    assert page.locator("#settings-btn").count() == 1


def test_favicon_loads(page: Page):
    page.goto(BASE)
    resp = page.request.get(f"{BASE}/static/icons/favicon.ico")
    assert resp.status == 200


# ── JS assets load without errors ─────────────────────────────────────────────

def test_no_js_errors_on_load(page: Page):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors on load: {errors}"


def test_game_js_iife_executes(page: Page):
    page.goto(BASE)
    page.wait_for_timeout(500)
    # enterPiholeMode is defined inside the game.js IIFE and exposed on window
    has_fn = page.evaluate("() => typeof window.enterPiholeMode === 'function'")
    assert has_fn


def test_bg_config_global_set(page: Page):
    page.goto(BASE)
    result = page.evaluate("() => typeof window.BG_CONFIG")
    assert result == "object"


# ── Splash → game transition ──────────────────────────────────────────────────

def test_splash_canvas_created_then_removed(page: Page):
    page.goto(BASE)
    # Splash canvas exists immediately after load
    page.wait_for_selector("#splash-canvas", timeout=3000)
    # After ~3s the splash fades and removes itself
    page.wait_for_function(
        "() => !document.getElementById('splash-canvas')",
        timeout=6000,
    )


def test_splash_skipped_within_cooldown(page: Page):
    page.add_init_script("try { sessionStorage.setItem('ph_splash_t', String(Date.now())); } catch (e) {}")
    page.goto(BASE)
    page.wait_for_function("() => document.body.classList.contains('pihole-mode')", timeout=5000)
    assert page.evaluate("() => !document.getElementById('splash-canvas')")


def test_splash_failure_still_starts_game(page: Page):
    page.add_init_script("""
        const orig = HTMLCanvasElement.prototype.getContext;
        HTMLCanvasElement.prototype.getContext = function (...args) {
            const ctx = orig.apply(this, args);
            if (this.id === 'splash-canvas' && ctx) ctx.fillText = () => { throw new Error('forced splash failure'); };
            return ctx;
        };
    """)
    page.goto(BASE)
    page.wait_for_function("() => document.body.classList.contains('pihole-mode')", timeout=5000)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=3000)


def test_pihole_mode_activates_after_splash(page: Page):
    page.goto(BASE)
    # enterPiholeMode sets the game canvas active; wait for splash to complete
    page.wait_for_function(
        "() => !document.getElementById('splash-canvas')",
        timeout=6000,
    )
    # The pihole canvas should be visible (non-zero size)
    canvas = page.locator("#pihole-canvas")
    box = canvas.bounding_box()
    assert box and box["width"] > 0 and box["height"] > 0


# ── HUD & stats ───────────────────────────────────────────────────────────────

def test_stats_api_called_after_game_start(page: Page):
    requests_seen = []
    page.on("request", lambda r: requests_seen.append(r.url) if "stats" in r.url else None)
    page.goto(BASE)
    page.wait_for_function(
        "() => !document.getElementById('splash-canvas')",
        timeout=6000,
    )
    page.wait_for_timeout(2000)
    assert any("stats" in url for url in requests_seen), "Stats endpoint never called"


def test_events_sse_connected_after_game_start(page: Page):
    requests_seen = []
    page.on("request", lambda r: requests_seen.append(r.url) if "events" in r.url else None)
    page.goto(BASE)
    page.wait_for_function(
        "() => !document.getElementById('splash-canvas')",
        timeout=6000,
    )
    page.wait_for_timeout(1500)
    assert any("events" in url for url in requests_seen), "SSE events endpoint never connected"


def test_sse_reconnects_after_error(page: Page):
    """SSE onerror handler schedules a reconnect within the initial 3s window."""
    connect_count = []

    def handle_events(route: Route):
        connect_count.append(1)
        if len(connect_count) == 1:
            route.abort("failed")  # first connection fails → triggers onerror + retry
        else:
            route.fulfill(
                status=200,
                headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"},
                body=": ok\n\n",
            )

    page.route("**/api/pihole/events", handle_events)
    page.goto(BASE)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=6000)
    # Initial fail + 3s retry delay + buffer
    page.wait_for_timeout(5000)
    assert len(connect_count) >= 2, "SSE did not reconnect after error"


# ── Settings menu ─────────────────────────────────────────────────────────────

def test_settings_btn_click_opens_menu(page: Page):
    page.goto(BASE)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=6000)
    page.wait_for_timeout(500)

    btn = page.locator("#settings-btn")
    btn.click()
    # The canvas-drawn menu is not a DOM element, but the button gets the class
    assert page.locator("#settings-btn.menu-open").count() == 1


def test_settings_btn_toggle_closes_menu(page: Page):
    page.goto(BASE)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=6000)
    page.wait_for_timeout(500)

    btn = page.locator("#settings-btn")
    btn.click()
    assert page.locator("#settings-btn.menu-open").count() == 1
    btn.click()
    assert page.locator("#settings-btn.menu-open").count() == 0


# ── localStorage persistence ──────────────────────────────────────────────────

def test_display_settings_persist_across_reload(page: Page):
    page.goto(BASE)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=6000)
    page.wait_for_timeout(500)

    # Write known display settings to localStorage directly
    page.evaluate("""() => {
        localStorage.setItem('ph_display', JSON.stringify({
            friendlies: false,
            domain: true,
            client: true,
        }));
    }""")

    # Reload and verify the settings are read back
    page.reload()
    page.wait_for_timeout(500)

    stored = page.evaluate("""() => {
        try { return JSON.parse(localStorage.getItem('ph_display')); } catch { return null; }
    }""")
    assert stored is not None
    assert stored["friendlies"] is False
    assert stored["domain"] is True
    assert stored["client"] is True


def test_ship_selection_persists_in_session_storage(page: Page):
    page.goto(BASE)
    page.wait_for_timeout(500)

    page.evaluate("() => sessionStorage.setItem('ph_ship', 'falcon')")
    page.reload()
    page.wait_for_timeout(500)

    ship = page.evaluate("() => sessionStorage.getItem('ph_ship')")
    assert ship == "falcon"


# ── ESC key / return URL ──────────────────────────────────────────────────────

def test_esc_does_nothing_when_no_return_url(page: Page):
    page.goto(BASE)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=6000)

    original_url = page.url
    page.keyboard.press("Escape")
    page.wait_for_timeout(500)
    # Should still be on the same page
    assert page.url == original_url


# ── Canvas sizing ─────────────────────────────────────────────────────────────

def test_canvas_fills_viewport(page: Page):
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(BASE)
    page.wait_for_timeout(500)

    canvas = page.locator("#pihole-canvas")
    box = canvas.bounding_box()
    assert box["width"] == pytest.approx(1280, abs=2)
    assert box["height"] == pytest.approx(800, abs=2)


def test_canvas_resizes_with_viewport(page: Page):
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(BASE)
    page.wait_for_timeout(500)

    page.set_viewport_size({"width": 375, "height": 667})
    page.wait_for_timeout(300)

    canvas = page.locator("#pihole-canvas")
    box = canvas.bounding_box()
    assert box["width"] == pytest.approx(375, abs=2)


# ── Static assets ─────────────────────────────────────────────────────────────

def test_all_fonts_load(page: Page):
    font_failures = []
    page.on("response", lambda r: font_failures.append(r.url)
            if r.url.endswith(".woff2") and r.status != 200 else None)
    page.goto(BASE)
    page.wait_for_timeout(1000)
    assert font_failures == [], f"Font(s) failed to load: {font_failures}"


def test_stars_json_loads_in_starfield_mode(page: Page):
    """stars-lite.json should be fetched when BG_MODE=starfield (the default)."""
    requests_seen = []
    page.on("request", lambda r: requests_seen.append(r.url) if "stars-lite" in r.url else None)
    page.goto(BASE)
    page.wait_for_timeout(2000)
    assert any("stars-lite" in url for url in requests_seen), "stars-lite.json never fetched"


def test_no_404s_on_load(page: Page):
    failures = []
    page.on("response", lambda r: failures.append(f"{r.status} {r.url}")
            if r.status == 404 else None)
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert failures == [], f"404s on page load: {failures}"


# ── Meta / accessibility ──────────────────────────────────────────────────────

def test_meta_description_present(page: Page):
    page.goto(BASE)
    meta = page.locator('meta[name="description"]')
    assert meta.count() == 1
    content = meta.get_attribute("content")
    assert content and len(content) > 10


def test_page_has_lang_attribute(page: Page):
    page.goto(BASE)
    lang = page.evaluate("() => document.documentElement.lang")
    assert lang == "en"


def test_mobile_portrait_canvas_fills_viewport(page: Page):
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(BASE)
    page.wait_for_timeout(500)

    canvas = page.locator("#pihole-canvas")
    box = canvas.bounding_box()
    assert box["width"] == pytest.approx(390, abs=2)
    assert box["height"] == pytest.approx(844, abs=2)


def test_bfcache_reentry_during_exit_does_not_blank_screen(page: Page):
    """enterPiholeMode called during the 650ms exit cleanup window should cancel the
    timer so the canvas stays visible — this is the bfcache race condition fix."""
    page.goto(BASE)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=6000)
    page.wait_for_timeout(500)

    page.evaluate("""() => {
        if (typeof window.exitPiholeMode === 'function') window.exitPiholeMode();
        if (typeof window.enterPiholeMode === 'function') window.enterPiholeMode();
    }""")

    # Wait past the 650ms cleanup timeout; timer should have been cancelled
    page.wait_for_timeout(800)

    canvas = page.locator("#pihole-canvas")
    box = canvas.bounding_box()
    assert box and box["width"] > 0, "Canvas went blank after bfcache re-entry"


# ── Pi-hole link ──────────────────────────────────────────────────────────────

def test_pihole_link_opens_new_tab(page: Page, context):
    page.goto(BASE)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=6000)
    page.wait_for_timeout(500)

    # #pihole-link is display:none (data carrier only); dispatch_event bypasses visibility
    with context.expect_page() as new_page_info:
        page.locator("#pihole-link").dispatch_event("click")
    new_page = new_page_info.value
    assert new_page is not None
    new_page.close()
