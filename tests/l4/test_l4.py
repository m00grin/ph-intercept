"""L4: the same image under each runtime the README documents, set up the way the README says,
inside a throwaway Debian 13 VM: Docker Compose, rootful and rootless Podman (podman-compose),
rootless Quadlet under real systemd, kind, and k3s. Pi-hole and Blocky run on the VM at a
"LAN" address. Off unless PH_L4=1. Run:
  PH_L4=1 .venv/bin/pytest tests/l4 -p no:playwright -p no:randomly -o addopts= -q --timeout=1800 -s"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import newer  # noqa: E402
import vm as vmlib  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("PH_L4") != "1", reason="L4 needs PH_L4=1 (boots a VM)")

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "ph-intercept-test:l4"
PASSWORD = "L4-test-Sw0rdfish"
LAN = "10.77.0.1"
URLS = {"pihole": f"http://{LAN}:8081", "blocky": f"http://{LAN}:4000"}
NAMES = {"pihole": "Pi-hole", "blocky": "Blocky"}
PRELOAD = ("pihole/pihole:2026.11.0", "ghcr.io/0xerr0r/blocky:v0.37.0")
NEW = "ph-intercept-test:l4-new"
REG = LAN   # a local HTTPS registry on the "LAN" address stands in for quay.io


REGISTRY_SETUP = f"""set -e
mkdir -p ~/reg && cd ~/reg
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2 -subj /CN=l4-registry \\
  -addext subjectAltName=IP:{REG} -keyout key.pem -out cert.pem 2>/dev/null
sudo cp cert.pem /usr/local/share/ca-certificates/l4-registry.crt && sudo update-ca-certificates >/dev/null 2>&1
docker run -d --name l4-registry -p {REG}:443:5000 -v ~/reg:/certs:ro \\
  -e REGISTRY_HTTP_TLS_CERTIFICATE=/certs/cert.pem -e REGISTRY_HTTP_TLS_KEY=/certs/key.pem registry:3 >/dev/null
for i in $(seq 30); do curl -fs https://{REG}/v2/ >/dev/null && break; sleep 1; done
"""


def push(m, image):
    """Publish an image as the registry's m00grin/ph-intercept:latest (a release going out)."""
    m.sh(f"docker tag {image} {REG}/m00grin/ph-intercept:latest && docker push -q {REG}/m00grin/ph-intercept:latest", timeout=300)


@pytest.fixture(scope="session")
def vm(tmp_path_factory):
    work = tmp_path_factory.mktemp("l4")
    subprocess.run(["docker", "build", "-q", "-t", IMAGE, "--label", "ph-intercept-test=l4-image", str(ROOT)],
                   check=True, capture_output=True)
    golden = vmlib.ensure_golden(work, PRELOAD)
    m = vmlib.VM(golden, work, snapshot=True).boot()
    try:
        m.put(Path(__file__).parent / "probe.py", "/home/lab/probe.py")
        m.pipe_image(IMAGE, "docker load -q")
        m.sh(f"docker save {IMAGE} | podman load -q && docker save {IMAGE} | sudo podman load -q", timeout=300)
        m.sh("python3 probe.py blockers", timeout=300)
        newer.build(IMAGE, NEW)
        m.pipe_image(NEW, "docker load -q")
        m.pipe_image("registry:3", "docker load -q")
        m.sh(REGISTRY_SETUP, timeout=300)
        yield m
    finally:
        m.stop()
        subprocess.run(["docker", "image", "rm", IMAGE], capture_output=True)
        newer.remove(NEW)


def write(m, path, text):
    m.sh(f"mkdir -p $(dirname {path}) && cat > {path}", input=text)


