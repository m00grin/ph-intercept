"""1.5.5: the game must start when browser storage is blocked or broken.

Requires the dev server running on http://localhost:8005.
"""

import json

import pytest
from playwright.sync_api import Page

BASE = "http://localhost:8005"

THROW_ON_ACCESS = """
for (const name of ['localStorage', 'sessionStorage']) {
  Object.defineProperty(window, name, {
    configurable: true,
    get() { throw new DOMException("The operation is insecure.", "SecurityError"); },
  });
}
"""

THROW_ON_WRITE = """
const _orig = Storage.prototype.setItem;
Storage.prototype.setItem = function () { throw new DOMException("quota", "QuotaExceededError"); };
"""

CORRUPT_TIMER = """
try { sessionStorage.setItem('ph_block_timer', '{not json'); } catch (e) {}
try { localStorage.setItem('ph_ship', 'no-such-ship'); localStorage.setItem('ph_display', '{bad'); } catch (e) {}
"""


def _mock(page: Page, seen: list):
    def stats(route):
        seen.append("stats")
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "percent": 0, "queries": 0, "blocked": 0, "gravity": 0, "blocking": True, "block_timer": None,
        }))
    page.route("**/api/pihole/stats", stats)
    page.route("**/api/pihole/events", lambda r: r.fulfill(
        status=200, headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}, body=": ok\n\n"))
    page.route("**/api/2p/status", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps({"mode": "off", "local_configured": False})))


@pytest.mark.parametrize("script", [THROW_ON_ACCESS, THROW_ON_WRITE, CORRUPT_TIMER], ids=["throw-on-access", "throw-on-write", "corrupt-values"])
def test_game_starts_with_broken_storage(page: Page, script):
    errors, seen = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script(script)
    _mock(page, seen)
    page.goto(BASE)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=8000)
    page.wait_for_timeout(2500)
    assert errors == []
    assert "stats" in seen
    box = page.locator("#pihole-canvas").bounding_box()
    assert box and box["width"] > 0 and box["height"] > 0
    assert page.evaluate("() => typeof window.enterPiholeMode === 'function'")
