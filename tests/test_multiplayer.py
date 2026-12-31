"""Unit tests for core/multiplayer.py — state persistence, mode validation."""

import json
import sys
from pathlib import Path

import pytest


# ── Helpers ───────────────────────────────────────────────────────────────────

def _fresh(tmp_path: Path):
    """Import a fresh core.multiplayer with session file rooted in tmp_path."""
    mods = [k for k in sys.modules if k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    import core.multiplayer as mp
    mp._SESSION_FILE = tmp_path / ".2p_session"
    return mp


# ── get_status ────────────────────────────────────────────────────────────────

class TestGetStatus:
    def test_no_file_defaults_to_off(self, tmp_path):
        mp = _fresh(tmp_path)
        status = mp.get_status(local_configured=False)
        assert status["mode"] == "off"
        assert status["local_configured"] is False

    def test_local_configured_flag_passed_through(self, tmp_path):
        mp = _fresh(tmp_path)
        assert mp.get_status(local_configured=True)["local_configured"] is True
        assert mp.get_status(local_configured=False)["local_configured"] is False

    def test_mode_off_has_only_expected_keys(self, tmp_path):
        mp = _fresh(tmp_path)
        status = mp.get_status(local_configured=False)
        assert set(status.keys()) == {"mode", "local_configured"}

    def test_mode_local_unconfigured_falls_back_to_off(self, tmp_path):
        mp = _fresh(tmp_path)
        mp._SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        mp._SESSION_FILE.write_text(json.dumps({"mode": "local"}))
        status = mp.get_status(local_configured=False)
        assert status["mode"] == "off"

    def test_mode_local_with_configured_returns_local(self, tmp_path):
        mp = _fresh(tmp_path)
        mp._SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        mp._SESSION_FILE.write_text(json.dumps({"mode": "local"}))
        status = mp.get_status(local_configured=True)
        assert status["mode"] == "local"

    def test_mode_local_has_only_expected_keys(self, tmp_path):
        mp = _fresh(tmp_path)
        mp._SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        mp._SESSION_FILE.write_text(json.dumps({"mode": "local"}))
        status = mp.get_status(local_configured=True)
        assert set(status.keys()) == {"mode", "local_configured"}

    def test_corrupted_file_defaults_to_off(self, tmp_path):
        mp = _fresh(tmp_path)
        mp._SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        mp._SESSION_FILE.write_text("not valid json{{{")
        status = mp.get_status(local_configured=True)
        assert status["mode"] == "off"

    def test_missing_mode_key_defaults_to_off(self, tmp_path):
        mp = _fresh(tmp_path)
        mp._SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        mp._SESSION_FILE.write_text(json.dumps({"other_key": "value"}))
        status = mp.get_status(local_configured=True)
        assert status["mode"] == "off"


# ── set_mode ──────────────────────────────────────────────────────────────────

class TestSetMode:
    def test_set_off(self, tmp_path):
        mp = _fresh(tmp_path)
        result = mp.set_mode("off", local_configured=True)
        assert result["mode"] == "off"

    def test_set_local_with_configured(self, tmp_path):
        mp = _fresh(tmp_path)
        result = mp.set_mode("local", local_configured=True)
        assert result["mode"] == "local"

    def test_set_local_without_config_raises(self, tmp_path):
        mp = _fresh(tmp_path)
        with pytest.raises(ValueError, match="second instance"):
            mp.set_mode("local", local_configured=False)

    def test_invalid_mode_raises_value_error(self, tmp_path):
        mp = _fresh(tmp_path)
        with pytest.raises(ValueError, match="invalid mode"):
            mp.set_mode("badmode", local_configured=False)

    def test_invalid_mode_nothing_written(self, tmp_path):
        mp = _fresh(tmp_path)
        try:
            mp.set_mode("bogus", local_configured=False)
        except ValueError:
            pass
        assert not mp._SESSION_FILE.exists()

    def test_set_mode_persists_to_file(self, tmp_path):
        mp = _fresh(tmp_path)
        mp.set_mode("local", local_configured=True)
        assert mp._SESSION_FILE.exists()
        data = json.loads(mp._SESSION_FILE.read_text())
        assert data["mode"] == "local"

    def test_set_off_persists_to_file(self, tmp_path):
        mp = _fresh(tmp_path)
        mp.set_mode("off", local_configured=True)
        assert mp._SESSION_FILE.exists()
        data = json.loads(mp._SESSION_FILE.read_text())
        assert data["mode"] == "off"

    def test_set_mode_returns_status_shape(self, tmp_path):
        mp = _fresh(tmp_path)
        result = mp.set_mode("off", local_configured=False)
        assert set(result.keys()) == {"mode", "local_configured"}

    def test_only_valid_modes_are_off_and_local(self, tmp_path):
        mp = _fresh(tmp_path)
        for bad in ("remote", "REMOTE", "LOCAL", "ON", "bogus", ""):
            with pytest.raises(ValueError):
                mp.set_mode(bad, local_configured=True)

    def test_switch_from_local_to_off(self, tmp_path):
        mp = _fresh(tmp_path)
        mp.set_mode("local", local_configured=True)
        result = mp.set_mode("off", local_configured=True)
        assert result["mode"] == "off"
        data = json.loads(mp._SESSION_FILE.read_text())
        assert data["mode"] == "off"


# ── A data folder the app can't write (read-only container, host folder owned by someone else) ──

def _unwritable(tmp_path: Path, how: str) -> Path:
    if how == "file-in-the-way":
        (tmp_path / "data").write_text("")
        return tmp_path / "data" / ".2p_session"
    folder = tmp_path / "data"
    folder.mkdir()
    folder.chmod(0o555)
    return folder / ".2p_session"


@pytest.fixture(params=["file-in-the-way", "read-only-folder"])
def unwritable_mp(request, tmp_path):
    mp = _fresh(tmp_path)
    mp._SESSION_FILE = _unwritable(tmp_path, request.param)
    if request.param == "read-only-folder":
        probe = mp._SESSION_FILE.parent / "probe"
        try:
            probe.write_text("")
            pytest.skip("running as a user that can write a 0555 folder")
        except OSError:
            pass
    yield mp
    if request.param == "read-only-folder":
        mp._SESSION_FILE.parent.chmod(0o755)


class TestUnwritableDataFolder:
    def test_set_mode_still_works(self, unwritable_mp):
        assert unwritable_mp.set_mode("local", local_configured=True)["mode"] == "local"
        assert unwritable_mp.get_status(local_configured=True)["mode"] == "local"
        assert unwritable_mp.set_mode("off", local_configured=True)["mode"] == "off"
        assert unwritable_mp.get_status(local_configured=True)["mode"] == "off"

    def test_unsaved_local_still_falls_back_when_p2_goes_away(self, unwritable_mp):
        unwritable_mp.set_mode("local", local_configured=True)
        assert unwritable_mp.get_status(local_configured=False)["mode"] == "off"

    def test_warns_once_naming_the_folder_and_the_fix(self, unwritable_mp, caplog):
        caplog.set_level("WARNING", logger="ph-intercept")
        for mode in ("local", "off", "local"):
            unwritable_mp.set_mode(mode, local_configured=True)
        lines = [r.getMessage() for r in caplog.records if "2-player mode can't be saved" in r.getMessage()]
        assert len(lines) == 1
        assert str(unwritable_mp._SESSION_FILE.parent) in lines[0] and "UID 1000" in lines[0]

    def test_nothing_is_written_anywhere_else(self, unwritable_mp, tmp_path):
        before = sorted(p.name for p in tmp_path.rglob("*") if p.is_file())
        unwritable_mp.set_mode("local", local_configured=True)
        assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == before


def test_a_later_successful_save_is_read_from_the_file_again(tmp_path):
    mp = _fresh(tmp_path)
    mp._SESSION_FILE = _unwritable(tmp_path, "file-in-the-way")
    mp.set_mode("local", local_configured=True)
    mp._SESSION_FILE = tmp_path / "ok" / ".2p_session"
    mp.set_mode("off", local_configured=True)
    assert json.loads(mp._SESSION_FILE.read_text())["mode"] == "off"
    mp._SESSION_FILE.write_text(json.dumps({"mode": "local"}))
    assert mp.get_status(local_configured=True)["mode"] == "local"
