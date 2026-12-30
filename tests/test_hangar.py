"""The hangar store (core/custom_ships.py) and its routes: validation, versions, trash,
ordering, READ_ONLY (new ships only), a damaged file, and a data folder that can't be written."""
import json

import pytest
from starlette.testclient import TestClient

from tests.test_http_surface import build

SHIP = {"name": "test", "rows": ["010", "121", "101"], "gunL": 0, "gunR": 2, "gunRow": 1, "nose": 1,
        "quotes": ["hello"]}


class Clock:
    def __init__(self):
        self.t = 1_800_000_000

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    app = build(tmp_path)
    cs = app.custom_ships
    cs.SHIPS_FILE = tmp_path / "data" / "hangar.json"
    (tmp_path / "data").mkdir()
    clock = Clock()
    cs._now = clock
    return app, cs, clock


def ship(**kw):
    return {**SHIP, **kw}


def test_validate_keeps_colours_and_rejects_bad_pixels(env):
    _, cs, _ = env
    assert cs.validate(ship(rows=["0o0", "1a1", "909"]))["rows"] == ["0o0", "1a1", "909"]
    for rows in (["0p0", "111", "111"], ["000", "000", "000"], ["01", "111", "111"], ["0 0", "111", "111"]):
        with pytest.raises(cs.ShipError):
            cs.validate(ship(rows=rows))


def test_validate_keeps_stock_ship_fine_tuning(env):
    _, cs, _ = env
    flare = {"c": 1, "r": 2, "size": 1, "dx": -1.5, "dy": 0.5, "taper": 0.85, "wobble": 0.15, "shape": "column"}
    out = cs.validate(ship(flares=[{**flare, "color": 6}], blast={"dy": -24, "hw": 4.5}))
    f = out["flares"][0]
    assert (f["dx"], f["dy"], f["taper"], f["wobble"], f["color"]) == (-1.5, 0.5, 0.85, 0.15, 6)
    assert out["blast"] == {"dy": -24.0, "hw": 4.5}
    plain = cs.validate(ship(flares=[{"c": 1, "r": 2}]))
    assert "dx" not in plain["flares"][0] and "color" not in plain["flares"][0] and "blast" not in plain
    for bad in ({"flares": [{**flare, "dx": 2}]}, {"flares": [{**flare, "taper": 0}]}, {"noseRow": 99},
                {"flares": [{**flare, "color": 25}]},
                {"blast": {"dy": -24}}, {"blast": "big"}, {"flares": [{**flare, "wobble": True}]}):
        with pytest.raises(cs.ShipError):
            cs.validate(ship(**bad))


def test_guns_are_a_list_and_old_ships_still_read(env):
    _, cs, _ = env
    guns = [{"c": 0, "r": 1, "type": "laser", "color": 8}, {"c": 1, "r": 0, "type": "seeker"}]
    out = cs.validate({**{k: v for k, v in SHIP.items() if k not in ("gunL", "gunR", "gunRow", "nose")}, "guns": guns})
    assert out["guns"] == guns and "gunL" not in out
    old = cs.validate(ship(noseRow=1))
    assert old["guns"] == [{"c": 0, "r": 1, "type": "laser"}, {"c": 1, "r": 1, "type": "beam"},
                           {"c": 2, "r": 1, "type": "laser"}, {"c": 1, "r": 1, "type": "seeker"}]
    for bad in ([], [{"c": 0, "r": 0, "type": "rail"}], [{"c": 9, "r": 0}], [{"c": 0, "r": 0, "color": 0}],
                [{"c": 0, "r": 0}] * 9, "guns"):
        with pytest.raises(cs.ShipError):
            cs.validate(ship(guns=bad))


def test_validate_never_trusts_saved_at_or_extra_fields(env):
    _, cs, _ = env
    out = cs.validate(ship(savedAt=True, evil="<script>", id="abcdef12"))
    assert out["savedAt"] == 0 and "evil" not in out


def test_save_then_load(env):
    _, cs, clock = env
    s = cs.save(ship())
    assert s["savedAt"] == clock.t and cs.load() == [s]


def test_one_version_per_editing_session(env):
    _, cs, clock = env
    s = cs.save(ship())
    for i in range(5):                      # autosaves seconds apart: one session
        clock.t += 5
        cs.save(ship(id=s["id"], name=f"v{i}"))
    assert cs.versions(s["id"]) == []       # the ship didn't exist before this session
    clock.t += cs.VERSION_GAP + 1           # next session
    cs.save(ship(id=s["id"], name="next"))
    clock.t += 5
    cs.save(ship(id=s["id"], name="next2"))
    v = cs.versions(s["id"])
    assert [x["name"] for x in v] == ["V4"]


