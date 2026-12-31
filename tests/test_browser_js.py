"""
Sprite cache tests run in a real Playwright browser.

getCachedSprite uses OffscreenCanvas, which Node.js doesn't provide, so these
tests run via Playwright against the dev server instead of via Node subprocess.

Requires the dev server running on http://localhost:8005.
"""

import json

import pytest
from playwright.sync_api import Page, Route

BASE = "http://localhost:8005"


@pytest.fixture(autouse=True)
def _mock_api(page: Page):
    page.route(
        "**/api/pihole/stats",
        lambda r: r.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "percent": 0, "queries": 0, "blocked": 0,
                "gravity": 0, "blocking": True, "block_timer": None,
            }),
        ),
    )
    page.route(
        "**/api/pihole/events",
        lambda r: r.fulfill(
            status=200,
            headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"},
            body=": ok\n\n",
        ),
    )


def _load_game(page: Page) -> None:
    page.goto(BASE)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=6000)
    page.wait_for_function("() => typeof window.clearSpriteCache === 'function'", timeout=3000)
    page.wait_for_function("() => typeof window.getCachedSprite === 'function'", timeout=3000)


def test_sprite_cache(page: Page):
    """Sprite cache: population, hit, dimensions, different keys, clear, rebuild."""
    _load_game(page)

    failures = page.evaluate("""() => {
        const BMP2x2 = [[1, 0], [0, 1]];
        const BMP3x2 = [[1, 1, 0], [0, 1, 1]];
        const COLOR  = "rgba(255,50,50,1)";
        const GLOW   = "rgba(255,50,50,0.3)";
        const PX  = 3;
        const PAD = 10;
        const fails = [];

        function assert(label, cond) { if (!cond) fails.push(label); }

        // API exists
        assert("clearSpriteCache is a function", typeof clearSpriteCache === "function");
        assert("getCachedSprite is a function",  typeof getCachedSprite  === "function");

        // Basic population
        const sp1 = getCachedSprite(BMP2x2, COLOR, GLOW, PX);
        assert("returns object",       sp1 != null && typeof sp1 === "object");
        assert("has bitmap",           sp1.bitmap != null);
        assert("has positive width",   sp1.w > 0);
        assert("has positive height",  sp1.h > 0);

        // Cache hit — same reference
        const sp2 = getCachedSprite(BMP2x2, COLOR, GLOW, PX);
        assert("same args → cache hit (identical reference)", sp1 === sp2);

        // Dimensions: cols*px + 2*pad, rows*px + 2*pad
        assert("width  = cols*px + 2*pad", sp1.w === BMP2x2[0].length * PX + 2 * PAD);
        assert("height = rows*px + 2*pad", sp1.h === BMP2x2.length    * PX + 2 * PAD);

        // Different keys → different entries
        const spColor = getCachedSprite(BMP2x2, "blue", "rgba(0,0,255,0.3)", PX);
        const spPx    = getCachedSprite(BMP2x2, COLOR,  GLOW,                PX + 1);
        const spBmp   = getCachedSprite(BMP3x2, COLOR,  GLOW,                PX);
        assert("different color → different entry", spColor !== sp1);
        assert("different px    → different entry", spPx    !== sp1);
        assert("different bmp   → different entry", spBmp   !== sp1);

        // Different-bmp entry has correct dimensions
        assert("different-bmp width",  spBmp.w === BMP3x2[0].length * PX + 2 * PAD);
        assert("different-bmp height", spBmp.h === BMP3x2.length    * PX + 2 * PAD);

        // clearSpriteCache: non-throwing on populated cache
        let threw = false;
        try { clearSpriteCache(); } catch (e) { threw = true; }
        assert("clearSpriteCache does not throw (populated)", !threw);

        // Post-clear: cache miss → rebuilt as new object
        const sp3 = getCachedSprite(BMP2x2, COLOR, GLOW, PX);
        assert("post-clear: new object (cache miss)", sp3 !== sp1);
        assert("post-clear: bitmap present",          sp3.bitmap != null);
        assert("post-clear: width unchanged",         sp3.w === sp1.w);
        assert("post-clear: height unchanged",        sp3.h === sp1.h);

        // Post-clear: second call is cache hit again
        const sp4 = getCachedSprite(BMP2x2, COLOR, GLOW, PX);
        assert("post-clear: second call → cache hit again", sp4 === sp3);

        // clearSpriteCache clears all bitmap variants
        clearSpriteCache();
        const sp5 = getCachedSprite(BMP3x2, COLOR, GLOW, PX);
        assert("clear wipes all bmp keys (BMP3x2 rebuilt)", sp5 !== spBmp);

        // Safe on empty cache (idempotent)
        clearSpriteCache();
        threw = false;
        try { clearSpriteCache(); } catch (e) { threw = true; }
        assert("clearSpriteCache safe on empty cache", !threw);

        // Rebuild after double-clear still works
        const sp6 = getCachedSprite(BMP2x2, COLOR, GLOW, PX);
        assert("rebuild after double-clear works", sp6 != null && sp6.w > 0);

        return fails;
    }""")

    assert failures == [], f"sprite cache failures: {failures}"


def test_sprite_idle_clear_and_rebuild(page: Page):
    """After clearSpriteCache (the GPU-reclaim recovery path), entries rebuild correctly."""
    _load_game(page)

    failures = page.evaluate("""() => {
        const BMP = [[1, 0, 1], [0, 1, 0], [1, 0, 1]];
        const COLOR = "rgba(0,200,100,1)";
        const GLOW  = "rgba(0,200,100,0.3)";
        const PX  = 4;
        const PAD = 10;
        const fails = [];

        function assert(label, cond) { if (!cond) fails.push(label); }

        const sp1 = getCachedSprite(BMP, COLOR, GLOW, PX);
        assert("initial entry correct width",  sp1.w === BMP[0].length * PX + 2 * PAD);
        assert("initial entry correct height", sp1.h === BMP.length    * PX + 2 * PAD);

        // Simulate what happens on window focus / visibilitychange (GPU reclaim scenario)
        clearSpriteCache();
        const sp2 = getCachedSprite(BMP, COLOR, GLOW, PX);
        assert("rebuilt after clear: new object",      sp2 !== sp1);
        assert("rebuilt after clear: bitmap present",  sp2.bitmap != null);
        assert("rebuilt after clear: correct width",   sp2.w === sp1.w);
        assert("rebuilt after clear: correct height",  sp2.h === sp1.h);

        // Multiple entries all rebuilt after a single clear
        const spA = getCachedSprite([[1,1],[1,1]], "red", "rgba(255,0,0,0.3)", PX);
        clearSpriteCache();
        const sp3 = getCachedSprite(BMP, COLOR, GLOW, PX);
        const spB = getCachedSprite([[1,1],[1,1]], "red", "rgba(255,0,0,0.3)", PX);
        assert("multi-clear: BMP entry rebuilt", sp3 !== sp2);
        assert("multi-clear: 2x2 entry rebuilt", spB !== spA);

        // Repeated clear cycles are stable (idle interval scenario)
        for (let i = 0; i < 5; i++) {
            clearSpriteCache();
            const sp = getCachedSprite(BMP, COLOR, GLOW, PX);
            assert("cycle " + (i + 1) + ": rebuild succeeds", sp != null && sp.w > 0);
            assert("cycle " + (i + 1) + ": bitmap present",   sp.bitmap != null);
        }

        return fails;
    }""")

    assert failures == [], f"sprite idle/rebuild failures: {failures}"
