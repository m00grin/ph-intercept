import asyncio
import json
import logging
import time
from collections import deque

import httpx

from .config import (
    p2_name, p2_name_cap,
    TECHNITIUM_BASE, TECHNITIUM_TOKEN, TECHNITIUM_USER, TECHNITIUM_PASSWORD,
    TECHNITIUM_TOTP, TECHNITIUM_LOG_APP, TECHNITIUM_LOG_CLASS,
    TECHNITIUM2_BASE, TECHNITIUM2_TOKEN, TECHNITIUM2_USER, TECHNITIUM2_PASSWORD,
    TECHNITIUM2_TOTP, TECHNITIUM2_LOG_APP, TECHNITIUM2_LOG_CLASS,
    HIDE_CLIENT, P2_PLACEHOLDER, env_prefix, ignore_patterns,
)
from .notice import clear, shape, unreachable, warn_once
from .settings import display_url
from .redact import public_domain

logger = logging.getLogger("ph-intercept")

# Query log entries are returned newest-first with only second-granular
# timestamps, so there is no reliable monotonic watermark. Instead we dedup by a
# composite key and remember the last N keys seen. Matches how Pi-hole/AdGuard
# skip already-seen queries, just keyed differently.
_SEEN_LIMIT = 500
# LastHour reads Technitium's real-time in-memory window, matching the live
# dashboard counter. LastDay is a periodically-cached aggregate that visibly lags.
_STATS_TYPE = "LastHour"
_ENTRIES_PER_PAGE = 50
_LOGIN_TIMEOUT = 10.0
_BACKOFF_FIRST, _BACKOFF_MAX, _BACKOFF_RATE_LIMITED = 2.0, 30.0, 60.0


class _Instance:
    """Per-instance Technitium state. One for the primary instance, one for the
    second (2-player local) instance. Wrapping it here keeps the two from needing
    duplicated module globals, which matters because Technitium carries more
    per-instance state (session token, dedup set, re-enable task) than the other
    providers."""

    def __init__(self, label, env, base, token, user, password, totp, log_app, log_class, slot=1):
        self.label = label
        self.env = env
        self.legacy_env = "TECHNITIUM" if slot == 1 else "TECHNITIUM2"
        self.ignore_domains, self.ignore_clients = ignore_patterns("technitium", slot)
        self.base = base
        self.static_token = token or None   # permanent API token, if configured
        self.user = user
        self.password = password
        self.totp = totp
        self.log_app = log_app
        self.log_class = log_class

        self.token = token or None          # active session token
        self.login_token = False            # True when token came from a login (droppable)
        self.auth_lock = asyncio.Lock()
        self.ws_clients: set = set()
        self.seen_keys: deque = deque()
        self.seen_set: set = set()
        self.warm = False                   # False until the log baseline is recorded
        self.reenable_task: asyncio.Task | None = None
        self.temp_disable_until: float | None = None  # monotonic deadline of a timed disable
        self.last_error: str | None = None
        # Technitium 15 reads the token from an Authorization header. Older releases
        # only read a token query parameter; switched on the first time one says so.
        self.token_in_query = False
        # After a failed login, wait before the next one (2 s doubling to 30 s, 60 s
        # after HTTP 429), so a wrong password can't make every poll log in again.
        self.login_retry_at = 0.0
        self.login_delay = 0.0


_p1 = _Instance(
    "Technitium", env_prefix("TECHNITIUM", 1), TECHNITIUM_BASE, TECHNITIUM_TOKEN, TECHNITIUM_USER, TECHNITIUM_PASSWORD,
    TECHNITIUM_TOTP, TECHNITIUM_LOG_APP, TECHNITIUM_LOG_CLASS, slot=1,
)
_p2 = _Instance(
    "Technitium 2", env_prefix("TECHNITIUM", 2), TECHNITIUM2_BASE, TECHNITIUM2_TOKEN, TECHNITIUM2_USER, TECHNITIUM2_PASSWORD,
    TECHNITIUM2_TOTP, TECHNITIUM2_LOG_APP, TECHNITIUM2_LOG_CLASS, slot=2,
)


