"""L0: every version the docs name comes from the test system, not from memory.

A mention like "Incus 6.3" or "Technitium 11 to 15" passes only if it is a version the
tests ran (tests/l3/versions.json, tests/upstream.json) or a lower bound declared, with its
reason, under _thresholds in tests/upstream.json. Each install guide's "Tested on" line and
the README's platform table must name exactly the tested version.
"""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = json.loads((ROOT / "tests" / "l3" / "versions.json").read_text())
UPSTREAM = json.loads((ROOT / "tests" / "upstream.json").read_text())
PINNED = {k: v for k, v in UPSTREAM["_pinned"].items() if not k.startswith("_")}
THRESHOLDS = {k: v for k, v in UPSTREAM["_thresholds"].items() if not k.startswith("_")}
DOCS = [ROOT / "README.md", ROOT / "adguard" / "README.md", ROOT / "technitium" / "README.md",
        *sorted((ROOT / "docs").rglob("*.md")), ROOT / "casaos" / "docker-compose.yml",
        ROOT / "kubernetes" / "ph-intercept.yaml"]

# How each product is written in the docs; the version follows the name.
NAMES = {
    "pihole": r"Pi-hole",
    "adguard": r"AdGuard Home",
    "technitium": r"Technitium(?: DNS)?(?: Server)?",
    "blocky": r"Blocky",
    "telltale": r"TelltaleDNS",
    "podman": r"Podman",
    "kubernetes": r"Kubernetes",
    "truenas": r"TrueNAS(?: SCALE)?",
    "proxmox": r"Proxmox(?: VE)?",
    "incus": r"Incus",
    "nixos": r"NixOS",
}
NUM = r"v?\d+(?:\.\d+)*"
MENTION = {k: re.compile(rf"\b{n} ({NUM})(?:\+|(?: to| and|, and) ({NUM}))?") for k, n in NAMES.items()}
# Pi-hole's API generation, not a release: v5 and v6 are the two the docs contrast.
GENERATIONS = {"pihole": {"5", "6"}}
GUIDES = {"podman": "podman", "kubernetes": "kubernetes", "truenas": "truenas",
          "proxmox": "proxmox", "incus": "incus", "nixos": "nixos"}


def parts(v: str) -> list[str]:
    return v.lstrip("v").split(".")


def ran(product: str) -> list[str]:
    if product in VERSIONS:
        return [VERSIONS[product]["oldest"], VERSIONS[product]["newest"]]
    if product in PINNED:
        return [PINNED[product]]
    return [UPSTREAM[product]]


def allowed(product: str, v: str) -> bool:
    """v names a tested version at any precision (13 for 13.0, 25.10 for 25.10.8), or a declared threshold."""
    p = parts(v)
    if any(parts(t)[:len(p)] == p for t in ran(product)):
        return True
    return v.lstrip("v") in THRESHOLDS.get(product, {}) or v.lstrip("v") in GENERATIONS.get(product, set())


def mentions():
    for path in DOCS:
        for n, line in enumerate(path.read_text().splitlines(), 1):
            for product, rx in MENTION.items():
                for m in rx.finditer(line):
                    for v in filter(None, m.groups()):
                        yield f"{path.relative_to(ROOT)}:{n}", product, v, m.group(0)


def test_every_version_mention_was_tested_or_is_a_declared_minimum():
    bad = [f"{where}: {text!r} ({product} {v} isn't tested; tested: {', '.join(ran(product))};"
           f" thresholds: {', '.join(THRESHOLDS.get(product, {})) or 'none'})"
           for where, product, v, text in mentions() if not allowed(product, v)]
    assert not bad, "versions in the docs that the tests never ran:\n" + "\n".join(bad)


def test_the_scan_finds_the_claims_it_guards():
    found = {(p, v) for _, p, v, _ in mentions()}
    for product in GUIDES:
        assert any(p == product for p, _ in found), f"no {product} version found; did the wording change?"
    for product in VERSIONS:
        if product != "pihole":
            assert any(p == product for p, _ in found), f"no {product} version found; did the wording change?"


def short(product: str) -> str:
    """The precision the docs use for a platform: major.minor (TrueNAS 25.10, not 25.10.8)."""
    return ".".join(parts(ran(product)[-1])[:2])


@pytest.mark.parametrize("product", GUIDES)
def test_guide_names_the_tested_version(product):
    text = (ROOT / "docs" / "install" / f"{GUIDES[product]}.md").read_text()
    m = re.search(rf"Tested on {NAMES[product]} ({NUM})", text)
    assert m, f"docs/install/{GUIDES[product]}.md has no 'Tested on' line"
    assert m.group(1) == short(product), f"{product}: guide says {m.group(1)}, tests ran {short(product)}"


@pytest.mark.parametrize("product", GUIDES)
def test_readme_table_names_only_the_tested_version(product):
    readme = (ROOT / "README.md").read_text()
    row = next(l for l in readme.splitlines() if l.startswith(f"| ") and f"docs/install/{GUIDES[product]}.md" in l)
    named = re.findall(rf"{NAMES[product]} ({NUM}(?: and {NUM})?)", row)
    assert named == [short(product)], f"README table: {row!r} should name {product} {short(product)} only"


def test_kubernetes_pin_matches_the_l4_k3s_install():
    k3s = re.search(r"^K3S=v(\d+\.\d+)\.", (ROOT / "tests" / "l4" / "provision.sh").read_text(), re.M).group(1)
    assert k3s == PINNED["kubernetes"], f"provision.sh installs k3s {k3s}, upstream.json says {PINNED['kubernetes']}"


def test_nixos_and_truenas_match_the_l5_images():
    flake = (ROOT / "tests" / "l5" / "nixos" / "flake.nix").read_text()
    assert f"nixos-{UPSTREAM['nixos']}" in flake
    truenas = (ROOT / "tests" / "l5" / "test_truenas.py").read_text()
    assert f"TrueNAS-SCALE-{UPSTREAM['truenas']}.iso" in truenas


def test_every_threshold_has_a_reason():
    for product, floors in THRESHOLDS.items():
        for v, why in floors.items():
            assert len(why) > 20, f"{product} {v}: say where this threshold comes from"
