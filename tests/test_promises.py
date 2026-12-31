"""L0: every recipe for running ph-intercept keeps the same promises (tests/promises.yaml).

Each reader below turns one recipe format into the same set of facts: what the recipe
actually does, with the runtime's own default where the recipe says nothing. The facts are
compared with the promises; a difference passes only when the recipe lists it under
`exempt` with a reason, and an exemption whose difference is gone fails as stale.
"""

import json
import os
import re
import shlex
from pathlib import Path
from xml.etree import ElementTree

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = yaml.safe_load((ROOT / "tests" / "promises.yaml").read_text())
PROMISES = SPEC["promises"]
README = (ROOT / "README.md").read_text()
# The install guides hold the recipe blocks; the README links each one from its Other platforms table.
INSTALL = {p.stem: p.read_text() for p in sorted((ROOT / "docs" / "install").glob("*.md"))}
RECIPES = "\n".join(INSTALL.values())
IMAGE_USER = int(re.search(r"^USER (\d+)$", (ROOT / "Dockerfile").read_text(), re.M).group(1))
PODMAN_HEALTH_DEFAULTS = {"interval": 30, "timeout": 30, "start_period": 0, "retries": 3}


def seconds(v):
    if v is None:
        return None
    m = re.fullmatch(r"(\d+)(ms|s|m|h)?", str(v).strip())
    n, unit = int(m.group(1)), m.group(2) or "s"
    return n / 1000 if unit == "ms" else n * {"s": 1, "m": 60, "h": 3600}[unit]


def megabytes(v):
    if v is None:
        return None
    m = re.fullmatch(r"(\d+)\s*([kmg]i?b?)?", str(v).strip(), re.I)
    n, unit = int(m.group(1)), (m.group(2) or "b").lower()[0]
    return {"b": n / 2**20, "k": n / 1024, "m": n, "g": n * 1024}[unit]


def number(v):
    return None if v is None else float(v)


def url_of(cmd):
    m = re.search(r"https?://\S+", cmd if isinstance(cmd, str) else " ".join(cmd))
    return m.group(0) if m else None


def health(url, interval, timeout, start_period, retries):
    return {"url": url, "interval": seconds(interval), "timeout": seconds(timeout),
            "start_period": seconds(start_period), "retries": None if retries is None else int(retries)}


def flags(args):
    """--key=value and bare --key flags from a docker/podman argument list."""
    out = {}
    for a in args:
        if a.startswith("--"):
            k, _, v = a[2:].partition("=")
            out.setdefault(k, []).append(v)
    return out


def from_run_flags(f, image, port, data, secrets_as_files, log_rotation, runtime_health=None):
    hc = None
    if "health-cmd" in f:
        d = runtime_health or {}
        hc = health(url_of(f["health-cmd"][0]),
                    f.get("health-interval", [d.get("interval")])[0], f.get("health-timeout", [d.get("timeout")])[0],
                    f.get("health-start-period", [d.get("start_period")])[0], f.get("health-retries", [d.get("retries")])[0])
    return {
        "image": image, "port": port, "user": int(f["user"][0]) if "user" in f else IMAGE_USER,
        "read_only": "read-only" in f, "cap_drop_all": [v.lower() for v in f.get("cap-drop", [])] == ["all"],
        "no_new_privileges": any("no-new-privileges" in v for v in f.get("security-opt", [])),
        "memory_mb": megabytes(f.get("memory", [None])[0]), "cpus": number(f.get("cpus", [None])[0]),
        "pids": number(f.get("pids-limit", [None])[0]), "healthcheck": hc, "data_volume": data,
        "secrets_as_files": secrets_as_files, "log_rotation": log_rotation,
    }


# ── Readers, one per recipe format ───────────────────────────────────────────

def read_dockerfile(_src):
    text = (ROOT / "Dockerfile").read_text()
    line = re.search(r"HEALTHCHECK (.*?)\\\n\s*CMD (\[[^\n]*\])", text, re.S)
    o = dict(re.findall(r"--([a-z-]+)=(\S+)", line.group(1)))
    return {"image": None, "port": int(re.search(r"^EXPOSE (\d+)$", text, re.M).group(1)), "user": IMAGE_USER,
            "healthcheck": health(url_of(json.loads(line.group(2))), o["interval"], o["timeout"], o["start-period"], o["retries"])}


