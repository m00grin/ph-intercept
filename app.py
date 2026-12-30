"""ph-intercept - DNS game (Pi-hole, AdGuard Home, Technitium, Blocky, and TelltaleDNS)."""

import asyncio
import gzip
import json
import logging
import math
import os
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import anyio.to_thread
import httpx
from starlette.applications import Starlette
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import NotModifiedResponse, StaticFiles
from starlette.templating import Jinja2Templates

from core.config import (
    BG_MODE, BG_IMAGE, PROVIDER, READ_ONLY, RETURN_URL, SKY_PRESET, SKY_PRESETS,
    SIDE1, SIDE2, RESOLVED, DASHBOARD_OVERRIDE,
    TWO_PLAYER_LOCAL_CONFIGURED, TWO_PLAYER_ENABLED, P2_DASHBOARD, P2_VERIFY_SSL,
)
from core import admin as _admin
from core import banner as _banner
from core import config as _config
from core import settings as _settings
from core import custom_ships
from core.detect import identify
from core.fanout import ADMIN_QUEUES
from core.multiplayer import get_status as mp_status, set_mode as mp_set_mode
from core.providers import Slot, p2_config_error, surface
from core.scan import scan as run_scan, view as scan_view
from core.version import VERSION

logger = logging.getLogger("ph-intercept")
_COLOR = _banner.COLOR

# Dashboard link and TLS verification for the primary instance, per provider.
_P1_SETTINGS = {
    "pihole": ("PIHOLE_DASHBOARD", "PIHOLE_VERIFY_SSL"),
    "adguard": ("ADGUARD_DASHBOARD", "ADGUARD_VERIFY_SSL"),
    "technitium": ("TECHNITIUM_DASHBOARD", "TECHNITIUM_VERIFY_SSL"),
    "blocky": ("BLOCKY_DASHBOARD", "BLOCKY_VERIFY_SSL"),
    "telltale": ("TELLTALE_DASHBOARD", "TELLTALE_VERIFY_SSL"),
}


def _p1_settings(provider: str) -> tuple[str, bool]:
    dash_name, ssl_name = _P1_SETTINGS.get(provider, _P1_SETTINGS["pihole"])
    return DASHBOARD_OVERRIDE[1] or getattr(_config, dash_name), getattr(_config, ssl_name)


# A legacy side has its provider at import and runs exactly as before 1.6. A
# BLOCKER_* side goes through a Slot, bound once startup has confirmed (or
# detected) which server answers.
if SIDE1.style == "legacy":
    _DASHBOARD, _VERIFY_SSL = _p1_settings(PROVIDER)
    _P1 = surface(PROVIDER, 1)
else:
    _DASHBOARD, _VERIFY_SSL = ("", _config.neutral_verify(1)) if not SIDE1.provider else _p1_settings(SIDE1.provider)
    _P1 = Slot(1)

# Module-level names, so route handlers (and tests) see one shape for every provider.
get_stats = _P1.get_stats
toggle_blocking = _P1.toggle_blocking
trigger_filter_update = _P1.trigger_filter_update
query_poller = _P1.query_poller
add_ws_client = _P1.add_ws_client
remove_ws_client = _P1.remove_ws_client
reset_watermark = _P1.reset_watermark
drop_session = _P1.drop_session

_P2_DASHBOARD = P2_DASHBOARD
_P2_VERIFY_SSL = P2_VERIFY_SSL
_P2_KNOWN = SIDE2.style == "legacy" and bool(SIDE2.provider)
if TWO_PLAYER_LOCAL_CONFIGURED:
    _P2 = surface(SIDE2.provider, 2) if _P2_KNOWN else Slot(2)
    get_p2_stats = _P2.get_stats
    toggle_p2_blocking = _P2.toggle_blocking
    trigger_p2_gravity_update = _P2.trigger_filter_update
    query_p2_poller = _P2.query_poller
    add_p2_ws_client = _P2.add_ws_client
    remove_p2_ws_client = _P2.remove_ws_client
    reset_p2_watermark = _P2.reset_watermark
    drop_p2_session = _P2.drop_session
else:
    _P2 = None

_http_client: httpx.AsyncClient | None = None
_http_client2: httpx.AsyncClient | None = None


def _side_provider(slot: int) -> str:
    target = _P1 if slot == 1 else _P2
    if isinstance(target, Slot):
        return target.provider or ""
    if slot == 1:
        return PROVIDER
    return SIDE2.provider or ""


