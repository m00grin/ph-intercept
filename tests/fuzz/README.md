# Fuzzing with Atheris

Coverage-guided fuzzing of the parsing code, on Python 3.14 (Atheris 3.1.0 has no 3.15 wheels).
The Python it needs, the corpus, and any crash inputs stay on your machine (tests/.gitignore).

| Harness | What it feeds | Rules (oracles) |
|---|---|---|
| fuzz_pihole.py | /stats/summary, /dns/blocking, /queries (live poll), /queries + /search (scan) | stats are numbers or None as the route sends them (app._stats_payload); events well formed (test_properties check_event); scan summary consistent and sendable as JSON |
| fuzz_adguard.py | /stats, /status, /filtering/status, /querylog, /filtering/check_host | same |
| fuzz_technitium.py | dashboard/stats/get, settings/get, logs/query, allowed/blocked list | same |
| fuzz_telltale.py | stats, query rows, the live stream | same |
| fuzz_blocky.py | /api/blocking/status, /api/stats, one log row as bytes | same, plus no short row accepted |
| fuzz_blocky_csv.py | the CSV log as files: tail across two writes, scan file search | tail delivers every complete row (model: split on newline), no domain echoed from the reason, scan summary rules |
| fuzz_settings.py | core/config.py re-read under a fuzzed environment; RETURN_URL; root_url, display_url | startup never raises; RETURN_URL never a script link (separate WHATWG reading); a URL password never in a dashboard link or log line |
| fuzz_times.py | AdGuard, Technitium, Blocky times; banner.elapsed | never raise; exact moment for a well-formed time (calendar.timegm reference, Go RFC3339Nano with offsets for AdGuard) |
| fuzz_scan_summary.py | core.scan.summarize records; resolve() | test_scan_summary_is_consistent, busiest first, HIDE_DOMAIN keeps match text out |

Harnesses load the app from `PH_FUZZ_SRC` (default: this checkout)
under fake settings only (`.invalid` hosts, made-up passwords, a temp log folder).

## Setup

```bash
cd tests/fuzz
python3 -m venv .uvtool && .uvtool/bin/pip install uv
UV_PYTHON_INSTALL_DIR=$PWD/.pythons .uvtool/bin/uv python install 3.14
.pythons/cpython-3.14-linux-x86_64-gnu/bin/python3.14 -m venv .venv314
.venv314/bin/pip install typing_extensions==4.16.0
.venv314/bin/pip install --require-hashes -r ../../requirements.txt
.venv314/bin/pip install atheris==3.1.0
```

## Run

Always inside one capped scope:

```bash
systemd-run --user --scope -p MemoryMax=16G -p CPUQuota=800% bash -c '
for h in pihole adguard technitium blocky blocky_csv telltale settings times scan_summary; do
  mkdir -p corpus/$h
  FUZZ_MODE=collect .venv314/bin/python fuzz_$h.py corpus/$h -max_total_time=300 -rss_limit_mb=2048 > /tmp/fuzz-$h.log 2>&1 &
done; wait'
```

- `FUZZ_MODE=stop` (default): the first broken rule is a libFuzzer crash. Use it to reproduce one input:
  `.venv314/bin/python fuzz_pihole.py crashes/pihole/finding-...`
- `FUZZ_MODE=collect`: each broken rule is saved once (crashes/<harness>/finding-*, with a .txt traceback) and the run goes on.
- `FUZZ_CRASH_DIR` moves the crash folder (used for the planted-bug proofs, so they never mix with real findings).

Each process measured at about 70 MB, flat over 5 minutes. Speeds: 400/s (settings, re-imports config) to 28,000/s (times).

## Rules that stand

No findings log. Crash inputs stay here, go in the run summary, and are deleted once fixed.
Harnesses never see real secrets or addresses. Every finding becomes a regression test in tests/test_fuzz_findings.py.
