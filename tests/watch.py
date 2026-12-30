#!/usr/bin/env python3
"""Upstream version watcher: is there a newer ad-blocker or platform than the tests last ran on?

Only reads release lists and tags (GitHub API through `gh`) and Proxmox's public ISO index.
It never pulls an image, an ISO, or a package, so Docker Hub's pull limit doesn't apply.

    tests/watch.py                 report (exit 0 even when something is newer)
    tests/watch.py --bump NAME     record that NAME should be tested at the newest version:
                                   ad-blockers: tests/l3/versions.json "newest" is set to it;
                                   platforms: tests/upstream.json is set to it (after the golden
                                   image is rebuilt, see the printed hint).
                                   Either way the target is queued in tests/runs/pending.json, and
                                   `run.py --changed` runs it and clears it once it passes.
"""
import argparse
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERSIONS = HERE / "l3" / "versions.json"
UPSTREAM = HERE / "upstream.json"
PENDING = HERE / "runs" / "pending.json"
LAB = Path.home() / ".cache" / "ph-intercept-lab"

# name: (GitHub repo, how its tag maps to the Docker tag in versions.json)
BLOCKERS = {
    "pihole": ("pi-hole/docker-pi-hole", lambda t: t),
    "adguard": ("AdguardTeam/AdGuardHome", lambda t: t),
    "technitium": ("TechnitiumSoftware/DnsServer", lambda t: t.removeprefix("v")),
    "blocky": ("0xERR0R/blocky", lambda t: t),
    "telltale": ("paimonsoror/telltaledns", lambda t: t.removeprefix("v")),
}
REBUILD = {
    "incus": f"rm {LAB}/l5-incus-golden.hash  (the next L5 run rebuilds it from the Incus apt repo)",
    "proxmox": f"rm {LAB}/l5-proxmox-golden.hash  (the next L5 run rebuilds it from the Proxmox apt repo)",
    "nixos": "point tests/l5/nixos/flake.nix at nixos-<new> and run `nix flake update` there (the image rebuilds itself)",
    "truenas": "download the new ISO (ask first: 2+ GB), update ISO and ISO_SHA256 in tests/l5/test_truenas.py",
}


def key(v: str):
    """Numeric parts, padded, so 7.6 and 7.6.0 compare equal."""
    parts = [int(x) for x in re.findall(r"\d+", v)]
    return tuple(parts + [0] * (4 - len(parts)))


def gh(path: str) -> str:
    r = subprocess.run(["gh", "api", path, "--jq", ".tag_name"], capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[:200])
    return r.stdout.strip()


def page(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "version-check"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read(2_000_000).decode("utf-8", "replace")


def latest() -> dict[str, str]:
    out = {}
    for name, (repo, to_tag) in BLOCKERS.items():
        out[name] = to_tag(gh(f"repos/{repo}/releases/latest"))
    out["incus"] = gh("repos/lxc/incus/releases/latest").removeprefix("v")
    isos = re.findall(r"proxmox-ve_(\d+\.\d+)-\d+\.iso", page("https://enterprise.proxmox.com/iso/"))
    out["proxmox"] = max(isos, key=key)
    # NixOS releases are YY.05 and YY.11; a release exists once its nixos-YY.MM branch does.
    tested = json.loads(UPSTREAM.read_text())["nixos"]
    y, m = (int(x) for x in tested.split("."))
    newest = tested
    for _ in range(4):
        y, m = (y, 11) if m == 5 else (y + 1, 5)
        cand = f"{y:02d}.{m:02d}"
        r = subprocess.run(["gh", "api", f"repos/NixOS/nixpkgs/branches/nixos-{cand}", "--jq", ".name"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode:
            break
        newest = cand
    out["nixos"] = newest
    # TrueNAS tags its releases TS-<version> in truenas/middleware; BETA and RC tags carry a suffix.
    r = subprocess.run(["gh", "api", "--paginate", "repos/truenas/middleware/tags?per_page=100", "--jq", ".[].name"],
                       capture_output=True, text=True, timeout=120)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[:200])
    stable = [t[3:] for t in r.stdout.split() if re.fullmatch(r"TS-\d+\.\d+(\.\d+)*", t)]
    out["truenas"] = max(stable, key=key)
    return out


def tested() -> dict[str, str]:
    v = json.loads(VERSIONS.read_text())
    out = {name: v[name]["newest"] for name in BLOCKERS}
    out.update({k: val for k, val in json.loads(UPSTREAM.read_text()).items() if not k.startswith("_")})
    return out


def queue(name: str, note: str) -> None:
    import yaml
    targets = yaml.safe_load((HERE / "select.yaml").read_text())["upstream"][name]
    PENDING.parent.mkdir(exist_ok=True)
    pending = json.loads(PENDING.read_text()) if PENDING.exists() else {}
    for t in targets:
        pending[t] = note
    PENDING.write_text(json.dumps(pending, indent=2) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bump", metavar="NAME", help="test NAME at its newest version (see above)")
    ap.add_argument("--json", action="store_true", help="print the report as JSON (run.py uses it)")
    args = ap.parse_args()
    have, new = tested(), latest()
    rows = [(n, have[n], new[n], key(new[n]) > key(have[n])) for n in have]
    if args.bump:
        n = args.bump
        if n not in have:
            print(f"unknown name {n!r}; one of {', '.join(have)}")
            return 2
        if not key(new[n]) > key(have[n]):
            print(f"{n}: {have[n]} is already the newest")
            return 0
        if n in BLOCKERS:
            v = json.loads(VERSIONS.read_text())
            v[n]["newest"] = new[n]
            VERSIONS.write_text("{\n" + ",\n".join(
                f'  "{k}": {{"oldest": "{x["oldest"]}", "newest": "{x["newest"]}"}}' for k, x in v.items()) + "\n}\n")
            print(f"{n}: newest {have[n]} -> {new[n]} in tests/l3/versions.json (the image is pulled on the next L3 run)")
        else:
            u = json.loads(UPSTREAM.read_text())
            u[n] = new[n]
            UPSTREAM.write_text(json.dumps(u, indent=2) + "\n")
            print(f"{n}: {have[n]} -> {new[n]} in tests/upstream.json. Before the next run: {REBUILD[n]}")
        queue(n, f"{n} {have[n]} -> {new[n]}")
        return 0
    if args.json:
        print(json.dumps([{"name": n, "tested": a, "upstream": b, "newer": up} for n, a, b, up in rows]))
        return 0
    for n, a, b, up in rows:
        print(f"  {n:<11} tested {a:<10} upstream {b:<10} {'NEWER' if up else 'ok'}")
    newer = [n for n, *_, up in rows if up]
    if newer:
        print(f"\nNewer upstream: {', '.join(newer)}. To test one: tests/watch.py --bump <name>, then tests/run.py --changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
