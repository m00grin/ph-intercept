"""
Device-matrix and environment browser tests for ph-intercept.

Covers:
  - Raspberry Pi touchscreens (official 7-inch, rotated, 720p/1080p HDMI)
  - HUD breakpoints at 480 and 660 px widths
  - Amazon Fire tablets (Fire 7, HD 8, HD 10, portrait + landscape)
  - iPad (mini, Air, Pro) + generic Android tablets
  - NUC / mini-PC displays (1080p, 1440p, 4K, ultra-wide)
  - High-DPI contexts (DPR 2 and 3)
  - Touch interaction (tap, toggle, canvas tap, coarse-pointer combos)
  - Display preferences: prefers-reduced-motion, prefers-color-scheme dark/light
  - Orientation changes (portrait ↔ landscape, rapid cycling)
  - Network resilience: stats 500, all endpoints down
  - Visibility / Page Lifecycle API (tab hide + re-show)
  - Rapid resize stress and cross-boundary redraws
  - Long-session stats polling continuity

Run alongside the main suite:
  python3 -m pytest tests/test_browser_devices.py -v --timeout=30
"""

import json

import pytest
from playwright.sync_api import Browser, Page, Route

BASE = "http://localhost:8005"

# ── Shared stats body (reused across route handlers) ─────────────────────────

_STATS_BODY = json.dumps({
    "percent": 18.5, "queries": 2000, "blocked": 370,
    "gravity": 120000, "blocking": True, "block_timer": None,
})

_SSE_BODY = (
    ": ok\n\ndata: "
    + json.dumps([{
        "domain": "ads.example.com", "status": "blocked",
        "source": "blocked", "client": "testpc",
    }])
    + "\n\n"
)


def _apply_pihole_mocks(target):
    """Route all Pi-hole API calls on a page or context object."""
    target.route("**/api/pihole/stats", lambda r: r.fulfill(
        status=200, content_type="application/json", body=_STATS_BODY))
    target.route("**/api/pihole/toggle", lambda r: r.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"blocking": True})))
    target.route("**/api/pihole/gravity-update", lambda r: r.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"ok": True})))
    target.route("**/api/pihole/events", lambda r: r.fulfill(
        status=200,
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
        body=_SSE_BODY,
    ))


# ── Fixtures ─────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def mock_pihole_api(page: Page):
    """Auto-mock Pi-hole routes on the default `page` fixture."""
    _apply_pihole_mocks(page)


@pytest.fixture
def device_page(browser: Browser):
    """
    Factory fixture: call it with device options to get a fresh page that
    already has Pi-hole API routes mocked.

    Usage::

        def test_something(device_page):
            page = device_page(viewport={"width": 800, "height": 480},
                               has_touch=True, device_scale_factor=2)
            page.goto(BASE)
            ...
    """
    contexts = []

    def _make(
        *,
        viewport,
        has_touch=False,
        device_scale_factor=1,
        reduced_motion="no-preference",
        color_scheme="light",
    ):
        ctx = browser.new_context(
            viewport=viewport,
            has_touch=has_touch,
            device_scale_factor=device_scale_factor,
            reduced_motion=reduced_motion,
            color_scheme=color_scheme,
        )
        contexts.append(ctx)
        pg = ctx.new_page()
        _apply_pihole_mocks(pg)
        return pg

    yield _make

    for ctx in contexts:
        ctx.close()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _box(page: Page):
    return page.locator("#pihole-canvas").bounding_box()


def _wait_game(page: Page, timeout: int = 8000):
    page.wait_for_function(
        "() => !document.getElementById('splash-canvas')", timeout=timeout)


# ══════════════════════════════════════════════════════════════════════════════
# Raspberry Pi – viewport and canvas fill
# ══════════════════════════════════════════════════════════════════════════════

