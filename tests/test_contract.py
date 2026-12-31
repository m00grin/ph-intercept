"""Provider contract: every ad-blocker behaves the same way, on both sides.

Each provider gets a fake server that speaks its real wire format (for Blocky,
its CSV query log; for TelltaleDNS, its live event stream). The same tests then
run against every provider as
player 1 and player 2, through core.providers.surface, the way app.py uses them.
Provider-specific quirks (auth flows, parsing details) stay in the per-provider
test files; this file is what a fifth provider must pass.
"""
import asyncio
import importlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

PROVIDERS = ("pihole", "adguard", "technitium", "blocky", "telltale")
SIDES = [(p, slot) for p in PROVIDERS for slot in (1, 2)]
SIDE_IDS = [f"{p}-p{slot}" for p, slot in SIDES]
PW = "fake-password"
EPOCH = datetime(2026, 11, 22, 10, 0, 0, tzinfo=timezone.utc)


# ── Fake servers ──────────────────────────────────────────────────────────────

class Fake:
    """An ad-blocker's state, shared by every request in a test."""

    def __init__(self, logdir: Path):
        self.blocking = True
        self.timer = None
        self._blocked = 0
        self.queries = []            # (seq, domain, client_ip, client_name, kind) kind: allowed|blocked|cached
        self.updates = 0
        self.requests = []           # (method, path)
        self.fault = None            # callable(request) -> Response | None, or raises
        self.logdir = logdir
        self.rules = 4242

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if self.fault is not None:
            r = self.fault(request)
            if r is not None:
                return r
        return self.route(request)

    def add(self, domain, kind="allowed", ip="192.168.1.50", name="phone.lan"):
        self.queries.append((len(self.queries) + 1, domain, ip, name, kind))
        self._blocked += kind == "blocked"
        self.on_add(self.queries[-1])

    def on_add(self, q):
        pass

    def latest(self, n):
        return reversed(self.queries[-n:])

    @property
    def total(self):
        return len(self.queries)

    @property
    def blocked(self):
        return self._blocked

    def route(self, request):  # pragma: no cover - overridden
        raise NotImplementedError


class FakePihole(Fake):
    STATUS = {"allowed": "FORWARDED", "blocked": "GRAVITY", "cached": "CACHE"}

    def route(self, r):
        p, m = r.url.path.removeprefix("/api"), r.method
        if p == "/auth":
            if m == "POST":
                return httpx.Response(200, json={"session": {"valid": True, "sid": "sid-1"}})
            return httpx.Response(204)
        if p == "/stats/summary":
            pct = self.blocked / self.total * 100 if self.total else 0.0
            return httpx.Response(200, json={"queries": {"total": self.total, "blocked": self.blocked,
                                                         "percent_blocked": pct},
                                             "gravity": {"domains_being_blocked": self.rules}})
        if p == "/dns/blocking":
            if m == "POST":
                body = json.loads(r.content)
                self.blocking, self.timer = body["blocking"], body.get("timer")
            return httpx.Response(200, json={"blocking": "enabled" if self.blocking else "disabled",
                                             "timer": self.timer})
        if p == "/action/gravity":
            self.updates += 1
            return httpx.Response(200, text="done")
        if p == "/queries":
            qs = [{"time": 1_000_000.0 + s, "domain": d, "status": self.STATUS[k],
                   "client": {"ip": ip, "name": n}} for s, d, ip, n, k in self.latest(50)]
            return httpx.Response(200, json={"queries": qs})
        return httpx.Response(404, json={"error": {"key": "not_found"}})


