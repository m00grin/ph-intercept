import asyncio
import json
import logging
import time
from urllib.parse import quote

import httpx

from .config import (
    p2_name, p2_name_cap,
    PIHOLE_BASE, PIHOLE_PASSWORD, PIHOLE2_URL, PIHOLE2_PASSWORD,
    HIDE_CLIENT, P2_PLACEHOLDER, env_prefix, ignore_patterns,
)
from .notice import clear, unreachable, warn_once
from .settings import display_url
from .redact import public_domain

logger = logging.getLogger("ph-intercept")

# Watermark meaning "connected while the query log was empty": real query times are
# Unix timestamps, so everything logged afterwards counts as new.
_EMPTY_LOG = 1e-9


def _queries_url(base: str, since: float) -> str:
    """The poll asks only for queries at or after the newest one already seen (from=, inclusive; the
    caller keeps only later ones) and at most 50 (length=; Pi-hole v6 ignores limit=, so the old URL
    got its default of 100, about 30 KB twice a second). A quiet network answers in a few hundred bytes."""
    if since > _EMPTY_LOG:
        return f"{base}/queries?length=50&from={since!r}"
    return f"{base}/queries?length=50"

_E1, _E2 = env_prefix("PIHOLE", 1), env_prefix("PIHOLE", 2)
_IGNORE_DOMAINS_1, _IGNORE_CLIENTS_1 = ignore_patterns("pihole", 1)
_IGNORE_DOMAINS_2, _IGNORE_CLIENTS_2 = ignore_patterns("pihole", 2)

_pihole_sid: str | None = None
_pihole_auth_lock: asyncio.Lock = asyncio.Lock()
_pihole_ws_clients: set = set()
_pihole_last_q_time: float = 0.0

_LOGIN_TIMEOUT = 10.0
_BACKOFF_FIRST = 2.0
_BACKOFF_MAX = 30.0
_BACKOFF_RATE_LIMITED = 60.0
_login_backoff: dict[str, tuple[float, float]] = {}


def _login_blocked(label: str) -> bool:
    entry = _login_backoff.get(label)
    return entry is not None and time.monotonic() < entry[0]


def _login_failed(label: str, resp: httpx.Response | None = None) -> None:
    prev = _login_backoff.get(label)
    delay = _BACKOFF_FIRST if prev is None else min(prev[1] * 2, _BACKOFF_MAX)
    if resp is not None and resp.status_code == 429:
        delay = max(delay, _BACKOFF_RATE_LIMITED)
    _login_backoff[label] = (time.monotonic() + delay, delay)


_BLOCKED_STATUS_STR = frozenset(["BLOCK", "GRAVITY", "REGEX", "DENYLIST", "SPECIAL", "EDE"])
_BLOCKED_STATUS_INT = frozenset([1, 4, 5, 6, 7, 8, 9, 10, 11, 15, 16, 18])
_CACHE_STATUS_INT   = frozenset([3, 17])
_CACHE_STATUS_STR   = frozenset(["CACHE"])


def _login_problem(label: str, url: str, env: str, resp: httpx.Response | None, exc: Exception | None) -> None:
    url = display_url(url)
    if exc is not None and resp is None:
        warn_once(label, unreachable(label, url, env, exc))
        return
    try:
        body = resp.json()
    except Exception:
        where = "the address of your Pi-hole web interface" if env.startswith("BLOCKER") else "the Pi-hole v6 API (ends in /api)"
        warn_once(label, f"{label}: unexpected HTTP {resp.status_code} reply from {url}/auth. Check {env}_URL points at {where}")
        return
    err = body.get("error") if isinstance(body, dict) else None
    session = body.get("session") if isinstance(body, dict) else None
    detail = (err.get("message") if isinstance(err, dict) else None) or (
        session.get("message") if isinstance(session, dict) else None
    )
    if resp.status_code == 429:
        warn_once(label, f"{label}: login refused by rate limiting" + (f" ({detail})" if detail else "") + ", retrying")
        return
    warn_once(label, f"{label}: login rejected" + (f" ({detail})" if detail else "") + f". Check {env}_PASSWORD")


