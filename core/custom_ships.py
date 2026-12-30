"""The hangar: ships drawn in the HANGAR window (static/js/hangar.js).

Ships are stored as one JSON file in the data volume, so every screen that loads
this instance sees the same ships. Everything arriving from the browser is
validated and rebuilt field by field here; nothing is stored as sent.

A drawing is never lost on the server side:
- saving over a ship keeps the version it replaces (one per editing session);
- deleting a ship moves it to the trash, where it can be restored;
- old versions and trashed ships age out only by count and age limits.

A ship looks like:
    {"id": "a1b2c3d4", "name": "MY SHIP",
     "rows": ["00100", "01310", ...],            # 0 = empty, 1-9a-o = palette color, nose at row 0
     "guns": [{"c": 1, "r": 2, "type": "laser", "color": 8}, ...],   # laser, beam, or seeker; color optional
     "flares": [{"c": 2, "r": 9, "size": 1.5, "len": 1.5, "shape": "arch", "fire": false, "color": 6}],
     "split": null,                               # flare split row, or null
     # optional: flare dx/dy (+-1.5 px), taper, wobble; blast {"dy", "hw"}
     # older ships with gunL/gunR/gunRow/nose/noseRow are read as four guns
     "quotes": ["Speech-bubble line", ...],
     "savedAt": 1764547200}                       # set by the server
"""

import json
import logging
import os
import re
import secrets
import shutil
import time
from pathlib import Path

logger = logging.getLogger("ph-intercept")

DATA_DIR = Path("/app/data")
SHIPS_FILE = DATA_DIR / "hangar.json"
MOUNTS = Path("/proc/self/mountinfo")

MAX_SHIPS = 12
MIN_DIM, MAX_COLS, MAX_ROWS = 3, 29, 40
MAX_FLARES = 8
MAX_GUNS = 8
MAX_QUOTES = 8
MAX_QUOTE_LEN = 140
NAME_MAX = 10                       # fits the picker slot in the 8px HUD font
PALETTE_SIZE = 24                   # colors live in the browser; the server only knows how many
PIXEL_CHARS = "0" + "123456789abcdefghijklmno"[:PALETTE_SIZE]
MAX_VERSIONS = 10                   # older versions kept per ship
VERSION_GAP = 120                   # seconds: saves closer together than this are one editing session
MAX_TRASH = 24
TRASH_DAYS = 30
_NAME_RE = re.compile(r"^[A-Z0-9 .\-!'?]+$")
_ID_RE = re.compile(r"^[a-z0-9]{6,16}$")
_SHAPES = ("arch", "column")
_GUN_TYPES = ("laser", "beam", "seeker")
_PIXELS = frozenset(PIXEL_CHARS)

_now = time.time


class ShipError(ValueError):
    """The request is not valid; the message is safe to show the user."""


