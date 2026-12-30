"""
The backgrounds draw only when their picture changes (1.7.2), so a canvas the browser hands back
blank (GPU reset, sleep: 'contextrestored') must be redrawn without waiting for a resize. Before
1.7.2 every mode redrew each frame and healed by itself.

Run with:
  python3 -m pytest tests/test_browser_bg_recovery.py -v --timeout=30
"""

import json

import pytest
from playwright.sync_api import Page, Route

BASE = "http://localhost:8005"

PAINTED = """() => {
  const c = document.getElementById('starfield');
  const x = c.getContext('2d');
  // the whole canvas: any painted pixel counts (nebula and starfield are mostly dark)
  const d = x.getImageData(0, 0, c.width, c.height).data;
  let max = 0;
  for (let i = 3; i < d.length; i += 4 * 97) if (d[i] > max) max = d[i];
  return max;
}"""

BLANK_IT = """() => {
  const c = document.getElementById('starfield');
  const x = c.getContext('2d');
  x.save(); x.setTransform(1, 0, 0, 1, 0, 0); x.clearRect(0, 0, c.width, c.height); x.restore();
}"""


@pytest.fixture(autouse=True)
def mock_pihole_api(page: Page):
    def stats(route: Route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "percent": 18.5, "queries": 2000, "blocked": 370, "gravity": 120000,
            "blocking": True, "block_timer": None}))

    def events(route: Route):
        route.fulfill(status=200, headers={"Content-Type": "text/event-stream"}, body=": ok\n\n")
    page.route("**/api/pihole/stats", stats)
    page.route("**/api/pihole/events", events)


def _open(page: Page, mode: str) -> None:
    page.add_init_script("localStorage.setItem('ph_bg', JSON.stringify({mode: %s}))" % json.dumps(mode))
    page.goto(BASE)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=8000)
    page.wait_for_function("() => window._bgShown === %s" % json.dumps(mode), timeout=8000)
    page.wait_for_timeout(300)


@pytest.mark.parametrize("mode", ["nebula", "dark", "starfield", "outrun"])
def test_a_restored_canvas_is_redrawn(page: Page, mode):
    _open(page, mode)
    assert page.evaluate(PAINTED) == 255
    # blank, check, and announce the restore in one go: starfield and outrun redraw every frame
    assert page.evaluate(f"""() => {{ ({BLANK_IT})(); const a = ({PAINTED})();
        document.getElementById('starfield').dispatchEvent(new Event('contextrestored')); return a; }}""") == 0
    page.wait_for_function(f"() => ({PAINTED})() === 255", timeout=3000)


@pytest.mark.parametrize("mode", ["nebula", "dark"])
def test_a_still_background_is_not_redrawn_every_frame(page: Page, mode):
    """The other side of the same change: without a reason to repaint, a still mode leaves the
    canvas alone (this is the work 1.7.2 saves, and why the restore hook is needed)."""
    _open(page, mode)
    page.evaluate(BLANK_IT)
    page.wait_for_timeout(500)
    assert page.evaluate(PAINTED) == 0
