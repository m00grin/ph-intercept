"""1.5.5 hardening: what the cross-site guard lets through, and request-body
validation. The refusals themselves, on every route, are in test_http_surface."""

import inspect
import sys

import pytest
from starlette.testclient import TestClient

from tests.test_api import _make_app

POST_ROUTES = [
    ("/api/pihole/toggle", {"enable": False, "timer": 86400}),
    ("/api/pihole/gravity-update", None),
    ("/api/2p/mode", {"mode": "off"}),
    ("/api/pihole2/toggle", {"enable": False}),
    ("/api/pihole2/gravity-update", None),
    ("/api/ships/save", {"ship": None}),
    ("/api/ships/check", {"ship": None}),
    ("/api/ships/delete", {"id": "no-such-ship"}),
    ("/api/ships/restore", {"id": "no-such-ship"}),
    ("/api/ships/revert", {"id": "no-such-ship"}),
    ("/api/ships/order", {"order": []}),
    ("/api/admin/unlock", {"key": "x"}),
    ("/api/admin/lock", None),
]


@pytest.fixture
def client(tmp_path):
    app = _make_app()
    sys.modules["core.multiplayer"]._SESSION_FILE = tmp_path / ".2p_session"
    with TestClient(app) as c:
        yield c, sys.modules["app"]


def _post(c, path, body, headers=None, raw=None, ctype=None):
    h = dict(headers or {})
    if raw is not None:
        if ctype:
            h["Content-Type"] = ctype
        return c.post(path, content=raw, headers=h)
    if body is not None:
        return c.post(path, json=body, headers=h)
    return c.post(path, headers=h)


def test_route_list_matches_the_app(client):
    from starlette.routing import Route
    _, mod = client
    live = sorted(r.path for r in mod.app.routes if isinstance(r, Route) and "POST" in r.methods)
    assert sorted(p for p, _ in POST_ROUTES) == live