def read_compose(src):
    svc = yaml.safe_load((ROOT / src).read_text())["services"]["ph-intercept"]
    lim = svc.get("deploy", {}).get("resources", {}).get("limits", {})
    ports = [p["target"] if isinstance(p, dict) else int(str(p).rsplit(":", 1)[-1]) for p in svc.get("ports", [])]
    mounts = [v["target"] if isinstance(v, dict) else v.split(":")[1] for v in svc.get("volumes", [])]
    hc = svc.get("healthcheck")
    env = svc.get("environment", {})
    log = svc.get("logging", {})
    return {
        "image": svc["image"], "port": ports[0] if len(ports) == 1 else ports,
        "user": int(svc["user"]) if "user" in svc else IMAGE_USER,
        "read_only": svc.get("read_only", False) is True, "cap_drop_all": svc.get("cap_drop") == ["ALL"],
        "no_new_privileges": any(str(o).replace(" ", "") == "no-new-privileges:true" for o in svc.get("security_opt", [])),
        "memory_mb": megabytes(lim.get("memory")), "cpus": number(lim.get("cpus")), "pids": number(lim.get("pids")),
        "healthcheck": health(url_of(hc["test"]), hc.get("interval"), hc.get("timeout"), hc.get("start_period"),
                              hc.get("retries")) if hc else None,
        "data_volume": "/app/data" in mounts,
        "secrets_as_files": bool(env) and not any(re.search(r"PASSWORD$|TOKEN$|TOTP$", k) for k in env),
        "log_rotation": log.get("driver") in ("json-file", "local") and "max-size" in log.get("options", {}),
    }


def read_unraid(src):
    root = ElementTree.parse(Path(src).expanduser()).getroot()
    cfg = root.findall("Config")
    f = flags(shlex.split(root.findtext("ExtraParams") or ""))
    port = [int(c.get("Target")) for c in cfg if c.get("Type") == "Port"]
    paths = [c.get("Target") for c in cfg if c.get("Type") == "Path"]
    return from_run_flags(f, root.findtext("Repository"), port[0] if len(port) == 1 else port,
                          "/app/data" in paths, False, None)


def readme_block(lang, must_contain):
    blocks = [b for b in re.findall(rf"^ *```{lang}\n(.*?)^ *```$", RECIPES, re.S | re.M) if must_contain in b]
    assert len(blocks) == 1, f"expected one ```{lang} block containing {must_contain!r}, found {len(blocks)}"
    return blocks[0]


def read_quadlet(_src):
    keys = {}
    for line in readme_block("ini", "[Container]").splitlines():
        if "=" in line and not line.startswith(("[", "#")):
            k, v = line.split("=", 1)
            keys.setdefault(k.strip(), []).append(v.strip())
    one = lambda k: keys.get(k, [None])[0]
    podman = flags(shlex.split(" ".join(keys.get("PodmanArgs", []))))
    hc = None
    if one("HealthCmd"):
        d = PODMAN_HEALTH_DEFAULTS
        hc = health(url_of(one("HealthCmd")), one("HealthInterval") or d["interval"], one("HealthTimeout") or d["timeout"],
                    one("HealthStartPeriod") or d["start_period"], one("HealthRetries") or d["retries"])
    secrets = keys.get("Secret", [])
    return {
        "image": one("Image"), "port": int(one("PublishPort").rsplit(":", 1)[-1]),
        "user": int(one("User")) if one("User") else IMAGE_USER,
        "read_only": one("ReadOnly") == "true", "cap_drop_all": (one("DropCapability") or "").lower() == "all",
        "no_new_privileges": one("NoNewPrivileges") == "true",
        "memory_mb": megabytes(one("Memory") or podman.get("memory", [None])[0]),
        "cpus": number(podman.get("cpus", [None])[0]), "pids": number(one("PidsLimit")), "healthcheck": hc,
        "data_volume": any(v.split(":")[1] == "/app/data" for v in keys.get("Volume", [])),
        "secrets_as_files": bool(secrets) and all("type=env" not in s for s in secrets)
        and not any(re.search(r"(PASSWORD|TOKEN)=", e) for e in keys.get("Environment", [])),
        "log_rotation": None,
    }