def test_rpi_touchscreen_landscape_canvas_fills(device_page):
    """RPi official 7-inch touchscreen in landscape: 800 × 480."""
    page = device_page(viewport={"width": 800, "height": 480}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(800, abs=2)
    assert box["height"] == pytest.approx(480, abs=2)


def test_rpi_touchscreen_portrait_canvas_fills(device_page):
    """RPi touchscreen rotated to portrait: 480 × 800."""
    page = device_page(viewport={"width": 480, "height": 800}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(480, abs=2)
    assert box["height"] == pytest.approx(800, abs=2)


def test_rpi_touchscreen_game_activates(device_page):
    """Game enters active state on the RPi 800 × 480 screen."""
    page = device_page(viewport={"width": 800, "height": 480}, has_touch=True)
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(300)
    box = _box(page)
    assert box and box["width"] > 0 and box["height"] > 0


def test_rpi_touchscreen_no_js_errors(device_page):
    errors = []
    page = device_page(viewport={"width": 800, "height": 480}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors on RPi 800×480: {errors}"


def test_rpi_720p_canvas_fills(device_page):
    """RPi on 720p HDMI output: 1280 × 720."""
    page = device_page(viewport={"width": 1280, "height": 720})
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1280, abs=2)
    assert box["height"] == pytest.approx(720, abs=2)


def test_rpi_1080p_canvas_fills(device_page):
    """RPi on 1080p HDMI output: 1920 × 1080."""
    page = device_page(viewport={"width": 1920, "height": 1080})
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1920, abs=2)
    assert box["height"] == pytest.approx(1080, abs=2)


def test_rpi_1080p_no_js_errors(device_page):
    errors = []
    page = device_page(viewport={"width": 1920, "height": 1080})
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors at 1080p: {errors}"


# ── HUD breakpoint verification ───────────────────────────────────────────────

def test_sub_480_width_canvas_fills_and_game_activates(device_page):
    """
    Below 480 px, the HUD compacts to 84 px (game.js line 2233).
    The game should still activate and fill the viewport.
    """
    page = device_page(viewport={"width": 400, "height": 800}, has_touch=True)
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(300)
    box = _box(page)
    assert box["width"] == pytest.approx(400, abs=2)


def test_sub_480_width_no_js_errors(device_page):
    errors = []
    page = device_page(viewport={"width": 360, "height": 780}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors at 360 px wide: {errors}"


def test_at_660_breakpoint_no_js_errors(device_page):
    """Exactly at the second HUD breakpoint (660 px wide)."""
    errors = []
    page = device_page(viewport={"width": 660, "height": 480})
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors at 660 px wide: {errors}"


# ══════════════════════════════════════════════════════════════════════════════
# Amazon Fire tablets
# ══════════════════════════════════════════════════════════════════════════════

def test_fire_7_landscape_canvas_fills(device_page):
    """Fire 7 (cheapest, very common): 1024 × 600 landscape."""
    page = device_page(viewport={"width": 1024, "height": 600}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1024, abs=2)
    assert box["height"] == pytest.approx(600, abs=2)


def test_fire_hd8_landscape_canvas_fills(device_page):
    """Fire HD 8 landscape: 1280 × 800 — the most common dashboard tablet."""
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1280, abs=2)
    assert box["height"] == pytest.approx(800, abs=2)


def test_fire_hd8_landscape_game_activates(device_page):
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(300)
    box = _box(page)
    assert box and box["width"] > 0


def test_fire_hd8_landscape_no_js_errors(device_page):
    errors = []
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors on Fire HD 8: {errors}"


def test_fire_hd8_portrait_canvas_fills(device_page):
    """Fire HD 8 in portrait mode: 800 × 1280."""
    page = device_page(viewport={"width": 800, "height": 1280}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(800, abs=2)
    assert box["height"] == pytest.approx(1280, abs=2)


def test_fire_hd10_landscape_canvas_fills(device_page):
    """Fire HD 10 landscape: 1920 × 1200."""
    page = device_page(viewport={"width": 1920, "height": 1200}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1920, abs=2)
    assert box["height"] == pytest.approx(1200, abs=2)


def test_fire_hd10_no_js_errors(device_page):
    errors = []
    page = device_page(viewport={"width": 1920, "height": 1200}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors on Fire HD 10: {errors}"


# ══════════════════════════════════════════════════════════════════════════════
# iPad tests
# ══════════════════════════════════════════════════════════════════════════════

def test_ipad_mini_portrait_canvas_fills(device_page):
    """iPad mini portrait: 768 × 1024."""
    page = device_page(viewport={"width": 768, "height": 1024}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(768, abs=2)
    assert box["height"] == pytest.approx(1024, abs=2)


def test_ipad_mini_landscape_canvas_fills(device_page):
    """iPad mini landscape: 1024 × 768."""
    page = device_page(viewport={"width": 1024, "height": 768}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1024, abs=2)
    assert box["height"] == pytest.approx(768, abs=2)


def test_ipad_air_landscape_canvas_fills(device_page):
    """iPad Air / Pro 11-inch landscape: 1180 × 820."""
    page = device_page(viewport={"width": 1180, "height": 820}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1180, abs=2)
    assert box["height"] == pytest.approx(820, abs=2)


def test_ipad_pro_12_landscape_canvas_fills(device_page):
    """iPad Pro 12.9-inch landscape: 1366 × 1024."""
    page = device_page(viewport={"width": 1366, "height": 1024}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1366, abs=2)
    assert box["height"] == pytest.approx(1024, abs=2)


def test_ipad_pro_12_no_js_errors(device_page):
    errors = []
    page = device_page(viewport={"width": 1366, "height": 1024}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors on iPad Pro 12.9: {errors}"


# ══════════════════════════════════════════════════════════════════════════════
# Generic Android tablets
# ══════════════════════════════════════════════════════════════════════════════

def test_android_10in_landscape_canvas_fills(device_page):
    """Generic 10-inch Android tablet landscape: 1920 × 1200."""
    page = device_page(viewport={"width": 1920, "height": 1200}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1920, abs=2)


def test_android_10in_portrait_canvas_fills(device_page):
    """Generic 10-inch Android tablet portrait: 1200 × 1920."""
    page = device_page(viewport={"width": 1200, "height": 1920}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1200, abs=2)
    assert box["height"] == pytest.approx(1920, abs=2)


def test_android_7in_portrait_canvas_fills(device_page):
    """7-inch Android tablet portrait: 600 × 1024."""
    page = device_page(viewport={"width": 600, "height": 1024}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(600, abs=2)
    assert box["height"] == pytest.approx(1024, abs=2)


def test_android_7in_portrait_no_js_errors(device_page):
    errors = []
    page = device_page(viewport={"width": 600, "height": 1024}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors on 7-inch Android portrait: {errors}"


# ══════════════════════════════════════════════════════════════════════════════
# NUC / mini-PC / desktop displays
# ══════════════════════════════════════════════════════════════════════════════

def test_nuc_1080p_canvas_fills(device_page):
    """NUC on 1920 × 1080 TV or monitor."""
    page = device_page(viewport={"width": 1920, "height": 1080})
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1920, abs=2)
    assert box["height"] == pytest.approx(1080, abs=2)


def test_nuc_1440p_canvas_fills(device_page):
    """NUC on 2560 × 1440 monitor."""
    page = device_page(viewport={"width": 2560, "height": 1440})
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(2560, abs=2)
    assert box["height"] == pytest.approx(1440, abs=2)


def test_4k_native_canvas_fills(device_page):
    """4K display at native resolution: 3840 × 2160."""
    page = device_page(viewport={"width": 3840, "height": 2160})
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(3840, abs=2)
    assert box["height"] == pytest.approx(2160, abs=2)


def test_4k_no_js_errors(device_page):
    errors = []
    page = device_page(viewport={"width": 3840, "height": 2160})
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors at 4K: {errors}"


def test_ultrawide_2560x1080_canvas_fills(device_page):
    """21:9 ultra-wide (2560 × 1080)."""
    page = device_page(viewport={"width": 2560, "height": 1080})
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(2560, abs=2)
    assert box["height"] == pytest.approx(1080, abs=2)


def test_ultrawide_3440x1440_canvas_fills(device_page):
    """34-inch ultra-wide (3440 × 1440)."""
    page = device_page(viewport={"width": 3440, "height": 1440})
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(3440, abs=2)
    assert box["height"] == pytest.approx(1440, abs=2)


def test_budget_laptop_1366x768_canvas_fills(device_page):
    """Extremely common budget laptop / old monitor: 1366 × 768."""
    page = device_page(viewport={"width": 1366, "height": 768})
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1366, abs=2)
    assert box["height"] == pytest.approx(768, abs=2)


def test_1280x1024_square_monitor_canvas_fills(device_page):
    """Old 5:4 square monitor (still very common in home lab setups): 1280 × 1024."""
    page = device_page(viewport={"width": 1280, "height": 1024})
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1280, abs=2)
    assert box["height"] == pytest.approx(1024, abs=2)


# ══════════════════════════════════════════════════════════════════════════════
# High-DPI / Retina
# ══════════════════════════════════════════════════════════════════════════════

def test_hidpi_2x_canvas_fills_logical_viewport(device_page):
    """At DPR=2 the canvas fills the *logical* (CSS) viewport, not physical pixels."""
    page = device_page(viewport={"width": 1280, "height": 800}, device_scale_factor=2)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1280, abs=2)
    assert box["height"] == pytest.approx(800, abs=2)


def test_hidpi_3x_canvas_fills_logical_viewport(device_page):
    """DPR=3 (many modern phones/tablets when accessed via desktop browser)."""
    page = device_page(viewport={"width": 1280, "height": 800}, device_scale_factor=3)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1280, abs=2)
    assert box["height"] == pytest.approx(800, abs=2)


def test_hidpi_2x_no_js_errors(device_page):
    errors = []
    page = device_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=2)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors at DPR=2: {errors}"


def test_hidpi_devicepixelratio_matches_context(device_page):
    """window.devicePixelRatio should reflect the context's device_scale_factor."""
    page = device_page(viewport={"width": 800, "height": 600}, device_scale_factor=2)
    page.goto(BASE)
    dpr = page.evaluate("() => window.devicePixelRatio")
    assert dpr == 2


def test_hidpi_touch_tablet_2x_no_js_errors(device_page):
    """iPad-class touch tablet at DPR=2."""
    errors = []
    page = device_page(
        viewport={"width": 1024, "height": 768},
        has_touch=True,
        device_scale_factor=2,
    )
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(300)
    assert errors == [], f"JS errors on touch DPR=2: {errors}"


def test_hidpi_touch_tablet_2x_canvas_fills(device_page):
    page = device_page(
        viewport={"width": 1024, "height": 768},
        has_touch=True,
        device_scale_factor=2,
    )
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1024, abs=2)
    assert box["height"] == pytest.approx(768, abs=2)