def test_cross_site_toggle_never_reaches_backend(client):
    c, mod = client
    inspect.unwrap(mod.toggle_blocking).reset_mock()
    inspect.unwrap(mod.trigger_filter_update).reset_mock()
    c.post("/api/pihole/toggle", content='{"enable": false, "timer": 86400}',
           headers={"Content-Type": "text/plain", "Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"})
    c.post("/api/pihole/gravity-update", headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"})
    inspect.unwrap(mod.toggle_blocking).assert_not_called()
    inspect.unwrap(mod.trigger_filter_update).assert_not_called()


@pytest.mark.parametrize("ctype", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", ""])
def test_old_browser_simple_request_with_origin_refused(client, ctype):
    c, mod = client
    inspect.unwrap(mod.toggle_blocking).reset_mock()
    h = {"Origin": "https://evil.example"}
    if ctype:
        h["Content-Type"] = ctype
    r = c.post("/api/pihole/toggle", content='{"enable": false}', headers=h)
    assert r.status_code == 403
    inspect.unwrap(mod.toggle_blocking).assert_not_called()


@pytest.mark.parametrize("path,body", POST_ROUTES)
def test_same_origin_browser_posts_allowed(client, path, body):
    c, _ = client
    r = c.post(path, json=body if body is not None else None,
               headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver", "Content-Type": "application/json"})
    assert r.status_code != 403


def test_same_origin_toggle_reaches_backend(client):
    c, mod = client
    inspect.unwrap(mod.toggle_blocking).reset_mock()
    r = c.post("/api/pihole/toggle", json={"enable": False, "timer": 30},
               headers={"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"})
    assert r.status_code == 200
    inspect.unwrap(mod.toggle_blocking).assert_called_once()
    assert inspect.unwrap(mod.toggle_blocking).call_args.args[1:] == (False, 30)


def test_json_content_type_with_charset_allowed(client):
    c, _ = client
    r = c.post("/api/pihole/toggle", content='{"enable": true}',
               headers={"Origin": "http://testserver", "Content-Type": "application/json; charset=utf-8"})
    assert r.status_code == 200


def test_reverse_proxy_origin_differs_from_host_allowed(client):
    c, _ = client
    r = c.post("/api/pihole/toggle", json={"enable": True},
               headers={"Origin": "https://intercept.example.com", "Host": "ph-intercept:4653", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200


def test_sec_fetch_site_none_allowed(client):
    c, _ = client
    r = c.post("/api/pihole/toggle", json={"enable": True}, headers={"Sec-Fetch-Site": "none"})
    assert r.status_code == 200


@pytest.mark.parametrize("path,body", POST_ROUTES)
def test_headerless_clients_unchanged(client, path, body):
    c, _ = client
    r = _post(c, path, body)
    assert r.status_code != 403


def test_curl_gravity_update_without_content_type_still_works(client):
    c, mod = client
    inspect.unwrap(mod.trigger_filter_update).reset_mock()
    r = c.post("/api/pihole/gravity-update")
    assert r.status_code == 200
    inspect.unwrap(mod.trigger_filter_update).assert_called_once()


@pytest.mark.parametrize("path", ["/", "/api/pihole/stats", "/api/2p/status", "/static/css/game.css"])
def test_cross_site_gets_still_served(client, path):
    c, _ = client
    r = c.get(path, headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://dashboard.example"})
    assert r.status_code == 200


@pytest.mark.parametrize("path", ["/api/pihole/toggle", "/api/2p/mode"])
@pytest.mark.parametrize("raw", ["not json", "[1, 2]", '"string"', "42", "null", ""])
def test_bad_bodies_get_400_not_500(client, path, raw):
    c, _ = client
    r = c.post(path, content=raw, headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json() == {"error": "request body must be a JSON object"}


def test_pihole2_toggle_unconfigured_still_reports_not_configured(client):
    c, _ = client
    r = c.post("/api/pihole2/toggle", content="not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json() == {"error": "not configured"}


def test_valid_toggle_shapes_unchanged(client):
    c, mod = client
    for body, expect in [
        ({"enable": True}, (True, None)),
        ({"enable": False, "timer": 300}, (False, 300)),
        ({"enable": False, "timer": "300"}, (False, 300)),
        ({"enable": False, "timer": 0}, (False, None)),
        ({"enable": False, "timer": "junk"}, (False, None)),
        ({}, (True, None)),
    ]:
        inspect.unwrap(mod.toggle_blocking).reset_mock()
        r = c.post("/api/pihole/toggle", json=body)
        assert r.status_code == 200, body
        assert inspect.unwrap(mod.toggle_blocking).call_args.args[1:] == expect, body


from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from tests.test_2p_routes import _make_2p_app_configured


def _probe_clients(session=None, post_exc=None, delete_exc=None):
    c1 = AsyncMock(spec=httpx.AsyncClient)
    c2 = AsyncMock(spec=httpx.AsyncClient)
    if post_exc:
        c2.post.side_effect = post_exc
    else:
        resp = MagicMock()
        resp.json.return_value = {"session": session or {}}
        c2.post.return_value = resp
    if delete_exc:
        c2.delete.side_effect = delete_exc
    return c1, c2


def _enable_local(tmp_path, c1, c2):
    app, _ = _make_2p_app_configured(tmp_path, pihole2_url="http://pihole2:8053/api")
    with patch("httpx.AsyncClient", side_effect=[c1, c2]):
        with TestClient(app) as c:
            return c.post("/api/2p/mode", json={"mode": "local"})


def test_p2_probe_logs_out_its_session(tmp_path):
    c1, c2 = _probe_clients({"valid": True, "sid": "probe-sid-123"})
    r = _enable_local(tmp_path, c1, c2)
    assert r.status_code == 200 and r.json()["mode"] == "local"
    deletes = [call for call in c2.delete.call_args_list if call.args and call.args[0].endswith("/auth")]
    assert len(deletes) == 1
    assert deletes[0].kwargs["headers"] == {"X-FTL-SID": "probe-sid-123"}


def test_p2_probe_passwordless_pihole_no_logout_needed(tmp_path):
    c1, c2 = _probe_clients({"valid": True})
    r = _enable_local(tmp_path, c1, c2)
    assert r.status_code == 200 and r.json()["mode"] == "local"
    c2.delete.assert_not_called()


def test_p2_probe_logout_failure_does_not_block_enable(tmp_path):
    c1, c2 = _probe_clients({"valid": True, "sid": "s"}, delete_exc=httpx.ConnectError("gone"))
    r = _enable_local(tmp_path, c1, c2)
    assert r.status_code == 200 and r.json()["mode"] == "local"


def test_p2_probe_bad_password_message_unchanged(tmp_path):
    c1, c2 = _probe_clients({"valid": False})
    r = _enable_local(tmp_path, c1, c2)
    assert r.status_code == 400
    assert r.json() == {"error": "Pi-hole 2 authentication failed. Check PIHOLE2_PASSWORD"}
    c2.delete.assert_not_called()


def test_p2_probe_unreachable_message_unchanged(tmp_path):
    c1, c2 = _probe_clients(post_exc=httpx.ConnectError("refused"))
    r = _enable_local(tmp_path, c1, c2)
    assert r.status_code == 400
    assert r.json() == {"error": "Could not reach Pi-hole 2. Check PIHOLE2_URL"}


def test_p2_probe_non_json_reply_message_unchanged(tmp_path):
    c1, c2 = _probe_clients()
    c2.post.return_value.json.side_effect = ValueError("not json")
    r = _enable_local(tmp_path, c1, c2)
    assert r.status_code == 400
    assert r.json() == {"error": "Could not reach Pi-hole 2. Check PIHOLE2_URL"}


@pytest.mark.parametrize("provider,name", [("pihole", "Pi-hole"), ("adguard", "AdGuard Home"), ("technitium", "Technitium DNS"), ("bogus", "Pi-hole")])
def test_meta_description_names_the_provider(provider, name):
    import re as _re
    from starlette.templating import Jinja2Templates
    from pathlib import Path
    t = Jinja2Templates(directory=Path(__file__).parent.parent / "templates")
    html = t.get_template("index.html").render(
        provider=provider, bg_mode="dark", pihole_dashboard="", p2_dashboard="", two_player_enabled=True,
        read_only=False, hide_client=False, hide_domain=False,
        bg_config={}, sky_presets={},
    )
    m = _re.search(r'<meta name="description" content="([^"]*)">', html)
    assert m and m.group(1) == f"{name} network dashboard with an interceptor-class defense grid. Monitor DNS queries and block threats in real time."


def test_p2_probe_rate_limited_says_so(tmp_path):
    c1, c2 = _probe_clients({"valid": False})
    c2.post.return_value.status_code = 429
    c2.post.return_value.json.return_value = {"error": {"key": "rate_limiting", "message": "Rate-limiting login attempts"}}
    r = _enable_local(tmp_path, c1, c2)
    assert r.status_code == 400
    assert r.json() == {"error": "Pi-hole 2 is rate-limiting logins. Wait a few seconds and try again"}


def test_p2_probe_plain_401_message_unchanged(tmp_path):
    c1, c2 = _probe_clients({"valid": False})
    c2.post.return_value.status_code = 401
    r = _enable_local(tmp_path, c1, c2)
    assert r.json() == {"error": "Pi-hole 2 authentication failed. Check PIHOLE2_PASSWORD"}
