"""Request-rate budget: no failure may make ph-intercept hammer an ad-blocker.

The class of bug behind #58 (AdGuard re-checking a bcrypt password on every
request) and #59 (Pi-hole logins retried several times a second). A virtual
clock drives the real poller and a simulated browser tab (stats every second)
for two virtual minutes, against the contract suite's fake servers. Each
failure mode is measured against the same side when healthy:

- total requests may not exceed the healthy rate plus the login budget, and
- credential checks (logins, and requests carrying a password) stay rare:
  a handful per two minutes, never one per request.
"""
import asyncio
from unittest.mock import patch

import httpx
import pytest

from tests.test_contract import FAULTS, SIDES, SIDE_IDS, Side

SECONDS = 120
TICK = 0.5
CREDENTIAL_CHECKS_MAX = 12   # back-off 2, 4, 8, 16, 30, 30, 30 s is 7 tries in 120 s, with room
AUTH = ("pihole", "adguard", "technitium", "telltale")


def is_credential_check(request: httpx.Request) -> bool:
    path = request.url.path
    if path.endswith("/auth") and request.method == "POST":
        return True
    if path.endswith("/control/login") or path.endswith("/api/user/login"):
        return True
    return request.headers.get("authorization", "").lower().startswith("basic ")


def wrong_password(request: httpx.Request):
    path = request.url.path
    if path.endswith("/auth") and request.method == "POST":
        return httpx.Response(401, json={"session": {"valid": False, "message": "password incorrect"}})
    if path.endswith("/control/login") or request.headers.get("authorization", "").lower().startswith("basic "):
        return httpx.Response(401, text="")
    if path.endswith("/api/user/login"):
        return httpx.Response(200, json={"status": "error", "errorMessage": "Invalid username or password."})
    if path.startswith("/api/") and "technitium" in request.url.host:
        return httpx.Response(200, json={"status": "invalid-token"})
    if path.startswith("/api/v1/") and "telltale" in request.url.host:
        return httpx.Response(401, json={"code": "unauthorized", "detail": "invalid or expired API token"})
    if path.startswith("/api/") and "pihole" in request.url.host:
        return httpx.Response(401, json={"session": {"valid": False}})
    return None


SCENARIOS = {
    "healthy": None,
    "wrong-password": wrong_password,
    "rate-limited": FAULTS["http-429"],
    "server-down": FAULTS["connect-error"],
    "timeouts": FAULTS["read-timeout"],
    "server-errors": FAULTS["http-500"],
    "html-login-page": FAULTS["html-instead-of-json"],
}


class Sim:
    """Two minutes of one open tab on one side, on a virtual clock."""

    def __init__(self, side: Side):
        self.side, self.now = side, 1000.0
        self.log = []   # (virtual time, request)
        handler = side.fake.handler

        def recording(request):
            self.log.append((self.now, request))
            return handler(request)

        side.client = httpx.AsyncClient(transport=httpx.MockTransport(recording))
        sim = self

        class Clock:
            @staticmethod
            def monotonic():
                return sim.now

            def __getattr__(self, name):
                return getattr(real_time, name)

        real_time = getattr(side.module, "time", None)
        if real_time is not None:
            side.module.time = Clock()

    async def run(self, seconds=SECONDS, tabs=1):
        real_sleep = asyncio.sleep
        gate, parked = asyncio.Event(), asyncio.Event()

        async def poller_sleep(*_a, **_k):
            parked.set()
            await gate.wait()
            gate.clear()

        async def step():
            parked.clear()
            gate.set()
            for _ in range(200):
                if parked.is_set():
                    return
                await real_sleep(0)

        s = self.side
        q = asyncio.Queue(maxsize=600)
        s.surface.add_ws_client(q)
        s.surface.reset_watermark()
        with patch("asyncio.sleep", side_effect=poller_sleep):
            task = asyncio.create_task(s.surface.query_poller(s.client))
            await real_sleep(0)
            ticks = int(seconds / TICK)
            for i in range(ticks):
                self.now += TICK
                await step()
                # Each tab polls stats once a second; with several, half land on each half-second, as real tabs drift.
                due = [t for t in range(tabs) if (i + t) % 2 == 0]
                if due:
                    await asyncio.gather(*(s.surface.get_stats(s.client) for _ in due))
                while not q.empty():
                    q.get_nowait()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await s.client.aclose()

    @property
    def requests(self):
        return len(self.log)

    @property
    def credential_checks(self):
        return sum(1 for _, r in self.log if is_credential_check(r))


