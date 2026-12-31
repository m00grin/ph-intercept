"""L3: ph-intercept's image against real ad-blockers, oldest and newest supported versions,
alone and as mixed 2-player pairs, with real DNS traffic. Off unless PH_L3=1 (it pulls and
starts containers). Run: PH_L3=1 .venv/bin/pytest tests/l3 -p no:playwright -o addopts= -q"""
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))
import stack  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("PH_L3") != "1", reason="L3 needs PH_L3=1 (real containers)")

ROOT = Path(__file__).resolve().parents[2]
# PH_L3_IMAGE tests an image that already exists, such as a published one, instead of building.
PUBLISHED = os.environ.get("PH_L3_IMAGE")
IMAGE = PUBLISHED or "ph-intercept-test:l3"
NAMES = {"pihole": "Pi-hole", "adguard": "AdGuard Home", "technitium": "Technitium", "blocky": "Blocky",
         "telltale": "TelltaleDNS"}
HARDENING = ["--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "128m",
             "--cpus", "1", "--pids-limit", "20"]


def _needed(items) -> list[tuple[str, str]]:
    """The ad-blockers the selected tests use, so `-k adguard` starts only what it needs."""
    need = set()
    for item in items:
        p = getattr(item, "callspec", None)
        p = p.params if p else {}
        if "provider" in p:
            need.add((p["provider"], p.get("which", "newest")))
        for k in ("one", "two"):
            if k in p:
                need.add(tuple(p[k]))
    return sorted(need)


class Started(dict):
    def __getitem__(self, key):
        got = super().__getitem__(key)
        if isinstance(got, Exception):
            pytest.fail(f"{key} did not start: {got}")
        return got


@pytest.fixture(scope="session")
def lab(tmp_path_factory, request):
    run = stack.Run(work=tmp_path_factory.mktemp("l3"))
    os.chmod(run.work, 0o755)
    if not PUBLISHED:
        stack.sh("docker", "build", "-q", "-t", IMAGE, "--label", "ph-intercept-test=l3-image", str(ROOT))
    run.start()
    try:
        wanted = _needed(request.session.items)
        with ThreadPoolExecutor(8) as pool:
            def one(pw):        # one that won't start fails its own tests, not everyone's
                try:
                    return stack.start(run, *pw)
                except Exception as exc:
                    return exc
            blockers = Started(zip(wanted, pool.map(one, wanted)))
        yield run, blockers
    finally:
        run.cleanup()
        if not PUBLISHED:
            stack.sh("docker", "image", "rm", IMAGE, check=False)


_n = iter(range(1000))
_lock = threading.Lock()


def start_app(run, env, mounts=()):
    with _lock:
        name = f"app{next(_n)}"
    run.run(name, IMAGE, *HARDENING, env={"TZ": "UTC", **env}, mounts=mounts, ports=(4653,))
    base = f"http://127.0.0.1:{run.port(name, 4653)}"
    stack.wait(lambda: httpx.get(f"{base}/api/2p/status", timeout=2).status_code == 200, timeout=40, what="ph-intercept up")
    return name, base


def events(base, path, send, want, timeout=25.0):
    """Open the live-event stream, send traffic, and collect events until want(events) holds."""
    got = []
    with httpx.stream("GET", f"{base}{path}", timeout=httpx.Timeout(timeout, read=timeout)) as r:
        assert r.status_code == 200
        lines = r.iter_lines()
        assert next(lines) == ": ok"
        # The first poll after connecting records what's already in the log as the baseline
        # (no backlog flood), so traffic sent before it would never show. Give it a moment.
        time.sleep(1.5)
        sender = threading.Thread(target=send)
        sender.start()
        end = time.monotonic() + timeout
        try:
            for line in lines:
                if line.startswith("data: "):
                    got += json.loads(line[6:])
                    if want(got):
                        break
                if time.monotonic() > end:
                    break
        except httpx.ReadTimeout:
            pass
        sender.join()
    return got


