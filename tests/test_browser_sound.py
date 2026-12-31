"""Sound, turned on for real: on a home network address (plain http, where browsers have no AudioWorklet),
through quick clicking, failed downloads, and audio the browser holds until a tap."""
import random
import re
from pathlib import Path

import pytest
from playwright.sync_api import Page

pytestmark = pytest.mark.timeout(120)   # these wait on real sound, which starts late on a busy machine

PORT = 8005
LOCAL = f"http://localhost:{PORT}/"
NO_WORKLET = """() => {
  for (const C of [window.BaseAudioContext, window.AudioContext]) if (C) delete C.prototype.audioWorklet;
  delete window.AudioWorkletNode;
}"""
COUNT = """() => {
  window.__made = [];
  const Real = window.AudioContext;
  window.AudioContext = class extends Real { constructor(...a) { super(...a); window.__made.push(this); } };
  window.__loud = () => 0;
  const plug = AudioNode.prototype.connect;
  AudioNode.prototype.connect = function (to, ...r) {
    if (to instanceof AudioDestinationNode) {
      const an = this.context.createAnalyser(); an.fftSize = 8192; plug.call(this, an);
      const was = window.__loud, b = new Float32Array(8192);
      window.__loud = () => { an.getFloatTimeDomainData(b); return Math.max(was(), an.context.state === 'running' ? Math.max(...b.map(Math.abs)) : 0); };
      const mute = this.context.createGain(); mute.gain.value = 0; plug.call(this, mute); return plug.call(mute, to);
    }
    return plug.call(this, to, ...r);
  };
}"""
LIVE = "() => window.__made.filter(c => c.state === 'running').length"
OPEN = "() => window.__made.filter(c => c.state !== 'closed').length"


@pytest.fixture
def errors(page: Page):
    seen = []
    page.on("pageerror", lambda e: seen.append(str(e)))
    page.on("console", lambda m: seen.append(m.text) if m.type in ("error", "warning") and "ound" in m.text else None)
    return seen


def visit(page: Page, url=LOCAL, before=()):
    page.add_init_script("{ const w = console.warn; console.warn = (...a) => w.call(console, a.map(x => (x && x.message) || x).join(' ')); }")
    page.add_init_script("(" + COUNT + ")()")
    for script in before:
        page.add_init_script("(" + script + ")()")
    page.goto(url)
    page.wait_for_function("() => !document.getElementById('splash-canvas')", timeout=20000)
    page.evaluate("() => PhSettings.open()")
    page.wait_for_selector("#settings-win .set-pill")


def switch(page):
    page.locator("#settings-win .set-pill").first.click()


def wait_on(page):
    page.wait_for_function("() => PhSound.loaded && PhSound.state() === 'on'", timeout=30000)


def noise(page):
    """Something to hear: the busiest thing the game asks for."""
    page.evaluate("() => { for (let i = 0; i < 6; i++) PhSound.ship('a' + i + '.example', i % 2 === 0, 0.5, () => 0.5, 1, 'tv'); }")


MOODS = {"nebula": "PS1", "deep": "PS2", "crystal": "N64"}


@pytest.mark.parametrize("mood", MOODS)
@pytest.mark.parametrize("worklet", [True, False], ids=["https", "plain-http"])
def test_every_mood_can_be_heard(page: Page, errors, worklet, mood):
    page.add_init_script(f"localStorage.setItem('ph_sound_mix', JSON.stringify({{scape: '{mood}'}}))")
    visit(page, before=() if worklet else (NO_WORKLET,))
    switch(page)
    wait_on(page)
    assert page.evaluate("() => PhSound.debug().path") == ("worklet" if worklet else "worker")
    page.wait_for_timeout(1000)
    noise(page)
    page.wait_for_function("() => window.__loud() > 0.003", timeout=15000)
    assert page.evaluate("() => window.__loud()") <= 0.9
    assert not errors


def test_home_network_address(page: Page, errors, browser_name):
    if browser_name != "chromium":
        pytest.skip("only Chromium can be pointed at a made-up name; the others run with the worklet taken away")
    visit(page, f"http://ph.test:{PORT}/")
    assert page.evaluate("() => !isSecureContext && !('audioWorklet' in BaseAudioContext.prototype)")
    switch(page)
    wait_on(page)
    noise(page)
    page.wait_for_function("() => window.__loud() > 0.003", timeout=15000)
    assert not errors


