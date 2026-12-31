"""Both Pi-hole pollers, tick by tick: what they request, how they react to each answer,
and every field of the events they broadcast. Written from the mutmut survivors of
2026-11-24; each test runs against side 1 and side 2."""
import asyncio
import logging
import os
import re
import sys
from unittest.mock import patch

import httpx
import pytest

SIDES = {
    1: dict(poller="query_poller", clients="_pihole_ws_clients", sid="_pihole_sid", last="_pihole_last_q_time",
            auth="_pihole_ensure_auth", drop="_pihole_drop_session", bcast="_broadcast", base="PIHOLE_BASE",
            ign_d="_IGNORE_DOMAINS_1", ign_c="_IGNORE_CLIENTS_1", name="query_poller"),
    2: dict(poller="query_p2_poller", clients="_p2_pihole_ws_clients", sid="_p2_pihole_sid", last="_p2_pihole_last_q_time",
            auth="_p2_ensure_auth", drop="_p2_drop_session", bcast="_p2_broadcast", base="PIHOLE2_URL",
            ign_d="_IGNORE_DOMAINS_2", ign_c="_IGNORE_CLIENTS_2", name="query_p2_poller"),
}


def _fresh():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    env = {"PIHOLE_URL": "http://pihole:8053/api", "PIHOLE_PASSWORD": "pw",
           "PIHOLE2_URL": "http://pihole2:8053/api", "PIHOLE2_PASSWORD": "pw2",
           "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    with patch.dict(os.environ, env, clear=True):
        import core.pihole as ph
        return ph


class Run:
    """Drives one poller for a fixed number of ticks with fakes for auth, the HTTP
    client, and the broadcast, and records what happened."""

    def __init__(self, side, answers, *, ticks=None, auth=True, sid="SID", watchers=True, last=None):
        self.ph = ph = _fresh()
        self.s = s = SIDES[side]
        self.answers = list(answers)
        self.ticks = ticks if ticks is not None else max(len(self.answers), 1)
        self.sleeps, self.gets, self.auths, self.drops, self.sent = [], [], [], [], []
        self.auth_ok = auth
        setattr(ph, s["sid"], sid)
        if last is not None:
            setattr(ph, s["last"], last)
        if watchers:
            getattr(ph, s["clients"]).add(object())

    async def get(self, url, headers=None, timeout=None):
        self.gets.append((url, headers, timeout))
        a = self.answers.pop(0) if self.answers else httpx.Response(200, json={"queries": []})
        if isinstance(a, Exception):
            raise a
        return a

    def go(self):
        ph, s = self.ph, self.s

        async def auth(c):
            self.auths.append(c)
            return self.auth_ok

        async def drop(c):
            self.drops.append(c)

        async def bcast(events):
            self.sent.append(events)

        real_sleep = asyncio.sleep

        async def fake_sleep(d, *a, **k):
            self.sleeps.append(d)
            if len(self.sleeps) > self.ticks:
                raise asyncio.CancelledError
            await real_sleep(0)

        async def main():
            with patch.object(ph, s["auth"], auth), patch.object(ph, s["drop"], drop), \
                    patch.object(ph, s["bcast"], bcast), patch("asyncio.sleep", fake_sleep):
                with pytest.raises(asyncio.CancelledError):
                    await getattr(ph, s["poller"])(self)
        asyncio.run(main())
        return self

    @property
    def last(self):
        return getattr(self.ph, self.s["last"])

    @property
    def events(self):
        return [e for batch in self.sent for e in batch]


def ok(queries=None, **body):
    if queries is not None:
        body["queries"] = queries
    return httpx.Response(200, json=body)


side = pytest.mark.parametrize("side", [1, 2])


@side
def test_every_tick_waits_half_a_second_and_keeps_going_without_watchers(side):
    r = Run(side, [], ticks=4, watchers=False).go()
    assert r.sleeps == [0.5] * 5 and r.gets == [] and r.auths == []


@side
def test_a_failed_login_skips_the_tick_and_keeps_polling(side):
    r = Run(side, [], ticks=3, auth=False).go()
    assert r.gets == [] and r.auths == [r] * 3


@side
def test_the_request(side):
    r = Run(side, [ok([])]).go()
    base = getattr(r.ph, r.s["base"])
    assert r.gets == [(f"{base}/queries?length=50", {"X-FTL-SID": "SID"}, 1.5)]
    r = Run(side, [ok([])], sid="").go()
    assert r.gets[0][1] == {}


@side
def test_after_the_first_poll_only_newer_queries_are_asked_for(side):
    # length=, not limit= (Pi-hole v6 ignores limit and sends 100); from= is the newest time seen.
    r = Run(side, [ok([{"time": 100.25, "domain": "a.example"}]), ok([])], ticks=2).go()
    base = getattr(r.ph, r.s["base"])
    assert [g[0] for g in r.gets] == [f"{base}/queries?length=50", f"{base}/queries?length=50&from=100.25"]


@side
def test_an_empty_log_at_connect_asks_without_from(side):
    r = Run(side, [ok([]), ok([])], ticks=2).go()
    base = getattr(r.ph, r.s["base"])
    assert [g[0] for g in r.gets] == [f"{base}/queries?length=50"] * 2


@side
def test_401_drops_the_session_and_polling_goes_on(side):
    r = Run(side, [httpx.Response(401, json={}), ok([])], ticks=2).go()
    assert r.drops == [r] and len(r.gets) == 2


@side
def test_other_errors_skip_the_tick(side):
    r = Run(side, [httpx.Response(500, json={"queries": [{"time": 9.0, "domain": "x"}]}), ok([])], ticks=2).go()
    assert r.drops == [] and len(r.gets) == 2 and r.last == r.ph._EMPTY_LOG and r.sent == []


@side
def test_an_empty_log_marks_the_watermark_once_and_keeps_polling(side):
    r = Run(side, [ok([]), ok([])], ticks=2).go()
    assert r.last == r.ph._EMPTY_LOG and len(r.gets) == 2
    r = Run(side, [ok([])], last=7.0).go()
    assert r.last == 7.0


@side
def test_the_first_answer_sets_the_watermark_without_replaying_history(side):
    r = Run(side, [ok([{"time": 3.0, "domain": "a"}, {"time": 5.0, "domain": "b"}, {"domain": "c"}]),
                   ok([{"time": 5.0, "domain": "b"}, {"time": 6.0, "domain": "d", "status": "FORWARDED"}])],
            ticks=2).go()
    assert r.last == 6.0
    assert [e["domain"] for e in r.events] == ["d"]


@side
def test_older_pihole_answers_under_data(side):
    r = Run(side, [ok(data=[{"time": 8.0, "domain": "d", "status": "FORWARDED"}])], last=1.0).go()
    assert [e["domain"] for e in r.events] == ["d"]


@side
def test_queries_without_a_time_count_as_time_zero(side):
    r = Run(side, [ok([{"domain": "no-time", "status": "FORWARDED"}, {"time": 0.9, "domain": "early"}])],
            last=0.5).go()
    assert [e["domain"] for e in r.events] == ["early"] and r.last == 0.9


@side
def test_a_first_answer_without_times_keeps_waiting_for_a_real_watermark(side):
    r = Run(side, [ok([{"domain": "a"}]), ok([{"time": 0.5, "domain": "b"}])], ticks=2).go()
    assert r.last == 0.5 and r.events == []


@side
def test_nothing_new_leaves_the_watermark_alone(side):
    r = Run(side, [ok([{"time": 4.0, "domain": "a"}]), ok([{"time": 9.0, "domain": "z", "status": 2}])],
            last=5.0, ticks=2).go()
    assert r.last == 9.0 and [e["domain"] for e in r.events] == ["z"] and len(r.sent) == 1


@side
def test_every_event_field(side):
    r = Run(side, [ok([
        {"time": 10.0, "domain": "blocked-int.example", "status": 1, "client": {"name": "pc", "ip": "10.0.0.1"}},
        {"time": 11.0, "domain": "cache-int.example", "status": 3, "client": {"ip": "10.0.0.2"}},
        {"time": 12.0, "domain": "fwd-int.example", "status": 2, "client": {"name": None, "ip": None}},
        {"time": 13.0, "domain": "gravity.example", "status": "GRAVITY", "client": "10.0.0.4"},
        {"time": 14.0, "domain": "cache.example", "status": "CACHE"},
        {"time": 15.0, "domain": "fwd.example", "status": "FORWARDED", "client": ""},
        {"time": 16.0, "name": "named.example", "status": "FORWARDED", "client": {}},
        {"time": 17.0, "status": "FORWARDED"},
        {"time": 18.0, "domain": "none-client.example", "status": 2, "client": None},
    ])], last=1.0).go()
    assert r.events == [
        {"domain": "blocked-int.example", "status": "blocked", "source": "blocked", "client": "pc"},
        {"domain": "cache-int.example", "status": "allowed", "source": "cache", "client": "10.0.0.2"},
        {"domain": "fwd-int.example", "status": "allowed", "source": "upstream", "client": ""},
        {"domain": "gravity.example", "status": "blocked", "source": "blocked", "client": "10.0.0.4"},
        {"domain": "cache.example", "status": "allowed", "source": "cache", "client": ""},
        {"domain": "fwd.example", "status": "allowed", "source": "upstream", "client": ""},
        {"domain": "named.example", "status": "allowed", "source": "upstream", "client": ""},
        {"domain": "unknown", "status": "allowed", "source": "upstream", "client": ""},
        {"domain": "none-client.example", "status": "allowed", "source": "upstream", "client": ""},
    ]


@side
def test_the_poller_hands_the_real_client_on(side):
    # HIDE_CLIENT is applied per browser in core.fanout (ADMIN_KEY browsers see it), never here.
    r = Run(side, [ok([{"time": 10.0, "domain": "a", "status": 2, "client": {"name": "pc"}}])], last=1.0)
    assert r.go().events[0]["client"] == "pc"


@side
def test_at_most_twenty_events_per_tick(side):
    r = Run(side, [ok([{"time": 10.0 + i, "domain": f"d{i}", "status": 2} for i in range(25)])], last=1.0).go()
    assert [e["domain"] for e in r.events] == [f"d{i}" for i in range(20)] and r.last == 34.0


@side
def test_ignore_lists_match_domains_and_both_client_ids(side):
    r = Run(side, [ok([
        {"time": 10.0, "domain": "skip.example", "status": 2},
        {"time": 11.0, "domain": "by-name", "status": 2, "client": {"name": "tv", "ip": "10.0.0.1"}},
        {"time": 12.0, "domain": "by-ip", "status": 2, "client": {"name": "laptop", "ip": "10.0.0.9"}},
        {"time": 13.0, "domain": "by-str", "status": 2, "client": "10.0.0.9"},
        {"time": 14.0, "domain": "kept", "status": 2, "client": {"name": "pc", "ip": "10.0.0.2"}},
        {"time": 15.0, "domain": "kept-str", "status": 2, "client": "pc2"},
        {"time": 16.0, "domain": "kept-blank", "status": 2, "client": {}},
    ])], last=1.0)
    setattr(r.ph, r.s["ign_d"], [re.compile(r"^skip\.")])
    setattr(r.ph, r.s["ign_c"], [re.compile(r"^tv$"), re.compile(r"^10\.0\.0\.9$"), re.compile(r"^$|^XXXX$")])
    assert [e["domain"] for e in r.go().events] == ["kept", "kept-str", "kept-blank"]


@side
def test_a_bad_tick_is_logged_and_polling_goes_on(side, caplog):
    r = Run(side, [httpx.Response(200, content=b"not json"), ok([])], ticks=2)
    with caplog.at_level(logging.DEBUG, logger="ph-intercept"):
        r.go()
    recs = [x for x in caplog.records if x.name == "ph-intercept" and x.levelno == logging.DEBUG]
    assert [x.getMessage() for x in recs] == [f"{r.s['name']} tick error"]
    assert recs[0].exc_info and recs[0].exc_info[0] is not None
    assert len(r.gets) == 2