async def _pihole_ensure_auth(http_client: httpx.AsyncClient) -> bool:
    global _pihole_sid
    if _pihole_sid is not None:
        return True
    if _login_blocked("Pi-hole"):
        return False
    async with _pihole_auth_lock:
        if _pihole_sid is not None:
            return True
        if _login_blocked("Pi-hole"):
            return False
        resp = None
        try:
            resp = await http_client.post(
                f"{PIHOLE_BASE}/auth",
                content=json.dumps({"password": PIHOLE_PASSWORD}),
                headers={"Content-Type": "application/json"},
                timeout=_LOGIN_TIMEOUT,
            )
            session = resp.json().get("session", {})
            if session.get("valid"):
                # Pi-hole omits sid in passwordless/open mode
                _pihole_sid = session.get("sid") or ""
                _login_backoff.pop("Pi-hole", None)
                clear("Pi-hole")
                return True
            _login_problem("Pi-hole", PIHOLE_BASE, _E1, resp, None)
        except Exception as exc:
            _login_problem("Pi-hole", PIHOLE_BASE, _E1, resp, exc)
        _login_failed("Pi-hole", resp)
        return False


async def _pihole_drop_session(http_client: httpx.AsyncClient) -> None:
    global _pihole_sid
    sid, _pihole_sid = _pihole_sid, None
    if not sid:
        return
    try:
        await http_client.delete(
            f"{PIHOLE_BASE}/auth",
            headers={"X-FTL-SID": sid},
            timeout=0.5,
        )
    except Exception:
        pass


async def get_pihole_stats(http_client: httpx.AsyncClient) -> dict | None:
    try:
        if not await _pihole_ensure_auth(http_client):
            return None
        headers = {"X-FTL-SID": _pihole_sid} if _pihole_sid else {}
        summary, blocking_resp = await asyncio.gather(
            http_client.get(f"{PIHOLE_BASE}/stats/summary", headers=headers),
            http_client.get(f"{PIHOLE_BASE}/dns/blocking", headers=headers),
        )
        if summary.status_code == 401:
            await _pihole_drop_session(http_client)
            return None
        data = summary.json()
        b = blocking_resp.json()
        q = data.get("queries", {})
        return {
            "queries": q.get("total", 0),
            "blocked": q.get("blocked", 0),
            "percent": round(q.get("percent_blocked", 0), 1),
            "gravity": data.get("gravity", {}).get("domains_being_blocked", 0),
            "blocking": None if b.get("error") else (b.get("blocking") == "enabled"),
            "block_timer": None if b.get("error") else b.get("timer"),
        }
    except Exception:
        return None


async def toggle_blocking(http_client: httpx.AsyncClient, enable: bool, timer: int | None = None) -> dict:
    try:
        if not await _pihole_ensure_auth(http_client):
            return {"error": "auth failed"}
        resp = await http_client.post(
            f"{PIHOLE_BASE}/dns/blocking",
            content=json.dumps({"blocking": enable, "timer": timer}),
            headers={**( {"X-FTL-SID": _pihole_sid} if _pihole_sid else {} ), "Content-Type": "application/json"},
        )
        if resp.status_code == 401:
            await _pihole_drop_session(http_client)
            return {"error": "session expired"}
        data = resp.json()
        return {"blocking": data["blocking"] == "enabled" if "blocking" in data else enable}
    except Exception:
        logger.exception("toggle_blocking failed")
        return {"error": "internal error"}


async def trigger_gravity_update(http_client: httpx.AsyncClient) -> dict:
    try:
        if not await _pihole_ensure_auth(http_client):
            return {"error": "auth failed"}
        resp = await http_client.post(
            f"{PIHOLE_BASE}/action/gravity",
            headers={"X-FTL-SID": _pihole_sid} if _pihole_sid else {},
            timeout=10.0,
        )
        if resp.status_code == 401:
            await _pihole_drop_session(http_client)
            return {"error": "session expired"}
        if resp.status_code not in (200, 202, 204):
            return {"error": f"status {resp.status_code}"}
        return {"ok": True}
    except httpx.TimeoutException:
        return {"error": "timeout"}
    except Exception:
        logger.exception("trigger_gravity_update failed")
        return {"error": "internal error"}


async def toggle_p2_blocking(http_client: httpx.AsyncClient, enable: bool, timer: int | None = None) -> dict:
    try:
        if not await _p2_ensure_auth(http_client):
            return {"error": "auth failed"}
        resp = await http_client.post(
            f"{PIHOLE2_URL}/dns/blocking",
            content=json.dumps({"blocking": enable, "timer": timer}),
            headers={**( {"X-FTL-SID": _p2_pihole_sid} if _p2_pihole_sid else {} ), "Content-Type": "application/json"},
        )
        if resp.status_code == 401:
            await _p2_drop_session(http_client)
            return {"error": "session expired"}
        data = resp.json()
        return {"blocking": data["blocking"] == "enabled" if "blocking" in data else enable}
    except Exception:
        logger.exception("toggle_p2_blocking failed")
        return {"error": "internal error"}


