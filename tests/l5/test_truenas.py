"""L5 TrueNAS: the README's TrueNAS steps (Apps, Install via YAML, the Quick Start compose with
BLOCKER_URL set and ${BLOCKER_PASSWORD} replaced by the password) on TrueNAS 25.10.8, against Pi-hole
on a "LAN" address inside the VM. Install via YAML is app.create with custom_compose_config_string,
the same call the screen makes. Only the image (the test build) and BLOCKER_URL differ from what a
user pastes. Off unless PH_L5=1.

The golden disks (l5-truenas-boot/-data.qcow2 in ~/.cache/ph-intercept-lab) come from the official
ISO (SHA-256 checked) by build_golden(): the installer's own install() from its shell, then an apps
pool, Docker for apps, and SSH for the test key, all through the TrueNAS API."""
import base64
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).parent
sys.path.insert(0, str(ROOT / "tests" / "l4"))
sys.path.insert(0, str(HERE))
import newer  # noqa: E402
import vm as vmlib  # noqa: E402
from test_incus import IMAGE, NEW, PASSWORD, PRELOAD, REGISTRY  # noqa: E402
from truenas_api import TrueNAS  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("PH_L5") != "1", reason="L5 needs PH_L5=1 (boots a VM)")

ISO = vmlib.LAB / "images" / "truenas" / "TrueNAS-SCALE-25.10.8.iso"
ISO_SHA256 = "af5c8cea73d6258429aa0cad4b1a30732bd85db36b1ce9ce14a55be8f419d7bc"
BOOT, DATA = vmlib.LAB / "l5-truenas-boot.qcow2", vmlib.LAB / "l5-truenas-data.qcow2"
ADMIN, ADMIN_PW = "truenas_admin", "L5-truenas-Adm1n"   # test-only admin of a throwaway VM
REG_IMAGE = "127.0.0.1:5000/m00grin/ph-intercept:latest"   # a local registry stands in for ghcr.io; Docker trusts localhost


class TrueNASVM:
    def __init__(self, work: Path, boot: Path, data: Path, snapshot=True, iso: Path | None = None):
        self.work, self.boot_disk, self.data_disk, self.snapshot, self.iso = work, boot, data, snapshot, iso
        self.api_port, self.ssh_port = vmlib._free_port(), vmlib._free_port()
        # UNIX socket paths must stay under 108 bytes, so the console socket lives in a short temp dir.
        self.pidfile, self.serial = work / "truenas.pid", Path(tempfile.mkdtemp(prefix="phl5-")) / "serial.sock"

    def start(self):
        snap = ",snapshot=on" if self.snapshot else ""
        argv = ["nice", "-n", "10", "qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-smp", "4", "-m", "8192",
                "-display", "none", "-daemonize", "-pidfile", str(self.pidfile),
                "-serial", f"unix:{self.serial},server,nowait",
                "-drive", f"file={self.boot_disk},if=none,id=d0,format=qcow2{snap}",
                "-device", "virtio-blk-pci,drive=d0,serial=L5BOOT,bootindex=1",
                "-drive", f"file={self.data_disk},if=none,id=d1,format=qcow2{snap}",
                "-device", "virtio-blk-pci,drive=d1,serial=L5APPS",
                "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{self.api_port}-:443,hostfwd=tcp:127.0.0.1:{self.ssh_port}-:22",
                "-device", "virtio-net-pci,netdev=n0"]
        if self.iso:
            argv += ["-cdrom", str(self.iso), "-boot", "d"]
        subprocess.run(argv, check=True)
        return self

    def api(self) -> TrueNAS:
        last = None
        for _ in range(60):
            try:
                t = TrueNAS(f"wss://127.0.0.1:{self.api_port}/api/current", ADMIN, ADMIN_PW)
                for _ in range(60):
                    if t.call("system.ready"):
                        return t
                    time.sleep(3)
            except Exception as e:   # noqa: BLE001
                last = e
            time.sleep(5)
        raise TimeoutError(f"TrueNAS API not ready ({last})")

    def _ssh(self):
        return ["ssh", "-i", str(vmlib.KEY), "-p", str(self.ssh_port), "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "-o", "BatchMode=yes",
                f"{ADMIN}@127.0.0.1"]

    def run(self, cmd, timeout=600, input=None):
        return subprocess.run(self._ssh() + [cmd], capture_output=True, text=True, timeout=timeout, input=input)

    def sh(self, cmd, timeout=600, input=None, check=True) -> str:
        r = self.run(cmd, timeout, input)
        if check and r.returncode:
            raise RuntimeError(f"[truenas] {cmd}\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}")
        return r.stdout

    def put(self, local: Path, remote: str):
        self.sh(f"cat > {remote}", input=local.read_text())

    def pipe_image(self, image, into="sudo docker load -q"):
        save = subprocess.Popen(["docker", "save", image], stdout=subprocess.PIPE)
        r = subprocess.run(self._ssh() + [into], stdin=save.stdout, capture_output=True)
        save.stdout.close()
        save.wait()
        assert r.returncode == 0 and save.returncode == 0, r.stderr

    def stop(self):
        if not self.pidfile.exists():
            return
        pid = int(self.pidfile.read_text())
        if not self.snapshot:
            try:
                t = self.api()
                t.call("system.shutdown", "l5", timeout=10)
            except Exception:   # noqa: BLE001
                pass
            for _ in range(120):
                if not Path(f"/proc/{pid}").exists():
                    return
                time.sleep(2)
        try:
            os.kill(pid, 15)
        except ProcessLookupError:
            pass


