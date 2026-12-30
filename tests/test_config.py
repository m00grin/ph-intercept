"""Tests for core/config.py — env var parsing and edge cases."""

import importlib
import os
import sys
from unittest.mock import patch

import pytest


def _load_config(env_overrides: dict):
    """Load a fresh core.config with the given env vars."""
    mods = [k for k in sys.modules if k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    base = {
        "PIHOLE_URL": "http://192.168.1.2:8053/api",
        "PIHOLE_PASSWORD": "secret",
        "PIHOLE_VERIFY_SSL": "true",
        "RETURN_URL": "",
        "BG_IMAGE": "",
        "BG_MODE": "starfield",
        "SKY_PRESET": "summer_triangle",
    }
    base.update(env_overrides)
    with patch.dict(os.environ, base, clear=True):
        import core.config as cfg
        return cfg


class TestPiholeUrl:
    def test_standard_url_builds_dashboard(self):
        cfg = _load_config({"PIHOLE_URL": "http://192.168.1.2:8053/api"})
        assert cfg.PIHOLE_BASE == "http://192.168.1.2:8053/api"
        assert cfg.PIHOLE_DASHBOARD == "http://192.168.1.2:8053/admin"

    def test_url_with_trailing_slash(self):
        cfg = _load_config({"PIHOLE_URL": "http://pihole:8053/api/"})
        assert cfg.PIHOLE_DASHBOARD == "http://pihole:8053/admin"

    def test_url_without_api_suffix(self):
  # If user accidentally omits /api, dashboard is still /admin off the host
        cfg = _load_config({"PIHOLE_URL": "http://pihole:8053"})
        assert cfg.PIHOLE_DASHBOARD == "http://pihole:8053/admin"

    def test_url_no_port(self):
        cfg = _load_config({"PIHOLE_URL": "http://pihole/api"})
        assert cfg.PIHOLE_DASHBOARD == "http://pihole/admin"

    def test_default_url_when_not_set(self):
        mods = [k for k in sys.modules if k.startswith("core")]
        for m in mods:
            del sys.modules[m]
        env = {"PIHOLE_PASSWORD": "", "PIHOLE_VERIFY_SSL": "true",
                "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
        with patch.dict(os.environ, env, clear=True):
            import core.config as cfg
            assert cfg.PIHOLE_BASE == "http://pihole:8053/api"


class TestVerifySsl:
    @pytest.mark.parametrize("val,expected", [
        ("true",  True),
        ("True",  True),
        ("TRUE",  True),
        ("1", True),
        ("yes", True),
        ("false", False),
        ("False", False),
        ("FALSE", False),
        ("0", False),
        ("no", False),
        ("NO", False),
    ])
    def test_ssl_parsing(self, val, expected):
        cfg = _load_config({"PIHOLE_VERIFY_SSL": val})
        assert cfg.PIHOLE_VERIFY_SSL is expected

    def test_ssl_default_is_true(self):
        mods = [k for k in sys.modules if k.startswith("core")]
        for m in mods:
            del sys.modules[m]
        env = {"PIHOLE_URL": "http://pihole:8053/api", "PIHOLE_PASSWORD": "",
                "RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
        with patch.dict(os.environ, env, clear=True):
            import core.config as cfg
            assert cfg.PIHOLE_VERIFY_SSL is True


class TestBgMode:
    def test_starfield_mode(self):
        cfg = _load_config({"BG_MODE": "starfield", "BG_IMAGE": ""})
        assert cfg.BG_MODE == "starfield"

    def test_dark_mode(self):
        cfg = _load_config({"BG_MODE": "dark", "BG_IMAGE": ""})
        assert cfg.BG_MODE == "dark"

    def test_nebula_mode(self):
        cfg = _load_config({"BG_MODE": "nebula", "BG_IMAGE": ""})
        assert cfg.BG_MODE == "nebula"

    def test_outrun_mode(self):
        cfg = _load_config({"BG_MODE": "outrun", "BG_IMAGE": ""})
        assert cfg.BG_MODE == "outrun"

    def test_bg_mode_uppercase_is_lowercased(self):
        cfg = _load_config({"BG_MODE": "STARFIELD", "BG_IMAGE": ""})
        assert cfg.BG_MODE == "starfield"

    def test_bg_image_overrides_bg_mode(self):
        cfg = _load_config({"BG_MODE": "starfield", "BG_IMAGE": "/bg/my-photo.jpg"})
        assert cfg.BG_MODE == "image"
        assert cfg.BG_IMAGE == "/bg/my-photo.jpg"

    def test_blank_bg_image_and_mode_fall_back_to_default(self):
        # Unraid and CasaOS pass every field, blank ones included.
        cfg = _load_config({"BG_MODE": "starfield", "BG_IMAGE": "", "SKY_PRESET": "summer_triangle"})
        assert cfg.BG_MODE == "starfield" and cfg.BG_IMAGE == ""

    def test_bg_image_url(self):
        cfg = _load_config({"BG_IMAGE": "https://example.com/space.jpg"})
        assert cfg.BG_MODE == "image"
        assert cfg.BG_IMAGE == "https://example.com/space.jpg"


class TestSkyPreset:
    @pytest.mark.parametrize("preset", [
        "summer_triangle", "orion", "scorpius", "southern_cross"
    ])
    def test_valid_presets_exist(self, preset):
        cfg = _load_config({"SKY_PRESET": preset})
        assert preset in cfg.SKY_PRESETS
        assert "ra" in cfg.SKY_PRESETS[preset]
        assert "dec" in cfg.SKY_PRESETS[preset]

    def test_preset_uppercase_is_lowercased(self):
        cfg = _load_config({"SKY_PRESET": "ORION"})
        assert cfg.SKY_PRESET == "orion"

    def test_invalid_preset_falls_back(self):
        assert _load_config({"SKY_PRESET": "invalid_region"}).SKY_PRESET == "summer_triangle"

    def test_all_presets_have_numeric_coordinates(self):
        cfg = _load_config({})
        for name, coords in cfg.SKY_PRESETS.items():
            assert isinstance(coords["ra"], (int, float)), f"{name}.ra not numeric"
            assert isinstance(coords["dec"], (int, float)), f"{name}.dec not numeric"


class TestReturnUrl:
    def test_empty_return_url(self):
        cfg = _load_config({"RETURN_URL": ""})
        assert cfg.RETURN_URL == ""

    def test_set_return_url(self):
        cfg = _load_config({"RETURN_URL": "http://homepage.local"})
        assert cfg.RETURN_URL == "http://homepage.local"


class TestIgnoreDomains:
    def test_unset_produces_empty_list(self):
        cfg = _load_config({})
        assert cfg.IGNORE_DOMAIN_PATTERNS == []

    def test_empty_string_produces_empty_list(self):
        cfg = _load_config({"PIHOLE_IGNORE_DOMAINS": ""})
        assert cfg.IGNORE_DOMAIN_PATTERNS == []

    def test_single_pattern_compiled(self):
        cfg = _load_config({"PIHOLE_IGNORE_DOMAINS": r".*\.local$"})
        assert len(cfg.IGNORE_DOMAIN_PATTERNS) == 1
        assert cfg.IGNORE_DOMAIN_PATTERNS[0].search("device.home.local")
        assert not cfg.IGNORE_DOMAIN_PATTERNS[0].search("example.com")

    def test_multiple_patterns_compiled(self):
        cfg = _load_config({"PIHOLE_IGNORE_DOMAINS": r".*\.local$,.*\.internal$"})
        assert len(cfg.IGNORE_DOMAIN_PATTERNS) == 2

    def test_patterns_are_case_insensitive(self):
        cfg = _load_config({"PIHOLE_IGNORE_DOMAINS": r".*\.LOCAL$"})
        assert cfg.IGNORE_DOMAIN_PATTERNS[0].search("device.home.local")

    def test_whitespace_around_patterns_trimmed(self):
        cfg = _load_config({"PIHOLE_IGNORE_DOMAINS": r"  .*\.local$  ,  .*\.internal$  "})
        assert len(cfg.IGNORE_DOMAIN_PATTERNS) == 2

    def test_blank_entries_skipped(self):
        cfg = _load_config({"PIHOLE_IGNORE_DOMAINS": r".*\.local$,,.*\.internal$"})
        assert len(cfg.IGNORE_DOMAIN_PATTERNS) == 2

    def test_invalid_pattern_skipped_with_warning(self):
        import logging
        cfg = _load_config({"PIHOLE_IGNORE_DOMAINS": r".*\.local$,[invalid,.*\.internal$"})
        assert len(cfg.IGNORE_DOMAIN_PATTERNS) == 2
        assert cfg.IGNORE_DOMAIN_PATTERNS[0].search("device.home.local")
        assert cfg.IGNORE_DOMAIN_PATTERNS[1].search("vault.internal")


class TestTwoPlayerConfig:
    def test_pihole2_url_not_set_local_not_configured(self):
        cfg = _load_config({"PIHOLE2_URL": ""})
        assert cfg.TWO_PLAYER_LOCAL_CONFIGURED is False

    def test_pihole2_url_set_local_configured(self):
        cfg = _load_config({"PIHOLE2_URL": "http://pihole2:8053/api"})
        assert cfg.TWO_PLAYER_LOCAL_CONFIGURED is True

    def test_pihole2_url_placeholder_not_configured(self):
        cfg = _load_config({"PIHOLE2_URL": "http://CHANGE.ME.2:8053/api"})
        assert cfg.TWO_PLAYER_LOCAL_CONFIGURED is False

    def test_pihole2_url_bad_scheme_not_configured(self):
        cfg = _load_config({"PIHOLE2_URL": "ftp://pihole2:8053/api"})
        assert cfg.TWO_PLAYER_LOCAL_CONFIGURED is False

    def test_pihole2_url_https_scheme_configured(self):
        cfg = _load_config({"PIHOLE2_URL": "https://pihole2.local/api"})
        assert cfg.TWO_PLAYER_LOCAL_CONFIGURED is True

    def test_two_player_enabled_always_true(self):
        """TWO_PLAYER_ENABLED is always True now — the 2P button is always shown."""
        cfg = _load_config({"PIHOLE2_URL": ""})
        assert cfg.TWO_PLAYER_ENABLED is True

    def test_two_player_enabled_true_even_with_placeholder(self):
        cfg = _load_config({"PIHOLE2_URL": "http://CHANGE.ME.2:8053/api"})
        assert cfg.TWO_PLAYER_ENABLED is True

    def test_pihole2_dashboard_empty_when_url_not_set(self):
        cfg = _load_config({"PIHOLE2_URL": ""})
        assert cfg.PIHOLE2_DASHBOARD == ""

    def test_pihole2_dashboard_computed_from_url(self):
        cfg = _load_config({"PIHOLE2_URL": "http://pihole2:8053/api"})
        assert cfg.PIHOLE2_DASHBOARD == "http://pihole2:8053/admin"

    def test_pihole2_dashboard_strips_trailing_slash(self):
        cfg = _load_config({"PIHOLE2_URL": "http://pihole2:8053/api/"})
        assert cfg.PIHOLE2_DASHBOARD == "http://pihole2:8053/admin"

    def test_pihole2_dashboard_strips_api_suffix(self):
        cfg = _load_config({"PIHOLE2_URL": "http://pihole2:8053/api"})
        assert cfg.PIHOLE2_DASHBOARD.endswith("/admin")
        assert "/api" not in cfg.PIHOLE2_DASHBOARD

    def test_pihole2_dashboard_no_port(self):
        cfg = _load_config({"PIHOLE2_URL": "http://pihole2/api"})
        assert cfg.PIHOLE2_DASHBOARD == "http://pihole2/admin"

    # ── Provider-neutral P2 resolution (Pi-hole primary) ──
    def test_p2_neutral_resolves_to_pihole_when_provider_pihole(self):
        cfg = _load_config({"PIHOLE2_URL": "http://pihole2:8053/api"})
        assert cfg.P2_CONFIGURED is True
        assert cfg.P2_DASHBOARD == "http://pihole2:8053/admin"
        assert cfg.P2_VERIFY_SSL is True

    def test_p2_pihole_ignores_adguard2_vars(self):
        """Under Pi-hole, a stray ADGUARD2_URL must not configure P2."""
        cfg = _load_config({"PIHOLE2_URL": "", "ADGUARD2_URL": "http://adguard2:3000/control"})
        assert cfg.P2_CONFIGURED is False

    def test_pihole2_verify_ssl_default_true(self):
        cfg = _load_config({"PIHOLE2_URL": "https://pihole2/api"})
        assert cfg.PIHOLE2_VERIFY_SSL is True
        assert cfg.P2_VERIFY_SSL is True

    def test_pihole2_verify_ssl_false(self):
        cfg = _load_config({"PIHOLE2_URL": "https://pihole2/api", "PIHOLE2_VERIFY_SSL": "false"})
        assert cfg.PIHOLE2_VERIFY_SSL is False
        assert cfg.P2_VERIFY_SSL is False


class TestAdGuardSecondInstance:
    def _adguard(self, **overrides):
        env = {
            "PROVIDER": "adguard",
            "ADGUARD_URL": "http://adguard:3000/control",
            "ADGUARD_USERNAME": "admin",
            "ADGUARD_PASSWORD": "pw",
        }
        env.update(overrides)
        return _load_config(env)

    def test_adguard2_not_set_not_configured(self):
        cfg = self._adguard(ADGUARD2_URL="")
        assert cfg.P2_CONFIGURED is False
        assert cfg.TWO_PLAYER_LOCAL_CONFIGURED is False

    def test_adguard2_set_configured(self):
        cfg = self._adguard(ADGUARD2_URL="http://adguard2:3000/control")
        assert cfg.P2_CONFIGURED is True
        assert cfg.TWO_PLAYER_LOCAL_CONFIGURED is True

    def test_adguard2_placeholder_not_configured(self):
        cfg = self._adguard(ADGUARD2_URL="http://CHANGE.ME:3000/control")
        assert cfg.P2_CONFIGURED is False

    def test_adguard2_bad_scheme_not_configured(self):
        cfg = self._adguard(ADGUARD2_URL="ftp://adguard2:3000/control")
        assert cfg.P2_CONFIGURED is False

    def test_adguard2_dashboard_strips_control_suffix(self):
        cfg = self._adguard(ADGUARD2_URL="http://adguard2:3000/control")
        assert cfg.P2_DASHBOARD == "http://adguard2:3000/"
        assert "/control" not in cfg.P2_DASHBOARD

    def test_adguard2_dashboard_empty_when_unset(self):
        cfg = self._adguard(ADGUARD2_URL="")
        assert cfg.ADGUARD2_DASHBOARD == ""
        assert cfg.P2_DASHBOARD == ""

    def test_adguard2_verify_ssl_default_true(self):
        cfg = self._adguard(ADGUARD2_URL="https://adguard2/control")
        assert cfg.P2_VERIFY_SSL is True

    def test_adguard2_verify_ssl_false(self):
        cfg = self._adguard(ADGUARD2_URL="https://adguard2/control", ADGUARD2_VERIFY_SSL="false")
        assert cfg.ADGUARD2_VERIFY_SSL is False
        assert cfg.P2_VERIFY_SSL is False

    def test_adguard_ignores_pihole2_vars(self):
        """Under AdGuard, a stray PIHOLE2_URL must not configure P2."""
        cfg = self._adguard(ADGUARD2_URL="", PIHOLE2_URL="http://pihole2:8053/api")
        assert cfg.P2_CONFIGURED is False


class TestTechnitium:
    def _tech(self, **overrides):
        env = {
            "PROVIDER": "technitium",
            "TECHNITIUM_URL": "http://technitium:5380",
            "TECHNITIUM_TOKEN": "tok",
        }
        env.update(overrides)
        return _load_config(env)

    def test_default_url_and_dashboard(self):
        cfg = _load_config({"PROVIDER": "technitium"})
        assert cfg.TECHNITIUM_BASE == "http://technitium:5380"
        assert cfg.TECHNITIUM_DASHBOARD == "http://technitium:5380/"

    def test_url_trailing_slash_stripped(self):
        cfg = self._tech(TECHNITIUM_URL="http://tech:5380/")
        assert cfg.TECHNITIUM_BASE == "http://tech:5380"
        assert cfg.TECHNITIUM_DASHBOARD == "http://tech:5380/"

    def test_query_log_defaults(self):
        cfg = self._tech()
        assert cfg.TECHNITIUM_LOG_APP == "Query Logs (Sqlite)"
        assert cfg.TECHNITIUM_LOG_CLASS == "QueryLogsSqlite.App"

    def test_query_log_overrides(self):
        cfg = self._tech(TECHNITIUM_QUERY_LOG_APP="My Logs", TECHNITIUM_QUERY_LOG_CLASS="X.App")
        assert cfg.TECHNITIUM_LOG_APP == "My Logs"
        assert cfg.TECHNITIUM_LOG_CLASS == "X.App"

    def test_verify_ssl_false(self):
        cfg = self._tech(TECHNITIUM_VERIFY_SSL="false")
        assert cfg.TECHNITIUM_VERIFY_SSL is False

    def test_ignore_domains_compiled(self):
        cfg = self._tech(TECHNITIUM_IGNORE_DOMAINS=r".*\.local$")
        assert len(cfg.TECHNITIUM_IGNORE_DOMAIN_PATTERNS) == 1
        assert cfg.TECHNITIUM_IGNORE_DOMAIN_PATTERNS[0].search("host.local")

    # ── Second instance ──
    def test_tech2_not_set_not_configured(self):
        cfg = self._tech(TECHNITIUM2_URL="")
        assert cfg.P2_CONFIGURED is False
        assert cfg.TWO_PLAYER_LOCAL_CONFIGURED is False

    def test_tech2_set_configured(self):
        cfg = self._tech(TECHNITIUM2_URL="http://tech2:5380")
        assert cfg.P2_CONFIGURED is True
        assert cfg.TWO_PLAYER_LOCAL_CONFIGURED is True

    def test_tech2_placeholder_not_configured(self):
        cfg = self._tech(TECHNITIUM2_URL="http://CHANGE.ME:5380")
        assert cfg.P2_CONFIGURED is False

    def test_tech2_bad_scheme_not_configured(self):
        cfg = self._tech(TECHNITIUM2_URL="ftp://tech2:5380")
        assert cfg.P2_CONFIGURED is False

    def test_tech2_dashboard_resolved(self):
        cfg = self._tech(TECHNITIUM2_URL="http://tech2:5380/")
        assert cfg.P2_DASHBOARD == "http://tech2:5380/"
        assert cfg.TECHNITIUM2_DASHBOARD == "http://tech2:5380/"

    def test_tech2_dashboard_empty_when_unset(self):
        cfg = self._tech(TECHNITIUM2_URL="")
        assert cfg.TECHNITIUM2_DASHBOARD == ""
        assert cfg.P2_DASHBOARD == ""

    def test_tech2_verify_ssl_false(self):
        cfg = self._tech(TECHNITIUM2_URL="https://tech2:5380", TECHNITIUM2_VERIFY_SSL="false")
        assert cfg.TECHNITIUM2_VERIFY_SSL is False
        assert cfg.P2_VERIFY_SSL is False

    def test_tech2_query_log_defaults_inherit_primary(self):
        cfg = self._tech(TECHNITIUM_QUERY_LOG_APP="Shared Logs")
        assert cfg.TECHNITIUM2_LOG_APP == "Shared Logs"

    def test_tech2_query_log_independent_override(self):
        cfg = self._tech(TECHNITIUM_QUERY_LOG_APP="Primary", TECHNITIUM2_QUERY_LOG_APP="Secondary")
        assert cfg.TECHNITIUM_LOG_APP == "Primary"
        assert cfg.TECHNITIUM2_LOG_APP == "Secondary"

    def test_technitium_ignores_pihole2_vars(self):
        """Under Technitium, a stray PIHOLE2_URL must not configure P2."""
        cfg = self._tech(TECHNITIUM2_URL="", PIHOLE2_URL="http://pihole2:8053/api")
        assert cfg.P2_CONFIGURED is False

    def test_pihole_default_unaffected_by_technitium_vars(self):
        """A single-instance Pi-hole user who never sets TECHNITIUM* still works."""
        cfg = _load_config({"PIHOLE2_URL": ""})
        assert cfg.P2_CONFIGURED is False
        assert cfg.TECHNITIUM_BASE == "http://technitium:5380"  # default, harmless


# ── Untyped BLOCKER_* side: verification at startup ──────────────────────────
# The HTTP client is built before detection and kept, so an older per-provider
# verify setting has to count from the start (1.6.1 list, found during 1.6.0).

def _neutral(env):
    import importlib
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, env, clear=True):
        cfg = importlib.import_module("core.config")
    return cfg.neutral_verify(1), cfg.neutral_verify(2)


@pytest.mark.parametrize("older", ["PIHOLE_VERIFY_SSL", "ADGUARD_VERIFY_SSL", "TECHNITIUM_VERIFY_SSL", "BLOCKY_VERIFY_SSL"])
def test_untyped_side_one_honours_an_older_verify_setting(older):
    assert _neutral({"BLOCKER_URL": "https://a.test", "BLOCKER2_URL": "https://b.test", older: "false"}) == (False, True)


@pytest.mark.parametrize("older", ["PIHOLE2_VERIFY_SSL", "ADGUARD2_VERIFY_SSL", "TECHNITIUM2_VERIFY_SSL", "BLOCKY2_VERIFY_SSL"])
def test_untyped_side_two_honours_an_older_verify_setting(older):
    assert _neutral({"BLOCKER_URL": "https://a.test", "BLOCKER2_URL": "https://b.test", older: "false"}) == (True, False)


def test_untyped_sides_verify_by_default_and_on_the_neutral_setting():
    base = {"BLOCKER_URL": "https://a.test", "BLOCKER2_URL": "https://b.test"}
    assert _neutral(base) == (True, True)
    assert _neutral({**base, "BLOCKER_VERIFY_SSL": "false", "BLOCKER2_VERIFY_SSL": "0"}) == (False, False)
    assert _neutral({**base, "ADGUARD_VERIFY_SSL": "true"}) == (True, True)