def test_versions_are_capped(env):
    _, cs, clock = env
    s = cs.save(ship())
    for i in range(cs.MAX_VERSIONS + 5):
        clock.t += cs.VERSION_GAP + 1
        cs.save(ship(id=s["id"], name=f"n{i}"))
    assert len(cs.versions(s["id"])) == cs.MAX_VERSIONS


def test_revert_keeps_the_current_one(env):
    _, cs, clock = env
    s = cs.save(ship(name="first"))
    clock.t += cs.VERSION_GAP + 1
    cs.save(ship(id=s["id"], name="second"))
    old = cs.versions(s["id"])[0]
    clock.t += 10
    cur = cs.revert(s["id"], old["savedAt"])
    assert cur["name"] == "FIRST" and cs.load()[0]["name"] == "FIRST"
    assert [v["name"] for v in cs.versions(s["id"])] == ["SECOND"]
    assert cs.revert(s["id"], 12345) is None


def test_delete_goes_to_trash_and_restores(env):
    _, cs, _ = env
    s = cs.save(ship())
    assert cs.delete(s["id"]) is True and cs.load() == []
    summary = cs.summary()
    assert [t["id"] for t in summary["trash"]] == [s["id"]]
    assert cs.restore(s["id"])["id"] == s["id"] and cs.summary()["trash"] == []
    assert cs.delete("nosuchid") is False and cs.restore("nosuchid") is None


def test_trash_ages_out_and_is_capped(env):
    _, cs, clock = env
    for _ in range(cs.MAX_TRASH + 3):
        s = cs.save(ship())
        cs.delete(s["id"])
    assert len(cs.summary()["trash"]) == cs.MAX_TRASH
    clock.t += cs.TRASH_DAYS * 86400 + 1
    assert cs.summary()["trash"] == []


def test_saving_a_trashed_id_makes_a_new_ship(env):
    _, cs, _ = env
    s = cs.save(ship())
    cs.delete(s["id"])
    again = cs.save(ship(id=s["id"]))
    assert again["id"] != s["id"] and cs.restore(s["id"]) is not None


def test_full_hangar_refuses_new_but_allows_edits(env):
    _, cs, _ = env
    ships = [cs.save(ship()) for _ in range(cs.MAX_SHIPS)]
    with pytest.raises(cs.ShipError):
        cs.save(ship())
    assert cs.save(ship(id=ships[0]["id"], name="edit"))["name"] == "EDIT"


def test_reorder(env):
    _, cs, _ = env
    a, b = cs.save(ship(name="a")), cs.save(ship(name="b"))
    assert [s["name"] for s in cs.reorder([b["id"], a["id"]])] == ["B", "A"]
    for bad in ([a["id"]], [a["id"], a["id"]], [a["id"], b["id"], "zzzzzz"], "x"):
        with pytest.raises(cs.ShipError):
            cs.reorder(bad)


def test_damaged_file_reads_as_empty_and_bad_entries_are_skipped(env):
    _, cs, _ = env
    cs.SHIPS_FILE.write_text("{not json")
    assert cs.load() == []
    good = cs.validate(ship(id="goodship1"))
    cs.SHIPS_FILE.write_text(json.dumps({"ships": [good, {"name": 5}], "versions": {"../x": [good]},
                                         "trash": [{"ship": good}, "junk"]}))
    st = cs._read()
    assert [s["id"] for s in st["ships"]] == ["goodship1"] and st["versions"] == {} and st["trash"] == []


def _set_aside(cs):
    return sorted(cs.SHIPS_FILE.parent.glob("hangar.json.damaged-*"))


def test_a_save_after_damage_keeps_the_old_file(env):
    _, cs, _ = env
    for n in range(5):
        cs.save(ship(name=f"s{n}"))
    broken = cs.SHIPS_FILE.read_text()[:-3]
    cs.SHIPS_FILE.write_text(broken)
    assert cs.load() == [] and not _set_aside(cs)      # looking changes nothing
    cs.save(ship(name="new"))
    kept = _set_aside(cs)
    assert len(kept) == 1 and kept[0].read_text() == broken
    cs.save(ship(name="newer"))
    assert len(_set_aside(cs)) == 1 and len(cs.load()) == 2


def test_a_ship_that_cannot_be_read_is_kept_in_the_old_file(env):
    _, cs, _ = env
    good = cs.save(ship(name="good"))
    data = json.loads(cs.SHIPS_FILE.read_text())
    data["ships"].append({**good, "id": "fromlater", "rows": ["zz!"] * 5})   # a later version's idea of a ship
    cs.SHIPS_FILE.write_text(json.dumps(data))
    cs.save(ship(name="another"))
    assert "fromlater" in _set_aside(cs)[0].read_text() and len(cs.load()) == 2