def probe(m, base, provider):
    r = m.run(f"python3 probe.py check {base} {provider}", timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr


def no_secret(text):
    assert PASSWORD not in text, "the password reached the log"


# ── Compose: the Quick Start file, edited the way the README tells a user to ──

def compose_for(provider: str) -> str:
    t = (ROOT / "compose.yaml").read_text()
    steps = [("image: ghcr.io/m00grin/ph-intercept:latest", f"image: {IMAGE}"),
             ('BLOCKER_URL: "http://CHANGE.ME"', f'BLOCKER_URL: "{URLS[provider]}"')]
    if provider == "blocky":
        steps += [(re.search(r"\n *BLOCKER_PASSWORD: .*", t).group(0), ""),
                  ("# - /path/to/blocky/logs:/blocky-logs:ro", "- /srv/l4/blocky-logs:/blocky-logs:ro")]
    for old, new in steps:
        assert old in t, f"compose.yaml no longer has {old!r}"
        t = t.replace(old, new)
    return t


RUNTIMES = {
    "docker": ("docker compose -p l4 up -d --wait --wait-timeout 120", "docker compose -p l4 down -v", "docker"),
    "podman-rootful": ("sudo podman-compose -p l4 up -d", "sudo podman-compose -p l4 down -v", "sudo podman"),
    "podman-rootless": ("podman-compose -p l4 up -d", "podman-compose -p l4 down -v", "podman"),
}
COMPOSE_CASES = [("docker", "pihole"), ("docker", "blocky"), ("podman-rootful", "pihole"),
                 ("podman-rootless", "pihole"), ("podman-rootless", "blocky")]


@pytest.mark.parametrize("runtime,provider", COMPOSE_CASES, ids=[f"{r}-{p}" for r, p in COMPOSE_CASES])
def test_compose(vm, runtime, provider):
    up, down, cli = RUNTIMES[runtime]
    d = f"/home/lab/{runtime}-{provider}"
    write(vm, f"{d}/compose.yaml", compose_for(provider))
    write(vm, f"{d}/.env", f"BLOCKER_PASSWORD={PASSWORD}\n" if provider == "pihole" else "")
    vm.sh(f"mkdir -p {d}/bg")
    try:
        vm.sh(f"cd {d} && {up}", timeout=300)
        probe(vm, "http://127.0.0.1:4653", provider)
        assert vm.sh(f"{cli} inspect -f '{{{{.HostConfig.ReadonlyRootfs}}}}' ph-intercept").strip() == "true"
        if cli == "docker":
            assert "ALL" in vm.sh("docker inspect -f '{{.HostConfig.CapDrop}}' ph-intercept").upper()
        else:   # Podman spells out each dropped capability, so check what's left instead
            assert vm.sh(f"{cli} inspect -f '{{{{.EffectiveCaps}}}}' ph-intercept").strip() in ("[]", "<nil>", "")
        if cli == "docker":
            assert vm.sh("docker inspect -f '{{.State.Health.Status}}' ph-intercept").strip() == "healthy"
        else:
            vm.sh(f"{cli} healthcheck run ph-intercept")
        logs = vm.sh(f"{cli} logs ph-intercept 2>&1")
        assert f"P1  {NAMES[provider]}" in logs and "not started" not in logs, logs
        no_secret(logs)
    finally:
        vm.sh(f"cd {d} && {down}", check=False, timeout=180)



def blocky_compose() -> str:
    """docs/setup/blocky-compose.yaml, edited the way the Blocky page says."""
    t = (ROOT / "docs/setup/blocky-compose.yaml").read_text()
    for old, new in (("image: ghcr.io/m00grin/ph-intercept:latest", f"image: {IMAGE}"),
                     ('BLOCKER_URL: "http://CHANGE.ME:4000"', f'BLOCKER_URL: "{URLS["blocky"]}"'),
                     ("- /path/to/blocky/logs:/blocky-logs:ro", "- /srv/l4/blocky-logs:/blocky-logs:ro")):
        assert old in t, f"the Blocky compose no longer has {old!r}"
        t = t.replace(old, new)
    return t


@pytest.mark.parametrize("runtime", ["docker", "podman-rootless"])
def test_blocky_compose(vm, runtime):
    up, down, cli = RUNTIMES[runtime]
    d = f"/home/lab/{runtime}-blocky-own"
    write(vm, f"{d}/compose.yaml", blocky_compose())   # no .env: Blocky has no password
    vm.sh(f"mkdir -p {d}/bg")
    try:
        vm.sh(f"cd {d} && {up}", timeout=300)
        probe(vm, "http://127.0.0.1:4683", "blocky")   # its own port
        assert vm.run("curl -fs -o /dev/null http://127.0.0.1:4653/").returncode != 0, "also on 4653"
        assert vm.sh(f"{cli} inspect -f '{{{{.HostConfig.ReadonlyRootfs}}}}' ph-intercept").strip() == "true"
        logs = vm.sh(f"{cli} logs ph-intercept 2>&1")
        assert "P1  Blocky" in logs and "not started" not in logs, logs
    finally:
        vm.sh(f"cd {d} && {down}", check=False, timeout=180)

# ── Quadlet: the README's unit and secret command, under the lab user's systemd ──

def quadlet_unit() -> str:
    readme = (ROOT / "docs/install/podman.md").read_text()
    block = re.search(r"ph-intercept\.container`.*?```ini\n(.*?)```", readme, re.S)
    assert block, "README no longer has the Quadlet unit"
    unit = block.group(1)
    for old, new in (("Image=quay.io/m00grin/ph-intercept:latest", f"Image=docker.io/library/{IMAGE}"),
                     ("Environment=BLOCKER_URL=http://CHANGE.ME", f"Environment=BLOCKER_URL={URLS['pihole']}")):
        assert old in unit, f"the README's Quadlet unit no longer has {old!r}"
        unit = unit.replace(old, new)
    return unit


def test_quadlet_rootless(vm):
    readme = (ROOT / "docs/install/podman.md").read_text()
    assert "podman secret create ph-intercept-password -" in readme
    env = "export XDG_RUNTIME_DIR=/run/user/1000;"
    write(vm, "/home/lab/.config/containers/systemd/ph-intercept.container", quadlet_unit())
    try:
        vm.sh("printf '%s' \"$PW\" | podman secret create ph-intercept-password -".replace("$PW", PASSWORD))
        vm.sh(f"{env} systemctl --user daemon-reload && systemctl --user start ph-intercept", timeout=180)
        assert vm.sh(f"{env} systemctl --user is-active ph-intercept").strip() == "active"
        probe(vm, "http://127.0.0.1:4653", "pihole")
        vm.sh("podman healthcheck run ph-intercept")
        # A restart (as after a reboot or an update) comes back on the same data volume.
        vm.sh(f"{env} systemctl --user restart ph-intercept", timeout=180)
        probe(vm, "http://127.0.0.1:4653", "pihole")
        logs = vm.sh(f"{env} journalctl --user -u ph-intercept --no-pager 2>&1; podman logs ph-intercept 2>&1")
        assert "P1  Pi-hole" in logs and "not started" not in logs, logs
        no_secret(logs)
    finally:
        vm.sh(f"{env} systemctl --user stop ph-intercept; rm -f ~/.config/containers/systemd/ph-intercept.container;"
              f" systemctl --user daemon-reload; podman secret rm ph-intercept-password;"
              f" podman volume rm -f systemd-ph-intercept-data ph-intercept-data", check=False, timeout=120)


# ── Kubernetes: the README's commands, with the manifest as a Kustomize base ──

def blocky_volume(node: str) -> str:
    """The Kubernetes guide's PersistentVolume and claim for Blocky's log folder, for this node."""
    readme = (ROOT / "docs/install/kubernetes.md").read_text()
    m = re.search(r"\*\*Blocky:\*\*.*?```yaml\n(.*?)^ *```", readme, re.S | re.M)
    assert m, "the Kubernetes guide no longer has the Blocky volume"
    text = "\n".join(l[2:] if l.startswith("  ") else l for l in m.group(1).splitlines()) + "\n"
    for old, new in (("/path/to/blocky/logs", "/srv/l4/blocky-logs"), ("values: [CHANGE.ME]", f"values: [{node}]")):
        assert old in text, f"the guide's Blocky volume no longer has {old!r}"
        text = text.replace(old, new)
    return text


def blocky_entries() -> tuple[str, str]:
    """The volume and volumeMount the guide says to add, as written there."""
    readme = (ROOT / "docs/install/kubernetes.md").read_text()
    m = re.search(r"Then add `(\{name: blocky-logs, persistentVolumeClaim:[^`]+\})` to the Deployment's `volumes` and "
                  r"`(\{name: blocky-logs, mountPath:[^`]+\})` to its `volumeMounts`", readme)
    assert m, "the Kubernetes guide's Blocky volume lines changed"
    return m.group(1), m.group(2)


def overlay(provider: str) -> str:
    patches = [f"""- op: replace
          path: /spec/template/spec/containers/0/env/0/value
          value: {URLS[provider]}"""]
    resources = "  - ../base\n"
    if provider == "blocky":
        volume, mount = blocky_entries()
        patches += ["""- op: remove
          path: /spec/template/spec/containers/0/env/1""",
                    f"""- op: add
          path: /spec/template/spec/volumes/-
          value: {volume}""",
                    f"""- op: add
          path: /spec/template/spec/containers/0/volumeMounts/-
          value: {mount}"""]
        resources += "  - blocky-volume.yaml\n"
    body = "\n        ".join(patches)
    return f"""resources:
{resources}images:
  - name: ghcr.io/m00grin/ph-intercept
    newName: docker.io/library/ph-intercept-test
    newTag: l4
patches:
  - target: {{kind: Deployment, name: ph-intercept}}
    patch: |
        {body}
"""


CLUSTERS = {
    "kind": ("printf 'kind: Cluster\\napiVersion: kind.x-k8s.io/v1alpha4\\nnodes:\\n- role: control-plane\\n"
             "  extraMounts:\\n  - {hostPath: /srv/l4/blocky-logs, containerPath: /srv/l4/blocky-logs}\\n' > kind.yaml"
             f" && export KIND_EXPERIMENTAL_PROVIDER=docker && kind create cluster --name l4 --config kind.yaml --wait 180s && kind load docker-image {IMAGE} --name l4",
             "KIND_EXPERIMENTAL_PROVIDER=docker kind delete cluster --name l4", "kubectl --context kind-l4"),
    "k3s": ("sudo systemctl start k3s && for i in $(seq 90); do sudo k3s kubectl get nodes 2>/dev/null | grep -q ' Ready'"
            f" && break; sleep 2; done && docker save {IMAGE} | sudo k3s ctr images import -",
            "sudo systemctl stop k3s", "kubectl --kubeconfig /etc/rancher/k3s/k3s.yaml"),
}
K8S_CASES = [("kind", "pihole"), ("k3s", "pihole"), ("k3s", "blocky")]


@pytest.fixture(scope="module")
def clusters(vm):
    up = {}
    yield lambda name: up.setdefault(name, vm.sh(CLUSTERS[name][0], timeout=600) or True)
    for name in up:
        vm.sh(CLUSTERS[name][1], check=False, timeout=180)


@pytest.mark.parametrize("cluster,provider", K8S_CASES, ids=[f"{c}-{p}" for c, p in K8S_CASES])
def test_kubernetes(vm, clusters, cluster, provider):
    clusters(cluster)
    kc = CLUSTERS[cluster][2]
    d = f"/home/lab/k8s-{cluster}-{provider}"
    write(vm, f"{d}/base/ph-intercept.yaml", (ROOT / "kubernetes" / "ph-intercept.yaml").read_text())
    write(vm, f"{d}/base/kustomization.yaml", (ROOT / "kubernetes" / "kustomization.yaml").read_text())
    write(vm, f"{d}/overlay/kustomization.yaml", overlay(provider))
    if provider == "blocky":
        node = vm.sh(f"{kc} get nodes -o jsonpath='{{.items[0].metadata.name}}'").strip()
        write(vm, f"{d}/overlay/blocky-volume.yaml", blocky_volume(node))
        owner = vm.sh("stat -c '%u:%g %a' /srv/l4/blocky-logs")
    try:
        vm.sh(f"{kc} create namespace ph-intercept --save-config")
        if provider != "blocky":
            vm.sh(f"printf '%s' '{PASSWORD}' | {kc} -n ph-intercept create secret generic ph-intercept"
                  " --from-file=BLOCKER_PASSWORD=/dev/stdin")
        r = vm.run(f"{kc} apply -k {d}/overlay")
        assert r.returncode == 0, r.stderr
        assert "Warning" not in r.stderr, r.stderr   # passes restricted Pod Security as is, Blocky too
        r = vm.run(f"{kc} -n ph-intercept rollout status deploy/ph-intercept --timeout=180s", timeout=200)
        assert r.returncode == 0, vm.sh(f"{kc} -n ph-intercept describe pods; {kc} -n ph-intercept get events", check=False)
        r = vm.run(f"{kc} -n ph-intercept port-forward svc/ph-intercept 14653:4653 >/tmp/pf.log 2>&1 & pf=$!; sleep 3;"
                   f" python3 probe.py check http://127.0.0.1:14653 {provider}; rc=$?; kill $pf; exit $rc", timeout=240)
        assert r.returncode == 0, r.stdout + r.stderr
        logs = vm.sh(f"{kc} -n ph-intercept logs deploy/ph-intercept")
        assert f"P1  {NAMES[provider]}" in logs and "not started" not in logs, logs
        no_secret(logs)
        ns = vm.sh(f"{kc} get namespace ph-intercept -o jsonpath='{{.metadata.labels.pod-security\\.kubernetes\\.io/enforce}}'")
        assert ns.strip() == "restricted", ns
        if provider == "blocky":
            assert vm.sh("stat -c '%u:%g %a' /srv/l4/blocky-logs") == owner, "Kubernetes changed the log folder's ownership"
            r = vm.run(f"{kc} -n ph-intercept exec deploy/ph-intercept -- touch /blocky-logs/x")
            assert r.returncode != 0, "the Blocky log folder is writable from the pod"
    finally:
        vm.sh(f"{kc} delete namespace ph-intercept --wait=true --timeout=120s", check=False, timeout=150)
        vm.sh(f"{kc} delete pv ph-intercept-blocky-logs --ignore-not-found", check=False, timeout=60)


# ── k3s as installed: reaching it through Traefik and ServiceLB, and hostUsers: false ──
# The guide says the live event stream works through Traefik as is, that a LoadBalancer Service
# works, and that hostUsers: false maps the container's user to an unprivileged one on the node.

INGRESS = """apiVersion: networking.k8s.io/v1
kind: Ingress
metadata: {name: ph-intercept, namespace: ph-intercept}
spec:
  ingressClassName: traefik
  rules:
    - http:
        paths:
          - {path: /, pathType: Prefix, backend: {service: {name: ph-intercept, port: {number: 4653}}}}
"""


def test_k3s_traefik_servicelb_hostusers(vm, clusters):
    clusters("k3s")
    kc = CLUSTERS["k3s"][2]
    d = "/home/lab/k8s-k3s-reach"
    write(vm, f"{d}/base/ph-intercept.yaml", (ROOT / "kubernetes" / "ph-intercept.yaml").read_text())
    write(vm, f"{d}/base/kustomization.yaml", (ROOT / "kubernetes" / "kustomization.yaml").read_text())
    write(vm, f"{d}/overlay/kustomization.yaml", overlay("pihole"))
    write(vm, f"{d}/ingress.yaml", INGRESS)
    try:
        vm.sh(f"{kc} create namespace ph-intercept --save-config")
        vm.sh(f"printf '%s' '{PASSWORD}' | {kc} -n ph-intercept create secret generic ph-intercept"
              " --from-file=BLOCKER_PASSWORD=/dev/stdin")
        vm.sh(f"{kc} apply -k {d}/overlay")
        r = vm.run(f"{kc} -n ph-intercept patch deploy ph-intercept --type merge"
                   " -p '{\"spec\":{\"template\":{\"spec\":{\"hostUsers\":false}}}}'")
        assert r.returncode == 0 and "Warning" not in r.stderr, r.stderr   # still restricted
        r = vm.run(f"{kc} -n ph-intercept rollout status deploy/ph-intercept --timeout=180s", timeout=200)
        assert r.returncode == 0, vm.sh(f"{kc} -n ph-intercept describe pods; {kc} -n ph-intercept get events", check=False)
        uid_map = vm.sh(f"{kc} -n ph-intercept exec deploy/ph-intercept -- cat /proc/self/uid_map").split()
        assert uid_map[0] == "0" and uid_map[1] != "0", f"not in a user namespace: {uid_map}"   # host: 0 0 4294967295
        # Traefik, the Ingress the guide names
        vm.sh(f"{kc} apply -f {d}/ingress.yaml")
        r = vm.run("for i in $(seq 60); do curl -fsS -o /dev/null http://127.0.0.1/ && exit 0; sleep 2; done; exit 1", timeout=150)
        assert r.returncode == 0, vm.sh(f"{kc} -n ph-intercept describe ingress", check=False)
        probe(vm, "http://127.0.0.1", "pihole")
        vm.sh(f"{kc} -n ph-intercept delete ingress ph-intercept")
        # ServiceLB, the LoadBalancer k3s ships
        vm.sh(f"{kc} -n ph-intercept patch svc ph-intercept --type merge -p '{{\"spec\":{{\"type\":\"LoadBalancer\"}}}}'")
        ip = vm.sh(f"for i in $(seq 60); do ip=$({kc} -n ph-intercept get svc ph-intercept"
                   " -o jsonpath='{.status.loadBalancer.ingress[0].ip}'); [ -n \"$ip\" ] && echo $ip && exit 0; sleep 2; done; exit 1",
                   timeout=150).split()[-1]
        r = vm.run(f"for i in $(seq 60); do curl -fsS -o /dev/null http://{ip}:4653/ && exit 0; sleep 2; done; exit 1", timeout=150)
        assert r.returncode == 0, vm.sh(f"{kc} -n kube-system get pods -o wide", check=False)
        probe(vm, f"http://{ip}:4653", "pihole")
        no_secret(vm.sh(f"{kc} -n ph-intercept logs deploy/ph-intercept"))
    finally:
        vm.sh(f"{kc} delete namespace ph-intercept --wait=true --timeout=120s", check=False, timeout=150)


# ── Updating, the way each guide says ──

def podman_update_steps():
    readme = (ROOT / "docs/install/podman.md").read_text()
    m = re.search(r"\*\*Updating:\*\* with compose, `([^`]+)`\. With Quadlet, `([^`]+)`", readme)
    assert m, "the Podman guide's Updating line changed"
    return m.group(1), m.group(2).replace("quay.io/", f"{REG}/")


@pytest.mark.parametrize("provider", ["podman-compose", "docker-compose"])
def test_podman_compose_update(vm, provider):
    """podman compose as written. This VM has both, so each provider is picked explicitly: podman-compose
    (a Podman-only machine) and Docker Compose (where it is installed too, with the socket the guide names)."""
    compose_update, _ = podman_update_steps()
    readme = (ROOT / "docs/install/podman.md").read_text()
    socket = re.search(r"Podman's socket: run `([^`]+)` once", readme)
    assert socket, "the Podman guide no longer names the socket command"
    env = f"export XDG_RUNTIME_DIR=/run/user/1000 PODMAN_COMPOSE_PROVIDER={provider};"
    if provider == "docker-compose":
        env = f"export XDG_RUNTIME_DIR=/run/user/1000 PODMAN_COMPOSE_PROVIDER=/usr/libexec/docker/cli-plugins/docker-compose;"
        vm.sh(f"{env} {socket.group(1)}", timeout=60)
    d = f"/home/lab/podman-update-{provider}"
    compose = compose_for("pihole").replace(f"image: {IMAGE}", f"image: {REG}/m00grin/ph-intercept:latest")
    write(vm, f"{d}/compose.yaml", compose)
    write(vm, f"{d}/.env", f"BLOCKER_PASSWORD={PASSWORD}\n")
    vm.sh(f"mkdir -p {d}/bg")
    try:
        push(vm, IMAGE)
        vm.sh(f"{env} cd {d} && podman compose up -d", timeout=300)
        probe(vm, "http://127.0.0.1:4653", "pihole")
        vm.sh("podman exec ph-intercept touch /app/data/l4-written")
        push(vm, NEW)
        vm.sh(f"{env} cd {d} && {compose_update}", timeout=300)
        assert vm.sh(f"podman exec ph-intercept cat {newer.MARK}").strip() == "new", "still the old image"
        vm.sh("podman exec ph-intercept test -f /app/data/l4-written")
        assert vm.sh("podman inspect -f '{{.HostConfig.ReadonlyRootfs}}' ph-intercept").strip() == "true"
        probe(vm, "http://127.0.0.1:4653", "pihole")
    finally:
        vm.sh(f"{env} cd {d} && podman compose down -v", check=False, timeout=180)


def test_quadlet_update(vm):
    _, quadlet_update = podman_update_steps()
    env = "export XDG_RUNTIME_DIR=/run/user/1000;"
    unit = quadlet_unit().replace(f"Image=docker.io/library/{IMAGE}", f"Image={REG}/m00grin/ph-intercept:latest")
    write(vm, "/home/lab/.config/containers/systemd/ph-intercept.container", unit)
    try:
        push(vm, IMAGE)
        vm.sh(f"printf '%s' '{PASSWORD}' | podman secret create ph-intercept-password -")
        vm.sh(f"{env} systemctl --user daemon-reload && systemctl --user start ph-intercept", timeout=300)
        probe(vm, "http://127.0.0.1:4653", "pihole")
        vm.sh("podman exec ph-intercept touch /app/data/l4-written")
        push(vm, NEW)
        vm.sh(f"{env} {quadlet_update}", timeout=300)
        assert vm.sh(f"{env} systemctl --user is-active ph-intercept").strip() == "active"
        assert vm.sh(f"podman exec ph-intercept cat {newer.MARK}").strip() == "new", "still the old image"
        vm.sh("podman exec ph-intercept test -f /app/data/l4-written")
        probe(vm, "http://127.0.0.1:4653", "pihole")
        vm.sh("podman healthcheck run ph-intercept")
    finally:
        vm.sh(f"{env} systemctl --user stop ph-intercept; rm -f ~/.config/containers/systemd/ph-intercept.container;"
              f" systemctl --user daemon-reload; podman secret rm ph-intercept-password;"
              f" podman volume rm -f systemd-ph-intercept-data ph-intercept-data", check=False, timeout=120)


def test_kubernetes_update(vm, clusters):
    readme = (ROOT / "docs/install/kubernetes.md").read_text()
    assert re.search(r"\*\*Updating:\*\*.*change `\?ref=` to the new tag.*`kubectl apply -f ph-intercept\.yaml`", readme), \
        "the Kubernetes guide's Updating line changed"
    clusters("k3s")
    kc = CLUSTERS["k3s"][2]
    vm.sh(f"docker save {NEW} | sudo k3s ctr images import -", timeout=300)
    d = "/home/lab/k8s-update"
    write(vm, f"{d}/base/ph-intercept.yaml", (ROOT / "kubernetes" / "ph-intercept.yaml").read_text())
    write(vm, f"{d}/base/kustomization.yaml", (ROOT / "kubernetes" / "kustomization.yaml").read_text())
    write(vm, f"{d}/overlay/kustomization.yaml", overlay("pihole"))
    try:
        vm.sh(f"{kc} create namespace ph-intercept --save-config")
        vm.sh(f"printf '%s' '{PASSWORD}' | {kc} -n ph-intercept create secret generic ph-intercept"
              " --from-file=BLOCKER_PASSWORD=/dev/stdin")
        vm.sh(f"{kc} apply -k {d}/overlay && {kc} -n ph-intercept rollout status deploy/ph-intercept --timeout=180s", timeout=220)
        vm.sh(f"{kc} -n ph-intercept exec deploy/ph-intercept -- touch /app/data/l4-written")
        # The next release's manifest: the same, with the newer image.
        write(vm, f"{d}/overlay/kustomization.yaml", overlay("pihole").replace("newTag: l4\n", "newTag: l4-new\n"))
        r = vm.run(f"{kc} apply -k {d}/overlay && {kc} -n ph-intercept rollout status deploy/ph-intercept --timeout=180s", timeout=220)
        assert r.returncode == 0, r.stderr + vm.sh(f"{kc} -n ph-intercept get events", check=False)
        assert vm.sh(f"{kc} -n ph-intercept exec deploy/ph-intercept -- cat {newer.MARK}").strip() == "new", "still the old image"
        vm.sh(f"{kc} -n ph-intercept exec deploy/ph-intercept -- test -f /app/data/l4-written")
        r = vm.run(f"{kc} -n ph-intercept port-forward svc/ph-intercept 14653:4653 >/tmp/pf.log 2>&1 & pf=$!; sleep 3;"
                   " python3 probe.py check http://127.0.0.1:14653 pihole; rc=$?; kill $pf; exit $rc", timeout=240)
        assert r.returncode == 0, r.stdout + r.stderr
    finally:
        vm.sh(f"{kc} delete namespace ph-intercept --wait=true --timeout=120s", check=False, timeout=150)


# ── Podman: Blocky under Quadlet, and the compose coming back after a real reboot (keep these last:
# the reboot stops the clusters and the test ad-blockers) ──

def test_quadlet_blocky(vm):
    readme = (ROOT / "docs/install/podman.md").read_text()
    m = re.search(r"\*\*Blocky\*\*.*?leave out the `Secret=` and `BLOCKER_PASSWORD_FILE` lines.*?```ini\n(Volume=[^\n]+)\n```", readme, re.S)
    assert m, "the Podman guide's Quadlet Blocky step changed"
    unit = "\n".join(l for l in quadlet_unit().splitlines()
                     if not l.startswith("Secret=") and "BLOCKER_PASSWORD_FILE" not in l)
    unit = unit.replace(f"Environment=BLOCKER_URL={URLS['pihole']}", f"Environment=BLOCKER_URL={URLS['blocky']}")
    unit = unit.replace("Volume=ph-intercept-data:/app/data",
                        "Volume=ph-intercept-data:/app/data\n" + m.group(1).replace("/path/to/blocky/logs", "/srv/l4/blocky-logs"))
    assert "password" not in unit.lower()
    env = "export XDG_RUNTIME_DIR=/run/user/1000;"
    write(vm, "/home/lab/.config/containers/systemd/ph-intercept.container", unit)
    try:
        vm.sh(f"{env} systemctl --user daemon-reload && systemctl --user start ph-intercept", timeout=180)
        probe(vm, "http://127.0.0.1:4653", "blocky")
        logs = vm.sh("podman logs ph-intercept 2>&1")
        assert "P1  Blocky" in logs and "not started" not in logs, logs
    finally:
        vm.sh(f"{env} systemctl --user stop ph-intercept; rm -f ~/.config/containers/systemd/ph-intercept.container;"
              " systemctl --user daemon-reload; podman volume rm -f systemd-ph-intercept-data", check=False, timeout=120)


def test_podman_compose_comes_back_after_reboot(vm):
    readme = (ROOT / "docs/install/podman.md").read_text()
    assert "change `restart: unless-stopped` to `restart: always` in the compose" in readme \
        and "run `systemctl --user enable podman-restart.service` once" in readme, "the Podman guide's reboot step changed"
    d = "/home/lab/podman-reboot"
    compose = compose_for("pihole")
    assert "restart: unless-stopped" in compose
    write(vm, f"{d}/compose.yaml", compose.replace("restart: unless-stopped", "restart: always"))
    write(vm, f"{d}/.env", f"BLOCKER_PASSWORD={PASSWORD}\n")
    vm.sh(f"mkdir -p {d}/bg")
    env = "export XDG_RUNTIME_DIR=/run/user/1000;"
    vm.sh(f"cd {d} && podman-compose -p l4 up -d", timeout=300)
    vm.sh(f"{env} systemctl --user enable podman-restart.service")
    vm.reboot()
    # The test Pi-hole and its "LAN" address don't survive a reboot; put them back. (The test Blocky's
    # config lived in the VM's /tmp, which the reboot cleared; nothing after this test uses it.)
    vm.sh("sudo ip link add l4lan type dummy 2>/dev/null; sudo ip addr add 10.77.0.1/32 dev l4lan 2>/dev/null;"
          " sudo ip link set l4lan up; docker start l4-pihole >/dev/null", timeout=120)
    assert vm.sh("podman inspect -f '{{.State.Running}}' ph-intercept").strip() == "true", "not started at boot"
    # The restarted test Pi-hole takes a while to answer; wait until ph-intercept sees it before probing.
    vm.sh("python3 -c \"import json,time,urllib.request as u\n"
          "for _ in range(120):\n"
          "    try:\n"
          "        if 'blocking' in json.load(u.urlopen('http://127.0.0.1:4653/api/pihole/stats', timeout=2)): break\n"
          "    except Exception: pass\n"
          "    time.sleep(1)\n"
          "else: raise SystemExit('ph-intercept never saw the restarted Pi-hole')\"", timeout=180)
    probe(vm, "http://127.0.0.1:4653", "pihole")


def test_runtime_versions_match_what_the_docs_claim(vm):
    """The Podman guide and README say "Tested on Podman X"; X lives in tests/upstream.json (test_version_claims)."""
    import json
    pinned = json.loads((ROOT / "tests" / "upstream.json").read_text())["_pinned"]
    podman = re.search(r"(\d+\.\d+)\.", vm.sh("podman --version")).group(1)
    assert podman == pinned["podman"], f"the L4 VM runs Podman {podman}; upstream.json and the docs say {pinned['podman']}"