class FakeAdguard(Fake):
    REASON = {"allowed": "NotFilteredNotFound", "blocked": "FilteredBlackList", "cached": "NotFilteredNotFound"}

    def route(self, r):
        p, m = r.url.path.removeprefix("/control"), r.method
        if p == "/login":
            return httpx.Response(200, headers={"set-cookie": "agh_session=cookie-1; Path=/; HttpOnly"})
        if p == "/logout":
            return httpx.Response(302, headers={"location": "/login.html"})
        if p == "/stats":
            return httpx.Response(200, json={"num_dns_queries": self.total, "num_blocked_filtering": self.blocked,
                                             "num_replaced_safebrowsing": 0, "num_replaced_parental": 0,
                                             "num_replaced_safesearch": 0})
        if p == "/status":
            return httpx.Response(200, json={"protection_enabled": self.blocking, "version": "v1.0.0",
                                             "protection_disabled_duration": (self.timer or 0) * 1000})
        if p == "/filtering/status":
            return httpx.Response(200, json={"filters": [{"rules_count": self.rules}]})
        if p == "/protection" and m == "POST":
            body = json.loads(r.content)
            self.blocking = body["enabled"]
            self.timer = body["duration"] // 1000 if body.get("duration") else None
            return httpx.Response(200)
        if p == "/filtering/refresh" and m == "POST":
            self.updates += 1
            return httpx.Response(200, json={"updated": 1})
        if p == "/querylog":
            data = [{"time": (EPOCH + timedelta(seconds=s)).isoformat().replace("+00:00", "Z"),
                     "question": {"name": d}, "reason": self.REASON[k], "cached": k == "cached",
                     "client": ip, "client_info": {"name": n}} for s, d, ip, n, k in self.latest(50)]
            return httpx.Response(200, json={"data": data})
        return httpx.Response(404, text="404 page not found")


class FakeTechnitium(Fake):
    RTYPE = {"allowed": "Recursive", "blocked": "Blocked", "cached": "Cached"}

    def route(self, r):
        p = r.url.path.removeprefix("/api/")
        params = dict(r.url.params)
        if r.method == "POST":
            params |= dict(httpx.QueryParams(r.content.decode()))
        ok = lambda resp=None: httpx.Response(200, json={"status": "ok", "response": resp or {}})  # noqa: E731
        if p == "user/login":
            return httpx.Response(200, json={"status": "ok", "token": "tok-1"})
        if p == "user/logout":
            return ok()
        if p == "dashboard/stats/get":
            return ok({"stats": {"totalQueries": self.total, "totalBlocked": self.blocked,
                                 "totalNoError": self.total - self.blocked, "blockListZones": self.rules,
                                 "blockedZones": 0}})
        if p == "settings/get":
            return ok({"enableBlocking": self.blocking})
        if p == "settings/set":
            self.blocking = params["enableBlocking"] == "true"
            return ok({"enableBlocking": self.blocking})
        if p == "settings/temporaryDisableBlocking":
            self.blocking, self.timer = False, int(params["minutes"]) * 60
            return ok({"temporaryDisableBlockingTill": "2026-11-22T10:30:00Z"})
        if p == "settings/forceUpdateBlockLists":
            self.updates += 1
            return ok()
        if p == "logs/query":
            entries = [{"rowNumber": s, "timestamp": (EPOCH + timedelta(seconds=s)).isoformat(),
                        "clientIpAddress": ip, "protocol": "Udp", "responseType": self.RTYPE[k],
                        "rcode": "NoError", "qname": d, "qtype": "A", "qclass": "IN", "answer": "192.0.2.1"}
                       for s, d, ip, n, k in self.latest(50)]
            return ok({"entries": entries})
        return httpx.Response(200, json={"status": "error", "errorMessage": "unknown call"})


class FakeBlocky(Fake):
    RTYPE = {"allowed": "RESOLVED", "blocked": "BLOCKED", "cached": "CACHED"}

    def route(self, r):
        p = r.url.path.removeprefix("/api/")
        if p == "blocking/status":
            return httpx.Response(200, json={"enabled": self.blocking,
                                             "autoEnableInSec": self.timer if not self.blocking and self.timer else 0})
        if p == "stats":
            return httpx.Response(200, json={"summary": {"queries": self.total, "blocked": self.blocked},
                                             "lists": {"denylist": {"ads": self.rules}}})
        if p == "blocking/enable":
            self.blocking, self.timer = True, None
            return httpx.Response(200)
        if p == "blocking/disable":
            d = r.url.params.get("duration")
            self.blocking, self.timer = False, int(d.removesuffix("s")) if d else None
            return httpx.Response(200)
        if p == "lists/refresh" and r.method == "POST":
            self.updates += 1
            return httpx.Response(200)
        return httpx.Response(404, text="404 page not found")

    @property
    def logfile(self) -> Path:
        return self.logdir / "2026-11-22_ALL.log"

    def on_add(self, q):
        s, d, ip, n, k = q
        line = "\t".join(["2026-11-22 10:00:00", ip, n, "1", self.RTYPE[k], d + ".", "A (192.0.2.1)",
                          "NOERROR", self.RTYPE[k], "A", "blocky"]) + "\n"
        with open(self.logfile, "a", encoding="utf-8") as f:
            f.write(line)


