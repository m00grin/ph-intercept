"""The ADMIN tab (ADMIN_KEY, issue #68) in a real browser: it shows only when a key is set, UNLOCK
stays off until something is typed, the field isn't a password field (so password managers leave it
alone) but still draws dots, a wrong key says so in the status spot, and unlock and lock switch the
page in place with no reload. The server side is in test_admin_key.py; here the page's flags and
the unlock routes are stubbed, so the dev server needs no ADMIN_KEY. Sound stays off.

Requires the dev server running on http://localhost:8005.
"""
import json

import pytest
from playwright.sync_api import Page, Route

BASE = "http://localhost:8005"
LOCKED = {"admin": False, "read_only": True, "hide_client": True, "hide_domain": True}
OPEN = {"admin": True, "read_only": False, "hide_client": False, "hide_domain": False}


def serve_page(page: Page, enabled: bool, view: dict, loads: list):
    def handle(route: Route):
        loads.append(1)
        html = route.fetch().text()
        for name, value in (("ADMIN_ENABLED", enabled), ("ADMIN", view["admin"]), ("READ_ONLY", view["read_only"]),
                            ("HIDE_CLIENT", view["hide_client"]), ("HIDE_DOMAIN", view["hide_domain"])):
            html = html.replace(f"window.{name} = false", f"window.{name} = {json.dumps(value)}", 1)
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
    page.route(BASE + "/", handle)


def reply(status, body):
    return lambda r: r.fulfill(status=status, content_type="application/json", body=json.dumps(body))


@pytest.fixture
def errors(page: Page):
    seen = []
    page.on("pageerror", lambda e: seen.append(str(e)))
    page.add_init_script("localStorage.setItem('ph_sound', JSON.stringify({on: false, db: -12}));")
    return seen


def open_admin(page: Page):
    page.goto(BASE + "/")
    page.wait_for_function("() => window.PhSettings && window._gameApplyView")
    page.evaluate("() => window.PhSettings.open('admin')")


def tabs(page: Page):
    return page.locator("#settings-win .set-tab").all_inner_texts()


def state(page: Page):
    return page.locator("#settings-win .set-state").inner_text()


def flags(page: Page):
    return page.evaluate("() => ({admin: window.ADMIN, read_only: window.READ_ONLY, hide_client: window.HIDE_CLIENT, "
                         "hide_domain: window.HIDE_DOMAIN})")


def test_no_admin_tab_without_a_key(page: Page, errors):
    serve_page(page, False, LOCKED, [])
    page.goto(BASE + "/")
    page.wait_for_function("() => window.PhSettings")
    page.evaluate("() => window.PhSettings.open()")
    assert "ADMIN" not in tabs(page) and "AUDIO" in tabs(page)
    assert not errors


def test_the_field_stays_out_of_password_managers_and_unlock_needs_a_key(page: Page, errors):
    serve_page(page, True, LOCKED, [])
    open_admin(page)
    field = page.locator("#settings-win input.set-key")
    dots = page.evaluate("() => CSS.supports('-webkit-text-security', 'disc')")
    assert field.get_attribute("type") == ("text" if dots else "password")
    if dots:
        assert field.evaluate("el => getComputedStyle(el).webkitTextSecurity") == "disc"
    assert field.get_attribute("autocomplete") == "off"
    for attr in ("data-1p-ignore", "data-lpignore", "data-bwignore", "data-form-type"):
        assert field.get_attribute(attr) is not None, attr
    assert page.locator("#settings-win form").count() == 0
    go = page.get_by_role("button", name="UNLOCK")
    assert go.is_disabled()
    field.fill("   ")
    assert go.is_disabled(), "spaces alone don't count"
    field.fill("k")
    assert go.is_enabled()
    field.fill("")
    assert go.is_disabled()
    assert not errors