def test_rpi_4k_hidpi_no_js_errors(device_page):
    """RPi5 on 4K panel with DPR=2 (common HiDPI wall-display setup)."""
    errors = []
    page = device_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=2)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors on RPi 4K HiDPI: {errors}"


# ══════════════════════════════════════════════════════════════════════════════
# Touch interaction
# ══════════════════════════════════════════════════════════════════════════════

def test_touch_settings_btn_opens_menu(device_page):
    """Settings button responds to tap on touch devices."""
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(500)
    page.locator("#settings-btn").tap()
    assert page.locator("#settings-btn.menu-open").count() == 1


def test_touch_settings_btn_toggle_closes_menu(device_page):
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(500)
    btn = page.locator("#settings-btn")
    btn.tap()
    assert page.locator("#settings-btn.menu-open").count() == 1
    btn.tap()
    assert page.locator("#settings-btn.menu-open").count() == 0


def test_touch_settings_on_rpi_touchscreen(device_page):
    """Settings reachable via tap on the compact 800 × 480 RPi screen."""
    page = device_page(viewport={"width": 800, "height": 480}, has_touch=True)
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(500)
    page.locator("#settings-btn").tap()
    assert page.locator("#settings-btn.menu-open").count() == 1


def test_touch_settings_on_fire_hd8(device_page):
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(500)
    page.locator("#settings-btn").tap()
    assert page.locator("#settings-btn.menu-open").count() == 1


