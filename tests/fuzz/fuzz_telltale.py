"""TelltaleDNS: stats, the live event stream (raw bytes), and the scan panel, from fuzzed API replies."""
import asyncio
import json

import atheris

import _common as C

C.SAFE_ENV.update({"TELLTALE_URL": "http://tt1.invalid:8053", "TELLTALE_TOKEN": "tt_1_fuzz"})
tt, sc = C.load("core.telltale", "core.scan")

KEYS = ("items", "queries", "blocked", "pauses", "group", "secondsLeft", "name", "enabled", "kind", "entries",
        "time", "tsUnixMicros", "client", "clientName", "status", "list", "rule", "totalMs", "upstream",
        "nextCursor", "ok", "detail")
DOMAIN = "ads.example"
STATUSES = ["blocked", "cached", "forwarded", "stale", "local", "special", "refused", "rate_limited",
            "malformed", "servfail", "dropped", "refreshed", "drilled", ""]
WORDS = (DOMAIN, "example", *STATUSES, "2026-12-14T05:52:34.753Z", "domain", "regex", "allow", "cname",
         "hagezi-pro", "10.0.0.2", "living-room-tv")


def _row(fdp):
    return C.shaped(fdp, {
        "name": [DOMAIN, f"{DOMAIN}.", "", None], "status": STATUSES, "client": ["10.0.0.2", "", None],
        "clientName": ["tv", "", None], "time": ["2026-12-14T05:52:34.753Z", "nonsense", ""],
        "tsUnixMicros": [1797227554753118, 0, -1, 10**30, 10**400, None], "totalMs": [0.01, 4, None, "x"],
        "list": ["hagezi-pro", None, ""], "rule": ["domain", "regex", "allow", "cname", "modifier", None],
        "upstream": ["quad9", None],
    }, KEYS, WORDS)


def _items(fdp, make):
    return {"items": [make(fdp) if fdp.ConsumeIntInRange(0, 7) else C.value(fdp, KEYS, WORDS)
                      for _ in range(fdp.ConsumeIntInRange(0, 10))]}


def _reply(fdp, make):
    return C.body(fdp, make(fdp) if fdp.ConsumeIntInRange(0, 5) else C.value(fdp, KEYS, WORDS))


def _summary(fdp):
    return C.shaped(fdp, {"queries": C.num, "blocked": C.num}, KEYS, WORDS)


def _blocking(fdp):
    return _items(fdp, lambda f: {"pauses": [C.shaped(f, {"group": [None, "kids"], "secondsLeft": C.num}, KEYS, WORDS)
                                             for _ in range(f.ConsumeIntInRange(0, 3))]})


def _lists(fdp):
    return _items(fdp, lambda f: C.shaped(f, {"name": ["a", "b/c", ""], "enabled": [True, False],
                                              "kind": ["block", "allow"], "entries": C.num}, KEYS, WORDS))


def _stream_bytes(fdp) -> bytes:
    if fdp.ConsumeIntInRange(0, 3) == 0:
        return fdp.ConsumeBytes(fdp.ConsumeIntInRange(0, 512))
    out = [b": connected\n\n"]
    for _ in range(fdp.ConsumeIntInRange(0, 30)):
        event = fdp.PickValueInList([b"query", b"query", b"query", b"dropped", b""])
        data = C.body(fdp, _row(fdp) if fdp.ConsumeIntInRange(0, 5) else C.value(fdp, KEYS, WORDS))
        nl = fdp.PickValueInList([b"\n", b"\r\n", b"\r"])
        out.append(b"event: " + event + nl + b"data: " + data + nl + nl)
    return b"".join(out)


inst = tt._p1


def test_one(data: bytes):
    fdp = atheris.FuzzedDataProvider(data)
    hide = fdp.ConsumeBool()
    tt.HIDE_CLIENT = hide
    r = C.Replies()
    which = fdp.ConsumeIntInRange(0, 2)
    if which == 0:
        inst.gravity_at = float("-inf")
        r.by_path["/api/v1/stats/summary"] = (fdp.PickValueInList([200, 200, 500, 401]), _reply(fdp, _summary))
        r.by_path["/api/v1/blocking"] = (200, _reply(fdp, _blocking))
        r.by_path["/api/v1/lists"] = (200, _reply(fdp, _lists))
        C.check_stats(C.run(tt._fetch_stats(C.client(r), inst)), "TelltaleDNS")
    elif which == 1:
        inst.pending.clear()
        inst.ws_clients = {asyncio.Queue()}
        r.by_path["/api/v1/queries/stream"] = (200, _stream_bytes(fdp))
        C.run(tt._stream(C.client(r), inst))
        C.check(len(inst.pending) <= tt._MAX_PENDING, "pending over its bound")
        C.check(len(inst.recent) <= tt._MAX_RECENT, "recent over its bound")
        for e in inst.pending:
            C.check_event(e, hide)
        json.dumps(inst.pending)
    else:
        inst.recent.clear()
        for _ in range(fdp.ConsumeIntInRange(0, 4)):
            tt._take(inst, "query", C.body(fdp, _row(fdp)).decode("utf-8", "replace"))
        r.by_path["/api/v1/queries"] = (200, _reply(fdp, lambda f: {**_items(f, _row), "nextCursor": f.PickValueInList([None, "x", 5])}))

        async def fetch(http_client, domain):
            return await tt._scan(http_client, inst, domain)
        C.check_summary(C.run(sc._run(fetch, C.client(r), DOMAIN)), what="TelltaleDNS scan")


if __name__ == "__main__":
    C.main(test_one, "telltale")
