"""The hangar store to the letter: every field a stored ship carries, every limit on both sides, every
message a user can be shown, and what the file, the trash, and the versions hold. Loose checks let a
renamed field or a limit off by one through; these don't."""
import copy
import json
import logging
import os

import pytest
from starlette.testclient import TestClient

from tests.test_hangar import SHIP, env, ship  # noqa: F401  (env is a fixture)

FULL = {
    "id": "fullship1", "name": "FULL SHIP", "rows": ["00100", "01310", "1abc1", "o0n0o"],
    "guns": [{"c": 1, "r": 1, "type": "laser", "color": 8}, {"c": 2, "r": 0, "type": "beam"},
             {"c": 3, "r": 1, "type": "seeker", "color": 24}],
    "flares": [{"c": 1, "r": 3, "size": 1.5, "len": 2.25, "shape": "column", "fire": True, "color": 6,
                "dx": -0.5, "dy": 0.25, "taper": 0.4, "wobble": 1.2},
               {"c": 3, "r": 3, "size": 0.8, "len": 0.8, "shape": "arch", "fire": False}],
    "split": 2, "quotes": ["One line", "Another"], "savedAt": 1_700_000_000, "blast": {"dy": -24.5, "hw": 4.25}}


def changed(path, value):
    """FULL with one field changed (or removed with ...)."""
    out = copy.deepcopy(FULL)
    at = out
    for k in path[:-1]:
        at = at[k]
    if value is ...:
        del at[path[-1]]
    else:
        at[path[-1]] = value
    return out


def refused(cs, raw):
    with pytest.raises(cs.ShipError) as e:
        cs.validate(raw)
    return str(e.value)


def test_a_full_ship_comes_back_exactly_and_twice(env):
    _, cs, _ = env
    assert cs.validate(FULL) == FULL
    assert cs.validate(cs.validate(FULL)) == FULL
    assert all(type(cs.validate(FULL)["blast"][k]) is float for k in ("dy", "hw"))


def test_what_a_bare_ship_gets(env):
    _, cs, _ = env
    bare = {"name": " my   ship ", "rows": ["010", "111", "101"], "guns": [{"c": 0, "r": 1}],
            "flares": [{"c": 2, "r": 2}, {"c": 0, "r": 2, "size": 2, "fire": 1}]}
    out = cs.validate(bare)
    assert len(out.pop("id")) == 8
    assert out == {"name": "MY SHIP", "rows": ["010", "111", "101"], "guns": [{"c": 0, "r": 1, "type": "laser"}],
                   "flares": [{"c": 2, "r": 2, "size": 1.0, "len": 1.0, "shape": "arch", "fire": False},
                              {"c": 0, "r": 2, "size": 2.0, "len": 2.0, "shape": "arch", "fire": False}],
                   "split": None, "quotes": [], "savedAt": 0}


def test_an_older_ship_without_a_nose_gets_one_in_the_middle_at_the_top(env):
    _, cs, _ = env
    old = {k: v for k, v in SHIP.items() if k != "nose"} | {"rows": ["01000", "11111", "10001"], "gunR": 4}
    assert cs.validate(old)["guns"] == [{"c": 0, "r": 1, "type": "laser"}, {"c": 2, "r": 0, "type": "beam"},
                                        {"c": 4, "r": 1, "type": "laser"}, {"c": 2, "r": 0, "type": "seeker"}]


# (path, lowest, highest, just outside on each side, the message); FULL is 5 wide and 4 tall
WHOLE, NUMBER = "a whole number", "a number"
LIMITS = [
    (("guns", 0, "c"), 0, 4, 1, WHOLE, "gun column"), (("guns", 0, "r"), 0, 3, 1, WHOLE, "gun row"),
    (("guns", 0, "color"), 1, 24, 1, WHOLE, "gun color"), (("split",), 1, 3, 1, WHOLE, "flare split row"),
    (("flares", 0, "c"), 0, 4, 1, WHOLE, "flare column"), (("flares", 0, "r"), 0, 3, 1, WHOLE, "flare row"),
    (("flares", 0, "color"), 1, 24, 1, WHOLE, "flare color"),
    (("flares", 0, "size"), 0.3, 5, 0.01, NUMBER, "flare size"),
    (("flares", 0, "len"), 0.3, 5, 0.01, NUMBER, "flare length"),
    (("flares", 0, "dx"), -1.5, 1.5, 0.01, NUMBER, "flare x nudge"),
    (("flares", 0, "dy"), -1.5, 1.5, 0.01, NUMBER, "flare y nudge"),
    (("flares", 0, "taper"), 0.1, 1, 0.01, NUMBER, "flare taper"),
    (("flares", 0, "wobble"), 0, 2, 0.01, NUMBER, "flare wobble"),
    (("blast", "dy"), -120, 20, 0.01, NUMBER, "launch blast offset"),
    (("blast", "hw"), 0.5, 20, 0.01, NUMBER, "launch blast width"),
]