def _int_in(value, lo: int, hi: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ShipError(f"{what} must be a whole number from {lo} to {hi}")
    return value


def _num_in(value, lo: float, hi: float, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
        raise ShipError(f"{what} must be a number from {lo} to {hi}")
    return round(float(value), 2)


def _check_id(ship_id) -> str:
    if not isinstance(ship_id, str) or not _ID_RE.match(ship_id):
        raise ShipError("id must be 6-16 lowercase letters or digits")
    return ship_id


def validate(raw) -> dict:
    """Return a clean copy of a submitted ship, or raise ShipError."""
    if not isinstance(raw, dict):
        raise ShipError("ship must be an object")

    ship_id = raw.get("id")
    ship_id = secrets.token_hex(4) if ship_id is None or ship_id == "" else _check_id(ship_id)

    name = raw.get("name")
    if not isinstance(name, str):
        raise ShipError("name is required")
    name = " ".join(name.upper().split())
    if not 1 <= len(name) <= NAME_MAX or not _NAME_RE.match(name):
        raise ShipError(f"name must be 1-{NAME_MAX} characters: letters, digits, spaces and . - ! ' ?")

    rows = raw.get("rows")
    if not isinstance(rows, list) or not MIN_DIM <= len(rows) <= MAX_ROWS:
        raise ShipError(f"the drawing must have {MIN_DIM}-{MAX_ROWS} rows")
    if not all(isinstance(r, str) for r in rows):
        raise ShipError("rows must be strings of palette indexes")
    cols = len(rows[0])
    if not MIN_DIM <= cols <= MAX_COLS:
        raise ShipError(f"the drawing must have {MIN_DIM}-{MAX_COLS} columns")
    if any(len(r) != cols or set(r) - _PIXELS for r in rows):
        raise ShipError("every row must be the same width and contain only palette indexes")
    if all(set(r) == {"0"} for r in rows):
        raise ShipError("the drawing is empty")
    n_rows = len(rows)

    guns_raw = raw.get("guns")
    if guns_raw is None:
        # Ships saved before guns were a list: two side guns on one row and a nose.
        gun_l = _int_in(raw.get("gunL"), 0, cols - 1, "left gun column")
        gun_r = _int_in(raw.get("gunR"), 0, cols - 1, "right gun column")
        gun_row = _int_in(raw.get("gunRow"), 0, n_rows - 1, "gun row")
        nose = _int_in(raw.get("nose", cols // 2), 0, cols - 1, "nose column")
        nose_row = raw.get("noseRow")
        nose_row = 0 if nose_row is None else _int_in(nose_row, 0, n_rows - 1, "nose row")
        guns_raw = [{"c": gun_l, "r": gun_row, "type": "laser"}, {"c": nose, "r": nose_row, "type": "beam"},
                    {"c": gun_r, "r": gun_row, "type": "laser"}, {"c": nose, "r": nose_row, "type": "seeker"}]
    if not isinstance(guns_raw, list) or not 1 <= len(guns_raw) <= MAX_GUNS:
        raise ShipError(f"a ship needs 1 to {MAX_GUNS} guns")
    guns = []
    for g in guns_raw:
        if not isinstance(g, dict):
            raise ShipError("each gun must be an object")
        if g.get("type", "laser") not in _GUN_TYPES:
            raise ShipError("gun type must be laser, beam, or seeker")
        gun = {"c": _int_in(g.get("c"), 0, cols - 1, "gun column"),
               "r": _int_in(g.get("r"), 0, n_rows - 1, "gun row"),
               "type": g.get("type", "laser")}
        if g.get("color") is not None:
            gun["color"] = _int_in(g.get("color"), 1, PALETTE_SIZE, "gun color")
        guns.append(gun)

    blast = raw.get("blast")
    if blast is not None:
        if not isinstance(blast, dict):
            raise ShipError("launch blast must be an object")
        blast = {"dy": _num_in(blast.get("dy"), -120, 20, "launch blast offset"),
                 "hw": _num_in(blast.get("hw"), 0.5, 20, "launch blast width")}

    split = raw.get("split")
    if split is not None:
        split = _int_in(split, 1, n_rows - 1, "flare split row")

    flares_raw = raw.get("flares") or []
    if not isinstance(flares_raw, list) or len(flares_raw) > MAX_FLARES:
        raise ShipError(f"at most {MAX_FLARES} engine flares")
    flares = []
    for f in flares_raw:
        if not isinstance(f, dict):
            raise ShipError("each flare must be an object")
        shape = f.get("shape", "arch")
        if shape not in _SHAPES:
            raise ShipError("flare shape must be arch or column")
        flare = {
            "c": _int_in(f.get("c"), 0, cols - 1, "flare column"),
            "r": _int_in(f.get("r"), 0, n_rows - 1, "flare row"),
            "size": _num_in(f.get("size", 1), 0.3, 5, "flare size"),
            "len": _num_in(f.get("len", f.get("size", 1)), 0.3, 5, "flare length"),
            "shape": shape,
            "fire": f.get("fire") is True,
        }
        if f.get("color") is not None:
            flare["color"] = _int_in(f.get("color"), 1, PALETTE_SIZE, "flare color")
        # Optional fine-tuning the stock ships use; left out when not set.
        for key, lo, hi, what in (("dx", -1.5, 1.5, "flare x nudge"), ("dy", -1.5, 1.5, "flare y nudge"),
                                  ("taper", 0.1, 1, "flare taper"), ("wobble", 0, 2, "flare wobble")):
            if f.get(key) is not None:
                flare[key] = _num_in(f.get(key), lo, hi, what)
        flares.append(flare)

    quotes_raw = raw.get("quotes") or []
    if not isinstance(quotes_raw, list):
        raise ShipError("quotes must be a list")
    quotes = []
    for q in quotes_raw:
        if not isinstance(q, str):
            raise ShipError("each quote must be text")
        q = " ".join(q.split())
        if not q:
            continue
        if len(q) > MAX_QUOTE_LEN or any(ord(ch) < 32 for ch in q):
            raise ShipError(f"quotes must be at most {MAX_QUOTE_LEN} characters of plain text")
        quotes.append(q)
    if len(quotes) > MAX_QUOTES:
        raise ShipError(f"at most {MAX_QUOTES} quotes")

    saved_at = raw.get("savedAt")
    saved_at = saved_at if isinstance(saved_at, int) and not isinstance(saved_at, bool) and saved_at >= 0 else 0

    ship = {"id": ship_id, "name": name, "rows": list(rows), "guns": guns, "flares": flares, "split": split,
            "quotes": quotes, "savedAt": saved_at}
    if blast is not None:
        ship["blast"] = blast
    try:
        json.dumps(ship, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError as exc:        # half an emoji: it could be stored, then never sent
        raise ShipError("the text holds a broken character") from exc
    return ship


def _clean_list(items, what: str) -> list[dict]:
    out = []
    for raw in items if isinstance(items, list) else []:
        try:
            out.append(validate(raw))
        except ShipError as exc:
            logger.warning("Hangar: skipping a saved %s (%s)", what, exc)
    return out


def _read() -> dict:
    """The whole hangar. A missing file is an empty hangar, and so is a damaged one, but then "damaged" is set and
    the next write keeps the old file (_set_aside). A file that is there but can't be read right now raises
    OSError: treating that as empty would let the next save replace every ship."""
    empty = {"ships": [], "versions": {}, "trash": []}
    try:
        data = json.loads(SHIPS_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a hangar")
    except (FileNotFoundError, NotADirectoryError):
        return empty
    except (ValueError, RecursionError) as exc:
        logger.warning("Hangar: %s is damaged (%s); showing no ships", SHIPS_FILE, exc)
        return {**empty, "damaged": True}
    ships = _clean_list(data.get("ships"), "ship")[:MAX_SHIPS]
    damaged = isinstance(data.get("ships"), list) and len(ships) < len(data["ships"])
    versions = {}
    raw_versions = data.get("versions")
    for ship_id, items in (raw_versions.items() if isinstance(raw_versions, dict) else []):
        if isinstance(ship_id, str) and _ID_RE.match(ship_id):
            kept = [v for v in _clean_list(items, "version") if v["id"] == ship_id][-MAX_VERSIONS:]
            if kept:
                versions[ship_id] = kept
    trash = []
    for t in data.get("trash", []) if isinstance(data.get("trash"), list) else []:
        if isinstance(t, dict) and isinstance(t.get("deletedAt"), int):
            ship = _clean_list([t.get("ship")], "trashed ship")
            if ship:
                trash.append({"ship": ship[0], "deletedAt": t["deletedAt"]})
    return {"ships": ships, "versions": versions, "trash": _prune_trash(trash), "damaged": damaged}


def _prune_trash(trash: list[dict]) -> list[dict]:
    cutoff = int(_now()) - TRASH_DAYS * 86400
    return [t for t in trash if t["deletedAt"] >= cutoff][-MAX_TRASH:]


def _set_aside() -> None:
    """Keep a copy of a file with something unreadable in it before it's replaced."""
    kept = SHIPS_FILE.with_name(f"{SHIPS_FILE.name}.damaged-{int(_now())}")
    shutil.copyfile(SHIPS_FILE, kept)
    logger.warning("Hangar: the damaged file is kept as %s", kept)


def _write(state: dict) -> None:
    SHIPS_FILE.parent.mkdir(parents=True, exist_ok=True)
    if state.get("damaged"):
        _set_aside()
    here = {s["id"] for s in state["ships"]} | {t["ship"]["id"] for t in state["trash"]}
    tmp = SHIPS_FILE.with_name(SHIPS_FILE.name + ".tmp")
    payload = {"version": 2, "ships": state["ships"], "versions": {k: v for k, v in state["versions"].items() if k in here},
               "trash": state["trash"]}
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(payload, indent=1))
        f.flush()
        os.fsync(f.fileno())
    try:
        tmp.chmod(0o600)
    except OSError:
        pass                             # some network and USB drives have no permissions to set
    os.replace(tmp, SHIPS_FILE)          # atomic: a crash never leaves half a file


def _kept() -> bool:
    """Whether the image's data folder has a volume behind it. Without one it can be written to, but everything in it
    goes with the container at the next update."""
    if SHIPS_FILE.parent != DATA_DIR:
        return True
    try:
        points = {line.split()[4] for line in MOUNTS.read_text(encoding="utf-8").splitlines()}
    except (OSError, IndexError, UnicodeDecodeError):
        return True
    return not points.isdisjoint({str(DATA_DIR), str(DATA_DIR.parent)})


def writable() -> bool:
    """Whether saves can reach the data volume. The editor falls back to the browser when not."""
    folder = SHIPS_FILE.parent
    if not _kept():
        return False
    if SHIPS_FILE.exists():
        return os.access(SHIPS_FILE, os.W_OK) and os.access(folder, os.W_OK)
    return folder.is_dir() and os.access(folder, os.W_OK)


def load() -> list[dict]:
    """The ships in the hangar, in hangar order. The page loads without them if the file can't be read."""
    try:
        return _read()["ships"]
    except OSError as exc:
        logger.warning("Hangar: could not read %s (%s); showing no ships", SHIPS_FILE, exc)
        return []


def summary() -> dict:
    """What the editor lists: ships, the trash (newest first), and how many versions each ship has."""
    state = _read()
    return {
        "ships": state["ships"],
        "trash": [{"id": t["ship"]["id"], "name": t["ship"]["name"], "deletedAt": t["deletedAt"]}
                  for t in reversed(state["trash"])],
        "versions": {k: len(v) for k, v in state["versions"].items()},
        "writable": writable(),
        "limits": {"ships": MAX_SHIPS, "palette": PALETTE_SIZE, "cols": MAX_COLS, "rows": MAX_ROWS},
    }


def _keep_version(state: dict, old: dict, now: int) -> None:
    """Keep the version being replaced, unless it was itself saved moments ago (the same editing
    session autosaving stroke by stroke), so each session leaves one version behind."""
    if now - old["savedAt"] < VERSION_GAP:
        return
    versions = state["versions"].setdefault(old["id"], [])
    versions.append(old)
    del versions[:-MAX_VERSIONS]


def save(raw, as_new: bool = False) -> dict:
    """Add a ship, or replace the one with the same id. Returns the stored ship.

    as_new (READ_ONLY): always stored as a new ship, so nothing already in the hangar changes.
    """
    ship = validate(raw)
    state = _read()
    now = int(_now())
    taken = {s["id"] for s in state["ships"]} | {t["ship"]["id"] for t in state["trash"]}
    if as_new or ship["id"] in {t["ship"]["id"] for t in state["trash"]}:
        while ship["id"] in taken:
            ship["id"] = secrets.token_hex(4)
    ship["savedAt"] = now
    for i, existing in enumerate(state["ships"]):
        if existing["id"] == ship["id"]:
            _keep_version(state, existing, now)
            state["ships"][i] = ship
            break
    else:
        if len(state["ships"]) >= MAX_SHIPS:
            raise ShipError(f"the hangar holds {MAX_SHIPS} ships; move one to the trash first")
        state["ships"].append(ship)
    _write(state)
    return ship


def delete(ship_id) -> bool:
    """Move a ship to the trash. Returns False when there was no such ship."""
    _check_id(ship_id)
    state = _read()
    for i, ship in enumerate(state["ships"]):
        if ship["id"] == ship_id:
            del state["ships"][i]
            state["trash"] = _prune_trash(state["trash"] + [{"ship": ship, "deletedAt": int(_now())}])
            _write(state)
            return True
    return False


def restore(ship_id) -> dict | None:
    """Bring a ship back from the trash, at the end of the hangar. None when it isn't there."""
    _check_id(ship_id)
    state = _read()
    for i, t in enumerate(state["trash"]):
        if t["ship"]["id"] == ship_id:
            if len(state["ships"]) >= MAX_SHIPS:
                raise ShipError(f"the hangar holds {MAX_SHIPS} ships; move one to the trash first")
            del state["trash"][i]
            state["ships"].append(t["ship"])
            _write(state)
            return t["ship"]
    return None


def versions(ship_id) -> list[dict] | None:
    """A ship's older versions, newest first. None when there is no such ship."""
    _check_id(ship_id)
    state = _read()
    if not any(s["id"] == ship_id for s in state["ships"]):
        return None
    return list(reversed(state["versions"].get(ship_id, [])))


def revert(ship_id, saved_at) -> dict | None:
    """Make an older version current. The current one is kept as a version, so this can be undone."""
    _check_id(ship_id)
    if isinstance(saved_at, bool) or not isinstance(saved_at, int):
        raise ShipError("savedAt must be a whole number")
    state = _read()
    kept = state["versions"].get(ship_id, [])
    old = next((v for v in kept if v["savedAt"] == saved_at), None)
    for i, ship in enumerate(state["ships"]):
        if ship["id"] == ship_id and old is not None:
            kept.remove(old)
            kept.append(ship)
            del kept[:-MAX_VERSIONS]
            state["versions"][ship_id] = kept
            current = dict(old, savedAt=int(_now()))
            state["ships"][i] = current
            _write(state)
            return current
    return None


def reorder(ids) -> list[dict]:
    """Put the hangar in the given order. Must name every ship exactly once."""
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ShipError("order must be a list of ship ids")
    state = _read()
    by_id = {s["id"]: s for s in state["ships"]}
    if sorted(ids) != sorted(by_id):
        raise ShipError("order must name every ship exactly once")
    state["ships"] = [by_id[i] for i in ids]
    _write(state)
    return state["ships"]