class FakeTelltale(Fake):
    """TelltaleDNS 0.11.0's API. The live stream carries only queries made while it's open
    and has no resume. ph-intercept holds one stream open the whole time a tab watches,
    so the stream here carries on from where the last one stopped: the harness restarts
    the poller between steps, which ph-intercept never does."""

    STATUS = {"allowed": "forwarded", "blocked": "blocked", "cached": "cached"}

    def __init__(self, logdir):
        super().__init__(logdir)
        self.cursor = None

    def _row(self, q):
        s, d, ip, n, k = q
        return {"time": (EPOCH + timedelta(seconds=s)).isoformat().replace("+00:00", "Z"),
                "tsUnixMicros": int((EPOCH + timedelta(seconds=s)).timestamp() * 1e6), "client": ip,
                "clientName": n, "group": "default", "name": d, "qtype": "A", "status": self.STATUS[k],
                "rcode": "NOERROR", "proto": "udp", "totalMs": 1.0, "upstreamMs": 1.0,
                "responseBytes": 60, "answers": 1}

    def route(self, r):
        p, m = r.url.path.removeprefix("/api/v1/"), r.method
        items = lambda pauses: {"items": [{"node": None, "pauses": pauses, "error": None}]}  # noqa: E731
        pauses = [] if self.blocking else [{"group": None, "until": "x", "secondsLeft": self.timer}]
        if p == "stats/summary":
            return httpx.Response(200, json={"queries": self.total, "blocked": self.blocked,
                                             "blockedPercent": 0.0, "cached": 0, "forwarded": 0})
        if p == "blocking":
            return httpx.Response(200, json=items(pauses))
        if p == "blocking/pause" and m == "POST":
            self.blocking, self.timer = False, json.loads(r.content)["minutes"] * 60
            return httpx.Response(200, json=items([{"group": None, "until": "x", "secondsLeft": self.timer}]))
        if p == "blocking/resume" and m == "POST":
            self.blocking, self.timer = True, None
            return httpx.Response(200, json=items([]))
        if p == "lists":
            return httpx.Response(200, json={"items": [{"name": "ads", "kind": "block", "enabled": True,
                                                        "entries": self.rules}]})
        if p == "lists/ads/refresh" and m == "POST":
            self.updates += 1
            return httpx.Response(200, json={"list": "ads", "ok": True, "outcome": "updated"})
        if p == "queries":
            return httpx.Response(200, json={"items": [self._row(q) for q in self.latest(50)], "scanned": 50})
        if p == "queries/stream":
            if self.cursor is None:
                self.cursor = len(self.queries)

            async def events():
                yield b": connected\n\n"
                while True:
                    while self.cursor < len(self.queries):
                        self.cursor += 1
                        row = self._row(self.queries[self.cursor - 1])
                        yield f"event: query\nid: {row['tsUnixMicros']}\ndata: {json.dumps(row)}\n\n".encode()
                    await asyncio.sleep(0)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=events())
        return httpx.Response(404, json={"code": "not_found"})


FAKES = {"pihole": FakePihole, "adguard": FakeAdguard, "technitium": FakeTechnitium, "blocky": FakeBlocky,
         "telltale": FakeTelltale}


# ── Wiring a side up the way app.py does ──────────────────────────────────────