def _serial(path: Path, send: bytes = b"", seconds: float = 2) -> str:
    s = socket.socket(socket.AF_UNIX)
    s.connect(str(path))
    s.settimeout(1)
    if send:
        s.sendall(send)
    out, end = b"", time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            out += s.recv(65536)
        except socket.timeout:
            pass
    s.close()
    return out.decode(errors="replace")


INSTALL = f"""import asyncio
from truenas_installer.disks import list_disks
from truenas_installer.install import install
from truenas_installer.serial import serial_sql
async def m():
    boot = [d for d in await list_disks() if d.name == "vda"]
    await install(boot, [], False, {{"username": "{ADMIN}", "password": "{ADMIN_PW}"}}, None, await serial_sql(),
                  lambda p, msg: print("PROG", p, msg, flush=True))
    print("INSTALL-DONE", flush=True)
asyncio.run(m())
"""


def build_golden(work: Path):
    """Official ISO -> installed, apps pool, Docker for apps, SSH key, ad-blocker images preloaded."""
    r = subprocess.run(["sha256sum", str(ISO)], capture_output=True, text=True, check=True)
    assert r.stdout.split()[0] == ISO_SHA256, "the TrueNAS ISO doesn't match its checksum"
    boot, data = work / "boot.qcow2", work / "data.qcow2"
    for d in (boot, data):
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", str(d), "20G"], check=True)
    m = TrueNASVM(work, boot, data, snapshot=False, iso=ISO).start()
    time.sleep(4)
    _serial(m.serial, b"\x1b[B")               # GRUB: the "(115200 baud)" entry
    _serial(m.serial, b"\r", 90)               # boot to the installer menu
    _serial(m.serial, b"2\r", 4)               # 2 Shell
    script = base64.b64encode(INSTALL.encode()).decode()
    out = _serial(m.serial, f"echo {script} | base64 -d > /tmp/i.py; python3 /tmp/i.py 2>&1 | tail -5\r".encode(), 420)
    assert "INSTALL-DONE" in out, out[-3000:]
    os.kill(int(m.pidfile.read_text()), 15)
    time.sleep(3)
    m = TrueNASVM(work, boot, data, snapshot=False).start()
    try:
        t = m.api()
        t.job("pool.create", {"name": "apps", "topology": {"data": [{"type": "STRIPE", "disks": ["vdb"]}]}})
        t.job("docker.update", {"pool": "apps"})
        for _ in range(60):
            if t.call("docker.status").get("status") == "RUNNING":
                break
            time.sleep(3)
        (u,) = t.call("user.query", [["username", "=", ADMIN]])
        vmlib._key()
        t.call("user.update", u["id"], {"sshpubkey": vmlib.KEY.with_suffix(".pub").read_text().strip(),
                                        "sudo_commands_nopasswd": ["ALL"]})
        t.call("ssh.update", {"passwordauth": False})
        t.call("service.update", "ssh", {"enable": True})
        t.job("service.control", "START", "ssh")
        t.close()
        for image in PRELOAD[:2]:
            m.pipe_image(image)
    finally:
        m.stop()
    boot.rename(BOOT)
    data.rename(DATA)


