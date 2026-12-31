"""Canvas pixel-baseline harness.

Why this exists
---------------
The Playwright tests in tests/test_browser*.py assert behaviour, not pixels. render() is entirely drawing code, so a refactor that moves the
HUD 1px, drifts a colour, or drops a draw call passes every one of them green.

This harness closes that gap: it renders a fixed set of scenes under a fully
virtual clock, hashes the canvas bitmap, and compares against a stored baseline.

Determinism
-----------
Nothing here touches production code paths. An init script (INIT) replaces
requestAnimationFrame with a manual pump and points performance.now(), Date.now()
and new Date() at the same virtual counter, so rAF's timestamp argument and every
event timestamp share one timeline. Math.random is a seeded LCG.

Validated before use: 3 independent page loads produce byte-identical PNGs, and
mutating game.js (1px offset / 0.01 alpha drift / dropped draw call) moves the
hash in all three cases. A harness that cannot fail is not a gate.

Usage
-----
Requires the dev server on http://localhost:8000. Baselines are per-engine: the
same correct code rasterises differently on chromium/firefox/webkit.

    python3 tests/visual_baseline.py capture   # write baseline
    python3 tests/visual_baseline.py verify    # compare against baseline
    python3 tests/visual_baseline.py verify --write-diffs  # dump changed PNGs
"""

import argparse
import base64
import hashlib
import json
import os
import pathlib
import sys

from playwright.sync_api import sync_playwright

# PH_BASE lets the same baseline be replayed against a container build, to prove
# the packaged image renders identically to the dev server.
BASE = os.environ.get("PH_BASE", "http://localhost:8000")
HERE = pathlib.Path(__file__).parent
BASELINE = HERE / "visual_baseline.json"
DIFFDIR = HERE / "_visual_diffs"

