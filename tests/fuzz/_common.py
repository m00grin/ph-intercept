"""Shared setup for the Atheris harnesses.

Every harness:
- loads the app code from PH_FUZZ_SRC (default: this checkout) under a
  fixed, fake environment: no real secret, address, or log folder is ever seen;
- builds ad-blocker replies from the fuzz input, served through httpx.MockTransport;
- checks the result against the rules from tests/test_properties.py.

Modes (FUZZ_MODE):
- "stop" (default): the first broken rule is a crash; libFuzzer saves the input.
  Used for the planted-bug proofs.
- "collect": a broken rule is recorded once per signature (input saved under
  tests/fuzz/crashes/<harness>/), and the run goes on. Used for the timed runs.
"""
import asyncio
import hashlib
import json
import math
import os
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = Path(os.environ.get("PH_FUZZ_SRC", HERE.parents[1])).resolve()
MODE = os.environ.get("FUZZ_MODE", "stop")
CRASH_DIR = Path(os.environ.get("FUZZ_CRASH_DIR", HERE / "crashes"))
SCRATCH = Path(tempfile.mkdtemp(prefix="ph-fuzz-", dir=os.environ.get("FUZZ_TMP") or None))

# Fake settings only. Hosts are .invalid (never resolvable), passwords are made up.
SAFE_ENV = {
    "PIHOLE_URL": "http://ph1.invalid/api", "PIHOLE_PASSWORD": "fuzz-not-a-secret",
    "PIHOLE2_URL": "http://ph2.invalid/api",
    "ADGUARD_URL": "http://ag1.invalid/control", "ADGUARD2_URL": "http://ag2.invalid/control",
    "TECHNITIUM_URL": "http://tc1.invalid", "TECHNITIUM_TOKEN": "fuzz-token",
    "BLOCKY_URL": "http://bl1.invalid", "BLOCKY_LOG_DIR": str(SCRATCH / "blocky1"),
    "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle",
    "LOG_LEVEL": "error", "PATH": "/usr/bin:/bin",
}


def setup_env(extra=None):
    os.environ.clear()
    os.environ.update(SAFE_ENV)
    os.environ.update(extra or {})
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))


def load(*names, instrument=True):
    """Import app modules with coverage instrumentation."""
    import importlib
    import atheris
    setup_env()
    if instrument:
        with atheris.instrument_imports(include=["core"]):
            mods = [importlib.import_module(n) for n in names]
    else:
        mods = [importlib.import_module(n) for n in names]
    for m in mods:
        assert str(SRC) in m.__file__, (m.__file__, SRC)
    return mods


# ── Findings ─────────────────────────────────────────────────────────────────

_seen: set = set()


class Broken(AssertionError):
    pass


def _signature(exc: BaseException) -> str:
    frames = traceback.extract_tb(exc.__traceback__)
    app = [f for f in frames if str(SRC) in f.filename] or frames
    where = f"{Path(app[-1].filename).name}:{app[-1].lineno}" if app else "?"
    # One signature per broken rule: "Pi-hole scan total is str" and "... is list" are one finding.
    first = str(exc).splitlines()[0].split(" is ")[0].split(":")[0][:80] if isinstance(exc, Broken) and str(exc) else ""
    return f"{type(exc).__name__} at {where}" + (f" [{first}]" if first else "")


def run_one(harness: str, data: bytes, fn):
    """Run fn(); in collect mode record a broken rule or crash once per signature."""
    if MODE == "stop":
        return fn()
    try:
        fn()
    except Exception as exc:  # noqa: BLE001  every escape is a finding
        sig = _signature(exc)
        if sig in _seen:
            return
        _seen.add(sig)
        out = CRASH_DIR / harness
        out.mkdir(parents=True, exist_ok=True)
        name = "finding-" + hashlib.sha1(sig.encode()).hexdigest()[:12]
        (out / name).write_bytes(data)
        (out / (name + ".txt")).write_text(sig + "\n\n" + "".join(traceback.format_exception(exc))[-4000:])
        print(f"\n#FINDING {harness} {name}: {sig}", file=sys.stderr, flush=True)


def check(cond, msg):
    if not cond:
        raise Broken(msg)


# ── JSON values from fuzz input ──────────────────────────────────────────────