def test_a_file_that_cannot_be_read_right_now_is_never_replaced(env, monkeypatch):
    app, cs, _ = env
    cs.save(ship(name="mine"))
    before = cs.SHIPS_FILE.read_bytes()
    real = type(cs.SHIPS_FILE).read_text

    def refuse(self, *a, **k):
        if self.name == "hangar.json":
            raise OSError(24, "Too many open files")
        return real(self, *a, **k)
    monkeypatch.setattr(type(cs.SHIPS_FILE), "read_text", refuse)
    with TestClient(app.app, raise_server_exceptions=False) as c:
        assert c.post("/api/ships/save", json={"ship": ship(name="new")}).status_code == 500
        assert c.get("/api/ships").status_code == 503       # not an empty list
        assert c.get("/").status_code == 200                # the game still opens
    assert cs.SHIPS_FILE.read_bytes() == before


@pytest.mark.parametrize("quote", ["\ud83d", "a\udc00b"])
def test_half_an_emoji_is_refused_and_never_blocks_the_list(env, quote):
    app, cs, _ = env
    with TestClient(app.app, raise_server_exceptions=False) as c:
        body = json.dumps({"ship": {**ship(), "quotes": [quote]}})
        r = c.post("/api/ships/save", content=body, headers={"content-type": "application/json"})
        assert r.status_code == 400
        good = cs.save(ship(name="good"))
        data = json.loads(cs.SHIPS_FILE.read_text())
        data["ships"].append({**good, "id": "badquote", "quotes": [quote]})
        cs.SHIPS_FILE.write_text(json.dumps(data))
        assert [s["id"] for s in c.get("/api/ships").json()["ships"]] == [good["id"]]