@pytest.mark.parametrize("path, lo, hi, step, kind, what", LIMITS, ids=[x[-1] for x in LIMITS])
def test_every_limit_on_both_sides(env, path, lo, hi, step, kind, what):
    _, cs, _ = env
    for v in (lo, hi):
        got = cs.validate(changed(path, v))
        for k in path:
            got = got[k]
        assert got == v
    message = f"{what} must be {kind} from {lo} to {hi}"
    for v in (lo - step, hi + step, "1", True, [1], *([1.0] if kind == WHOLE else [float("nan"), float("inf")])):
        assert refused(cs, changed(path, v)) == message, v


@pytest.mark.parametrize("key, lo, hi, what", [("gunL", 0, 2, "left gun column"), ("gunR", 0, 2, "right gun column"),
                                               ("gunRow", 0, 2, "gun row"), ("nose", 0, 2, "nose column"),
                                               ("noseRow", 0, 2, "nose row")])
def test_older_gun_fields_have_the_same_limits(env, key, lo, hi, what):
    _, cs, _ = env
    for v in (lo, hi):
        guns = cs.validate(ship(**{key: v}))["guns"]
        assert v in [n for g in guns for n in (g["c"], g["r"])]
    for v in (lo - 1, hi + 1, "1", True):
        assert refused(cs, ship(**{key: v})) == f"{what} must be a whole number from {lo} to {hi}"


def test_two_decimals_are_kept(env):
    _, cs, _ = env
    assert cs.validate(changed(("flares", 0, "size"), 1.23456))["flares"][0]["size"] == 1.23


NAMES = "name must be 1-10 characters: letters, digits, spaces and . - ! ' ?"
WIDTH = "every row must be the same width and contain only palette indexes"
MESSAGES = [
    (("id",), "short", "id must be 6-16 lowercase letters or digits"),
    (("id",), "a" * 17, "id must be 6-16 lowercase letters or digits"),
    (("id",), "UPPER123", "id must be 6-16 lowercase letters or digits"),
    (("id",), 12345678, "id must be 6-16 lowercase letters or digits"),
    (("name",), ..., "name is required"), (("name",), 5, "name is required"),
    (("name",), "  ", NAMES), (("name",), "ELEVEN CHAR", NAMES), (("name",), "<B>", NAMES),
    (("rows",), ..., "the drawing must have 3-40 rows"), (("rows",), ["111"] * 2, "the drawing must have 3-40 rows"),
    (("rows",), ["11111"] * 41, "the drawing must have 3-40 rows"),
    (("rows",), ["11111", 5, "11111"], "rows must be strings of palette indexes"),
    (("rows",), ["11"] * 4, "the drawing must have 3-29 columns"),
    (("rows",), ["1" * 30] * 4, "the drawing must have 3-29 columns"),
    (("rows",), ["11111", "1111", "11111"], WIDTH), (("rows",), ["11111", "1111p", "11111"], WIDTH),
    (("rows",), ["00000"] * 4, "the drawing is empty"),
    (("guns",), [], "a ship needs 1 to 8 guns"), (("guns",), "guns", "a ship needs 1 to 8 guns"),
    (("guns",), [{"c": 0, "r": 0}] * 9, "a ship needs 1 to 8 guns"),
    (("guns", 0), "gun", "each gun must be an object"),
    (("guns", 0, "type"), "rail", "gun type must be laser, beam, or seeker"),
    (("blast",), "big", "launch blast must be an object"),
    (("flares",), "fire", "at most 8 engine flares"), (("flares",), [{"c": 0, "r": 0}] * 9, "at most 8 engine flares"),
    (("flares", 1), 7, "each flare must be an object"),
    (("flares", 0, "shape"), "star", "flare shape must be arch or column"),
    (("quotes",), "hello", "quotes must be a list"), (("quotes", 0), 5, "each quote must be text"),
    (("quotes", 0), "x" * 141, "quotes must be at most 140 characters of plain text"),
    (("quotes", 0), "a\x07b", "quotes must be at most 140 characters of plain text"),
    (("quotes",), ["x"] * 9, "at most 8 quotes"), (("quotes", 0), "\ud83d", "the text holds a broken character"),
]


@pytest.mark.parametrize("path, value, message", MESSAGES, ids=range(len(MESSAGES)))
def test_a_refusal_says_exactly_why(env, path, value, message):
    _, cs, _ = env
    assert refused(cs, changed(path, value)) == message