def secret_free(run, name):
    logs = run.logs(name)
    assert stack.PASSWORD not in logs, "the password reached the log"
    for token_line in [l for l in logs.splitlines() if "token" in l.lower()]:
        assert len(token_line) < 400
    return logs


def wait_settled(base):
    def ok():
        r = httpx.get(f"{base}/", timeout=5)
        return r.status_code == 200 and 'data-provider=""' not in r.text
    stack.wait(ok, timeout=30, what="side settled")


CASES = [(p, w) for p in stack.VERSIONS for w in ("oldest", "newest")]


@pytest.mark.parametrize("provider,which", CASES, ids=[f"{p}-{w}" for p, w in CASES])
def test_single(lab, provider, which):
    run, blockers = lab
    b = blockers[(provider, which)]
    name, base = start_app(run, b.env, b.mounts)
    logs = stack.wait(lambda: (l := run.logs(name)) and ("● confirmed" in l or "not started" in l) and l,
                      timeout=30, what="startup report")
    assert "not started" not in logs, logs
    assert f"P1  {NAMES[provider]}" in logs

    # Stats on the very first request after start (the 1.6.0 AdGuard bug class).
    first = httpx.get(f"{base}/api/pihole/stats", timeout=10).json()
    assert first.get("blocking") is True, first
    if provider != "blocky" or which == "newest":   # Blocky's statistics (0.32+) are on for newest only
        assert isinstance(first.get("queries"), int), first

    # Live events: real queries arrive as ships, blocked and allowed.
    names = {stack.BLOCKED, stack.ALLOWED} | ({stack.LISTED} if provider in ("technitium", "telltale") else set())
    got = events(base, "/api/pihole/events", lambda: stack.traffic(run, b, repeat=2),
                 lambda ev: {e["domain"] for e in ev} >= names)
    by = {e["domain"]: e for e in got}
    for blocked in names - {stack.ALLOWED}:
        assert blocked in by and by[blocked]["status"] == "blocked", got
    assert stack.ALLOWED in by and by[stack.ALLOWED]["status"] == "allowed", got

    # Toggle: a timed disable shows as off with a timer, then back on.
    r = httpx.post(f"{base}/api/pihole/toggle", json={"enable": False, "timer": 120}, timeout=15).json()
    assert r.get("blocking") is False, r
    s = stack.wait(lambda: (d := httpx.get(f"{base}/api/pihole/stats", timeout=10).json()).get("blocking") is False and d,
                   timeout=15, what="blocking off")
    assert s.get("block_timer") and 0 < s["block_timer"] <= 120, s
    r = httpx.post(f"{base}/api/pihole/toggle", json={"enable": True}, timeout=15).json()
    assert r.get("blocking") is True, r
    stack.wait(lambda: httpx.get(f"{base}/api/pihole/stats", timeout=10).json().get("blocking") is True,
               timeout=15, what="blocking on")

    # Scan the blocked ship.
    sc = httpx.get(f"{base}/api/pihole/scan", params={"domain": stack.BLOCKED}, timeout=20).json()
    assert "error" not in sc, sc
    assert sc["queries"]["blocked"] >= 1, sc

    secret_free(run, name)


@pytest.mark.parametrize("provider,which", [("telltale", "oldest"), ("telltale", "newest")],
                         ids=["telltale-oldest", "telltale-newest"])
def test_telltale_lists_and_scan(lab, provider, which):
    """List refresh with a downloaded and an inline list, and the scan naming the list that blocked."""
    run, blockers = lab
    b = blockers[(provider, which)]
    name, base = start_app(run, b.env, b.mounts)
    wait_settled(base)
    r = httpx.post(f"{base}/api/pihole/gravity-update", json={}, timeout=60)
    assert r.status_code == 200 and r.json().get("ok") is True, r.text
    stack.traffic(run, b, repeat=1)
    def scanned():
        sc = httpx.get(f"{base}/api/pihole/scan", params={"domain": stack.BLOCKED}, timeout=20).json()
        return sc if sc.get("queries", {}).get("blocked", 0) >= 1 else None
    sc = stack.wait(scanned, timeout=20, what="blocked query in the log")
    assert any("l3-inline" in (m.get("label") or "") for m in sc.get("matches", [])), sc
    secret_free(run, name)