def simulate(provider, slot, tmp_path, scenario, tabs=1):
    side = Side(provider, slot, tmp_path)
    side.fake.add("seed.example.com")
    side.fake.fault = SCENARIOS[scenario]
    sim = Sim(side)
    asyncio.run(sim.run(tabs=tabs))
    return sim


@pytest.mark.parametrize("scenario", [s for s in SCENARIOS if s != "healthy"])
@pytest.mark.parametrize("provider,slot", SIDES, ids=SIDE_IDS)
def test_failures_never_amplify_requests(provider, slot, scenario, tmp_path):
    if scenario == "wrong-password" and provider not in AUTH:
        pytest.skip("Blocky has no login")
    healthy = simulate(provider, slot, tmp_path / "ok", "healthy")
    failing = simulate(provider, slot, tmp_path / "bad", scenario)
    # A retried login is one request on top of normal polling, and never more than that.
    assert failing.requests <= healthy.requests + CREDENTIAL_CHECKS_MAX, (
        f"{failing.requests} requests in {SECONDS}s while failing vs {healthy.requests} healthy")
    assert failing.credential_checks <= CREDENTIAL_CHECKS_MAX, (
        f"{failing.credential_checks} credential checks in {SECONDS}s")


@pytest.mark.parametrize("provider,slot", SIDES, ids=SIDE_IDS)
def test_healthy_side_logs_in_once(provider, slot, tmp_path):
    sim = simulate(provider, slot, tmp_path, "healthy")
    assert sim.credential_checks <= 1, f"{sim.credential_checks} credential checks while healthy"
    # One poll every 0.5 s plus one stats call per second: a few requests a second, not dozens.
    assert sim.requests / SECONDS <= 6, f"{sim.requests / SECONDS:.1f} requests/s while healthy"


# ── Big setups: many screens on one ph-intercept ─────────────────────────────

@pytest.mark.parametrize("provider,slot", SIDES, ids=SIDE_IDS)
def test_more_screens_add_no_load(provider, slot, tmp_path):
    # Eight screens open on one side cost the ad-blocker what one does: stats are shared per side.
    one = simulate(provider, slot, tmp_path / "one", "healthy", tabs=1)
    eight = simulate(provider, slot, tmp_path / "eight", "healthy", tabs=8)
    assert eight.requests <= one.requests * 1.1 + 2, f"{eight.requests} requests with 8 screens vs {one.requests} with 1"


@pytest.mark.parametrize("provider,slot", SIDES, ids=SIDE_IDS)
def test_more_screens_add_no_load_while_failing(provider, slot, tmp_path):
    one = simulate(provider, slot, tmp_path / "one", "timeouts", tabs=1)
    eight = simulate(provider, slot, tmp_path / "eight", "timeouts", tabs=8)
    assert eight.requests <= one.requests * 1.1 + 2
    assert eight.credential_checks <= CREDENTIAL_CHECKS_MAX


@pytest.mark.parametrize("provider,slot", SIDES, ids=SIDE_IDS)
def test_a_toggle_shows_at_once_on_every_screen(provider, slot, tmp_path):
    side = Side(provider, slot, tmp_path)

    async def go():
        before = await side.surface.get_stats(side.client)
        await side.surface.toggle_blocking(side.client, False, 60)
        after = await asyncio.gather(*(side.surface.get_stats(side.client) for _ in range(6)))
        await side.client.aclose()
        return before, after
    before, after = asyncio.run(go())
    assert before["blocking"] is True
    assert all(a["blocking"] is False for a in after), "a screen saw the old state right after a toggle"


def test_a_screen_closing_mid_fetch_spares_the_others(tmp_path):
    side = Side("pihole", 1, tmp_path)

    async def go():
        tabs = [asyncio.create_task(side.surface.get_stats(side.client)) for _ in range(4)]
        await asyncio.sleep(0)
        tabs[0].cancel()
        results = await asyncio.gather(*tabs, return_exceptions=True)
        await side.client.aclose()
        return results
    results = asyncio.run(go())
    assert isinstance(results[0], asyncio.CancelledError)
    assert all(isinstance(r, dict) and "blocking" in r for r in results[1:])