# __MOCK_JSON__ is replaced with the per-scene mock payload. Deliberately not
# %-formatting: the JS below contains a % operator that would collide with it.
INIT_TEMPLATE = r"""
(() => {
  const MOCK = __MOCK_JSON__;

  let vnow = 0;
  const FRAME = 1000 / 60;

  let s = 987654321;
  Math.random = () => { s = (s * 1103515245 + 12345) & 0x7fffffff; return s / 0x7fffffff; };

  const T0 = 1750000000000;   // fixed wall clock; _secsUntilMidnight() depends on it
  performance.now = () => vnow;
  const RealDate = Date;
  window.Date = class extends RealDate {
    constructor(...a) { super(...(a.length ? a : [T0 + vnow])); }
    static now() { return T0 + vnow; }
  };

  // ── Virtual timers ──────────────────────────────────────────────────────
  // rAF, setTimeout and setInterval all fire off `vnow`. game.js uses 18
  // setTimeouts (900ms..5000ms) that would otherwise fire on wall-clock and
  // race the frame pump.
  let rafQ = [];
  window.requestAnimationFrame = (cb) => { rafQ.push(cb); return rafQ.length; };
  window.cancelAnimationFrame = () => {};

  let timers = [], tid = 1;
  window.setTimeout = (fn, ms) => {
    timers.push({id: tid, due: vnow + (ms || 0), fn, every: null}); return tid++;
  };
  window.setInterval = (fn, ms) => {
    timers.push({id: tid, due: vnow + (ms || 0), fn, every: Math.max(1, ms || 1)}); return tid++;
  };
  window.clearTimeout = window.clearInterval = (id) => {
    timers = timers.filter(t => t.id !== id);
  };

  const err = (e) => (window.__errs ||= []).push(String(e && e.stack || e));

  // ── In-page network stubs ───────────────────────────────────────────────
  // Mocking via Playwright's page.route() runs the handler in the Python
  // process, so resolution timing depends on IPC latency and races the pump.
  // Serving from inside the page keeps everything on the microtask queue.
  const realFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    const u = String(url && url.url || url);
    const key = Object.keys(MOCK.routes).find(k => u.includes(k));
    if (!key) return realFetch(url, opts);   // static assets pass through
    const body = MOCK.routes[key];
    return Promise.resolve({
      ok: true, status: 200,
      json: () => Promise.resolve(body),
      text: () => Promise.resolve(JSON.stringify(body)),
    });
  };

  class FakeES {
    constructor(url) {
      this.url = url; this.readyState = 0;
      this.onopen = this.onmessage = this.onerror = null;
      // Deliver on a virtual timer so ordering vs the frame pump is fixed.
      window.setTimeout(() => {
        this.readyState = 1;
        if (this.onopen) { try { this.onopen({}); } catch (e) { err(e); } }
        if (this.onmessage) {
          try { this.onmessage({data: JSON.stringify(MOCK.events)}); } catch (e) { err(e); }
        }
      }, 50);
    }
    close() { this.readyState = 2; }
    addEventListener() {} removeEventListener() {}
  }
  window.EventSource = FakeES;

  // ── Pump ────────────────────────────────────────────────────────────────
  // Async so the microtask queue drains between frames; fetch stubs resolve as
  // microtasks and their .then handlers must run before the next frame.
  // webkit defers canvas rasterisation, so a single read at the end replays the
  // whole accumulated display list: measured 255s for a 600-frame scene, and the
  // cost tracked frames drawn rather than pixels read (1920x1080 was no dearer
  // than 1280x800). A cheap 1x1 read every FLUSH_EVERY frames forces incremental
  // rasterisation and takes that 600-frame scene to 23s. Reading pixels cannot
  // change them, so chromium and firefox output is unaffected.
  const FLUSH_EVERY = 30;
  const flush = () => {
    const c = document.getElementById('pihole-canvas');
    if (c) { try { c.getContext('2d').getImageData(0, 0, 1, 1); } catch (e) {} }
  };

  window.__advance = async (n) => {
    for (let i = 0; i < n; i++) {
      vnow += FRAME;
      const due = timers.filter(t => t.due <= vnow).sort((a, b) => a.due - b.due || a.id - b.id);
      for (const t of due) {
        if (t.every === null) timers = timers.filter(x => x.id !== t.id);
        else t.due = vnow + t.every;
        try { t.fn(); } catch (e) { err(e); }
      }
      const batch = rafQ; rafQ = [];
      for (const cb of batch) { try { cb(vnow); } catch (e) { err(e); } }
      for (let k = 0; k < 4; k++) await null;   // drain microtasks
      if ((i + 1) % FLUSH_EVERY === 0) flush();
    }
  };

  window.__PH_TEST = true;
})();
"""

STATS = {"percent": 18.5, "queries": 2000, "blocked": 370, "gravity": 120000,
         "blocking": True, "block_timer": None}
EVENTS = [
    {"domain": "ads.example.com", "status": "blocked", "source": "blocked", "client": "testpc"},
    {"domain": "cdn.example.net", "status": "allowed", "source": "allowed", "client": "testpc"},
]


def mock_payload(two_player, override=None):
    """Route-substring -> JSON body. Matched by `includes`, longest paths first
    is unnecessary here because every key is unambiguous."""
    payload = {
        "routes": {
            "/api/ships": {"ships": [], "trash": [], "versions": {}, "writable": True, "limits": None, "read_only": False},
            "/api/pihole/stats": STATS,
            "/api/pihole/toggle": {"blocking": True},
            "/api/pihole/gravity-update": {"ok": True},
            "/api/pihole2/stats": STATS,
            "/api/pihole2/toggle": {"blocking": True},
            "/api/pihole2/gravity-update": {"ok": True},
            "/api/2p/status": {
                "enabled": two_player, "mode": "local" if two_player else "off",
                "configured": two_player, "error": None},
            "/api/2p/mode": {"ok": True, "mode": "local"},
        },
        "events": EVENTS,
    }
    if override:
        for path, patch in override.items():
            payload["routes"][path] = {**payload["routes"][path], **patch}
    if os.environ.get("PH_NO_STARS"):
        # A body without stars makes the star setup fail the same way in any build, so no build
        # spends seeded Math.random calls on star twinkle phases. For comparing builds whose
        # star data differs: the game canvas then sees the same random sequence in both.
        payload["routes"]["/static/stars-lite.json"] = {}
    return payload


