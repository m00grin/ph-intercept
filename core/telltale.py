"""TelltaleDNS provider.

Everything goes through TelltaleDNS's REST API (/api/v1, OpenAPI at
/api/v1/openapi.json) with an API token sent as a Bearer header. Live queries
come from its Server-Sent Events stream (/api/v1/queries/stream), which delivers
each query as it happens; the paged query log trails by about 10 seconds because it
is written in batches. The stream is only held open while a browser is watching.
"""

import asyncio
import json
import logging
import math
import time
from collections import deque
from datetime import datetime

import httpx

from .config import (
    p2_name, p2_name_cap,
    TELLTALE_BASE, TELLTALE_TOKEN, TELLTALE2_BASE, TELLTALE2_TOKEN,
    HIDE_CLIENT, P2_PLACEHOLDER, env_prefix, ignore_patterns,
)
from .notice import clear, unreachable, warn_once
from .redact import public_domain
from .settings import display_url

logger = logging.getLogger("ph-intercept")

_FLUSH_S = 0.5             # events reach the browsers in batches this often, like the polled providers
_BURST = 20                # newest events kept per batch
_STREAM_RATE = 50          # events per second the server sends us at most; it reports what it skipped
_MAX_EVENT_BYTES = 64 * 1024
_MAX_PENDING = 200
# TelltaleDNS writes its query log about every 10 s, so a scan right after a ship appears wouldn't
# find it there. The stream has it at once, so scans add the last rows it sent.
_RECENT_S = 30.0
_MAX_RECENT = 1000
_RECENT_KEYS = ("status", "time", "tsUnixMicros", "client", "clientName", "totalMs", "upstream", "list", "rule")
_RETRY_FIRST, _RETRY_MAX = 1.0, 30.0
_HEALTHY_STREAM_S = 5.0    # a stream open this long resets the back-off
_GRAVITY_TTL = 60.0        # list sizes change at most a few times a day
_GRAVITY_RETRY = 10.0      # after a failed read
_MAX_PAUSE_MIN = 1440      # TelltaleDNS pauses for 1 minute to 1 day, then resumes by itself
# The server sends a comment every 15 s on a quiet stream, so 40 s without a byte means it's gone.
_STREAM_TIMEOUT = httpx.Timeout(connect=5.0, read=40.0, write=5.0, pool=5.0)

_CACHE_STATUSES = frozenset(["cached", "stale", "refreshed"])
_UNANSWERED = frozenset(["dropped", "drilled"])   # nothing was sent back: not a ship


class _Instance:
    def __init__(self, label: str, env: str, base: str, token: str, slot: int = 1):
        self.label = label
        self.env = env
        self.slot = slot
        self.base = base
        self.token = token
        self.ignore_domains, self.ignore_clients = ignore_patterns("telltale", slot)
        self.ws_clients: set = set()
        self.pending: list[dict] = []
        self.recent: deque[tuple[float, str, dict]] = deque(maxlen=_MAX_RECENT)
        self.retry_delay = _RETRY_FIRST
        self.retry_at = 0.0
        self.gravity: int | None = None
        self.gravity_at = float("-inf")
        self.last_error: str | None = None


_p1 = _Instance("TelltaleDNS", env_prefix("TELLTALE", 1), TELLTALE_BASE, TELLTALE_TOKEN, slot=1)
_p2 = _Instance("TelltaleDNS 2", env_prefix("TELLTALE", 2), TELLTALE2_BASE, TELLTALE2_TOKEN, slot=2)


# ── API calls ────────────────────────────────────────────────────────────────

def _headers(inst: _Instance) -> dict:
    return {"Authorization": f"Bearer {inst.token}", "Accept": "application/json"}


def _problem(inst: _Instance, code: str, exc: BaseException | None = None) -> None:
    inst.last_error = code
    hints = {
        "token_missing": f"set {inst.env}_TOKEN to an API token (TelltaleDNS: Settings, API tokens)",
        "unauthorized": f"token rejected. Check {inst.env}_TOKEN",
        "forbidden": (f"the token can only read. To use the blocking controls, make a token with "
                      f"the write scope and put it in {inst.env}_TOKEN"),
        "unreachable": unreachable("", display_url(inst.base), inst.env, exc)[2:],
    }
    # A read-only token isn't a connection problem, so a later good read mustn't report it fixed.
    key = f"{inst.label} controls" if code == "forbidden" else inst.label
    warn_once(key, f"{inst.label}: " + hints.get(code, f"API answered {code}"))


