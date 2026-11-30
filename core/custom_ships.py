"""Custom ships drawn in the ship editor (/static/ship-editor.html, SHIP_EDITOR=true).

Ships are stored as one JSON file in the data volume, so every screen that loads
this instance sees the same ships. Everything arriving from the browser is
validated and rebuilt field by field here; nothing is stored as sent.

A ship looks like:
    {"id": "a1b2c3d4", "name": "MY SHIP",
     "rows": ["00100", "01110", ...],            # 1 = pixel, nose at row 0
     "gunL": 1, "gunR": 3, "gunRow": 2, "nose": 2,
     "flares": [{"c": 2, "r": 9, "size": 1.5, "len": 1.5, "shape": "arch", "fire": false}],
     "split": null,                               # flare split row, or null
     "quotes": ["Speech-bubble line", ...]}
"""

import json
import logging
import os
import re
import secrets
from pathlib import Path

logger = logging.getLogger("ph-intercept")

SHIPS_FILE = Path("/app/data/custom-ships.json")

MAX_SHIPS = 12
MIN_DIM, MAX_COLS, MAX_ROWS = 3, 29, 40
MAX_FLARES = 8
MAX_QUOTES = 8
MAX_QUOTE_LEN = 140
NAME_MAX = 10                       # fits the picker slot in the 8px HUD font
_NAME_RE = re.compile(r"^[A-Z0-9 .\-!'?]+$")
_ID_RE = re.compile(r"^[a-z0-9]{6,16}$")
_SHAPES = ("arch", "column")


class ShipError(ValueError):
    """The submitted ship is not valid; the message is safe to show the user."""


def _int_in(value, lo: int, hi: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ShipError(f"{what} must be a whole number from {lo} to {hi}")
    return value


def _num_in(value, lo: float, hi: float, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
        raise ShipError(f"{what} must be a number from {lo} to {hi}")
    return round(float(value), 2)


def validate(raw) -> dict:
    """Return a clean copy of a submitted ship, or raise ShipError."""
    if not isinstance(raw, dict):
        raise ShipError("ship must be an object")

    ship_id = raw.get("id")
    if ship_id is None or ship_id == "":
        ship_id = secrets.token_hex(4)
    elif not isinstance(ship_id, str) or not _ID_RE.match(ship_id):
        raise ShipError("id must be 6-16 lowercase letters or digits")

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
        raise ShipError("rows must be strings of 0s and 1s")
    cols = len(rows[0])
    if not MIN_DIM <= cols <= MAX_COLS:
        raise ShipError(f"the drawing must have {MIN_DIM}-{MAX_COLS} columns")
    if any(len(r) != cols or set(r) - {"0", "1"} for r in rows):
        raise ShipError("every row must be the same width and contain only 0s and 1s")
    if not any("1" in r for r in rows):
        raise ShipError("the drawing is empty")
    n_rows = len(rows)

    gun_l = _int_in(raw.get("gunL"), 0, cols - 1, "left gun column")
    gun_r = _int_in(raw.get("gunR"), 0, cols - 1, "right gun column")
    gun_row = _int_in(raw.get("gunRow"), 0, n_rows - 1, "gun row")
    nose = _int_in(raw.get("nose"), 0, cols - 1, "nose column")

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
        flares.append({
            "c": _int_in(f.get("c"), 0, cols - 1, "flare column"),
            "r": _int_in(f.get("r"), 0, n_rows - 1, "flare row"),
            "size": _num_in(f.get("size", 1), 0.3, 5, "flare size"),
            "len": _num_in(f.get("len", f.get("size", 1)), 0.3, 5, "flare length"),
            "shape": shape,
            "fire": f.get("fire") is True,
        })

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

    return {"id": ship_id, "name": name, "rows": list(rows), "gunL": gun_l, "gunR": gun_r,
            "gunRow": gun_row, "nose": nose, "flares": flares, "split": split, "quotes": quotes}


def load() -> list[dict]:
    """All saved ships, oldest first. A missing or damaged file means no ships."""
    try:
        data = json.loads(SHIPS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except Exception as exc:
        logger.warning("Custom ships: could not read %s (%s); showing none", SHIPS_FILE, exc)
        return []
    ships = []
    for raw in data.get("ships", []) if isinstance(data, dict) else []:
        try:
            ships.append(validate(raw))
        except ShipError as exc:
            logger.warning("Custom ships: skipping a saved ship (%s)", exc)
    return ships[:MAX_SHIPS]


def _write(ships: list[dict]) -> None:
    SHIPS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SHIPS_FILE.with_name(SHIPS_FILE.name + ".tmp")
    tmp.write_text(json.dumps({"version": 1, "ships": ships}, indent=1), encoding="utf-8")
    tmp.chmod(0o600)
    os.replace(tmp, SHIPS_FILE)          # atomic: a crash never leaves half a file


def save(raw) -> dict:
    """Add a ship, or replace the one with the same id. Returns the stored ship."""
    ship = validate(raw)
    ships = load()
    for i, existing in enumerate(ships):
        if existing["id"] == ship["id"]:
            ships[i] = ship
            break
    else:
        if len(ships) >= MAX_SHIPS:
            raise ShipError(f"you already have {MAX_SHIPS} custom ships; delete one first")
        ships.append(ship)
    _write(ships)
    return ship


def delete(ship_id) -> bool:
    """Remove a ship by id. Returns False when there was no such ship."""
    if not isinstance(ship_id, str) or not _ID_RE.match(ship_id):
        raise ShipError("id must be 6-16 lowercase letters or digits")
    ships = load()
    kept = [s for s in ships if s["id"] != ship_id]
    if len(kept) == len(ships):
        return False
    _write(kept)
    return True