# ── Scenes ────────────────────────────────────────────────────────────────────
# Each scene: (name, viewport, two_player, frames, driver). `driver` runs after
# the game is live and may call __phTest / click DOM affordances. Scenes are
# chosen to cover the code render() actually contains: the HUD strip and its four
# menus (~1000 lines), the carrier, the ship, the P2 mirror, and the vignette.

VP_DESKTOP = {"width": 1280, "height": 800}
VP_WIDE = {"width": 1920, "height": 1080}
VP_MOBILE = {"width": 390, "height": 844}
VP_RPI = {"width": 800, "height": 480}


def _drive(page, js):
    page.evaluate(js)


SCENES = [
    # Baseline render at several points so carrier/ship animation phases differ.
    ("1p_early", VP_DESKTOP, False, 60, None),
    ("1p_settled", VP_DESKTOP, False, 240, None),
    ("1p_late", VP_DESKTOP, False, 600, None),
    # The four canvas menus: the bulk of the code being extracted.
    ("1p_menu_settings", VP_DESKTOP, False, 240, "window.__phTest.openMenu('settings')"),
    ("1p_menu_bg_flyout", VP_DESKTOP, False, 240, "window.__phTest.openMenu('bg')"),
    ("1p_menu_ship", VP_DESKTOP, False, 240, "window.__phTest.openMenu('ship')"),
    ("1p_menu_shield", VP_DESKTOP, False, 240, "window.__phTest.openMenu('shield')"),
    # Intercept off: drives the powerdown path and the full-screen vignette.
    ("1p_intercept_off", VP_DESKTOP, False, 300, "window.__phTest.setBlocking(false)"),
    # The stats poll reconciles block_timer, so the mock must report the timer
    # too; otherwise this scene collapses onto 1p_intercept_off and silently
    # stops covering the HUD countdown branch (render() `_hasTimer`).
    ("1p_intercept_timer", VP_DESKTOP, False, 300, "window.__phTest.setBlocking(false, 300)",
     {"/api/pihole/stats": {"blocking": False, "block_timer": 300}}),
    # Layout breakpoints: HUD column thresholds branch on INTEL_W / OPT_W.
    ("1p_wide", VP_WIDE, False, 240, None),
    ("1p_mobile", VP_MOBILE, False, 240, None),
    ("1p_rpi", VP_RPI, False, 240, None),
    ("1p_mobile_settings", VP_MOBILE, False, 240, "window.__phTest.openMenu('settings')"),
    ("1p_rpi_ship", VP_RPI, False, 240, "window.__phTest.openMenu('ship')"),
    # 2P: two-row HUD, P2 ship, P2 entities, per-half vignette. This is the
    # surface refactor #2 rewrites, so it gets the most coverage.
    ("2p_early", VP_DESKTOP, True, 60, None),
    ("2p_settled", VP_DESKTOP, True, 240, None),
    ("2p_late", VP_DESKTOP, True, 600, None),
    ("2p_wide", VP_WIDE, True, 240, None),
    ("2p_mobile", VP_MOBILE, True, 240, None),
    ("2p_menu_settings", VP_DESKTOP, True, 240, "window.__phTest.openMenu('settings')"),
    ("2p_menu_ship", VP_DESKTOP, True, 240, "window.__phTest.openMenu('ship')"),
    ("2p_p1_off", VP_DESKTOP, True, 300, "window.__phTest.setBlocking(false)"),
    ("2p_p2_off", VP_DESKTOP, True, 300, "window.__phTest.setP2Blocking(false)"),
    ("2p_both_off", VP_DESKTOP, True, 300,
     "window.__phTest.setBlocking(false); window.__phTest.setP2Blocking(false)"),
]


