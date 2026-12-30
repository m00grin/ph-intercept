"""Blocky: stats from its REST API, and one query-log row at a time."""
import sys

import atheris

import _common as C

bl, = C.load("core.blocky")

KEYS = ("enabled", "autoEnableInSec", "disabledGroups", "summary", "queries", "blocked", "lists", "denylist",
        "allowlist", "ads", "malware")
WORDS = ("ads", "default", "true", "false")
inst = bl._Instance("Blocky", "BLOCKY", "http://bl1.invalid", str(C.SCRATCH / "nolog"), slot=1)


def test_one(data: bytes):
    fdp = atheris.FuzzedDataProvider(data)
    hide = fdp.ConsumeBool()
    bl.HIDE_CLIENT = hide
    if fdp.ConsumeBool():
        r = C.Replies()
        status = C.shaped(fdp, {"enabled": [True, False], "autoEnableInSec": [0, 30, 2.5, -1],
                                "disabledGroups": [["ads"], []]}, KEYS, WORDS)
        stats = C.shaped(fdp, {"summary": lambda f: C.shaped(f, {"queries": C.num, "blocked": C.num}),
                               "lists": lambda f: C.shaped(f, {"denylist": lambda g: C.shaped(g, {"ads": C.num, "malware": C.num})})},
                         KEYS, WORDS)
        r.by_path["/api/blocking/status"] = (fdp.PickValueInList([200, 200, 200, 500]), C.body(fdp, status))
        r.by_path["/api/stats"] = (fdp.PickValueInList([200, 200, 200, 503]), C.body(fdp, stats))
        C.check_stats(C.run(bl._fetch_stats(C.client(r), inst)), "Blocky")
    else:
        line = fdp.ConsumeBytes(fdp.ConsumeIntInRange(0, 300))
        row = bl._row(line)
        C.check(row is None or len(row) >= bl._MIN_COLS, "short row accepted")
        if row is not None:
            C.check_event(bl._row_to_event(row, inst), hide)


if __name__ == "__main__":
    C.main(test_one, "blocky")
