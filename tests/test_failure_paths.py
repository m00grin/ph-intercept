"""The rare paths: a server that vanishes mid-goodbye, a file that disappears between two looks, a bad entry in
a saved file. Each one has to end quietly, with the right answer and nothing lost."""
import asyncio
import json
import logging
import os
import platform
import ssl
from unittest.mock import patch

import httpx
import pytest
from starlette.testclient import TestClient

from tests.test_contract import Side
from tests.test_hangar import env as hangar_env, ship  # noqa: F401  (hangar_env is a fixture)
from tests.test_http_surface import build

PROVIDERS = ["pihole", "adguard", "technitium", "blocky", "telltale"]


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def dead(_request):
    raise httpx.ConnectError("gone")


# ── The app ─────────────────────────────────────────────────────────────────

def test_goodbyes_that_fail_never_block_shutdown(tmp_path, caplog):
    app = build(tmp_path, ADMIN_KEY_FILE=str(tmp_path / "nowhere"))

    async def fail(_client):
        raise RuntimeError("the ad-blocker is gone")
    app.drop_session = app.drop_p2_session = fail
    with caplog.at_level(logging.WARNING, logger="ph-intercept"), TestClient(app.app) as c:
        assert c.get("/api/2p/status").status_code == 200
    assert "ADMIN_KEY_FILE: could not read" in caplog.text


def test_a_mounted_bg_folder_is_served(tmp_path):
    app = build(tmp_path)
    (tmp_path / "bg").mkdir()
    (tmp_path / "bg" / "sky.jpg").write_bytes(b"jpg")
    for r in app.app.routes:
        if getattr(r, "name", "") == "bg":
            r.app.directory = str(tmp_path / "bg")
            r.app.all_directories = [str(tmp_path / "bg")]
    with TestClient(app.app) as c:
        assert c.get("/bg/sky.jpg").content == b"jpg"
        assert c.get("/bg/missing.jpg").status_code == 404


def test_stats_that_are_not_numbers_read_as_unknown(tmp_path):
    app = build(tmp_path)
    out = app._stats_payload({"queries": True, "blocked": float("nan"), "percent": 1.5, "blocking": "yes"})
    assert (out["queries"], out["blocked"], out["percent"], out["blocking"]) == (None, None, 1.5, None)


@pytest.mark.asyncio
async def test_a_replaced_stats_read_does_not_touch_the_new_one(tmp_path):
    app = build(tmp_path)
    gate = asyncio.Event()

    async def slow():
        await gate.wait()
        return {"queries": 1}
    first = asyncio.ensure_future(app._shared_stats(1, slow))
    await asyncio.sleep(0)
    app._stats_share[1]["task"] = marker = object()      # a reconnect started over meanwhile
    gate.set()
    assert await first == {"queries": 1}
    await asyncio.sleep(0)
    assert app._stats_share[1]["task"] is marker and app._stats_share[1]["data"] is None


def test_versions_of_an_unreadable_hangar_is_a_503(hangar_env, monkeypatch):  # noqa: F811
    app, cs, _ = hangar_env
    monkeypatch.setattr(cs, "versions", lambda _id: (_ for _ in ()).throw(OSError("busy")))
    with TestClient(app.app) as c:
        assert c.get("/api/ships/versions", params={"id": "abcdefgh"}).status_code == 503


# ── The hangar's checks ─────────────────────────────────────────────────────

@pytest.mark.parametrize("bad", [
    {"rows": [1, 2, 3]}, {"guns": ["laser"]}, {"flares": "x"}, {"flares": [{}] * 9}, {"flares": ["x"]},
    {"flares": [{"c": 1, "r": 1, "size": 1, "len": 1, "shape": "star"}]}, {"quotes": "hi"}, {"quotes": [5]},
    {"quotes": ["a" * 141]}, {"quotes": [f"line {n}" for n in range(9)]}, {"split": 99},
])
def test_every_bad_ship_is_refused(hangar_env, bad):  # noqa: F811
    _, cs, _ = hangar_env
    with pytest.raises(cs.ShipError):
        cs.save(ship(**bad))


def test_blank_quotes_are_dropped_and_a_split_is_kept(hangar_env):  # noqa: F811
    _, cs, _ = hangar_env
    s = cs.save(ship(quotes=["  ", "hello   there"], split=2))
    assert s["quotes"] == ["hello there"] and s["split"] == 2