async def _call(http_client: httpx.AsyncClient, inst: _Instance, method: str, path: str,
                params: dict | None = None, body: dict | None = None, timeout: float = 5.0) -> dict | None:
    """One API call. The parsed JSON object, or None after logging what went wrong."""
    if not inst.base:
        inst.last_error = "url_missing"
        return None
    if not inst.token:
        _problem(inst, "token_missing")
        return None
    try:
        resp = await http_client.request(method, f"{inst.base}/api/v1/{path}", params=params, json=body,
                                         headers=_headers(inst), timeout=timeout)
    except Exception as exc:
        logger.debug("TelltaleDNS call failed: %s", path, exc_info=True)
        _problem(inst, "unreachable", exc)
        return None
    if resp.status_code == 401:
        _problem(inst, "unauthorized")
        return None
    if resp.status_code == 403:
        _problem(inst, "forbidden")
        return None
    try:
        data = resp.json()
    except Exception:
        data = None
    if resp.status_code >= 400 or not isinstance(data, dict):
        detail = data.get("detail") if isinstance(data, dict) else None
        _problem(inst, f"{resp.status_code}" + (f" ({str(detail)[:120]})" if detail else ""))
        return None
    inst.last_error = None
    clear(inst.label)
    return data


def _items(data: dict | None) -> list[dict]:
    items = (data or {}).get("items")
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def _int(v) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


# ── Stats ────────────────────────────────────────────────────────────────────

def _blocking_state(data: dict | None) -> tuple[bool | None, int | None]:
    """(blocking, seconds left) from GET /blocking. A pause for one group doesn't
    count: everyone else is still blocked. None when the call failed."""
    if data is None:
        return None, None
    left: list[int] = []
    for node in _items(data):
        pauses = node.get("pauses")
        for pause in pauses if isinstance(pauses, list) else []:
            if isinstance(pause, dict) and pause.get("group") is None:
                left.append(_int(pause.get("secondsLeft")))
    if not left:
        return True, None
    return False, max(left) or None


async def _gravity(http_client: httpx.AsyncClient, inst: _Instance) -> int | None:
    if time.monotonic() - inst.gravity_at < _GRAVITY_TTL:
        return inst.gravity
    data = await _call(http_client, inst, "GET", "lists")
    if data is not None:
        inst.gravity = sum(_int(x.get("entries")) for x in _items(data)
                           if x.get("enabled") is not False and x.get("kind", "block") != "allow")
        inst.gravity_at = time.monotonic()
    else:
        inst.gravity_at = time.monotonic() - _GRAVITY_TTL + _GRAVITY_RETRY
    return inst.gravity


async def _fetch_stats(http_client: httpx.AsyncClient, inst: _Instance) -> dict | None:
    try:
        # The summary first: when it fails the other two would too, and a failing
        # server mustn't get three requests a second instead of one.
        summary = await _call(http_client, inst, "GET", "stats/summary", {"from": "-24h"})
        if summary is None:
            return None
        blocking, gravity = await asyncio.gather(_call(http_client, inst, "GET", "blocking"),
                                                 _gravity(http_client, inst))
        queries, blocked = _int(summary.get("queries")), _int(summary.get("blocked"))
        on, left = _blocking_state(blocking)
        return {
            "queries": queries,
            "blocked": blocked,
            "percent": round(blocked / queries * 100, 1) if queries else 0.0,
            "gravity": gravity or 0,
            "blocking": on,
            "block_timer": left,
        }
    except Exception:
        logger.exception("TelltaleDNS stats failed")
        return None


# ── Blocking control ─────────────────────────────────────────────────────────

