"""Ship scans in a real browser: clicking or tapping a ship opens the scan panel,
it closes three ways, touch reaches further than a mouse, READ_ONLY turns it off,
player 2's ships ask player 2's ad-blocker, and hostile scan replies render as text.

Clicks are dispatched in the same evaluate() that reads the ship's position, so a
moving ship can't drift between the two. Waits are on page state, never sleeps.

Requires the dev server running on http://localhost:8005.
"""
import json

import pytest
from playwright.sync_api import Page, Route

from tests.test_browser_output_safety import PAYLOADS, _clean

BASE = "http://localhost:8005"

FRIENDLIES = [{"domain": f"ship{i}.example", "status": "allowed", "source": "upstream", "client": "pc"}
              for i in range(6)]


def _events(batch):
    frame = f"data: {json.dumps(batch)}\n\n"
    return lambda route: route.fulfill(status=200, headers={"Content-Type": "text/event-stream",
                                                            "Cache-Control": "no-cache"}, body=": ok\n\n" + frame)


def _json(body, status=200):
    return lambda route: route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


GOOD_SCAN = {
    "queries": {"total": 42, "more": False, "since": 1e9, "sampled": 42, "blocked": 0, "cache": 30, "upstream": 12,
                "last": 1e9, "upstreams": [["1.1.1.1#53", 12]], "reply_ms": 4.2, "cnames": [],
                "clients": [["pc", 42]], "client_count": 1},
    "matches": [{"allow": True, "mine": True, "label": "Your allowlist", "url": "", "pattern": "", "comment": "",
                 "note": "", "cname": ""}],
}

HOSTILE_SCAN = {
    "queries": {"total": PAYLOADS[1], "more": PAYLOADS[0], "since": PAYLOADS[2], "sampled": 3, "blocked": 1,
                "cache": 1, "upstream": 1, "last": PAYLOADS[3], "upstreams": [[PAYLOADS[0], 1]],
                "reply_ms": PAYLOADS[4], "cnames": [[PAYLOADS[2], 1]], "clients": [[p, 1] for p in PAYLOADS[:4]],
                "client_count": 4},
    "matches": [{"allow": i % 2 == 0, "mine": True, "label": p, "url": PAYLOADS[3] if i == 0 else "https://x.test/" + p,
                 "pattern": PAYLOADS[1], "comment": PAYLOADS[0], "note": PAYLOADS[2], "cname": PAYLOADS[4]}
                for i, p in enumerate(PAYLOADS[:6])],
}


@pytest.fixture
def scanning(page: Page):
    seen = {"dialogs": [], "errors": [], "scans": []}
    page.on("dialog", lambda d: (seen["dialogs"].append(d.message), d.dismiss()))
    page.on("pageerror", lambda e: seen["errors"].append(str(e)))
    page.add_init_script("window.__PH_TEST = true; window.TWO_PLAYER_ENABLED = true;")
    reply = {"body": GOOD_SCAN}

    def scan(route: Route):
        seen["scans"].append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(reply["body"]))
    for api in ("pihole", "pihole2"):
        page.route(f"**/api/{api}/stats", _json({"percent": 10, "queries": 100, "blocked": 10, "gravity": 1000,
                                                 "blocking": True, "block_timer": None}))
        page.route(f"**/api/{api}/events", _events(FRIENDLIES))
        page.route(f"**/api/{api}/scan*", scan)
    seen["reply"] = reply
    return seen


def _start(page: Page, two_player=False):
    if two_player:
        page.route("**/api/2p/status", _json({"mode": "local", "local_configured": True}))
    page.goto(BASE)
    page.wait_for_function("() => window.__phTest && window.enterPiholeMode && window.Scan")
    page.evaluate("() => window.enterPiholeMode()")
    side = 2 if two_player else 1
    page.wait_for_function(f"() => window.__phTest.ships({side}).length >= 1", timeout=10000)


PICK = """([side, offset]) => {
    // A ship well inside the screen whose click point is far from every other ship,
    // so the nearest-ship pick can only mean this one.
    // One read per side: ships() returns new objects each call, so identity only holds within one list.
    const mine = window.__phTest.ships(side), other = window.__phTest.ships(side === 1 ? 2 : 1);
    const all = mine.concat(other);
    const H = window.innerHeight, W = window.innerWidth;
    return mine.find(s => {
        const x = s.x + offset, y = s.y;
        if (x < 40 || x > W - 40 || y < 60 || y > H * 0.6) return false;
        return all.every(o => o === s || Math.hypot(o.x - x, o.y - y) > 90);
    }) || null;
}"""


def _click_ship(page: Page, side=1, offset=0, pointer="mouse"):
    """Click (or tap) `offset` px right of a live ship, in one synchronous step."""
    return page.wait_for_function(f"""([side, offset, pointer]) => {{
        const s = ({PICK})([side, offset]);
        if (!s) return false;
        const c = document.getElementById('pihole-canvas'), r = c.getBoundingClientRect();
        const x = r.left + s.x + offset, y = r.top + s.y;
        window.dispatchEvent(new PointerEvent('pointerdown', {{ pointerType: pointer, clientX: x, clientY: y }}));
        c.dispatchEvent(new MouseEvent('click', {{ clientX: x, clientY: y, bubbles: true }}));
        return s.domain;
    }}""", arg=[side, offset, pointer], timeout=15000).json_value()