def read_kubernetes(src):
    docs = {d["kind"]: d for d in yaml.safe_load_all((ROOT / src).read_text())}
    pod = docs["Deployment"]["spec"]["template"]["spec"]
    (c,) = pod["containers"]
    sc, psc = c.get("securityContext", {}), pod.get("securityContext", {})
    lim = c.get("resources", {}).get("limits", {})
    live = c.get("livenessProbe", {})
    probe = live.get("httpGet", {})
    named = {p["name"]: p["containerPort"] for p in c.get("ports", [])}
    port = named.get(probe.get("port"), probe.get("port"))
    env = {e["name"] for e in c.get("env", [])}
    return {
        "image": c["image"], "port": c["ports"][0]["containerPort"],
        "user": sc.get("runAsUser", psc.get("runAsUser", IMAGE_USER)),
        "read_only": sc.get("readOnlyRootFilesystem") is True, "cap_drop_all": sc.get("capabilities", {}).get("drop") == ["ALL"],
        "no_new_privileges": sc.get("allowPrivilegeEscalation") is False, "memory_mb": megabytes(lim.get("memory")),
        "cpus": number(lim.get("cpu")), "pids": None,
        "healthcheck": health(f"http://127.0.0.1:{port}{probe.get('path')}", live.get("periodSeconds"),
                              live.get("timeoutSeconds"), None, live.get("failureThreshold")) if probe else None,
        "data_volume": any(m["mountPath"] == "/app/data" for m in c.get("volumeMounts", [])),
        "secrets_as_files": any(n.endswith("_FILE") for n in env) and not any(re.search(r"PASSWORD$|TOKEN$", n) for n in env),
        "log_rotation": None,
    }


def read_nixos(_src):
    nix = readme_block("nix", "oci-containers")
    strings = lambda key: re.findall(r'"((?:[^"\\]|\\.)*)"', re.search(rf"^\s*{key} = \[(.*?)\];", nix, re.S | re.M).group(1))
    env = re.findall(r"^\s*([A-Z0-9_]+) =", re.search(r"environment = \{(.*?)\};", nix, re.S).group(1), re.M)
    f = flags(strings("extraOptions"))
    facts = from_run_flags(f, re.search(r'^\s*image = "([^"]+)";', nix, re.M).group(1),
                           int(strings("ports")[0].rsplit(":", 1)[-1]),
                           any(v.split(":")[1] == "/app/data" for v in strings("volumes")),
                           any(n.endswith("_FILE") for n in env) and not any(re.search(r"PASSWORD$|TOKEN$", n) for n in env),
                           None, PODMAN_HEALTH_DEFAULTS)
    return facts


def read_incus(_src):
    lines = readme_block("bash", "incus create").replace("\\\n", " ").splitlines()
    cmds = [shlex.split(l) for l in (l.strip() for l in lines) if l.startswith("incus ")]
    create = next(c for c in cmds if c[:2] == ["incus", "create"])
    conf = dict(a.split("=", 1) for a in (create[i + 1] for i, a in enumerate(create) if a == "-c"))
    for c in cmds:   # later `incus config set NAME key=value` lines win
        if c[:3] == ["incus", "config", "set"]:
            conf.update(a.split("=", 1) for a in c[4:])
    raw = {}
    for line in re.sub(r"^\$\(printf '(.*)'\)$", r"\1", conf.get("raw.lxc", "")).split("\\n"):
        if "=" in line:
            k, v = (x.strip() for x in line.split("=", 1))
            raw[k] = v
    devices = [dict(a.split("=", 1) for a in c[7:] if "=" in a) | {"type": c[6]}
               for c in cmds if c[:4] == ["incus", "config", "device", "add"]]
    mounted = {d.get("path"): d for d in devices if d["type"] == "disk"}
    env = {k.split(".", 1)[1] for k in conf if k.startswith("environment.")}
    secret_paths = [conf[f"environment.{n}"] for n in env if n.endswith("_FILE")]
    return {
        "image": create[2].split(":", 1)[1], "port": PROMISES["port"], "user": IMAGE_USER,
        "read_only": "ro" in raw.get("lxc.rootfs.options", "").split(","),
        "cap_drop_all": raw.get("lxc.cap.keep") == "none",
        "no_new_privileges": raw.get("lxc.no_new_privs") == "1", "memory_mb": megabytes(conf.get("limits.memory")),
        "cpus": number(conf.get("limits.cpu")), "pids": number(conf.get("limits.processes")), "healthcheck": None,
        "data_volume": "/app/data" in mounted and "pool" in mounted["/app/data"],
        "secrets_as_files": bool(secret_paths) and not any(re.search(r"PASSWORD$|TOKEN$", n) for n in env)
        and all(any(p.startswith(m.rstrip("/") + "/") and d.get("readonly") == "true" for m, d in mounted.items())
                for p in secret_paths),
        "log_rotation": None,
    }