async def _set_blocking(http_client: httpx.AsyncClient, inst: _Instance, enable: bool, timer: int | None) -> dict:
    if enable:
        data = await _call(http_client, inst, "POST", "blocking/resume", body={})
        return {"error": "api request failed"} if data is None else {"blocking": True}
    # TelltaleDNS turns blocking back on by itself; a pause without a timer is its longest, a day.
    minutes = _MAX_PAUSE_MIN if not timer or timer <= 0 else min(_MAX_PAUSE_MIN, max(1, math.ceil(timer / 60)))
    data = await _call(http_client, inst, "POST", "blocking/pause", body={"minutes": minutes})
    if data is None:
        return {"error": "api request failed"}
    _, left = _blocking_state(data)
    return {"blocking": False, "block_timer": left or minutes * 60}


async def _refresh_lists(http_client: httpx.AsyncClient, inst: _Instance) -> dict:
    data = await _call(http_client, inst, "GET", "lists")
    if data is None:
        return {"error": "api request failed"}
    names = [x["name"] for x in _items(data) if isinstance(x.get("name"), str) and x.get("enabled") is not False]
    results = await asyncio.gather(*(
        _call(http_client, inst, "POST", f"lists/{_path_part(n)}/refresh", timeout=30.0) for n in names[:32]
    ))
    inst.gravity_at = float("-inf")
    if any(r is None or r.get("ok") is False for r in results):
        return {"error": "api request failed"}
    return {"ok": True}


def _path_part(name: str) -> str:
    from urllib.parse import quote
    return quote(name, safe="")


# ── Live queries -> events ───────────────────────────────────────────────────

def _client_label(row: dict) -> str:
    name, ip = row.get("clientName"), row.get("client")
    return name if isinstance(name, str) and name else (ip if isinstance(ip, str) else "")


def _source(status: str) -> str:
    if status == "blocked":
        return "blocked"
    if status in _CACHE_STATUSES:
        return "cache"
    return "upstream"


def _row_to_event(row: dict, inst: _Instance | None = None) -> dict | None:
    inst = inst or _p1
    status = row.get("status")
    if not isinstance(status, str) or status in _UNANSWERED:
        return None
    name = row.get("name")
    domain = name.rstrip(".") if isinstance(name, str) and name.strip(".") else "unknown"
    if inst.ignore_domains and any(p.search(domain) for p in inst.ignore_domains):
        return None
    ip = row.get("client") if isinstance(row.get("client"), str) else ""
    label = _client_label(row)
    if inst.ignore_clients and any(p.search(c) for p in inst.ignore_clients for c in {ip, label} if c):
        return None
    source = _source(status)
    return {
        "domain": public_domain(domain),
        "status": "blocked" if source == "blocked" else "allowed",
        "source": source,
        "client": "" if HIDE_CLIENT else label,
    }


def _row_id(row: dict) -> str:
    return repr((row.get("tsUnixMicros"), row.get("client")))


def _remember(inst: _Instance, row: dict) -> None:
    name = row.get("name")
    if not isinstance(name, str) or len(name) > 254 or not _int(row.get("tsUnixMicros")):
        return
    kept = {k: v for k in _RECENT_KEYS if isinstance(v := row.get(k), (str, int, float)) and len(str(v)) <= 256}
    inst.recent.append((time.monotonic(), name.rstrip(".").lower(), kept))


def _not_logged_yet(inst: _Instance, domain: str, logged: list[dict]) -> list[dict]:
    """This domain's rows from the live stream that the query log doesn't have yet, newest first."""
    since, name, seen = time.monotonic() - _RECENT_S, domain.rstrip(".").lower(), {_row_id(r) for r in logged}
    return [row for at, n, row in reversed(inst.recent) if at >= since and n == name and _row_id(row) not in seen]


def _take(inst: _Instance, event: str, data: str) -> None:
    if event != "query" or not data:
        return
    try:
        row = json.loads(data)
    except ValueError:
        return
    if not isinstance(row, dict):
        return
    _remember(inst, row)
    ev = _row_to_event(row, inst)
    if ev:
        inst.pending.append(ev)
        if len(inst.pending) > _MAX_PENDING:
            del inst.pending[: len(inst.pending) - _MAX_PENDING]


