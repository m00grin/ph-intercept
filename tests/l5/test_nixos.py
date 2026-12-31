"""L5 NixOS: the README's virtualisation.oci-containers block, built into a NixOS 26.11 VM image as
written, against Pi-hole on a "LAN" address. Only the image (the test build) and BLOCKER_URL are
swapped; the password file is created where the README says, owned by UID 1000 with mode 0400.
The image is built with Nix inside the nixos/nix container and rebuilt when the README block or the
VM config changes. Off unless PH_L5=1."""
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).parent
sys.path.insert(0, str(ROOT / "tests" / "l4"))
sys.path.insert(0, str(HERE))
import newer  # noqa: E402
import vm as vmlib  # noqa: E402
from test_incus import IMAGE, NEW, PASSWORD, PRELOAD, REGISTRY  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("PH_L5") != "1", reason="L5 needs PH_L5=1 (boots a VM)")

TEST_IMAGE = f"docker.io/library/{IMAGE}"
SECRET = "/run/secrets/ph-intercept-password"
UNIT = "podman-ph-intercept"


def readme_nix() -> str:
    readme = (ROOT / "docs/install/nixos.md").read_text()
    blocks = [b for b in re.findall(r"^ *```nix\n(.*?)^ *```$", readme, re.S | re.M) if "oci-containers" in b]
    assert len(blocks) == 1, "expected one nix block with oci-containers in the README"
    block = "\n".join(l[2:] if l.startswith("  ") else l for l in blocks[0].splitlines())
    image = re.search(r'^\s*image = "([^"]+)";', block, re.M)
    assert image and image.group(1).startswith("ghcr.io/m00grin/ph-intercept:"), "README nix block image changed"
    assert 'BLOCKER_URL = "http://CHANGE.ME";' in block, "README nix block no longer has BLOCKER_URL"
    assert f'"{SECRET}:' in block, "README nix block no longer mounts the password file"
    block = block.replace(image.group(0), image.group(0).replace(image.group(1), TEST_IMAGE))
    return block.replace('BLOCKER_URL = "http://CHANGE.ME";', f'BLOCKER_URL = "http://{REGISTRY}:8081";')


def blocky_nix() -> str:
    """The guide's Blocky change, as a specialisation that replaces the whole container: no password line or
    volume, and the guide's log-folder line added to volumes."""
    readme = (ROOT / "docs/install/nixos.md").read_text()
    m = re.search(r"\*\*Blocky\*\*.*?Leave out the `BLOCKER_PASSWORD_FILE` line and the password volume.*?```nix\n([^\n]+)\n```", readme, re.S)
    assert m, "the NixOS guide's Blocky step changed"
    lines = []
    for line in readme_nix().splitlines():
        if "BLOCKER_PASSWORD_FILE" in line or f'"{SECRET}:' in line:
            continue
        lines.append(line.replace(f'BLOCKER_URL = "http://{REGISTRY}:8081";', f'BLOCKER_URL = "http://{REGISTRY}:4000";'))
        if line.strip() == "volumes = [":
            lines.append("    " + m.group(1).replace("/path/to/blocky/logs", "/srv/l4/blocky-logs"))
    block = "\n".join(lines)
    head = "virtualisation.oci-containers.containers.ph-intercept = {"
    assert block.startswith(head) and "password" not in block.lower(), block
    return block.replace(head, "specialisation.blocky.configuration.virtualisation.oci-containers.containers.ph-intercept = lib.mkForce {", 1)


def ensure_nixos(work: Path) -> Path:
    src = work / "nixos-src"
    shutil.rmtree(src, ignore_errors=True)
    src.mkdir()
    for f in ("flake.nix", "configuration.nix"):
        shutil.copy(HERE / "nixos" / f, src / f)
    if (HERE / "nixos" / "flake.lock").exists():
        shutil.copy(HERE / "nixos" / "flake.lock", src / "flake.lock")
    vmlib._key()
    shutil.copy(vmlib.KEY.with_suffix(".pub"), src / "l4_key.pub")
    # The update: the same configuration with the image tag changed, as a specialisation, so the test can
    # switch to it with the same switch-to-configuration that nixos-rebuild switch runs.
    update = (f'specialisation.updated.configuration.virtualisation.oci-containers.containers.ph-intercept.image'
              f' = lib.mkForce "docker.io/library/{NEW}";')
    (src / "ph-intercept.nix").write_text("{ lib, ... }: {\n" + readme_nix() + "\n" + update + "\n" + blocky_nix() + "\n}\n")
    digest = hashlib.sha256(b"".join((src / f).read_bytes() for f in sorted(os.listdir(src)) if f != "flake.lock")).hexdigest()[:16]
    golden = vmlib.LAB / "l5-nixos-golden.qcow2"
    stamp = golden.with_suffix(".hash")
    if golden.exists() and stamp.exists() and stamp.read_text() == digest:
        return golden
    tmp = golden.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    subprocess.run(["sh", str(HERE / "nixos" / "build.sh"), str(src), str(tmp)], check=True, timeout=3600)
    if not (HERE / "nixos" / "flake.lock").exists():
        shutil.copy(src / "flake.lock", HERE / "nixos" / "flake.lock")   # pin nixpkgs after the first build
    tmp.rename(golden)
    stamp.write_text(digest)
    return golden