def read_proxmox(_src):
    block = readme_block("bash", "pct create")
    text = "\n".join(l.strip() for l in block.replace("\\\n", " ").splitlines())
    create = shlex.split(next(l for l in text.splitlines() if l.strip().startswith("pct create")))
    opt = {create[i][2:]: create[i + 1] for i, a in enumerate(create) if a.startswith("--") and i + 1 < len(create)}
    conf = dict(l.split(": ", 1) for l in text.splitlines() if l.startswith("lxc."))
    env = dict(v.split("=", 1) for k, v in ((k, v) for k, v in
               ((l.split(": ", 1)) for l in text.splitlines() if l.startswith("lxc.environment.runtime:"))))
    mounts = {dict(x.split("=", 1) for x in v.split(",")[1:]).get("mp"): v for k, v in opt.items() if k.startswith("mp")}
    secret_paths = [v for k, v in env.items() if k.endswith("_FILE")]
    return {
        "image": re.search(r"--reference (\S+)", text).group(1), "port": PROMISES["port"], "user": IMAGE_USER,
        "read_only": False, "cap_drop_all": conf.get("lxc.cap.keep") == "none", "no_new_privileges": False,
        "memory_mb": number(opt.get("memory")) if opt.get("swap") == "0" else None,
        "cpus": number(opt.get("cpulimit")), "pids": number(conf.get("lxc.cgroup2.pids.max")), "healthcheck": None,
        "data_volume": "/app/data" in mounts,
        "secrets_as_files": bool(secret_paths) and not any(re.search(r"PASSWORD$|TOKEN$", k) for k in env)
        and all(any(p.startswith(m.rstrip("/") + "/") and "ro=1" in v for m, v in mounts.items()) for p in secret_paths),
        "log_rotation": None,
    }


READERS = {
    "dockerfile": read_dockerfile, "compose": read_compose, "compose-adguard": read_compose,
    "compose-technitium": read_compose, "casaos": read_compose, "unraid": read_unraid, "quadlet": read_quadlet,
    "kubernetes": read_kubernetes, "nixos": read_nixos, "incus": read_incus, "proxmox": read_proxmox,
}


# ── The comparison ───────────────────────────────────────────────────────────

def expected(promise):
    v = PROMISES[promise]
    if promise in ("memory_mb", "cpus", "pids"):
        return float(v)
    return v


def matches(promise, fact):
    want = expected(promise)
    if promise == "image":
        return fact is None or re.fullmatch(rf"(?:[\w.-]+/)?{re.escape(want)}(?::[\w.-]+)?", fact) is not None
    return fact == want


def problems(name, facts, exempt):
    out = []
    for promise in PROMISES:
        if promise not in facts:
            if promise not in exempt:
                out.append(f"{name}: {promise} isn't read from this recipe and isn't exempt")
            continue
        ok = matches(promise, facts[promise])
        if not ok and promise not in exempt:
            out.append(f"{name}: {promise} is {facts[promise]!r}, promised {expected(promise)!r}")
        elif ok and promise in exempt:
            out.append(f"{name}: {promise} is exempt but already matches; remove the exemption")
    for promise in exempt:
        if promise not in PROMISES:
            out.append(f"{name}: exempts {promise!r}, which isn't a promise")
        elif not str(exempt[promise]).strip():
            out.append(f"{name}: the exemption for {promise} has no reason")
    return out


PARSED = [n for n, r in SPEC["recipes"].items() if n in READERS]


@pytest.mark.parametrize("name", PARSED)
def test_recipe_keeps_the_promises(name):
    source = SPEC["recipes"][name]["source"]
    if source.startswith("~") and not Path(source).expanduser().exists():
        pytest.skip(f"{source} isn't here")
    recipe = SPEC["recipes"][name]
    assert problems(name, READERS[name](recipe["source"]), recipe.get("exempt") or {}) == []


def test_every_recipe_has_a_reader_or_a_reason():
    for name, recipe in SPEC["recipes"].items():
        assert name in READERS or recipe.get("unparsed") or recipe.get("same_as") in READERS, name