def side_env(provider: str, slot: int, logdir: Path) -> dict:
    n = "" if slot == 1 else "2"
    host = f"http://{provider}{slot}.test"
    env = {"PROVIDER": provider}
    if provider == "pihole":
        env |= {f"PIHOLE{n}_URL": f"{host}/api", f"PIHOLE{n}_PASSWORD": PW}
    elif provider == "adguard":
        env |= {f"ADGUARD{n}_URL": f"{host}:3000/control", f"ADGUARD{n}_USERNAME": "admin",
                f"ADGUARD{n}_PASSWORD": PW}
    elif provider == "technitium":
        env |= {f"TECHNITIUM{n}_URL": f"{host}:5380", f"TECHNITIUM{n}_USER": "admin",
                f"TECHNITIUM{n}_PASSWORD": PW}
    elif provider == "telltale":
        env |= {f"TELLTALE{n}_URL": f"{host}:8053", f"TELLTALE{n}_TOKEN": f"tt_{slot}_fake"}
    else:
        env |= {f"BLOCKY{n}_URL": f"{host}:4000", f"BLOCKY{n}_LOG_DIR": str(logdir)}
    return env


class Side:
    """One side of the HUD: a fake server plus the provider surface app.py would use."""

    def __init__(self, provider, slot, tmp_path, extra_env=None):
        logdir = tmp_path / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        self.provider, self.slot = provider, slot
        self.fake = FAKES[provider](logdir)
        for m in [k for k in sys.modules if k == "app" or k == "core" or k.startswith("core.")]:
            del sys.modules[m]
        with patch.dict(os.environ, side_env(provider, slot, logdir) | (extra_env or {}), clear=True):
            self.module = importlib.import_module(f"core.{provider}")
            self.surface = importlib.import_module("core.providers").surface(provider, slot)
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.fake.handler))

    async def ticks(self, n=6):
        """Run the poller for n iterations with a real yield between them."""
        real_sleep = asyncio.sleep

        async def yielding_sleep(*_a, **_k):
            await real_sleep(0)

        with patch("asyncio.sleep", side_effect=yielding_sleep):
            task = asyncio.create_task(self.surface.query_poller(self.client))
            for _ in range(n * 8):
                await real_sleep(0)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def connect(self):
        q = asyncio.Queue(maxsize=60)
        self.surface.add_ws_client(q)
        self.surface.reset_watermark()
        await self.ticks(3)   # first polls record the baseline, as on a real connect
        return q

    @staticmethod
    def drain(q) -> list[dict]:
        out = []
        while not q.empty():
            item = q.get_nowait()
            if item is not None:
                out.extend(json.loads(item))
        return out


@pytest.fixture(params=SIDES, ids=SIDE_IDS)
def side(request, tmp_path):
    s = Side(*request.param, tmp_path)
    yield s
    asyncio.run(s.client.aclose())


def well_formed(event: dict) -> bool:
    return (set(event) == {"domain", "status", "source", "client"}
            and isinstance(event["domain"], str) and event["domain"]
            and isinstance(event["client"], str)
            and event["status"] in ("allowed", "blocked")
            and event["source"] in ("blocked", "cache", "upstream")
            and (event["status"] == "blocked") == (event["source"] == "blocked"))


# ── Stats, blocking, lists ────────────────────────────────────────────────────

def test_stats_report_what_the_server_says(side):
    for d, k in (("a.example.com", "allowed"), ("ads.example.net", "blocked"), ("b.example.com", "cached")):
        side.fake.add(d, k)
    stats = asyncio.run(side.surface.get_stats(side.client))
    assert stats["queries"] == 3 and stats["blocked"] == 1
    assert stats["percent"] == pytest.approx(33.3, abs=0.1)
    assert stats["blocking"] is True and stats["block_timer"] is None
    assert stats["gravity"] == side.fake.rules


def test_timed_disable_then_enable(side):
    async def go():
        off = await side.surface.toggle_blocking(side.client, False, 120)
        mid = await side.surface.get_stats(side.client)
        on = await side.surface.toggle_blocking(side.client, True)
        end = await side.surface.get_stats(side.client)
        return off, mid, on, end
    off, mid, on, end = asyncio.run(go())
    assert "error" not in off and off["blocking"] is False
    assert mid["blocking"] is False and mid["block_timer"] and 0 < mid["block_timer"] <= 120
    assert on == {"blocking": True} and end["blocking"] is True and end["block_timer"] is None
    assert side.fake.blocking is True


