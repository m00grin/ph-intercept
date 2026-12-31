#!/usr/bin/env python3
"""One command for every test run. What runs is decided by tests/select.yaml, never by judgement.

    tests/run.py --changed [--since REF] [--upstream]   what this checkout changed against REF
                                                        (default origin/develop), plus queued
                                                        upstream signals (tests/watch.py --bump)
    tests/run.py --layer L3:adguard [--layer L1 ...]    named targets
    tests/run.py --release [--with L5]                  the unattended release run
    tests/run.py ... --plan                             print what would run, run nothing
    tests/run.py --accept-mutants [--since REF]         record the surviving mutants of changed
                                                        functions as reviewed (after a release run)

Every real run goes inside one systemd scope (MemoryMax=16G, no swap, CPUQuota=1200%), one run at a
time (lock), steps one after another. Logs: tests/runs/<stamp>/, summary in summary.txt there.
Tests run against this checkout (whatever branch is checked out). Nothing here pushes, tags, or
touches an ad-blocker you use.
"""
import argparse
import fcntl
import fnmatch
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
if Path(sys.executable).resolve() != (ROOT / ".venv" / "bin" / "python").resolve() and __name__ == "__main__":
    os.execv(str(ROOT / ".venv" / "bin" / "python"), [str(ROOT / ".venv" / "bin" / "python"), *sys.argv])

import yaml  # noqa: E402
RUNS = TESTS / "runs"
PENDING = RUNS / "pending.json"
SELECT = yaml.safe_load((TESTS / "select.yaml").read_text())
MUTANT_BASELINE = TESTS / "mutmut_baseline.json"
PY = ROOT / ".venv" / "bin" / "python"
FUZZ = TESTS / "fuzz"
FUZZ_PY = FUZZ / ".venv314" / "bin" / "python"
HARNESSES = ["pihole", "adguard", "technitium", "blocky", "blocky_csv", "telltale", "settings", "times", "scan_summary"]
PROVIDERS = ["pihole", "adguard", "technitium", "blocky", "telltale"]
PLATFORMS = ["incus", "proxmox", "nixos", "truenas"]
L0_FILES = ["test_casaos_notes.py", "test_promises.py", "test_dockerhub_readme.py", "test_kubernetes.py", "test_nixos.py",
            "test_unraid_template_check.py", "test_version_claims.py"]
ORDER = ["L0", "L1", "L2", "L3", "L4", "L5", "hypothesis", "atheris", "mutmut", "arch7"]
MINUTES = {"L0": 0.2, "L1": 0.5, "L2": 6, "L3": 2, "L4": 4.5, "L5": 1.5, "hypothesis": 0.5, "atheris": 3.5,
           "mutmut": 5, "arch7": 0}
SCOPE = ["-p", "MemoryMax=16G", "-p", "MemorySwapMax=0", "-p", "CPUQuota=1200%"]
# The page server for L2: fake settings only (.invalid hosts never resolve).
L2_PORT = 8005   # the port every test_browser*.py asks for
os.environ["PH_BASE"] = f"http://localhost:{L2_PORT}"   # visual_baseline.py
# Ships saved by the hangar tests go to a throwaway file.
L2_SERVER = ("import pathlib, sys, tempfile; sys.path.insert(0, '.'); import core.custom_ships as c; "
             "c.SHIPS_FILE = pathlib.Path(tempfile.mkdtemp()) / 'hangar.json'; "
             f"import uvicorn; uvicorn.run('app:app', host='127.0.0.1', port={L2_PORT}, log_level='warning')")
L2_ENV = {"PIHOLE_URL": "http://ph1.invalid/api", "PIHOLE_PASSWORD": "not-a-secret", "LOG_LEVEL": "warning"}


def git(*args) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout


# ── Selection ────────────────────────────────────────────────────────────────

def changed_files(base: str) -> list[str]:
    files = set(git("diff", "--name-only", base).split())
    files |= set(git("ls-files", "--others", "--exclude-standard").split())
    return sorted(files)


def changed_lines(base: str, path: str) -> str:
    if not git("ls-files", path).strip():
        return (ROOT / path).read_text(errors="replace") if (ROOT / path).is_file() else ""
    out = git("diff", "-U0", base, "--", path)
    return "\n".join(l[1:] for l in out.splitlines() if l[:1] in "+-" and not l.startswith(("+++", "---")))


