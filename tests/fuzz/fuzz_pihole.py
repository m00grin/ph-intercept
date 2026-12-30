"""Pi-hole: stats, the live query feed, and the scan panel, from fuzzed API replies."""
import functools
import sys

import atheris

import _common as C

ph, sc = C.load("core.pihole", "core.scan")

KEYS = ("queries", "data", "time", "domain", "name", "status", "client", "ip", "reply", "upstream", "cname",
        "type", "total", "blocked", "percent_blocked", "gravity", "domains_being_blocked", "blocking", "timer",
        "error", "search", "domains", "kind", "enabled", "comment", "address", "recordsFiltered",
        "earliest_timestamp")
DOMAIN = "ads.example"
WORDS = (DOMAIN, "enabled", "disabled", "GRAVITY", "CACHE", "FORWARDED", "DENYLIST_CNAME", "REGEX", "allow",
         "deny", "regex", "exact", "1.2.3.4", "pc")


def _row(fdp):
    return C.shaped(fdp, {
        "time": lambda f: f.ConsumeFloatInRange(1.0, 2e9), "domain": [DOMAIN, "a.example", "", None],
        "name": [DOMAIN, ""], "status": ["GRAVITY", "CACHE", "FORWARDED", "DENYLIST_CNAME", 1, 2, 3, 9, 17, None],
        "client": lambda f: C.shaped(f, {"name": ["pc", "", None], "ip": ["10.0.0.2", "", None]})
        if f.ConsumeIntInRange(0, 3) else f.PickValueInList(["10.0.0.3", "", None]),
        "upstream": ["1.1.1.1#53", "", None], "cname": ["cdn.example", "", None],
        "reply": lambda f: {"time": f.ConsumeFloatInRange(0, 2)} if f.ConsumeBool() else None,
    }, KEYS, WORDS)


class _Stop(BaseException):
    pass


class _Asyncio:
    """Stand-in for the module's asyncio: real except for sleep, which ends the poll after one tick."""
    def __init__(self, real):
        self._real, self.ticks = real, 0

    def __getattr__(self, name):
        return getattr(self._real, name)

    async def sleep(self, d):
        self.ticks += 1
        if self.ticks > 1:
            raise _Stop
        await self._real.sleep(0)


async def _yes(*a):
    return True


async def _nothing(*a):
    return None


sent: list = []


async def _bcast(events):
    sent.extend(events)


ph._pihole_ensure_auth = _yes
ph._pihole_drop_session = _nothing
ph._broadcast = _bcast
real_asyncio = ph.asyncio


def test_one(data: bytes):
    fdp = atheris.FuzzedDataProvider(data)
    hide = fdp.ConsumeBool()
    ph.HIDE_CLIENT = hide
    r = C.Replies()
    which = fdp.ConsumeIntInRange(0, 2)
    if which == 0:
        summary = C.shaped(fdp, {
            "queries": lambda f: C.shaped(f, {"total": C.num, "blocked": C.num,
                                              "percent_blocked": lambda g: g.ConsumeFloatInRange(0, 100)}),
            "gravity": lambda f: C.shaped(f, {"domains_being_blocked": C.num})}, KEYS, WORDS)
        blocking = C.shaped(fdp, {"blocking": ["enabled", "disabled", "failed", "unknown"],
                                  "timer": lambda f: f.PickValueInList([None, 30, 0.5]), "error": [None, {"key": "x"}]},
                            KEYS, WORDS)
        r.by_path["/stats/summary"] = (200, C.body(fdp, summary))
        r.by_path["/dns/blocking"] = (200, C.body(fdp, blocking))
        s = C.run(ph.get_pihole_stats(C.client(r)))
        C.check_stats(s, "Pi-hole")
    elif which == 1:
        rows = [_row(fdp) if fdp.ConsumeIntInRange(0, 7) else C.value(fdp, KEYS, WORDS)
                for _ in range(fdp.ConsumeIntInRange(0, 25))]
        r.by_path["/queries"] = (200, C.body(fdp, {"queries": rows}))
        sent.clear()
        ph._pihole_last_q_time = 1e-9
        ph._pihole_ws_clients.add("w")
        ph.asyncio = _Asyncio(real_asyncio)
        try:
            C.run(ph.query_poller(C.client(r)))
        except _Stop:
            pass
        finally:
            ph.asyncio = real_asyncio
            ph._pihole_ws_clients.clear()
        C.check(len(sent) <= 20, "over 20 events in one tick")
        for e in sent:
            C.check_event(e, hide)
    else:
        rows = []
        for _ in range(fdp.ConsumeIntInRange(0, 12)):
            row = _row(fdp) if fdp.ConsumeIntInRange(0, 7) else C.value(fdp, KEYS, WORDS, top_dict=True)
            if isinstance(row, dict) and fdp.ConsumeIntInRange(0, 3):
                row["domain"] = DOMAIN
            rows.append(row)
        qb = C.value(fdp, KEYS, WORDS, top_dict=True)
        if isinstance(qb, dict) and fdp.ConsumeIntInRange(0, 3):
            qb["queries"] = rows
        r.by_path["/queries"] = (200, C.body(fdp, qb))
        r.by_path["/search/"] = (fdp.PickValueInList([200, 200, 404]),
                                 C.body(fdp, C.value(fdp, KEYS, WORDS, top_dict=True)))
        fetch = functools.partial(_scan_p1)
        out = C.run(sc._run(fetch, C.client(r), DOMAIN))
        C.check_summary(out, what="Pi-hole scan")


async def _scan_p1(http_client, domain):
    return await ph._scan(http_client, domain, "http://ph1.invalid/api", _yes, lambda: "sid", _nothing)


if __name__ == "__main__":
    C.main(test_one, "pihole")