def _the(name: str) -> str:
    """'the Technitium 2', but 'player 2's Technitium' already reads as a possessive."""
    return name if name.startswith("player") else f"the {name}"


def _name(inst: _Instance, suffix: str) -> str:
    """Env var to name in a message. Technitium-only settings keep their own names."""
    if suffix in ("TOTP", "QUERY_LOG_APP", "QUERY_LOG_CLASS"):
        return f"{inst.legacy_env}_{suffix}"
    if suffix == "USER" and inst.env.startswith("BLOCKER"):
        return f"{inst.env}_USERNAME"
    return f"{inst.env}_{suffix}"


# ── Auth ─────────────────────────────────────────────────────────────────────

def _problem(inst: _Instance, path: str, code: str, exc: BaseException | None = None) -> None:
    if path.startswith("logs/"):
        warn_once(f"{inst.label} query log", f"{inst.label} query log: API returned '{code}'. Install the 'Query Logs (Sqlite)' DNS app, or check {_name(inst, 'QUERY_LOG_APP')} / {_name(inst, 'QUERY_LOG_CLASS')}")
        return
    hints = {
        "auth_required": f"set {_name(inst, 'TOKEN')}, or {_name(inst, 'USER')} and {_name(inst, 'PASSWORD')}",
        "auth_failed": unreachable("", display_url(inst.base), inst.env, exc)[2:],
        "unreachable": unreachable("", display_url(inst.base), inst.env, exc)[2:],
        "invalid-token": f"token rejected. Check {_name(inst, 'TOKEN')}",
    }
    warn_once(inst.label, f"{inst.label}: " + hints.get(code, f"API returned '{code}'. Check {_name(inst, 'USER')} / {_name(inst, 'PASSWORD')} / {_name(inst, 'TOTP')}"))


async def _ensure_auth(http_client: httpx.AsyncClient, inst: _Instance) -> bool:
    if inst.token:
        return True
    if not inst.base:
        inst.last_error = "url_missing"
        return False
    if not (inst.user and inst.password):
        inst.last_error = "auth_required"
        _problem(inst, "", "auth_required")
        return False
    if time.monotonic() < inst.login_retry_at:
        return False
    async with inst.auth_lock:
        if inst.token:
            return True
        if time.monotonic() < inst.login_retry_at:
            return False
        params = {"user": inst.user, "pass": inst.password, "includeInfo": "false"}
        if inst.totp:
            params["totp"] = inst.totp
        resp = None
        try:
            # Form data, not the URL: a URL's query string ends up in proxy and server logs.
            resp = await http_client.post(f"{inst.base}/api/user/login", data=params, timeout=_LOGIN_TIMEOUT)
            data = resp.json()
            if not isinstance(data, dict):
                raise ValueError("reply is not a JSON object")
        except Exception as exc:
            inst.last_error = "auth_failed"
            logger.debug("Technitium login failed", exc_info=True)
            _problem(inst, "", "auth_failed", exc)
            _login_failed(inst, resp)
            return False
        if data.get("status") == "ok" and data.get("token"):
            inst.token = str(data["token"])
            inst.login_token = True
            inst.last_error = None
            inst.login_retry_at = inst.login_delay = 0.0
            return True
        inst.last_error = str(data.get("status") or "auth_rejected")
        _problem(inst, "", inst.last_error)
        _login_failed(inst, resp)
        return False


def _login_failed(inst: _Instance, resp: httpx.Response | None) -> None:
    inst.login_delay = _BACKOFF_FIRST if not inst.login_delay else min(inst.login_delay * 2, _BACKOFF_MAX)
    if resp is not None and resp.status_code == 429:
        inst.login_delay = max(inst.login_delay, _BACKOFF_RATE_LIMITED)
    inst.login_retry_at = time.monotonic() + inst.login_delay


