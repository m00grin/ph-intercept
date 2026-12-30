"""The startup banner: the real ship, the right version, the right width, plain
in a log and identical art in color, and printed once at startup."""
import importlib
import json
import logging
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from core import banner
from core.version import VERSION

ROOT = Path(__file__).resolve().parents[1]
ANSI = re.compile(r"\033\[[0-9;]*m")
COMPOSE_PREFIX = len("ph-intercept-1  | ")


def test_the_ship_is_the_games_ship():
    js = (ROOT / "static/js/splash.js").read_text()
    bmp = json.loads("[" + re.search(r"const BMP = \[(.*?)\];", js, re.S).group(1).replace("'", '"').rstrip().rstrip(",") + "]")
    assert banner.SHIP == bmp


def test_version_matches_the_changelog():
    log = (ROOT / "CHANGELOG.md").read_text()
    released = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", log, re.M)
    as_tuple = lambda v: tuple(int(x) for x in v.split("."))
    if re.search(r"^## \[Unreleased\]", log, re.M):
        assert as_tuple(VERSION) > as_tuple(released[0]), f"{VERSION} must be past the last release, {released[0]}"
    else:
        assert VERSION == released[0], "bump core/version.py to the release in CHANGELOG.md"


def test_plain_has_no_escape_codes_and_fits_80_columns_under_compose():
    plain = banner.lines(color=False)
    assert not any("\033" in line for line in plain)
    assert max(len(line) for line in plain) + COMPOSE_PREFIX <= 80
    assert f"version  {VERSION}" in "\n".join(plain)


def test_color_is_the_same_art():
    # A two-color cell is an upper half block on a colored background: on screen, a full block.
    plain, color = banner.lines(color=False), banner.lines(color=True)
    seen = [ANSI.sub("", re.sub(r"\033\[48;2;[0-9;]+m▀", "█", line)) for line in color]
    assert seen == plain
    assert any("\033[38;2;" in line for line in color)


def test_side_lines():
    assert banner.side(1, "AdGuard Home", "http://h:3000", "detected") == "  P1  AdGuard Home  http://h:3000   ● detected"
    assert banner.side(2, "Pi-hole", "http://p/api") == "  P2  Pi-hole       http://p/api"
    assert banner.side(2, "not configured") == "  P2  not configured"
    assert banner.detail("BLOCKER_* settings, password set") == "      BLOCKER_* settings, password set"
    assert ANSI.sub("", banner.side(1, "Blocky", "http://b:4000", "detected", color=True)) == banner.side(
        1, "Blocky", "http://b:4000", "detected")


def test_printed_once_at_startup_before_anything_else(caplog):
    for m in [k for k in sys.modules if k == "app" or k.startswith("core")]:
        del sys.modules[m]
    with patch.dict(os.environ, {"PIHOLE_URL": "http://192.0.2.1/api", "PIHOLE_PASSWORD": "x"}, clear=True):
        app = importlib.import_module("app")
    app.mp_set_mode.__globals__["_SESSION_FILE"] = Path("/nonexistent/2p")
    caplog.set_level(logging.INFO, logger="ph-intercept")
    with TestClient(app.app):
        pass
    messages = [r.getMessage() for r in caplog.records if r.name == "ph-intercept"]
    assert messages[: len(banner.lines(False))] == banner.lines(False)
    assert sum(1 for m in messages if "version  " in m) == 1
    assert "  P1  Pi-hole       http://192.0.2.1/api" in messages
    assert "      PIHOLE_* settings, password set" in messages
    assert "  P2  not configured" in messages


def test_dockerfile_keeps_the_web_servers_own_lines_quiet():
    cmd = (ROOT / "Dockerfile").read_text().splitlines()[-1]
    assert '"--log-level", "warning"' in cmd


def test_problem_lines():
    assert banner.problem(1, "not started: x") == "  P1  not started: x"
    assert ANSI.sub("", banner.problem(2, "waiting", color=True)) == "  P2  waiting"
