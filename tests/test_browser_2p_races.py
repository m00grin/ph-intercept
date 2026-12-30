"""
Playwright regression tests for the 2P blocking/animation state machine
(disable/enable races), including blocking changed outside ph-intercept,
such as from the ad-blocker's own admin page ("remote" below).

Covers the fixes in static/js/game.js:
  * Reconciliation guard: a stale stats poll must not clobber optimistic local
    toggle state (P1 and P2).
  * p2LaunchAt reset: a repeated remote enable must re-trigger the startup
    animation (stale p2LaunchAt previously blocked it).
  * p2CrewMembers force-clear: crew must not be orphaned when the shared carrier
    departs.

These drive the closure-private state machine through the opt-in window.__phTest
hook (only present when window.__PH_TEST is set before load), so no canvas
hit-testing is needed. All Pi-hole endpoints are mocked; the mutable `st` dict
lets a test change what the next poll reports.

Requires the dev server running on http://localhost:8005.
Run one browser at a time, e.g.:
  python3 -m pytest tests/test_browser_2p_races.py --browser chromium -v
"""

import json

import pytest
from playwright.sync_api import Page, Route


BASE = "http://localhost:8005"

# Real durations from game.js (ms). Waits below add margin on top of these.
STARTUP_DUR = 1800
CARRIER_ARRIVE_DUR = 2200
CARRIER_LEAVE_DUR = 1800
POLL_MS = 1000  # stats poll interval


@pytest.fixture
def st():
    """Mutable server-state the mocked endpoints report. Tests mutate this to
    simulate the remote Pi-hole changing between polls."""
    return {"p1_blocking": True, "p2_blocking": True, "p2_block_timer": None}


@pytest.fixture(autouse=True)
def mock_api(page: Page, st):
    """Intercept every Pi-hole endpoint. Stats read live from `st`; toggles echo
    the request WITHOUT mutating `st`, so a test can hold stats "stale" on
    purpose to exercise the reconciliation guard."""

    def stats(blocking_key, timer_key=None):
        def handler(route: Route):
            body = {
                "percent": 18.5, "queries": 2000, "blocked": 370,
                "gravity": 120000, "blocking": st[blocking_key],
                "block_timer": st.get(timer_key) if timer_key else None,
            }
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))
        return handler

    def toggle(route: Route):
        b = route.request.post_data_json or {}
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"blocking": bool(b.get("enable", True))}))

    def ok(route: Route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True}))

    def status_2p(route: Route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"mode": "local", "local_configured": True}))

    def events(route: Route):
        route.fulfill(status=200,
                      headers={"Content-Type": "text/event-stream",
                               "Cache-Control": "no-cache",
                               "X-Accel-Buffering": "no"},
                      body=": ok\n\n")

    page.route("**/api/pihole/stats", stats("p1_blocking"))
    page.route("**/api/pihole/toggle", toggle)
    page.route("**/api/pihole/gravity-update", ok)
    page.route("**/api/pihole/events", events)
    page.route("**/api/pihole2/stats", stats("p2_blocking", "p2_block_timer"))
    page.route("**/api/pihole2/toggle", toggle)
    page.route("**/api/pihole2/gravity-update", ok)
    page.route("**/api/pihole2/events", events)
    page.route("**/api/2p/status", status_2p)

    # Opt into the test hook and force 2P on, before any game script runs.
    page.add_init_script("window.__PH_TEST = true; window.TWO_PLAYER_ENABLED = true;")


# ── Helpers ────────────────────────────────────────────────────────────────────

def boot(page: Page):
    """Load the page, enter Pi-hole mode, and wait until 2P is live with the
    first poll applied (p2BlockingEnabled resolved to True)."""
    page.goto(BASE)
    page.wait_for_function("() => window.__phTest && window.enterPiholeMode")
    page.evaluate("() => window.enterPiholeMode()")
    page.wait_for_function(
        "() => window.__phTest.state().twoPlayerMode === 'local'"
        " && window.__phTest.state().p2BlockingEnabled === true",
        timeout=8000,
    )


def state(page: Page) -> dict:
    return page.evaluate("() => window.__phTest.state()")


def poll_p2(page: Page, st, value: bool):
    """Set what the P2 stats endpoint reports and wait for a poll to apply it."""
    st["p2_blocking"] = value
    page.wait_for_function(
        "v => window.__phTest.state().p2BlockingEnabled === v",
        arg=value, timeout=POLL_MS + 2000,
    )