def test_the_largest_ship_allowed(env):
    _, cs, _ = env
    big = {"id": "a" * 16, "name": "TEN CHARS!", "rows": ["o" * 29] * 40, "guns": [{"c": 28, "r": 39, "type": "beam"}] * 8,
           "flares": [{"c": 28, "r": 39}] * 8, "quotes": ["q" * 140, "  ", *["q"] * 7]}
    out = cs.validate(big)
    assert [len(out[k]) for k in ("rows", "guns", "flares", "quotes")] == [40, 8, 8, 8]
    assert refused(cs, "not a ship") == "ship must be an object"
    assert cs.validate({**big, "id": "abc123", "rows": ["111"] * 3, "guns": [{"c": 0, "r": 0}], "flares": None,
                        "quotes": None, "savedAt": -1})["savedAt"] == 0


# ── What is kept, and for how long ──────────────────────────────────────────

def test_the_file_and_the_list_field_by_field(env):
    _, cs, clock = env
    s = cs.save(ship(name="one"))
    clock.t += cs.VERSION_GAP                       # exactly the gap is a new session
    two = cs.save(ship(id=s["id"], name="two"))
    gone = cs.save(ship(name="gone"))
    cs.delete(gone["id"])
    trashed = {"ship": gone, "deletedAt": clock.t}
    text = cs.SHIPS_FILE.read_text(encoding="utf-8")
    assert json.loads(text) == {"version": 2, "ships": [two], "versions": {s["id"]: [s]}, "trash": [trashed]}
    assert text.startswith('{\n "version": 2,\n')           # readable by a person
    assert cs.SHIPS_FILE.stat().st_mode & 0o777 == 0o600
    assert os.listdir(cs.SHIPS_FILE.parent) == ["hangar.json"]
    assert cs.summary() == {"ships": [two], "trash": [{"id": gone["id"], "name": "GONE", "deletedAt": clock.t}],
                            "versions": {s["id"]: 1}, "writable": True,
                            "limits": {"ships": 12, "palette": 24, "cols": 29, "rows": 40}}


def test_the_trash_keeps_a_ship_for_thirty_days(env):
    _, cs, clock = env
    s = cs.save(ship(name="keep"))
    cs.delete(s["id"])
    clock.t += 30 * 86400                           # to the second
    assert [t["name"] for t in cs.summary()["trash"]] == ["KEEP"] and cs.restore(s["id"])["name"] == "KEEP"
    cs.delete(s["id"])
    clock.t += 30 * 86400 + 1
    assert cs.summary()["trash"] == [] and cs.restore(s["id"]) is None


def test_a_ship_saved_over_a_trashed_one_gets_its_own_id_and_stays(env):
    _, cs, _ = env
    s = cs.save(ship())
    cs.delete(s["id"])
    again = cs.save(ship(id=s["id"], name="again"))
    assert len(again["id"]) == 8 and again["id"] != s["id"] and cs.load() == [again]


def test_going_back_is_a_save_of_its_own_and_can_be_undone(env):
    _, cs, clock = env
    s = cs.save(ship(name="first"))
    assert cs.revert(s["id"], s["savedAt"]) is None     # nothing older yet
    clock.t += cs.VERSION_GAP + 1
    second = cs.save(ship(id=s["id"], name="second"))
    clock.t += 10
    back = cs.revert(s["id"], s["savedAt"])
    assert back == {**s, "savedAt": clock.t} and cs.load() == [back]
    clock.t += 10
    assert cs.revert(s["id"], second["savedAt"]) == {**second, "savedAt": clock.t}
    for bad in ("5", None, True, 5.0):
        with pytest.raises(cs.ShipError, match="^savedAt must be a whole number$"):
            cs.revert(s["id"], bad)


def test_order_and_full_messages(env):
    _, cs, _ = env
    s = cs.save(ship())
    for bad, message in (("x", "order must be a list of ship ids"), ([5], "order must be a list of ship ids"),
                         ([], "order must name every ship exactly once"), ([s["id"]] * 2, "order must name every ship exactly once")):
        with pytest.raises(cs.ShipError) as e:
            cs.reorder(bad)
        assert str(e.value) == message
    cs.delete(s["id"])
    for _ in range(12):
        cs.save(ship())
    for full in (lambda: cs.save(ship()), lambda: cs.restore(s["id"])):
        with pytest.raises(cs.HangarFull, match="^the hangar holds 12 ships; move one to the trash first$"):
            full()