async def _drop_session(http_client: httpx.AsyncClient, inst: _Instance) -> None:
    # Only session tokens from a login can (and should) be logged out; a permanent
    # configured token is left alone.
    if not (inst.token and inst.login_token):
        inst.token = inst.static_token
        inst.login_token = False
        return
    token = inst.token
    inst.token = inst.static_token
    inst.login_token = False
    try:
        await _send(http_client, inst, "user/logout", None, token, 1.0)
    except Exception:
        pass


async def _send(http_client: httpx.AsyncClient, inst: _Instance, path: str, params: dict | None,
                token: str, timeout: float) -> httpx.Response:
    """Technitium 15 reads the token from an Authorization header. Older releases need
    it as a parameter; it goes in POST form data, never the URL."""
    url = f"{inst.base}/api/{path.lstrip('/')}"
    if inst.token_in_query:
        return await http_client.post(url, data={**(params or {}), "token": token}, timeout=timeout)
    return await http_client.get(url, params=params, headers={"Authorization": f"Bearer {token}"}, timeout=timeout)


def _wants_query_token(data: dict) -> bool:
    return data.get("status") == "error" and "parameter 'token' missing" in str(data.get("errorMessage", "")).lower()


async def _api_call(
    http_client: httpx.AsyncClient, inst: _Instance, path: str,
    params: dict | None = None, *, retry: bool = True, timeout: float = 3.0,
) -> dict | None:
    """Call an /api/ endpoint. Returns the parsed JSON envelope, or None on any
    failure. Re-authenticates once on an expired session token."""
    if not inst.base:
        inst.last_error = "url_missing"
        return None
    if not await _ensure_auth(http_client, inst):
        return None
    try:
        resp = await _send(http_client, inst, path, params, inst.token, timeout)
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("reply is not a JSON object")
        if not inst.token_in_query and _wants_query_token(data):
            inst.token_in_query = True
            logger.info(shape(f"{inst.label}: this release takes the API token as a form parameter; using that", "info"))
            resp = await _send(http_client, inst, path, params, inst.token, timeout)
            data = resp.json()
            if not isinstance(data, dict):
                raise ValueError("reply is not a JSON object")
    except Exception as exc:
        inst.last_error = "unreachable"
        logger.debug("Technitium call failed: %s", path, exc_info=True)
        _problem(inst, "", "unreachable", exc)
        return None
    if data.get("status") == "invalid-token":
        inst.last_error = "invalid-token"
        if retry and inst.login_token:
            inst.token = None  # force a fresh login and retry once
            return await _api_call(http_client, inst, path, params, retry=False, timeout=timeout)
        _problem(inst, "", "invalid-token")
        return None
    if data.get("status") not in (None, "ok"):
        inst.last_error = str(data.get("status") or "error")
        _problem(inst, path, inst.last_error)
        return None
    inst.last_error = None
    clear(inst.label)
    if path.startswith("logs/"):
        clear(f"{inst.label} query log")
    return data


def _response(envelope: dict | None) -> dict:
    if not envelope:
        return {}
    body = envelope.get("response")
    return body if isinstance(body, dict) else {}


# ── Stats ────────────────────────────────────────────────────────────────────

