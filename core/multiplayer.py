import json
from pathlib import Path

from . import notice

_SESSION_FILE = Path("/app/data/.2p_session")

_VALID_MODES = frozenset(["off", "local"])

# The last choice that couldn't be written (a read-only container, or a host folder the app
# user can't write), kept here so the switch still works until the next restart.
_unsaved: dict | None = None


def _load() -> dict:
    if _unsaved is not None:
        return dict(_unsaved)
    try:
        return json.loads(_SESSION_FILE.read_text())
    except Exception:
        return {}


def _save(data: dict) -> None:
    global _unsaved
    try:
        _SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        _SESSION_FILE.write_text(json.dumps(data))
        _SESSION_FILE.chmod(0o600)
    except OSError as exc:
        _unsaved = dict(data)
        notice.warn_once("2p-mode", f"2-player mode can't be saved to {_SESSION_FILE.parent} ({exc.strerror or exc}), "
                                    "so the choice lasts until the next restart. Mount a volume the app user "
                                    "(UID 1000) can write there to keep it.")
    else:
        _unsaved = None


def get_status(local_configured: bool) -> dict:
    data = _load()
    mode = data.get("mode", "off")
    if mode == "local" and not local_configured:
        mode = "off"
    return {"mode": mode, "local_configured": local_configured}


def set_mode(mode: str, local_configured: bool) -> dict:
    if mode not in _VALID_MODES:
        raise ValueError(f"invalid mode: {mode!r}")
    if mode == "local" and not local_configured:
        raise ValueError("local mode requires a configured second instance")
    data = _load()
    data["mode"] = mode
    _save(data)
    return get_status(local_configured)