def readme_truenas_yaml() -> str:
    readme = (ROOT / "docs/install/truenas.md").read_text()
    assert "Install via YAML" in readme and "replace `${BLOCKER_PASSWORD}` with the password itself in quotes" in readme, \
        "the README's TrueNAS steps changed"
    text = (ROOT / "compose.yaml").read_text()
    for old, new in (("${BLOCKER_PASSWORD}", f'"{PASSWORD}"'), ('BLOCKER_URL: "http://CHANGE.ME"', f'BLOCKER_URL: "http://{REGISTRY}:8081"'),
                     ("image: ghcr.io/m00grin/ph-intercept:latest", f"image: {REG_IMAGE}")):
        assert old in text, f"compose.yaml no longer has {old!r}"
        text = text.replace(old, new)
    return text


@pytest.fixture(scope="module")
def truenas(tmp_path_factory):
    work = tmp_path_factory.mktemp("l5truenas")
    if not (BOOT.exists() and DATA.exists()):
        build_golden(work)
    subprocess.run(["docker", "build", "-q", "-t", IMAGE, "--label", "ph-intercept-test=l5-image", str(ROOT)],
                   check=True, capture_output=True)
    m = TrueNASVM(work, BOOT, DATA).start()
    try:
        t = m.api()
        for _ in range(100):   # Docker for apps comes up a little after the API says ready
            if t.call("docker.status").get("status") == "RUNNING" and m.run("sudo docker info >/dev/null").returncode == 0:
                break
            time.sleep(3)
        m.put(ROOT / "tests" / "l4" / "probe.py", "/tmp/probe.py")
        m.pipe_image(IMAGE)
        m.pipe_image(newer.build(IMAGE, NEW))
        m.pipe_image("registry:3")
        m.sh("sudo docker run -d --name l5-registry -p 127.0.0.1:5000:5000 registry:3 >/dev/null && "
             "for i in $(seq 30); do curl -fs http://127.0.0.1:5000/v2/ >/dev/null && break; sleep 1; done")
        push(m, IMAGE)
        m.sh("cd /tmp && DOCKER='sudo docker' BLOCKY_LOGS=/mnt/apps/l5-blocky-logs python3 probe.py blockers", timeout=300)
        yield m, t
        t.close()
    finally:
        m.stop()
        subprocess.run(["docker", "image", "rm", IMAGE], capture_output=True)
        newer.remove(NEW)


def push(m, image):
    m.sh(f"sudo docker tag {image} {REG_IMAGE} && sudo docker push -q {REG_IMAGE}", timeout=300)


def probe(m):
    r = m.run("cd /tmp && DOCKER='sudo docker' BLOCKY_LOGS=/mnt/apps/l5-blocky-logs python3 probe.py check http://127.0.0.1:4653 pihole", timeout=200)
    assert r.returncode == 0, r.stdout + r.stderr


def container(m) -> str:
    return m.sh("sudo docker ps -q --filter label=com.docker.compose.project=ix-ph-intercept").strip()


def test_readme_truenas_install_via_yaml(truenas):
    m, t = truenas
    compose = readme_truenas_yaml()
    yaml.safe_load(compose)
    t.job("app.create", {"custom_app": True, "app_name": "ph-intercept", "custom_compose_config_string": compose})
    (app,) = t.call("app.query", [["name", "=", "ph-intercept"]])
    assert app["state"] in ("RUNNING", "DEPLOYING"), app["state"]
    for _ in range(60):
        cid = container(m)
        if cid and "healthy" in m.sh(f"sudo docker inspect -f '{{{{.State.Health.Status}}}}' {cid}"):
            break
        time.sleep(3)
    probe(m)

    fmt = "{{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}} {{.State.Health.Status}} {{.HostConfig.Memory}} {{.HostConfig.PidsLimit}}"
    state = m.sh(f"sudo docker inspect -f '{fmt}' {container(m)}")
    assert state.split()[0] == "true" and "ALL" in state.upper() and "healthy" in state, state
    assert f"{128 * 2**20} 20" in state, state

    # Stop and start (as after an update or a reboot): back up on the same data volume.
    t.job("app.stop", "ph-intercept")
    t.job("app.start", "ph-intercept")
    for _ in range(60):
        cid = container(m)
        if cid and "healthy" in m.sh(f"sudo docker inspect -f '{{{{.State.Health.Status}}}}' {cid}"):
            break
        time.sleep(3)
    probe(m)

    logs = m.sh(f"sudo docker logs {container(m)} 2>&1")
    assert PASSWORD not in logs, "the password reached the log"
    assert "P1  Pi-hole" in logs and "not started" not in logs, logs[-3000:]