def _open(page: Page) -> bool:
    return page.evaluate("() => window.Scan.isOpen()")


def test_clicking_a_ship_opens_its_scan_and_it_closes_three_ways(page: Page, scanning):
    _start(page)
    domain = _click_ship(page)
    page.wait_for_selector(".scan-root.open .scan-match-name")
    assert page.text_content(".scan-domain") == domain
    assert page.text_content(".scan-match-name") == "Your allowlist"
    assert any(f"domain={domain}" in u for u in scanning["scans"])

    page.keyboard.press("Escape")
    page.wait_for_function("() => !window.Scan.isOpen()")

    _click_ship(page)
    page.wait_for_selector(".scan-root.open")
    page.mouse.click(2, 2)   # the backdrop, away from the panel
    page.wait_for_function("() => !window.Scan.isOpen()")

    _click_ship(page)
    page.wait_for_selector(".scan-root.open .scan-x")
    page.click(".scan-x")
    page.wait_for_function("() => !window.Scan.isOpen()")
    _clean(page, scanning)


def test_escape_closes_a_scan_before_it_leaves_for_return_url(page: Page, scanning):
    _start(page)
    page.evaluate("() => { window.BG_CONFIG = Object.assign(window.BG_CONFIG || {}, { return_url: '/away' }); }")
    page.route("**/away", lambda r: r.fulfill(status=200, content_type="text/html", body="<p>away</p>"))
    _click_ship(page)
    page.wait_for_selector(".scan-root.open")
    url = page.url
    page.keyboard.press("Escape")
    page.wait_for_function("() => !window.Scan.isOpen()")
    page.wait_for_timeout(600)
    assert page.url == url, "the first Escape left the page instead of only closing the scan"
    page.keyboard.press("Escape")
    page.wait_for_url("**/away", timeout=5000)


def test_a_click_inside_the_panel_keeps_it_open(page: Page, scanning):
    _start(page)
    _click_ship(page)
    page.wait_for_selector(".scan-root.open .scan-match-name")
    page.click(".scan-domain")
    assert _open(page)


def test_touch_reaches_further_than_a_mouse(page: Page, scanning):
    _start(page)
    _click_ship(page, offset=42, pointer="mouse")
    assert not _open(page) and not scanning["scans"]
    _click_ship(page, offset=42, pointer="touch")
    page.wait_for_selector(".scan-root.open")


def test_read_only_turns_scans_off(page: Page, scanning):
    _start(page)
    page.evaluate("() => { window.READ_ONLY = true; }")
    _click_ship(page)
    assert not _open(page) and not scanning["scans"]


def test_player_two_ships_ask_player_two_and_say_so(page: Page, scanning):
    _start(page, two_player=True)
    _click_ship(page, side=2)
    page.wait_for_selector(".scan-root.open .scan-source")
    assert any("/api/pihole2/scan" in u for u in scanning["scans"])
    assert page.text_content(".scan-source").strip()


def test_hostile_scan_replies_render_as_text(page: Page, scanning):
    scanning["reply"]["body"] = HOSTILE_SCAN
    _start(page)
    _click_ship(page)
    page.wait_for_selector(".scan-root.open .scan-match")
    assert page.evaluate("() => document.querySelectorAll('.scan-panel a, .scan-panel img').length") == 0
    assert PAYLOADS[0] in page.text_content(".scan-panel")
    _clean(page, scanning)


def test_an_error_reply_shows_as_no_signal(page: Page, scanning):
    scanning["reply"]["body"] = {"error": PAYLOADS[0]}
    _start(page)
    _click_ship(page)
    page.wait_for_selector(".scan-root.open .scan-row.warn")
    assert page.text_content(".scan-row.warn .scan-v") == PAYLOADS[0]
    _clean(page, scanning)


@pytest.mark.parametrize("blocked,cache,upstream,shown", [
    (0, 199, 1, ["0% of last 200", "99% of last 200"]),      # one real lookup: never rounds up to all cached
    (1, 0, 199, ["1% of last 200", "0% of last 200"]),
    (0, 200, 0, ["0% of last 200", "100% of last 200"]),
    (200, 0, 0, ["100% of last 200", None]),                 # only ever blocked: nothing to say about the cache
])
def test_blocked_and_cached_shares(page: Page, scanning, blocked, cache, upstream, shown):
    q = dict(GOOD_SCAN["queries"], total=711, sampled=200, blocked=blocked, cache=cache, upstream=upstream)
    scanning["reply"]["body"] = dict(GOOD_SCAN, queries=q)
    _start(page)
    _click_ship(page)
    page.wait_for_selector(".scan-root.open .scan-match-name")
    text = page.locator(".scan-body").inner_text()
    share = lambda label: next((line for line in text.replace(label + "\t", label + "\n").split(label + "\n")[1:2]), "").split("\n")[0].strip() or None
    assert [share("BLOCKED"), share("CACHED")] == shown
    assert ("UPSTREAM" in text) == ("REPLY" in text) == bool(upstream)
    _clean(page, scanning)