def value(fdp, keys=(), words=(), depth=0, top_dict=False):
    """A JSON-like value. keys and words bias it toward the shapes a provider sends."""
    if top_dict:
        kind = 7
    else:
        kind = fdp.ConsumeIntInRange(0, 9 if depth < 3 else 5)
    if kind == 0:
        return None
    if kind == 1:
        return fdp.ConsumeBool()
    if kind == 2:
        return fdp.ConsumeIntInRange(-3, 3) if fdp.ConsumeBool() else fdp.ConsumeInt(8)
    if kind == 3:
        f = fdp.ConsumeRegularFloat()
        return f if fdp.ConsumeIntInRange(0, 15) else math.inf * (1 if fdp.ConsumeBool() else -1)
    if kind == 4 and words:
        return words[fdp.ConsumeIntInRange(0, len(words) - 1)]
    if kind in (4, 5):
        return fdp.ConsumeUnicodeNoSurrogates(fdp.ConsumeIntInRange(0, 24))
    if kind in (6, 8):
        return [value(fdp, keys, words, depth + 1) for _ in range(fdp.ConsumeIntInRange(0, 4))]
    d = {}
    for _ in range(fdp.ConsumeIntInRange(0, 6)):
        if keys and fdp.ConsumeIntInRange(0, 4):
            k = keys[fdp.ConsumeIntInRange(0, len(keys) - 1)]
        else:
            k = fdp.ConsumeUnicodeNoSurrogates(fdp.ConsumeIntInRange(0, 8))
        d[k] = value(fdp, keys, words, depth + 1)
    return d


def shaped(fdp, spec, keys=(), words=()):
    """A dict shaped like a real reply, as the Hypothesis strategies build them: each field of spec
    is mostly absent or one of its likely values (a callable is called with fdp), sometimes any value."""
    d = {}
    for k, likely in spec.items():
        r = fdp.ConsumeIntInRange(0, 7)
        if r == 0:
            continue
        if r == 7:
            d[k] = value(fdp, keys, words, depth=1)
        elif callable(likely):
            d[k] = likely(fdp)
        else:
            d[k] = likely[fdp.ConsumeIntInRange(0, len(likely) - 1)]
    if fdp.ConsumeIntInRange(0, 7) == 0:
        d[fdp.ConsumeUnicodeNoSurrogates(6)] = value(fdp, keys, words, depth=1)
    return d


def num(fdp):
    return fdp.ConsumeIntInRange(0, 10**7) if fdp.ConsumeIntInRange(0, 3) else fdp.ConsumeIntInRange(-3, 3)


def text(fdp):
    return fdp.ConsumeUnicodeNoSurrogates(fdp.ConsumeIntInRange(0, 16))


def body(fdp, v) -> bytes:
    """Serialise as an ad-blocker would. Infinity is written as 1e999, which is valid
    JSON that Python reads back as inf; NaN never appears (no JSON number gives it)."""
    if fdp.ConsumeIntInRange(0, 31) == 0:
        return fdp.ConsumeBytes(fdp.ConsumeIntInRange(0, 64))   # not JSON at all
    s = json.dumps(v, allow_nan=True).replace("-Infinity", "-1e999").replace("Infinity", "1e999")
    return s.encode()


# ── HTTP ─────────────────────────────────────────────────────────────────────

class Replies:
    """Per-path replies for httpx.MockTransport: replies[path_suffix] = (status, bytes)."""

    def __init__(self):
        self.by_path: dict[str, tuple[int, bytes]] = {}
        self.default = (404, b"{}")
        self.seen: list[str] = []

    def __call__(self, request):
        import httpx
        path = request.url.path
        self.seen.append(path)
        for suffix, (code, content) in sorted(self.by_path.items(), key=lambda kv: -len(kv[0])):
            if path.endswith(suffix) or suffix in path:
                return httpx.Response(code, content=content, headers={"content-type": "application/json"})
        code, content = self.default
        return httpx.Response(code, content=content)


def client(replies):
    import httpx
    return httpx.AsyncClient(transport=httpx.MockTransport(replies))


LOOP = asyncio.new_event_loop()


def run(coro):
    return LOOP.run_until_complete(coro)