def wait_healthy(m):
    for _ in range(60):
        cid = container(m)
        if cid and "healthy" in m.sh(f"sudo docker inspect -f '{{{{.State.Health.Status}}}}' {cid}"):
            return cid
        time.sleep(3)
    raise AssertionError("ph-intercept did not come back healthy")


def test_readme_truenas_update(truenas):
    """After test_readme_truenas_install_via_yaml: a newer image goes out to the registry only (this host keeps
    the old one under the tag, as it would with ghcr.io). Restart App (app.redeploy) must keep the old image;
    Update must bring the new one. Update calls app.upgrade, which for a custom app is app.pull_images with
    redeploy (TrueNAS 25.10.8 plugins/apps/upgrade.py); the button appears once TrueNAS's own image check
    sees the newer digest, which needs a real HTTPS registry, so the pull and redeploy are called directly."""
    m, t = truenas
    readme = (ROOT / "docs/install/truenas.md").read_text()
    assert "shows **Update** in **Apps → Installed**: click it to pull the new image and restart" in readme \
        and "**Restart App** alone keeps the image you have" in readme, "the TrueNAS guide's Updating steps changed"
    m.sh(f"sudo docker exec {container(m)} touch /app/data/l5-written")
    old = m.sh(f"sudo docker inspect -f '{{{{.Image}}}}' {container(m)}").strip()
    push(m, NEW)
    m.sh(f"sudo docker tag {old} {REG_IMAGE}")   # the registry has the new image, this host still the old
    t.job("app.redeploy", "ph-intercept")
    cid = wait_healthy(m)
    assert m.run(f"sudo docker exec {cid} cat {newer.MARK}").returncode != 0, "Restart App pulled a new image"
    t.job("app.pull_images", "ph-intercept", {"redeploy": True})
    cid = wait_healthy(m)
    assert m.sh(f"sudo docker exec {cid} cat {newer.MARK}").strip() == "new", "still the old image"
    m.sh(f"sudo docker exec {cid} test -f /app/data/l5-written")
    fmt = "{{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}}"
    state = m.sh(f"sudo docker inspect -f '{fmt}' {cid}")
    assert state.split()[0] == "true" and "ALL" in state.upper(), state
    probe(m)


def test_readme_truenas_blocky(truenas):
    """The guide's Blocky change: the password line deleted, the Blocky volume filled in with a pool folder."""
    m, t = truenas
    readme = (ROOT / "docs/install/truenas.md").read_text()
    assert "For Blocky, delete that line instead and fill in the Blocky volume line" in readme
    t.job("app.delete", "ph-intercept", {"remove_images": False})
    text = (ROOT / "compose.yaml").read_text()
    lines = [l for l in text.splitlines() if "BLOCKER_PASSWORD: ${BLOCKER_PASSWORD}" not in l]
    text = "\n".join(lines) + "\n"
    for old, new in (('BLOCKER_URL: "http://CHANGE.ME"', f'BLOCKER_URL: "http://{REGISTRY}:4000"'),
                     ("image: ghcr.io/m00grin/ph-intercept:latest", f"image: {REG_IMAGE}"),
                     ("# - /path/to/blocky/logs:/blocky-logs:ro", "- /mnt/apps/l5-blocky-logs:/blocky-logs:ro")):
        assert old in text, f"compose.yaml no longer has {old!r}"
        text = text.replace(old, new)
    assert "BLOCKER_PASSWORD:" not in text, text
    yaml.safe_load(text)
    t.job("app.create", {"custom_app": True, "app_name": "ph-intercept", "custom_compose_config_string": text})
    cid = wait_healthy(m)
    r = m.run("cd /tmp && DOCKER='sudo docker' BLOCKY_LOGS=/mnt/apps/l5-blocky-logs python3 probe.py check http://127.0.0.1:4653 blocky", timeout=200)
    assert r.returncode == 0, r.stdout + r.stderr
    logs = m.sh(f"sudo docker logs {cid} 2>&1")
    assert "P1  Blocky" in logs and "not started" not in logs, logs[-3000:]
