"""Sound, turned on for real: on a home network address (plain http, where browsers have no AudioWorklet),
through quick clicking, failed downloads, and audio the browser holds until a tap."""
import random
import re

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