def capture_scene(browser, scene, want_png=False):
    name, vp, two_p, frames, driver = scene[:5]
    override = scene[5] if len(scene) > 5 else None
    ctx = browser.new_context(viewport=vp, device_scale_factor=1)
    ctx.add_init_script(INIT_TEMPLATE.replace(
        "__MOCK_JSON__", json.dumps(mock_payload(two_p, override))))
    # Skip the splash: it is a separate canvas with its own lifecycle and is not
    # part of what render() draws.
    ctx.add_init_script("try { sessionStorage.setItem('ph_splash_t','9'.repeat(15)); } catch(e){}")
    page = ctx.new_page()
    page.goto(BASE, wait_until="domcontentloaded")
    page.wait_for_function("typeof window.__advance === 'function'", timeout=60000)
    # Text is drawn with web fonts; the pump must not start before they're in, or a fast-loading
    # build draws its first frames in the fallback font on some runs and not others.
    page.evaluate("() => document.fonts.ready.then(() => true)")   # generous: WebKit under load; pixels run on a virtual clock, so waiting longer changes nothing

    # Boot to a live state, then drive, then advance to the capture point. Every
    # step is clock-driven; the only wait_for_function is on a state predicate.
    page.evaluate("() => window.__advance(30)")
    page.wait_for_function("() => window.__phTest !== undefined", timeout=60000)   # generous: WebKit under load; pixels run on a virtual clock, so waiting longer changes nothing
    if two_p:
        page.evaluate("() => window.__advance(180)")
        page.wait_for_function(
            "() => window.__phTest.state().twoPlayerMode !== 'off'", timeout=60000)   # generous: WebKit under load; pixels run on a virtual clock, so waiting longer changes nothing
    if driver:
        page.evaluate("() => window.__advance(90)")
        page.evaluate(driver)
    page.evaluate(f"() => window.__advance({frames})")

    # Hash the raw RGBA buffer in-page rather than encoding a PNG. webkit's
    # headless toDataURL takes ~45s per call (chromium: milliseconds), which alone
    # put a 24-scene run past 15 minutes. Hashing the buffer is also strictly more
    # sensitive, since no encoder gets to normalise anything. PNGs are only pulled
    # when --write-diffs actually needs a picture.
    digest = page.evaluate("""() => {
      const c = document.getElementById('pihole-canvas');
      const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
      // FNV-1a over the buffer, carried in two 32-bit halves.
      let h1 = 0x811c9dc5, h2 = 0x01000193;
      for (let i = 0; i < d.length; i++) {
        h1 ^= d[i]; h1 = Math.imul(h1, 0x01000193);
        h2 = Math.imul(h2 ^ d[i], 0x85ebca6b);
      }
      const hex = (n) => (n >>> 0).toString(16).padStart(8, '0');
      return hex(h1) + hex(h2) + ':' + c.width + 'x' + c.height;
    }""")
    png = None
    if want_png:
        png = page.evaluate("() => document.getElementById('pihole-canvas').toDataURL('image/png')")
    errs = page.evaluate("() => window.__errs || []")
    state = page.evaluate("() => window.__phTest ? window.__phTest.state() : null")
    ctx.close()
    return {
        "hash": hashlib.sha256(digest.encode()).hexdigest(),
        "png": png,
        "errors": errs,
        "state": state,
    }


ENGINES = ("chromium", "firefox", "webkit")