def test_every_recipe_in_the_repo_is_listed():
    composes = {str(p.relative_to(ROOT)) for p in ROOT.glob("**/compose.yaml") if not {"tests", "mutants", ".claude"} & set(p.parts)}
    composes |= {str(p.relative_to(ROOT)) for p in ROOT.glob("casaos/*.yml")}
    listed = {r["source"] for r in SPEC["recipes"].values()}
    assert composes <= listed, composes - listed
    assert sorted(p.name for p in (ROOT / "kubernetes").glob("*.yaml")) == ["kustomization.yaml", "ph-intercept.yaml"]
    # Install guides: one Quadlet block, the nix block and its Blocky line (tests/l5/test_nixos.py runs both),
    # one incus create, one pct create, and the TrueNAS steps.
    assert RECIPES.count("[Container]") == 1 and RECIPES.count("```nix") == 2 and RECIPES.count("incus create") == 1
    assert RECIPES.count("pct create") == 1 and "Install via YAML" in INSTALL["truenas"]
    # Every guide is linked from the README's Other platforms table, and every link has a guide.
    table = README.split("### Other platforms")[1].split("\n### ")[0]
    linked = set(re.findall(r"\]\(docs/install/([a-z]+)\.md\)", table))
    assert linked == set(INSTALL) == {"podman", "kubernetes", "truenas", "proxmox", "incus", "nixos"}, (linked, set(INSTALL))


def test_app_code_is_not_the_apps_to_change():
    """Where the root can't be read-only (Proxmox), only ownership stops the app rewriting its code."""
    text = (ROOT / "Dockerfile").read_text()
    copies = re.findall(r"^COPY (.*)$", text, re.M)
    assert copies and all("--chown" not in c and "--chmod=755" in c for c in copies), copies
    assert re.search(r"chown app:app /app/data", text)


def test_no_unreviewed_exemptions():
    open_items = [f"{n}: {p}: {r}" for n, rec in SPEC["recipes"].items()
                  for p, r in (rec.get("exempt") or {}).items() if str(r).startswith("UNREVIEWED")]
    assert open_items == [], "decide each of these, then fix the recipe or write the reason:\n" + "\n".join(open_items)


def lab_items():
    return [f"{n}: {p}: {r}" for n, rec in SPEC["recipes"].items()
            for p, r in (rec.get("exempt") or {}).items() if str(r).startswith("LAB:")]


@pytest.mark.skipif(os.environ.get("PH_RELEASE") != "1", reason="only a release run requires every lab check done")
def test_nothing_waits_on_the_lab_at_release():
    assert lab_items() == [], "check these on the real platform first:\n" + "\n".join(lab_items())


# ── The check catches drift (planted bugs) ───────────────────────────────────

def good_facts():
    return {**read_compose("compose.yaml")}


@pytest.mark.parametrize("promise,bad", [
    ("read_only", False), ("cap_drop_all", False), ("no_new_privileges", False), ("memory_mb", 256.0),
    ("cpus", 2.0), ("pids", None), ("port", 8080), ("user", 0), ("data_volume", False), ("log_rotation", False),
    ("image", "ghcr.io/someone-else/ph-intercept:latest"),
])
def test_drift_is_caught(promise, bad):
    facts = good_facts() | {promise: bad}
    assert any(promise in p for p in problems("planted", facts, {"secrets_as_files": "x"}))


@pytest.mark.parametrize("field,bad", [("timeout", 30), ("interval", 60), ("retries", 1), ("start_period", 0),
                                       ("url", "http://127.0.0.1:4653/")])
def test_healthcheck_drift_is_caught(field, bad):
    facts = good_facts()
    facts["healthcheck"] = facts["healthcheck"] | {field: bad}
    assert any("healthcheck" in p for p in problems("planted", facts, {"secrets_as_files": "x"}))


def test_stale_and_empty_exemptions_are_caught():
    facts = good_facts()
    assert any("already matches" in p for p in problems("planted", facts, {"secrets_as_files": "x", "read_only": "old"}))
    assert any("no reason" in p for p in problems("planted", facts | {"read_only": False}, {"secrets_as_files": "x", "read_only": " "}))
    assert any("isn't a promise" in p for p in problems("planted", facts, {"secrets_as_files": "x", "colour": "x"}))


def test_quadlet_missing_health_timeout_uses_podmans_default():
    assert read_quadlet(None)["healthcheck"]["timeout"] == (seconds(PROMISES["healthcheck"]["timeout"])
                                                            if "HealthTimeout=" in RECIPES else PODMAN_HEALTH_DEFAULTS["timeout"])