def test_blocks_join_without_a_seam(page: Page):
    """The plain-http path books 512-frame blocks end to end. That has to equal one long recording."""
    page.goto(LOCAL)
    worst = page.evaluate("""async () => {
      let worst = 0;
      for (const rate of [44100, 48000]) {
        const n = 512 * 60, x = Float32Array.from({ length: n }, (_, i) => 0.5 * Math.sin(i * 0.31));
        const c = new OfflineAudioContext(1, n + 4096, rate);
        for (let k = 0; k < n; k += 512) {
          const b = c.createBuffer(1, 512, rate), s = c.createBufferSource();
          b.copyToChannel(x.subarray(k, k + 512), 0); s.buffer = b; s.connect(c.destination); s.start((k + 1000) / rate);
        }
        const out = (await c.startRendering()).getChannelData(0);
        for (let i = 0; i < n; i++) worst = Math.max(worst, Math.abs(out[i + 1000] - x[i]));
      }
      return worst; }""")
    assert worst < 1e-4


GUARD_IN = """() => {
  const plug = AudioNode.prototype.connect, top = Math.pow(10, -1 / 20);
  window.__guard = { peak: 0, over: 0, reads: 0, top };
  AudioNode.prototype.connect = function (to, ...r) {
    if (to instanceof WaveShaperNode) {
      const an = this.context.createAnalyser(); an.fftSize = 32768; plug.call(this, an);
      const b = new Float32Array(32768);
      setInterval(() => { an.getFloatTimeDomainData(b); __guard.reads++;
        for (const x of b) { const v = Math.abs(x); if (v > __guard.peak) __guard.peak = v; if (v > top) __guard.over++; } }, 200);
    }
    return plug.call(this, to, ...r);
  };
}"""


GUARDED = """({ rate, gain, parts, worker, worklet }) => {
  // The real spu-worker.js and the real guard, with a known sound in place of the chip.
  const n = Math.round(rate * 3 / 512) * 512, x = new Float32Array(n), y = new Float32Array(n), want = new Float32Array(n);
  for (const [from, to, amp, hz] of parts) for (let i = Math.round(from * rate); i < Math.min(n, to * rate); i++) x[i] = amp / gain * Math.sin(i * 2 * Math.PI * hz / rate);
  let at = 0, Guard;
  const self = { postMessage: m => { if (m.L) { y.set(m.L, at - 512); } }, location: { search: '' } };
  class Chip { constructor() { this.port = {}; } process(_, [[L, R]]) { L.set(x.subarray(at, at + 128)); R.set(L); at += 128; } }
  const load = () => new Function('AudioWorkletProcessor', 'registerProcessor', 'sampleRate', worklet)(self.AudioWorkletProcessor,
    (name, kind) => { if (name === 'ph-guard') Guard = kind; self.registerProcessor(name, name === 'ph-spu' ? Chip : kind); }, rate);
  new Function('self', 'importScripts', worker)(self, load);
  self.onmessage({ data: { start: { rate, options: {} } } });
  while (at < n) self.onmessage({ data: { pull: 512, gain } });
  // What an https page does: the volume first, then the guard.
  const g = new Guard(), loud = x.map(v => v * gain);
  for (let i = 0; i < n; i += 128) g.process([[loud.subarray(i, i + 128), loud.subarray(i, i + 128)]], [[want.subarray(i, i + 128), new Float32Array(128)]]);
  const late = Math.max(16, Math.round(rate * 0.001)), out = { touched: 0, peak: 0, apart: 0, settled: 0 };
  for (let i = 0; i < n; i++) {
    const same = i < late ? 0 : x[i - late];
    if (y[i] !== same) { out.touched++; if (i > 2.6 * rate) out.settled = Math.max(out.settled, Math.abs(y[i] - same)); }
    out.peak = Math.max(out.peak, Math.abs(y[i] * gain)); out.apart = Math.max(out.apart, Math.abs(y[i] * gain - want[i]));
  }
  return out;
}"""
SOUND = Path(__file__).resolve().parents[1] / "static/js/sound"


def guarded(page, **sound):
    page.goto("about:blank")
    return page.evaluate(GUARDED, {**sound, "worker": (SOUND / "spu-worker.js").read_text(), "worklet": "\n".join((SOUND / f).read_text() for f in ("spu-tables.js", "spu-core.js", "n64-core.js", "spu-worklet.js"))})