def run_engine(p, engine, want_png=False):
    """Capture every scene on one engine. Baselines are per-engine: the same
    correct code rasterises differently on each (font hinting, gradient dithering,
    antialiasing), so hashes are only ever comparable within an engine."""
    results = {}
    browser = getattr(p, engine).launch()
    for scene in SCENES:
        r = capture_scene(browser, scene, want_png)
        results[scene[0]] = r
        flag = f"  [!] {len(r['errors'])} js errors" if r["errors"] else ""
        print(f"  [{engine:<8}] {r['hash'][:16]}  {scene[0]}{flag}")
        if r["errors"]:
            for e in r["errors"][:2]:
                print(f"        {e}")
    browser.close()
    return results


def _worker(tasks, results, want_png):
    """One process: its own Playwright and browsers, pulling (engine, scene) tasks until none are left.
    The `with` block closes every browser it opened, whatever happens."""
    import queue
    by_name = {sc[0]: sc for sc in SCENES}
    with sync_playwright() as p:
        browsers = {}
        while True:
            try:
                engine, name = tasks.get_nowait()
            except queue.Empty:
                break
            try:
                if engine not in browsers:
                    browsers[engine] = getattr(p, engine).launch()
                results.put((engine, name, capture_scene(browsers[engine], by_name[name], want_png)))
            except Exception as exc:   # a failed scene is reported, never silently dropped
                results.put((engine, name, {"hash": f"error: {type(exc).__name__}", "png": None,
                                            "errors": [f"{type(exc).__name__}: {exc}"[:300]], "state": None}))
        for b in browsers.values():
            b.close()


def run_all(engines, want_png=False, jobs=1):
    if jobs <= 1:
        out = {}
        with sync_playwright() as p:
            for engine in engines:
                out[engine] = run_engine(p, engine, want_png)
        return out
    # Scenes are independent (each gets a fresh context), so they can run side by side. WebKit steps
    # the virtual clock about 50x slower than Chromium, and 2-player scenes advance the most frames,
    # so those go first and the quick ones fill in around them.
    import multiprocessing as mp
    ctx = mp.get_context("spawn")
    tasks, results = ctx.Queue(), ctx.Queue()
    cost = lambda t: ((t[0] == "webkit") * 10 + (t[0] == "firefox") * 2, t[1].startswith("2p"))
    todo = sorted(((e, sc[0]) for e in engines for sc in SCENES), key=cost, reverse=True)
    for t in todo:
        tasks.put(t)
    procs = [ctx.Process(target=_worker, args=(tasks, results, want_png)) for _ in range(min(jobs, len(todo)))]
    for pr in procs:
        pr.start()
    got = {}
    for _ in todo:
        engine, name, r = results.get(timeout=900)
        got[(engine, name)] = r
        flag = f"  [!] {len(r['errors'])} js errors" if r["errors"] else ""
        print(f"  [{engine:<8}] {r['hash'][:16]}  {name}{flag}", flush=True)
        for e in r["errors"][:2]:
            print(f"        {e[:300]}", flush=True)
    for pr in procs:
        pr.join(timeout=60)
        if pr.is_alive():
            pr.terminate()
    return {e: {sc[0]: got[(e, sc[0])] for sc in SCENES} for e in engines}