def _secret_state(provider: str, slot: int, fld: str) -> str:
    name = _settings.legacy_name(provider, slot, fld)
    return "set" if RESOLVED.env.get(name, "") else "not set"


def _report_side(slot: int, status: str = "") -> None:
    side = SIDE1 if slot == 1 else SIDE2
    if slot == 2 and not TWO_PLAYER_LOCAL_CONFIGURED:
        # The older player 2 settings follow player 1's ad-blocker, so another one's are never used.
        p1 = _side_provider(1)
        stray = [n for n in _config._LEGACY2_URLS
                 if SIDE2.style == "legacy" and p1 and (RESOLVED.source.get(n) or "").strip()
                 and n.split("2_")[0].lower() != p1]
        if stray:
            logger.warning(_banner.problem(2, f"not started: {stray[0]} is set, but player 1 uses {_settings.NAMES[p1]}. "
                                              "Player 2's older settings only work with the same ad-blocker as player 1; "
                                              "for a different one, use BLOCKER2_URL and BLOCKER2_TYPE", _COLOR))
            return
        logger.info(_banner.side(2, "not configured", color=_COLOR))
        return
    provider = _side_provider(slot)
    target = _P1 if slot == 1 else _P2
    if not provider:
        err = target.error if isinstance(target, Slot) else None
        logger.info(_banner.side(slot, f"not started: {err}" if err else "waiting for the ad-blocker", color=_COLOR))
        _spoke(slot)
        return
    style = (f"{_settings.neutral_prefix(slot)}_* settings" if side.style == "new"
             else f"{_settings.SPEC[provider]['prefix']}{'' if slot == 1 else '2'}_* settings")
    url = _settings.display_url(RESOLVED.env.get(_settings.legacy_name(provider, slot, "url"), "")) or "(default)"
    creds = [f"{fld} {_secret_state(provider, slot, fld)}"
             for fld in ("username", "password", "token") if fld in _settings.SPEC[provider]["fields"]]
    logger.info(_banner.side(slot, _settings.NAMES[provider], url, status, color=_COLOR))
    logger.info(_banner.detail(", ".join([style, *creds]), color=_COLOR))
    for note in side.notes:
        logger.info(_banner.detail(note, color=_COLOR))
    for name in _settings.unused_fields(side, RESOLVED.source):
        logger.info(_banner.detail(f"{name} isn't needed for {_settings.NAMES[provider]}, so it's ignored", color=_COLOR))
    _spoke(slot)


# Detection retries: quick at first, since on a first boot the ad-blocker is usually seconds from ready.
_FIRST_RETRY, _MAX_RETRY = 1.0, 15.0
# While still waiting: a reminder after 1 minute, then 2, 4, 8, ... and at most every 15 minutes.
_FIRST_REMINDER, _MAX_REMINDER_GAP = 60.0, 900.0
_monotonic = time.monotonic
# Player 2's lines wait for player 1's first one (at most a few seconds), so the report reads in order.
_P1_SPOKE = asyncio.Event()


def _spoke(slot: int) -> None:
    if slot == 1:
        _P1_SPOKE.set()


async def _after_p1(step):
    try:
        await asyncio.wait_for(_P1_SPOKE.wait(), 5.0)
    except TimeoutError:
        pass
    result = step()
    if asyncio.iscoroutine(result):
        await result