@pytest.mark.parametrize("rate", [44100, 48000, 96000])
@pytest.mark.parametrize("gain", [0.05, 1, 2.6])
def test_plain_http_leaves_everything_under_the_ceiling_alone(page: Page, rate, gain):
    """The guard is not a volume cut: up to the ceiling, every sample comes out exactly as it went in."""
    got = guarded(page, rate=rate, gain=gain, parts=[[0, 1, 0.1, 220], [1, 2, 0.85, 440], [2, 3, 0.4, 1000]])
    assert got["touched"] == 0 and got["peak"] > 0.84, got


@pytest.mark.parametrize("rate", [44100, 48000, 96000])
@pytest.mark.parametrize("gain", [0.05, 1, 2.6])
def test_plain_http_turns_peaks_down_the_way_https_does(page: Page, rate, gain):
    """One loud half second in the middle: held under the ceiling, the same as an https page, then back to normal."""
    got = guarded(page, rate=rate, gain=gain, parts=[[0, 1, 0.4, 220], [1, 1.5, 1.4, 440], [1.5, 3, 0.4, 220]])
    assert got["touched"] > 0 and got["peak"] <= 0.875, got      # aims at -1.2 dB; the cutoff after it is at -1 dB, 0.891
    assert got["apart"] < 1e-4, f"plain http and https differ: {got}"
    assert got["settled"] * gain < 1e-5, f"the level did not come back: {got}"


FIRE = """async ms => {
  const t0 = performance.now();
  for (let i = 0; performance.now() - t0 < ms; i++) {
    const x = 0.3 + 0.4 * (i % 5) / 4, d = 'ad' + i % 9 + '.example';
    PhSound.ship(d, i % 2 === 0, x, () => x, 1, 'tv');
    PhSound.shot(d, x, { ship: 'protector', gunner: 4, held: 3000, gap: 110 });
    PhSound.boom(d, x, 1, true);
    await new Promise(r => setTimeout(r, 110));
  } }"""


@pytest.mark.parametrize("mood", MOODS)
def test_plain_http_never_cuts_the_top_off_the_sound(page: Page, errors, mood):
    """Everything on, full volume, and the gun at full power: louder than the ceiling, so the guard has to turn it
    down smoothly. Anything over the ceiling after that is cut flat, which crackles."""
    page.add_init_script(f"localStorage.setItem('ph_sound_mix', JSON.stringify({{scape: '{mood}'}}))")
    visit(page, before=(NO_WORKLET, GUARD_IN))
    switch(page)
    wait_on(page)
    page.wait_for_timeout(2500)
    page.evaluate(FIRE, 9000)
    page.wait_for_timeout(400)
    seen, guard = page.evaluate("() => window.__guard"), page.evaluate("() => PhSound.debug().guard")
    assert page.evaluate("() => PhSound.debug().path") == "worker" and seen["reads"] > 20
    assert seen["over"] == 0 and seen["peak"] <= seen["top"], seen
    assert guard["truePeakDb"] > -1.2, f"not loud enough to test the guard: {guard}"
    assert not errors


def test_plain_http_stays_under_the_ceiling_through_a_mood_switch(page: Page, errors):
    """The mood fading out is louder than the one coming in, so it has to be held to its own volume."""
    page.add_init_script("localStorage.setItem('ph_sound_mix', JSON.stringify({scape: 'crystal'}))")
    visit(page, before=(NO_WORKLET, GUARD_IN))
    switch(page)
    wait_on(page)
    page.wait_for_timeout(2500)
    page.evaluate("ms => { window.__fired = (" + FIRE + ")(ms); }", 9000)
    page.wait_for_timeout(3000)
    page.locator("#settings-win").get_by_text(re.compile("deep space", re.I)).first.click()
    page.evaluate("() => window.__fired")
    page.wait_for_timeout(400)
    assert page.evaluate("() => PhSound.debug().scape") == "deep"
    seen = page.evaluate("() => window.__guard")
    assert seen["over"] == 0 and seen["reads"] > 20, seen
    assert not errors


