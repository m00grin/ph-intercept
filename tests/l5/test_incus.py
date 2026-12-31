"""L5 Incus: the README's Incus block, run as written in a Debian 13 VM with Incus (latest stable),
against Pi-hole on a "LAN" address. Only the registry (a local HTTPS one stands in for quay.io),
the image tag, BLOCKER_URL, and the password prompt are swapped. Off unless PH_L5=1. Run:
  PH_L5=1 .venv/bin/pytest tests/l5 -p no:playwright -p no:randomly -o addopts= -q --timeout=1800"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "l4"))
import newer  # noqa: E402
import vm as vmlib  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("PH_L5") != "1", reason="L5 needs PH_L5=1 (boots a VM)")

IMAGE = "ph-intercept-test:l5"
PASSWORD = "L4-test-Sw0rdfish"   # what tests/l4/probe.py gives Pi-hole
PRELOAD = ("pihole/pihole:2026.11.0", "ghcr.io/0xerr0r/blocky:v0.37.0", "registry:3")
REGISTRY = "10.77.0.1"
NEW = "ph-intercept-test:l5-new"

REGISTRY_SETUP = f"""set -e
mkdir -p ~/reg && cd ~/reg
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2 -subj /CN=l5-registry \
  -addext subjectAltName=IP:{REGISTRY} -keyout key.pem -out cert.pem 2>/dev/null
sudo cp cert.pem /usr/local/share/ca-certificates/l5-registry.crt && sudo update-ca-certificates >/dev/null 2>&1
sudo mkdir -p /etc/docker/certs.d/{REGISTRY} && sudo cp cert.pem /etc/docker/certs.d/{REGISTRY}/ca.crt
docker run -d --name l5-registry -p {REGISTRY}:443:5000 -v ~/reg:/certs:ro \
  -e REGISTRY_HTTP_TLS_CERTIFICATE=/certs/cert.pem -e REGISTRY_HTTP_TLS_KEY=/certs/key.pem registry:3 >/dev/null
for i in $(seq 30); do curl -fs https://{REGISTRY}/v2/ >/dev/null && break; sleep 1; done
docker tag {IMAGE} {REGISTRY}/m00grin/ph-intercept:l5 && docker push -q {REGISTRY}/m00grin/ph-intercept:l5
sudo systemctl restart incus
"""


def readme_incus() -> str:
    readme = (ROOT / "docs/install/incus.md").read_text()
    blocks = [b for b in re.findall(r"^ *```bash\n(.*?)^ *```$", readme, re.S | re.M) if "incus create" in b]
    assert len(blocks) == 1, "expected one bash block with incus create in the README"
    script = "\n".join(l[2:] if l.startswith("  ") else l for l in blocks[0].splitlines())
    swaps = [("incus remote add quay https://quay.io", f"incus remote add quay https://{REGISTRY}"),
             ("quay:m00grin/ph-intercept:latest", "quay:m00grin/ph-intercept:l5"),
             ("BLOCKER_URL=http://CHANGE.ME", f"BLOCKER_URL=http://{REGISTRY}:8081"),
             ("read -rsp 'Password: ' pw;", f"pw='{PASSWORD}';")]
    for old, new in swaps:
        assert old in script, f"the README's Incus block no longer has {old!r}"
        script = script.replace(old, new)
    proxy = re.search(r"`(incus config device add ph-intercept web proxy [^`]+)`", readme)
    assert proxy, "the README no longer has the Incus proxy device"
    return "set -e\nexec </dev/null\n" + script + "\n" + proxy.group(1) + "\n"


def readme_incus_blocky() -> str:
    """The same block with the guide's Blocky changes made the way it says to."""
    readme = (ROOT / "docs/install/incus.md").read_text()
    add = re.search(r"\*\*Blocky\*\*.*?```bash\n(incus config device add ph-intercept blocky-logs [^\n]+)\n```", readme, re.S)
    assert add, "the Incus guide no longer has its Blocky device line"
    lines = []
    for line in readme_incus().splitlines():
        if line.startswith(("sudo install ", "pw=")) or "secrets disk" in line:
            continue
        lines.append(line.replace(" -c environment.BLOCKER_PASSWORD_FILE=/mnt/password", "")
                         .replace(f"BLOCKER_URL=http://{REGISTRY}:8081", f"BLOCKER_URL=http://{REGISTRY}:4000"))
        if line.startswith("incus config device add ph-intercept data "):
            lines.append(add.group(1).replace("/path/to/blocky/logs", "/srv/l4/blocky-logs"))
    script = "\n".join(lines) + "\n"
    assert "password" not in script.lower(), script
    return script


@pytest.fixture(scope="module")
def vm(tmp_path_factory):
    work = tmp_path_factory.mktemp("l5")
    subprocess.run(["docker", "build", "-q", "-t", IMAGE, "--label", "ph-intercept-test=l5-image", str(ROOT)],
                   check=True, capture_output=True)
    golden = vmlib.ensure_golden(work, PRELOAD, script=Path(__file__).parent / "provision_incus.sh", name="l5-incus")
    m = vmlib.VM(golden, work, snapshot=True).boot()
    try:
        m.put(ROOT / "tests" / "l4" / "probe.py", "/home/lab/probe.py")
        m.pipe_image(IMAGE, "docker load -q")
        m.sh("python3 probe.py blockers", timeout=300)
        m.sh(REGISTRY_SETUP, timeout=300)
        m.pipe_image(newer.build(IMAGE, NEW), "docker load -q")
        yield m
    finally:
        m.stop()
        subprocess.run(["docker", "image", "rm", IMAGE], capture_output=True)
        newer.remove(NEW)


