"""Time parsing: AdGuard's and Technitium's ISO times, Blocky's log times, and the banner's durations.

Rules: never raise, give a finite number or None, and, for a well-formed time, give the exact moment.
The exact moment comes from a separate reading (calendar.timegm plus the offset), not the app's parser.
AdGuard writes Go's time.RFC3339Nano in its own time zone (-08:00 with TZ=America/Los_Angeles, seen
on v1.0.0 2026-12-01): up to 9 fraction digits with trailing zeros dropped (no fraction
at all on a whole second), then Z or the server's offset."""
import calendar
import math
import re
import sys

import atheris

import _common as C

ag, tc, bl, banner = C.load("core.adguard", "core.technitium", "core.blocky", "core.banner")

ISO_WORDS = ("2026-11-23T05:00:00", ".5", ".123456789", "Z", "+00:00", "-07:00", "+05:30", "T", " ", ":", "-", "0",
             "9", ".", "\x00", "٠", "+", "24:00:00", "9999-12-31T23:59:59", "0001-01-01T00:00:00")


def junk(fdp):
    out = ""
    for _ in range(fdp.ConsumeIntInRange(0, 5)):
        out += ISO_WORDS[fdp.ConsumeIntInRange(0, len(ISO_WORDS) - 1)] if fdp.ConsumeBool() \
            else fdp.ConsumeUnicodeNoSurrogates(fdp.ConsumeIntInRange(0, 6))
    return out


def go_rfc3339nano(fdp, utc_only=False):
    """A time as Go prints it with RFC3339Nano, and its true Unix time (to the microsecond the app keeps).
    Years stop at 2037 so a float still resolves well under a microsecond (the tolerance is 0.5 us)."""
    y, mo, d = fdp.ConsumeIntInRange(1971, 2037), fdp.ConsumeIntInRange(1, 12), fdp.ConsumeIntInRange(1, 28)
    h, mi, s = fdp.ConsumeIntInRange(0, 23), fdp.ConsumeIntInRange(0, 59), fdp.ConsumeIntInRange(0, 59)
    nanos = fdp.ConsumeIntInRange(0, 999_999_999) if fdp.ConsumeBool() else 0
    frac = f"{nanos:09d}".rstrip("0")
    if utc_only or fdp.ConsumeIntInRange(0, 2):
        off_min, zone = 0, "Z"
    else:
        off_min = fdp.PickValueInList([-480, -420, -300, 60, 120, 330, 540, 600, 0])
        sign = "-" if off_min < 0 else "+"
        zone = f"{sign}{abs(off_min) // 60:02d}:{abs(off_min) % 60:02d}"
        if off_min == 0:
            zone = "Z"   # Go prints Z for UTC
    text = f"{y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:{s:02d}" + (f".{frac}" if frac else "") + zone
    true = calendar.timegm((y, mo, d, h, mi, s)) - off_min * 60 + int(f"{nanos:09d}"[:6]) / 1e6
    return text, true, zone


def test_one(data: bytes):
    fdp = atheris.FuzzedDataProvider(data)
    which = fdp.ConsumeIntInRange(0, 3)
    if which == 0:
        s = junk(fdp)
        a = ag._parse_time(s)
        C.check(isinstance(a, float) and math.isfinite(a), f"AdGuard time is {a!r}")
        t = tc._iso_time(s)
        C.check(t is None or (isinstance(t, float) and math.isfinite(t)), f"Technitium time is {t!r}")
        n = bl._naive_time(s)
        C.check(n is None or isinstance(n, int), f"Blocky time is {n!r}")
    elif which == 1:
        text, true, zone = go_rfc3339nano(fdp)
        got = ag._parse_time(text)
        C.check(abs(got - true) < 5e-7, f"AdGuard time {'with offset' if zone != 'Z' else 'in UTC'}: {text}")
    elif which == 2:
        # Technitium always sends UTC with Z (checked against 15.6.2 with TZ=America/Los_Angeles, 2026-12-01).
        text, true, zone = go_rfc3339nano(fdp, utc_only=True)
        got = tc._iso_time(text)
        C.check(got is not None and abs(got - true) < 5e-7,
                f"Technitium time {'with offset' if zone != 'Z' else 'in UTC'}: {text}")
        plain = text[:19].replace("T", " ")
        C.check(bl._naive_time(plain) == calendar.timegm(tuple(int(x) for x in re.split(r"[- :]", plain))),
                f"Blocky time: {plain}")
    else:
        sec = fdp.ConsumeFloatInRange(0, 1e7)
        out = banner.elapsed(sec)
        m = re.fullmatch(r"(\d+) s|(\d+) min(?: (\d+) s)?", out)
        C.check(m is not None, f"elapsed format is {out!r}")
        shown = int(m.group(1)) if m.group(1) else int(m.group(2)) * 60 + int(m.group(3) or 0)
        whole = int(round(sec))
        C.check(shown == whole if whole < 600 else 0 <= whole - shown < 60, f"elapsed value is {out!r} for {sec}")


if __name__ == "__main__":
    C.main(test_one, "times")
