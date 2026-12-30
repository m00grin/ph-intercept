"""The scan summary on its own: core.scan.summarize and resolve, with the Hypothesis rule from
tests/test_properties.py (test_scan_summary_is_consistent) as the oracle, over the record shapes the
module docstring promises (and a few it doesn't)."""
import sys

import atheris

import _common as C

sc, rd = C.load("core.scan", "core.redact")

WORDS = ["a", "b", "c", "d", "1.1.1.1", "pc", "cdn.example"]


def record(fdp):
    r = {}
    if fdp.ConsumeIntInRange(0, 4):
        r["t"] = fdp.PickValueInList([None, 0, 1.7e9]) if fdp.ConsumeBool() else fdp.ConsumeFloatInRange(0, 2e9)
    if fdp.ConsumeIntInRange(0, 4):
        r["kind"] = fdp.PickValueInList(["blocked", "cache", "upstream", "x"])
    for k in ("client", "upstream", "cname"):
        if fdp.ConsumeIntInRange(0, 3):
            r[k] = fdp.PickValueInList(WORDS) if fdp.ConsumeBool() else fdp.ConsumeUnicodeNoSurrogates(6)
    if fdp.ConsumeIntInRange(0, 3):
        r["ms"] = fdp.PickValueInList([None, "1", -1.0]) if fdp.ConsumeIntInRange(0, 3) == 0 \
            else fdp.ConsumeFloatInRange(-10, 1e5)
    return r


def test_one(data: bytes):
    fdp = atheris.FuzzedDataProvider(data)
    hide_client, hide_domain = fdp.ConsumeBool(), fdp.ConsumeBool()
    sc.HIDE_CLIENT, sc.HIDE_DOMAIN, rd.HIDE_DOMAIN = hide_client, hide_domain, hide_domain
    recs = [record(fdp) for _ in range(fdp.ConsumeIntInRange(0, 40))]
    total = None if fdp.ConsumeBool() else fdp.ConsumeIntInRange(0, 10**6)
    matches = [{"pattern": fdp.ConsumeUnicodeNoSurrogates(8), "cname": "c", "comment": "x",
                "allow": fdp.ConsumeBool(), "label": fdp.PickValueInList(["", "List", None])}
               for _ in range(fdp.ConsumeIntInRange(0, 3))]
    out = sc.summarize({"records": recs, "total": total, "matches": matches, "more": fdp.ConsumeBool()})
    out = sc.view(out)   # what a locked browser gets
    C.check_summary(out)
    q = out["queries"]
    C.check(q["sampled"] == len(recs) and q["total"] == (len(recs) if total is None else total), "totals")
    distinct = lambda key: len({r.get(key) for r in recs if r.get(key)})
    C.check(len(q["clients"]) == (0 if hide_client else min(4, distinct("client"))), "client tally")
    C.check(len(q["upstreams"]) == min(3, distinct("upstream")), "upstream tally")
    C.check(len(q["cnames"]) == (0 if hide_domain else min(3, distinct("cname"))), "cname tally")
    good = [r["ms"] for r in recs if r.get("kind") == "upstream" and isinstance(r.get("ms"), (int, float)) and r["ms"] >= 0]
    if good:
        C.check(min(good) - 0.01 <= q["reply_ms"] <= max(good) + 0.01, "reply_ms outside the replies")
    else:
        C.check(q["reply_ms"] is None, "reply_ms without replies")
    for key in ("clients", "upstreams", "cnames"):
        counts = [n for _, n in q[key]]
        C.check(counts == sorted(counts, reverse=True), f"{key} not busiest first")
    if hide_domain:
        C.check(out.get("hidden") is True and all(m["pattern"] == m["comment"] == m["cname"] == ""
                                                  for m in out["matches"]), "HIDE_DOMAIN leaks a match")
    # resolve(): the only way a browser's text reaches an ad-blocker query
    raw = fdp.ConsumeUnicodeNoSurrogates(fdp.ConsumeIntInRange(0, 300))
    d = sc.resolve(raw)
    if d is not None and not hide_domain:
        C.check(sc._DOMAIN_RE.fullmatch(d) is not None, f"resolve passed is {d!r}")
        C.check(all(c.isascii() and (c.isalnum() or c in "_.-") for c in d) and len(d) <= 253,
                f"resolve passed is {d!r}")


if __name__ == "__main__":
    C.main(test_one, "scan_summary")