async def _fetch_stats(http_client: httpx.AsyncClient, inst: _Instance) -> dict | None:
    try:
        stats_env = await _api_call(
            http_client, inst, "dashboard/stats/get",
            {"type": _STATS_TYPE, "utc": "true"}, timeout=5.0,
        )
        if stats_env is None:
            return None
        stats = _response(stats_env).get("stats") or {}
        queries = int(stats.get("totalQueries") or 0)
        blocked = int(stats.get("totalBlocked") or 0)
        gravity = int(stats.get("blockListZones") or 0) + int(stats.get("blockedZones") or 0)

        # A timed disable keeps enableBlocking=true server-side, so track it locally
        # to report the live countdown and a consistent off-state.
        remaining = _temp_disable_remaining(inst)
        if remaining is not None:
            blocking, block_timer = False, remaining
        else:
            settings_env = await _api_call(http_client, inst, "settings/get", timeout=5.0)
            # Report None (unknown) if the call failed, so a transient settings
            # error can't flip the HUD to "blocking on" while it is actually off.
            blocking = None if settings_env is None else bool(_response(settings_env).get("enableBlocking", True))
            block_timer = None

        return {
            "queries": queries,
            "blocked": blocked,
            # Matches the Technitium dashboard's "No Error" card (NOERROR-rcode
            # responses); the HUD shows this in place of "allowed" for Technitium.
            "no_error": int(stats.get("totalNoError") or 0),
            "percent": round(blocked / queries * 100, 1) if queries else 0.0,
            "gravity": gravity,
            "blocking": blocking,
            "block_timer": block_timer,
        }
    except Exception:
        logger.exception("Technitium stats failed")
        return None


def _temp_disable_remaining(inst: _Instance) -> int | None:
    if inst.temp_disable_until is None:
        return None
    remaining = inst.temp_disable_until - time.monotonic()
    if remaining <= 0:
        inst.temp_disable_until = None
        return None
    return int(remaining)


# ── Blocking control ─────────────────────────────────────────────────────────