def matches(path: str, globs) -> bool:
    return any(fnmatch.fnmatchcase(path, g) or (g.endswith("/**") and path.startswith(g[:-2])) for g in globs)


def select(files: list[str], base: str) -> tuple[set[str], dict[str, list[str]], list[str]]:
    """Targets for the changed files, why each was picked, and files no rule matched."""
    targets, why, unmatched = set(SELECT["always"]) if files else set(), {}, []
    for f in files:
        hit = False
        for rule in SELECT["rules"]:
            if not matches(f, rule["globs"]):
                continue
            if rule.get("lines") and not re.search(rule["lines"], changed_lines(base, f), re.I):
                continue
            hit = True
            for t in rule["run"]:
                targets.add(t)
                why.setdefault(t, []).append(f)
        if not hit:
            unmatched.append(f)
    return targets, why, unmatched


def steps_for(targets: set[str]) -> list[tuple[str, list[str]]]:
    """Ordered (layer, parts) with parts=[] meaning all of it."""
    out = []
    for layer in ORDER:
        if layer in targets:
            out.append((layer, []))
        else:
            parts = sorted(t.split(":", 1)[1] for t in targets if t.startswith(layer + ":"))
            if parts:
                out.append((layer, parts))
    return out


# ── Changed functions (for mutmut) ───────────────────────────────────────────

def changed_functions(base: str) -> list[str]:
    """mutmut name prefixes (core.adguard.x__parse_time, core.adguard.xǁ_SessionAuthǁ_backoff)
    for every top-level function and method whose lines changed since base."""
    import ast
    out = []
    for path in [p for p in changed_files(base) if p == "app.py" or (p.startswith("core/") and p.endswith(".py"))]:
        if path == "core/version.py" or not (ROOT / path).is_file():
            continue
        lines = set()
        diff = git("diff", "-U0", base, "--", path) if git("ls-files", path).strip() else ""
        for m in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff, re.M):
            start, n = int(m.group(1)), int(m.group(2) or 1)
            lines |= set(range(start, start + max(n, 1)))
        if not diff:
            lines = set(range(1, 10**6))   # a new file: every function
        mod = path[:-3].replace("/", ".")
        tree = ast.parse((ROOT / path).read_text())

        def touched(node):
            return any(l in lines for l in range(node.lineno, node.end_lineno + 1))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and touched(node):
                out.append(f"{mod}.x_{node.name}")
            elif isinstance(node, ast.ClassDef):
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and touched(sub):
                        out.append(f"{mod}.xǁ{node.name}ǁ{sub.name}")
    return sorted(set(out))


def survivors(prefixes: list[str]) -> dict[str, list[str]]:
    r = subprocess.run([str(ROOT / ".venv/bin/mutmut"), "results"], cwd=ROOT, capture_output=True, text=True)
    out = {p: [] for p in prefixes}
    for line in r.stdout.splitlines():
        m = re.match(r"\s*(\S+)__mutmut_(\d+): (?:survived|no tests)", line)
        if m and m.group(1) in out:
            out[m.group(1)].append(m.group(2))
    return out


# ── Steps ────────────────────────────────────────────────────────────────────

class Step:
    def __init__(self, layer, parts, release, run_dir, n):
        self.layer, self.parts, self.release = layer, parts, release
        self.name = layer + (":" + ",".join(parts) if parts else "")
        self.log = run_dir / f"{n:02d}-{self.name.replace(':', '-').replace(',', '+')}.log"
        self.status, self.note = "not run", ""

    def sh(self, argv, env=None, timeout=None, cwd=ROOT) -> int:
        full_env = {**os.environ, **(env or {})}
        full_env.pop("PYTHONDONTWRITEBYTECODE", None)
        with open(self.log, "a") as log:
            log.write(f"$ {' '.join(map(str, argv))}\n")
            log.flush()
            p = subprocess.Popen([str(a) for a in argv], cwd=cwd, env=full_env, stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True)
            try:
                return p.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGTERM)
                p.wait()
                log.write(f"\n[run.py] timed out after {timeout} s\n")
                return 124

    def pytest(self, args, env=None, timeout=3600) -> int:
        return self.sh([PY, "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=", "-q", *args],
                       env=env, timeout=timeout)

    def tail(self) -> str:
        lines = self.log.read_text(errors="replace").strip().splitlines() if self.log.exists() else []
        summary = [l for l in lines if re.search(r"\b(passed|failed|error|skipped)\b", l) and " in " in l]
        return (summary or lines or [""])[-1][:160]