def probe(m, where, provider="pihole"):
    r = m.run(f"python3 probe.py check {where} {provider}", timeout=200)
    assert r.returncode == 0, r.stdout + r.stderr


def ip(m):
    return m.sh("incus list ph-intercept -f csv -c 4 </dev/null").split(" ")[0]


def test_readme_incus_recipe(vm):
    r = vm.run(readme_incus(), timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr + vm.sh("incus info --show-log ph-intercept </dev/null", check=False)
    vm.sh("sleep 6")
    probe(vm, f"http://{ip(vm)}:4653")
    probe(vm, "http://127.0.0.1:4653")   # through the proxy device on the host's port

    state = vm.sh("incus exec ph-intercept -- sh -c 'grep \" / \" /proc/mounts; grep -E \"^(Uid|CapBnd|NoNewPrivs)\" /proc/1/status' </dev/null")
    root_opts = next(l for l in state.splitlines() if " / " in l).split()[3].split(",")
    assert "ro" in root_opts, state
    assert re.search(r"CapBnd:\s+0+\n", state) and re.search(r"NoNewPrivs:\s+1", state), state
    assert re.search(r"Uid:\s+1000\s", state), state
    as_app = "incus exec ph-intercept --user 1000 --group 1000 -- sh -c"
    assert vm.run(f"{as_app} 'touch /app/app.py' </dev/null").returncode != 0, "the app can rewrite its own code"
    vm.sh(f"{as_app} 'touch /app/data/l5-written' </dev/null")
    assert vm.sh(f"{as_app} 'cat /mnt/password' </dev/null") == PASSWORD

    # A restart keeps the hardening and the data volume.
    vm.sh("incus restart ph-intercept </dev/null && sleep 6", timeout=120)
    probe(vm, f"http://{ip(vm)}:4653")
    vm.sh(f"{as_app} 'test -f /app/data/l5-written' </dev/null")

    config = vm.sh("incus config show ph-intercept </dev/null")
    log = re.sub(r"\x1b\[[0-9;]*m", "", vm.sh("sudo cat /var/log/incus/ph-intercept/console.log"))   # a terminal: in color
    assert PASSWORD not in config, "the password is in the instance config"
    assert PASSWORD not in log, "the password reached the log"
    assert "P1  Pi-hole" in log and "not started" not in log, log


def readme_incus_update() -> str:
    readme = (ROOT / "docs/install/incus.md").read_text()
    m = re.search(r"\*\*Updating:\*\*.*?```bash\n(.*?)```", readme, re.S)
    assert m and "incus rebuild quay:m00grin/ph-intercept:latest ph-intercept" in m.group(1), "the Incus guide's Updating block changed"
    return "set -e\nexec </dev/null\n" + m.group(1).replace("quay:m00grin/ph-intercept:latest", "quay:m00grin/ph-intercept:l5")


def test_readme_incus_update(vm):
    """After test_readme_incus_recipe: a newer image goes out under the same tag, then the guide's steps."""
    vm.sh(f"docker tag {NEW} {REGISTRY}/m00grin/ph-intercept:l5 && docker push -q {REGISTRY}/m00grin/ph-intercept:l5", timeout=300)
    r = vm.run(readme_incus_update(), timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr + vm.sh("incus info --show-log ph-intercept </dev/null", check=False)
    vm.sh("sleep 6")
    as_app = "incus exec ph-intercept --user 1000 --group 1000 -- sh -c"
    assert vm.sh(f"{as_app} 'cat {newer.MARK}' </dev/null").strip() == "new", "still the old image"
    vm.sh(f"{as_app} 'test -f /app/data/l5-written' </dev/null")
    state = vm.sh("incus exec ph-intercept -- sh -c 'grep \" / \" /proc/mounts; grep -E \"^(CapBnd|NoNewPrivs)\" /proc/1/status' </dev/null")
    assert "ro" in next(l for l in state.splitlines() if " / " in l).split()[3].split(","), state
    assert re.search(r"CapBnd:\s+0+\n", state) and re.search(r"NoNewPrivs:\s+1", state), state
    probe(vm, f"http://{ip(vm)}:4653")
    probe(vm, "http://127.0.0.1:4653")
    assert vm.sh(f"{as_app} 'cat /mnt/password' </dev/null") == PASSWORD


def test_readme_incus_blocky(vm):
    vm.sh("incus delete -f ph-intercept </dev/null; incus storage volume delete default ph-intercept-data </dev/null;"
          " incus remote remove quay </dev/null; true", timeout=120)
    r = vm.run(readme_incus_blocky(), timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr + vm.sh("incus info --show-log ph-intercept </dev/null", check=False)
    vm.sh("sleep 6")
    probe(vm, f"http://{ip(vm)}:4653", "blocky")
    state = vm.sh("incus exec ph-intercept -- sh -c 'grep \" /blocky-logs \" /proc/mounts' </dev/null")
    assert " ro," in state or ",ro," in state or " ro " in state, state
    log = re.sub(r"\x1b\[[0-9;]*m", "", vm.sh("sudo cat /var/log/incus/ph-intercept/console.log"))
    assert "P1  Blocky" in log and "not started" not in log, log