async def trigger_p2_gravity_update(http_client: httpx.AsyncClient) -> dict:
    try:
        if not await _p2_ensure_auth(http_client):
            return {"error": "auth failed"}
        resp = await http_client.post(
            f"{PIHOLE2_URL}/action/gravity",
            headers={"X-FTL-SID": _p2_pihole_sid} if _p2_pihole_sid else {},
            timeout=10.0,
        )
        if resp.status_code == 401:
            await _p2_drop_session(http_client)
            return {"error": "session expired"}
        if resp.status_code not in (200, 202, 204):
            return {"error": f"status {resp.status_code}"}
        return {"ok": True}
    except httpx.TimeoutException:
        return {"error": "timeout"}
    except Exception:
        logger.exception("trigger_p2_gravity_update failed")
        return {"error": "internal error"}


async def _broadcast(events: list[dict]) -> None:
    if not events or not _pihole_ws_clients:
        return
    payload = json.dumps(events)
    for q in list(_pihole_ws_clients):
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            q.get_nowait()   # full: make room, so the close sentinel always lands
            q.put_nowait(None)
            _pihole_ws_clients.discard(q)


def add_ws_client(q: asyncio.Queue) -> None:
    _pihole_ws_clients.add(q)


def remove_ws_client(q: asyncio.Queue) -> None:
    _pihole_ws_clients.discard(q)


async def drop_session(http_client: httpx.AsyncClient) -> None:
    await _pihole_drop_session(http_client)


def reset_watermark() -> None:
    global _pihole_last_q_time
    _pihole_last_q_time = 0.0


def _event_domain(q: dict) -> str:
    return next((d for d in (q.get("domain"), q.get("name")) if isinstance(d, str) and d), "unknown")


def _event_client(client_raw) -> tuple[str, tuple[str, ...]]:
    """(label, ids for IGNORE_CLIENTS) from a query's client: an object with name and ip, or plain text."""
    if isinstance(client_raw, dict):
        name, ip = (v if isinstance(v, str) else "" for v in (client_raw.get("name"), client_raw.get("ip")))
        return name or ip, (name, ip)
    label = client_raw if isinstance(client_raw, str) else ""
    return label, (label,)


async def query_poller(http_client: httpx.AsyncClient) -> None:
    global _pihole_last_q_time
    while True:
        await asyncio.sleep(0.5)
        if not _pihole_ws_clients:
            continue
        try:
            if not await _pihole_ensure_auth(http_client):
                continue

            resp = await http_client.get(
                _queries_url(PIHOLE_BASE, _pihole_last_q_time),
                headers={"X-FTL-SID": _pihole_sid} if _pihole_sid else {},
                timeout=1.5,
            )
            if resp.status_code == 401:
                await _pihole_drop_session(http_client)
                continue
            if resp.status_code != 200:
                continue

            body = resp.json()
            queries = body.get("queries") or body.get("data") or []
            if not queries:
                if _pihole_last_q_time == 0.0:
                    _pihole_last_q_time = _EMPTY_LOG
                continue

            if _pihole_last_q_time == 0.0:
                _pihole_last_q_time = max(q.get("time", 0) for q in queries)

            new_qs = [q for q in queries if q.get("time", 0) > _pihole_last_q_time]
            if not new_qs:
                continue

            _pihole_last_q_time = max(q.get("time", 0) for q in new_qs)

            events: list[dict] = []
            for q in new_qs[:20]:
                domain = _event_domain(q)
                if _IGNORE_DOMAINS_1 and any(p.search(domain) for p in _IGNORE_DOMAINS_1):
                    continue
                status_raw = q.get("status")
                if isinstance(status_raw, int):
                    is_blocked = status_raw in _BLOCKED_STATUS_INT
                else:
                    is_blocked = any(kw in str(status_raw).upper() for kw in _BLOCKED_STATUS_STR)
                client_label, client_ids = _event_client(q.get("client", {}))
                if _IGNORE_CLIENTS_1 and any(
                    p.search(c) for p in _IGNORE_CLIENTS_1 for c in client_ids if c
                ):
                    continue
                if not is_blocked:
                    if isinstance(status_raw, int):
                        is_cache = status_raw in _CACHE_STATUS_INT
                    else:
                        is_cache = any(kw in str(status_raw).upper() for kw in _CACHE_STATUS_STR)
                    source = "cache" if is_cache else "upstream"
                else:
                    source = "blocked"
                events.append({
                    "domain": public_domain(domain),
                    "status": "blocked" if is_blocked else "allowed",
                    "source": source,
                    "client": "" if HIDE_CLIENT else client_label,
                })
            await _broadcast(events)

        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("query_poller tick error", exc_info=True)


