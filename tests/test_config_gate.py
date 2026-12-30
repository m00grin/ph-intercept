"""Regression gate: every existing configuration must resolve exactly as it does in the last release.

Builds env cases from the shipped composes (as written, and with every optional
line uncommented), the CasaOS compose, Unraid-style "every var present, most
empty", and edge cases. Each case is resolved by develop's code (git archive into
a temp dir) and by this checkout, in subprocesses, and compared field by field:
every config value, everything app.py wires up, and the route table. Values that
are new on this branch (absent on develop) are ignored, nothing else is."""
import json
import re
import subprocess
import sys
import tarfile
import io
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DUMP = Path(__file__).with_name("config_gate_dump.py")
BASE_REF = "v1.5.8"   # the last release: existing configs must resolve exactly as it did
UNRAID = Path.home() / "unraid-templates" / "templates" / "ph-intercept.xml"


def _env_from_compose(path: Path, uncomment: bool) -> dict:
    text = path.read_text()
    if uncomment:
        # Only lines naming a setting (PIHOLE_URL, PROVIDER, ...), never a comment like "# REQUIRED: ...".
        text = re.sub(r"^(\s+)# ((?:[A-Z][A-Z0-9]*_[A-Z0-9_]+|PROVIDER): .*)$", r"\1\2", text, flags=re.M)
    data = yaml.safe_load(text)
    svc = next(iter(data["services"].values()))
    env = svc.get("environment") or {}
    if isinstance(env, list):
        env = dict(e.split("=", 1) for e in env)
    out = {}
    for k, v in env.items():
        v = "" if v is None else str(v)
        out[k] = re.sub(r"\$\{[A-Z0-9_]+(:-[^}]*)?\}", "s3cret", v)
    return out


def _cases(base: Path) -> dict:
    """Existing configurations: built from the composes as shipped on the base ref."""
    cases = {"empty-env": {}}
    for rel in ["compose.yaml", "adguard/compose.yaml", "technitium/compose.yaml", "docs/setup/blocky-compose.yaml", "casaos/docker-compose.yml"]:
        p = base / rel
        if p.exists():
            cases[f"{rel}:as-shipped"] = _env_from_compose(p, False)
            cases[f"{rel}:all-optional"] = _env_from_compose(p, True)
    real = {
        "pihole": {"PIHOLE_URL": "http://10.0.0.2/api", "PIHOLE_PASSWORD": "p",
                   "PIHOLE2_URL": "https://10.0.0.3:8443/api/", "PIHOLE2_PASSWORD": "q", "PIHOLE2_VERIFY_SSL": "false"},
        "adguard": {"PROVIDER": "adguard", "ADGUARD_URL": "http://10.0.0.2:3000/control", "ADGUARD_USERNAME": "u",
                    "ADGUARD_PASSWORD": "p", "ADGUARD2_URL": "http://10.0.0.3:3000/control", "ADGUARD2_USERNAME": "u",
                    "ADGUARD2_PASSWORD": "q", "ADGUARD_IGNORE_DOMAINS": r".*\.lan$,[bad", "ADGUARD_VERIFY_SSL": "NO"},
        "technitium": {"PROVIDER": "Technitium", "TECHNITIUM_URL": "http://10.0.0.2:5380/", "TECHNITIUM_TOKEN": "t",
                       "TECHNITIUM2_URL": "http://10.0.0.3:5380", "TECHNITIUM2_USER": "admin", "TECHNITIUM2_PASSWORD": "q",
                       "TECHNITIUM2_QUERY_LOG_APP": "X", "TECHNITIUM_IGNORE_CLIENTS": "^10\\."},
    }
    for prov, env in real.items():
        cases[f"real-2p:{prov}"] = env
        cases[f"real-1p:{prov}"] = {k: v for k, v in env.items() if "2_" not in k}
        cases[f"read-only-hidden:{prov}"] = {**env, "READ_ONLY": "true", "HIDE_CLIENT": "1", "HIDE_DOMAIN": "yes"}
    cases["placeholder-2p"] = {"PIHOLE_URL": "http://CHANGE.ME:PORT/api", "PIHOLE2_URL": "http://CHANGE.ME:8053/api"}
    cases["bad-scheme-2p"] = {"PROVIDER": "adguard", "ADGUARD2_URL": "10.0.0.3:3000/control"}
    cases["unknown-provider"] = {"PROVIDER": "unbound", "PIHOLE_URL": "http://10.0.0.2/api"}
    cases["bg-and-return"] = {"BG_IMAGE": "/bg/x.jpg", "BG_MODE": "outrun", "SKY_PRESET": "orion", "RETURN_URL": "//home"}
    if UNRAID.exists():
        targets = re.findall(r'Target="([A-Z][A-Z0-9_]*)"', UNRAID.read_text())
        for prov in ["pihole", "adguard", "technitium"]:
            env = {t: "" for t in targets}
            env.update(real[prov])
            env["PROVIDER"] = prov
            cases[f"unraid-all-vars:{prov}"] = env
    return cases


def _resolve(repo: Path, cases_file: Path) -> dict:
    out = subprocess.run([sys.executable, "-P", str(DUMP), str(repo), str(cases_file)],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-3000:]
    return json.loads(out.stdout)


@pytest.fixture(scope="module")
def resolved(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("gate")
    base = tmp / "base"
    base.mkdir()
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", BASE_REF], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(base, filter="data")
    cases_file = tmp / "cases.json"
    cases = _cases(base)
    cases_file.write_text(json.dumps(cases))
    return cases, _resolve(base, cases_file), _resolve(ROOT, cases_file)


def test_gate_has_cases(resolved):
    cases, _, _ = resolved
    assert len(cases) >= 20


# Deliberate changes from the base ref: (key, before, after) -> why. Anything else that moves fails.
INTENDED = {
    ("PROVIDER", "unbound", "pihole"): "an unknown PROVIDER always ran as Pi-hole; the value now says so too",
    ("BG_MODE", "", "starfield"): "a blank BG_MODE drew no background at all; it now means the default",
    ("SKY_PRESET", "", "summer_triangle"): "a blank SKY_PRESET now reads as the default, as the page already drew it",
}


# Routes added on purpose since the base ref; any other route change fails.
NEW_ROUTES = {"/api/pihole/scan", "/api/pihole2/scan",
              # 2.0 hangar: the server copy of player-drawn ships
              "/api/ships", "/api/ships/versions", "/api/ships/save", "/api/ships/check", "/api/ships/delete",
              "/api/ships/restore", "/api/ships/revert", "/api/ships/order",
              # 2.0 ADMIN_KEY (#68): 404 for unlock and a no-op for lock when no key is set
              "/api/admin/unlock", "/api/admin/lock"}


def _intended(key, before, after) -> bool:
    try:
        return (key, before, after) in INTENDED
    except TypeError:   # list values aren't hashable, and none of them are intended changes
        return False


def test_every_existing_config_resolves_unchanged(resolved):
    cases, before, after = resolved
    diffs = []
    for name in cases:
        b, a = before[name], after[name]
        for section in ("config", "app"):
            for key, val in b[section].items():
                if key not in a[section]:
                    diffs.append(f"{name}: {section}.{key} disappeared")
                elif a[section][key] != val and not _intended(key, val, a[section][key]):
                    diffs.append(f"{name}: {section}.{key} {val!r} -> {a[section][key]!r}")
        if b["routes"] != [r for r in a["routes"] if r.split(":", 1)[0] not in NEW_ROUTES]:
            diffs.append(f"{name}: routes changed")
    assert diffs == []
