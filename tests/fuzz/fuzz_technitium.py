"""Technitium: stats, the live query feed, and the scan panel, from fuzzed API replies."""
import sys

import atheris

import _common as C

tc, sc = C.load("core.technitium", "core.scan")

KEYS = ("status", "response", "stats", "totalQueries", "totalBlocked", "totalNoError", "blockListZones",
        "blockedZones", "enableBlocking", "entries", "qname", "clientIpAddress", "responseType", "timestamp",
        "answer", "responseRtt", "totalEntries", "records", "name", "blockListUrls", "errorMessage", "rcode")
DOMAIN = "ads.example"
WORDS = ("ok", "ok", "error", "invalid-token", DOMAIN, "example", "Blocked", "UpstreamBlocked", "Cached",
         "Recursive", "Dropped", "2026-11-23T05:00:00.5Z", "2026-11-23T05:00:01Z", "CNAME cdn.example.",
         "A 1.2.3.4, CNAME x.example.", "1.2.3.4", "https://list.invalid/x.txt")


def env(fdp, response=None):
    """A Technitium envelope: mostly {"status": "ok", "response": {...}}."""
    if fdp.ConsumeIntInRange(0, 5):
        body = response(fdp) if response and fdp.ConsumeIntInRange(0, 3) else \
            C.value(fdp, KEYS, WORDS, top_dict=fdp.ConsumeIntInRange(0, 7) > 0)
        return {"status": fdp.PickValueInList(["ok", "ok", "ok", None, "error"]), "response": body}
    return C.value(fdp, KEYS, WORDS)


def _log(fdp):
    return {"entries": [_entry(fdp) for _ in range(fdp.ConsumeIntInRange(0, 12))],
            "totalEntries": fdp.PickValueInList([None, 0, 5, 300])}


def _entry(fdp):
    return C.shaped(fdp, {
        "qname": [DOMAIN, "", None], "clientIpAddress": ["10.0.0.2", "", None],
        "responseType": ["Blocked", "UpstreamBlocked", "Cached", "Recursive", "Dropped", ""],
        "timestamp": ["2026-11-23T05:00:00.5Z", "2026-11-23T05:00:01Z", ""],
        "answer": ["CNAME cdn.example.", "A 1.2.3.4, CNAME x.example.", ""], "responseRtt": [12.5, 3, None, "x"],
        "rcode": ["NoError", "NxDomain"], "protocol": ["Udp", "Tcp"],
    }, KEYS, WORDS)


def _stats(fdp):
    return {"stats": C.shaped(fdp, {k: C.num for k in ("totalQueries", "totalBlocked", "totalNoError",
                                                       "blockListZones", "blockedZones")}, KEYS, WORDS)}


inst = tc._Instance("Technitium", "TECHNITIUM", "http://tc1.invalid", "fuzz-token", "", "", "", "app", "cls", slot=1)


def test_one(data: bytes):
    fdp = atheris.FuzzedDataProvider(data)
    hide = fdp.ConsumeBool()
    tc.HIDE_CLIENT = hide
    inst.temp_disable_until = None
    inst.token, inst.token_in_query = "fuzz-token", False
    r = C.Replies()
    which = fdp.ConsumeIntInRange(0, 2)
    if which == 0:
        r.by_path["/api/dashboard/stats/get"] = (200, C.body(fdp, env(fdp, _stats)))
        r.by_path["/api/settings/get"] = (200, C.body(fdp, env(fdp, lambda f: C.shaped(f, {"enableBlocking": [True, False]}))))
        C.check_stats(C.run(tc._fetch_stats(C.client(r), inst)), "Technitium")
    elif which == 1:
        tc._reset(inst)
        inst.warm = fdp.ConsumeBool()
        entries = [_entry(fdp) if fdp.ConsumeIntInRange(0, 7) else C.value(fdp, KEYS, WORDS)
                   for _ in range(fdp.ConsumeIntInRange(0, 25))]
        r.by_path["/api/logs/query"] = (200, C.body(fdp, {"status": "ok", "response": {"entries": entries}}))
        try:
            events = C.run(tc._fetch_events(C.client(r), inst))
        except Exception:
            return   # _run_poller logs a failed tick and tries again
        C.check(len(events) <= 20, "over 20 events in one tick")
        for e in events:
            C.check_event(e, hide)
    else:
        r.by_path["/api/logs/query"] = (200, C.body(fdp, env(fdp, _log)))
        r.by_path["/api/allowed/list"] = (200, C.body(fdp, env(fdp)))
        r.by_path["/api/blocked/list"] = (200, C.body(fdp, env(fdp)))
        r.by_path["/api/settings/get"] = (200, C.body(fdp, env(fdp)))

        async def fetch(http_client, domain):
            return await tc._scan(http_client, inst, domain)
        C.check_summary(C.run(sc._run(fetch, C.client(r), DOMAIN)), what="Technitium scan")


if __name__ == "__main__":
    C.main(test_one, "technitium")