# ── P2 local (second Pi-hole for local split-screen) ─────────────────────────

_p2_pihole_sid: str | None = None
_p2_pihole_auth_lock: asyncio.Lock = asyncio.Lock()
_p2_pihole_ws_clients: set = set()
_p2_pihole_last_q_time: float = 0.0


async def _p2_ensure_auth(http_client: httpx.AsyncClient) -> bool:
    global _p2_pihole_sid
    if _p2_pihole_sid is not None:
        return True
    if _login_blocked("Pi-hole 2"):
        return False
    async with _p2_pihole_auth_lock:
        if _p2_pihole_sid is not None:
            return True
        if _login_blocked("Pi-hole 2"):
            return False
        resp = None
        try:
            resp = await http_client.post(
                f"{PIHOLE2_URL}/auth",
                content=json.dumps({"password": PIHOLE2_PASSWORD}),
                headers={"Content-Type": "application/json"},
                timeout=_LOGIN_TIMEOUT,
            )
            session = resp.json().get("session", {})
            if session.get("valid"):
                _p2_pihole_sid = session.get("sid") or ""
                _login_backoff.pop("Pi-hole 2", None)
                clear("Pi-hole 2")
                return True
            _login_problem("Pi-hole 2", PIHOLE2_URL, _E2, resp, None)
        except Exception as exc:
            _login_problem("Pi-hole 2", PIHOLE2_URL, _E2, resp, exc)
        _login_failed("Pi-hole 2", resp)
        return False


async def _p2_drop_session(http_client: httpx.AsyncClient) -> None:
    global _p2_pihole_sid
    sid, _p2_pihole_sid = _p2_pihole_sid, None
    if not sid:
        return
    try:
        await http_client.delete(
            f"{PIHOLE2_URL}/auth",
            headers={"X-FTL-SID": sid},
            timeout=0.5,
        )
    except Exception:
        pass


async def get_p2_pihole_stats(http_client: httpx.AsyncClient) -> dict | None:
    try:
        if not await _p2_ensure_auth(http_client):
            return None
        headers = {"X-FTL-SID": _p2_pihole_sid} if _p2_pihole_sid else {}
        summary, blocking_resp = await asyncio.gather(
            http_client.get(f"{PIHOLE2_URL}/stats/summary", headers=headers),
            http_client.get(f"{PIHOLE2_URL}/dns/blocking", headers=headers),
        )
        if summary.status_code == 401:
            await _p2_drop_session(http_client)
            return None
        data = summary.json()
        b = blocking_resp.json()
        q = data.get("queries", {})
        return {
            "queries": q.get("total", 0),
            "blocked": q.get("blocked", 0),
            "percent": round(q.get("percent_blocked", 0), 1),
            "gravity": data.get("gravity", {}).get("domains_being_blocked", 0),
            "blocking": None if b.get("error") else (b.get("blocking") == "enabled"),
            "block_timer": None if b.get("error") else b.get("timer"),
        }
    except Exception:
        return None


async def _p2_broadcast(events: list[dict]) -> None:
    if not events or not _p2_pihole_ws_clients:
        return
    payload = json.dumps(events)
    for q in list(_p2_pihole_ws_clients):
        try:
            q.put_nowait(payload)
        except asyncio.QueueFull:
            q.get_nowait()   # full: make room, so the close sentinel always lands
            q.put_nowait(None)
            _p2_pihole_ws_clients.discard(q)


def add_p2_ws_client(q: asyncio.Queue) -> None:
    _p2_pihole_ws_clients.add(q)


def remove_p2_ws_client(q: asyncio.Queue) -> None:
    _p2_pihole_ws_clients.discard(q)


