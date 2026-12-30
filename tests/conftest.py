"""Shared fixtures for ph-intercept test suite."""

import asyncio
import importlib
import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import httpx
from hypothesis import HealthCheck, settings as _hyp

# Hypothesis: a small fixed-seed run on every change, a large random one at release.
# PH_HYPOTHESIS=deep picks the large one; a failure prints the seed to reproduce it.
_hyp.register_profile("fast", max_examples=60, derandomize=True, deadline=None, database=None,
                      suppress_health_check=[HealthCheck.too_slow])
_hyp.register_profile("deep", max_examples=3000, deadline=None, database=None, print_blob=True,
                      suppress_health_check=[HealthCheck.too_slow])
_hyp.load_profile(os.environ.get("PH_HYPOTHESIS", "fast"))


# These iframe tests only work under firefox headless. Chromium and webkit
# headless produce a null origin via set_content() that prevents iframe loading.
# Deselected at collection time so they never appear as skips in the output.
_IFRAME_CHROMIUM_WEBKIT_SKIP = frozenset({
    "test_iframe_canvas_is_visible",
    "test_iframe_window_focus_clears_cache",
    "test_iframe_visibilitychange_clears_cache",
    "test_iframe_sprites_rebuild_after_cache_clear",
})


def pytest_collection_modifyitems(items):
    # Playwright (browser) tests create a session-level asyncio context that
    # corrupts pytest-asyncio's runner for subsequent async tests.  Running them
    # last avoids the cross-contamination entirely.
    browser = [i for i in items if "test_browser" in i.nodeid]
    rest = [i for i in items if "test_browser" not in i.nodeid]
    items[:] = rest + browser

    # Drop iframe tests for chromium/webkit — they can't load iframes via set_content.
    items[:] = [
        i for i in items
        if not (
            getattr(i, "originalname", i.name) in _IFRAME_CHROMIUM_WEBKIT_SKIP
            and any(b in i.nodeid for b in ("[chromium]", "[webkit]"))
        )
    ]


def reload_config(env_overrides: dict):
    """Reload core.config with the given env vars patched in."""
    with patch.dict(os.environ, env_overrides, clear=False):
        if "core.config" in sys.modules:
            del sys.modules["core.config"]
        import core.config as cfg
        return cfg


def reload_pihole():
    """Reload core.pihole (needed after env changes)."""
    mods = [k for k in sys.modules if k.startswith("core")]
    for m in mods:
        del sys.modules[m]
    import core.pihole as ph
    return ph


@pytest.fixture(autouse=True)
def reset_pihole_state():
    """Reset global pihole module state before each test."""
    yield
    # clear module state after each test
    mods = [k for k in sys.modules if k.startswith("core")]
    for m in mods:
        del sys.modules[m]


@pytest.fixture
def mock_http_client():
    """Return a mock httpx.AsyncClient."""
    client = AsyncMock(spec=httpx.AsyncClient)
    return client


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args, browser_name):
    # For test_browser_sound.py: a name that isn't localhost, to load the page over plain http as a home network does.
    if browser_name == "chromium":
        return {**browser_type_launch_args, "args": ["--host-resolver-rules=MAP ph.test 127.0.0.1"]}
    return browser_type_launch_args