async def _settle(slot: int, client: httpx.AsyncClient) -> None:
    """Confirm or detect a BLOCKER_* side's provider, then bind it. Strict: a
    config error or a server that matches no provider (or several) is reported
    and the side stays off; only an unreachable server is retried."""
    global _DASHBOARD, _VERIFY_SSL, _P2_DASHBOARD, _P2_VERIFY_SSL
    side = SIDE1 if slot == 1 else SIDE2
    target: Slot = _P1 if slot == 1 else _P2
    if side.error:
        target.fail(side.error)
        logger.error(_banner.problem(slot, f"not started: {side.error}", _COLOR))
        _spoke(slot)
        return
    delay, waiting_since, remind_at, last_reason = _FIRST_RETRY, None, _FIRST_REMINDER, ""
    status = ""
    while True:
        found, reason = await identify(client, side.root)
        if side.provider and (found in (None, side.provider)) and reason != "adguard-setup":
            status = "confirmed" if found else ""
            if found is None:
                logger.info(_banner.side(slot, f"could not confirm {_settings.NAMES[side.provider]} at "
                                               f"{_settings.display_url(side.root)} ({reason}); using it as configured",
                                         color=_COLOR))
            break
        if side.provider and found and found != side.provider:
            msg = (f"{_settings.neutral_prefix(slot)}_TYPE says {side.provider}, but "
                   f"{_settings.display_url(side.root)} answers like {_settings.NAMES[found]}")
            target.fail(msg)
            logger.error(_banner.problem(slot, f"not started: {msg}", _COLOR))
            _spoke(slot)
            return
        if found:
            side.provider = found
            status = "detected"
            break
        if reason == "certificate":
            msg = (f"{_settings.display_url(side.root)} has an HTTPS certificate this container doesn't trust. For a self-signed "
                   f"certificate, set {_settings.neutral_prefix(slot)}_VERIFY_SSL to false")
            target.fail(msg)
            logger.error(_banner.problem(slot, f"not started: {msg}", _COLOR))
            _spoke(slot)
            return
        if reason not in ("unreachable", "adguard-setup"):
            msg = (f"could not tell which ad-blocker is at {_settings.display_url(side.root)}: {reason}. "
                   f"Check {_settings.neutral_prefix(slot)}_URL, or set {_settings.neutral_prefix(slot)}_TYPE")
            target.fail(msg)
            logger.error(_banner.problem(slot, f"not started: {msg}", _COLOR))
            _spoke(slot)
            return
        url = _settings.display_url(side.root)
        setting_up = reason == "adguard-setup"
        what = (f"AdGuard Home at {url} to finish its setup (open it in a browser)" if setting_up
                else f"{url} to answer")
        target.fail(f"waiting for {what}")
        if waiting_since is None or reason != last_reason:
            # Normal on a first boot: the ad-blocker's container is often still starting.
            waiting_since = waiting_since or _monotonic()
            logger.info(_banner.side(slot, f"waiting for {what}", color=_COLOR))
            _spoke(slot)
        elif _monotonic() - waiting_since >= remind_at:
            still = (f"AdGuard Home at {url} still hasn't finished its setup" if setting_up
                     else f"still no answer from {url}")
            logger.warning(_banner.problem(slot, f"{still} after {_banner.elapsed(remind_at)}", _COLOR))
            remind_at += min(remind_at, _MAX_REMINDER_GAP)
        last_reason = reason
        await asyncio.sleep(delay)
        delay = min(delay * 1.5, _MAX_RETRY)
    if waiting_since is not None and status:
        status = f"{status} after {_banner.elapsed(_monotonic() - waiting_since)}"
    err = _settings.credential_error(side, RESOLVED.env)
    if err:
        target.fail(err)
        logger.error(_banner.problem(slot, f"not started: {err}", _COLOR))
        _spoke(slot)
        return
    if slot == 1:
        _DASHBOARD, _VERIFY_SSL = _p1_settings(side.provider)
    else:
        _, _P2_DASHBOARD, _P2_VERIFY_SSL = _config.p2_settings(side.provider)
    target.bind(side.provider)
    if slot == 1 and isinstance(_P2, Slot) and SIDE2.style == "legacy":
        SIDE2.provider = side.provider
        _, _P2_DASHBOARD, _P2_VERIFY_SSL = _config.p2_settings(side.provider)
        _P2.bind(side.provider)
        _report_side(slot, status)
        _report_side(2)
        return
    _report_side(slot, status)


async def _p2_validate(http_client) -> str | None:
    if isinstance(_P2, Slot) and not _P2.provider:
        return f"Player 2 isn't ready: {_P2.error or 'waiting for the ad-blocker'}"
    return await p2_config_error(_side_provider(2) or "pihole")(http_client)


_MAX_REPLY = 64 * 1024 * 1024   # far above any real reply (AdGuard's filter status with a huge rule list included)


class _CappedStream(httpx.AsyncByteStream):
    def __init__(self, stream):
        self._stream = stream

    async def __aiter__(self):
        total = 0
        async for chunk in self._stream:
            total += len(chunk)
            if total > _MAX_REPLY:
                raise httpx.ReadError(f"reply larger than {_MAX_REPLY // (1024 * 1024)} MB")
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


class _CappedTransport(httpx.AsyncBaseTransport):
    """Wraps a transport so no reply is read past _MAX_REPLY bytes."""

    def __init__(self, inner: httpx.AsyncBaseTransport):
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._inner.handle_async_request(request)
        response.stream = _CappedStream(response.stream)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def _client(verify: bool) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=1.5, headers={"User-Agent": "ph-intercept"}, verify=verify,
                             transport=_CappedTransport(httpx.AsyncHTTPTransport(verify=verify)))


