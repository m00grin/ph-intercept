"""The L4 VM: a Debian 13 cloud image, provisioned once into a golden image, then booted
with snapshot=on for each run so every run starts clean and leaves nothing behind.

Files live in ~/.cache/ph-intercept-lab (outside the repo)."""
import hashlib
import os
import socket
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).parent
LAB = Path.home() / ".cache" / "ph-intercept-lab"
BASE = LAB / "images" / "debian-13-generic-amd64.qcow2"
BASE_SHA512 = "562a4614952657a6ab8a89cda56eaf1bc85c8dfea51155184267bb6b6361eff215baf6afa2f8c2c8c2bad328ac6c30eead80664286ef4c8538368aeb7f87104f"
GOLDEN = LAB / "l4-golden.qcow2"   # the L4 image; ensure_golden(name=...) builds others
KEY = LAB / "l4_key"
CPUS, RAM_MB = 6, 6144


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _key():
    if not KEY.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "ph-intercept-l4", "-f", str(KEY)], check=True)
    return KEY.with_suffix(".pub").read_text().strip()


def _seed(work: Path) -> Path:
    (work / "seed").mkdir(exist_ok=True)
    (work / "seed" / "meta-data").write_text("instance-id: ph-intercept-l4\nlocal-hostname: l4\n")
    (work / "seed" / "user-data").write_text(f"""#cloud-config
users:
  - name: lab
    uid: 1000
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys: [{_key()}]
ssh_pwauth: false
growpart: {{mode: auto, devices: ["/"]}}
""")
    iso = work / "seed.iso"
    subprocess.run(["genisoimage", "-quiet", "-output", str(iso), "-volid", "cidata", "-joliet", "-rock",
                    str(work / "seed" / "user-data"), str(work / "seed" / "meta-data")], check=True)
    return iso


def _provision_hash(script: Path) -> str:
    return hashlib.sha256(script.read_bytes()).hexdigest()[:16]


class VM:
    def __init__(self, disk: Path, work: Path, snapshot: bool):
        self.disk, self.work, self.snapshot = disk, work, snapshot
        self.port = _free_port()
        self.pidfile = work / "qemu.pid"

    def boot(self):
        seed = _seed(self.work)
        drive = f"file={self.disk},if=virtio,format=qcow2" + (",snapshot=on" if self.snapshot else "")
        argv = ["nice", "-n", "10", "qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-smp", str(CPUS),
                "-m", str(RAM_MB), "-display", "none", "-daemonize", "-pidfile", str(self.pidfile),
                "-serial", f"file:{self.work / 'console.log'}", "-drive", drive,
                "-drive", f"file={seed},if=virtio,format=raw,readonly=on",
                "-netdev", f"user,id=n0,hostfwd=tcp:127.0.0.1:{self.port}-:22", "-device", "virtio-net-pci,netdev=n0"]
        subprocess.run(argv, check=True)
        end = time.monotonic() + 240
        while time.monotonic() < end:
            if self.sh("cloud-init status --wait >/dev/null 2>&1; echo up", check=False, timeout=60).strip().endswith("up"):
                return self
            time.sleep(3)
        raise TimeoutError(f"VM not reachable over SSH; see {self.work / 'console.log'}")

    def _ssh(self):
        return ["ssh", "-i", str(KEY), "-p", str(self.port), "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=5",
                "-o", "BatchMode=yes", "lab@127.0.0.1"]

    def run(self, cmd: str, timeout=600, input=None) -> subprocess.CompletedProcess:
        return subprocess.run(self._ssh() + [cmd], capture_output=True, text=input is None or isinstance(input, str),
                              timeout=timeout, input=input)

    def sh(self, cmd: str, check=True, timeout=600, input=None) -> str:
        try:
            r = self.run(cmd, timeout=timeout, input=input)
        except subprocess.TimeoutExpired:
            if check:
                raise
            return ""
        out = r.stdout if isinstance(r.stdout, str) else r.stdout.decode(errors="replace")
        err = r.stderr if isinstance(r.stderr, str) else r.stderr.decode(errors="replace")
        if check and r.returncode != 0:
            raise RuntimeError(f"[vm] {cmd}\n--- exit {r.returncode}\n{out[-4000:]}\n{err[-4000:]}")
        return out

    def put(self, local: Path, remote: str):
        subprocess.run(["scp", "-q", "-i", str(KEY), "-P", str(self.port), "-o", "StrictHostKeyChecking=no",
                        "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", str(local),
                        f"lab@127.0.0.1:{remote}"], check=True)

    def pipe_image(self, image: str, into: str):
        """docker save on the host, streamed into a load command in the VM."""
        save = subprocess.Popen(["docker", "save", image], stdout=subprocess.PIPE)
        r = subprocess.run(self._ssh() + [into], stdin=save.stdout, capture_output=True)
        save.stdout.close()
        save.wait()
        if r.returncode or save.returncode:
            raise RuntimeError(f"loading {image}: {r.stderr.decode(errors='replace')[-2000:]}")

    def reboot(self):
        """A real reboot of the guest (QEMU keeps running, and keeps a snapshot disk's changes)."""
        before = self.sh("cat /proc/sys/kernel/random/boot_id").strip()
        self.run("sudo systemctl reboot", timeout=20)
        end = time.monotonic() + 300
        while time.monotonic() < end:
            time.sleep(5)
            r = self.run("cat /proc/sys/kernel/random/boot_id", timeout=20)
            if r.returncode == 0 and r.stdout.strip() and r.stdout.strip() != before:
                self.sh("systemctl is-system-running --wait >/dev/null 2>&1; true", timeout=240)
                return self
        raise TimeoutError("the VM did not come back from a reboot")

    def stop(self):
        if self.pidfile.exists():
            pid = int(self.pidfile.read_text().strip())
            if not self.snapshot:
                self.sh("sudo systemctl poweroff", check=False, timeout=20)
                for _ in range(90):
                    if not Path(f"/proc/{pid}").exists():
                        break
                    time.sleep(1)
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                pass
            for _ in range(30):
                if not Path(f"/proc/{pid}").exists():
                    break
                time.sleep(0.5)


def ensure_golden(work: Path, preload=(), script: Path = HERE / "provision.sh", name: str = "l4") -> Path:
    """Build the golden image if it's missing or its script changed. preload: host images copied in."""
    golden = LAB / f"{name}-golden.qcow2"
    stamp = golden.with_suffix(".hash")
    want = _provision_hash(script) + ":" + ",".join(preload)
    if golden.exists() and stamp.exists() and stamp.read_text() == want:
        return golden
    if not BASE.exists():
        raise FileNotFoundError(f"{BASE} is missing (Debian 13 generic cloud image, amd64)")
    r = subprocess.run(["sha512sum", str(BASE)], capture_output=True, text=True, check=True)
    if r.stdout.split()[0] != BASE_SHA512:
        raise RuntimeError("the Debian base image doesn't match its checksum")
    tmp = golden.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-b", str(BASE), "-F", "qcow2", str(tmp), "40G"], check=True)
    vm = VM(tmp, work, snapshot=False).boot()
    try:
        vm.put(script, "/tmp/provision.sh")
        vm.sh("sudo sh /tmp/provision.sh > /tmp/provision.log 2>&1 || { tail -60 /tmp/provision.log; exit 1; }", timeout=1800)
        for image in preload:
            vm.pipe_image(image, "docker load -q")
    finally:
        vm.stop()
    tmp.rename(golden)
    stamp.write_text(want)
    return golden