def test_junk_beside_good_entries_is_skipped(hangar_env):  # noqa: F811
    _, cs, clock = hangar_env
    good = cs.save(ship(name="good"))
    now = int(clock.t)
    cs.SHIPS_FILE.write_text(json.dumps({"ships": [good], "versions": {good["id"]: [{"rows": 1}]},
                                         "trash": [{"ship": {"rows": 1}, "deletedAt": now}, {"ship": good, "deletedAt": "x"}]}))
    st = cs._read()
    assert st["ships"] and st["versions"] == {} and st["trash"] == []


def test_restore_finds_the_right_one_and_a_full_hangar_says_so(hangar_env):  # noqa: F811
    _, cs, _ = hangar_env
    a, b = cs.save(ship(name="a")), cs.save(ship(name="b"))
    cs.delete(a["id"])
    cs.delete(b["id"])
    assert cs.restore(a["id"])["name"] == "A" and cs.restore(b["id"])["name"] == "B"
    cs.delete(b["id"])
    while len(cs.load()) < cs.MAX_SHIPS:
        cs.save(ship())
    with pytest.raises(cs.ShipError, match="holds"):
        cs.restore(b["id"])
    assert cs.restore("nosuchship") is None
    for bad in (True, "yesterday", 1.5):
        with pytest.raises(cs.ShipError):
            cs.revert(a["id"], bad)


# ── Shared pieces ───────────────────────────────────────────────────────────

def test_certificate_trouble_is_found_inside_other_errors(tmp_path):
    build(tmp_path)
    from core.notice import certificate_problem
    cert = ssl.SSLCertVerificationError("x")
    cert.verify_message = "certificate has expired"
    outer = httpx.ConnectError("failed")
    outer.__cause__ = cert
    assert certificate_problem(outer) == "certificate has expired"
    assert certificate_problem(ValueError("other")) is None and certificate_problem(None) is None


def test_domains_are_left_alone_without_hide_domain(tmp_path):
    build(tmp_path)
    from core import redact
    assert redact.public_domain("Ads.Example") == "Ads.Example"


def test_an_unlocked_browser_can_scan_a_ship_named_by_its_stand_in(tmp_path):
    build(tmp_path, HIDE_DOMAIN="true")
    from core import redact, scan
    token = redact.public_domain("ads.example")
    assert token != "ads.example"
    assert scan.resolve(token, admin=True) == scan.resolve(token) == "ads.example"
    assert scan.resolve("0123456789abcdef", admin=True) == "0123456789abcdef" and scan.resolve("0123456789abcdef") is None
    assert scan.resolve("ads.example", admin=True) == "ads.example" and scan.resolve("ads.example") is None
    assert scan._number(True) is False


@pytest.mark.parametrize("raw, shown", [
    ("http://user:pw@[bad/x", "http://[bad/x"), ("user:pw@host:80/x", "host:80/x"), ("host/x@y", "host/x@y"),
    ("a@b://user:pw@host/x", "host/x"),
])
def test_a_password_in_a_broken_address_is_never_shown(tmp_path, raw, shown):
    build(tmp_path)
    from core import settings as s
    assert s.display_url(raw) == shown
    assert "pw" not in s.display_url(raw)


def test_addresses_that_cannot_be_read_say_so(tmp_path):
    build(tmp_path)
    from core import settings as s
    assert s.root_url(" http://[bad/ ") == "http://[bad"
    r = s.resolve({"BLOCKER_URL": "http://[bad", "BLOCKER_TYPE": "pihole", "BLOCKER_PASSWORD": "x"})
    assert "isn't a valid address" in str(r)
    r = s.resolve({"PIHOLE_URL": "http://[bad", "PIHOLE_PASSWORD": "x"})
    assert any("isn't a valid address" in n for n in r.notes)


def test_a_secret_file_that_is_not_text_is_a_note_not_a_crash(tmp_path):
    build(tmp_path)
    from core import settings as s
    key = tmp_path / "key"
    key.write_bytes(b"\xff\xfe\x00k\x00")
    notes = []
    assert s._read_secret("ADMIN_KEY", str(key), notes) is None
    assert "isn't text" in notes[0]
    app = build(tmp_path, ADMIN_KEY_FILE=str(key))
    with TestClient(app.app) as c:
        assert c.get("/").status_code == 200


@pytest.mark.asyncio
async def test_an_ad_blocker_still_being_found_answers_every_call(tmp_path):
    build(tmp_path)
    from core.providers import Slot
    slot = Slot(1)
    slot.reset_watermark()
    await slot.drop_session(None)
    assert "error" in await slot.scan(None, "a.example") and await slot.get_stats(None) is None


