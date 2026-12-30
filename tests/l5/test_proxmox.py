"""L5 Proxmox VE: the README's Proxmox block, run as written (as root) in a Debian 13 VM with
Proxmox VE 9 installed the documented way, against Pi-hole on a "LAN" address. Only the registry
(a local HTTPS one stands in for ghcr.io), the password prompt, DHCP (a static address on the test
bridge), the storage names (this VM has only `local`), and BLOCKER_URL are swapped. Off unless PH_L5=1."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "l4"))
sys.path.insert(0, str(Path(__file__).parent))
import newer  # noqa: E402
import vm as vmlib  # noqa: E402
from test_incus import IMAGE, NEW, PASSWORD, PRELOAD, REGISTRY, REGISTRY_SETUP  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("PH_L5") != "1", reason="L5 needs PH_L5=1 (boots a VM)")

CT, CT_IP = "120", "10.88.0.3"


def readme_proxmox() -> str:
    readme = (ROOT / "docs/install/proxmox.md").read_text()
    blocks = [b for b in re.findall(r"^ *```bash\n(.*?)^ *```$", readme, re.S | re.M) if "pct create" in b]
    assert len(blocks) == 1, "expected one bash block with pct create in the README"
    script = "\n".join(l[2:] if l.startswith("  ") else l for l in blocks[0].splitlines())
    swaps = [("--reference ghcr.io/m00grin/ph-intercept:latest", f"--reference {REGISTRY}/m00grin/ph-intercept:latest"),
             ("read -rsp 'Password: ' pw;", f"pw='{PASSWORD}';"),
             ("ip=dhcp", f"ip={CT_IP}/24,gw=10.88.0.1"),
             ("local-lvm", "local"),
             ("BLOCKER_URL=http://CHANGE.ME", f"BLOCKER_URL=http://{REGISTRY}:8081")]
    for old, new in swaps:
        assert old in script, f"the README's Proxmox block no longer has {old!r}"
        script = script.replace(old, new)
    return script


def readme_proxmox_blocky() -> str:
    """The same block with the guide's Blocky changes made the way it says to."""
    readme = (ROOT / "docs/install/proxmox.md").read_text()
    mp1 = re.search(r"\*\*Blocky\*\*.*?```text\n(--mp1 [^\n]+)\n```", readme, re.S)
    assert mp1, "the Proxmox guide no longer has its Blocky --mp1"
    script = readme_proxmox()
    old = "--mp1 /srv/ph-intercept,mp=/mnt,ro=1"
    assert old in script
    script = script.replace(old, mp1.group(1).replace("/path/to/blocky/logs", "/srv/l4/blocky-logs"))
    script = "\n".join(l for l in script.splitlines()
                       if not (l.startswith("install ") and l.endswith(" /srv/ph-intercept")) and not l.startswith("pw=")
                       and "BLOCKER_PASSWORD_FILE" not in l) + "\n"
    script = script.replace(f"BLOCKER_URL=http://{REGISTRY}:8081", f"BLOCKER_URL=http://{REGISTRY}:4000")
    assert "password" not in script.lower(), script
    return script


@pytest.fixture(scope="module")
def vm(tmp_path_factory):
    work = tmp_path_factory.mktemp("l5pve")
    subprocess.run(["docker", "build", "-q", "-t", IMAGE, "--label", "ph-intercept-test=l5-image", str(ROOT)],
                   check=True, capture_output=True)
    golden = vmlib.ensure_golden(work, PRELOAD, script=Path(__file__).parent / "provision_proxmox.sh", name="l5-proxmox")
    m = vmlib.VM(golden, work, snapshot=True).boot()
    try:
        m.put(ROOT / "tests" / "l4" / "probe.py", "/home/lab/probe.py")
        m.pipe_image(IMAGE, "docker load -q")
        # Docker's AppArmor profile stops Pi-hole on the Proxmox kernel (test set-up only, not the app).
        m.sh("PIHOLE_OPTS='--security-opt apparmor=unconfined' python3 probe.py blockers", timeout=300)
        m.sh(REGISTRY_SETUP.replace("sudo systemctl restart incus\n", "")
             + f"docker tag {IMAGE} {REGISTRY}/m00grin/ph-intercept:latest && docker push -q {REGISTRY}/m00grin/ph-intercept:latest\n",
             timeout=300)
        m.sh("sudo pvesh create /nodes/pve/network --iface vmbr0 --type bridge --cidr 10.88.0.1/24 --autostart 1"
             " && sudo pvesh set /nodes/pve/network >/dev/null </dev/null", timeout=120)
        m.pipe_image(newer.build(IMAGE, NEW), "docker load -q")
        yield m
    finally:
        m.stop()
        subprocess.run(["docker", "image", "rm", IMAGE], capture_output=True)
        newer.remove(NEW)


