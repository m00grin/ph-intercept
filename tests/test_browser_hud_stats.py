"""HUD STATS panel: columns must never overlap, at any width.

Between ~960 and 1125px the four STATS values used to run into each other (and
two columns could collide around 600-700px), because the column limits were
sized from the small label font instead of the 16px values. Columns are now
fitted to the strings on screen, so the expected counts below are for these
mocked values. This records every
fillText the HUD makes, pairs each STATS value with its label by cell centre,
and checks the drawn value extents never overlap. Stats are mocked with
7-glyph values ("235.13K") -- the widest the formatter produces.

Requires the dev server running on http://localhost:8005.
"""

import json

import pytest
from playwright.sync_api import Page

BASE = "http://localhost:8005"
LABELS = ["total", "blocked", "allowed", "intercept"]

# Records each STATS value/label draw: text, centre x, measured width.
INIT = """
window.__draws = [];
const _ft = CanvasRenderingContext2D.prototype.fillText;
CanvasRenderingContext2D.prototype.fillText = function (text, x, y, ...rest) {
  try {
    window.__draws.push({ text: String(text), x, y, w: this.measureText(text).width,
                          align: this.textAlign, font: this.font });
    if (window.__draws.length > 4000) window.__draws.splice(0, 2000);
  } catch (e) {}
  return _ft.call(this, text, x, y, ...rest);
};
"""


@pytest.fixture(autouse=True)
def mock_api(page: Page):
    stats = {"percent": 33.0, "queries": 235130, "blocked": 77570,
             "gravity": 2960267, "blocking": True, "block_timer": None}
    page.route("**/api/pihole/stats", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(stats)))
    page.route("**/api/pihole/events", lambda r: r.fulfill(
        status=200, headers={"Content-Type": "text/event-stream"}, body=": ok\n\n"))
    page.add_init_script(INIT)


def _stats_cells(page: Page):
    """Return [(label, left, right)] for one rendered frame's STATS values."""
    page.evaluate("document.fonts.ready")
    # Past the intro splash, with stats fetched: the HUD has drawn a STATS label.
    # (Polled from Python: wait_for_function evals a string, which the app's CSP refuses.)
    for _ in range(100):
        if page.evaluate("window.__draws.some(d => d.text === 'blocked')"):
            break
        page.wait_for_timeout(200)
    else:
        pytest.fail("HUD never drew the STATS panel")
    page.wait_for_timeout(500)                  # let the layout settle
    page.evaluate("window.__draws.length = 0")
    page.wait_for_timeout(300)                  # a few fresh frames
    draws = page.evaluate("window.__draws")
    cells = {}
    for i, d in enumerate(draws):
        if d["text"] in LABELS and d["align"] == "center" and i > 0:
            v = draws[i - 1]                    # the value is drawn right before its label
            if v["align"] == "center" and abs(v["x"] - d["x"]) < 0.5:
                cells[d["text"]] = (v["x"] - v["w"] / 2, v["x"] + v["w"] / 2, v["text"])
    return [(k, *cells[k]) for k in LABELS if k in cells]


@pytest.mark.parametrize("width,expected_cols", [
    (600, 1), (800, 2), (960, 2), (1100, 2), (1140, 4), (1280, 4), (1920, 4),
])
def test_stats_columns_never_overlap(page: Page, width, expected_cols):
    page.set_viewport_size({"width": width, "height": max(500, int(width * 0.62))})
    page.goto(BASE)
    cells = _stats_cells(page)
    assert len(cells) == expected_cols, f"{width}px: got {[c[0] for c in cells]}"
    for (a, _, a_right, a_val), (b, b_left, _, b_val) in zip(cells, cells[1:]):
        assert a_right <= b_left, f"{width}px: {a} '{a_val}' overlaps {b} '{b_val}'"


def test_values_are_the_widest_case(page: Page):
    # Guards the fixture: if the mock stopped producing 7-glyph values, the
    # overlap test above would pass without exercising the worst case.
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(BASE)
    vals = {c[0]: c[3] for c in _stats_cells(page)}
    assert vals["total"] == "235.13K" and vals["allowed"] == "157.56K"
