"""Tests for .github/scripts/unraid_template_check.py.

Uses the local clone of m00grin/unraid-templates as the known-good template,
then breaks it in each way the check is meant to catch.
"""

import copy
import importlib.util
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "unraid_template_check.py"
TEMPLATE = Path.home() / "unraid-templates" / "templates" / "ph-intercept.xml"

pytestmark = pytest.mark.skipif(not TEMPLATE.exists(), reason="no local unraid-templates clone")


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("unraid_template_check", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture(scope="module")
def env(mod):
    return mod.code_env()


@pytest.fixture
def tpl():
    return ET.parse(TEMPLATE).getroot()


def _var(root, name):
    return next(c for c in root.findall("Config") if c.get("Target") == name)


def test_published_template_matches(mod, tpl, env):
    assert mod.check(tpl, env) == []


def test_code_env_finds_every_provider(env):
    for name in ("PROVIDER", "PIHOLE_URL", "ADGUARD_URL", "TECHNITIUM_URL", "BG_MODE", "TECHNITIUM2_TOKEN"):
        assert name in env


def test_new_code_var_is_caught(mod, tpl, env):
    env = {**env, "NEW_SETTING": "x"}
    assert any("NEW_SETTING: read by the code but missing" in e for e in mod.check(tpl, env))


def test_removed_code_var_is_caught(mod, tpl, env):
    env = {k: v for k, v in env.items() if k != "RETURN_URL"}
    assert any("RETURN_URL: in the template but the code no longer reads it" in e for e in mod.check(tpl, env))


def test_changed_default_is_caught(mod, tpl, env):
    env = {**env, "BG_MODE": "nebula"}
    assert any("BG_MODE: template value 'starfield' differs" in e for e in mod.check(tpl, env))


def test_user_supplied_urls_may_be_blank(mod, tpl, env):
    assert not any("PIHOLE_URL" in e for e in mod.check(tpl, env))


def test_value_outside_dropdown_is_caught(mod, tpl, env):
    _var(tpl, "SKY_PRESET").text = "andromeda"
    assert any("SKY_PRESET: value 'andromeda' is not one of" in e for e in mod.check(tpl, env))


def test_omitted_var_in_template_is_caught(mod, tpl, env):
    extra = copy.deepcopy(_var(tpl, "BLOCKER2_TOKEN"))
    extra.set("Target", "TECHNITIUM2_QUERY_LOG_APP")
    tpl.append(extra)
    assert any("TECHNITIUM2_QUERY_LOG_APP: must stay out" in e for e in mod.check(tpl, env))


def test_wrong_port_is_caught(mod, tpl, env):
    next(c for c in tpl.findall("Config") if c.get("Type") == "Port").set("Target", "8080")
    errs = mod.check(tpl, env)
    assert any(e.startswith("Port:") for e in errs)


def test_wrong_image_is_caught(mod, tpl, env):
    tpl.find("Repository").text = "ghcr.io/m00grin/ph-intercept:develop"
    assert any(e.startswith("Repository:") for e in mod.check(tpl, env))


def test_provider_dropdown_must_match_code(mod, tpl, env):
    # A type dropdown that leaves out an ad-blocker is caught, for the new name and the older PROVIDER alike.
    _var(tpl, "BLOCKER_TYPE").set("Default", "pihole|adguard")
    assert any(e.startswith("BLOCKER_TYPE: dropdown") for e in mod.check(tpl, env))
    legacy = copy.deepcopy(_var(tpl, "BLOCKER_TYPE"))
    legacy.set("Target", "PROVIDER")
    tpl.append(legacy)
    assert any(e.startswith("PROVIDER: dropdown") for e in mod.check(tpl, env))


def test_main_exits_nonzero_on_drift(mod, tmp_path, monkeypatch, capsys):
    root = ET.parse(TEMPLATE).getroot()
    root.remove(_var(root, "RETURN_URL"))
    bad = tmp_path / "t.xml"
    ET.ElementTree(root).write(bad)
    monkeypatch.setattr("sys.argv", ["x", str(bad)])
    with pytest.raises(SystemExit) as e:
        mod.main()
    assert e.value.code == 1
    assert "RETURN_URL: read by the code but missing" in capsys.readouterr().out


def test_unmasked_secret_is_caught(mod, tpl, env):
    _var(tpl, "BLOCKER_PASSWORD").set("Mask", "false")
    assert any("BLOCKER_PASSWORD: secrets must be masked" in e for e in mod.check(tpl, env))


def test_every_secret_is_masked_today(tpl, mod):
    for c in tpl.findall("Config"):
        if mod.SECRET.search(c.get("Target") or ""):
            assert c.get("Mask") == "true", c.get("Target")


def test_missing_description_is_caught(mod, tpl, env):
    _var(tpl, "BG_MODE").set("Description", "")
    assert any("BG_MODE: needs a description" in e for e in mod.check(tpl, env))


def test_duplicate_target_is_caught(mod, tpl, env):
    tpl.append(copy.deepcopy(_var(tpl, "RETURN_URL")))
    assert any("RETURN_URL: listed more than once" in e for e in mod.check(tpl, env))


def test_wrong_template_url_is_caught(mod, tpl, env):
    tpl.find("TemplateURL").text = "https://example.com/t.xml"
    assert any(e.startswith("TemplateURL:") for e in mod.check(tpl, env))


def test_empty_overview_is_caught(mod, tpl, env):
    tpl.find("Overview").text = ""
    assert any(e.startswith("Overview:") for e in mod.check(tpl, env))


def test_unparseable_code_fails_loudly(mod, tpl, env, tmp_path, monkeypatch):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "config.py").write_text("PROVIDER = 'pihole'\n")
    (tmp_path / "core" / "settings.py").write_text("PROVIDERS = 'pihole'\n")
    (tmp_path / "Dockerfile").write_text("EXPOSE 4653\n")
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    with pytest.raises(SystemExit, match="PROVIDERS list"):
        mod.check(tpl, env)


def test_fetch_failure_exits_2(mod, monkeypatch, capsys):
    def boom():
        raise mod.FetchError("offline")
    monkeypatch.setattr(mod, "main_sha", boom)
    monkeypatch.setattr("sys.argv", ["x"])
    with pytest.raises(SystemExit) as e:
        mod.main()
    assert e.value.code == 2 and "offline" in capsys.readouterr().out


def test_published_icon_and_profile_checks(mod, tpl, monkeypatch):
    profile = b"<CommunityApplications><Profile></Profile><Icon>https://x/i.png</Icon></CommunityApplications>"

    def fake_fetch(url):
        if url.endswith("ca_profile.xml"):
            return profile, "text/plain"
        if url == "https://x/i.png":
            raise mod.FetchError("404")
        return b"<html/>", "text/html"
    monkeypatch.setattr(mod, "fetch", fake_fetch)
    errs = mod.check_published(tpl, "0" * 40)
    assert "ca_profile.xml: Profile is empty" in errs
    assert any(e.startswith("ca_profile.xml: Icon does not load") for e in errs)
    assert any(e.startswith("template: Icon is text/html") for e in errs)