async def _set_blocking(http_client: httpx.AsyncClient, inst: _Instance, enable: bool, timer: int | None) -> dict:
    # Cancel any pending re-enable unless we are that task re-enabling ourselves.
    current = asyncio.current_task()
    if inst.reenable_task and inst.reenable_task is not current and not inst.reenable_task.done():
        inst.reenable_task.cancel()
    inst.reenable_task = None

    if not enable and timer and timer > 0:
        # Technitium disables in whole minutes; round up so we never fall short.
        minutes = max(1, (timer + 59) // 60)
        data = await _api_call(
            http_client, inst, "settings/temporaryDisableBlocking",
            {"minutes": str(minutes)}, timeout=5.0,
        )
        if data is None:
            return {"error": "api request failed"}
        inst.temp_disable_until = time.monotonic() + timer
        inst.reenable_task = asyncio.create_task(_reenable_after(http_client, inst, timer))
        return {"blocking": False, "block_timer": timer}

    data = await _api_call(
        http_client, inst, "settings/set",
        {"enableBlocking": "true" if enable else "false"}, timeout=5.0,
    )
    if data is None:
        return {"error": "api request failed"}
    inst.temp_disable_until = None
    return {"blocking": enable}


async def _reenable_after(http_client: httpx.AsyncClient, inst: _Instance, delay: int) -> None:
    await asyncio.sleep(delay)
    try:
        await _set_blocking(http_client, inst, True, None)
    except Exception:
        logger.debug("Technitium scheduled re-enable failed", exc_info=True)


async def _force_update(http_client: httpx.AsyncClient, inst: _Instance) -> dict:
    data = await _api_call(http_client, inst, "settings/forceUpdateBlockLists", timeout=10.0)
    return {"ok": True} if data is not None else {"error": "api request failed"}


# ── Query log -> events ──────────────────────────────────────────────────────

def _source_for(response_type: str) -> str:
    rt = (response_type or "").strip().lower()
    if "blocked" in rt or rt == "dropped":
        return "blocked"
    if rt == "cached":
        return "cache"
    return "upstream"  # Recursive, Authoritative, anything else


def _entry_key(entry: dict) -> str:
    fields = (
        entry.get("timestamp"), entry.get("clientIpAddress"), entry.get("protocol"),
        entry.get("responseType"), entry.get("rcode"), entry.get("qname"),
        entry.get("qtype"), entry.get("qclass"), entry.get("answer"),
    )
    return "|".join("" if v is None else str(v) for v in fields)


def _remember(inst: _Instance, key: str) -> bool:
    if key in inst.seen_set:
        return False
    while len(inst.seen_keys) >= _SEEN_LIMIT:
        inst.seen_set.discard(inst.seen_keys.popleft())
    inst.seen_keys.append(key)
    inst.seen_set.add(key)
    return True


def _entry_to_event(entry: dict, inst: _Instance | None = None) -> dict | None:
    inst = inst or _p1
    qname = entry.get("qname")
    domain = qname if isinstance(qname, str) and qname else "unknown"
    if inst.ignore_domains and any(p.search(domain) for p in inst.ignore_domains):
        return None
    client = entry.get("clientIpAddress")
    client = client if isinstance(client, str) else ""
    if inst.ignore_clients and client and any(p.search(client) for p in inst.ignore_clients):
        return None
    source = _source_for(str(entry.get("responseType") or ""))
    return {
        "domain": public_domain(domain),
        "status": "blocked" if source == "blocked" else "allowed",
        "source": source,
        "client": "" if HIDE_CLIENT else client,
    }


async def _fetch_events(http_client: httpx.AsyncClient, inst: _Instance) -> list[dict]:
    data = await _api_call(
        http_client, inst, "logs/query",
        {
            "name": inst.log_app, "classPath": inst.log_class,
            "pageNumber": "1", "entriesPerPage": str(_ENTRIES_PER_PAGE),
            "descendingOrder": "true",
        },
        timeout=5.0,
    )
    if data is None:
        return []
    entries = _response(data).get("entries")
    if not isinstance(entries, list) or not entries:
        inst.warm = True
        return []

    # First poll after (re)connect: record the current window as the baseline and
    # emit nothing, so a client does not get flooded with backlog on connect.
    if not inst.warm:
        for entry in entries:
            _remember(inst, _entry_key(entry))
        inst.warm = True
        return []

    events: list[dict] = []
    for entry in reversed(entries):  # oldest-first so ships spawn in order
        if _remember(inst, _entry_key(entry)):
            event = _entry_to_event(entry, inst)
            if event:
                events.append(event)
    # Cap the burst but keep the *newest* events (events is oldest-first); every
    # entry above was already marked seen, so dropping the oldest is the right end.
    return events[-20:]


# ── Broadcast / SSE plumbing ─────────────────────────────────────────────────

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


async def _run_poller(http_client: httpx.AsyncClient, inst: _Instance) -> None:
    while True:
        await asyncio.sleep(0.5)
        if not inst.ws_clients:
            continue
        try:
            await _broadcast(inst, await _fetch_events(http_client, inst))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Technitium poller tick error", exc_info=True)


def _reset(inst: _Instance) -> None:
    inst.warm = False
    inst.seen_keys.clear()
    inst.seen_set.clear()


# ── Public surface (primary instance) ────────────────────────────────────────

async def get_stats(http_client: httpx.AsyncClient) -> dict | None:
    return await _fetch_stats(http_client, _p1)


async def toggle_blocking(http_client: httpx.AsyncClient, enable: bool, timer: int | None = None) -> dict:
    return await _set_blocking(http_client, _p1, enable, timer)


async def trigger_filter_update(http_client: httpx.AsyncClient) -> dict:
    return await _force_update(http_client, _p1)


async def query_poller(http_client: httpx.AsyncClient) -> None:
    await _run_poller(http_client, _p1)


def add_ws_client(q: asyncio.Queue) -> None:
    _p1.ws_clients.add(q)


def remove_ws_client(q: asyncio.Queue) -> None:
    _p1.ws_clients.discard(q)


async def drop_session(http_client: httpx.AsyncClient) -> None:
    await _drop_session(http_client, _p1)


def reset_watermark() -> None:
    _reset(_p1)


# ── Public surface (second instance, 2-player local) ─────────────────────────

async def get_p2_stats(http_client: httpx.AsyncClient) -> dict | None:
    return await _fetch_stats(http_client, _p2)


async def toggle_p2_blocking(http_client: httpx.AsyncClient, enable: bool, timer: int | None = None) -> dict:
    return await _set_blocking(http_client, _p2, enable, timer)


async def trigger_p2_gravity_update(http_client: httpx.AsyncClient) -> dict:
    return await _force_update(http_client, _p2)


async def query_p2_poller(http_client: httpx.AsyncClient) -> None:
    await _run_poller(http_client, _p2)


def add_p2_ws_client(q: asyncio.Queue) -> None:
    _p2.ws_clients.add(q)


def remove_p2_ws_client(q: asyncio.Queue) -> None:
    _p2.ws_clients.discard(q)


async def drop_p2_session(http_client: httpx.AsyncClient) -> None:
    await _drop_session(http_client, _p2)


def reset_p2_watermark() -> None:
    _reset(_p2)


# ── Second-instance reachability probe (2P config validation) ────────────────

_AUTH_ERRORS = frozenset(
    ["url_missing", "auth_required", "auth_failed", "auth_rejected", "invalid-token", "unreachable"]
)


async def probe_p2(http_client: httpx.AsyncClient) -> str | None:
    """Validate that the second Technitium instance is reachable, authenticated,
    and exposes the query-log app. Returns a user-facing error string or None."""
    if not await _ensure_auth(http_client, _p2):
        return f"{p2_name_cap('technitium', 'Technitium')} authentication failed. Check {_name(_p2, 'TOKEN')} or {_name(_p2, 'USER')} / {_name(_p2, 'PASSWORD')}"
    logs = await _api_call(
        http_client, _p2, "logs/query",
        {"name": _p2.log_app, "classPath": _p2.log_class, "pageNumber": "1", "entriesPerPage": "1"},
        timeout=5.0,
    )
    if logs is None:
        if _p2.last_error in _AUTH_ERRORS:
            return f"Could not reach or authenticate with {p2_name('technitium', 'Technitium')}. Check {_name(_p2, 'URL')} and credentials"
        return (f"Could not read {_the(p2_name('technitium', 'Technitium'))} query log. Install the 'Query Logs (Sqlite)' DNS app "
                "and check TECHNITIUM2_QUERY_LOG_APP / TECHNITIUM2_QUERY_LOG_CLASS")
    return None


async def p2_config_error(http_client: httpx.AsyncClient | None) -> str | None:
    """Validate the second Technitium's config and probe it. Returns an error
    string, or None when the instance is usable."""
    if not TECHNITIUM2_BASE:
        return f"{_name(_p2, 'URL')} is not set in your configuration"
    if P2_PLACEHOLDER in TECHNITIUM2_BASE:
        return f"{_name(_p2, 'URL')} still has the default placeholder value. Update it in your compose.yaml"
    if not (TECHNITIUM2_BASE.startswith("http://") or TECHNITIUM2_BASE.startswith("https://")):
        return f"{_name(_p2, 'URL')} must start with http:// or https://"
    if not (TECHNITIUM2_TOKEN or (TECHNITIUM2_USER and TECHNITIUM2_PASSWORD)):
        return f"{p2_name_cap('technitium', 'Technitium')} needs {_name(_p2, 'TOKEN')}, or {_name(_p2, 'USER')} and {_name(_p2, 'PASSWORD')}"
    if http_client:
        return await probe_p2(http_client)
    return None


# ── Scan: what this Technitium knows about one domain (shaped for core.scan) ──

def _iso_time(s) -> float | None:
    from datetime import datetime
    try:
        s = str(s).rstrip("Z")
        if "." in s:
            head, frac = s.split(".", 1)
            s = f"{head}.{frac[:6]}"
        return datetime.fromisoformat(s + "+00:00").timestamp()
    except Exception:
        return None


def _zone_hit(envelope: dict | None, name: str) -> bool:
    return any(str(r.get("name", "")).lower() == name for r in _response(envelope).get("records") or [])


_ZONE_DEPTH = 6   # names checked at most: zone entries are the exact name or sit near the registrable one


async def _zone_match(http_client: httpx.AsyncClient, inst: _Instance, zone: str, domain: str) -> str | None:
    """The domain or parent your allowed/blocked zone holds, nearest first."""
    labels = domain.lower().split(".")
    names = [".".join(labels[i:]) for i in range(len(labels) - 1)] or [domain.lower()]
    if len(names) > _ZONE_DEPTH:
        names = names[:1] + names[-(_ZONE_DEPTH - 1):]   # the name itself, then the shortest parents
    found = await asyncio.gather(*(
        _api_call(http_client, inst, f"{zone}/list", {"domain": n}, timeout=5.0) for n in names
    ))
    for n, env in zip(names, found):
        if _zone_hit(env, n):
            return n
    return None


async def _scan(http_client: httpx.AsyncClient, inst: _Instance, domain: str) -> dict:
    from .scan import SAMPLE
    base = {"name": inst.log_app, "classPath": inst.log_class, "pageNumber": "1"}
    log_env, first_env = await asyncio.gather(
        _api_call(http_client, inst, "logs/query",
                  {**base, "qname": domain, "entriesPerPage": str(SAMPLE), "descendingOrder": "true"}, timeout=5.0),
        _api_call(http_client, inst, "logs/query",
                  {**base, "entriesPerPage": "1", "descendingOrder": "false"}, timeout=5.0),
    )
    if log_env is None:
        return {"error": "Technitium query log unavailable"}
    body = _response(log_env)
    records, blocked_types = [], set()
    for e in body.get("entries") or []:
        rt = str(e.get("responseType") or "")
        kind = _source_for(rt)
        if kind == "blocked":
            blocked_types.add(rt.lower())
        cname = ""
        for part in str(e.get("answer") or "").split(","):
            part = part.strip()
            if part.upper().startswith("CNAME "):
                cname = part[6:].strip().rstrip(".")
                break
        rtt = e.get("responseRtt")
        records.append({
            "t": _iso_time(e.get("timestamp")),
            "kind": kind,
            "client": e.get("clientIpAddress") or "",
            "ms": float(rtt) if isinstance(rtt, (int, float)) else None,
            "cname": cname,
        })
    first = (_response(first_env).get("entries") or [{}])[0] if first_env else {}

    matches = []
    # Only the zone that could explain what happened: blocked rows -> blocked zone,
    # answered rows -> allowed zone (an allowed entry is what lets a listed name through).
    answered = any(r["kind"] != "blocked" for r in records)

    async def none():
        return None
    allowed_at, blocked_at = await asyncio.gather(
        _zone_match(http_client, inst, "allowed", domain) if answered or not records else none(),
        _zone_match(http_client, inst, "blocked", domain) if blocked_types or not records else none(),
    )
    if allowed_at:
        matches.append({"allow": True, "mine": True, "label": "Your allowed zone", "pattern": allowed_at})
    if blocked_at:
        matches.append({"mine": True, "label": "Your blocked zone", "pattern": blocked_at})
    if "upstreamblocked" in blocked_types:
        matches.append({"label": "Blocked by the upstream server"})
    if not blocked_at and blocked_types - {"upstreamblocked"}:
        urls = _response(await _api_call(http_client, inst, "settings/get", timeout=5.0)).get("blockListUrls") or []
        note = "Technitium doesn't say which list"
        matches.append({"label": f"One of your {len(urls)} block lists" if len(urls) > 1 else "A block list",
                        "note": note, "url": urls[0] if len(urls) == 1 else ""})
    return {
        "records": records,
        "total": body.get("totalEntries"),
        "since": _iso_time(first.get("timestamp")) if first else None,
        "matches": matches,
    }


async def scan(http_client: httpx.AsyncClient, domain: str) -> dict:
    return await _scan(http_client, _p1, domain)


async def scan_p2(http_client: httpx.AsyncClient, domain: str) -> dict:
    return await _scan(http_client, _p2, domain)