# ── Every ad-blocker ────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("slot", [1, 2])
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_poller_outlives_an_error(provider, slot, tmp_path):
    side = Side(provider, slot, tmp_path)
    q = await side.connect()
    calls = []

    def boom(*_a, **_k):
        calls.append(1)
        raise RuntimeError("unexpected")
    names = [n for n in ("_broadcast", "_p2_broadcast", "send", "_poll_tick", "_fetch_events") if hasattr(side.module, n)]
    saved = {n: getattr(side.module, n) for n in names}
    for n in names:
        setattr(side.module, n, boom)
    side.fake.add("lost.example", "blocked")
    await side.ticks(4)
    assert calls, "nothing failed, so nothing was tested"
    for n, f in saved.items():
        setattr(side.module, n, f)
    side.drain(q)
    side.fake.add("next.example", "blocked")
    await side.ticks(6)
    assert "next.example" in [e["domain"] for e in side.drain(q)], "the poller never came back"


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", [1, 2])
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_logging_out_of_a_dead_server_is_quiet(provider, slot, tmp_path):
    side = Side(provider, slot, tmp_path)
    await side.surface.get_stats(side.client)
    async with client(dead) as gone:
        await side.surface.drop_session(gone)
        await side.surface.drop_session(gone)
        assert not isinstance(await side.surface.get_stats(gone), str)


@pytest.mark.asyncio
async def test_adguard_logout_failure_forgets_the_cookie(tmp_path):
    side = Side("adguard", 1, tmp_path)
    creds = side.module._p1_auth()
    session = next(iter(side.module._sessions.values()), None)
    if session is None:
        await side.surface.get_stats(side.client)
        session = next(iter(side.module._sessions.values()))
    key = next(k for k, v in side.module._sessions.items() if v is session)
    session.cookie = "abc"
    async with client(dead) as gone:
        await side.module._logout(gone, *key)
    assert session.cookie is None and creds


def test_blocky_log_files_that_vanish_between_looks(tmp_path):
    side = Side("blocky", 1, tmp_path)
    b, inst = side.module, side.module._p1
    logs = tmp_path / "vanish"
    logs.mkdir()
    inst.log_dir = str(logs) if hasattr(inst, "log_dir") else None
    day1, day2 = logs / "2026-11-20_ALL.log", logs / "2026-11-21_ALL.log"
    day1.write_text("x\n")
    real = os.scandir

    class Entry:
        def __init__(self, e):
            self.e, self.name, self.path, self.is_file = e, e.name, e.path, e.is_file

        def stat(self):
            raise FileNotFoundError(self.name)

    class Listing(list):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False
    with patch.object(b.os, "scandir", lambda p: Listing(Entry(e) for e in real(p))):
        assert not b._scan_logs(inst)
    # The old day's file goes away just as the new one starts: the new one is read from its start.
    inst.path, inst.offset, inst.sizes, inst.warm, inst.last_scan = str(day1), 2, {str(day1): 2}, True, 0.0
    day2.write_text("new\n")
    read = b._read_from

    def gone(path, offset):
        if path == str(day1):
            raise PermissionError(13, "no")
        return read(path, offset)
    with patch.object(b, "_read_from", gone):
        b._tail(inst)
    assert inst.path == str(day2)
    with patch.object(b.os, "stat", side_effect=FileNotFoundError):
        assert "error" not in b._scan_files(inst, "a.example")
    assert b._row(b"") is None


def test_blocky_log_folder_that_goes_away_and_comes_back(tmp_path):
    side = Side("blocky", 1, tmp_path)
    b, inst = side.module, side.module._p1
    inst.path, inst.warm = "/gone/2026-11-20_ALL.log", False
    inst.last_scan = b.time.monotonic()                   # looked a moment ago, so this look is the second one
    with patch.object(b, "_scan_logs", lambda _i: None):
        assert b._tail(inst) == []
    inst.path, inst.warm, inst.last_scan = None, True, 0.0
    with patch.object(b, "_scan_logs", lambda _i: None):
        assert b._tail(inst) == [] and inst.path is None


@pytest.mark.asyncio
async def test_pihole_scan_survives_a_failed_second_lookup(tmp_path):
    side = Side("pihole", 1, tmp_path)

    def handler(r):
        path = r.url.path.removeprefix("/api")
        if path == "/auth":
            return httpx.Response(200, json={"session": {"valid": True, "sid": "s"}})
        if path == "/queries":
            return httpx.Response(200, json={"recordsFiltered": 1, "queries": [
                {"time": 1.0, "domain": "a.example", "status": "GRAVITY_CNAME", "cname": "b.example", "client": {"ip": "10.0.0.2"}}]})
        if "b.example" in path:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json={"search": {"domains": [], "gravity": []}})
    async with client(handler) as c:
        out = await side.surface.scan(c, "a.example")
    assert "error" not in out