@pytest.fixture(scope="module")
def vm(tmp_path_factory):
    work = tmp_path_factory.mktemp("l5nixos")
    subprocess.run(["docker", "build", "-q", "-t", IMAGE, "--label", "ph-intercept-test=l5-image", str(ROOT)],
                   check=True, capture_output=True)
    golden = ensure_nixos(work)
    m = vmlib.VM(golden, work, snapshot=True).boot()
    try:
        m.put(ROOT / "tests" / "l4" / "probe.py", "/home/lab/probe.py")
        for image in PRELOAD[:2]:
            m.pipe_image(image, "docker load -q")
        m.pipe_image(IMAGE, "sudo podman load -q")
        m.pipe_image(newer.build(IMAGE, NEW), "sudo podman load -q")
        # The test image only exists here, loaded after boot, so the unit's boot-time starts tried to pull it
        # and failed; on 26.11 they fail fast enough to hit systemd's start limit. A real image is pullable.
        m.sh(f"sudo systemctl reset-failed {UNIT}", check=False)
        m.sh("python3 probe.py blockers", timeout=300)
        yield m
    finally:
        m.stop()
        subprocess.run(["docker", "image", "rm", IMAGE], capture_output=True)
        newer.remove(NEW)


def probe(m):
    r = m.run("python3 probe.py check http://127.0.0.1:4653 pihole", timeout=200)
    assert r.returncode == 0, r.stdout + r.stderr


def test_readme_nixos_recipe(vm):
    # The README's password file: owned by UID 1000, mode 0400 (as sops-nix or agenix would make it).
    vm.sh(f"printf '%s' '{PASSWORD}' | sudo install -D -o 1000 -g 1000 -m 0400 /dev/stdin {SECRET}")
    r = vm.run(f"sudo systemctl restart {UNIT} </dev/null", timeout=300)
    assert r.returncode == 0, r.stderr + vm.sh(f"sudo journalctl -u {UNIT} --no-pager | tail -40", check=False)
    # sdnotify = "healthy": the unit only counts as started once the healthcheck passed.
    assert vm.sh(f"systemctl is-active {UNIT}").strip() == "active"
    probe(vm)

    fmt = "{{.HostConfig.ReadonlyRootfs}} {{.EffectiveCaps}} {{.State.Health.Status}} {{.Config.User}}"
    ro, caps, health, *_ = vm.sh(f"sudo podman inspect -f '{fmt}' ph-intercept").split()
    assert ro == "true" and caps in ("[]", "<nil>") and health == "healthy", (ro, caps, health)
    opts = vm.sh("sudo podman inspect -f '{{.HostConfig.SecurityOpt}} {{.HostConfig.Memory}} {{.HostConfig.NanoCpus}} {{.HostConfig.PidsLimit}}' ph-intercept")
    assert "no-new-privileges" in opts and f"{128 * 2**20} 1000000000 20" in opts, opts

    # A restart (as after a rebuild or reboot) comes back healthy on the same data volume.
    vm.sh(f"sudo systemctl restart {UNIT} </dev/null", timeout=300)
    probe(vm)

    logs = vm.sh(f"sudo journalctl -u {UNIT} --no-pager")
    assert PASSWORD not in logs, "the password reached the log"
    assert "P1  Pi-hole" in logs and "not started" not in logs, logs[-3000:]
    unit = vm.sh(f"systemctl cat {UNIT}")
    assert PASSWORD not in unit, "the password is in the unit (and so the Nix store)"



def test_readme_nixos_update(vm):
    """After test_readme_nixos_recipe: the tag changed, then the switch nixos-rebuild switch makes."""
    readme = (ROOT / "docs/install/nixos.md").read_text()
    assert "**Updating:** change the tag in `image` to the new release and run `nixos-rebuild switch`" in readme, \
        "the NixOS guide's Updating line changed"
    vm.sh("sudo podman exec ph-intercept touch /app/data/l5-written")
    r = vm.run("sudo /run/current-system/specialisation/updated/bin/switch-to-configuration test </dev/null", timeout=600)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    assert vm.sh(f"systemctl is-active {UNIT}").strip() == "active"
    assert vm.sh(f"sudo podman exec ph-intercept cat {newer.MARK}").strip() == "new", "still the old image"
    vm.sh("sudo podman exec ph-intercept test -f /app/data/l5-written")
    ro = vm.sh("sudo podman inspect -f '{{.HostConfig.ReadonlyRootfs}}' ph-intercept").strip()
    assert ro == "true", ro
    probe(vm)


def test_readme_nixos_blocky(vm):
    """The guide's Blocky change, switched to the way nixos-rebuild switch would."""
    r = vm.run("sudo /run/booted-system/specialisation/blocky/bin/switch-to-configuration test </dev/null", timeout=600)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    assert vm.sh(f"systemctl is-active {UNIT}").strip() == "active"
    r = vm.run("python3 probe.py check http://127.0.0.1:4653 blocky", timeout=200)
    assert r.returncode == 0, r.stdout + r.stderr
    mounts = vm.sh("sudo podman inspect -f '{{range .Mounts}}{{.Destination}}:{{.RW}} {{end}}' ph-intercept")
    assert "/blocky-logs:false" in mounts, mounts
    logs = vm.sh(f"sudo journalctl -u {UNIT} --no-pager")
    assert "P1  Blocky" in logs, logs[-3000:]