async def _stream(http_client: httpx.AsyncClient, inst: _Instance) -> bool:
    """Read the live stream until it ends or nobody is watching. True when it was
    open and healthy (the next try needn't wait long)."""
    if not inst.base or not inst.token:
        _problem(inst, "token_missing" if inst.base else "url_missing")
        return False
    headers = {**_headers(inst), "Accept": "text/event-stream"}
    try:
        async with http_client.stream("GET", f"{inst.base}/api/v1/queries/stream",
                                      params={"rate": str(_STREAM_RATE)}, headers=headers,
                                      timeout=_STREAM_TIMEOUT) as resp:
            if resp.status_code != 200:
                _problem(inst, {401: "unauthorized", 403: "forbidden"}.get(resp.status_code, str(resp.status_code)))
                return False
            inst.last_error = None
            clear(inst.label)
            event, data, size = "message", [], 0
            async for line in resp.aiter_lines():
                if not inst.ws_clients:
                    return True
                if line == "":
                    if size <= _MAX_EVENT_BYTES:
                        _take(inst, event, "\n".join(data))
                    event, data, size = "message", [], 0
                elif line.startswith(":"):
                    continue
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    size += len(line)
                    if size <= _MAX_EVENT_BYTES:
                        data.append(line[5:].removeprefix(" "))
            return True
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("TelltaleDNS stream ended", exc_info=True)
        _problem(inst, "unreachable", exc)
        return False


async def _broadcast(inst: _Instance, events: list[dict]) -> None:
    if not events or not inst.ws_clients:
        return
    payload = json.dumps(events)
    for q in list(inst.ws_clients):
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            q.get_nowait()   # full: make room, so the close sentinel always lands
            q.put_nowait(None)
            inst.ws_clients.discard(q)


async def _flush_loop(inst: _Instance) -> None:
    while True:
        await asyncio.sleep(_FLUSH_S)
        if inst.pending:
            batch, inst.pending = inst.pending[-_BURST:], []
            try:
                await _broadcast(inst, batch)
            except Exception:
                logger.debug("TelltaleDNS broadcast error", exc_info=True)


async def _run_poller(http_client: httpx.AsyncClient, inst: _Instance) -> None:
    flusher = asyncio.create_task(_flush_loop(inst))
    try:
        while True:
            if not inst.ws_clients:
                inst.pending.clear()
                await asyncio.sleep(_FLUSH_S)
                continue
            if time.monotonic() < inst.retry_at:
                await asyncio.sleep(_FLUSH_S)
                continue
            opened = time.monotonic()
            # A stream that ends at once (a proxy's empty reply, say) counts as a failure,
            # so nothing can make this reconnect in a tight loop.
            if await _stream(http_client, inst) and time.monotonic() - opened >= _HEALTHY_STREAM_S:
                inst.retry_delay = _RETRY_FIRST
                await asyncio.sleep(0)
            else:
                inst.retry_at = time.monotonic() + inst.retry_delay
                inst.retry_delay = min(inst.retry_delay * 2, _RETRY_MAX)
    finally:
        flusher.cancel()


def _reset(inst: _Instance) -> None:
    inst.pending.clear()


# ── Public surface (primary instance) ────────────────────────────────────────

async def get_stats(http_client: httpx.AsyncClient) -> dict | None:
    return await _fetch_stats(http_client, _p1)


async def toggle_blocking(http_client: httpx.AsyncClient, enable: bool, timer: int | None = None) -> dict:
    return await _set_blocking(http_client, _p1, enable, timer)


async def trigger_filter_update(http_client: httpx.AsyncClient) -> dict:
    return await _refresh_lists(http_client, _p1)


async def query_poller(http_client: httpx.AsyncClient) -> None:
    await _run_poller(http_client, _p1)


def add_ws_client(q: asyncio.Queue) -> None:
    _p1.ws_clients.add(q)


def remove_ws_client(q: asyncio.Queue) -> None:
    _p1.ws_clients.discard(q)


async def drop_session(_http_client: httpx.AsyncClient) -> None:
    return None   # API tokens have no session to end


def reset_watermark() -> None:
    _reset(_p1)


# ── Public surface (second instance, 2-player local) ─────────────────────────

async def get_p2_stats(http_client: httpx.AsyncClient) -> dict | None:
    return await _fetch_stats(http_client, _p2)


async def toggle_p2_blocking(http_client: httpx.AsyncClient, enable: bool, timer: int | None = None) -> dict:
    return await _set_blocking(http_client, _p2, enable, timer)