@pytest.mark.parametrize("which", ["oldest", "newest"])
def test_telltale_scan_is_instant_and_never_counts_twice(lab, which):
    """Its log lags the live stream by up to 10 s: a scan right away has the queries, and the
    count stays the same once the log catches up."""
    run, blockers = lab
    b = blockers[("telltale", which)]
    _, base = start_app(run, b.env, b.mounts)
    wait_settled(base)
    name = f"fresh-{which}.{stack.BLOCKED}"

    def count():
        sc = httpx.get(f"{base}/api/pihole/scan", params={"domain": name}, timeout=20).json()
        return sc["queries"]["blocked"]
    got = events(base, "/api/pihole/events", lambda: run.dig(b.name, [name], repeat=3),
                 lambda ev: any(e["domain"] == name for e in ev))
    assert got
    time.sleep(1)
    first = count()
    assert first >= 1, "the scan waited for the log"
    stack.wait(lambda: _telltale_logged(b, name), timeout=25, what="the log to catch up")
    time.sleep(12)         # another write: one batch can split these queries, and past the shared-scan window
    logged = _telltale_logged(b, name)
    assert count() == logged, f"{first} at first, then {count()} with {logged} in the log"


def _telltale_logged(b, name):
    d = httpx.get(f"{b.api}/queries", params={"name": name, "match": "exact", "from": "-1h", "limit": "50"},
                  headers={"Authorization": f"Bearer {b.env['BLOCKER_TOKEN']}"}, timeout=10).json()
    return len(d["items"])


PAIRS = [(("pihole", "newest"), ("adguard", "newest")), (("technitium", "newest"), ("blocky", "newest")),
         (("adguard", "oldest"), ("technitium", "oldest")), (("telltale", "newest"), ("pihole", "newest")),
         (("blocky", "newest"), ("telltale", "oldest"))]


@pytest.mark.parametrize("one,two", PAIRS, ids=[f"{a[0]}+{b[0]}" for a, b in PAIRS])
def test_mixed_two_player(lab, one, two):
    run, blockers = lab
    b1, b2 = blockers[one], blockers[two]
    env = dict(b1.env)
    env.update({k.replace("BLOCKER_", "BLOCKER2_", 1): v for k, v in b2.env.items()})
    mounts = list(b1.mounts) + [m.replace(":/blocky-logs:", ":/blocky2-logs:") for m in b2.mounts]
    name, base = start_app(run, env, mounts)
    logs = stack.wait(lambda: (l := run.logs(name)) and "P2  " in l and ("confirmed" in l.split("P2  ", 1)[1]
                      or "not started" in l) and l, timeout=40, what="both sides reported")
    assert "not started" not in logs, logs
    r = httpx.post(f"{base}/api/2p/mode", json={"mode": "local"}, timeout=20)
    assert r.status_code == 200 and r.json()["mode"] == "local", r.text
    s2 = httpx.get(f"{base}/api/pihole2/stats", timeout=10).json()
    assert s2.get("blocking") is True and s2.get("provider") == two[0], s2
    got = events(base, "/api/pihole2/events", lambda: stack.traffic(run, b2, repeat=2),
                 lambda ev: stack.BLOCKED in {e["domain"] for e in ev})
    assert any(e["domain"] == stack.BLOCKED and e["status"] == "blocked" for e in got), got
    secret_free(run, name)


# ── D2: the previous releases' composes, unchanged except placeholders and .env, on the new image ──

import re  # noqa: E402
import subprocess as sp  # noqa: E402
import yaml  # noqa: E402

PORTS = {"pihole": 80, "adguard": 3000, "technitium": 5380, "blocky": 4000, "telltale": 8053}
COMPOSES = [(tag, f, p) for tag in ("v2.0.1", "v2.0.0", "v1.8.0", "v1.7.3", "v1.7.2", "v1.7.1", "v1.7.0", "v1.6.0", "v1.5.8")
            for f, p in (("compose.yaml", "pihole"), ("adguard/compose.yaml", "adguard"),
                         ("technitium/compose.yaml", "technitium"))]