@pytest.mark.asyncio
async def test_player_2_pihole_login_is_given_back_even_if_that_fails(tmp_path):
    side = Side("pihole", 2, tmp_path)
    seen = []

    def handler(r):
        seen.append(r.method)
        if r.method == "DELETE":
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, json={"session": {"valid": True, "sid": "s"}})
    async with client(handler) as c:
        assert await side.module.p2_config_error(c) is None
    assert seen == ["POST", "DELETE"]
    async with client(lambda r: httpx.Response(200, json={"session": {"valid": True, "sid": None}})) as c:
        assert await side.module.p2_config_error(c) is None
    assert await side.module.p2_config_error(None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["adguard", "telltale", "technitium", "blocky"])
async def test_player_2_settings_can_be_checked_without_a_connection(provider, tmp_path):
    side = Side(provider, 2, tmp_path)
    assert await side.module.p2_config_error(None) is None


@pytest.mark.asyncio
async def test_telltale_odd_replies_and_listeners(tmp_path):
    side = Side("telltale", 1, tmp_path)
    m, inst = side.module, side.module._p1
    with patch.object(m, "_blocking_state", side_effect=ValueError("odd")):
        assert await side.surface.get_stats(side.client) is None
    inst.pending = [{"domain": "a.example"}]
    real_sleep = asyncio.sleep

    async def yielding(*_a):
        await real_sleep(0)
    with patch.object(m, "send", side_effect=RuntimeError("odd")), patch("asyncio.sleep", side_effect=yielding):
        task = asyncio.create_task(m._flush_loop(inst))
        for _ in range(6):
            await real_sleep(0)
        task.cancel()
    assert inst.pending == []


@pytest.mark.asyncio
@pytest.mark.parametrize("slot", [1, 2])
@pytest.mark.parametrize("provider", ["pihole", "adguard", "technitium", "blocky"])
async def test_a_poller_stops_when_told_to_in_the_middle_of_a_read(provider, slot, tmp_path):
    """Shutdown cancels the poller wherever it is; it must end, not log an error and carry on."""
    side = Side(provider, slot, tmp_path)
    side.surface.add_ws_client(asyncio.Queue())

    def cancelled(*_a, **_k):
        raise asyncio.CancelledError
    for name in ("_poll_tick", "_fetch_events", "_p2_ensure_auth", "_pihole_ensure_auth", "_broadcast", "_p2_broadcast"):
        if hasattr(side.module, name):
            setattr(side.module, name, cancelled)
    real_sleep = asyncio.sleep

    async def yielding(*_a):
        await real_sleep(0)
    with patch("asyncio.sleep", side_effect=yielding):
        task = asyncio.create_task(side.surface.query_poller(side.client))
        for _ in range(40):
            await real_sleep(0)
            if task.done():
                break
        ended = task.done()
        task.cancel()
    assert ended and task.cancelled()


@pytest.mark.asyncio
async def test_two_tabs_share_one_read(tmp_path):
    app = build(tmp_path)
    reads = []

    async def fetch():
        reads.append(1)
        return {"queries": len(reads)}
    assert await app._shared_stats(1, fetch) == {"queries": 1}
    await asyncio.sleep(0)
    assert await app._shared_stats(1, fetch) == {"queries": 1} and len(reads) == 1


def test_a_setting_note_is_logged_at_startup(tmp_path, caplog):
    app = build(tmp_path)
    app.RESOLVED.notes.append("something worth knowing")
    with caplog.at_level(logging.WARNING, logger="ph-intercept"), TestClient(app.app):
        pass
    assert "something worth knowing" in caplog.text
    assert app.SIDE2.label == "Player 2"


@pytest.mark.asyncio
async def test_a_found_ad_blocker_gets_every_call(tmp_path):
    build(tmp_path)
    from core.providers import Slot
    slot, calls = Slot(1), []

    class Target:
        def reset_watermark(self):
            calls.append("reset")
    slot.target = Target()
    slot.reset_watermark()
    assert calls == ["reset"]


# Nested this deep, Python's own JSON reader crashes on 32-bit ARM (seen under emulation) instead of raising.
# The app never writes such a file, and the largest request it accepts is too short to get there.
_TOO_DEEP = pytest.param("[" * 100_000, id="nested", marks=pytest.mark.skipif(
    platform.machine().startswith("arm"), reason="crashes Python itself on 32-bit ARM"))