def test_plain_http_keeps_up_while_the_page_is_busy(page: Page):
    visit(page, before=(NO_WORKLET,))
    switch(page)
    wait_on(page)
    page.wait_for_timeout(1500)
    page.evaluate("""async () => { for (let i = 0; i < 15; i++) {
      const t = performance.now(); while (performance.now() - t < 200) {} await new Promise(r => setTimeout(r, 60)); } }""")
    late = page.evaluate("() => PhSound.debug().late")
    page.wait_for_timeout(3000)
    now = page.evaluate("() => PhSound.debug()")
    assert late <= 15, "it books further ahead once a stall has caught it out"
    assert now["late"] - late <= 1 and now["path"] == "worker" and now["ctxState"] == "running"


def agrees(page, want):
    page.wait_for_function("want => PhSound.loaded && PhSound.state() === (want ? 'on' : 'off')", arg=want, timeout=30000)
    page.wait_for_timeout(3200)
    page.wait_for_function(f"n => ({LIVE})() === n", arg=1 if want else 0, timeout=20000)
    real = page.evaluate("() => window.__loud()")
    if not want:
        assert real < 1e-4, "off, but still playing"
    d = page.evaluate("() => PhSound.debug()")
    assert page.evaluate("() => PhSound.state()") == ("on" if want else "off")
    assert page.evaluate(LIVE) == (1 if want else 0), d
    assert page.evaluate(OPEN) <= 1, d
    if want:
        assert d["gain"] > 0.5, "on, but silent"
        noise(page)
        page.wait_for_function("() => window.__loud() > 0.003", timeout=15000)


@pytest.mark.parametrize("worklet", [True, False], ids=["https", "plain-http"])
@pytest.mark.parametrize("seed", range(5))
def test_quick_clicking_ends_where_the_switch_says(page: Page, errors, seed, worklet):
    rng = random.Random(seed)
    visit(page, before=() if worklet else (NO_WORKLET,))
    on = False
    for _ in range(12):
        if rng.random() < 0.6:
            switch(page)
            on = not on
        else:
            page.locator("#settings-win .set-scape").nth(rng.randrange(3)).click()
        page.wait_for_timeout(rng.choice([0, 0, 30, 150, 400, 900]))
    if not page.evaluate("() => PhSound.loaded"):
        switch(page)
        on = not on
        page.wait_for_function("() => PhSound.loaded")
    agrees(page, on)
    assert not errors


def test_off_before_it_has_started(page: Page, errors):
    for wait in (0, 60, 250):
        page.goto("about:blank")
        visit(page)
        switch(page)
        page.wait_for_timeout(wait)
        switch(page)
        page.wait_for_timeout(1500)
        page.wait_for_function(f"() => ({LIVE})() === 0", timeout=20000)      # a build under way finishes first
        page.wait_for_timeout(1500)
        assert page.evaluate(LIVE) == 0
    assert not errors


@pytest.mark.parametrize("wait", [30, 300, 700])
def test_off_in_the_middle_of_a_fade(page: Page, errors, wait):
    visit(page)
    switch(page)
    wait_on(page)
    page.wait_for_timeout(wait)
    switch(page)
    agrees(page, False)
    switch(page)
    page.wait_for_timeout(wait)
    switch(page)
    page.wait_for_timeout(100)
    switch(page)
    agrees(page, True)
    assert not errors


@pytest.mark.parametrize("file", ["sound.js", "spu-tables.js", "spu-core.js", "spu-worklet.js", "encode-worker.js", "spu-worker.js"])
def test_a_failed_download_can_be_tried_again(page: Page, file):
    down = {"on": True}
    page.route(re.compile(r"/sound/" + re.escape(file)), lambda r: r.abort() if down["on"] else r.continue_())
    # The browser fetches worklet files itself, out of a test's reach, so that one fails at the door.
    door = "() => { window.__down = true; const add = AudioWorklet.prototype.addModule; AudioWorklet.prototype.addModule = function (u) { return window.__down && u.includes('spu-worklet') ? Promise.reject(new Error('offline')) : add.call(this, u); }; }"
    visit(page, before={"spu-worker.js": (NO_WORKLET,), "spu-worklet.js": (door,)}.get(file, ()))
    switch(page)
    if file != "encode-worker.js":      # that one has a slower way of its own
        page.wait_for_function("() => document.querySelector('#settings-win .set-state').textContent === 'FAILED'", timeout=20000)
    else:
        wait_on(page)
    down["on"] = False
    page.evaluate("() => { window.__down = false; }")
    switch(page)
    page.wait_for_timeout(300)
    assert page.locator("#settings-win .set-state").first.inner_text() == ""
    switch(page)
    agrees(page, True)