async def trigger_p2_gravity_update(http_client: httpx.AsyncClient) -> dict:
    return await _refresh_lists(http_client, _p2)


async def query_p2_poller(http_client: httpx.AsyncClient) -> None:
    await _run_poller(http_client, _p2)


def add_p2_ws_client(q: asyncio.Queue) -> None:
    _p2.ws_clients.add(q)


def remove_p2_ws_client(q: asyncio.Queue) -> None:
    _p2.ws_clients.discard(q)


async def drop_p2_session(_http_client: httpx.AsyncClient) -> None:
    return None


def reset_p2_watermark() -> None:
    _reset(_p2)


# ── Second-instance check (2P config validation) ─────────────────────────────

async def p2_config_error(http_client: httpx.AsyncClient | None) -> str | None:
    """The second TelltaleDNS's config problem as a message, or None when usable."""
    url = f"{_p2.env}_URL"
    if not TELLTALE2_BASE:
        return f"{url} is not set in your configuration"
    if P2_PLACEHOLDER in TELLTALE2_BASE:
        return f"{url} still has the default placeholder value. Update it in your compose.yaml"
    if not TELLTALE2_BASE.startswith(("http://", "https://")):
        return f"{url} must start with http:// or https://"
    if not TELLTALE2_TOKEN:
        return f"{p2_name_cap('telltale', 'TelltaleDNS')} needs {_p2.env}_TOKEN (an API token)"
    if http_client:
        if await _call(http_client, _p2, "GET", "queries", {"limit": "1"}) is None:
            if _p2.last_error == "unauthorized":
                return f"{p2_name_cap('telltale', 'TelltaleDNS')} rejected the token. Check {_p2.env}_TOKEN"
            return f"Could not reach {p2_name('telltale', 'TelltaleDNS')}. Check {url}"
    return None


# ── Scan: what this TelltaleDNS knows about one domain (shaped for core.scan) ─

def _row_time(row: dict) -> float | None:
    us = row.get("tsUnixMicros")
    if isinstance(us, int) and not isinstance(us, bool) and 0 <= us < 2**62:
        return us / 1_000_000
    try:
        return datetime.fromisoformat(str(row.get("time")).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError):
        return None


_RULE_WORDS = {"domain": "", "regex": "a pattern", "modifier": "a rule option", "cname": "the CNAME target"}


async def _scan(http_client: httpx.AsyncClient, inst: _Instance, domain: str) -> dict:
    from .scan import SAMPLE
    data = await _call(http_client, inst, "GET", "queries",
                       {"name": domain, "match": "exact", "from": "-7d", "limit": str(SAMPLE)})
    if data is None:
        return {"error": "TelltaleDNS query log unavailable"}
    logged = _items(data)
    records, matches, seen = [], [], set()
    for row in _not_logged_yet(inst, domain, logged) + logged:
        status = row.get("status")
        if not isinstance(status, str) or status in _UNANSWERED:
            continue
        ms = row.get("totalMs")
        upstream = row.get("upstream")
        records.append({
            "t": _row_time(row),
            "kind": _source(status),
            "client": _client_label(row),
            "upstream": upstream if isinstance(upstream, str) else "",
            "ms": float(ms) if isinstance(ms, (int, float)) and not isinstance(ms, bool) else None,
            "cname": "",
        })
        lst, rule = row.get("list"), row.get("rule")
        key = (lst, rule, status == "blocked")
        if key in seen or not (lst or rule):
            continue
        seen.add(key)
        allow = rule == "allow" or status != "blocked"
        how = _RULE_WORDS.get(rule or "", "")
        matches.append({
            "allow": allow,
            "label": lst or ("Your allow rule" if allow else "Your block rule"),
            "note": f"matched by {how}" if how else "",
        })
    return {
        "records": records,
        "total": None,
        "more": bool(data.get("nextCursor")),
        "since": None,
        "matches": matches,
    }


async def scan(http_client: httpx.AsyncClient, domain: str) -> dict:
    return await _scan(http_client, _p1, domain)


async def scan_p2(http_client: httpx.AsyncClient, domain: str) -> dict:
    return await _scan(http_client, _p2, domain)