@pytest.mark.parametrize("text", ["[]", "5", '"ships"', "null", _TOO_DEEP])
def test_a_hangar_file_of_the_wrong_kind_is_set_aside(hangar_env, text):  # noqa: F811
    _, cs, _ = hangar_env
    cs.SHIPS_FILE.write_text(text)
    assert cs.load() == []
    cs.save(ship(name="new"))
    kept = list(cs.SHIPS_FILE.parent.glob("hangar.json.damaged-*"))
    assert len(kept) == 1 and kept[0].read_text() == text


@pytest.mark.asyncio
async def test_player_2_pihole_with_a_broken_reply_reads_as_unknown(tmp_path):
    side = Side("pihole", 2, tmp_path)

    def handler(r):
        if r.url.path.endswith("/auth"):
            return httpx.Response(200, json={"session": {"valid": True, "sid": "s"}})
        return httpx.Response(200, text="<html>a proxy's error page</html>")
    async with client(handler) as c:
        assert await side.surface.get_stats(c) is None


def test_blocky_new_day_when_the_old_file_is_already_gone(tmp_path):
    side = Side("blocky", 1, tmp_path)
    b, inst = side.module, side.module._p1
    new = tmp_path / "2026-11-21_ALL.log"
    new.write_text("")
    inst.path, inst.offset, inst.sizes, inst.warm, inst.last_scan = "/gone/2026-11-20_ALL.log", 5, {}, True, 0.0
    with patch.object(b, "_scan_logs", lambda _i: {str(new): 0}):
        assert b._tail(inst) == [] and inst.path == str(new)
    with patch.object(b.csv, "reader", side_effect=b.csv.Error("odd")):
        assert b._row(b"a\tb") is None


@pytest.mark.asyncio
async def test_a_tab_that_asks_during_a_read_waits_for_it(tmp_path):
    app = build(tmp_path)
    gate, reads = asyncio.Event(), []

    async def fetch():
        reads.append(1)
        await gate.wait()
        return {"queries": 7}
    both = [asyncio.ensure_future(app._shared_stats(2, fetch)) for _ in range(2)]
    await asyncio.sleep(0)
    gate.set()
    assert await asyncio.gather(*both) == [{"queries": 7}] * 2 and len(reads) == 1


@pytest.mark.asyncio
async def test_an_expired_adguard_login_never_wipes_a_newer_one(tmp_path):
    """Two requests go out on the same old login. The first to fail signs in again; the second must not undo that."""
    side = Side("adguard", 1, tmp_path)
    await side.surface.get_stats(side.client)
    session = next(iter(side.module._sessions.values()))
    session.cookie = "old"
    flow = session.async_auth_flow(httpx.Request("GET", "http://adguard.test/control/status"))
    await flow.asend(None)
    session.cookie = "new"
    try:
        await flow.asend(httpx.Response(401))
    except StopAsyncIteration:
        pass
    assert session.cookie == "new"
    await flow.aclose()


@pytest.mark.asyncio
async def test_player_2_adguard_needs_a_password(tmp_path):
    side = Side("adguard", 2, tmp_path)
    side.module.ADGUARD2_PASSWORD = ""
    assert "PASSWORD is not set" in await side.module.p2_config_error(None)


@pytest.mark.parametrize("side", [1, 2])
@pytest.mark.parametrize("change", ["toggle", "gravity"])
def test_a_change_makes_that_sides_next_read_new_and_leaves_the_other(tmp_path, side, change):
    """Blocking turned off, or lists updated, shows at once: never the numbers read just before it."""
    app = build(tmp_path)
    reads = {1: 0, 2: 0}

    def reader(n):
        async def read(_client):
            reads[n] += 1
            return {"queries": reads[n]}
        return read

    async def done(*_a):
        return {"success": True}
    with TestClient(app.app) as c, \
            patch.multiple(app, TWO_PLAYER_LOCAL_CONFIGURED=True, _http_client2=object(), _STATS_FRESH=60.0,
                           get_stats=reader(1), get_p2_stats=reader(2), toggle_blocking=done, toggle_p2_blocking=done,
                           trigger_filter_update=done, trigger_p2_gravity_update=done):
        paths = {1: "/api/pihole", 2: "/api/pihole2"}
        for n in (1, 2, 1, 2):
            assert c.get(f"{paths[n]}/stats").json()["queries"] == 1
        route = "/toggle" if change == "toggle" else next(
            r.path[len(paths[side]):] for r in app.app.routes if r.path.startswith(paths[side] + "/") and "gravity" in r.path)
        assert c.post(paths[side] + route, json={"enable": False}).json() == {"success": True}
        for n in (1, 2):
            assert c.get(f"{paths[n]}/stats").json()["queries"] == (2 if n == side else 1)
        app._http_client2 = None