def test_a_drive_without_permissions_and_a_full_disk(env, monkeypatch):
    _, cs, _ = env
    monkeypatch.setattr(type(cs.SHIPS_FILE), "chmod", lambda *a, **k: (_ for _ in ()).throw(PermissionError(1, "no")))
    cs.save(ship(name="mine"))
    before = cs.SHIPS_FILE.read_bytes()
    with monkeypatch.context() as m:
        m.setattr(cs.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        with pytest.raises(OSError):
            cs.save(ship(name="big"))
    assert cs.SHIPS_FILE.read_bytes() == before
    cs.save(ship(name="after"))
    assert len(cs.load()) == 2


def test_versions_leave_with_their_ship(env):
    _, cs, clock = env
    for _ in range(4):
        s = cs.save(ship())
        clock.t += cs.VERSION_GAP + 1
        cs.save(ship(id=s["id"], name="two"))
        cs.delete(s["id"])
        clock.t += (cs.TRASH_DAYS + 1) * 86400
    last = cs.save(ship())
    assert set(json.loads(cs.SHIPS_FILE.read_text())["versions"]) <= {last["id"]}


def test_writable(env, tmp_path):
    _, cs, _ = env
    assert cs.writable() is True
    cs.SHIPS_FILE = tmp_path / "missing" / "hangar.json"
    assert cs.writable() is False


@pytest.mark.parametrize("mounts, kept", [("/", False), ("/ /app/static/bg /etc/hosts", False), ("/ /app/data", True),
                                          ("/ /app", True), ("/ /app/database", False), (None, True)])
def test_a_data_folder_without_a_volume_is_not_a_place_to_keep_ships(env, tmp_path, monkeypatch, mounts, kept):
    _, cs, _ = env
    info = tmp_path / "mountinfo"
    if mounts is not None:
        info.write_text("".join(f"36 35 98:0 /mnt {m} rw,noatime - ext4 /dev/sda1 rw\n" for m in mounts.split()))
    monkeypatch.setattr(cs, "MOUNTS", info)
    assert cs._kept() is True                 # a folder of our own choosing is never second-guessed
    monkeypatch.setattr(cs, "SHIPS_FILE", cs.DATA_DIR / "hangar.json")
    assert cs._kept() is kept


# ── routes ──────────────────────────────────────────────────────────────────

def test_routes_round_trip(env):
    app, cs, clock = env
    with TestClient(app.app) as c:
        s = c.post("/api/ships/save", json={"ship": ship()}).json()["ship"]
        listing = c.get("/api/ships").json()
        assert listing["ships"][0]["id"] == s["id"] and listing["writable"] is True and listing["read_only"] is False
        clock.t += cs.VERSION_GAP + 1
        c.post("/api/ships/save", json={"ship": ship(id=s["id"], name="two")})
        v = c.get("/api/ships/versions", params={"id": s["id"]}).json()["versions"]
        assert c.post("/api/ships/revert", json={"id": s["id"], "savedAt": v[0]["savedAt"]}).status_code == 200
        assert c.post("/api/ships/delete", json={"id": s["id"]}).json() == {"trashed": True}
        assert c.post("/api/ships/restore", json={"id": s["id"]}).status_code == 200
        assert c.post("/api/ships/order", json={"ids": [s["id"]]}).status_code == 200
        assert c.post("/api/ships/delete", json={"id": "nosuchid"}).status_code == 404
        assert c.get("/api/ships/versions", params={"id": "nosuchid"}).status_code == 404
        assert c.get("/api/ships/versions", params={"id": "../etc"}).status_code == 400
        assert c.post("/api/ships/save", json={"ship": ship(rows=["x"])}).status_code == 400


def test_unwritable_data_folder_is_a_clear_500(env, tmp_path):
    app, cs, _ = env
    blocker = tmp_path / "file"
    blocker.write_text("")
    cs.SHIPS_FILE = blocker / "hangar.json"
    with TestClient(app.app, raise_server_exceptions=False) as c:
        r = c.post("/api/ships/save", json={"ship": ship()})
        assert r.status_code == 500 and "/app/data" in r.json()["error"]
        assert c.get("/api/ships").json()["writable"] is False


def test_read_only_refuses_every_write(tmp_path):
    app = build(tmp_path, READ_ONLY="true")
    cs = app.custom_ships
    cs.SHIPS_FILE = tmp_path / "hangar.json"
    mine = cs.save(ship(name="mine"))
    with TestClient(app.app) as c:
        for path, body in (("/api/ships/save", {"ship": ship(name="visitor")}),
                           ("/api/ships/save", {"ship": ship(id=mine["id"], name="vandal")}),
                           ("/api/ships/delete", {"id": mine["id"]}), ("/api/ships/restore", {"id": mine["id"]}),
                           ("/api/ships/revert", {"id": mine["id"], "savedAt": 0}),
                           ("/api/ships/order", {"ids": [mine["id"]]})):
            assert c.post(path, json=body).status_code == 403, path
    assert [s["name"] for s in cs.load()] == ["MINE"]


def test_page_carries_the_ships(env):
    app, cs, _ = env
    cs.save(ship(name="paged"))
    with TestClient(app.app) as c:
        assert '"PAGED"' in c.get("/").text


def test_check_cleans_an_imported_ship_and_writes_nothing(env):
    app, cs, _ = env
    mine = cs.save(ship(name="mine"))
    with TestClient(app.app) as c:
        r = c.post("/api/ships/check", json={"ship": ship(id=mine["id"], savedAt=5, name="  shared  one ", extra="x")})
        assert r.status_code == 200
        got = r.json()["ship"]
        assert got["name"] == "SHARED ONE" and "id" not in got and "savedAt" not in got and "extra" not in got
        assert len(got["guns"]) == 4
    assert [s["name"] for s in cs.load()] == ["MINE"]


@pytest.mark.parametrize("bad", [None, [], "ship", {"name": "x"}, ship(rows=["0p0", "111", "111"]),
                                 ship(name="<script>"), ship(quotes=["a\x07b"]), ship(guns=[]),
                                 ship(guns=[{"c": 9, "r": 0}]), ship(flares=[{"c": 0, "r": 0, "size": 99}])])
def test_check_refuses_a_bad_ship_file_with_a_reason(env, bad):
    app, cs, _ = env
    with TestClient(app.app) as c:
        r = c.post("/api/ships/check", json={"ship": bad})
        assert r.status_code == 400 and r.json()["error"]
    assert cs.load() == []


def test_check_works_under_read_only(tmp_path):
    app = build(tmp_path, READ_ONLY="true")
    app.custom_ships.SHIPS_FILE = tmp_path / "hangar.json"
    with TestClient(app.app) as c:
        assert c.post("/api/ships/check", json={"ship": ship()}).status_code == 200
    assert app.custom_ships.load() == []


def test_a_full_hangar_is_not_the_ships_fault(env):
    """409, not 400: the browser keeps the ship and sends it again once there's room."""
    app, cs, _ = env
    first = [cs.save(ship(name=f"S{i}")) for i in range(cs.MAX_SHIPS)][0]
    with TestClient(app.app) as c:
        assert c.post("/api/ships/save", json={"ship": ship(name="extra")}).status_code == 409
        assert c.post("/api/ships/save", json={"ship": {**first, "name": "again"}}).status_code == 200
        assert c.post("/api/ships/delete", json={"id": first["id"]}).status_code == 200
        assert c.post("/api/ships/save", json={"ship": ship(name="extra")}).status_code == 200
        assert c.post("/api/ships/restore", json={"id": first["id"]}).status_code == 409