def test_touch_canvas_tap_no_js_errors(device_page):
    """Tapping the canvas on a touch device should not produce JS errors."""
    errors = []
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(500)
    box = _box(page)
    cx = box["x"] + box["width"] / 2
    cy = box["y"] + box["height"] / 2
    page.touchscreen.tap(cx, cy)
    page.wait_for_timeout(500)
    assert errors == [], f"JS errors after canvas tap: {errors}"


def test_touch_multiple_rapid_taps_no_js_errors(device_page):
    """Rapid tapping should not cause errors or lock up the UI."""
    errors = []
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(500)
    btn = page.locator("#settings-btn")
    for _ in range(6):
        btn.tap()
        page.wait_for_timeout(80)
    assert errors == [], f"JS errors after rapid taps: {errors}"


def test_keyboard_esc_no_errors_on_touch_device(device_page):
    """Pressing Escape on a touch-enabled device should not produce JS errors."""
    errors = []
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(300)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    assert errors == [], f"JS errors after Escape on touch device: {errors}"


# ══════════════════════════════════════════════════════════════════════════════
# Display preferences — prefers-reduced-motion
# ══════════════════════════════════════════════════════════════════════════════

def test_reduced_motion_splash_still_completes(device_page):
    """Splash should complete and hand off even with reduce-motion preference."""
    page = device_page(
        viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
    page.goto(BASE)
    page.wait_for_function(
        "() => !document.getElementById('splash-canvas')", timeout=8000)


def test_reduced_motion_game_activates(device_page):
    page = device_page(
        viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(300)
    has_fn = page.evaluate("() => typeof window.enterPiholeMode === 'function'")
    assert has_fn


def test_reduced_motion_no_js_errors(device_page):
    errors = []
    page = device_page(
        viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors with reduced-motion: {errors}"


def test_reduced_motion_rpi_touchscreen(device_page):
    """Reduced motion on the small RPi touchscreen (accessibility on Pi kiosks)."""
    errors = []
    page = device_page(
        viewport={"width": 800, "height": 480},
        has_touch=True,
        reduced_motion="reduce",
    )
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    assert errors == [], f"JS errors reduced-motion + RPi screen: {errors}"


def test_reduced_motion_fire_tablet(device_page):
    """Reduced motion on a Fire tablet (common accessibility setting)."""
    errors = []
    page = device_page(
        viewport={"width": 1280, "height": 800},
        has_touch=True,
        reduced_motion="reduce",
    )
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(300)
    page.locator("#settings-btn").tap()
    assert page.locator("#settings-btn.menu-open").count() == 1
    assert errors == [], f"JS errors reduced-motion + touch: {errors}"


# ══════════════════════════════════════════════════════════════════════════════
# Display preferences — prefers-color-scheme
# ══════════════════════════════════════════════════════════════════════════════

def test_dark_mode_no_js_errors(device_page):
    errors = []
    page = device_page(viewport={"width": 1280, "height": 800}, color_scheme="dark")
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors in dark mode: {errors}"


def test_dark_mode_canvas_fills_viewport(device_page):
    page = device_page(viewport={"width": 1280, "height": 800}, color_scheme="dark")
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(1280, abs=2)
    assert box["height"] == pytest.approx(800, abs=2)


def test_dark_mode_game_activates(device_page):
    page = device_page(viewport={"width": 1280, "height": 800}, color_scheme="dark")
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(300)
    box = _box(page)
    assert box and box["width"] > 0


def test_light_mode_no_js_errors(device_page):
    errors = []
    page = device_page(viewport={"width": 1280, "height": 800}, color_scheme="light")
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors in light mode: {errors}"


def test_dark_mode_touch_tablet_settings_accessible(device_page):
    """Dark mode + touch: settings button still responds."""
    errors = []
    page = device_page(
        viewport={"width": 1280, "height": 800},
        has_touch=True,
        color_scheme="dark",
    )
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(300)
    page.locator("#settings-btn").tap()
    assert page.locator("#settings-btn.menu-open").count() == 1
    assert errors == [], f"JS errors dark mode + touch: {errors}"


def test_dark_mode_hidpi_no_js_errors(device_page):
    """Dark mode + DPR=2 (Retina Mac / NUC with HiDPI panel)."""
    errors = []
    page = device_page(
        viewport={"width": 1280, "height": 800},
        color_scheme="dark",
        device_scale_factor=2,
    )
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert errors == [], f"JS errors dark mode + HiDPI: {errors}"


# ══════════════════════════════════════════════════════════════════════════════
# Orientation changes
# ══════════════════════════════════════════════════════════════════════════════

def test_portrait_to_landscape_canvas_fills_both(device_page):
    """Tablet rotated from portrait to landscape: canvas fills both orientations."""
    page = device_page(viewport={"width": 768, "height": 1024}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    box = _box(page)
    assert box["width"] == pytest.approx(768, abs=2)
    assert box["height"] == pytest.approx(1024, abs=2)
    # Rotate
    page.set_viewport_size({"width": 1024, "height": 768})
    page.wait_for_timeout(400)
    box = _box(page)
    assert box["width"] == pytest.approx(1024, abs=2)
    assert box["height"] == pytest.approx(768, abs=2)


def test_landscape_to_portrait_canvas_fills_both(device_page):
    page = device_page(viewport={"width": 1024, "height": 768}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    page.set_viewport_size({"width": 768, "height": 1024})
    page.wait_for_timeout(400)
    box = _box(page)
    assert box["width"] == pytest.approx(768, abs=2)
    assert box["height"] == pytest.approx(1024, abs=2)


def test_fire_hd8_orientation_change_no_js_errors(device_page):
    """Fire HD 8 orientation change should not produce JS errors."""
    errors = []
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(500)
    page.set_viewport_size({"width": 800, "height": 1280})
    page.wait_for_timeout(300)
    page.set_viewport_size({"width": 1280, "height": 800})
    page.wait_for_timeout(300)
    assert errors == [], f"JS errors on Fire HD 8 orientation change: {errors}"


def test_multiple_orientation_cycles_no_js_errors(device_page):
    """Five portrait/landscape cycles in quick succession."""
    errors = []
    page = device_page(viewport={"width": 768, "height": 1024}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    page.wait_for_timeout(500)
    sizes = [(1024, 768), (768, 1024)] * 5
    for w, h in sizes:
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(120)
    assert errors == [], f"JS errors after 10 orientation changes: {errors}"


def test_orientation_change_canvas_correct_after_final_state(device_page):
    """Canvas dimensions match the final orientation after several rotations."""
    page = device_page(viewport={"width": 768, "height": 1024}, has_touch=True)
    page.goto(BASE)
    page.wait_for_timeout(500)
    for w, h in [(1024, 768), (768, 1024), (1024, 768)]:
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(200)
    box = _box(page)
    assert box["width"] == pytest.approx(1024, abs=2)
    assert box["height"] == pytest.approx(768, abs=2)


# ══════════════════════════════════════════════════════════════════════════════
# Network resilience
# ══════════════════════════════════════════════════════════════════════════════

def test_stats_500_game_does_not_crash(page: Page):
    """Stats endpoint returning 500 should not crash or freeze the game."""
    page.route("**/api/pihole/stats",
               lambda r: r.fulfill(status=500, body="Internal Server Error"))
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(2000)
    assert errors == [], f"JS errors after stats 500: {errors}"
    box = _box(page)
    assert box and box["width"] > 0


def test_stats_recovers_after_transient_500(page: Page):
    """Stats keeps polling after a single 500 error (1-second interval)."""
    call_count = []

    def handle_stats(route: Route):
        call_count.append(1)
        if len(call_count) == 1:
            route.fulfill(status=500, body="error")
        else:
            route.fulfill(
                status=200, content_type="application/json", body=_STATS_BODY)

    page.route("**/api/pihole/stats", handle_stats)
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(5000)  # stats poll every 1 s; need at least 2 calls
    assert len(call_count) >= 2, (
        f"Stats not retried after 500 — only {len(call_count)} call(s)")


def test_stats_polled_continuously(page: Page):
    """Stats endpoint is called multiple times during a session (live HUD)."""
    call_count = []

    def handle_stats(route: Route):
        call_count.append(1)
        route.fulfill(
            status=200, content_type="application/json", body=_STATS_BODY)

    page.route("**/api/pihole/stats", handle_stats)
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(6000)
    assert len(call_count) >= 4, (
        f"Expected ≥4 stats polls in 6 s, got {len(call_count)}")


def test_all_pihole_endpoints_down_game_still_runs(device_page):
    """All Pi-hole API endpoints returning 500 — page loads, game is active."""
    page = device_page(viewport={"width": 1280, "height": 800})
    # Override every pihole route to 500 (registered after _apply_pihole_mocks,
    # so this wildcard wins per Playwright last-registration-wins semantics)
    page.route("**/api/pihole/**",
               lambda r: r.fulfill(status=500, body="error"))
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(1000)
    assert errors == [], f"JS errors with all endpoints down: {errors}"
    box = _box(page)
    assert box and box["width"] > 0


def test_all_pihole_endpoints_404_game_still_runs(device_page):
    """All Pi-hole endpoints returning 404."""
    page = device_page(viewport={"width": 1280, "height": 800})
    page.route("**/api/pihole/**",
               lambda r: r.fulfill(status=404, body="not found"))
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(1000)
    assert errors == [], f"JS errors with all endpoints 404: {errors}"


def test_stars_json_empty_no_js_errors(device_page):
    """
    stars-lite.json returning an empty stars/colors payload.
    Starfield runs but shows no stars; the game should be unaffected.
    """
    page = device_page(viewport={"width": 1280, "height": 800})
    page.route("**/stars-lite.json", lambda r: r.fulfill(
        status=200,
        content_type="application/json",
        body=json.dumps({"stars": [], "colors": {}}),
    ))
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(500)
    assert errors == [], f"JS errors with empty stars payload: {errors}"


def test_stars_json_404_no_js_errors(device_page):
    """stars-lite.json returning 404 — starfield skips gracefully, game runs."""
    page = device_page(viewport={"width": 1280, "height": 800})
    page.route("**/stars-lite.json",
               lambda r: r.fulfill(status=404, body="not found"))
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(500)
    assert errors == [], f"Unhandled rejection on stars 404: {errors}"
    box = _box(page)
    assert box and box["width"] > 0


def test_stars_json_malformed_no_js_errors(device_page):
    """stars-lite.json returning invalid JSON — starfield skips, game runs."""
    page = device_page(viewport={"width": 1280, "height": 800})
    page.route("**/stars-lite.json", lambda r: r.fulfill(
        status=200, content_type="application/json", body="}{not json"))
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(500)
    assert errors == [], f"Unhandled rejection on malformed stars JSON: {errors}"
    box = _box(page)
    assert box and box["width"] > 0


# ══════════════════════════════════════════════════════════════════════════════
# Visibility / Page Lifecycle API
# ══════════════════════════════════════════════════════════════════════════════

def test_visibility_hidden_then_shown_canvas_still_active(page: Page):
    """Canvas stays active after a simulated tab hide + re-show."""
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(500)

    # Simulate tab going into background
    page.evaluate("""() => {
        Object.defineProperty(document, 'hidden',
            {get: () => true, configurable: true});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_timeout(300)

    # Simulate tab coming back to foreground
    page.evaluate("""() => {
        Object.defineProperty(document, 'hidden',
            {get: () => false, configurable: true});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_timeout(500)

    box = _box(page)
    assert box and box["width"] > 0


def test_visibility_change_no_js_errors(page: Page):
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(300)

    for hidden in [True, False, True, False]:
        page.evaluate(f"""() => {{
            Object.defineProperty(document, 'hidden',
                {{get: () => {str(hidden).lower()}, configurable: true}});
            document.dispatchEvent(new Event('visibilitychange'));
        }}""")
        page.wait_for_timeout(200)

    assert errors == [], f"JS errors during visibility cycling: {errors}"


def test_visibility_change_on_fire_tablet(device_page):
    """Visibility cycling on a Fire tablet (common standby/wake scenario)."""
    errors = []
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE)
    _wait_game(page)
    page.wait_for_timeout(300)

    page.evaluate("""() => {
        Object.defineProperty(document, 'hidden',
            {get: () => true, configurable: true});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_timeout(400)
    page.evaluate("""() => {
        Object.defineProperty(document, 'hidden',
            {get: () => false, configurable: true});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_timeout(400)
    assert errors == [], f"JS errors on Fire tablet visibility change: {errors}"
    box = _box(page)
    assert box and box["width"] > 0


# ══════════════════════════════════════════════════════════════════════════════
# Rapid resize / stress
# ══════════════════════════════════════════════════════════════════════════════

def test_rapid_resize_across_breakpoints_no_js_errors(page: Page):
    """
    Resize through all three HUD breakpoints (<480, <660, ≥660) several times
    — no JS errors.
    """
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(BASE)
    page.wait_for_timeout(500)

    sizes = [
        (400, 700),   # sub-480 (HUD=84)
        (600, 700),   # 480–659 (HUD=94)
        (1024, 768),  # ≥660 (HUD=108)
        (360, 780),   # sub-480 again
        (1920, 1080), # large
        (660, 480),   # right at 660 boundary
        (1280, 800),  # back to default
    ]
    for w, h in sizes:
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(80)

    assert errors == [], f"JS errors during cross-breakpoint resizes: {errors}"


def test_rapid_resize_canvas_tracks_final_size(page: Page):
    """After a barrage of resizes the canvas should reflect the final dimensions."""
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(BASE)
    page.wait_for_timeout(500)

    for w, h in [(800, 600), (1024, 768), (1920, 1080), (375, 667), (600, 400)]:
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(80)

    final_w, final_h = 1440, 900
    page.set_viewport_size({"width": final_w, "height": final_h})
    page.wait_for_timeout(400)

    box = _box(page)
    assert box["width"] == pytest.approx(final_w, abs=2)
    assert box["height"] == pytest.approx(final_h, abs=2)


def test_extreme_small_then_large_resize_no_js_errors(page: Page):
    """Resize from very small (300×200) to very large (3840×2160) and back."""
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(BASE)
    page.wait_for_timeout(500)

    page.set_viewport_size({"width": 300, "height": 200})
    page.wait_for_timeout(200)
    page.set_viewport_size({"width": 3840, "height": 2160})
    page.wait_for_timeout(200)
    page.set_viewport_size({"width": 1280, "height": 800})
    page.wait_for_timeout(200)

    assert errors == [], f"JS errors on extreme resize range: {errors}"


# ══════════════════════════════════════════════════════════════════════════════
# Font / asset loading on device contexts
# ══════════════════════════════════════════════════════════════════════════════

def test_fonts_load_on_fire_hd8(device_page):
    font_failures = []
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.on("response", lambda r: font_failures.append(r.url)
            if r.url.endswith(".woff2") and r.status != 200 else None)
    page.goto(BASE)
    page.wait_for_timeout(1000)
    assert font_failures == [], f"Font load failures on Fire HD 8: {font_failures}"


def test_fonts_load_on_hidpi(device_page):
    """Fonts must load at DPR=2 (no HiDPI-specific font path branching expected)."""
    font_failures = []
    page = device_page(viewport={"width": 1280, "height": 800}, device_scale_factor=2)
    page.on("response", lambda r: font_failures.append(r.url)
            if r.url.endswith(".woff2") and r.status != 200 else None)
    page.goto(BASE)
    page.wait_for_timeout(1000)
    assert font_failures == [], f"Font load failures at DPR=2: {font_failures}"


def test_no_404s_on_rpi_touchscreen(device_page):
    """No static asset 404s on the RPi 800 × 480 touchscreen viewport."""
    failures = []
    page = device_page(viewport={"width": 800, "height": 480}, has_touch=True)
    page.on("response", lambda r: failures.append(f"{r.status} {r.url}")
            if r.status == 404 else None)
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert failures == [], f"404s on RPi touchscreen: {failures}"


def test_no_404s_on_fire_tablet(device_page):
    failures = []
    page = device_page(viewport={"width": 1280, "height": 800}, has_touch=True)
    page.on("response", lambda r: failures.append(f"{r.status} {r.url}")
            if r.status == 404 else None)
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert failures == [], f"404s on Fire HD 8: {failures}"


def test_no_404s_on_4k_display(device_page):
    failures = []
    page = device_page(viewport={"width": 3840, "height": 2160})
    page.on("response", lambda r: failures.append(f"{r.status} {r.url}")
            if r.status == 404 else None)
    page.goto(BASE)
    page.wait_for_timeout(1500)
    assert failures == [], f"404s at 4K: {failures}"
