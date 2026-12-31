"""Drift checks for the NixOS snippet in docs/install/nixos.md.

The snippet restates the image's port, healthcheck, and data path, the compose
hardening and limits, the setting names the code reads, and the release version.
These fail when one side moves without the other.
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "Dockerfile").read_text()


@pytest.fixture(scope="module")
def nix():
    blocks = [b for b in re.findall(r"^ *```nix\n(.*?)^ *```$", (ROOT / "docs/install/nixos.md").read_text(), re.S | re.M)
              if "oci-containers" in b]   # the main block; the Blocky line is its own small block
    assert len(blocks) == 1
    return blocks[0]


def strings(nix, key):
    m = re.search(rf"^\s*{key} = \[(.*?)\];", nix, re.S | re.M)
    return re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1))


def scalar(nix, key):
    return re.search(rf'^\s*(?:[\w.]+\.)?{key} = "([^"]*)";', nix, re.M).group(1)


def released_version():
    m = re.search(r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}$", (ROOT / "CHANGELOG.md").read_text(), re.M)
    return m.group(1)


def compose():
    return yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["ph-intercept"]


def test_image_is_the_latest_release(nix):
    assert scalar(nix, "image") == f"ghcr.io/m00grin/ph-intercept:{released_version()}"


def test_port_matches_dockerfile(nix):
    expose = re.search(r"^EXPOSE (\d+)$", DOCKERFILE, re.M).group(1)
    assert strings(nix, "ports") == [f"{expose}:{expose}"]


def test_hardening_and_limits_match_compose(nix):
    opts = strings(nix, "extraOptions")
    c = compose()
    limits = c["deploy"]["resources"]["limits"]
    assert c["read_only"] is True and "--read-only" in opts
    assert c["cap_drop"] == ["ALL"] and "--cap-drop=all" in opts
    assert c["security_opt"] == ["no-new-privileges:true"] and "--security-opt=no-new-privileges" in opts
    assert f"--memory={limits['memory']}" in opts
    assert f"--cpus={limits['cpus']}" in opts
    assert f"--pids-limit={limits['pids']}" in opts
    assert "--privileged" not in opts and not any(o.startswith("--cap-add") for o in opts)


def test_healthcheck_matches_dockerfile(nix):
    opts = dict(o[2:].split("=", 1) for o in strings(nix, "extraOptions") if o.startswith("--health-"))
    line = re.search(r"HEALTHCHECK (.*?)\\\n\s*CMD (\[[^\n]*\])", DOCKERFILE, re.S)
    want = dict(re.findall(r"--([a-z-]+)=(\S+)", line.group(1)))
    assert opts.pop("health-cmd") == " ".join(json.loads(line.group(2)))
    assert opts == {f"health-{k}": v for k, v in want.items()}
    assert scalar(nix, "sdnotify") == "healthy"


def test_volumes_and_secret_file(nix):
    session = re.search(r'_SESSION_FILE = Path\("([^"]+)"\)', (ROOT / "core" / "multiplayer.py").read_text()).group(1)
    data, secret = strings(nix, "volumes")
    assert data == f"ph-intercept-data:{Path(session).parent}"
    _, target, mode = secret.split(":")
    assert mode == "ro" and target == scalar(nix, "BLOCKER_PASSWORD_FILE")


def test_env_names_are_real_settings(nix):
    spec = importlib.util.spec_from_file_location("unraid_check", ROOT / ".github" / "scripts" / "unraid_template_check.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    known = set(m.code_env())
    env = re.search(r"environment = \{(.*?)\};", nix, re.S).group(1)
    names = re.findall(r"^\s*([A-Z0-9_]+) =", env, re.M)
    assert names == ["BLOCKER_URL", "BLOCKER_PASSWORD_FILE"]
    assert scalar(nix, "BLOCKER_URL") == "http://CHANGE.ME"
    for name in names:
        assert name.removesuffix("_FILE") in known, name