def report_engine(engine, results, old_all, mode, write_diffs):
    """Compare one engine against its own baseline slice. Returns (ok, has_errors)."""
    err_scenes = {k: v["errors"] for k, v in results.items() if v["errors"]}
    if err_scenes:
        print(f"[{engine}] WARNING: JS errors in {len(err_scenes)} scene(s): {list(err_scenes)}")

    # Two scenes with the same hash render identically, so one is not covering
    # what its name claims. Caught 1p_intercept_timer collapsing onto
    # 1p_intercept_off when the mock failed to report block_timer.
    by_hash = {}
    for k, v in results.items():
        by_hash.setdefault(v["hash"], []).append(k)
    dupes = [v for v in by_hash.values() if len(v) > 1]
    if dupes:
        print(f"[{engine}] {len(dupes)} group(s) render identically "
              f"(one is not testing what it claims): {dupes}")

    if mode == "capture":
        print(f"[{engine}] captured {len(results)} scenes")
        return not dupes, bool(err_scenes)

    old = old_all.get(engine)
    if not old:
        print(f"[{engine}] NO BASELINE for this engine. Run 'capture' first.")
        return False, bool(err_scenes)

    changed = [n for n in old if n in results and old[n]["hash"] != results[n]["hash"]]
    missing = [n for n in old if n not in results]
    new = [n for n in results if n not in old]

    if write_diffs and changed:
        d = DIFFDIR / engine
        d.mkdir(parents=True, exist_ok=True)
        for n in changed:
            if results[n]["png"]:
                (d / f"{n}.png").write_bytes(base64.b64decode(results[n]["png"].split(",", 1)[1]))
        print(f"[{engine}] wrote {len(changed)} changed scene PNGs to {d}")

    if changed or missing or new or dupes:
        if changed:
            print(f"[{engine}] PIXEL REGRESSION in {len(changed)}/{len(old)} scene(s):")
            for n in changed:
                print(f"    {n}\n      baseline {old[n]['hash'][:16]}  now {results[n]['hash'][:16]}")
                if old[n]["state"] != results[n]["state"]:
                    print(f"      state also differs: {old[n]['state']} -> {results[n]['state']}")
        if missing:
            print(f"[{engine}] MISSING scenes: {missing}")
        if new:
            print(f"[{engine}] not in the baseline, so not checked: {new}")
        return False, bool(err_scenes)

    print(f"[{engine}] PASS: all {len(old)} scenes pixel-identical to baseline")
    return True, bool(err_scenes)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["capture", "verify"])
    ap.add_argument("--engines", default=",".join(ENGINES),
                    help=f"comma-separated subset of {','.join(ENGINES)} (default: all)")
    ap.add_argument("--write-diffs", action="store_true",
                    help="on verify, dump changed scenes as PNGs for eyeballing")
    ap.add_argument("--jobs", type=int, default=1,
                    help="scenes to run side by side, each worker with its own browsers (default 1)")
    args = ap.parse_args()

    engines = [e.strip() for e in args.engines.split(",") if e.strip()]
    bad = [e for e in engines if e not in ENGINES]
    if bad:
        print(f"Unknown engine(s): {bad}; valid: {list(ENGINES)}")
        return 2

    print(f"Running {len(SCENES)} scenes x {len(engines)} engine(s) "
          f"({', '.join(engines)}, headless) against {BASE} ...")
    all_results = run_all(engines, want_png=args.write_diffs, jobs=args.jobs)
    print()

    old_all = {}
    if BASELINE.exists():
        old_all = json.loads(BASELINE.read_text())
        # Tolerate the pre-multi-engine layout ({scene: {...}}) by reading it as chromium.
        if old_all and "hash" in next(iter(old_all.values()), {}):
            old_all = {"chromium": old_all}

    ok_all, errs_all = True, False
    for engine in engines:
        ok, errs = report_engine(engine, all_results[engine], old_all, args.mode, args.write_diffs)
        ok_all &= ok
        errs_all |= errs

    if args.mode == "capture":
        merged = dict(old_all)   # keep baselines for engines not captured this run
        for engine in engines:
            merged[engine] = {k: {"hash": v["hash"], "state": v["state"]}
                              for k, v in all_results[engine].items()}
        BASELINE.write_text(json.dumps(merged, indent=2, sort_keys=True))
        print(f"\nBaseline written: {BASELINE} "
              f"({len(SCENES)} scenes x {len(merged)} engine(s): {', '.join(sorted(merged))})")
        return 1 if errs_all else 0

    print()
    print("OVERALL: PASS" if ok_all else "OVERALL: FAIL")
    return 0 if (ok_all and not errs_all) else 1


if __name__ == "__main__":
    sys.exit(main())
