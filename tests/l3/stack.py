"""L3: real ad-blocker containers, provisioned without a browser, and the traffic sent through them.

Everything a run creates carries the label ph-intercept-test=<run id> and is removed by that
label (containers, then the network) when the run ends, pass or fail. Nothing else is touched."""
import json
import os
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx

HERE = Path(__file__).parent
VERSIONS = json.loads((HERE / "versions.json").read_text())
PASSWORD = "L3-test-Sw0rdfish"   # fake, and recognisable for the secrets canary
ALLOWED = "allowed.l3.test"
BLOCKED = "ads.l3block.zz"   # not .test: Technitium 15 answers special-use names itself, before blocking
LISTED = "list.l3block.zz"   # blocked through a block list (Technitium), not your own blocked zone
ANSWER = "10.9.9.9"


def sh(*args, check=True, capture=True) -> str:
    r = subprocess.run(args, capture_output=capture, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(args)}: {r.stderr.strip() or r.stdout.strip()}")
    return (r.stdout or "").strip()


@dataclass
class Run:
    id: str = field(default_factory=lambda: "l3-" + uuid.uuid4().hex[:8])
    work: Path = None
    containers: list = field(default_factory=list)
    handed_over: list = field(default_factory=list)   # folders chowned to another UID, taken back in cleanup

    @property
    def label(self) -> str:
        return f"ph-intercept-test={self.id}"

    @property
    def net(self) -> str:
        return f"ph-intercept-test-{self.id}"

    def start(self):
        sh("docker", "network", "create", "--label", self.label, self.net)
        return self

    def chown(self, path, owner):
        """Root chown of a host folder through a throwaway container, as a user would with sudo."""
        sh("docker", "run", "--rm", "--user", "0", "--network", "none", "--entrypoint", "chown",
           "-v", f"{path}:/x", f"pihole/pihole:{VERSIONS['pihole']['newest']}", "-R", owner, "/x")

    def cleanup(self):
        for path in self.handed_over:
            self.chown(path, f"{os.getuid()}:{os.getgid()}")
        ids = sh("docker", "ps", "-aq", "--filter", f"label={self.label}", check=False).split()
        if ids:
            sh("docker", "rm", "-f", *ids, check=False)
        nets = sh("docker", "network", "ls", "-q", "--filter", f"label={self.label}", check=False).split()
        if nets:
            sh("docker", "network", "rm", *nets, check=False)
        vols = sh("docker", "volume", "ls", "-q", "--filter", f"label={self.label}", check=False).split()
        if vols:
            sh("docker", "volume", "rm", *vols, check=False)

    def run(self, name, image, *args, env=None, mounts=(), ports=(), cmd=()):
        full = f"{self.id}-{name}"
        argv = ["docker", "run", "-d", "--name", full, "--label", self.label, "--network", self.net,
                "--network-alias", name, "--memory", "512m", "--cpus", "1"]
        for k, v in (env or {}).items():
            argv += ["-e", f"{k}={v}"]
        for m in mounts:
            argv += ["-v", m]
        for p in ports:
            argv += ["-p", f"127.0.0.1::{p}"]
        argv += list(args) + [image, *cmd]
        sh(*argv)
        self.containers.append(full)
        return full

    def port(self, name, inner) -> int:
        out = sh("docker", "port", f"{self.id}-{name}", f"{inner}/tcp")
        return int(out.splitlines()[0].rsplit(":", 1)[1])

    def logs(self, name) -> str:
        r = subprocess.run(["docker", "logs", f"{self.id}-{name}"], capture_output=True, text=True)
        return r.stdout + r.stderr

    def dig(self, server, names, repeat=1):
        """Queries from a throwaway busybox on the run's network; returns once all were sent."""
        script = " ; ".join(f"nslookup {n} {server} >/dev/null 2>&1" for n in names * repeat)
        sh("docker", "run", "--rm", "--label", self.label, "--network", self.net, "busybox:1.37", "sh", "-c",
           script + " ; true")


def wait(fn, timeout=90, every=1.0, what="ready"):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            v = fn()
            if v:
                return v
        except Exception as e:   # noqa: BLE001
            last = e
        time.sleep(every)
    raise TimeoutError(f"not {what} after {timeout} s ({last})")