def run_step(s: Step) -> None:
    np = ["-p", "no:playwright"]
    L = s.layer
    if L == "L0":
        rc = s.pytest([*np, *[f"tests/{f}" for f in L0_FILES]], env={"PH_RELEASE": "1"} if s.release else None)
    elif L == "L1":
        cov = ["--cov=core", "--cov=app", "--cov-branch", "--cov-report=term-missing:skip-covered"] if s.release else []
        rc = s.pytest(["tests", *np, "--ignore-glob=*test_browser*", "--ignore=tests/lab", "--ignore=tests/fuzz",
                       "-n", "8", *cov], timeout=900)
    elif L == "L2":
        rc = run_l2(s)
    elif L == "L3":
        k = ["-k", " or ".join(s.parts)] if s.parts else []
        rc = s.pytest(["tests/l3", *np, "-p", "no:randomly", "--timeout=600", *k], env={"PH_L3": "1"})
    elif L == "L4":
        rc = s.pytest(["tests/l4", *np, "-p", "no:randomly", "--timeout=1800"], env={"PH_L4": "1"}, timeout=3600)
    elif L == "L5":
        files = [f"tests/l5/test_{p}.py" for p in (s.parts or PLATFORMS)]
        rc = s.pytest([*files, *np, "-p", "no:randomly", "--timeout=2400"], env={"PH_L5": "1"}, timeout=5400)
    elif L == "hypothesis":
        rc = s.pytest(["tests/test_properties.py", *np, "-n", "8"], env={"PH_HYPOTHESIS": "deep"}, timeout=1800)
    elif L == "atheris":
        rc = run_atheris(s)
    elif L == "mutmut":
        rc = run_mutmut(s)
    elif L == "arch7":
        rc = s.sh([str(PY), str(TESTS / "arch7.py")], timeout=7200)
    else:
        raise ValueError(L)
    if s.status == "not run":
        s.status = "passed" if rc == 0 else ("INCOMPLETE" if rc == 5 else "FAILED")
    if not s.note:
        s.note = s.tail()


