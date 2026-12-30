"""Drift checks for kubernetes/ph-intercept.yaml, the plain Kubernetes manifest.

The manifest restates facts that live elsewhere: the image's port, user, healthcheck,
and data path (Dockerfile, core/multiplayer.py), the compose limits, the setting names
the code reads, and the release version. These fail when one side moves without the
other, the same way the Unraid and CasaOS checks do for their files.
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
K8S = ROOT / "kubernetes"
MANIFEST = K8S / "ph-intercept.yaml"
DOCKERFILE = (ROOT / "Dockerfile").read_text()


@pytest.fixture(scope="module")
def docs():
    return {d["kind"]: d for d in yaml.safe_load_all(MANIFEST.read_text())}


@pytest.fixture(scope="module")
def pod(docs):
    return docs["Deployment"]["spec"]["template"]["spec"]


@pytest.fixture(scope="module")
def ctr(pod):
    assert len(pod["containers"]) == 1
    return pod["containers"][0]


def released_version():
    m = re.search(r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}$", (ROOT / "CHANGELOG.md").read_text(), re.M)
    return m.group(1)


def code_env():
    spec = importlib.util.spec_from_file_location("unraid_check", ROOT / ".github" / "scripts" / "unraid_template_check.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.code_env()


def test_exactly_the_expected_objects(docs):
    assert sorted(docs) == ["Deployment", "Namespace", "PersistentVolumeClaim", "Service"]
    assert len(list(yaml.safe_load_all(MANIFEST.read_text()))) == 4
    for kind, d in docs.items():
        if kind != "Namespace":
            assert d["metadata"]["namespace"] == docs["Namespace"]["metadata"]["name"], kind


def test_kustomization_lists_the_manifest():
    k = yaml.safe_load((K8S / "kustomization.yaml").read_text())
    assert k["resources"] == [MANIFEST.name]


def test_image_is_the_latest_release(ctr):
    assert ctr["image"] == f"ghcr.io/m00grin/ph-intercept:{released_version()}"


def test_readme_kustomize_ref_is_the_latest_release():
    refs = re.findall(r"github\.com/m00grin/ph-intercept//kubernetes\?ref=v([\d.]+)", (ROOT / "docs/install/kubernetes.md").read_text())
    assert refs and set(refs) == {released_version()}


def test_port_matches_dockerfile(ctr, docs):
    expose = int(re.search(r"^EXPOSE (\d+)$", DOCKERFILE, re.M).group(1))
    assert ctr["ports"] == [{"name": "http", "containerPort": expose}]
    svc = docs["Service"]["spec"]
    assert svc["ports"] == [{"name": "http", "port": expose, "targetPort": "http"}]
    assert svc["selector"] == docs["Deployment"]["spec"]["template"]["metadata"]["labels"]
    assert docs["Deployment"]["spec"]["selector"]["matchLabels"] == svc["selector"]


def test_user_matches_dockerfile(pod):
    user = int(re.search(r"^USER (\d+)$", DOCKERFILE, re.M).group(1))
    assert f"adduser -u {user} " in DOCKERFILE
    sc = pod["securityContext"]
    assert (sc["runAsUser"], sc["runAsGroup"], sc["fsGroup"]) == (user, user, user)


def test_probes_match_the_healthcheck(ctr):
    cmd = json.loads(re.search(r"HEALTHCHECK .*?\\\n\s*CMD (\[[^\n]*\])", DOCKERFILE, re.S).group(1))
    url = re.fullmatch(r"http://127\.0\.0\.1:(\d+)(/\S+)", cmd[-1])
    for probe in ("startupProbe", "livenessProbe", "readinessProbe"):
        assert ctr[probe]["httpGet"] == {"path": url.group(2), "port": "http"}, probe
    assert int(url.group(1)) == ctr["ports"][0]["containerPort"]
    opts = dict(re.findall(r"--([a-z-]+)=(\d+)s?", re.search(r"HEALTHCHECK (.*?)\\\n", DOCKERFILE).group(1)))
    live = ctr["livenessProbe"]
    assert (live["periodSeconds"], live["timeoutSeconds"], live["failureThreshold"]) == (
        int(opts["interval"]), int(opts["timeout"]), int(opts["retries"]))
    start = ctr["startupProbe"]
    assert start["periodSeconds"] * start["failureThreshold"] >= int(opts["start-period"])


def test_data_volume_is_where_the_code_writes(ctr, pod, docs):
    session = re.search(r'_SESSION_FILE = Path\("([^"]+)"\)', (ROOT / "core" / "multiplayer.py").read_text()).group(1)
    mounts = {m["name"]: m for m in ctr["volumeMounts"]}
    assert mounts["data"]["mountPath"] == str(Path(session).parent)
    vols = {v["name"]: v for v in pod["volumes"]}
    assert vols["data"]["persistentVolumeClaim"]["claimName"] == docs["PersistentVolumeClaim"]["metadata"]["name"]
    assert docs["PersistentVolumeClaim"]["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert docs["Deployment"]["spec"]["strategy"] == {"type": "Recreate"}
    assert docs["Deployment"]["spec"]["replicas"] == 1


def test_limits_match_compose(ctr):
    limits = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["ph-intercept"]["deploy"]["resources"]["limits"]
    assert limits["memory"] == "128m" and ctr["resources"]["limits"]["memory"] == "128Mi"
    assert ctr["resources"]["limits"]["cpu"] == limits["cpus"]


def test_hardening(pod, ctr, docs):
    labels = docs["Namespace"]["metadata"]["labels"]
    assert labels["pod-security.kubernetes.io/enforce"] == "restricted"
    sc = pod["securityContext"]
    assert sc["runAsNonRoot"] is True and sc["seccompProfile"] == {"type": "RuntimeDefault"}
    assert pod["automountServiceAccountToken"] is False and pod["enableServiceLinks"] is False
    for key in ("hostNetwork", "hostPID", "hostIPC", "hostUsers"):
        assert key not in pod, key
    c = ctr["securityContext"]
    assert c == {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}}
    assert ctr["resources"]["requests"]["memory"] and ctr["resources"]["requests"]["cpu"]


def test_env_names_are_real_settings(ctr, pod):
    known = set(code_env())
    secret_mount = next(m for m in ctr["volumeMounts"] if m["name"] == "secrets")
    assert secret_mount["readOnly"] is True
    secret = next(v for v in pod["volumes"] if v["name"] == "secrets")["secret"]
    assert secret["optional"] is True and secret["defaultMode"] == 0o440
    assert ctr["env"][0] == {"name": "BLOCKER_URL", "value": "http://CHANGE.ME"}
    for e in ctr["env"]:
        name = e["name"]
        if name.endswith("_FILE"):
            base = name[: -len("_FILE")]
            assert base in known and re.search(r"PASSWORD|TOKEN|TOTP", base), name
            assert e["value"] == f"{secret_mount['mountPath']}/{base}", name
        else:
            assert name in known, name