# ── One ad-blocker each: start, provision, describe how ph-intercept reaches it ──

@dataclass
class Blocker:
    provider: str
    version: str
    name: str
    url: str            # as ph-intercept on the run's network sees it
    api: str            # from the host
    env: dict           # ph-intercept settings for player 1 (BLOCKER_* style)
    mounts: list = field(default_factory=list)


def start_pihole(run: Run, version: str, name: str) -> Blocker:
    run.run(name, f"pihole/pihole:{version}", env={
        "FTLCONF_webserver_api_password": PASSWORD, "FTLCONF_dns_listeningMode": "all",
        "FTLCONF_dns_hosts": f"{ANSWER} {ALLOWED}", "FTLCONF_dns_upstreams": "127.0.0.1#5335",
        "TZ": "UTC"}, ports=(80,))
    api = f"http://127.0.0.1:{run.port(name, 80)}/api"
    wait(lambda: httpx.get(f"{api}/info/login", timeout=2).status_code == 200, what="Pi-hole up")
    sid = httpx.post(f"{api}/auth", json={"password": PASSWORD}, timeout=10).json()["session"]["sid"]
    httpx.post(f"{api}/domains/deny/exact", json={"domain": BLOCKED, "comment": "l3"},
               headers={"X-FTL-SID": sid}, timeout=10).raise_for_status()
    httpx.delete(f"{api}/auth", headers={"X-FTL-SID": sid}, timeout=5)
    return Blocker("pihole", version, name, f"http://{name}", api,
                   {"BLOCKER_URL": f"http://{name}", "BLOCKER_TYPE": "pihole", "BLOCKER_PASSWORD": PASSWORD})


def start_adguard(run: Run, version: str, name: str) -> Blocker:
    # The web UI stays on the setup port, 3000, which is where the compose files point.
    run.run(name, f"adguard/adguardhome:{version}", ports=(3000,))
    web = f"http://127.0.0.1:{run.port(name, 3000)}"
    wait(lambda: httpx.get(f"{web}/control/install/get_addresses", timeout=2).status_code == 200, what="AdGuard up")
    httpx.post(f"{web}/control/install/configure", json={
        "web": {"ip": "0.0.0.0", "port": 3000}, "dns": {"ip": "0.0.0.0", "port": 53},
        "username": "admin", "password": PASSWORD}, timeout=10).raise_for_status()
    api = f"{web}/control"
    auth = ("admin", PASSWORD)
    wait(lambda: httpx.get(f"{api}/status", auth=auth, timeout=2).status_code == 200, what="AdGuard configured")
    if resolver():   # its default is an outside server, which a VPN or a strict network may block
        httpx.post(f"{api}/dns_config", json={"upstream_dns": [resolver()], "bootstrap_dns": [resolver()]}, auth=auth, timeout=30).raise_for_status()
    httpx.post(f"{api}/filtering/set_rules", json={"rules": [f"||{BLOCKED}^"]}, auth=auth, timeout=10).raise_for_status()
    httpx.post(f"{api}/rewrite/add", json={"domain": ALLOWED, "answer": ANSWER}, auth=auth, timeout=10).raise_for_status()
    return Blocker("adguard", version, name, f"http://{name}:3000", api,
                   {"BLOCKER_URL": f"http://{name}:3000", "BLOCKER_TYPE": "adguard",
                    "BLOCKER_USERNAME": "admin", "BLOCKER_PASSWORD": PASSWORD})


def resolver() -> str:
    """This machine's own DNS server. Left alone, Technitium asks the root servers, which many networks block."""
    for path in ("/run/systemd/resolve/resolv.conf", "/etc/resolv.conf"):
        if Path(path).exists():
            for line in Path(path).read_text().splitlines():
                if line.startswith("nameserver") and not line.split()[1].startswith("127."):
                    return line.split()[1]
    return ""


