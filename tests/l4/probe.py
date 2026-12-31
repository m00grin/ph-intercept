"""Runs inside the L4 VM (stdlib only). Starts the ad-blockers and checks a running ph-intercept.

  python3 probe.py blockers                       start Pi-hole and Blocky on the VM's "LAN" address
  python3 probe.py check URL PROVIDER [P2]        first stats, live events with real DNS, toggle, scan
Exits non-zero with the reason on any failure."""
import http.client
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

LAN = "10.77.0.1"            # stands in for another machine on the LAN
PASSWORD = "L4-test-Sw0rdfish"   # fake, and recognisable for the secrets canary
ALLOWED, BLOCKED, ANSWER = "allowed.l4.test", "ads.l4block.zz", "10.9.9.9"
DNS = {"pihole": 1053, "blocky": 2053}
LOGS = os.environ.get("BLOCKY_LOGS", "/srv/l4/blocky-logs")   # TrueNAS: its root is read-only, use a pool
PIHOLE, BLOCKY = "pihole/pihole:2026.11.0", "ghcr.io/0xerr0r/blocky:v0.37.0"


DOCKER = os.environ.get("DOCKER", "docker").split()   # "sudo docker" where the user isn't in the docker group


def sh(*a, check=True):
    if a and a[0] == "docker":
        a = (*DOCKER, *a[1:])
    r = subprocess.run(a, capture_output=True, text=True)
    if check and r.returncode:
        sys.exit(f"{' '.join(a)}: {r.stderr or r.stdout}")
    return r.stdout.strip()


def call(method, url, body=None, headers=None, timeout=10):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        text = r.read().decode()
        return json.loads(text) if text else {}


def wait(fn, timeout=90, what="ready"):
    end, last = time.monotonic() + timeout, None
    while time.monotonic() < end:
        try:
            v = fn()
            if v:
                return v
        except Exception as e:   # noqa: BLE001
            last = e
        time.sleep(1)
    sys.exit(f"not {what} after {timeout} s ({last})")


def blockers():
    if LAN not in sh("ip", "-4", "addr"):
        sh("sudo", "ip", "link", "add", "l4lan", "type", "dummy")
        sh("sudo", "ip", "addr", "add", f"{LAN}/32", "dev", "l4lan")
        sh("sudo", "ip", "link", "set", "l4lan", "up")
    extra = os.environ.get("PIHOLE_OPTS", "").split()   # e.g. --security-opt apparmor=unconfined on a Proxmox kernel
    sh("docker", "run", "-d", "--name", "l4-pihole", *extra, "-p", f"{LAN}:8081:80", "-p", "127.0.0.1:1053:53/udp",
       "-e", f"FTLCONF_webserver_api_password={PASSWORD}", "-e", "FTLCONF_dns_listeningMode=all",
       "-e", f"FTLCONF_dns_hosts={ANSWER} {ALLOWED}", "-e", "FTLCONF_dns_upstreams=127.0.0.1#5335", PIHOLE)
    sh("sudo", "mkdir", "-p", LOGS)
    sh("sudo", "chown", "100", LOGS)   # as the Blocky guide says: the folder belongs to Blocky's user
    cfg = f"""upstreams:
  groups:
    default: [127.0.0.1:5335]
customDNS:
  mapping:
    {ALLOWED}: {ANSWER}
blocking:
  denylists:
    l4: [/deny.txt]
  clientGroupsBlock:
    default: [l4]
queryLog:
  type: csv
  target: /logs
ports:
  dns: 53
  http: 4000
"""
    open("/tmp/blocky.yml", "w").write(cfg)
    open("/tmp/deny.txt", "w").write(BLOCKED + "\n")
    os.chmod("/tmp/blocky.yml", 0o644)
    os.chmod("/tmp/deny.txt", 0o644)
    sh("docker", "run", "-d", "--name", "l4-blocky", "-p", f"{LAN}:4000:4000", "-p", "127.0.0.1:2053:53/udp",
       "-v", "/tmp/blocky.yml:/app/config.yml:ro", "-v", "/tmp/deny.txt:/deny.txt:ro", "-v", f"{LOGS}:/logs", BLOCKY)
    api = f"http://{LAN}:8081/api"
    wait(lambda: call("GET", f"{api}/info/login", timeout=2) is not None, what="Pi-hole up")
    sid = call("POST", f"{api}/auth", {"password": PASSWORD})["session"]["sid"]
    call("POST", f"{api}/domains/deny/exact", {"domain": BLOCKED, "comment": "l4"}, {"X-FTL-SID": sid})
    try:
        call("DELETE", f"{api}/auth", headers={"X-FTL-SID": sid})
    except Exception:   # noqa: BLE001
        pass
    wait(lambda: call("GET", f"http://{LAN}:4000/api/blocking/status", timeout=2), what="Blocky up")
    # One query each so the Blocky log file exists before anything mounts the folder.
    dig("blocky", [ALLOWED])
    print("ok")


def dig(provider, names, repeat=1):
    for _ in range(repeat):
        for n in names:
            subprocess.run(["dig", "+short", "+tries=1", "+time=2", "-p", str(DNS[provider]), "@127.0.0.1", n],
                           capture_output=True)


def events(base, path, send, want, timeout=25.0):
    u = urllib.parse.urlparse(base)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
    conn.request("GET", path)
    r = conn.getresponse()
    assert r.status == 200, r.status
    assert r.readline().decode().strip() == ": ok"
    time.sleep(1.5)   # the first poll records the existing log as the baseline
    t = threading.Thread(target=send)
    t.start()
    got, end = [], time.monotonic() + timeout
    try:
        while time.monotonic() < end:
            line = r.readline().decode()
            if not line:
                break
            if line.startswith("data: "):
                got += json.loads(line[6:])
                if want(got):
                    break
    except TimeoutError:
        pass
    t.join()
    conn.close()
    return got


def check(base, provider, side="pihole"):
    wait(lambda: call("GET", f"{base}/api/2p/status", timeout=2), timeout=60, what="ph-intercept up")
    first = call("GET", f"{base}/api/{side}/stats")
    assert first.get("blocking") is True, first
    if provider != "blocky":
        assert isinstance(first.get("queries"), int), first
    got = events(base, f"/api/{side}/events", lambda: dig(provider, [ALLOWED, BLOCKED], repeat=2),
                 lambda ev: {e["domain"] for e in ev} >= {ALLOWED, BLOCKED})
    by = {e["domain"]: e["status"] for e in got}
    assert by.get(BLOCKED) == "blocked" and by.get(ALLOWED) == "allowed", got
    r = call("POST", f"{base}/api/{side}/toggle", {"enable": False, "timer": 120}, timeout=15)
    assert r.get("blocking") is False, r
    s = wait(lambda: (d := call("GET", f"{base}/api/{side}/stats")).get("blocking") is False and d, 15, "off")
    assert s.get("block_timer") and 0 < s["block_timer"] <= 120, s
    assert call("POST", f"{base}/api/{side}/toggle", {"enable": True}, timeout=15).get("blocking") is True
    wait(lambda: call("GET", f"{base}/api/{side}/stats").get("blocking") is True, 15, "back on")
    sc = call("GET", f"{base}/api/{side}/scan?domain={BLOCKED}", timeout=20)
    assert "error" not in sc and sc["queries"]["blocked"] >= 1, sc
    print(json.dumps({"ok": True, "events": len(got)}))


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    try:
        {"blockers": blockers, "check": check}[cmd](*args)
    except AssertionError as e:
        sys.exit(f"check failed: {e}")
