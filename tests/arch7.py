#!/usr/bin/env python3
"""The 7-architecture run: build the image for every platform the release publishes, under QEMU,
then inside each one (as the app's user, with the app's own packages):

  1. the core unit tests (settings, the providers, routes, 2-player, scans),
  2. no compiled Python modules on arm/v6 and 386 (pip there gets armv7 / x86_64 wheels that crash
     on real hardware; 1.5.4 shipped exactly that), and
  3. a real start: the container goes healthy and serves the page.

    tests/arch7.py [--platform linux/arm/v6 ...] [--keep]

Pure-Python test packages (pytest and friends, from tests/requirements.txt with their hashes) are
mounted read-only at /opt/testsite, so the image itself is the release image, unchanged.
Images are tagged ph-intercept-test:arch-<platform> and removed afterwards unless --keep.
"""
import argparse
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
PLATFORMS = ["linux/amd64", "linux/arm64", "linux/arm/v7", "linux/arm/v6", "linux/386",
             "linux/riscv64", "linux/ppc64le"]
NO_COMPILED = {"linux/arm/v6", "linux/386"}
CORE = ["test_config.py", "test_pihole.py", "test_adguard.py", "test_technitium.py", "test_blocky.py",
        "test_api.py", "test_2p_routes.py", "test_scan.py", "test_multiplayer.py",
        "test_http_surface.py", "test_hangar.py", "test_admin_key.py", "test_secrets.py",
        "test_failure_paths.py", "test_fuzz_findings.py"]
# Not here: test_security_config.py checks the repo's compose files and needs PyYAML; neither is in the image.
TEST_PKGS = ["pytest", "iniconfig", "packaging", "pluggy", "pygments", "pytest-asyncio", "typing-extensions",
             "pytest-timeout", "httpx2", "httpcore2", "truststore"]
# conftest.py registers Hypothesis profiles, but no core test uses Hypothesis, and Hypothesis now ships
# a compiled module with no wheel for most of these platforms. The run gets a stand-in that accepts
# the profile calls and does nothing; the property tests themselves run on the host.
HYPOTHESIS_STUB = """class HealthCheck:
    too_slow = "too_slow"
    filter_too_much = "filter_too_much"


class settings:
    @staticmethod
    def register_profile(*a, **k):
        pass

    @staticmethod
    def load_profile(*a, **k):
        pass

    @staticmethod
    def get_profile(*a, **k):
        return None
"""
SITE = TESTS / "runs" / "arch7-site"
INI = TESTS / "runs" / "arch7.ini"


def sh(argv, **kw):
    return subprocess.run(argv, text=True, **kw)


def slug(p):
    return p.removeprefix("linux/").replace("/", "-")


def locked(pkgs):
    """Each package's pinned line and hashes from tests/requirements.txt."""
    text = (TESTS / "requirements.txt").read_text()
    out = []
    for name in pkgs:
        m = re.search(rf"^({re.escape(name)}==\S+)((?:\s*\\\n\s+--hash=sha256:[0-9a-f]+)+)", text, re.M | re.I)
        if not m:
            sys.exit(f"tests/requirements.txt has no pinned {name}")
        out.append(m.group(1) + " " + " ".join(re.findall(r"--hash=sha256:[0-9a-f]+", m.group(2))))
    return "\n".join(out) + "\n"


def make_site():
    if SITE.exists():
        shutil.rmtree(SITE)
    req = TESTS / "runs" / "arch7-requirements.txt"
    req.write_text(locked(TEST_PKGS))
    r = sh([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--require-hashes", "--only-binary=:all:",
            "--target", str(SITE), "-r", str(req)])
    if r.returncode:
        sys.exit("could not stage the pure-Python test packages")
    (SITE / "hypothesis").mkdir()
    (SITE / "hypothesis" / "__init__.py").write_text(HYPOTHESIS_STUB)
    INI.write_text("[pytest]\nasyncio_mode = strict\nasyncio_default_fixture_loop_scope = function\n"
                   "filterwarnings =\n    error\n")