def test_disable_without_timer(side):
    async def go():
        r = await side.surface.toggle_blocking(side.client, False)
        return r, await side.surface.get_stats(side.client)
    r, stats = asyncio.run(go())
    assert r["blocking"] is False and stats["blocking"] is False and side.fake.blocking is False


def test_list_update(side):
    assert asyncio.run(side.surface.trigger_filter_update(side.client)) == {"ok": True}
    assert side.fake.updates == 1


# ── Live events ───────────────────────────────────────────────────────────────

def test_events_map_allowed_blocked_and_cached(side):
    async def go():
        q = await side.connect()
        side.fake.add("first.example.com", "allowed")
        side.fake.add("ads.example.net", "blocked")
        side.fake.add("cached.example.org", "cached")
        await side.ticks()
        return side.drain(q)
    events = asyncio.run(go())
    by = {e["domain"]: e for e in events}
    assert all(well_formed(e) for e in events), events
    assert by["first.example.com"]["status"] == "allowed" and by["first.example.com"]["source"] == "upstream"
    assert by["ads.example.net"]["status"] == "blocked"
    assert by["cached.example.org"]["source"] == "cache"
    assert by["first.example.com"]["client"] in ("phone.lan", "192.168.1.50")


def test_backlog_is_not_replayed_on_connect(side):
    async def go():
        for i in range(5):
            side.fake.add(f"old{i}.example.com")
        q = await side.connect()
        side.fake.add("new.example.com")
        await side.ticks()
        return side.drain(q)
    domains = [e["domain"] for e in asyncio.run(go())]
    assert domains == ["new.example.com"]


def test_each_query_arrives_once(side):
    async def go():
        q = await side.connect()
        side.fake.add("once.example.com")
        await side.ticks()
        await side.ticks()
        return side.drain(q)
    assert [e["domain"] for e in asyncio.run(go())] == ["once.example.com"]


def test_burst_is_capped(side):
    async def go():
        q = await side.connect()
        for i in range(45):
            side.fake.add(f"burst{i}.example.com")
        await side.ticks(1)
        return side.drain(q)
    events = asyncio.run(go())
    assert 0 < len(events) <= 20


# ── Ignore lists and privacy settings, per side ──────────────────────────────

def _events_with(provider, slot, tmp_path, env):
    s = Side(provider, slot, tmp_path, env)

    async def go():
        q = await s.connect()
        for d in ("keep.example.com", "both.example.com", "mine.example.com", "theirs.example.com"):
            s.fake.add(d)
        s.fake.add("tv.example.com", ip="192.168.1.77", name="tv.lan")
        await s.ticks()
        await s.client.aclose()
        return s.drain(q)
    return asyncio.run(go())


@pytest.mark.parametrize("provider,slot", SIDES, ids=SIDE_IDS)
def test_ignore_lists_both_and_own_side(provider, slot, tmp_path):
    mine, theirs = ("BLOCKER", "BLOCKER2") if slot == 1 else ("BLOCKER2", "BLOCKER")
    events = _events_with(provider, slot, tmp_path, {
        "IGNORE_DOMAINS": r"^both\.example\.com$", f"{mine}_IGNORE_DOMAINS": r"^mine\.",
        f"{theirs}_IGNORE_DOMAINS": r"^theirs\.", "IGNORE_CLIENTS": r"^192\.168\.1\.77$"})
    assert sorted(e["domain"] for e in events) == ["keep.example.com", "theirs.example.com"]


@pytest.mark.parametrize("provider,slot", SIDES, ids=SIDE_IDS)
def test_hide_client_and_domain(provider, slot, tmp_path):
    events = _events_with(provider, slot, tmp_path, {"HIDE_CLIENT": "true", "HIDE_DOMAIN": "true"})
    assert len(events) == 5 and all(well_formed(e) for e in events)
    assert all(e["client"] == "" for e in events)
    assert not any("example.com" in e["domain"] for e in events)
    assert len({e["domain"] for e in events}) == 5


# ── Idle and shutdown ─────────────────────────────────────────────────────────

def test_idle_side_sends_no_requests(side):
    asyncio.run(side.ticks(20))
    assert side.fake.requests == []