def test_a_failed_mood_change_can_be_tried_again(page: Page):
    visit(page)
    switch(page)
    wait_on(page)
    down = {"on": True}
    page.route(re.compile(r"/sound/n64-core.js"), lambda r: r.abort() if down["on"] else r.continue_())
    page.locator("#settings-win .set-scape").nth(2).click()
    page.wait_for_function("() => PhSound.state() === 'error'", timeout=20000)
    down["on"] = False
    switch(page)
    switch(page)
    agrees(page, True)


HOLD = """() => {   // a browser that holds audio until a real tap or key, as they all do after a reload
  let ok = false; const waiting = [];
  const go = () => { ok = true; waiting.splice(0).forEach(f => f()); };
  window.__tap = go;
  for (const ev of ['pointerup', 'keydown']) window.addEventListener(ev, e => { if (e.isTrusted) go(); }, true);
  const resume = AudioContext.prototype.resume;
  AudioContext.prototype.resume = function () { return ok ? resume.call(this) : new Promise(r => waiting.push(() => r(resume.call(this)))); };
  const Real = window.AudioContext;
  window.AudioContext = class extends Real { constructor(...a) { super(...a); if (!ok) this.suspend(); } };
}"""


@pytest.mark.parametrize("how", ["key", "tap in the window"])
def test_left_on_and_reloaded_waits_for_a_tap(page: Page, errors, how):
    page.add_init_script("localStorage.setItem('ph_sound', JSON.stringify({on: true, db: 0}))")
    visit(page, before=(HOLD,))
    page.wait_for_function("() => PhSound.loaded && PhSound.state() === 'waiting'", timeout=20000)
    page.wait_for_function("() => document.querySelector('#settings-win .set-state').textContent === 'TAP TO START'", timeout=10000)
    # A wall display nobody touches: nothing piles up behind the held audio.
    page.evaluate("""() => { window.__sent = 0; const P = MessagePort.prototype.postMessage;
      MessagePort.prototype.postMessage = function (m, ...r) { if (m && m.op) window.__sent++; return P.call(this, m, ...r); }; }""")
    for _ in range(20):
        noise(page)
        page.evaluate("() => { PhSound.shot('a.example', 0.5, 1); PhSound.boom('a.example', 0.5, 1); PhSound.fx('launch', {}); }")
    assert page.evaluate("() => window.__sent") == 0
    if how == "key":
        page.keyboard.press("Shift")
    else:
        page.locator("#settings-win .set-body").click(position={"x": 4, "y": 4})
    agrees(page, True)
    assert not [e for e in errors if "not initialized" not in e]     # WebKit, about this test's own hold


def test_never_turned_on_downloads_nothing(page: Page):
    got = []
    page.on("request", lambda r: got.append(r.url) if "/js/sound/" in r.url else None)
    visit(page)
    page.wait_for_timeout(1500)
    assert got == [] and page.evaluate("() => window.__made.length") == 0


def test_twenty_moods_leave_one_chip(page: Page, errors):
    visit(page)
    switch(page)
    wait_on(page)
    for k in range(20):
        page.locator("#settings-win .set-scape").nth(k % 3).click()
        page.wait_for_timeout(40)
    page.wait_for_timeout(6000)
    agrees(page, True)
    assert page.evaluate("() => PhSound.scape()") == "deep"
    assert not errors


def test_linux_firefox_is_never_asked_for_its_latency(page: Page, errors, browser_name):
    """Firefox 162 on Linux can lock up for good when a page reads outputLatency; other browsers still get asked."""
    page.add_init_script("""{ window.__asked = 0; const was = Object.getOwnPropertyDescriptor(AudioContext.prototype, 'outputLatency');
      Object.defineProperty(AudioContext.prototype, 'outputLatency', { configurable: true, get() { window.__asked++; return was ? 0.02 : undefined; } }); }""")
    visit(page)
    switch(page)
    wait_on(page)
    noise(page)
    ahead = page.evaluate("() => { PhSound.debug(); return PhSound.ahead(); }")
    linux = page.evaluate("() => /X11/.test(navigator.userAgent)")
    asked = page.evaluate("() => window.__asked")
    assert (asked == 0) if browser_name == "firefox" and linux else (asked > 0 and ahead > 0)
    assert not errors