def probe(m, provider="pihole"):
    r = m.run(f"python3 probe.py check http://{CT_IP}:4653 {provider}", timeout=200)
    assert r.returncode == 0, r.stdout + r.stderr


def test_readme_proxmox_recipe(vm):
    script = readme_proxmox()
    r = vm.run("cat > pve.sh && sudo bash -e pve.sh </dev/null", input=script, timeout=600)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    vm.sh("sleep 6")
    probe(vm)

    state = vm.sh(f"sudo pct exec {CT} -- grep -E '^(Uid|CapBnd)' /proc/1/status </dev/null")
    assert re.search(r"Uid:\s+1000\s", state) and re.search(r"CapBnd:\s+0+\n", state), state
    cg = {f: vm.sh(f"sudo cat /sys/fs/cgroup/lxc/{CT}/{f}").strip()
          for f in ("memory.max", "memory.swap.max", "pids.max", "cpu.max")}
    assert cg == {"memory.max": str(128 * 2**20), "memory.swap.max": "0", "pids.max": "20",
                  "cpu.max": "100000 100000"}, cg
    as_app = f"sudo lxc-attach -n {CT} -u 1000 -g 1000 -- sh -c"
    vm.sh(f"{as_app} 'touch /app/data/l5-written' </dev/null")
    # The root is writable here, so only the image's ownership keeps the app from rewriting its code.
    assert vm.run(f"{as_app} 'touch /app/app.py' </dev/null").returncode != 0, "the app can rewrite its own code"
    assert vm.sh(f"{as_app} 'cat /mnt/password' </dev/null") == PASSWORD

    # A reboot keeps the settings and the data volume.
    vm.sh(f"sudo pct reboot {CT} </dev/null && sleep 8", timeout=120)
    probe(vm)
    vm.sh(f"{as_app} 'test -f /app/data/l5-written' </dev/null")
    assert PASSWORD not in vm.sh(f"sudo cat /etc/pve/lxc/{CT}.conf"), "the password is in the container's config"


def test_readme_proxmox_update(vm):
    """After test_readme_proxmox_recipe: a newer image goes out, then the guide's steps and the block again."""
    readme = (ROOT / "docs/install/proxmox.md").read_text()
    m = re.search(r"\*\*Updating:\*\*.*?without the `read` line.*?```bash\n(.*?)```", readme, re.S)
    assert m and "pct destroy 120" in m.group(1), "the Proxmox guide's Updating block changed"
    again = "\n".join(l for l in readme_proxmox().splitlines() if not l.startswith("pw=")) + "\n"
    vm.sh(f"docker tag {NEW} {REGISTRY}/m00grin/ph-intercept:latest && docker push -q {REGISTRY}/m00grin/ph-intercept:latest", timeout=300)
    r = vm.run("cat > pve-update.sh && sudo bash -e pve-update.sh </dev/null", input=m.group(1) + again, timeout=600)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    vm.sh("sleep 6")
    probe(vm)
    as_app = f"sudo lxc-attach -n {CT} -u 1000 -g 1000 -- sh -c"
    assert vm.sh(f"{as_app} 'cat {newer.MARK}' </dev/null").strip() == "new", "still the old image"
    vm.sh(f"{as_app} 'test -f /app/data/l5-written' </dev/null")
    assert vm.sh(f"{as_app} 'cat /mnt/password' </dev/null") == PASSWORD
    state = vm.sh(f"sudo pct exec {CT} -- grep -E '^(Uid|CapBnd)' /proc/1/status </dev/null")
    assert re.search(r"Uid:\s+1000\s", state) and re.search(r"CapBnd:\s+0+\n", state), state


def test_readme_proxmox_blocky(vm):
    vm.sh(f"sudo pct stop {CT} </dev/null; sudo pct destroy {CT} --purge 1 </dev/null;"
          " sudo pveam remove local:vztmpl/ph-intercept_latest.tar </dev/null; true", timeout=180)   # a fresh host
    r = vm.run("cat > pve-blocky.sh && sudo bash -e pve-blocky.sh </dev/null", input=readme_proxmox_blocky(), timeout=600)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    vm.sh("sleep 6")
    probe(vm, "blocky")
    state = vm.sh(f"sudo pct exec {CT} -- grep ' /blocky-logs ' /proc/mounts </dev/null")
    assert " ro," in state or ",ro," in state or " ro " in state, state
    assert "BLOCKER_PASSWORD" not in vm.sh(f"sudo cat /etc/pve/lxc/{CT}.conf")