COMPOSES += [(tag, f"docs/setup/{p}-compose.yaml", p) for tag in ("v2.0.1", "v2.0.0", "v1.8.0") for p in ("blocky", "telltale")]


def fill(value: str, b) -> str:
    value = value.replace("CHANGE.ME:PORT", f"{b.name}:{PORTS[b.provider]}")
    value = value.replace("http://CHANGE.ME", f"http://{b.name}")
    return "admin" if value == "CHANGE.ME" else value


@pytest.mark.parametrize("tag,path,provider", COMPOSES, ids=[f"{t}-{p}" for t, _, p in COMPOSES])
def test_previous_release_compose(lab, tag, path, provider, tmp_path):
    run, blockers = lab
    b = blockers[(provider, "newest")]
    original = sp.run(["git", "-C", str(ROOT), "show", f"{tag}:{path}"], capture_output=True, text=True, check=True).stdout
    doc = yaml.safe_load(original)
    svc = doc["services"]["ph-intercept"]
    env = {k: fill(str(v), b) for k, v in svc["environment"].items()}
    secrets = {v for v in re.findall(r"\$\{(\w+)\}", original)}
    dotenv = {k: (b.env.get("BLOCKER_TOKEN", "") if "TOKEN" in k else stack.PASSWORD) for k in secrets}
    work = tmp_path / "compose"
    (work / "bg").mkdir(parents=True)
    (work / "compose.yaml").write_text(original)
    (work / ".env").write_text("".join(f"{k}={v}\n" for k, v in dotenv.items()))
    override = {
        "services": {"ph-intercept": {
            "image": IMAGE, "container_name": f"{run.id}-d2-{provider}-{tag}",
            "environment": {k: v for k, v in env.items() if "${" not in v},
            "labels": {"ph-intercept-test": run.id}, "networks": ["l3"],
        }},
        "networks": {"l3": {"external": True, "name": run.net}},
        "volumes": {"data": {"labels": {"ph-intercept-test": run.id}}},
    }
    if b.mounts:
        override["services"]["ph-intercept"]["volumes"] = list(b.mounts)
    # Publish on a free local port instead of the compose's own (it may be taken here).
    text = yaml.safe_dump(override).replace("  ph-intercept:\n", "  ph-intercept:\n    ports: !override\n    - 127.0.0.1::4653\n", 1)
    (work / "override.yaml").write_text(text)
    project = f"{run.id}-d2-{provider}-{tag.replace('.', '')}"
    compose = ["docker", "compose", "-p", project, "-f", str(work / "compose.yaml"), "-f", str(work / "override.yaml")]
    try:
        stack.sh(*compose, "up", "-d")
        cname = f"{run.id}-d2-{provider}-{tag}"
        port = int(stack.sh("docker", "port", cname, "4653/tcp").splitlines()[0].rsplit(":", 1)[1])
        base = f"http://127.0.0.1:{port}"
        stack.wait(lambda: httpx.get(f"{base}/api/2p/status", timeout=2).status_code == 200, timeout=40, what="up")
        def report():
            r = sp.run(["docker", "logs", cname], capture_output=True, text=True)
            text = r.stdout + r.stderr
            return text if f"P1  {NAMES[provider]}" in text else None
        logs = stack.wait(report, timeout=30, what="startup report")
        assert "not started" not in logs, logs
        first = httpx.get(f"{base}/api/pihole/stats", timeout=10).json()
        assert first.get("blocking") is True and isinstance(first.get("queries"), int), first
        got = events(base, "/api/pihole/events", lambda: stack.traffic(run, b, repeat=2),
                     lambda ev: stack.BLOCKED in {e["domain"] for e in ev})
        assert any(e["domain"] == stack.BLOCKED and e["status"] == "blocked" for e in got), got
        r = httpx.post(f"{base}/api/pihole/toggle", json={"enable": False, "timer": 60}, timeout=15).json()
        assert r.get("blocking") is False, (r, sp.run(["docker", "logs", "--tail", "60", cname], capture_output=True, text=True).stderr)
        assert httpx.post(f"{base}/api/pihole/toggle", json={"enable": True}, timeout=15).json().get("blocking") is True
        assert stack.PASSWORD not in logs
    finally:
        stack.sh(*compose, "down", "-v", check=False)


