"""Secrets never leave the process: canary values in every credential, then
everything ph-intercept emits is searched for them.

Covered outputs: every log record at DEBUG from every logger (ours and the HTTP
library's), with tracebacks; every value returned by the provider surface;
every live event; and, for the whole app, the page, every route's body and
headers, and the startup report. Inputs: passwords, tokens, TOTP codes,
*_FILE secret files, and a password embedded in a URL (user:pass@host).
"""
import asyncio
import importlib
import json
import logging
import os
import sys
from unittest.mock import patch

import httpx
import pytest
from starlette.testclient import TestClient

from tests.test_contract import FAULTS, SIDES, SIDE_IDS, Side

CANARY = "c4n4ry"   # every secret below contains it, and nothing legitimate does


def canaries(provider: str, slot: int) -> dict:
    n = "" if slot == 1 else "2"
    host = f"{provider}{slot}.test"
    if provider == "pihole":
        return {f"PIHOLE{n}_URL": f"http://admin:{CANARY}-url{n}@{host}/api", f"PIHOLE{n}_PASSWORD": f"{CANARY}-pw{n}"}
    if provider == "adguard":
        return {f"ADGUARD{n}_URL": f"http://admin:{CANARY}-url{n}@{host}:3000/control",
                f"ADGUARD{n}_PASSWORD": f"{CANARY}-pw{n}"}
    if provider == "technitium":
        return {f"TECHNITIUM{n}_URL": f"http://admin:{CANARY}-url{n}@{host}:5380",
                f"TECHNITIUM{n}_PASSWORD": f"{CANARY}-pw{n}", f"TECHNITIUM{n}_TOTP": f"{CANARY}-totp{n}"}
    if provider == "telltale":
        return {f"TELLTALE{n}_URL": f"http://admin:{CANARY}-url{n}@{host}:8053",
                f"TELLTALE{n}_TOKEN": f"tt_{slot}_{CANARY}-tok{n}"}
    return {f"BLOCKY{n}_URL": f"http://admin:{CANARY}-url{n}@{host}:4000"}


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []
        self.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))

    def emit(self, record):
        self.lines.append(self.format(record))


@pytest.fixture
def capture():
    root = logging.getLogger()
    handler, level = Capture(), root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)   # as if someone turned logging all the way up
    logging.getLogger("ph-intercept").setLevel(logging.DEBUG)
    yield handler
    root.removeHandler(handler)
    root.setLevel(level)


def leaked(*outputs) -> list[str]:
    return [o for o in outputs if CANARY in o]


def wrong_password(_r):
    return None


SCENARIOS = {"healthy": None, **{k: FAULTS[k] for k in (
    "http-401", "http-429", "http-500", "html-instead-of-json", "truncated-json", "connect-error", "read-timeout")}}


@pytest.mark.parametrize("scenario", SCENARIOS, ids=list(SCENARIOS))
@pytest.mark.parametrize("provider,slot", SIDES, ids=SIDE_IDS)
def test_provider_side_never_leaks(provider, slot, scenario, tmp_path, capture):
    s = Side(provider, slot, tmp_path, canaries(provider, slot) | {"LOG_LEVEL": "debug"})
    assert logging.getLogger("ph-intercept").isEnabledFor(logging.DEBUG)
    s.fake.fault = SCENARIOS[scenario]
    p2_check = importlib.import_module(f"core.{provider}").p2_config_error

    async def go():
        q = await s.connect()
        s.fake.add("a.example.com")
        out = [await s.surface.get_stats(s.client), await s.surface.toggle_blocking(s.client, False, 60),
               await s.surface.toggle_blocking(s.client, True), await s.surface.trigger_filter_update(s.client)]
        await s.ticks()
        if slot == 2:
            out.append(await p2_check(s.client))
        await s.surface.drop_session(s.client)
        await s.client.aclose()
        return out, s.drain(q)
    out, events = asyncio.run(go())
    assert not leaked(*capture.lines, json.dumps(out), json.dumps(events))


# ── The whole app ─────────────────────────────────────────────────────────────

def _fresh_app(env, fake_handler, state_file):
    for m in [k for k in sys.modules if k == "app" or k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=True):
        app = importlib.import_module("app")
    app.mp_set_mode.__globals__["_SESSION_FILE"] = state_file
    app._client = lambda verify: httpx.AsyncClient(transport=httpx.MockTransport(fake_handler))
    return app





