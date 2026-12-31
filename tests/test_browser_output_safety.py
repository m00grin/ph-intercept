"""Frontend output safety in a real browser: hostile domains, client names,
stats, and error messages go through the real page, and nothing may run,
break, or escape. Companion to the static sink gate in test_output_sinks.

Every payload, if it ever ran, sets window.__pwned, and a dialog or page error
fails the test too. The page waits on game state, never on sleeps.

Requires the dev server running on http://localhost:8005.
"""
import json

import pytest
from playwright.sync_api import Page, Route

BASE = "http://localhost:8005"
RUN = "window.__pwned=1"
PAYLOADS = [
    f'<img src=x onerror="{RUN}">', f"<script>{RUN}</script>", f'"><svg onload="{RUN}">',
    f"javascript:{RUN}", f"</script><script>{RUN}</script>", "‮evil.example​",
    "a" * 5000 + ".example", "line\nbreak\r\n.example", "\x00\x01\x1b[31m.example", "👾" * 200,
    "{{7*7}}${7*7}<%= 7*7 %>", "__proto__", "constructor",
]


def _events(slot: int):
    batch = [{"domain": d, "status": ("blocked", "allowed")[i % 2], "source": "upstream",
              "client": PAYLOADS[-1 - i], "timestamp": 1e9 + i} for i, d in enumerate(PAYLOADS)]
    frame = f"data: {json.dumps(batch)}\n\n"

    def handler(route: Route):
        route.fulfill(status=200, headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"},
                      body=": ok\n\n" + frame)
    return handler


def _json(body, status=200):
    return lambda route: route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


HOSTILE_STATS = {"percent": PAYLOADS[0], "queries": PAYLOADS[1], "blocked": "NaN", "no_error": -1e308,
                 "gravity": PAYLOADS[2], "blocking": True, "block_timer": PAYLOADS[3], "provider": "pihole"}


@pytest.fixture
def hostile(page: Page):
    seen = {"dialogs": [], "errors": []}
    page.on("dialog", lambda d: (seen["dialogs"].append(d.message), d.dismiss()))
    page.on("pageerror", lambda e: seen["errors"].append(str(e)))
    page.add_init_script("window.__PH_TEST = true; window.TWO_PLAYER_ENABLED = true;"
                         "try { localStorage.setItem('ph_display', JSON.stringify({domain: true, client: true})) } catch {}")
    for slot, api in ((1, "pihole"), (2, "pihole2")):
        page.route(f"**/api/{api}/stats", _json(HOSTILE_STATS))
        page.route(f"**/api/{api}/events", _events(slot))
        page.route(f"**/api/{api}/toggle", _json({"blocking": True}))
        page.route(f"**/api/{api}/gravity-update", _json({"ok": True}))
    page.route("**/api/2p/status", _json({"mode": "local", "local_configured": True}))
    page.route("**/api/2p/mode", _json({"error": PAYLOADS[0] + PAYLOADS[2]}, 400))
    return seen


def _clean(page: Page, seen: dict):
    assert page.evaluate("() => window.__pwned") is None, "a payload ran"
    assert not seen["dialogs"], seen["dialogs"]
    assert not seen["errors"], seen["errors"]
    assert page.evaluate("() => document.querySelectorAll('script:not([src])').length") <= 6
    assert page.evaluate("() => document.querySelectorAll('img[src=x], svg[onload], [onerror]').length") == 0


def test_hostile_ships_and_stats_render_safely(page: Page, hostile):
    page.goto(BASE)
    page.wait_for_function("() => window.__phTest && window.enterPiholeMode")
    page.evaluate("() => window.enterPiholeMode()")
    page.wait_for_function("() => window.__phTest.state().entities > 0 && window.__phTest.state().p2Entities > 0",
                           timeout=10000)
    page.wait_for_function("() => window.__phTest.state().entities >= 3", timeout=10000)
    # 60 drawn frames with the hostile ships on screen; bounded, so a stalled page fails instead of hanging.
    page.evaluate("() => { window.__frames = 0; const f = () => { if (++window.__frames < 60) requestAnimationFrame(f); }; f(); }")
    page.wait_for_function("() => window.__frames >= 60", timeout=5000)
    _clean(page, hostile)


def test_hostile_2p_error_is_text_not_markup(page: Page, hostile):
    page.goto(BASE)
    page.wait_for_function("() => window.PhSettings")
    page.evaluate("() => window.PhSettings.open('players')")
    page.wait_for_selector("#settings-win .set-pill:not([disabled])")
    page.click("#settings-win .set-pill")
    page.wait_for_function("() => document.querySelector('#settings-win .set-error').textContent !== ''")
    assert page.text_content("#settings-win .set-error") == PAYLOADS[0] + PAYLOADS[2]
    assert page.evaluate("() => document.querySelector('#settings-win .set-error').children.length") == 0
    _clean(page, hostile)