# ── Bug A: repeated remote enable must re-trigger startup ───────────────────────

def test_p2_repeated_remote_enable_retriggers_startup(page: Page, st):
    boot(page)

    # Cycle 1: remote disable, then enable -> first startup.
    poll_p2(page, st, False)
    poll_p2(page, st, True)
    assert state(page)["p2StartupAt"] > 0, "first remote enable did not start startup"

    # Let startup finish; launch marker set, startup cleared.
    page.wait_for_function(
        "() => window.__phTest.state().p2StartupAt === 0"
        " && window.__phTest.state().p2LaunchAt > 0",
        timeout=STARTUP_DUR + 3000,
    )

    # Cycle 2: remote disable must clear the stale launch marker...
    poll_p2(page, st, False)
    assert state(page)["p2LaunchAt"] == 0, "p2LaunchAt not reset on disable (Bug A)"

    # ...so the next remote enable re-triggers startup instead of being blocked.
    poll_p2(page, st, True)
    assert state(page)["p2StartupAt"] > 0, "second remote enable failed to re-trigger startup (Bug A)"


# ── Reconciliation guard (P2): stale poll must not revert optimistic state ───────

def test_p2_stale_poll_does_not_revert_local_toggle(page: Page, st):
    boot(page)

    # Local disable of the remote Pi-hole, but keep stats reporting the OLD value
    # (True) to simulate toggle round-trip + propagation lag.
    st["p2_blocking"] = True
    page.evaluate("() => window.__phTest.setP2Blocking(false)")

    s = state(page)
    assert s["p2BlockingEnabled"] is False
    assert s["p2CmdExpected"] is False  # guard armed

    # A stale poll fires reporting True; the guard must suppress it.
    page.wait_for_timeout(POLL_MS + 500)
    s = state(page)
    assert s["p2BlockingEnabled"] is False, "stale poll reverted optimistic disable"
    assert s["p2CmdExpected"] is False, "guard cleared by stale poll"

    # Once stats catch up to the expected value, the guard releases on the next
    # poll. (p2BlockingEnabled is already False from the optimistic disable, so we
    # wait on the guard itself rather than on the blocking value.)
    st["p2_blocking"] = False
    page.wait_for_function(
        "() => window.__phTest.state().p2CmdExpected === null",
        timeout=POLL_MS + 3000,
    )


# ── Bug B: P2 crew must be force-cleared when the shared carrier departs ─────────

def test_p2_crew_cleared_when_carrier_departs(page: Page, st):
    boot(page)

    # Remote disable -> shared carrier arrives and docks.
    poll_p2(page, st, False)
    page.wait_for_function(
        "() => window.__phTest.state().carrierState === 'present'",
        timeout=CARRIER_ARRIVE_DUR + 3000,
    )

    # Park a crew member far from the hatch (won't self-remove within the window).
    page.evaluate("() => window.__phTest.addP2Crew()")
    assert state(page)["p2CrewCount"] >= 1

    # Remote re-enable -> startup, then the carrier leaves.
    poll_p2(page, st, True)
    page.wait_for_function(
        "() => window.__phTest.state().carrierState === 'none'",
        timeout=STARTUP_DUR + CARRIER_LEAVE_DUR + 4000,
    )

    assert state(page)["p2CrewCount"] == 0, "P2 crew orphaned after carrier departed (Bug B)"


# ── Reconciliation guard (P1): stale poll must not flip shipPowerState ───────────

def test_p1_stale_poll_does_not_flip_ship_power(page: Page, st):
    boot(page)

    # Local disable of own Pi-hole, but hold P1 stats "stale" at True.
    st["p1_blocking"] = True
    page.evaluate("() => window.__phTest.setBlocking(false)")
    s = state(page)
    assert s["blockingEnabled"] is False
    assert s["blockingCmdExpected"] is False  # guard armed

    # Powerdown completes to 'down'; a stale True poll would otherwise re-trigger
    # a startup. The guard must suppress it.
    page.wait_for_timeout(POLL_MS + 700)
    s = state(page)
    assert s["blockingEnabled"] is False, "stale poll reverted optimistic disable (P1)"
    assert s["shipPowerState"] in ("powerdown", "down"), \
        f"stale poll flipped shipPowerState to {s['shipPowerState']} (P1)"