def _everything(app_module) -> list[str]:
    out = []
    with TestClient(app_module.app) as c:
        for path in ("/", "/api/pihole/stats", "/api/pihole2/stats", "/api/2p/status"):
            r = c.get(path)
            out += [r.text, json.dumps(dict(r.headers))]
        for path, body in (("/api/pihole/toggle", {"enable": False, "timer": 30}), ("/api/pihole/toggle", {"enable": True}),
                           ("/api/pihole/gravity-update", {}), ("/api/2p/mode", {"mode": "local"}),
                           ("/api/pihole2/toggle", {"enable": False}), ("/api/pihole2/gravity-update", {}),
                           ("/api/2p/mode", {"mode": "off"}), ("/api/nope", {})):
            r = c.post(path, json=body)
            out += [r.text, json.dumps(dict(r.headers))]
        out.append(c.get("/").text)
    return out


@pytest.mark.parametrize("p1,p2", [("pihole", "adguard"), ("adguard", "technitium"), ("technitium", "blocky"),
                                   ("blocky", "pihole"), ("telltale", "adguard"), ("pihole", "telltale"),
                                   ("telltale", "telltale")])
@pytest.mark.parametrize("style", ["new", "legacy"])
def test_whole_app_never_leaks(p1, p2, style, tmp_path, capture):
    from tests.test_contract import FAKES
    fakes = {1: FAKES[p1](tmp_path), 2: FAKES[p2](tmp_path)}
    hosts = {f"{p1}1.test": fakes[1], f"{p2}2.test": fakes[2]}

    def handler(r):
        return hosts[r.url.host].handler(r)

    if style == "legacy":
        env = {"PROVIDER": p1, **canaries(p1, 1), **{k: v for k, v in canaries(p2, 2).items()}}
        if p1 != p2:
            env = {"PROVIDER": p1, **canaries(p1, 1)}
    else:
        root = {"pihole": "", "adguard": ":3000", "technitium": ":5380", "blocky": ":4000", "telltale": ":8053"}
        (tmp_path / "s1").write_text(f"{CANARY}-file1\n")
        (tmp_path / "s2").write_text(f"{CANARY}-file2\n")
        env = {"BLOCKER_URL": f"http://admin:{CANARY}-u1@{p1}1.test{root[p1]}/",
               "BLOCKER_USERNAME": "admin", "BLOCKER_PASSWORD_FILE": str(tmp_path / "s1"),
               "BLOCKER2_URL": f"http://admin:{CANARY}-u2@{p2}2.test{root[p2]}",
               "BLOCKER2_USERNAME": "admin", "BLOCKER2_PASSWORD": f"{CANARY}-pw2",
               "BLOCKER_TOKEN": f"{CANARY}-tok1" if p1 in ("technitium", "telltale") else "",
               "BLOCKER2_TOKEN": f"{CANARY}-tok2" if p2 == "telltale" else "",
               "BLOCKY_LOG_DIR": str(tmp_path / "logs"), "BLOCKY2_LOG_DIR": str(tmp_path / "logs")}
        if p1 in ("technitium", "telltale"):
            env.pop("BLOCKER_USERNAME")
            env.pop("BLOCKER_PASSWORD_FILE")
        (tmp_path / "logs").mkdir(exist_ok=True)
    env["LOG_LEVEL"] = "debug"
    app = _fresh_app(env, handler, tmp_path / "2p_session")
    assert logging.getLogger("ph-intercept").isEnabledFor(logging.DEBUG)
    outputs = _everything(app)
    assert not leaked(*capture.lines, *outputs)


def test_secret_file_contents_never_in_errors(tmp_path, capture):
    from core import settings as S
    bad = tmp_path / "secret-dir"
    bad.mkdir()
    S.resolve({"BLOCKER_URL": "http://h", "BLOCKER_PASSWORD_FILE": str(bad)})
    (tmp_path / "unreadable").write_text(f"{CANARY}-filebody")
    (tmp_path / "unreadable").chmod(0)
    r = S.resolve({"BLOCKER_URL": "http://h", "BLOCKER_TOKEN_FILE": str(tmp_path / "unreadable")})
    assert not leaked(*capture.lines, *r.notes, json.dumps(r.notes))


# ── Credentials stay out of URLs ──────────────────────────────────────────────

@pytest.mark.parametrize("slot", [1, 2])
@pytest.mark.parametrize("old_release", [False, True])
def test_technitium_credentials_never_in_a_url(slot, old_release, tmp_path):
    env = canaries("technitium", slot)
    s = Side("technitium", slot, tmp_path, env)
    seen = []
    handler = s.fake.handler

    def recording(r):
        seen.append(r)
        if old_release and "authorization" in r.headers:
            return httpx.Response(200, json={"status": "error", "errorMessage": "Parameter 'token' missing."})
        return handler(r)

    s.client = httpx.AsyncClient(transport=httpx.MockTransport(recording))

    async def go():
        await s.surface.get_stats(s.client)
        await s.surface.toggle_blocking(s.client, False, 60)
        await s.surface.drop_session(s.client)
        await s.client.aclose()
    asyncio.run(go())
    assert seen and not [str(r.url) for r in seen if CANARY in r.url.query.decode() or "tok-1" in r.url.query.decode()]