def test_a_first_save_makes_the_whole_folder(env, tmp_path):
    _, cs, _ = env
    cs.SHIPS_FILE = tmp_path / "a" / "b" / "hangar.json"
    assert cs.save(ship())["id"] and len(cs.load()) == 1


@pytest.mark.parametrize("data", [{}, {"ships": {}}, {"ships": 5, "versions": 5, "trash": 5},
                                  {"ships": None, "versions": [], "trash": {"a": 1}}, {"versions": {"goodship1": 5}}])
def test_an_odd_file_never_stops_the_list(env, data):
    _, cs, _ = env
    cs.SHIPS_FILE.write_text(json.dumps(data))
    st = cs._read()
    assert (st["ships"], st["versions"], st["trash"], st["damaged"]) == ([], {}, [], False)


def test_versions_filed_under_a_bad_id_are_left_out(env):
    _, cs, _ = env
    good = cs.validate(ship(id="goodship1"))
    cs.SHIPS_FILE.write_text(json.dumps({"ships": [good], "versions": {"BAD ID": [good], "goodship1": [good],
                                                                       "othership": [good]}}))
    assert cs._read()["versions"] == {"goodship1": [good]}


def test_the_log_says_what_was_skipped_and_what_was_kept(env, caplog):
    _, cs, clock = env
    good = cs.validate(ship(id="goodship1"))
    bad = {**good, "rows": []}
    why = "the drawing must have 3-40 rows"
    cs.SHIPS_FILE.write_text(json.dumps({"ships": [good, bad], "versions": {"goodship1": [bad]},
                                         "trash": [{"ship": bad, "deletedAt": clock.t}]}))
    with caplog.at_level(logging.WARNING, logger="ph-intercept"):
        cs.load()
        assert [r.getMessage() for r in caplog.records] == [
            f"Hangar: skipping a saved {what} ({why})" for what in ("ship", "version", "trashed ship")]
        caplog.clear()
        cs.SHIPS_FILE.write_text("[]")
        cs.load()
        assert caplog.messages == [f"Hangar: {cs.SHIPS_FILE} is damaged (not a hangar); showing no ships"]
        caplog.clear()
        cs.save(ship())
        assert caplog.messages[-1] == f"Hangar: the damaged file is kept as {cs.SHIPS_FILE}.damaged-{clock.t}"


def test_a_file_or_a_folder_that_cannot_be_written_is_not_writable(env, monkeypatch):
    _, cs, _ = env
    cs.save(ship())
    folder, file = str(cs.SHIPS_FILE.parent), str(cs.SHIPS_FILE)
    for locked in (folder, file):
        monkeypatch.setattr(cs.os, "access", lambda p, mode, locked=locked: str(p) != locked)
        assert cs.writable() is False
    monkeypatch.setattr(cs.os, "access", lambda p, mode: True)
    assert cs.writable() is True
    monkeypatch.setattr(cs, "_kept", lambda: False)
    assert cs.writable() is False


# ── What the routes say when they refuse ────────────────────────────────────

def test_route_refusals_word_for_word(env, monkeypatch, caplog):
    app, cs, _ = env
    s = cs.save(ship())
    with TestClient(app.app, raise_server_exceptions=False) as c:
        def post(path, body):
            r = c.post(f"/api/ships/{path}", json=body)
            return r.status_code, r.json()

        def get(path):
            r = c.get(f"/api/ships{path}")
            return r.status_code, r.json()
        assert post("delete", {"id": "nosuchid"}) == (404, {"error": "no such ship"})
        assert post("restore", {"id": "nosuchid"}) == (404, {"error": "no such ship in the trash"})
        assert post("revert", {"id": s["id"], "savedAt": 1}) == (404, {"error": "no such version"})
        assert post("save", {"ship": ship(name="")}) == (400, {"error": NAMES})
        assert get("/versions?id=nosuchid") == (404, {"error": "no such ship"})
        assert get("/versions?id=../x") == (400, {"error": "id must be 6-16 lowercase letters or digits"})

        def refuse():
            raise OSError(24, "Too many open files")
        monkeypatch.setattr(cs, "_read", refuse)
        assert get("") == get(f"/versions?id={s['id']}") == (503, {"error": "could not read the hangar"})
        assert f"Hangar: could not read {cs.SHIPS_FILE}" in caplog.messages
        caplog.clear()
        assert cs.load() == []
        assert caplog.messages == [f"Hangar: could not read {cs.SHIPS_FILE} ([Errno 24] Too many open files); showing no ships"]
        assert post("save", {"ship": ship()}) == (500, {"error": "could not write the hangar (is /app/data writable?)"})
        assert f"Hangar: could not write {cs.SHIPS_FILE}" in caplog.messages