def check(platform, keep):
    tag = f"ph-intercept-test:arch-{slug(platform)}"
    res = {"platform": platform}
    t0 = time.time()
    b = sh(["docker", "build", "-q", "--pull", "--platform", platform, "-t", tag, str(ROOT)], capture_output=True)
    res["build"] = "ok" if b.returncode == 0 else "FAILED: " + (b.stderr or b.stdout)[-400:]
    res["build_s"] = round(time.time() - t0)
    if b.returncode:
        return res
    run = ["docker", "run", "--rm", "--platform", platform, "--user", "1000",
           "-v", f"{TESTS}:/app/tests:ro", "-v", f"{SITE}:/opt/testsite:ro", "-v", f"{INI}:/app/arch7.ini:ro",
           "-e", "PYTHONPATH=/opt/testsite:/app", "-e", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "python", tag]
    # 1. core tests
    t0 = time.time()
    p = sh(run + ["-m", "pytest", "-c", "/app/arch7.ini", "--rootdir", "/app", "-p", "no:cacheprovider",
                  "-p", "no:randomly", "-q", "--no-header", "--timeout=300", *[f"tests/{f}" for f in CORE]],
           capture_output=True)
    tail = [l for l in (p.stdout or "").splitlines() if re.search(r"\b(passed|failed|error)\b", l)]
    res["tests"] = (tail[-1] if tail else (p.stdout or p.stderr)[-300:]).strip()
    res["tests_ok"] = p.returncode == 0
    res["tests_s"] = round(time.time() - t0)
    # 2. compiled modules outside the standard library
    c = sh(run + ["-c", "import site,glob,os;"
                        "print('\\n'.join(f for d in site.getsitepackages() for f in glob.glob(d+'/**/*.so', recursive=True)))"],
           capture_output=True)
    compiled = [l for l in c.stdout.split() if l.strip()]
    res["compiled"] = len(compiled)
    res["compiled_ok"] = (not compiled) if platform in NO_COMPILED else True
    if platform in NO_COMPILED and compiled:
        res["compiled_list"] = compiled[:10]
    # 3. a real start, until the image's own healthcheck says healthy
    name = f"ph-arch7-{slug(platform)}"
    sh(["docker", "rm", "-f", name], capture_output=True)
    s = sh(["docker", "run", "-d", "--name", name, "--platform", platform, "--read-only", "--cap-drop=ALL",
            "--security-opt", "no-new-privileges", "-e", "BLOCKER_URL=http://ph-arch7.invalid",
            "-e", "LOG_LEVEL=warning", tag], capture_output=True)
    healthy = False
    if s.returncode == 0:
        for _ in range(120):
            st = sh(["docker", "inspect", "-f", "{{.State.Health.Status}}", name], capture_output=True).stdout.strip()
            if st == "healthy":
                healthy = True
                break
            if st == "unhealthy":
                break
            time.sleep(5)
        page = sh(["docker", "exec", name, "wget", "-q", "-O", "-", "http://127.0.0.1:4653/"], capture_output=True)
        res["page"] = "ph-intercept" in page.stdout
    res["healthy"] = healthy
    sh(["docker", "rm", "-f", name], capture_output=True)
    if not keep:
        sh(["docker", "rmi", tag], capture_output=True)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", action="append")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    (TESTS / "runs").mkdir(exist_ok=True)
    make_site()
    bad = 0
    for platform in args.platform or PLATFORMS:
        r = check(platform, args.keep)
        ok = r.get("build") == "ok" and r.get("tests_ok") and r.get("compiled_ok") and r.get("healthy") and r.get("page")
        bad += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {platform:15} build {r.get('build_s', '-')}s | tests: {r.get('tests', r.get('build'))} "
              f"({r.get('tests_s', '-')}s) | compiled modules: {r.get('compiled', '-')} | healthy: {r.get('healthy')} "
              f"| page: {r.get('page')}" + (f" | {r['compiled_list']}" if r.get("compiled_list") else ""), flush=True)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