def run_l2(s: Step) -> int:
    with socket.socket() as sock:
        if sock.connect_ex(("127.0.0.1", L2_PORT)) == 0:
            s.status, s.note = "FAILED", f"port {L2_PORT} is in use (a dev server?); L2 starts its own with fake settings"
            return 1
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")} | L2_ENV

    def serve():
        with open(s.log, "a") as log:
            p = subprocess.Popen([PY, "-c", L2_SERVER],
                                 cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(60):
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", L2_PORT)) == 0:
                    return p, True
            time.sleep(0.5)
        return p, False

    def stop(p):
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(timeout=30)

    server, up = serve()
    try:
        if not up:
            s.status, s.note = "FAILED", "the page server didn't start (see log)"
            return 1
        files = sorted(str(p.relative_to(ROOT)) for p in TESTS.glob("test_browser*.py"))
        # The sound tests play for real, so they only run on an audio server picked for them: a silent
        # one, say, or PULSE_SERVER=default for the speakers.
        silent = "PULSE_SERVER" not in os.environ
        sound = ["tests/test_browser_sound.py", "tests/test_browser_everything.py"]
        if silent:
            files = [f for f in files if f not in sound]
        # Measured 2026-12-01 on 16 cores / 31 GB: about 0.55 GB per worker, waiting on page timers rather
        # than CPU. WebKit is slowest and timed out 5 of its tests at 16 workers (all pass alone), so it
        # gets its own pass at 4 (a test that waits for 60 real frames in 5 s failed at 6 and 8).
        # pytest-playwright 0.10.0 defines base_url in a way pytest 9.2 deprecates, and the suite's warnings-as-errors made that a setup error on every test; that one
        # warning is ignored.
        quiet = ["-W", "ignore:Session-scoped fixtures defined as instance methods:pytest.PytestRemovedIn10Warning"]
        base = [PY, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-o", "addopts=--timeout=30", *quiet, *files]
        rc_fast = s.sh([*[x for x in base if x not in sound], "--browser", "chromium", "--browser", "firefox", "-n", "16"], timeout=1800)
        fast = s.tail()
        if not silent:   # they keep time with real playback, which a busy machine can't
            rc_fast = s.sh([PY, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-o", "addopts=--timeout=30", *quiet, *sound,
                            "--browser", "chromium", "--browser", "firefox", "-n", "4"], timeout=1800) or rc_fast
            fast += " + sound: " + s.tail()
        # Files whose WebKit tests count real frames (60 in 5 s): they pass alone every time but not
        # next to other WebKit workers, so they run by themselves after the parallel pass.
        alone = ["tests/test_browser_output_safety.py"]
        rest = [x for x in base if x not in alone]   # --ignore doesn't apply to files named on the command line
        rc_webkit = s.sh([*rest, "--browser", "webkit", "-n", "4"], timeout=1800)
        webkit = s.tail()
        rc_webkit = s.sh([PY, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-o", "addopts=--timeout=30", *quiet,
                          *alone, "--browser", "webkit"], timeout=600) or rc_webkit
        webkit += " + alone: " + s.tail()
        # The pictures need a server nobody has used: ships the hangar tests saved would be in the ship menu.
        stop(server)
        server, up = serve()
        if not up:
            s.status, s.note = "FAILED", "the page server didn't come back for the pictures (see log)"
            return 1
        # The pixel baseline: scenes side by side (each worker has its own browsers).
        # WebKit steps the page clock ~50x slower and timed out at 12 jobs alongside the others, so it
        # runs after them with 4.
        rc_pixels = s.sh([PY, "-u", "tests/visual_baseline.py", "verify", "--engines", "chromium,firefox",
                          "--jobs", "12"], timeout=900)
        rc_pixels = s.sh([PY, "-u", "tests/visual_baseline.py", "verify", "--engines", "webkit", "--jobs", "4"],
                         timeout=1200) or rc_pixels
        pixels = "pixel baseline " + ("matches" if rc_pixels == 0 else "DIFFERS (see log)" if rc_pixels == 1
                                      else f"exit {rc_pixels}")
        s.note = (f"NOT RUN, PULSE_SERVER isn't set: {', '.join(sound)} | " if silent else "") + f"chromium+firefox: {fast} | webkit: {webkit} | {pixels}"[:400]
        rc = rc_fast or rc_webkit or rc_pixels
        if silent and not rc:
            s.status = "INCOMPLETE"
        return rc
    finally:
        stop(server)


def run_atheris(s: Step) -> int:
    if not FUZZ_PY.exists():
        s.status, s.note = "INCOMPLETE", "not run: tests/fuzz/.venv314 missing (see tests/fuzz/README.md)"
        return 0
    crashes = FUZZ / "crashes"
    before = set(crashes.rglob("finding-*")) if crashes.exists() else set()
    env = {**os.environ, "FUZZ_MODE": "collect", "PH_FUZZ_SRC": str(ROOT)}
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    procs = []
    for h in HARNESSES:
        (FUZZ / "corpus" / h).mkdir(parents=True, exist_ok=True)
        log = open(s.log.with_name(s.log.stem + f"-{h}.log"), "w")
        procs.append((h, log, subprocess.Popen(
            [str(FUZZ_PY), f"fuzz_{h}.py", f"corpus/{h}", "-max_total_time=180", "-rss_limit_mb=2048",
             "-print_final_stats=1"], cwd=FUZZ, env=env, stdout=log, stderr=subprocess.STDOUT)))
    bad = []
    for h, log, p in procs:
        try:
            if p.wait(timeout=400) != 0:
                bad.append(h)
        except subprocess.TimeoutExpired:
            p.kill()
            bad.append(h)
        log.close()
    new = sorted((set(crashes.rglob("finding-*")) if crashes.exists() else set()) - before)
    new = [p for p in new if p.suffix == ".txt"]
    with open(s.log, "a") as log:
        for p in new:
            log.write(f"{p.relative_to(TESTS)}: {p.read_text().splitlines()[0]}\n")
    if new or bad:
        s.status = "FAILED"
        s.note = (f"{len(new)} new finding(s) in tests/fuzz/crashes" if new else "") + \
                 (f"; harness exit: {', '.join(bad)}" if bad else "")
        return 1
    s.note = f"{len(HARNESSES)} harnesses x 3 min, nothing new"
    return 0


def run_mutmut(s: Step) -> int:
    prefixes = changed_functions(ARGS.since)
    if not prefixes:
        s.status, s.note = "passed", f"no app function changed since {ARGS.since}"
        return 0
    with open(s.log, "a") as log:
        log.write("changed functions:\n" + "".join(f"  {p}\n" for p in prefixes))
    rc = s.sh(["nice", "-n", "10", ROOT / ".venv/bin/mutmut", "run", "--max-children", "10",
               *[p + "__mutmut_*" for p in prefixes]], timeout=5400)
    if rc == 124:
        s.status, s.note = "FAILED", "mutmut timed out"
        return rc
    if rc == 0 and "failed to collect stats" in s.log.read_text():
        rc = 1   # mutmut 3 prints this and still exits 0 when the suite fails in its mutants/ copy
    if rc != 0:
        # mutmut exits non-zero when it can't run the suite at all (no mutant tested): never a pass
        s.status, s.note = "FAILED", f"mutmut run exited {rc}; see the log"
        return rc
    accepted = json.loads(MUTANT_BASELINE.read_text()) if MUTANT_BASELINE.exists() else {}
    found = survivors(prefixes)
    over = {p: v for p, v in found.items() if len(v) > accepted.get(p, 0)}
    with open(s.log, "a") as log:
        for p, v in found.items():
            log.write(f"{p}: {len(v)} surviving (accepted {accepted.get(p, 0)})"
                      + (f": {', '.join(v)}" if v else "") + "\n")
    if over:
        s.status = "FAILED"
        s.note = (f"new surviving mutants in {len(over)} of {len(prefixes)} changed functions; review with "
                  f"`mutmut show <name>`, then `run.py --accept-mutants --since {ARGS.since}` if harmless")
        return 1
    s.note = f"{len(prefixes)} changed functions, no new surviving mutant"
    return 0


# ── Main ─────────────────────────────────────────────────────────────────────

def latest_tag() -> str:
    return git("describe", "--tags", "--abbrev=0", "--match", "v*").strip()


def plan(args) -> tuple[list[tuple[str, list[str]]], list[str]]:
    lines, targets = [], set()
    pending = json.loads(PENDING.read_text()) if PENDING.exists() else {}
    if args.release:
        targets = {"L0", "L1", "L2", "L3", "L4", "hypothesis", "atheris", "mutmut", "arch7"}
        targets |= set(args.with_ or [])
        if pending:
            targets |= set(pending)
            lines.append("queued upstream signals: " + "; ".join(f"{t} ({n})" for t, n in pending.items()))
        lines.append(f"release run; mutmut on functions changed since {args.since}")
    if args.changed:
        files = changed_files(args.since)
        t, why, unmatched = select(files, args.since)
        targets |= t
        lines.append(f"{len(files)} changed file(s) against {args.since}")
        for target in sorted(why):
            lines.append(f"  {target:<14} <- {', '.join(sorted(set(why[target]))[:6])}")
        if unmatched:
            lines.append("  no rule matched (L0 and L1 only): " + ", ".join(unmatched[:10]))
        if pending:
            targets |= set(pending)
            lines.append("queued upstream signals: " + "; ".join(f"{t} ({n})" for t, n in pending.items()))
    for layer in args.layer or []:
        targets.add(layer)
    return steps_for(targets), lines


def check_targets(targets) -> None:
    ok = set(ORDER) | {f"L3:{p}" for p in PROVIDERS} | {f"L5:{p}" for p in PLATFORMS}
    bad = [t for t in targets if t not in ok]
    if bad:
        sys.exit(f"unknown target(s): {', '.join(bad)}; known: {', '.join(sorted(ok))}")


def in_scope(argv) -> None:
    """Re-run this command inside one capped systemd scope, unless already in it."""
    if os.environ.get("PH_RUN_SCOPED") == "1":
        return
    unit = f"ph-intercept-run-{datetime.now():%Y%m%d-%H%M%S}"
    os.execvp("systemd-run", ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}", *SCOPE,
                              "env", "PH_RUN_SCOPED=1", "nice", "-n", "5", sys.executable, *argv])