async def drop_p2_session(http_client: httpx.AsyncClient) -> None:
    await _p2_drop_session(http_client)


def reset_p2_watermark() -> None:
    global _p2_pihole_last_q_time
    _p2_pihole_last_q_time = 0.0


async def query_p2_poller(http_client: httpx.AsyncClient) -> None:
    global _p2_pihole_last_q_time
    while True:
        await asyncio.sleep(0.5)
        if not _p2_pihole_ws_clients:
            continue
        try:
            if not await _p2_ensure_auth(http_client):
                continue

            resp = await http_client.get(
                _queries_url(PIHOLE2_URL, _p2_pihole_last_q_time),
                headers={"X-FTL-SID": _p2_pihole_sid} if _p2_pihole_sid else {},
                timeout=1.5,
            )
            if resp.status_code == 401:
                await _p2_drop_session(http_client)
                continue
            if resp.status_code != 200:
                continue

            body = resp.json()
            queries = body.get("queries") or body.get("data") or []
            if not queries:
                if _p2_pihole_last_q_time == 0.0:
                    _p2_pihole_last_q_time = _EMPTY_LOG
                continue

            if _p2_pihole_last_q_time == 0.0:
                _p2_pihole_last_q_time = max(qq.get("time", 0) for qq in queries)

            new_qs = [qq for qq in queries if qq.get("time", 0) > _p2_pihole_last_q_time]
            if not new_qs:
                continue

            _p2_pihole_last_q_time = max(qq.get("time", 0) for qq in new_qs)

            events: list[dict] = []
            for qq in new_qs[:20]:
                domain = _event_domain(qq)
                if _IGNORE_DOMAINS_2 and any(p.search(domain) for p in _IGNORE_DOMAINS_2):
                    continue
                status_raw = qq.get("status")
                if isinstance(status_raw, int):
                    is_blocked = status_raw in _BLOCKED_STATUS_INT
                else:
                    is_blocked = any(kw in str(status_raw).upper() for kw in _BLOCKED_STATUS_STR)
                client_label, client_ids = _event_client(qq.get("client", {}))
                if _IGNORE_CLIENTS_2 and any(
                    p.search(c) for p in _IGNORE_CLIENTS_2 for c in client_ids if c
                ):
                    continue
                if not is_blocked:
                    if isinstance(status_raw, int):
                        is_cache = status_raw in _CACHE_STATUS_INT
                    else:
                        is_cache = any(kw in str(status_raw).upper() for kw in _CACHE_STATUS_STR)
                    source = "cache" if is_cache else "upstream"
                else:
                    source = "blocked"
                events.append({
                    "domain": public_domain(domain),
                    "status": "blocked" if is_blocked else "allowed",
                    "source": source,
                    "client": "" if HIDE_CLIENT else client_label,
                })
            await _p2_broadcast(events)

        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("query_p2_poller tick error", exc_info=True)


async def p2_config_error(http_client: httpx.AsyncClient | None) -> str | None:
    """Validate the second Pi-hole's config and probe it. Returns an error string,
    or None when the instance is usable."""
    if not PIHOLE2_URL:
        return f"{_E2}_URL is not set in your configuration"
    if P2_PLACEHOLDER in PIHOLE2_URL:
        return f"{_E2}_URL still has the default placeholder value. Update it in your compose.yaml"
    if not (PIHOLE2_URL.startswith("http://") or PIHOLE2_URL.startswith("https://")):
        return f"{_E2}_URL must start with http:// or https://"
    if not PIHOLE2_PASSWORD:
        return f"{_E2}_PASSWORD is not set in your configuration"
    if http_client:
        try:
            resp = await http_client.post(
                f"{PIHOLE2_URL}/auth",
                json={"password": PIHOLE2_PASSWORD},
                timeout=_LOGIN_TIMEOUT,
            )
            session = resp.json().get("session", {})
        except Exception:
            return f"Could not reach {p2_name('pihole', 'Pi-hole')}. Check {_E2}_URL"
        if resp.status_code == 429:
            return f"{p2_name_cap('pihole', 'Pi-hole')} is rate-limiting logins. Wait a few seconds and try again"
        if not session.get("valid"):
            return f"{p2_name_cap('pihole', 'Pi-hole')} authentication failed. Check {_E2}_PASSWORD"
        if session.get("sid"):
            try:
                await http_client.delete(
                    f"{PIHOLE2_URL}/auth",
                    headers={"X-FTL-SID": session["sid"]},
                    timeout=0.5,
                )
            except Exception:
                pass
    return None


