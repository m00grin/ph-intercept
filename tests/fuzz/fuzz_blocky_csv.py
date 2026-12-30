"""Blocky's CSV query log as files: the live tail across two writes, and the scan panel's file search."""
import os
import sys

import atheris

import _common as C

bl, sc = C.load("core.blocky", "core.scan")

DOMAIN = "ads.example"
COLS = (
    ("2026-11-23 05:00:00", "2026-11-23 05:00:01", "9999-12-31 23:59:59", "0000-00-00 00:00:00", ""),
    ("10.0.0.1", "0.0.0.0", "::", "none", ""),
    ("pc", "pc; laptop", "none", ""),
    ("12", "0", "-1", "nan", "inf", "1e999", "x"),
    ("BLOCKED (ads)", "BLOCKED IP (ads,malware)", "BLOCKED (ads.example)", "RESOLVED (tcp+udp:1.1.1.1)",
     "RESOLVED (9.9.9.9)", "CACHED", ""),
    (DOMAIN + ".", "ADS.EXAMPLE.", "other.example.", ""),
    ("A", "AAAA"),
    ("NOERROR", "NXDOMAIN"),
    ("BLOCKED", "REBIND", "CACHED", "RESOLVED", "CONDITIONAL", ""),
    ("1.2.3.4", ""),
)


def line(fdp) -> bytes:
    if fdp.ConsumeIntInRange(0, 5) == 0:
        return fdp.ConsumeBytes(fdp.ConsumeIntInRange(0, 80))
    n = fdp.ConsumeIntInRange(7, 11)
    cols = []
    for i in range(n):
        opts = COLS[i] if i < len(COLS) else ("x",)
        if fdp.ConsumeIntInRange(0, 7):
            cols.append(opts[fdp.ConsumeIntInRange(0, len(opts) - 1)])
        else:
            cols.append(fdp.ConsumeUnicodeNoSurrogates(fdp.ConsumeIntInRange(0, 12)))
    return "\t".join(cols).encode("utf-8", "surrogatepass")


def content(fdp) -> bytes:
    out = b""
    for _ in range(fdp.ConsumeIntInRange(0, 30)):
        out += line(fdp) + fdp.PickValueInList([b"\n", b"\n", b"\n", b"\r\n", b""])
    return out


def complete_lines(data: bytes) -> list[bytes]:
    """Independent model: what a tail must deliver, every line ended by a newline."""
    parts = data.split(b"\n")
    return parts[:-1]


log_dir = C.SCRATCH / "blocky1"
log_dir.mkdir(exist_ok=True)
LOG = log_dir / "2026-11-23_ALL.log"
OLD = log_dir / "2026-11-22_ALL.log"
inst = bl._Instance("Blocky", "BLOCKY", "http://bl1.invalid", str(log_dir), slot=1)


def test_one(data: bytes):
    fdp = atheris.FuzzedDataProvider(data)
    hide = fdp.ConsumeBool()
    bl.HIDE_CLIENT = hide
    for p in (LOG, OLD):
        p.unlink(missing_ok=True)
    if fdp.ConsumeBool():
        # Live tail: connected while no log existed, so the first file is read from its start.
        bl._reset(inst)
        inst.from_empty, inst.warm, inst.path, inst.last_scan = True, False, None, 0.0
        C.check(bl._fetch_events(inst) == [], "events from no log")
        first, second = content(fdp), content(fdp)
        LOG.write_bytes(first)
        inst.last_scan = 0.0
        got1 = bl._fetch_events(inst)
        with open(LOG, "ab") as f:
            f.write(second)
        got2 = bl._fetch_events(inst)
        lines1 = complete_lines(first)
        lines2 = complete_lines(first + second)[len(lines1):]
        for got, lines in ((got1, lines1), (got2, lines2)):
            want = sum(1 for ln in lines if bl._row(ln) is not None)
            C.check(len(got) == min(want, bl._MAX_EVENTS), f"tail count is {len(got)}, log has {want} rows")
            for e in got:
                C.check_event(e, hide)
    else:
        if fdp.ConsumeBool():
            OLD.write_bytes(content(fdp))
            os.utime(OLD, (1_700_000_000, 1_700_000_000))
        LOG.write_bytes(content(fdp))
        raw = bl._scan_files(inst, DOMAIN)
        C.check(isinstance(raw, dict), "scan result type")
        for m in raw.get("matches", []):
            C.check("." not in m["label"].removeprefix("Denylist group: "), "a domain echoed from the reason text")
        C.check(len(raw.get("records", [])) <= sc.SAMPLE, "over SAMPLE records")
        C.check_summary(sc.summarize(raw), what="Blocky scan")


if __name__ == "__main__":
    C.main(test_one, "blocky_csv")