def test_a_wrong_key_says_so_and_unlock_switches_in_place(page: Page, errors):
    loads, sent = [], []

    def unlock(route: Route):
        body = json.loads(route.request.post_data or "{}")
        sent.append((route.request.url, body))
        good = body.get("key") == "correct horse battery"
        route.fulfill(status=200 if good else 403, content_type="application/json",
                      body=json.dumps(OPEN if good else {"error": "wrong key"}))
    serve_page(page, True, LOCKED, loads)
    page.route(BASE + "/api/admin/unlock", unlock)
    open_admin(page)
    assert state(page) == "LOCKED" and "PLAYERS" not in tabs(page)
    field = page.locator("#settings-win input.set-key")

    field.fill("not the key at all")
    field.press("Enter")
    page.wait_for_function("() => document.querySelector('#settings-win .set-state').textContent === 'WRONG KEY'")
    assert field.input_value() == "" and page.get_by_role("button", name="UNLOCK").is_disabled()
    field.type("c")
    assert state(page) == "LOCKED", "typing again clears the warning"

    field.fill("correct horse battery")
    page.get_by_role("button", name="UNLOCK").click()
    page.wait_for_function("() => window.ADMIN === true")
    assert flags(page) == OPEN
    assert len(loads) == 1, "no reload"
    page.wait_for_function("() => document.querySelector('#settings-win .set-state').textContent === 'UNLOCKED'")
    assert "PLAYERS" in tabs(page) and "ADMIN" in tabs(page)
    assert page.get_by_role("button", name="LOCK").is_visible()
    assert [b["key"] for _, b in sent] == ["not the key at all", "correct horse battery"]
    assert all("correct" not in url for url, _ in sent) and "correct" not in page.url
    assert not errors


def test_too_many_tries_says_to_wait(page: Page, errors):
    serve_page(page, True, LOCKED, [])
    page.route(BASE + "/api/admin/unlock", reply(429, {"error": "too many wrong keys; try again in a few minutes"}))
    open_admin(page)
    page.locator("#settings-win input.set-key").fill("whatever key")
    page.get_by_role("button", name="UNLOCK").click()
    page.wait_for_function("() => document.querySelector('#settings-win .set-error').textContent.length > 0")
    assert page.locator("#settings-win .set-error").inner_text() == "Too many tries. Wait a few minutes."
    assert not errors


def test_lock_switches_back_in_place(page: Page, errors):
    loads, locks = [], []
    serve_page(page, True, OPEN, loads)
    page.route(BASE + "/api/admin/lock", lambda r: (locks.append(1), reply(200, LOCKED)(r)))
    open_admin(page)
    assert state(page) == "UNLOCKED" and page.locator("#settings-win input.set-key").count() == 0
    page.get_by_role("button", name="LOCK").click()
    page.wait_for_function("() => window.ADMIN === false")
    assert flags(page) == LOCKED and locks == [1] and len(loads) == 1, "no reload"
    page.wait_for_function("() => document.querySelector('#settings-win .set-state').textContent === 'LOCKED'")
    assert "PLAYERS" not in tabs(page)
    assert not errors


@pytest.mark.parametrize("width", [1280, 400])
def test_admin_sits_at_the_foot_of_the_tabs(page: Page, errors, width):
    serve_page(page, True, OPEN, [])
    page.set_viewport_size({"width": width, "height": 800})
    open_admin(page)
    assert tabs(page)[-1] == "ADMIN", "ADMIN is always last; new tabs go above it"
    box = lambda sel: page.locator(sel).bounding_box()
    admin, players, version = box("#settings-win .set-tab.foot"), box("#settings-win .set-tab >> nth=1"), box("#settings-win .set-version")
    if width > 560:   # a column: ADMIN pushed down to just above the version, a gap above it
        assert admin["y"] - (players["y"] + players["height"]) > 100
        assert 0 <= version["y"] - (admin["y"] + admin["height"]) < 20
    else:             # phones, a row: ADMIN last, pushed right when there's room, then the version
        assert admin["x"] >= players["x"] + players["width"]
        assert 0 <= version["x"] - (admin["x"] + admin["width"]) < 20
    assert not errors
