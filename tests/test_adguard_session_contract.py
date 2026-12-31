"""AdGuard Home's session login (_SessionAuth), step by step with a fake clock: what it
sends, when it logs in, backs off, or falls back to Basic Auth. Written from the mutmut
survivors of 2026-11-24."""
import asyncio
import base64
import json
import os
import sys
from unittest.mock import patch

import httpx
import pytest

BASE = "http://ag.test/control"


def _fresh():
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    env = {"ADGUARD_URL": BASE, "ADGUARD_USERNAME": "admin", "ADGUARD_PASSWORD": "pw",
           "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    with patch.dict(os.environ, env, clear=True):
        import core.adguard as ag
        return ag


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def env():
    ag = _fresh()
    clock = Clock()
    with patch.object(ag.time, "monotonic", clock):
        yield ag, ag._SessionAuth(BASE, ("admin", "pw")), clock


def drive(sa, answer, *, headers=None, method="GET"):
    """Run one request through the auth flow; answer(request) gives each response."""
    req = httpx.Request(method, f"{BASE}/status", headers=headers or {})

    async def go():
        sent = []
        gen = sa.async_auth_flow(req)
        r = await gen.__anext__()
        while True:
            sent.append(r)
            try:
                r = await gen.asend(answer(r))
            except StopAsyncIteration:
                return sent
    return asyncio.run(go())


def reply(status=200, cookie=None, json_body=True):
    def make(r):
        headers = {"content-type": "application/json"} if json_body else {"content-type": "text/html"}
        if cookie and r.url.path.endswith("/login"):
            headers["set-cookie"] = f"agh_session={cookie}; Path=/"
        return httpx.Response(status, headers=headers, request=r, content=b"{}")
    return make


def by_path(**codes):
    def make(r):
        part = r.url.path.rsplit("/", 1)[1]
        status, cookie = codes.get(part, (200, None))
        return reply(status, cookie)(r)
    return make


def test_starts_empty():
    ag = _fresh()
    sa = ag._SessionAuth(BASE, ("u", "p"))
    assert (sa.cookie, sa._basic_until, sa._retry_at, sa._delay) == (None, 0.0, 0.0, 0.0)


def test_login_request_then_the_cookie(env):
    ag, sa, clock = env
    sent = drive(sa, by_path(login=(200, "abc")), headers={"User-Agent": "ua-test", "Cookie": "x=1"})
    login, req = sent
    assert login.method == "POST" and str(login.url) == f"{BASE}/login"
    assert json.loads(login.content) == {"name": "admin", "password": "pw"}
    assert login.headers["User-Agent"] == "ua-test"
    assert req.headers["Cookie"] == "agh_session=abc"
    assert sa.cookie == "abc" and sa._retry_at == 0.0


def test_login_without_a_user_agent_names_the_app(env):
    ag, sa, clock = env
    login = drive(sa, by_path(login=(200, "abc")))[0]
    assert login.headers["User-Agent"] == "ph-intercept"


def test_a_working_cookie_resets_the_back_off(env):
    ag, sa, clock = env
    drive(sa, by_path(login=(200, "abc")))
    assert sa._delay == 2.0
    sent = drive(sa, reply(200))
    assert len(sent) == 1 and sa._delay == 0.0


@pytest.mark.parametrize("status", [401, 403])
def test_a_rejected_cookie_logs_in_again(env, status):
    ag, sa, clock = env
    sa.cookie = "old"
    calls = []

    def answer(r):
        calls.append(r)
        if len(calls) == 1:
            return reply(status)(r)
        return by_path(login=(200, "new"))(r)
    sent = drive(sa, answer)
    assert [str(r.url).rsplit("/", 1)[1] for r in sent] == ["status", "login", "status"]
    assert sent[-1].headers["Cookie"] == "agh_session=new"


def test_other_errors_keep_the_cookie(env):
    ag, sa, clock = env
    sa.cookie, sa._delay = "old", 4.0
    assert len(drive(sa, reply(404))) == 1 and sa.cookie == "old" and sa._delay == 0.0


def test_login_without_a_cookie_uses_basic_auth_for_a_minute(env):
    ag, sa, clock = env
    sent = drive(sa, by_path(login=(200, None)), headers={"Cookie": "x=1"})
    assert sa._basic_until == 1060.0
    req = sent[-1]
    assert "Cookie" not in req.headers
    assert req.headers["Authorization"] == "Basic " + base64.b64encode(b"admin:pw").decode()
    clock.t = 1059.9
    sent = drive(sa, reply(200), headers={"Cookie": "x=1"})
    assert len(sent) == 1 and "Authorization" in sent[0].headers and "Cookie" not in sent[0].headers
    clock.t = 1060.0
    sent = drive(sa, by_path(login=(200, "abc")))
    assert [str(r.url).rsplit("/", 1)[1] for r in sent] == ["login", "status"]


def test_basic_auth_after_login_in_the_same_request(env):
    ag, sa, clock = env

    def answer(r):
        if r.url.path.endswith("/login"):
            return reply(200)(r)
        return reply(401)(r)
    drive(sa, answer)
    assert sa._delay == 4.0 and sa._basic_until == 0.0


def test_failed_logins_back_off_and_go_out_bare(env):
    ag, sa, clock = env
    drive(sa, by_path(login=(500, None)))
    assert sa._delay == 2.0 and sa._retry_at == 1002.0
    clock.t = 1001.9
    sent = drive(sa, reply(200), headers={"Cookie": "x=1", "Authorization": "Basic x"})
    assert len(sent) == 1 and "Cookie" not in sent[0].headers and "Authorization" not in sent[0].headers
    clock.t = 1002.0
    sent = drive(sa, by_path(login=(500, None)))
    assert str(sent[0].url).endswith("/login")
    assert sa._delay == 4.0


def test_a_rate_limited_login_waits_a_minute(env):
    ag, sa, clock = env
    drive(sa, by_path(login=(429, None)))
    assert sa._delay == 60.0 and sa._retry_at == 1060.0


def test_back_off_doubles_to_thirty_seconds(env):
    ag, sa, clock = env
    seen = []
    for _ in range(6):
        sa._backoff()
        seen.append(sa._delay)
    assert seen == [2.0, 4.0, 8.0, 16.0, 30.0, 30.0]
    sa._basic_until = 5000.0
    sa._backoff(rate_limited=True)
    assert sa._delay == 60.0 and sa._retry_at == 1060.0 and sa._basic_until == 0.0
    sa._delay = 0.0
    sa._backoff()
    assert sa._delay == 2.0


@pytest.mark.parametrize("status, method, json_body, backs_off, resets", [
    (401, "GET", True, True, False),
    (403, "POST", True, True, False),
    (404, "GET", True, False, False),
    (400, "GET", True, False, False),
    (399, "GET", True, False, True),
    (200, "GET", False, True, False),
    (200, "POST", False, False, True),
    (200, "GET", True, False, True),
])
def test_basic_auth_replies(env, status, method, json_body, backs_off, resets):
    ag, sa, clock = env
    sa._delay = 4.0
    req = httpx.Request(method, f"{BASE}/status")
    sa._check_basic(req, reply(status, json_body=json_body)(req))
    if backs_off:
        assert sa._delay == 8.0
    else:
        assert sa._delay == (0.0 if resets else 4.0)


def test_basic_auth_without_a_content_type_counts_as_not_json(env):
    ag, sa, clock = env
    req = httpx.Request("GET", f"{BASE}/status")
    sa._check_basic(req, httpx.Response(200, request=req))
    assert sa._delay == 2.0