# ── Scan: what this Pi-hole knows about one domain (shaped for core.scan) ────

def _scan_kind(status_raw) -> str:
    if isinstance(status_raw, int):
        if status_raw in _BLOCKED_STATUS_INT:
            return "blocked"
        return "cache" if status_raw in _CACHE_STATUS_INT else "upstream"
    s = str(status_raw).upper()
    if any(kw in s for kw in _BLOCKED_STATUS_STR):
        return "blocked"
    return "cache" if any(kw in s for kw in _CACHE_STATUS_STR) else "upstream"


def _search_matches(resp: httpx.Response) -> list[dict]:
    sb = (resp.json() or {}).get("search") or {}
    matches = [{
        "allow": d.get("type") == "allow", "mine": True,
        "label": "Your " + ("allowlist" if d.get("type") == "allow" else "denylist")
                 + (" regex" if d.get("kind") == "regex" else ""),
        "pattern": d.get("domain") or "", "comment": d.get("comment") or "",
    } for d in sb.get("domains") or [] if d.get("enabled", True)]
    matches += [{
        "allow": g.get("type") == "allow", "url": g.get("address") or "",
        "pattern": g.get("domain") or "", "comment": g.get("comment") or "",
    } for g in sb.get("gravity") or [] if g.get("enabled", True)]
    return matches


async def _scan(http_client, domain: str, base: str, ensure_auth, sid, drop) -> dict:
    from .scan import SAMPLE
    if not await ensure_auth(http_client):
        return {"error": "not signed in to Pi-hole"}
    headers = {"X-FTL-SID": sid()} if sid() else {}
    try:
        q_resp, s_resp = await asyncio.gather(
            http_client.get(f"{base}/queries", params={"domain": domain, "length": SAMPLE},
                            headers=headers, timeout=5.0),
            http_client.get(f"{base}/search/{quote(domain, safe='')}", params={"partial": "false", "N": 20},
                            headers=headers, timeout=5.0),
        )
    except httpx.HTTPError:
        return {"error": "Pi-hole unreachable"}
    if 401 in (q_resp.status_code, s_resp.status_code):
        await drop(http_client)
        return {"error": "session expired, try again"}
    qb = q_resp.json()
    records = []
    for q in qb.get("queries") or []:
        if q.get("domain") != domain:
            continue
        c = q.get("client") or {}
        reply = q.get("reply") if isinstance(q.get("reply"), dict) else {}
        rt = reply.get("time")
        records.append({
            "t": q.get("time"),
            "kind": _scan_kind(q.get("status")),
            "client": (c.get("name") or c.get("ip") or "") if isinstance(c, dict) else str(c),
            "upstream": q.get("upstream") or "",
            "ms": rt * 1000 if isinstance(rt, (int, float)) else None,
            "cname": q.get("cname") or "",
        })
    matches = _search_matches(s_resp)
    # Deep CNAME inspection: the list entry is on the CNAME target, not the name asked for.
    via = []
    for q in qb.get("queries") or []:
        if q.get("domain") == domain and str(q.get("status", "")).upper().endswith("_CNAME") and q.get("cname"):
            if q["cname"] not in via:
                via.append(q["cname"])
    if via:
        try:
            found = await asyncio.gather(*(
                http_client.get(f"{base}/search/{quote(c, safe='')}", params={"partial": "false", "N": 20},
                                headers=headers, timeout=5.0) for c in via[:3]
            ))
            for c, resp in zip(via, found):
                if resp.status_code == 200:
                    matches += [{**m, "cname": c} for m in _search_matches(resp)]
        except httpx.HTTPError:
            pass
    return {
        "records": records,
        "total": qb.get("recordsFiltered"),
        "since": qb.get("earliest_timestamp"),
        "matches": matches,
    }


async def scan(http_client: httpx.AsyncClient, domain: str) -> dict:
    return await _scan(http_client, domain, PIHOLE_BASE, _pihole_ensure_auth,
                       lambda: _pihole_sid, _pihole_drop_session)


async def scan_p2(http_client: httpx.AsyncClient, domain: str) -> dict:
    return await _scan(http_client, domain, PIHOLE2_URL, _p2_ensure_auth,
                       lambda: _p2_pihole_sid, _p2_drop_session)
