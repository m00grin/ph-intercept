"""AdGuard Home: stats, the live query feed, and the scan panel, from fuzzed API replies."""
import sys

import atheris
import httpx

import _common as C

ag, sc = C.load("core.adguard", "core.scan")

KEYS = ("num_dns_queries", "num_blocked_filtering", "num_replaced_safebrowsing", "num_replaced_parental",
        "num_replaced_safesearch", "filters", "whitelist_filters", "rules_count", "protection_enabled",
        "protection_disabled_duration", "data", "time", "question", "name", "reason", "cached", "client",
        "client_info", "elapsedMs", "upstream", "rules", "filter_list_id", "text", "id", "url", "service_name")
DOMAIN = "ads.example"
WORDS = (DOMAIN, DOMAIN + ".", "ADS.Example", "2026-11-23T05:00:00.5Z", "2026-11-23T05:00:01Z", "FilteredBlackList",
         "FilteredSafeBrowsing", "FilteredBlockedService", "NotFilteredWhiteList", "NotFilteredNotFound",
         "@@||ads.example^", "||ads.example^", "1.2.3.4", "pc", "12.5", "https://list.invalid/x.txt")


class NoAuth(httpx.Auth):
    def auth_flow(self, request):
        yield request


AUTH = NoAuth()
TIMES = ["2026-11-23T05:00:00.5Z", "2026-11-23T05:00:01.25Z", "2026-11-23T05:00:02Z", "2026-11-23T06:00:00.5+01:00", ""]


def _row(fdp, name=None):
    return C.shaped(fdp, {
        "time": TIMES, "question": lambda f: C.shaped(f, {"name": [name or DOMAIN, "a.example", ""]}),
        "reason": ["FilteredBlackList", "FilteredSafeBrowsing", "FilteredBlockedService", "NotFilteredNotFound",
                   "NotFilteredWhiteList", ""],
        "cached": [True, False], "client": ["10.0.0.2", ""], "elapsedMs": ["12.5", "x", 3, None],
        "client_info": lambda f: C.shaped(f, {"name": ["pc", "", None]}), "upstream": ["1.1.1.1:53", ""],
        "rules": lambda f: [C.shaped(f, {"filter_list_id": [0, 1, 2, None], "text": ["||ads.example^", "@@||ads.example^"]})
                            for _ in range(f.ConsumeIntInRange(0, 2))],
    }, KEYS, WORDS)
BASE = "http://ag1.invalid/control"


def test_one(data: bytes):
    fdp = atheris.FuzzedDataProvider(data)
    hide = fdp.ConsumeBool()
    ag.HIDE_CLIENT = hide
    r = C.Replies()
    which = fdp.ConsumeIntInRange(0, 2)
    if which == 0:
        stats = C.shaped(fdp, {k: C.num for k in KEYS[:5]}, KEYS, WORDS)
        status = C.shaped(fdp, {"protection_enabled": [True, False], "protection_disabled_duration": C.num}, KEYS, WORDS)
        filtering = C.shaped(fdp, {"filters": lambda f: [C.shaped(f, {"rules_count": C.num, "id": [1, 2]})
                                                       for _ in range(f.ConsumeIntInRange(0, 3))]}, KEYS, WORDS)
        for p, v in (("/stats", stats), ("/status", status), ("/filtering/status", filtering)):
            r.by_path[p] = (200, C.body(fdp, v))
        C.check_stats(C.run(ag._fetch_stats(C.client(r), BASE, AUTH)), "AdGuard")
    elif which == 1:
        rows = [_row(fdp) if fdp.ConsumeIntInRange(0, 7) else C.value(fdp, KEYS, WORDS)
                for _ in range(fdp.ConsumeIntInRange(0, 25))]
        r.by_path["/querylog"] = (200, C.body(fdp, {"data": rows}))
        wm = fdp.PickValueInList([0.0, 1e-9, 1.0, 1.8e9])
        try:
            new_wm, events = C.run(ag._poll_tick(C.client(r), BASE, AUTH, wm))
        except Exception:
            return   # query_poller logs a failed tick and tries again; the rule is about what gets sent
        C.check(isinstance(new_wm, float), f"watermark is {type(new_wm).__name__}")
        C.check(events is None or len(events) <= 20, "over 20 events in one tick")
        for e in events or []:
            C.check_event(e, hide)
    else:
        rows = []
        for _ in range(fdp.ConsumeIntInRange(0, 12)):
            row = _row(fdp) if fdp.ConsumeIntInRange(0, 7) else C.value(fdp, KEYS, WORDS, top_dict=True)
            if isinstance(row, dict) and fdp.ConsumeIntInRange(0, 3):
                row["question"] = {"name": fdp.PickValueInList([DOMAIN, DOMAIN + ".", "ADS.example"])}
            rows.append(row)
        log = C.value(fdp, KEYS, WORDS, top_dict=True)
        if isinstance(log, dict) and fdp.ConsumeIntInRange(0, 3):
            log["data"] = rows
        r.by_path["/querylog"] = (200, C.body(fdp, log))
        r.by_path["/filtering/check_host"] = (fdp.PickValueInList([200, 200, 500]),
                                              C.body(fdp, C.value(fdp, KEYS, WORDS, top_dict=True)))
        r.by_path["/filtering/status"] = (fdp.PickValueInList([200, 200, 500]),
                                          C.body(fdp, C.value(fdp, KEYS, WORDS, top_dict=True)))

        async def fetch(http_client, domain):
            return await ag._scan(http_client, BASE, AUTH, domain)
        C.check_summary(C.run(sc._run(fetch, C.client(r), DOMAIN)), what="AdGuard scan")


if __name__ == "__main__":
    C.main(test_one, "adguard")