# ── Shared rules (from tests/test_properties.py) ─────────────────────────────

EVENT_KEYS = {"domain", "status", "source", "client"}


def check_event(e, hide_client=False):
    if e is None:
        return
    check(set(e) == EVENT_KEYS, f"event keys {sorted(e)}")
    check(e["status"] in ("blocked", "allowed") and e["source"] in ("blocked", "cache", "upstream"), "event status")
    check((e["status"] == "blocked") == (e["source"] == "blocked"), "status and source disagree")
    check(isinstance(e["domain"], str) and e["domain"], f"event domain is {e['domain']!r}")
    check(isinstance(e["client"], str), f"event client type {type(e['client']).__name__}")
    # Ad-blocker modules pass the real client on; core.fanout is what hides it from a locked browser.
    import core.fanout as fanout
    fanout.HIDE_CLIENT = hide_client
    sent, = fanout.hidden([e])
    if hide_client:
        check(sent["client"] == "", "client shown with HIDE_CLIENT")
    check({**sent, "client": e["client"]} == e, "hiding the client changed something else")
    json.dumps(sent, allow_nan=False)


def json_ok(payload, what):
    """What Starlette's JSONResponse does: json.dumps(..., allow_nan=False). Anything it
    refuses is a server error for the browser."""
    try:
        json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise Broken(f"{what} not sendable as JSON: {exc}") from exc


STAT_NUMBERS = ("queries", "blocked", "no_error", "gravity", "percent", "block_timer")


_app = None


def _route_payload(s):
    """The provider's stats as the stats route sends them (app._stats_payload)."""
    global _app
    if _app is None:
        import importlib
        _app = importlib.import_module("app")
        assert str(SRC) in _app.__file__, _app.__file__
    return _app._stats_payload(s)


def check_stats(s, what):
    """What /api/pihole/stats hands the HUD: None, or numbers the HUD can draw.
    The provider may raise nothing; the route's payload must hold the rules."""
    if s is None:
        return
    check(isinstance(s, dict), f"{what} stats is {type(s).__name__}")
    s = _route_payload(s)
    json_ok(s, f"{what} stats")
    for k in STAT_NUMBERS:
        v = s.get(k)
        check(v is None or (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and math.isfinite(v)),
              f"{what} stats {k} is {type(v).__name__}")
    check(s.get("blocking") in (None, True, False), f"{what} stats blocking is {type(s.get('blocking')).__name__}")


def check_summary(out, recs_hint=None, what="scan"):
    """core.scan.summarize output, as the scan panel gets it."""
    check(isinstance(out, dict), f"{what} summary type")
    json_ok(out, f"{what} summary")
    if "error" in out:
        check(set(out) == {"error"} and isinstance(out["error"], str), f"{what} error shape")
        return
    q = out["queries"]
    check(q["blocked"] + q["cache"] + q["upstream"] <= q["sampled"], f"{what} kinds exceed sample")
    check(q["client_count"] <= q["sampled"], f"{what} client_count")
    check(q["reply_ms"] is None or (isinstance(q["reply_ms"], (int, float)) and q["reply_ms"] >= 0),
          f"{what} reply_ms {q['reply_ms']!r}")
    check(isinstance(q["total"], int) and not isinstance(q["total"], bool) and q["total"] >= 0,
          f"{what} total is {type(q['total']).__name__}")
    check(q["since"] is None or isinstance(q["since"], (int, float)), f"{what} since is {type(q['since']).__name__}")
    check(q["last"] is None or isinstance(q["last"], (int, float)), f"{what} last is {type(q['last']).__name__}")
    for key, top in (("upstreams", 3), ("cnames", 3), ("clients", 4)):
        check(len(q[key]) <= top, f"{what} {key} over {top}")
        for name, n in q[key]:
            check(isinstance(name, str) and name, f"{what} {key} name is {type(name).__name__}")
    for m in out["matches"]:
        for k in ("label", "url", "pattern", "comment", "note", "cname"):
            check(isinstance(m[k], str), f"{what} match {k} is {type(m[k]).__name__}")


def main(test_one, harness):
    import atheris
    atheris.Setup(sys.argv, lambda data: run_one(harness, data, lambda: test_one(data)))
    atheris.Fuzz()