def test_shutdown_logs_out_and_leaves_no_open_session(side):
    async def go():
        await side.surface.get_stats(side.client)
        before = len(side.fake.requests)
        await side.surface.drop_session(side.client)
        return side.fake.requests[before:]
    after = asyncio.run(go())
    if side.provider in ("pihole", "adguard", "technitium"):
        assert any("logout" in p or (m == "DELETE" and p.endswith("/auth")) for m, p in after), after
    else:
        assert after == []  # Blocky and TelltaleDNS tokens have no sessions


# ── Hostile servers: never crash, never emit garbage, recover ────────────────

def _raise(exc):
    # A fresh exception per raise: re-raising one instance grows its traceback without end.
    def f(_r):
        raise type(exc)(*exc.args)
    return f


FAULTS = {
    "http-500": lambda r: httpx.Response(500, text="Internal Server Error"),
    "http-502": lambda r: httpx.Response(502, text="<html>Bad Gateway</html>"),
    "http-401": lambda r: httpx.Response(401, json={"error": "unauthorized"}),
    "http-403": lambda r: httpx.Response(403, text=""),
    "http-429": lambda r: httpx.Response(429, json={"error": {"message": "rate limited"}}),
    "html-instead-of-json": lambda r: httpx.Response(200, text="<!doctype html><title>login</title>"),
    "truncated-json": lambda r: httpx.Response(200, text='{"queries": {"total": 3, "bl'),
    "empty-body": lambda r: httpx.Response(200, text=""),
    "json-list": lambda r: httpx.Response(200, json=[1, 2, 3]),
    "json-null": lambda r: httpx.Response(200, json=None),
    "wrong-types": lambda r: httpx.Response(200, json={"queries": "lots", "status": 7, "response": "x",
                                                       "data": {"a": 1}, "summary": [], "enabled": "yes"}),
    "huge-numbers": lambda r: httpx.Response(200, json={"num_dns_queries": 10**30, "queries": {"total": -5}}),
    "non-utf8": lambda r: httpx.Response(200, content=b"\xff\xfe\x00garbage\x80"),
    "connect-error": _raise(httpx.ConnectError("refused")),
    "read-timeout": _raise(httpx.ReadTimeout("slow")),
    "remote-protocol-error": _raise(httpx.RemoteProtocolError("peer closed")),
}


@pytest.mark.parametrize("fault", FAULTS, ids=list(FAULTS))
def test_hostile_server_never_crashes(side, fault):
    side.fake.fault = FAULTS[fault]

    async def go():
        q = await side.connect()
        side.fake.add("during.example.com")
        stats = await side.surface.get_stats(side.client)
        toggled = await side.surface.toggle_blocking(side.client, False, 60)
        updated = await side.surface.trigger_filter_update(side.client)
        await side.ticks()
        await side.surface.drop_session(side.client)
        return stats, toggled, updated, side.drain(q)
    stats, toggled, updated, events = asyncio.run(go())
    assert stats is None or isinstance(stats, dict)
    assert isinstance(toggled, dict) and isinstance(updated, dict)
    assert all(well_formed(e) for e in events), events


def test_recovers_after_the_server_comes_back(side):
    clock = {"t": 1000.0}

    real_time = side.module.time if hasattr(side.module, "time") else None

    class Clock:
        """Moves only monotonic time; everything else is the real time module."""
        @staticmethod
        def monotonic():
            return clock["t"]

        def __getattr__(self, name):
            return getattr(real_time, name)

    if real_time is not None:
        side.module.time = Clock()
    side.fake.fault = FAULTS["connect-error"]

    async def go():
        q = await side.connect()
        await side.surface.get_stats(side.client)
        side.fake.fault = None
        clock["t"] += 120          # past every back-off window
        stats = await side.surface.get_stats(side.client)
        side.surface.reset_watermark()
        await side.ticks(3)
        side.fake.add("back.example.com")
        await side.ticks()
        return stats, side.drain(q)
    stats, events = asyncio.run(go())
    assert stats is not None and stats["blocking"] is True
    assert "back.example.com" in [e["domain"] for e in events]
