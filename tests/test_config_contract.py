"""core.config edges, exactly: the second side's settings, warnings for bad values, URL
clean-up, and the off switches. Written from the mutmut survivors of 2026-11-24."""
import importlib
import logging
import os
import sys
from unittest.mock import patch


def cfg(env):
    for m in [k for k in sys.modules if k.startswith("core")]:
        del sys.modules[m]
    base = {"RETURN_URL": "", "BG_IMAGE": "", "BG_MODE": "starfield", "SKY_PRESET": "summer_triangle"}
    base.update(env)
    with patch.dict(os.environ, base, clear=True):
        return importlib.import_module("core.config")


def warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "ph-intercept" and r.levelno == logging.WARNING]


def test_p2_settings_legacy_and_new():
    c = cfg({"PROVIDER": "adguard", "ADGUARD2_URL": "http://a2/control"})
    assert c.p2_settings("adguard") == (True, "http://a2/", True)
    assert c.p2_settings("bogus") == c.p2_settings("pihole")
    c = cfg({"BLOCKER_URL": "http://h", "BLOCKER2_URL": "http://h2", "BLOCKER2_DASHBOARD": "http://mine"})
    assert c.p2_settings("blocky") == (True, "http://mine", True)
    c = cfg({"BLOCKER_URL": "http://h", "BLOCKER2_URL": "http://h2:53"})
    assert c.SIDE2.error and c.p2_settings("blocky")[0] is False
    c = cfg({"BLOCKER_URL": "http://h", "BLOCKER2_URL": "http://h2"})
    assert c.p2_settings("blocky")[1] == "http://h2/"
    c = cfg({"BLOCKER_URL": "http://h", "BLOCKER2_URL": "http://h2"})
    c.SIDE2.url_ok = False
    assert c.p2_settings("blocky")[0] is False


def test_bad_ignore_patterns_are_named_in_the_warning(caplog):
    c = cfg({})
    with caplog.at_level(logging.WARNING, logger="ph-intercept"):
        out = c._compile_ignore_patterns(" ok , (bad, ,", "IGNORE_DOMAINS")
    assert [p.pattern for p in out] == ["ok"]
    assert warnings(caplog) == ["IGNORE_DOMAINS: invalid pattern '(bad' skipped (missing ), unterminated subpattern at position 0)"]


def test_bg_image(caplog):
    c = cfg({})
    with caplog.at_level(logging.WARNING, logger="ph-intercept"):
        assert c._bg_image("HTTPS://img.example/a.png") == "HTTPS://img.example/a.png"
        assert c._bg_image("/bg/a.png") == "/bg/a.png"
        assert c._bg_image("file:///etc/passwd") == ""
    assert warnings(caplog) == ["BG_IMAGE: expected an http(s) URL or a /bg/ path; ignoring it"]


def test_choice_warning(caplog):
    c = cfg({})
    with caplog.at_level(logging.WARNING, logger="ph-intercept"):
        assert c._choice("BG_MODE", "X" * 50, "starfield", ("starfield", "image")) == "starfield"
    assert warnings(caplog) == [f"BG_MODE={'x' * 40!r} is not one of starfield, image; using starfield"]


def test_return_url_refuses_scripts(caplog):
    c = cfg({})
    with caplog.at_level(logging.WARNING, logger="ph-intercept"):
        assert c._return_url("JavaScript:alert(1)") == ""
    assert warnings(caplog) == ["RETURN_URL: javascript: links can't run scripts; ESC is off"]


def test_browser_url_trims_only_spaces_and_controls():
    c = cfg({})
    assert c._browser_url(" \x00http://h/a!\t\n\" ") == 'http://h/a!"'
    assert c._browser_url("!http://h/") == "!http://h/"


def test_blocky_root():
    c = cfg({})
    assert c._blocky_root(" http://b:4000//api// ") == "http://b:4000"
    assert c._blocky_root("/http://b/") == "/http://b"


def test_off_words():
    for word, off in (("no", True), ("NO", True), ("0", True), ("False", True), ("yes", False), ("", False)):
        c = cfg({"BLOCKER_URL": "http://h", "BLOCKER_VERIFY_SSL": word})
        assert c._off("BLOCKER_VERIFY_SSL") is off, word
    assert cfg({})._off("UNSET_THING") is False
