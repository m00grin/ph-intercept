"""Validate that security-critical config in Dockerfile and compose.yaml hasn't regressed."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
DOCKERFILE = ROOT / "Dockerfile"
COMPOSE = ROOT / "compose.yaml"


# ── Dockerfile ────────────────────────────────────────────────────────────────

def _dockerfile_lines():
    return DOCKERFILE.read_text().splitlines()


def test_dockerfile_has_user_directive():
    lines = [l.strip() for l in _dockerfile_lines()]
    user_lines = [l for l in lines if l.upper().startswith("USER ")]
    assert user_lines, "Dockerfile must have a USER directive"


def test_dockerfile_user_is_not_root():
    lines = [l.strip() for l in _dockerfile_lines()]
    for line in lines:
        if line.upper().startswith("USER "):
            user = line.split(None, 1)[1].strip().lower()
            assert user not in ("root", "0"), f"Dockerfile USER must not be root, got: {user}"


def test_dockerfile_chown_before_user():
    lines = [l.strip() for l in _dockerfile_lines()]
    chown_idx = next((i for i, l in enumerate(lines) if "chown" in l.lower()), None)
    user_idx  = next((i for i, l in enumerate(lines) if l.upper().startswith("USER ")), None)
    assert chown_idx is not None, "Dockerfile must have a chown step"
    assert user_idx  is not None, "Dockerfile must have a USER directive"
    assert chown_idx < user_idx, "chown must appear before USER switch"


def test_dockerfile_no_run_as_root_after_user():
    lines = [l.strip() for l in _dockerfile_lines()]
    user_idx = next((i for i, l in enumerate(lines) if l.upper().startswith("USER ")), None)
    assert user_idx is not None
    for line in lines[user_idx + 1:]:
        assert not line.upper().startswith("USER ROOT"), "Must not switch back to root after USER app"


def test_dockerfile_adduser_no_home_dir():
    text = DOCKERFILE.read_text()
    assert "-H" in text, "adduser must use -H to suppress home directory creation"


def test_dockerfile_adduser_nologin_shell():
    text = DOCKERFILE.read_text()
    assert "/sbin/nologin" in text, "adduser must set shell to /sbin/nologin"


def test_dockerfile_env_pythondontwritebytecode():
    text = DOCKERFILE.read_text()
    assert "PYTHONDONTWRITEBYTECODE=1" in text, "ENV must set PYTHONDONTWRITEBYTECODE=1"


def test_dockerfile_env_pythonunbuffered():
    text = DOCKERFILE.read_text()
    assert "PYTHONUNBUFFERED=1" in text, "ENV must set PYTHONUNBUFFERED=1"


def test_dockerfile_pip_uninstall_present():
    text = DOCKERFILE.read_text()
    assert "pip uninstall" in text, "Dockerfile must run pip uninstall to trim attack surface"


# ── compose.yaml ──────────────────────────────────────────────────────────────
# Every provider ships its own top-level compose.yaml (root = Pi-hole, plus
# adguard/ and technitium/). They must stay in sync on container hardening.

PROVIDER_COMPOSE_FILES = [
    COMPOSE,
    ROOT / "adguard" / "compose.yaml",
    ROOT / "technitium" / "compose.yaml",
    ROOT / "docs" / "setup" / "blocky-compose.yaml",
    ROOT / "docs" / "setup" / "telltale-compose.yaml",
]


def _compose(path: Path = COMPOSE):
    return yaml.safe_load(path.read_text())


@pytest.mark.parametrize("path", PROVIDER_COMPOSE_FILES, ids=["pihole", "adguard", "technitium", "blocky", "telltale"])
def test_compose_cap_drop_all_present(path):
    service = _compose(path)["services"]["ph-intercept"]
    cap_drop = service.get("cap_drop", [])
    assert cap_drop, f"{path} must have cap_drop set"
    assert "ALL" in [str(c).upper() for c in cap_drop], f"{path} cap_drop must include ALL"


@pytest.mark.parametrize("path", PROVIDER_COMPOSE_FILES, ids=["pihole", "adguard", "technitium", "blocky", "telltale"])
def test_compose_no_new_privileges_present(path):
    service = _compose(path)["services"]["ph-intercept"]
    security_opt = [str(s).lower() for s in service.get("security_opt", [])]
    assert any("no-new-privileges:true" in s for s in security_opt), (
        f"{path} must set security_opt: no-new-privileges:true"
    )


@pytest.mark.parametrize("path", PROVIDER_COMPOSE_FILES, ids=["pihole", "adguard", "technitium", "blocky", "telltale"])
def test_compose_read_only_root_fs(path):
    service = _compose(path)["services"]["ph-intercept"]
    assert service.get("read_only") is True, f"{path} must set read_only: true"


@pytest.mark.parametrize("path", PROVIDER_COMPOSE_FILES, ids=["pihole", "adguard", "technitium", "blocky", "telltale"])
def test_compose_writable_mounts_cover_all_app_writes(path):
    """The app's only disk writes are core/multiplayer.py's session file (/app/data)
    and the optional custom bg image (/app/static/bg). Both must stay mounted so
    read_only: true doesn't break them."""
    service = _compose(path)["services"]["ph-intercept"]
    volumes = [str(v) for v in service.get("volumes", [])]
    targets = [v.split(":")[1] for v in volumes if ":" in v]
    assert "/app/data" in targets, f"{path} must mount /app/data (session persistence)"
    assert "/app/static/bg" in targets, f"{path} must mount /app/static/bg (custom bg image)"


@pytest.mark.parametrize("path", PROVIDER_COMPOSE_FILES, ids=["pihole", "adguard", "technitium", "blocky", "telltale"])
def test_compose_memory_limit_set(path):
    service = _compose(path)["services"]["ph-intercept"]
    mem = service.get("deploy", {}).get("resources", {}).get("limits", {}).get("memory")
    assert mem is not None, f"{path} should have a memory limit set"


@pytest.mark.parametrize("path", PROVIDER_COMPOSE_FILES, ids=["pihole", "adguard", "technitium", "blocky", "telltale"])
def test_compose_restart_policy_set(path):
    service = _compose(path)["services"]["ph-intercept"]
    assert service.get("restart"), f"{path} should have a restart policy"