def start_technitium(run: Run, version: str, name: str) -> Blocker:
    run.run(name, f"technitium/dns-server:{version}", env={
        "DNS_SERVER_ADMIN_PASSWORD": PASSWORD, "DNS_SERVER_FORWARDERS": resolver()}, ports=(5380,))
    api = f"http://127.0.0.1:{run.port(name, 5380)}/api"

    def login():
        r = httpx.post(f"{api}/user/login", data={"user": "admin", "pass": PASSWORD, "includeInfo": "false"}, timeout=5).json()
        return r.get("token") if r.get("status") == "ok" else None
    token = wait(login, what="Technitium up")

    def call(path, **params):
        r = httpx.post(f"{api}/{path}", data={"token": token, **params}, timeout=60).json()
        if r.get("status") != "ok":
            raise RuntimeError(f"Technitium {path}: {r}")
        return r
    # The store hands out the build of the app that matches this server version.
    def install():      # from Technitium's own site, which can time out
        try:
            app = next(a for a in call("apps/listStoreApps")["response"]["storeApps"] if a["name"] == "Query Logs (Sqlite)")
            return call("apps/downloadAndInstall", name=app["name"], url=app["url"])
        except (RuntimeError, httpx.HTTPError) as exc:
            print(exc)
    wait(install, timeout=240, every=5, what="Technitium's query log app")
    call("zones/create", zone="l3.test", type="Primary")
    call("zones/records/add", domain=ALLOWED, zone="l3.test", type="A", ipAddress=ANSWER)
    call("blocked/add", domain=BLOCKED)
    # A block list served from the run's network, so list hits are tested too.
    www = run.work / f"{name}-www"
    www.mkdir(exist_ok=True)
    (www / "list.txt").write_text(f"{LISTED}\n")
    os.chmod(www, 0o755)
    os.chmod(www / "list.txt", 0o644)
    run.run(f"{name}-lists", "busybox:1.37", mounts=(f"{www}:/www:ro",), cmd=("httpd", "-f", "-p", "80", "-h", "/www"))
    # By address: Technitium resolves names itself, so it can't see the run's network aliases.
    ip = sh("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", f"{run.id}-{name}-lists")
    call("settings/set", blockListUrls=f"http://{ip}/list.txt")
    call("settings/forceUpdateBlockLists")
    def list_loaded():
        st = httpx.post(f"{api}/dashboard/stats/get", data={"token": token, "type": "LastHour"}, timeout=10).json()
        return (st.get("response") or {}).get("stats", {}).get("blockListZones", 0) >= 1
    wait(list_loaded, timeout=60, what="block list loaded")
    return Blocker("technitium", version, name, f"http://{name}:5380", api,
                   {"BLOCKER_URL": f"http://{name}:5380", "BLOCKER_TYPE": "technitium", "BLOCKER_TOKEN": token})


def start_blocky(run: Run, version: str, name: str) -> Blocker:
    cfg = run.work / f"{name}-config.yml"
    deny = run.work / f"{name}-deny.txt"
    logs = run.work / f"{name}-logs"
    # As the Blocky guide says: create the log folder and give it to Blocky's user (UID 100).
    logs.mkdir(mode=0o755, exist_ok=True)
    run.chown(logs, "100")
    run.handed_over.append(logs)
    deny.write_text(f"{BLOCKED}\n")
    cfg.write_text(f"""upstreams:
  groups:
    default: [127.0.0.1:5335]
customDNS:
  mapping:
    {ALLOWED}: {ANSWER}
blocking:
  denylists:
    l3: [/deny.txt]
  clientGroupsBlock:
    default: [l3]
queryLog:
  type: csv
  target: /logs
ports:
  dns: 53
  http: 4000
""" + ("statistics:\n  enable: true\n" if version >= "v0.32" else ""))   # statistics arrived in 0.32
    if version < "v0.31":   # renamed in 0.31: blackLists -> denylists, upstream -> upstreams
        cfg.write_text(cfg.read_text().replace("upstreams:\n  groups:\n", "upstream:\n").replace("    default: [127", "  default: [127")
                       .replace("denylists:", "blackLists:"))
    os.chmod(cfg, 0o644)
    os.chmod(deny, 0o644)
    run.run(name, f"ghcr.io/0xerr0r/blocky:{version}", mounts=(f"{cfg}:/app/config.yml:ro", f"{deny}:/deny.txt:ro",
                                                              f"{logs}:/logs"), ports=(4000,))
    api = f"http://127.0.0.1:{run.port(name, 4000)}/api"
    wait(lambda: httpx.get(f"{api}/blocking/status", timeout=2).status_code == 200, what="Blocky up")
    return Blocker("blocky", version, name, f"http://{name}:4000", api,
                   {"BLOCKER_URL": f"http://{name}:4000", "BLOCKER_TYPE": "blocky"},
                   mounts=[f"{logs}:/blocky-logs:ro"])


