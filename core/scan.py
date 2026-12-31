"""Target scan: what one ad-blocker knows about one domain, for the click-a-ship panel.

Each provider module returns raw facts through scan()/scan_p2() in one shape:
    {"records": [Record...], "total": int | None, "more": bool, "since": float | None,
     "matches": [Match...]} or {"error": str}
Record: {"t": unix time, "kind": "blocked" | "cache" | "upstream",
         "client": str, "upstream": str, "ms": float | None, "cname": str}
Match:  {"allow": bool, "mine": bool, "label": str, "url": str, "pattern": str,
         "comment": str, "note": str, "cname": str}   (missing keys mean empty;
         cname is set when the list entry matched the domain's CNAME target)
This module validates the request, shares one lookup between tabs for a few
seconds, summarises, and strips what HIDE_DOMAIN / HIDE_CLIENT keep private.
"""

import asyncio
import copy
import math
import re
import time

from .config import HIDE_CLIENT, HIDE_DOMAIN
from .redact import real_domain

SAMPLE = 200          # newest queries fetched per scan
TTL = 5.0             # seconds one lookup is shared between tabs and repeat clicks
_MAX_CACHED = 64
_DOMAIN_RE = re.compile(r"^[A-Za-z0-9_.-]{1,253}$")
_TOKEN_RE = re.compile(r"^[0-9a-f]{16}$")

_cache: dict[tuple[int, str], tuple[float, asyncio.Future]] = {}
_gate = asyncio.Semaphore(4)   # scans reaching the ad-blockers at once, across both sides


def resolve(raw: str, admin: bool = False) -> str | None:
    """The real domain for a request, or None. With HIDE_DOMAIN a locked browser only
    holds opaque tokens, so the token is looked up instead."""
    raw = (raw or "").strip()
    if HIDE_DOMAIN and not admin:
        return real_domain(raw) if _TOKEN_RE.match(raw) else None
    if HIDE_DOMAIN and _TOKEN_RE.match(raw):
        return real_domain(raw) or raw      # unlocked while a ship named by its token was still on screen
    return raw if _DOMAIN_RE.match(raw) else None


def _number(v) -> bool:
    """A real, finite number: what the page can show and JSON can carry."""
    if isinstance(v, bool):
        return False
    return isinstance(v, int) or (isinstance(v, float) and math.isfinite(v))


def _mean(ms: list) -> float | None:
    """Average reply time, or None: even divided first, values near the float limit can round to inf."""
    avg = sum(m / len(ms) for m in ms) if ms else None
    return round(avg, 2) if avg is not None and math.isfinite(avg) else None


def _text(v) -> str:
    return v if isinstance(v, str) else ""


def _tally(values, top: int) -> list[list]:
    counts: dict = {}
    for v in values:
        if isinstance(v, str) and v:
            counts[v] = counts.get(v, 0) + 1
    return [[k, n] for k, n in sorted(counts.items(), key=lambda kv: -kv[1])[:top]]


def summarize(raw: dict) -> dict:
    if raw.get("error"):
        return {"error": raw["error"]}
    # Providers pass the ad-blocker's values through; anything that isn't the documented
    # type is dropped here, once for all of them, so the panel and JSON never see it.
    recs = raw.get("records") or []
    times = [r["t"] for r in recs if _number(r.get("t")) and r["t"]]
    # The upstream's speed: answers from the cache take microseconds and would hide it.
    ms = [r["ms"] for r in recs if r.get("kind") == "upstream" and _number(r.get("ms")) and r["ms"] >= 0]
    kinds = [r.get("kind") for r in recs]
    clients = [_text(r.get("client")) for r in recs]
    total = raw.get("total")
    if not (_number(total) and isinstance(total, int) and total >= 0):
        total = None
    since = raw.get("since") if _number(raw.get("since")) else None
    out = {
        "queries": {
            "total": len(recs) if total is None else total,
            "more": bool(raw.get("more")),
            "since": since,
            "sampled": len(recs),
            "blocked": kinds.count("blocked"),
            "cache": kinds.count("cache"),
            "upstream": kinds.count("upstream"),
            "last": max(times) if times else None,
            "upstreams": _tally([r.get("upstream") for r in recs], 3),
            "reply_ms": _mean(ms),
            "cnames": _tally([r.get("cname") for r in recs], 3),
            "clients": _tally(clients, 4),
            "client_count": len({c for c in clients if c}),
        },
        "matches": [{k: _text(m.get(k)) for k in ("label", "url", "pattern", "comment", "note", "cname")}
                    | {"allow": bool(m.get("allow")), "mine": bool(m.get("mine"))}
                    for m in raw.get("matches") or []],
    }
    return out


def view(result: dict, admin: bool = False) -> dict:
    """A scan as this browser may see it. The cache keeps the full result, shared by every tab,
    so each reply is a copy with HIDE_CLIENT / HIDE_DOMAIN applied unless ADMIN_KEY unlocked it."""
    if admin or result.get("error") or not (HIDE_CLIENT or HIDE_DOMAIN):
        return result
    return redact(copy.deepcopy(result))


def redact(out: dict) -> dict:
    q = out.get("queries") or {}
    if HIDE_CLIENT:
        q["clients"] = []
    if HIDE_DOMAIN:
        q["cnames"] = []
        for m in out.get("matches", []):
            m["pattern"] = ""
            m["comment"] = ""
            m["cname"] = ""
        out["hidden"] = True
    return out


async def scan(slot: int, fetch, http_client, raw_domain: str, admin: bool = False) -> dict:
    """fetch is the side's provider scan op: async (http_client, domain) -> raw dict.
    The result is the full one; pass it through view() before it goes to a browser."""
    domain = resolve(raw_domain, admin)
    if domain is None:
        return {"error": "target no longer tracked" if HIDE_DOMAIN and not admin else "bad domain"}
    now = time.monotonic()
    key = (slot, domain.lower())
    hit = _cache.get(key)
    if hit and hit[0] > now:
        return await asyncio.shield(hit[1])
    if len(_cache) >= _MAX_CACHED:
        for k in [k for k, (exp, f) in _cache.items() if exp <= now and f.done()]:
            del _cache[k]
    fut = asyncio.ensure_future(_run(fetch, http_client, domain))
    _cache[key] = (now + TTL, fut)
    result = await asyncio.shield(fut)
    if result.get("error") and _cache.get(key, (0, None))[1] is fut:
        del _cache[key]   # a failure is shared with tabs already waiting, never kept for retries
    return result


async def _run(fetch, http_client, domain: str) -> dict:
    async with _gate:
        try:
            raw = await fetch(http_client, domain)
        except Exception:
            raw = {"error": "scan failed"}
    return summarize(raw or {"error": "no answer"})