@asynccontextmanager
async def lifespan(_app):
    global _http_client, _http_client2
    _http_client = _client(_VERIFY_SSL)
    tasks = [asyncio.create_task(query_poller(_http_client))]
    if TWO_PLAYER_LOCAL_CONFIGURED:
        _http_client2 = _client(_P2_VERIFY_SSL)
        tasks.append(asyncio.create_task(query_p2_poller(_http_client2)))
    for line in _banner.lines(_COLOR, _config.LOG_LEVEL):
        logger.info(line)
    for note in RESOLVED.notes:
        logger.warning(note)
    if isinstance(_P1, Slot):
        tasks.append(asyncio.create_task(_settle(1, _http_client)))
    else:
        _report_side(1)
    if isinstance(_P2, Slot) and SIDE2.style == "new":
        tasks.append(asyncio.create_task(_after_p1(lambda: _settle(2, _http_client2))))
    elif _P2 is None or not isinstance(_P2, Slot):
        tasks.append(asyncio.create_task(_after_p1(lambda: _report_side(2))))
    yield
    for t in tasks:
        t.cancel()
    for t in tasks:
        try:
            await t
        except asyncio.CancelledError:
            pass
    try:
        async with asyncio.timeout(1.0):
            await drop_session(_http_client)
    except Exception:
        pass
    await _http_client.aclose()
    if _http_client2:
        try:
            async with asyncio.timeout(1.0):
                await drop_p2_session(_http_client2)
        except Exception:
            pass
        await _http_client2.aclose()


_base = Path(__file__).parent
templates = Jinja2Templates(directory=_base / "templates")

_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src * data: blob:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors *"
)


_CROSS_SITE_FETCH = frozenset(["cross-site", "same-site"])


def _is_cross_site_write(request: Request) -> bool:
    if request.method != "POST":
        return False
    if request.headers.get("sec-fetch-site", "").strip().lower() in _CROSS_SITE_FETCH:
        return True
    if "origin" in request.headers:
        ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        return ctype != "application/json"
    return False


_MAX_BODY = 64 * 1024


async def _json_body(request: Request) -> dict | None:
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > _MAX_BODY:
            raise HTTPException(413)
    try:
        body = json.loads(raw)
    except Exception:
        return None
    return body if isinstance(body, dict) else None


def _bad_body() -> JSONResponse:
    return JSONResponse({"error": "request body must be a JSON object"}, status_code=400)


def _too_big(request: Request) -> bool:
    try:
        return int(request.headers.get("content-length", "0")) > _MAX_BODY
    except ValueError:
        return True


class _OptionalStaticFiles(StaticFiles):
    """/bg is a folder the user may or may not mount: missing means 404, not 500."""

    async def check_config(self) -> None:
        if self.directory is not None and os.path.isdir(self.directory):
            await super().check_config()


class _GzipStaticFiles(StaticFiles):
    """Text assets go out gzipped to browsers that ask for it: about a quarter of the bytes, which is
    seconds of page load on a Pi Zero's Wi-Fi. Each file is compressed once, on its first request, and
    kept in memory until it changes on disk. Compression runs in a worker thread (the star data takes
    about 0.4 s on a Pi Zero W), so polling and live events never wait on it. Fonts and images are
    already compressed and go out as they are."""

    _TEXT = (".js", ".css", ".json", ".svg", ".html", ".txt", ".map")
    _cache: dict[str, tuple[tuple[int, int], bytes]] = {}

    @staticmethod
    def _compress(full_path) -> bytes:
        with open(full_path, "rb") as f:
            return gzip.compress(f.read(), compresslevel=6, mtime=0)

    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        stat_result = getattr(response, "stat_result", None)
        if (not isinstance(response, FileResponse) or stat_result is None or response.status_code != 200
                or not str(response.path).endswith(self._TEXT) or stat_result.st_size < 1024):
            return response
        response.headers["Vary"] = "Accept-Encoding"
        request_headers = Headers(scope=scope)
        if "gzip" not in request_headers.get("accept-encoding", "").lower():
            return response
        key, stamp = str(response.path), (stat_result.st_mtime_ns, stat_result.st_size)
        hit = self._cache.get(key)
        if not hit or hit[0] != stamp:
            hit = (stamp, await anyio.to_thread.run_sync(self._compress, response.path))
            self._cache[key] = hit
        headers = {k: v for k, v in response.headers.items() if k in ("content-type", "last-modified", "vary")}
        headers["etag"] = response.headers["etag"][:-1] + '-gz"'
        headers["content-encoding"] = "gzip"
        if self.is_not_modified(Headers(headers=headers), request_headers):
            return NotModifiedResponse(Headers(headers=headers))
        return Response(hit[1], headers=headers)