def main():
    global ARGS
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--changed", action="store_true")
    ap.add_argument("--release", action="store_true")
    ap.add_argument("--layer", action="append", metavar="TARGET")
    ap.add_argument("--with", dest="with_", action="append", metavar="TARGET", help="add a target to --release")
    ap.add_argument("--since", help="base for --changed (origin/develop) and mutmut (release: the latest v* tag)")
    ap.add_argument("--upstream", action="store_true", help="also report newer upstream versions (tests/watch.py)")
    ap.add_argument("--plan", action="store_true", help="print what would run, run nothing")
    ap.add_argument("--accept-mutants", action="store_true")
    ARGS = args = ap.parse_args()
    args.since = args.since or (latest_tag() if args.release or args.accept_mutants else "origin/develop")

    if args.accept_mutants:
        prefixes = changed_functions(args.since)
        found = survivors(prefixes)
        base = json.loads(MUTANT_BASELINE.read_text()) if MUTANT_BASELINE.exists() else {}
        for p, v in found.items():
            print(f"  {p}: {len(v)} accepted")
            base[p] = len(v)
        MUTANT_BASELINE.write_text(json.dumps(dict(sorted(base.items())), indent=1, ensure_ascii=False) + "\n")
        return 0
    if not (args.changed or args.release or args.layer):
        ap.error("pick --changed, --layer, or --release")
    check_targets((args.layer or []) + (args.with_ or []))

    steps, notes = plan(args)
    head = git("rev-parse", "--abbrev-ref", "HEAD").strip() + " " + git("rev-parse", "--short", "HEAD").strip()
    dirty = " (with uncommitted changes)" if git("status", "--porcelain", "--untracked-files=no").strip() else ""
    print(f"checkout: {head}{dirty}")
    for n in notes:
        print(n)
    total = sum(MINUTES[l] * (len(p) if l == "L5" and p else 4 if l == "L5" else 1) for l, p in steps)
    print("steps: " + (", ".join(l + (":" + ",".join(p) if p else "") for l, p in steps) or "none")
          + f"  (about {total:.0f} min)")
    if args.plan or not steps:
        return 0

    in_scope(sys.argv)
    RUNS.mkdir(exist_ok=True)
    lock = open(RUNS / ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("another run.py is running (tests/runs/.lock)")
    mode = "release" if args.release else "changed" if args.changed else "layer"
    run_dir = RUNS / f"{datetime.now():%Y-%m-%d-%H%M%S}-{mode}"
    run_dir.mkdir()
    latest = RUNS / "latest"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    latest.symlink_to(run_dir.name)
    (run_dir / "plan.txt").write_text(f"checkout: {head}{dirty}\n" + "\n".join(notes) + "\n")
    if args.release or args.upstream:
        r = subprocess.run([str(PY), str(TESTS / "watch.py")], capture_output=True, text=True, timeout=600)
        (run_dir / "upstream.txt").write_text(r.stdout + r.stderr)
        print(r.stdout.rstrip())

    results, t0 = [], time.monotonic()
    for n, (layer, parts) in enumerate(steps, 1):
        s = Step(layer, parts, args.release, run_dir, n)
        started = time.monotonic()
        print(f"[{datetime.now():%H:%M:%S}] {s.name} ...", flush=True)
        try:
            run_step(s)
        except Exception as exc:   # a broken step must not stop the rest of an unattended run
            s.status, s.note = "FAILED", f"run.py error: {type(exc).__name__}: {exc}"[:160]
        s.secs = time.monotonic() - started
        print(f"[{datetime.now():%H:%M:%S}] {s.name}: {s.status} ({s.secs / 60:.1f} min) {s.note}", flush=True)
        results.append(s)

    if PENDING.exists():
        pending = json.loads(PENDING.read_text())
        for s in results:
            if s.status == "passed":
                for t in list(pending):
                    layer, _, part = t.partition(":")
                    if layer == s.layer and (not s.parts or part in s.parts):
                        del pending[t]
        PENDING.write_text(json.dumps(pending, indent=2) + "\n")

    failed = [s for s in results if s.status == "FAILED"]
    partial = [s for s in results if s.status not in ("passed", "FAILED")]
    summary = [f"run {run_dir.name}: {head}{dirty}", *notes, ""]
    summary += [f"{s.name:<22} {s.status:<10} {s.secs / 60:5.1f} min  {s.note}" for s in results]
    summary += ["", f"total {(time.monotonic() - t0) / 60:.1f} min; " +
                "; ".join([f"FAILED: {', '.join(s.name for s in failed)}"] * bool(failed)
                          + [f"NOT EVERYTHING RAN: {', '.join(s.name for s in partial)}"] * bool(partial) or ["ALL PASSED"]),
                f"logs: {run_dir}"]
    (run_dir / "summary.txt").write_text("\n".join(summary) + "\n")
    print("\n" + "\n".join(summary))
    return 1 if failed or partial else 0


if __name__ == "__main__":
    sys.exit(main())