# ── D3: an update in place: the last release's container, then this one on the same data volume, and back ──

RELEASED = [f"ghcr.io/m00grin/ph-intercept:{v}" for v in ("1.8.0", "2.0.0")]      # before and since the data volume
SHIP = {"id": "", "name": "KEEP ME", "rows": ["0011100", "0111110", "1111111", "1101011", "1100011"],
        "guns": [{"c": 3, "r": 0, "type": "laser"}], "flares": [], "split": None, "quotes": []}


class Kept:
    """One ph-intercept with a data volume (or none), restarted on any image."""
    def __init__(self, run, blocker, data=True):
        self.run, self.b, self.name = run, blocker, f"{run.id}-up-{os.urandom(3).hex()}"
        self.volume = f"{self.name}-data" if data else None
        if data:
            stack.sh("docker", "volume", "create", "--label", run.label, self.volume)

    def up(self, image, hardened=True):
        self.down()
        args = [x for k, v in self.b.env.items() for x in ("-e", f"{k}={v}")]
        args += ["-v", f"{self.volume}:/app/data"] if self.volume else []
        stack.sh("docker", "run", "-d", "--name", self.name, "--label", self.run.label, "--network", self.run.net,
                 "-p", "127.0.0.1::4653", *(HARDENING if hardened else []), *args, image)
        port = int(stack.sh("docker", "port", self.name, "4653/tcp").splitlines()[0].rsplit(":", 1)[1])
        self.base = f"http://127.0.0.1:{port}"
        stack.wait(lambda: httpx.get(f"{self.base}/api/2p/status", timeout=2).status_code == 200, timeout=40, what="up")
        stack.wait(lambda: httpx.get(f"{self.base}/api/pihole/stats", timeout=5).json().get("blocking") is True, timeout=30, what="stats")

    def down(self):
        stack.sh("docker", "rm", "-f", self.name, check=False)

    def close(self):
        self.down()
        if self.volume:
            stack.sh("docker", "volume", "rm", self.volume, check=False)

    def ships(self):
        return httpx.get(f"{self.base}/api/ships", timeout=5).json()

    def save(self):
        return httpx.post(f"{self.base}/api/ships/save", json={"ship": SHIP}, timeout=5)


@pytest.mark.parametrize("released", RELEASED, ids=lambda i: i.rsplit(":", 1)[1])
@pytest.mark.parametrize("provider,which", [("pihole", "newest")])
def test_update_in_place_and_back(lab, provider, which, released):
    run, blockers = lab
    app = Kept(run, blockers[(provider, which)])
    try:
        app.up(released)
        app.up(IMAGE)
        assert app.ships()["writable"] is True and app.ships()["ships"] == []
        assert app.save().status_code == 200
        app.up(IMAGE)
        assert [s["name"] for s in app.ships()["ships"]] == ["KEEP ME"]
        app.up(released)                       # going back works, and leaves the ships alone
        if not released.endswith(":1.8.0"):
            assert [s["name"] for s in app.ships()["ships"]] == ["KEEP ME"]
        app.up(IMAGE)
        assert [s["name"] for s in app.ships()["ships"]] == ["KEEP ME"]
        assert "Traceback" not in stack.sh("docker", "logs", app.name)
    finally:
        app.close()


@pytest.mark.parametrize("hardened", [True, False], ids=["read-only", "plain"])
@pytest.mark.parametrize("provider,which", [("pihole", "newest")])
def test_no_data_volume_says_so(lab, provider, which, hardened):
    """Setups from before the data volume: the game runs, and the browser is told to keep ships itself."""
    run, blockers = lab
    app = Kept(run, blockers[(provider, which)], data=False)
    try:
        app.up(IMAGE, hardened=hardened)
        assert app.ships()["writable"] is False
    finally:
        app.close()