def start_telltale(run: Run, version: str, name: str) -> Blocker:
    # A block list served from the run's network (downloaded and refreshed), plus an inline one.
    www = run.work / f"{name}-www"
    www.mkdir(exist_ok=True)
    (www / "list.txt").write_text(f"{LISTED}\n")
    os.chmod(www, 0o755)
    os.chmod(www / "list.txt", 0o644)
    run.run(f"{name}-lists", "busybox:1.37", mounts=(f"{www}:/www:ro",), cmd=("httpd", "-f", "-p", "80", "-h", "/www"))
    cfg = run.work / f"{name}.toml"
    cfg.write_text(f"""config_version = 1

[[upstream]]
name = "nowhere"
url = "udp://127.0.0.1:5335"

[[upstream_group]]
name = "default"
members = ["nowhere"]

[[record]]
name = "{ALLOWED}"
type = "A"
value = "{ANSWER}"

[[list]]
name = "l3-inline"
rules = ["||{BLOCKED}^"]

[[list]]
name = "l3-served"
url = "http://{name}-lists/list.txt"
""")
    os.chmod(cfg, 0o644)
    run.run(name, f"ghcr.io/paimonsoror/telltale:{version}", "--tmpfs", "/var/lib/telltale:uid=65532,gid=65532",
            "--user", "65532:65532", mounts=(f"{cfg}:/etc/telltale/telltale.toml:ro",), ports=(8053,),
            cmd=("run", "-c", "/etc/telltale/telltale.toml"))
    root = f"http://127.0.0.1:{run.port(name, 8053)}"
    wait(lambda: httpx.get(f"{root}/api/v1/auth/status", timeout=2).json().get("setupRequired") is True,
         what="TelltaleDNS up")
    setup = sh("docker", "exec", f"{run.id}-{name}", "telltale", "auth", "setup-token").splitlines()[-1].strip()
    with httpx.Client(base_url=root, timeout=10) as c:
        r = c.post("/api/v1/auth/setup", json={"setupToken": setup, "username": "admin", "password": PASSWORD})
        r.raise_for_status()
        csrf = c.get("/api/v1/auth/status").json()["csrfToken"]
        token = c.post("/api/v1/tokens", json={"name": "ph-intercept", "scope": "write"},
                       headers={"X-CSRF-Token": csrf}).json()["token"]
    def lists_loaded():
        items = httpx.get(f"{root}/api/v1/lists", headers={"Authorization": f"Bearer {token}"}, timeout=5).json()["items"]
        return all(i.get("entries", 0) >= 1 for i in items) and len(items) == 2
    wait(lists_loaded, timeout=60, what="block lists loaded")
    return Blocker("telltale", version, name, f"http://{name}:8053", f"{root}/api/v1",
                   {"BLOCKER_URL": f"http://{name}:8053", "BLOCKER_TYPE": "telltale", "BLOCKER_TOKEN": token})


STARTERS = {"pihole": start_pihole, "adguard": start_adguard, "technitium": start_technitium, "blocky": start_blocky,
            "telltale": start_telltale}


def start(run: Run, provider: str, which: str, name: str | None = None) -> Blocker:
    version = VERSIONS[provider][which]
    return STARTERS[provider](run, version, name or f"{provider}-{which}")


def traffic(run: Run, b: Blocker, repeat=3):
    run.dig(b.name, [ALLOWED, BLOCKED] + ([LISTED] if b.provider in ("technitium", "telltale") else []), repeat=repeat)
