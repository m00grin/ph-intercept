"""Logging: one logger for everything, LOG_LEVEL, and provider messages in the
startup report's shape."""
import importlib
import logging
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from core import log, notice

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _restore_level():
    level = log.logger.level
    yield
    log.logger.setLevel(level)


@pytest.mark.parametrize("raw,name,level", [
    ("debug", "debug", logging.DEBUG), (" WARNING ", "warning", logging.WARNING), ("", "info", logging.INFO),
    (None, "info", logging.INFO), ("error", "error", logging.ERROR),
])
def test_log_level(raw, name, level):
    assert log.configure(raw) == name and log.logger.level == level


def test_unknown_log_level_says_so_and_uses_info(caplog):
    caplog.set_level(logging.INFO, logger="ph-intercept")
    assert log.configure("verbose") == "info" and log.logger.level == logging.INFO
    assert "LOG_LEVEL='verbose' is not one of debug, info, warning, error; using info" in caplog.text


def test_every_module_logs_to_the_one_logger():
    # A module-named logger has no handler: its debug and info lines would never show, whatever LOG_LEVEL says.
    for f in [ROOT / "app.py", *(ROOT / "core").glob("*.py")]:
        assert "getLogger(__name__)" not in f.read_text(), f.name


@pytest.mark.parametrize("message,style,shown", [
    ("Pi-hole: login rejected. Check PIHOLE_PASSWORD", "problem", "  P1  Pi-hole: login rejected. Check PIHOLE_PASSWORD"),
    ("AdGuard 2: could not reach http://a", "problem", "  P2  AdGuard Home: could not reach http://a"),
    ("Technitium 2 query log: API returned 'x'", "problem", "  P2  Technitium query log: API returned 'x'"),
    ("Blocky: connection OK again", "ok", "  P1  Blocky: connection OK again"),
    ("Technitium: using the form parameter", "info", "  P1  Technitium: using the form parameter"),
    ("RETURN_URL: something", "problem", "RETURN_URL: something"),
])
def test_provider_messages_take_the_report_shape(message, style, shown):
    assert notice.shape(message, style) == shown


def _startup(env, caplog):
    for m in [k for k in sys.modules if k == "app" or k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"PIHOLE_URL": "http://192.0.2.1/api", **env}, clear=True):
        app = importlib.import_module("app")
    app.mp_set_mode.__globals__["_SESSION_FILE"] = Path("/nonexistent/2p")
    caplog.set_level(logging.DEBUG)
    with TestClient(app.app):
        pass
    return [r.getMessage() for r in caplog.records if r.name == "ph-intercept"]


def test_banner_shows_the_log_level(caplog):
    lines = _startup({"LOG_LEVEL": "debug"}, caplog)
    assert any(re.search(r"version  \S+   log level  debug", line) for line in lines)


def test_warning_level_skips_the_banner_and_report(caplog):
    lines = _startup({"LOG_LEVEL": "warning"}, caplog)
    assert not any("version" in line or "P-INTERCEPT" in line or "  P1  Pi-hole  " in line for line in lines)