# POSTs READ_ONLY still lets through: adding a new ship (never changing one), checking a ship file
# (writes nothing), and the ADMIN_KEY unlock.
_READ_ONLY_POST_ALLOWED = ("/api/ships/save", "/api/ships/check", "/api/admin/unlock", "/api/admin/lock")


class ResponseHeaderMiddleware:
    """Refuses unsafe writes and adds the security and cache headers. Plain ASGI rather than
    BaseHTTPMiddleware, which costs every request and every live-event chunk an extra task and
    stream: measurable on a Pi Zero, where one open tab is several requests a second."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        path = scope["path"]
        started = False

        async def send_with_headers(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Content-Security-Policy"] = _CSP
                if path.startswith("/static/"):
                    if path.endswith((".woff2", ".woff", ".ttf", ".otf")):
                        headers["Cache-Control"] = "public, max-age=31536000, immutable"
                    else:
                        headers["Cache-Control"] = "public, max-age=3600"
            await send(message)

        if _is_cross_site_write(request):
            response = JSONResponse({"error": "cross-site request refused"}, status_code=403)
        elif (READ_ONLY and request.method == "POST" and path not in _READ_ONLY_POST_ALLOWED
              and not _admin.is_admin(request.cookies)):
            # Every other POST route changes the ad-blocker, the 2-player mode, or the hangar.
            # A browser unlocked with ADMIN_KEY is let through.
            response = JSONResponse({"error": "read-only mode"}, status_code=403)
        elif _too_big(request):
            response = JSONResponse({"error": "request body too large"}, status_code=413)
        else:
            try:
                await self.app(scope, receive, send_with_headers)
                return
            except Exception:
                logger.exception("Unhandled error on %s %s", request.method, path)
                if started:
                    raise
                response = PlainTextResponse("Internal Server Error", status_code=500)
        await response(scope, receive, send_with_headers)


async def _await_settled(target, seconds: float = 3.0) -> None:
    if isinstance(target, Slot) and not target.provider and not target.error:
        try:
            await asyncio.wait_for(target.bound.wait(), seconds)
        except TimeoutError:
            pass


async def index(request: Request) -> HTMLResponse:
    preset = SKY_PRESETS.get(SKY_PRESET, SKY_PRESETS["summer_triangle"])
    await _await_settled(_P1)
    await _await_settled(_P2)
    admin = _admin.is_admin(request.cookies)
    held = _admin.view(admin)
    return templates.TemplateResponse(request, "index.html", {
        "bg_mode": BG_MODE,
        "provider": _side_provider(1),
        "p2_provider": _side_provider(2),
        "pihole_dashboard": _DASHBOARD,
        "p2_dashboard": _P2_DASHBOARD,
        "two_player_enabled": TWO_PLAYER_ENABLED,
        "read_only": held["read_only"],
        "hide_client": held["hide_client"],
        "hide_domain": held["hide_domain"],
        "admin_enabled": _admin.ENABLED,
        "admin": admin,
        "custom_ships": custom_ships.load(),
        "app_version": VERSION,
        "bg_config": {
            "bg_mode": BG_MODE,
            "bg_image": BG_IMAGE,
            "sky_ra": preset["ra"],
            "sky_dec": preset["dec"],
            "sky_preset": SKY_PRESET,
            "return_url": RETURN_URL,
        },
        # Full preset table so the client can switch sky presets in-app without a round trip.
        "sky_presets": SKY_PRESETS,
    })


def _with_provider(target, payload: dict) -> JSONResponse:
    # A BLOCKER_* side reports its provider, so a page loaded before detection can refresh.
    if isinstance(target, Slot) and target.provider:
        payload["provider"] = target.provider
    return JSONResponse(payload)


_STAT_KEYS = ("percent", "queries", "blocked", "no_error", "gravity", "blocking", "block_timer")


def _stats_payload(data: dict) -> dict:
    """What the HUD draws: finite numbers or None, and blocking as true, false, or None.
    Anything else an ad-blocker sends would break the HUD or the JSON reply, so it reads as unknown."""
    def number(v):
        if isinstance(v, bool):
            return None
        return v if isinstance(v, int) or (isinstance(v, float) and math.isfinite(v)) else None
    blocking = data.get("blocking")
    return {k: (blocking if isinstance(blocking, bool) else None) if k == "blocking" else number(data.get(k))
            for k in _STAT_KEYS}


_STATS_FRESH = 0.75   # seconds; tabs poll once a second, so one tab still reads every time
_stats_share = {1: {"at": 0.0, "data": None, "task": None}, 2: {"at": 0.0, "data": None, "task": None}}


async def _shared_stats(slot: int, fetch):
    """One ad-blocker read serves every tab asking within _STATS_FRESH of it, and tabs asking while
    a read is under way wait for that read. With several tabs open (or a wall display plus a phone)
    the ad-blocker and the server see one read a second instead of one per tab."""
    s = _stats_share[slot]
    if s["task"] is None:
        if time.monotonic() - s["at"] < _STATS_FRESH:
            return s["data"]
        task = asyncio.ensure_future(fetch())

        def done(t, s=s):
            if s["task"] is t:
                s["task"], s["at"] = None, time.monotonic()
                s["data"] = None if t.cancelled() or t.exception() else t.result()
        s["task"] = task
        task.add_done_callback(done)
    return await asyncio.shield(s["task"])


def _stats_changed(slot: int) -> None:
    """After a toggle or a gravity update the next read must be new, not one already under way."""
    _stats_share[slot].update(at=0.0, task=None)


async def pihole_stats(_request: Request) -> JSONResponse:
    data = await _shared_stats(1, lambda: get_stats(_http_client))
    if not data:
        return _with_provider(_P1, {})
    return _with_provider(_P1, _stats_payload(data))


async def pihole_toggle(request: Request) -> JSONResponse:
    body = await _json_body(request)
    if body is None:
        return _bad_body()
    timer = body.get("timer")
    if timer is not None:
        try:
            timer = int(timer)
            if timer <= 0:
                timer = None
        except (TypeError, ValueError):
            timer = None
    result = await toggle_blocking(_http_client, bool(body.get("enable", True)), timer)
    _stats_changed(1)
    return JSONResponse(result)


async def two_player_status(_request: Request) -> JSONResponse:
    return JSONResponse(mp_status(TWO_PLAYER_LOCAL_CONFIGURED))


async def _p2_config_error() -> str | None:
    """Validate the second-instance config and probe reachability for the active
    provider. Returns an error string, or None when the instance is usable."""
    return await _p2_validate(_http_client2)


async def two_player_set_mode(request: Request) -> JSONResponse:
    body = await _json_body(request)
    if body is None:
        return _bad_body()
    mode = body.get("mode", "")
    if mode == "local":
        err = await _p2_config_error()
        if err:
            return JSONResponse({"error": err}, status_code=400)
    try:
        return JSONResponse(mp_set_mode(mode, TWO_PLAYER_LOCAL_CONFIGURED))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


async def pihole2_stats(_request: Request) -> JSONResponse:
    if not TWO_PLAYER_LOCAL_CONFIGURED or not _http_client2:
        return JSONResponse({})
    data = await _shared_stats(2, lambda: get_p2_stats(_http_client2))
    if not data:
        return _with_provider(_P2, {})
    return _with_provider(_P2, _stats_payload(data))


_SSE_MAX = 100   # live-event connections per side; a tab holds one per side, and closed tabs are released
_SSE_OPEN = {1: set(), 2: set()}


def _event_stream(request: Request, slot: int, add, remove, reset):
    if len(_SSE_OPEN[slot]) >= _SSE_MAX:
        return JSONResponse({"error": "too many live connections"}, status_code=503)
    admin = _admin.is_admin(request.cookies)

    async def generate():
        q: asyncio.Queue = asyncio.Queue(maxsize=60)
        _SSE_OPEN[slot].add(q)
        if admin:
            ADMIN_QUEUES.add(q)
        try:
            add(q)
            reset()
            yield ": ok\n\n"
            while True:
                payload = await q.get()
                if payload is None:
                    break
                yield f"data: {payload}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            remove(q)
            _SSE_OPEN[slot].discard(q)
            ADMIN_QUEUES.discard(q)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


async def pihole2_events(request: Request) -> StreamingResponse:
    if not TWO_PLAYER_LOCAL_CONFIGURED:
        return StreamingResponse(iter([]), media_type="text/event-stream")
    return _event_stream(request, 2, add_p2_ws_client, remove_p2_ws_client, reset_p2_watermark)


async def pihole_gravity_update(request: Request) -> JSONResponse:
    result = await trigger_filter_update(_http_client)
    _stats_changed(1)
    return JSONResponse(result)


async def pihole2_toggle(request: Request) -> JSONResponse:
    if not TWO_PLAYER_LOCAL_CONFIGURED or not _http_client2:
        return JSONResponse({"error": "not configured"}, status_code=400)
    body = await _json_body(request)
    if body is None:
        return _bad_body()
    timer = body.get("timer")
    if timer is not None:
        try:
            timer = int(timer)
            if timer <= 0:
                timer = None
        except (TypeError, ValueError):
            timer = None
    result = await toggle_p2_blocking(_http_client2, bool(body.get("enable", True)), timer)
    _stats_changed(2)
    return JSONResponse(result)


async def pihole2_gravity_update(_request: Request) -> JSONResponse:
    if not TWO_PLAYER_LOCAL_CONFIGURED or not _http_client2:
        return JSONResponse({"error": "not configured"}, status_code=400)
    result = await trigger_p2_gravity_update(_http_client2)
    _stats_changed(2)
    return JSONResponse(result)


async def _scan_side(request: Request, target, client) -> JSONResponse:
    admin = _admin.is_admin(request.cookies)
    if _admin.view(admin)["read_only"]:
        return JSONResponse({"error": "scan is off in read-only mode"}, status_code=403)
    if target is None or client is None:
        return JSONResponse({"error": "not configured"}, status_code=400)
    slot = 1 if target is _P1 else 2
    result = scan_view(await run_scan(slot, target.scan, client, request.query_params.get("domain", ""), admin), admin)
    return JSONResponse(result, status_code=400 if result.get("error") == "bad domain" else 200)


async def pihole_scan(request: Request) -> JSONResponse:
    return await _scan_side(request, _P1, _http_client)


async def pihole2_scan(request: Request) -> JSONResponse:
    return await _scan_side(request, _P2 if TWO_PLAYER_LOCAL_CONFIGURED else None, _http_client2)


async def ships_list(request: Request) -> JSONResponse:
    try:
        listing = custom_ships.summary()
    except OSError:
        # An error, not an empty list: a browser must never take this for "your ships are gone".
        logger.exception("Hangar: could not read %s", custom_ships.SHIPS_FILE)
        return JSONResponse({"error": "could not read the hangar"}, status_code=503)
    return JSONResponse({**listing, "read_only": _admin.view(_admin.is_admin(request.cookies))["read_only"]})


async def ships_versions(request: Request) -> JSONResponse:
    try:
        found = custom_ships.versions(request.query_params.get("id"))
    except custom_ships.ShipError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except OSError:
        return JSONResponse({"error": "could not read the hangar"}, status_code=503)
    if found is None:
        return JSONResponse({"error": "no such ship"}, status_code=404)
    return JSONResponse({"versions": found})


def _hangar_write(action):
    """A hangar POST: bad input is a 400 with a message for the user, a full disk or a
    read-only volume a 500 that says where to look."""
    async def handler(request: Request) -> JSONResponse:
        body = await _json_body(request)
        if body is None:
            return _bad_body()
        try:
            return action(body, request)
        except custom_ships.ShipError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except OSError:
            logger.exception("Hangar: could not write %s", custom_ships.SHIPS_FILE)
            return JSONResponse({"error": "could not write the hangar (is /app/data writable?)"}, status_code=500)
    return handler


def _not_found(what: str) -> JSONResponse:
    return JSONResponse({"error": f"no such {what}"}, status_code=404)


@_hangar_write
def ships_save(body: dict, request: Request) -> JSONResponse:
    # Under READ_ONLY a save always lands as a new ship, so nothing already in the hangar
    # changes; every other hangar write is refused by the middleware.
    as_new = _admin.view(_admin.is_admin(request.cookies))["read_only"]
    return JSONResponse({"ship": custom_ships.save(body.get("ship"), as_new=as_new)})


@_hangar_write
def ships_check(body: dict, _request: Request) -> JSONResponse:
    # An imported ship file, run through the same checks as a save, with nothing written.
    # The id is dropped so a file can never touch a ship already in the hangar.
    raw = body.get("ship")
    if isinstance(raw, dict):
        raw = {k: v for k, v in raw.items() if k not in ("id", "savedAt")}
    ship = custom_ships.validate(raw)
    del ship["id"], ship["savedAt"]
    return JSONResponse({"ship": ship})


@_hangar_write
def ships_delete(body: dict, _request: Request) -> JSONResponse:
    if not custom_ships.delete(body.get("id")):
        return _not_found("ship")
    return JSONResponse({"trashed": True})


@_hangar_write
def ships_restore(body: dict, _request: Request) -> JSONResponse:
    ship = custom_ships.restore(body.get("id"))
    return JSONResponse({"ship": ship}) if ship else _not_found("ship in the trash")


@_hangar_write
def ships_revert(body: dict, _request: Request) -> JSONResponse:
    ship = custom_ships.revert(body.get("id"), body.get("savedAt"))
    return JSONResponse({"ship": ship}) if ship else _not_found("version")


@_hangar_write
def ships_order(body: dict, _request: Request) -> JSONResponse:
    return JSONResponse({"ships": custom_ships.reorder(body.get("ids"))})


async def admin_unlock(request: Request) -> JSONResponse:
    if not _admin.ENABLED:
        return JSONResponse({"error": "no admin key is set"}, status_code=404)
    address = request.client.host if request.client else ""
    if _admin.blocked(address):
        return JSONResponse({"error": "too many wrong keys; try again in a few minutes"}, status_code=429)
    body = await _json_body(request)
    if body is None:
        return _bad_body()
    # Again after the await: requests that passed the first gate together must not all get a guess.
    if _admin.blocked(address):
        return JSONResponse({"error": "too many wrong keys; try again in a few minutes"}, status_code=429)
    token = _admin.check(address, body.get("key"))
    if token is None:
        return JSONResponse({"error": "wrong key"}, status_code=403)
    response = JSONResponse({"admin": True, **_admin.view(True)})
    response.set_cookie(_admin.COOKIE, token, max_age=_admin.COOKIE_MAX_AGE, path="/", httponly=True,
                        samesite="lax", secure=request.url.scheme == "https")
    return response


async def admin_lock(request: Request) -> JSONResponse:
    response = JSONResponse({"admin": False, **_admin.view(False)})
    if _admin.ENABLED:
        response.delete_cookie(_admin.COOKIE, path="/", httponly=True, samesite="lax",
                               secure=request.url.scheme == "https")
    return response


async def pihole_events(request: Request) -> StreamingResponse:
    return _event_stream(request, 1, add_ws_client, remove_ws_client, reset_watermark)


app = Starlette(
    lifespan=lifespan,
    routes=[
        Route("/", index),
        Route("/api/pihole/stats", pihole_stats),
        Route("/api/pihole/toggle", pihole_toggle, methods=["POST"]),
        Route("/api/pihole/gravity-update", pihole_gravity_update, methods=["POST"]),
        Route("/api/2p/status", two_player_status),
        Route("/api/2p/mode", two_player_set_mode, methods=["POST"]),
        Route("/api/pihole/events", pihole_events),
        Route("/api/pihole/scan", pihole_scan),
        Route("/api/pihole2/stats", pihole2_stats),
        Route("/api/pihole2/toggle", pihole2_toggle, methods=["POST"]),
        Route("/api/pihole2/gravity-update", pihole2_gravity_update, methods=["POST"]),
        Route("/api/pihole2/events", pihole2_events),
        Route("/api/pihole2/scan", pihole2_scan),
        Route("/api/ships", ships_list),
        Route("/api/ships/versions", ships_versions),
        Route("/api/ships/save", ships_save, methods=["POST"]),
        Route("/api/ships/check", ships_check, methods=["POST"]),
        Route("/api/ships/delete", ships_delete, methods=["POST"]),
        Route("/api/ships/restore", ships_restore, methods=["POST"]),
        Route("/api/ships/revert", ships_revert, methods=["POST"]),
        Route("/api/ships/order", ships_order, methods=["POST"]),
        Route("/api/admin/unlock", admin_unlock, methods=["POST"]),
        Route("/api/admin/lock", admin_lock, methods=["POST"]),
        Mount("/static", _GzipStaticFiles(directory=_base / "static"), name="static"),
        Mount("/bg", _OptionalStaticFiles(directory=_base / "static" / "bg", check_dir=False), name="bg"),
    ],
)
app.add_middleware(ResponseHeaderMiddleware)
