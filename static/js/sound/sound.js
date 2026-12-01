// Game sound through the SPU model. Dev preview: does nothing unless the page
// URL has ?sound=1, then shows a button (browsers need a click before audio).
// The game calls PhSound.ship(domain, blocked, xFrac) when a ship comes into view,
// PhSound.shot(domain, xFrac) when it fires at one, and PhSound.boom(domain, xFrac)
// when one blows up; all are no-ops until sound is on.
(function () {
  window.PhSound = { ship() {}, shot() {}, boom() {}, missile() {}, drone() {}, ahead() { return 0; } };
  if (!/[?&]sound=1(&|$)/.test(location.search)) return;

  const BASE = '/static/js/sound/';
  // Every file this loads carries sound.js's own ?v= tag (from the page template), so a new version
  // is a new URL that can't come from the browser cache, and all the pieces always match.
  const ASSET_V = (document.currentScript && document.currentScript.src && new URL(document.currentScript.src).searchParams.get('v')) || '1';
  const url = f => BASE + f + '?v=' + encodeURIComponent(ASSET_V);
  // The worklet reports its version at start; a mismatch means a stale cached file.
  const WORKLET_VERSION = 8;
  let workletVersion = 0;
  const TAU = Math.PI * 2;
  let RATE = 44100; // the chip clock, set at start: 44100 (PS1) or 48000 (PS2)
  const V = (n, r) => 0x1F801C00 + n * 0x10 + r;
  const A = { MVOLL: 0x1F801D80, MVOLR: 0x1F801D82, EVOLL: 0x1F801D84, EVOLR: 0x1F801D86, KON0: 0x1F801D88, KON1: 0x1F801D8A,
              KOF0: 0x1F801D8C, KOF1: 0x1F801D8E, NON0: 0x1F801D94, NON1: 0x1F801D96, EON0: 0x1F801D98, EON1: 0x1F801D9A, ATTR: 0x1F801DAA };
  const ATTR_ON = 0xC080;

  // Two chip cores, like the PlayStation 2's sound chip: core 0 plays the ambience (allowed
  // ships), core 1 the action (blocked ships, shots, explosions), each with its own reverb.
  const CORES = 2, AMB = 0, ACT = 1;
  let ctx = null, node = null, on = false, stage = null, master = null;
  const env = new Int16Array(24 * CORES);
  const busyUntil = new Float64Array(24 * CORES), offAt = new Float64Array(24 * CORES), prio = new Int8Array(24 * CORES);
  const non = [0, 0], eon = [0, 0], rr = [0, 0];
  const bank = [{}, {}]; // per core: instrument name -> { addr, hz }
  const audioPath = { device: 0, context: 0, chip: 0, latencyMs: 0 };

  const loadScript = src => new Promise((res, rej) => {
    const s = document.createElement('script'); s.src = src; s.onload = res; s.onerror = rej; document.head.appendChild(s);
  });
  const regs = (core, list, extra) => node && node.port.postMessage({ op: 'regs', core, list, ...extra });
  const gen = [new Int32Array(24), new Int32Array(24)];

  // ── Instruments, generated here and encoded to SPU-ADPCM ───────────────
  function additive(len, harmonics) {
    const tmp = new Float64Array(len); let peak = 0;
    for (let k = 0; k < len; k++) {
      let v = 0; for (const [h, a] of harmonics) v += a * Math.sin(TAU * h * k / len);
      tmp[k] = v; peak = Math.max(peak, Math.abs(v));
    }
    return Int16Array.from(tmp, v => Math.round(v / peak * 26000));
  }
  const harm = (n, f) => Array.from({ length: n }, (_, i) => [i + 1, f(i + 1)]).filter(([, a]) => a !== 0);
  function rawPattern(pattern) {
    const nibs = pattern.split('').map(c => parseInt(c, 16)), out = new Uint8Array(32);
    for (let b = 0; b < 2; b++) {
      out[b * 16 + 1] = b === 0 ? 4 : 3;
      for (let j = 0; j < 28; j += 2) { const i = b * 28 + j; out[b * 16 + 2 + (j >> 1)] = nibs[i % nibs.length] | (nibs[(i + 1) % nibs.length] << 4); }
    }
    return out;
  }
  function pluck(freq, seconds) {
    const n = Math.round(RATE * seconds), d = Math.round(RATE / freq), buf = new Float64Array(d);
    // The string starts from a smooth shape (a soft hump plus a little of its second harmonic),
    // not from noise, so the pluck has no hiss or click in its first moments.
    let mean = 0;
    for (let i = 0; i < d; i++) { const u = i / d; buf[i] = Math.sin(Math.PI * u) + 0.3 * Math.sin(2 * Math.PI * u); mean += buf[i] / d; }
    for (let i = 0; i < d; i++) buf[i] -= mean;
    // A gentle low-pass (1.6 kHz, one pole) on the way out takes the remaining edge off.
    const lpA = 1 - Math.exp(-2 * Math.PI * 1600 / RATE); let lp = 0;
    const out = new Float64Array(n);
    for (let k = 0; k < n; k++) { const i = k % d, v = buf[i]; buf[i] = 0.9985 * 0.5 * (buf[i] + buf[(k + 1) % d]); lp += lpA * (v - lp); out[k] = lp * Math.min(1, k / (RATE * 0.008)); }
    return normalize(out, 26000);
  }
  function bell(freq, seconds) {
    const n = Math.round(RATE * seconds), out = new Float64Array(n);
    // Once a bell, now a hollow, dark tone (odd harmonics, like a soft clarinet or a glass): a bell up
    // high read as a toy glockenspiel. The owners that drew this timbre keep it; nobody else changes.
    const parts = [[1, 1, 1.2], [3, 0.2, 2.2], [5, 0.06, 3.5]];
    for (let k = 0; k < n; k++) {
      const t = k / RATE; let v = 0;
      for (const [r, a, dc] of parts) v += a * Math.exp(-t * dc) * Math.sin(TAU * freq * r * t);
      out[k] = v * (0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, t / 0.025)));
    }
    return normalize(out, 26000);
  }
  function rng(seed) {
    let x = seed >>> 0 || 1;
    return () => ((x = (Math.imul(x, 1103515245) + 12345) >>> 0) / 4294967296) * 2 - 1;
  }
  // Every one-shot sample is cleaned of infrasound and DC when it is made: a 2nd-order Butterworth
  // high-pass run forwards and then backwards, which is zero-phase (real bass keeps its exact
  // timing and shape) and costs nothing at play time. hpHz is set so that even at the sample's
  // lowest playback speed the cut stays below 20 Hz.
  // One-shot samples end in a smooth fade: the chip mutes a voice the moment a non-looping
  // sample runs out, so whatever is still ringing there would stop dead.
  function endFade(out, seconds) {
    const m = Math.min(out.length, Math.round(RATE * seconds));
    for (let k = 0; k < m; k++) out[out.length - 1 - k] *= 0.5 - 0.5 * Math.cos(Math.PI * k / m);
    return out;
  }
  function normalize(f, peakTo, hpHz) {
    const fc = hpHz || 20, w0 = 2 * Math.PI * fc / RATE, cw = Math.cos(w0), al = Math.sin(w0) / (2 * Math.SQRT1_2), a0 = 1 + al;
    const b0 = (1 + cw) / 2 / a0, b1 = -(1 + cw) / a0, b2 = b0, a1 = -2 * cw / a0, a2 = (1 - al) / a0;
    const pass = () => { let x1 = 0, x2 = 0, y1 = 0, y2 = 0; for (let i = 0; i < f.length; i++) { const x = f[i], y = b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2; x2 = x1; x1 = x; y2 = y1; y1 = y; f[i] = y; } };
    pass(); f.reverse(); pass(); f.reverse();
    let peak = 1e-9; for (const v of f) peak = Math.max(peak, Math.abs(v));
    return Int16Array.from(f, v => Math.round(v / peak * peakTo));
  }
  // Each player ship's shot has its own voice, worked out from its registry or hull number. The
  // digits (NCC-1701, NTE-3120, ...) set how much of each overtone the ping carries; their sum sets
  // how far it blips up into the note, how fast it rings out, and a few cents of tuning. Names
  // without enough digits fall back to their letters.
  const SHIP_REGISTRY = { protector: 'NTE-3120', falcon: 'YT-1300 492727ZED', swordfish: 'Swordfish II MONO RACER',
    enterprise: 'NCC-1701', serenity: '03-K64', normandy: 'SR-2', pes: 'Planet Express Ship', inbound: 'coming soon' };
  function shipRecipe(ship) {
    const reg = SHIP_REGISTRY[ship] || String(ship || 'ship');
    const d = (reg.match(/\d/g) || []).map(Number);
    for (const ch of reg) { if (d.length >= 4) break; if (/[A-Za-z]/.test(ch)) d.push(ch.toUpperCase().charCodeAt(0) % 10); }
    while (d.length < 4) d.push(0);
    const sum = d.reduce((a, b) => a + b, 0);
    return { h2: 0.2 + d[0] / 40, h3: 0.06 + d[1] / 80, h4: d[2] / 160, h5: d[3] / 300,
             blip: 3 + (sum % 3), decay: 5.2 + (sum % 7) / 5, cents: (sum % 9) - 4 };
  }
  // A shot: a tuned mallet ping (a short upward blip into the note, soft overtones from the recipe).
  function ping(r) {
    const n = Math.round(RATE * 0.65), out = new Float64Array(n);
    let ph = 0;
    for (let k = 0; k < n; k++) {
      const t = k / RATE, f = 440 * Math.pow(2, (r.blip * Math.exp(-t * 90)) / 12);
      ph += f / RATE;
      const v = Math.sin(TAU * ph) + r.h2 * Math.sin(TAU * 2 * ph) * Math.exp(-t * 14) + r.h3 * Math.sin(TAU * 3 * ph) * Math.exp(-t * 24)
              + r.h4 * Math.sin(TAU * 4 * ph) * Math.exp(-t * 32) + r.h5 * Math.sin(TAU * 5 * ph) * Math.exp(-t * 40);
      out[k] = v * Math.min(1, t / 0.004) * Math.exp(-t * r.decay);
    }
    return normalize(endFade(out, 0.3), 26000);
  }
  // A projectile in flight: no pitch glide. A hollow, glassy tone (the ambience's own family) with
  // a soft 30 ms onset, under a faint breath of air whose filter slowly closes as it flies, so a
  // bolt darkens as it travels and its sound moves across the field with it.
  function bolt() {
    const n = Math.round(RATE * 1.05), out = new Float64Array(n), r = rng(41);
    let ph = 0, low = 0, band = 0;
    for (let k = 0; k < n; k++) {
      const t = k / RATE;
      ph += 440 / RATE;
      const bf = 2 * Math.sin(Math.PI * (500 + 600 * Math.exp(-t * 3)) / RATE);
      low += bf * band; band += bf * (r() - low - 0.8 * band);
      const v = Math.sin(TAU * ph) + 0.1 * Math.sin(TAU * 3 * ph) * Math.exp(-t * 4) + 0.05 * band * Math.exp(-t * 5);
      out[k] = v * (0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, t / 0.03))) * Math.exp(-t * 1.5);
    }
    return normalize(endFade(out, 0.4), 26000);
  }
  // An explosion: a falling sub thump and noise through a resonant filter tuned to 220 Hz (so it
  // can be played in key) that holds its pitch as it dies, with a 12 ms onset so it lands without a click.
  function thump(seed) {
    const n = Math.round(RATE * 1.3), out = new Float64Array(n), r = rng(seed);
    let ph = 0, low = 0, band = 0;
    for (let k = 0; k < n; k++) {
      const t = k / RATE;
      // The sub settles at 62 Hz in the sample, so even at the lowest playback pitch (half speed)
      // it stays at 31 Hz or above: felt on good headphones, never wasted infrasound.
      ph += (62 + 60 * Math.exp(-t * 12)) / RATE;
      const sub = Math.sin(TAU * ph) * Math.exp(-t * 6);
      const fc = 220;
      const f = 2 * Math.sin(Math.PI * fc / RATE), q = 0.035;
      const x = r();
      low += f * band; band += f * (x - low - q * band);
      const body = band * 0.22 * Math.min(1, t / 0.01) * Math.exp(-t * 2.6);
      out[k] = (sub * 0.8 + body) * Math.min(1, t / 0.012);
    }
    // The thump plays at half to 0.9x speed, so its cut is at 36 Hz in the sample (18 Hz or more when played).
    return normalize(endFade(out, 0.4), 27000, 36);
  }

  // A drone's dart: no pitch glide. A low, steady tone that swells as it closes in, under a breath
  // of air whose filter slowly opens (brighter as it nears), so it reads as something travelling
  // toward its target: dark and calm, not a whistle.
  function dart() {
    const n = Math.round(RATE * 1.6), out = new Float64Array(n), r = rng(67);
    let ph = 0, low = 0, band = 0;
    for (let k = 0; k < n; k++) {
      const t = k / RATE, open = Math.min(1, t / 0.6);
      ph += 440 / RATE;
      const f = 2 * Math.sin(Math.PI * (450 + 900 * open * open) / RATE);
      low += f * band; band += f * (r() - low - 0.9 * band);
      const v = Math.sin(TAU * ph) + 0.12 * Math.sin(TAU * 2 * ph) + 0.22 * band;
      const swell = 0.45 + 0.55 * Math.min(1, t / 0.45);
      out[k] = v * swell * (0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, t / 0.04))) * Math.exp(-t * 1.2);
    }
    return normalize(endFade(out, 0.4), 26000);
  }

  // Drones: no pitch glide. Deploying holds a fifth above the note while a faint airy swish opens
  // up (a servo extending); docking holds the note itself while the air closes down, and settles
  // into a gentle low thud as it seats. The movement is in the air, never in the pitch.
  function servo(up) {
    const n = Math.round(RATE * (up ? 0.8 : 0.9)), out = new Float64Array(n), r = rng(up ? 53 : 59);
    const hz = 440 * Math.pow(2, (up ? 7 : 0) / 12);
    let ph = 0, sph = 0, low = 0, band = 0;
    for (let k = 0; k < n; k++) {
      const t = k / RATE, u = Math.min(1, t / 0.25), ease = u * u * (3 - 2 * u);
      const bf = 2 * Math.sin(Math.PI * (up ? 900 + 900 * ease : 1800 - 900 * ease) / RATE);
      ph += hz / RATE;
      low += bf * band; band += bf * (r() - low - 0.8 * band);
      let v = Math.sin(TAU * ph) + 0.18 * Math.sin(TAU * 2 * ph) + 0.08 * band * Math.exp(-t * 9);
      if (!up && t > 0.2) { sph += 55 / RATE; v += 0.9 * Math.sin(TAU * sph) * Math.min(1, (t - 0.2) / 0.02) * Math.exp(-(t - 0.2) * 14); }
      // S-curve fade-in (no corner, so no low-frequency splatter at the start).
      out[k] = v * (0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, t / 0.035))) * Math.exp(-t * (up ? 4.5 : 3.5));
    }
    return normalize(endFade(out, 0.3), 26000);
  }

  // Grit: a short grain of band-passed noise (about 1.1 kHz, fairly narrow) with a soft rise and fall, a
  // texture, not a click.
  function grain() {
    const n = Math.round(RATE * 0.09), out = new Float64Array(n), r = rng(29);
    const f = 2 * Math.sin(Math.PI * 750 / RATE), q = 0.5; // centred low, so it reads as texture, not hiss
    let low = 0, band = 0;
    for (let k = 0; k < n; k++) {
      const t = k / n;
      low += f * band; band += f * (r() - low - q * band);
      out[k] = band * Math.pow(Math.sin(Math.PI * Math.min(1, t * 1.6)), 2) * (1 - t);
    }
    return normalize(out, 24000);
  }

  // Single-cycle waves: 224 samples on the PlayStation; 112 at the N64's 22.05 kHz, so the base pitch stays
  // in the same range (and a whole number of 16-sample VADPCM frames).
  let CYCLE = 224;
  function instruments(enc) {
    const n64 = engineNow === 'n64';
    CYCLE = n64 ? 128 : 224;
    // The two raw chip waves: on the PlayStation, hand-built ADPCM blocks; on the N64 the same 4-bit levels
    // as a looped 16-bit wave in its own format (four cycles, a whole number of frames).
    const raw = p => !n64 ? rawPattern(p)
      : enc(Float64Array.from({ length: 32 }, (_, i) => ((parseInt(p[i % p.length], 16) << 28) >> 28) * 4096), { loop: true });
    // Octave-up copies of the soft timbres (the pitch register tops out at 4x a sample's own pitch, so high
    // notes switch to these, as PlayStation and N64 banks split instruments across samples). PlayStation:
    // a half- and quarter-length cycle. N64: the full 112-sample loop holding two and four cycles, since a
    // VADPCM loop must be a whole number of 16-sample frames. Same harmonics, so the timbre doesn't change.
    const SOFT_RECIPES = { warm: [[1, 1], [2, 0.1], [3, 0.035]], pad: [[1, 1], [2, 0.32], [3, 0.12], [4, 0.05], [5, 0.02]], glass: [[1, 1], [3, 0.18], [5, 0.06]] };
    const octaveUps = () => Object.fromEntries(Object.entries(SOFT_RECIPES).flatMap(([name, h]) => [[2, '_hi'], [4, '_hi2']].map(([m, suf]) => [name + suf,
      n64 ? { data: enc(additive(CYCLE, h.map(([k, g]) => [k * m, g])), { loop: true }), hz: RATE * m / CYCLE }
          : { data: enc(additive(CYCLE / m, h), { loop: true }), hz: RATE / (CYCLE / m) }])));
    return {
      sine: { data: enc(additive(CYCLE, [[1, 1]]), { loop: true }), hz: RATE / CYCLE },
      // A sine with a faint body (2nd and 3rd harmonics), so long soft tails don't sound like test tones.
      warm: { data: enc(additive(CYCLE, [[1, 1], [2, 0.1], [3, 0.035]]), { loop: true }), hz: RATE / CYCLE },
      tri: { data: enc(additive(CYCLE, harm(15, h => h % 2 ? ((h - 1) / 2 % 2 ? -1 : 1) / (h * h) : 0)), { loop: true }), hz: RATE / CYCLE },
      square: { data: enc(additive(CYCLE, harm(7, h => h % 2 ? Math.pow(h, -1.9) : 0)), { loop: true }), hz: RATE / CYCLE },
      saw: { data: enc(additive(CYCLE, harm(7, h => Math.pow(h, -1.8))), { loop: true }), hz: RATE / CYCLE },
      pluck: { data: enc(pluck(220, 1.6)), hz: 220 },
      bell: { data: enc(additive(CYCLE, [[1, 1], [3, 0.2], [5, 0.06]]), { loop: true }), hz: RATE / CYCLE } /* the hollow tone as one clean looped cycle: a decaying one-shot gave the 4-bit format broadband fuzz */,
      specsq: { data: raw('77779999'), hz: RATE / 8 },
      speccustom: { data: raw('7777CC44'), hz: RATE / 8 },
      // Soft timbres for the ambience: a warm pad and a hollow glass tone.
      grain: { data: enc(grain()), hz: 440 },
      pad: { data: enc(additive(CYCLE, [[1, 1], [2, 0.32], [3, 0.12], [4, 0.05], [5, 0.02]]), { loop: true }), hz: RATE / CYCLE },
      glass: { data: enc(additive(CYCLE, [[1, 1], [3, 0.18], [5, 0.06]]), { loop: true }), hz: RATE / CYCLE },
      // Octave-up copies of the soft timbres (a half-length cycle): the pitch register tops out at 4x a
      // sample's own pitch, so high notes switch to these, as PlayStation games split instruments
      // across several samples. Same harmonics, so the timbre doesn't change.
      ...octaveUps(),
      // Deep space's PS2-memory instruments: two-second loops in which every partial has two quieter twins
      // one cycle per loop above and below it, so the tone slowly breathes like an ensemble (the motion is
      // in the sample; the pitch never moves). About 55 KB each in sound RAM.
      ...(n64 ? {} : Object.fromEntries(['pad', 'warm'].map(name => {
        const L = 28 * Math.round(2 * RATE / 28), N = Math.round(214 * L / RATE);
        const h = SOFT_RECIPES[name].flatMap(([k, g]) => [[k * N - 1, g * 0.45], [k * N, g], [k * N + 1, g * 0.45]]);
        return ['deep_' + name, { data: enc(additive(L, h), { loop: true }), hz: RATE * N / L }];
      }))),
      ...Object.fromEntries(Object.keys(SHIP_REGISTRY).map(s => [`ping_${s}`, { data: enc(ping(shipRecipe(s))), hz: 440 }])),
      bolt: { data: enc(bolt()), hz: 440 },
      dart: { data: enc(dart()), hz: 440 },
      deploy: { data: enc(servo(true)), hz: 440 },
      dock: { data: enc(servo(false)), hz: 440 },
      boom0: { data: enc(thump(11)), hz: 220 },
      boom1: { data: enc(thump(23)), hz: 220 },
      boom2: { data: enc(thump(37)), hz: 220 },
    };
  }

  // ── Domain families ────────────────────────────────────────────────────
  function fnv1a(str) {
    let h = 0x811C9DC5;
    for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
    return h >>> 0;
  }
  const PENTA = [0, 3, 5, 7, 10];
  let clamped = 0, noteCount = 0;
  const ramUsed = [0, 0]; // sample RAM in use per chip (live info) // notes asked to go past the pitch register's ceiling (would play flat); checked to be 0
  const MULTI = new Set(['co.uk', 'org.uk', 'ac.uk', 'gov.uk', 'me.uk', 'com.au', 'net.au', 'org.au', 'co.jp', 'ne.jp', 'or.jp',
    'co.nz', 'com.br', 'com.cn', 'co.in', 'co.za', 'com.mx', 'com.tr', 'co.kr', 'com.sg', 'com.hk', 'com.ar', 'co.il']);
  const TIMBRES = ['sine', 'tri', 'square', 'saw', 'pluck', 'bell', 'specsq', 'speccustom'];
  const SOFT_ALL = ['warm', 'pad', 'glass']; // every soft timbre loaded on the ambience chip

  function parseDomain(raw) {
    const d = String(raw || '').trim().toLowerCase().replace(/\.$/, '');
    if (/^\d{1,3}(\.\d{1,3}){3}$/.test(d) || d.includes(':')) return { kind: 'ip', owner: '', sub: '' };
    const labels = d.split('.').filter(Boolean);
    if (labels.length <= 1) return { kind: 'name', owner: d, sub: '' };
    const n = MULTI.has(labels.slice(-2).join('.')) && labels.length >= 3 ? 3 : 2;
    return { kind: 'name', owner: labels.slice(-n).join('.'), sub: labels.slice(0, -n).join('.') };
  }
  function randomness(sub) {
    let best = 0;
    for (const label of sub.split(/[.-]/)) {
      if (label.length < 5) continue;
      let trans = 0, vowels = 0, letters = 0;
      for (let i = 0; i < label.length; i++) {
        const c = label[i], dg = c >= '0' && c <= '9';
        if (!dg) { letters++; if ('aeiouy'.includes(c)) vowels++; }
        if (i && dg !== (label[i - 1] >= '0' && label[i - 1] <= '9')) trans++;
      }
      best = Math.max(best, Math.min(1, trans / 4) * 0.6 + (letters >= 3 && vowels / letters < 0.2 ? 0.4 : 0));
    }
    return best;
  }
  // Each ad-blocker has a slight flavor of its own (a few cents of tuning and a touch softer or
  // snappier attack), so mixed setups sound more varied. Player 2 also plays every signature one
  // scale step higher, so two of the same blocker harmonize instead of just doubling.
  const FLAVOR = { pihole: { cents: 0, attack: 0 }, adguard: { cents: 5, attack: -1 }, technitium: { cents: -5, attack: 1 }, blocky: { cents: 2, attack: 0 } };
  function flavor(side) {
    const f = FLAVOR[(side === 2 ? window.P2_PROVIDER : window.PROVIDER) || 'pihole'] || FLAVOR.pihole;
    return { cents: f.cents, attack: f.attack, step: side === 2 ? 1 : 0 };
  }
  function familyVoice(domain, blocked, side) {
    const fl = flavor(side || 1);
    const p = parseDomain(domain);
    const depth = p.sub ? p.sub.split('.').length : 0;
    const grit = p.sub ? randomness(p.sub) : 0;
    let inst = 'specsq', rootIdx = 0, step = 0;
    if (p.kind !== 'ip') {
      const H = fnv1a(p.owner);
      inst = TIMBRES[H % TIMBRES.length];
      rootIdx = (H >>> 3) % 5;
      const digits = grit < 0.5 ? (p.sub.split('.')[0].match(/(\d+)(?!.*\d)/) || [])[1] : undefined;
      if (digits !== undefined) step = parseInt(digits, 10) % 5;
      else if (p.sub) step = fnv1a(p.sub) % 3;
    }
    const idx = rootIdx + step + fl.step;
    const semi = 12 * Math.floor(idx / 5) + PENTA[idx % 5];
    const tune = Math.pow(2, fl.cents / 1200);
    return { inst, semi, idx, fl, tune, rootSemi: PENTA[rootIdx], hz: 220 * Math.pow(2, (semi + (blocked ? scape().blockedShift : 0)) / 12) * tune, grit,
             lenMs: blocked ? Math.max(150, 190 - depth * 10) : Math.max(60, 260 - depth * 25) };
  }

  // ── Mix settings (saved in this browser) ───────────────────────────────
  const ROOMS = ['room', 'studio_small', 'studio_medium', 'studio_large', 'hall', 'half_echo', 'space_echo'];
  // Scapes: three ways to voice the same data, all on the same chip. Each sets the rooms and washes,
  // the soft timbres the chord and friendly notes use, their registers, how slowly friendly notes
  // swell and fade (PlayStation ADSR rates: higher is slower), and the high-note tilt. The sliders
  // still adjust whichever is picked; Reset returns to its settings.
  const SCAPES = {
    // Each scape is a way of voicing the data AND the hardware that plays it.
    // Nebula: the PS1 chip. A hall around everything, every allowed query a soft note over the chord.
    // (Its friendly notes drop faster at first, sustain step 0 held 1.45 s, then a slower release, rate 17, so
    // the runout still ends where it did: -12 dB at 1.0 s instead of 2.05 s, silent at about 5.8 s as before.)
    nebula: { name: 'Nebula', hw: 'ps1', soft: ['warm', 'pad', 'glass'], noteShift: 0, bedShift: 0, attack: 12, release: 17, sustainStep: 0, holdMs: 1450,
              arp: 1, noteEvery: 1, blockedShift: 0,
              mix: { ambienceRoom: 'hall', ambienceWash: 0.45, actionRoom: 'hall', actionWash: 0.22, tilt: -0.5 } },
    // Deep space: the PS2's SPU2. Its two cores chained (the ambience feeds the action chip's reverb), and
    // long two-second ensemble instruments that only its larger sound memory makes room for, under Space
    // Echo on both cores; half as many friendly notes swelling in slowly, enemies an octave down. Its away
    // chords lean a little darker (D9sus4 gives way to Em7b6(11)).
    deep: { name: 'Deep space', hw: 'ps2', soft: ['deep_warm', 'deep_pad', 'deep_warm'], noteShift: 0, bedShift: 0, attack: 16, release: 20,
            arp: 1, noteEvery: 2, blockedShift: -12, chordSwap: { D: 'E' }, fallback: 'E',
            mix: { ambienceRoom: 'space_echo', ambienceWash: 0.5, actionRoom: 'space_echo', actionWash: 0.4, tilt: -2 } },
    // Crystal: the N64, through Star Fox 64's sound driver (its stage reverbs: Meteo's long cross-fed room
    // for the ambience, Corneria's for the action). Quick rising three-note figures; away chords lean a little
    // brighter (Em7b6(11) gives way to D9sus4).
    crystal: { name: 'Crystal', hw: 'n64', game: 'sf64', n64Rooms: { amb: 2, act: 1 }, soft: ['glass', 'pad', 'warm'], noteShift: 0, bedShift: 0, attack: 9, release: 13,
               arp: 3, noteEvery: 1, blockedShift: 0, noteGain: 0.7, chordSwap: { E: 'D' }, fallback: 'F',
               mix: { ambienceRoom: 'studio_medium', ambienceWash: 0.3, actionRoom: 'studio_small', actionWash: 0.12, tilt: -0.5 } },
  };
  const MIX_BASE = { master: 1, ambience: 1, blocked: 1, shots: 1, explosions: 1, grit: 1, width: 1, rate: 'auto', v: 2,
                 scape: 'nebula', enemies: true, friendlies: true };
  const defaultsFor = sc => ({ ...MIX_BASE, ...(SCAPES[sc] || SCAPES.nebula).mix, scape: SCAPES[sc] ? sc : 'nebula' });
  let DEFAULTS = defaultsFor('nebula');
  // Saved settings sit on top of their scape's defaults (a saved scape brings its own rooms and washes).
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem('ph_sound_mix') || '{}') || {}; } catch {}
  DEFAULTS = defaultsFor(saved.scape);
  // Only the choices persist (scape, what plays); levels and rooms come from the scape.
  let mix = { ...DEFAULTS, scape: DEFAULTS.scape, enemies: saved.enemies !== false, friendlies: saved.friendlies !== false };
  const scape = () => SCAPES[mix.scape] || SCAPES.nebula;
  // A scape on the N64 runs through a game's sound driver: VADPCM instruments, the RSP resampler and
  // envelope mixer, and the game's own reverb at its own output rate (n64-core.js, decompiled source).
  const N64_NAMES = { sm64: 'Super Mario 64', mk64: 'Mario Kart 64', oot: 'Ocarina of Time', mm: "Majora's Mask", sf64: 'Star Fox 64' };
  const N64_DEFAULT_ROOM = { sm64: 0, mk64: 0, oot: 0, mm: 11, sf64: 1 };
  const ENGINE = () => scape().hw === 'n64' ? 'n64' : 'ps1';
  let engineNow = 'ps1';
  const n64Game = () => scape().game || 'sf64';
  const n64Room = core => (scape().n64Rooms || {})[core] ?? N64_DEFAULT_ROOM[n64Game()];
  // Settings saved before the tilt was re-measured (v2) take the new default tilt.
  if ((mix.v || 1) < 2) { mix.tilt = DEFAULTS.tilt; mix.v = 2; }
  const saveMix = () => { try { localStorage.setItem('ph_sound_mix', JSON.stringify(mix)); } catch {} };

  // The chip mixes at full main volume so its 16-bit output keeps every bit; the level
  // is set afterwards in floating point, where it costs no resolution. Measured (ITU-R
  // BS.1770 loudness) so typical traffic sits around -24 LUFS and busy traffic around -19,
  // in the range of normal device audio (broadcast TV is -23, music streaming about -14),
  // with true peaks at or below -3 dBTP.
  const CHIP_TRIM = 1.33;
  // Voices run this much hotter inside the chip than their nominal levels, so the mix uses more
  // of the chip's 16-bit range (worst measured peak about -5 dBFS, nothing clamps); CHIP_TRIM
  // takes the same amount back off in float, so the output level is unchanged.
  const STAGE = 2;
  function applyMix(what) {
    if (!node) return;
    // The best of both: the PlayStation chip, clocked to the device (PS1 44.1 kHz or PS2 48 kHz, nothing
    // resampled), with the PS2's core chaining: the ambience chip's whole output also feeds the action
    // chip's reverb, a second room behind the first. Trimmed by its measured extra loudness per scape, so
    // switching it compares character, not level.
    const CHAIN_TRIM_DB = { deep: -1.7 };
    // Every change glides (no steps, so no pops): the master level over about 50 ms, the chain amount in
    // the audio thread, and the reverb as below.
    const chained = scape().hw === 'ps2' && engineNow !== 'n64';
    if (!what || what === 'master' || what === 'chain') master.gain.setTargetAtTime(mix.master * (chained ? Math.pow(10, (CHAIN_TRIM_DB[mix.scape] || 0) / 20) : 1), ctx.currentTime, 0.05);
    // (Chaining is a PS2 feature; the N64 path has its own reverb per game.)
    if (!what || what === 'chain') node.port.postMessage({ op: 'chain', amount: chained ? 1 : 0 });
    const roomKey = (k, core) => engineNow === 'n64' ? `${n64Game()}|${n64Room(core)}` : k;
    if (!what || what === 'ambienceRoom' || what === 'ambienceWash') setRoom(AMB, roomKey(mix.ambienceRoom, 'amb'), mix.ambienceWash);
    if (!what || what === 'actionRoom' || what === 'actionWash') setRoom(ACT, roomKey(mix.actionRoom, 'act'), mix.actionWash);
  }
  // Reverb changes without pops: a new wash level glides there over 160 ms; a new room fades the reverb
  // out over 160 ms, is swapped in while silent (timed on the audio thread), then fades in over 400 ms.
  // The same room is never reloaded (that would wipe its tail).
  const room = [null, null], wash = [0, 0];
  function glideWash(core, from, to, ms, delay) {
    const steps = Math.max(1, Math.round(ms / 2)), ew = v => Math.round(Math.max(0, Math.min(1, v)) * 0x7FFF); // 2 ms steps
    for (let k = 1; k <= steps; k++) {
      const v = ew(from + (to - from) * k / steps);
      regs(core, [[A.EVOLL, v], [A.EVOLR, v]], { delay: (delay || 0) + k * ms / steps });
    }
  }
  function setRoom(core, key, w) {
    if (room[core] === null) { // first load: nothing playing yet, set directly
      room[core] = key; wash[core] = w;
      node.port.postMessage({ op: 'reverb', core, key });
      glideWash(core, 0, w, 10, 0);
      return;
    }
    if (key === room[core]) { if (w !== wash[core]) { glideWash(core, wash[core], w, 160, 0); wash[core] = w; } return; }
    glideWash(core, wash[core], 0, 160, 0);
    node.port.postMessage({ op: 'reverb', core, key, delay: 180 });
    glideWash(core, 0, w, 400, 190);
    room[core] = key; wash[core] = w;
  }

  // ── Voices ─────────────────────────────────────────────────────────────
  // Stereo placement follows the screen exactly: the left edge is fully left, the centre is
  // dead centre, and positions between use the constant-power (sine/cosine) law, which puts
  // phantom images where they belong. mix.width narrows the whole field if wanted.
  // Constant-power panning, except the far ear never goes fully silent: it bottoms out 18 dB down,
  // as a real sound always reaches both ears. Centre stays centre and the edges still read as edges,
  // but on headphones an edge sound sits outside the head instead of inside one ear.
  const EAR_FLOOR = 0.126;
  function panPos(p) {
    const x = Math.max(-1, Math.min(1, p * mix.width)), a = (x + 1) * Math.PI / 4;
    const l = EAR_FLOOR + (1 - EAR_FLOOR) * Math.cos(a), r = EAR_FLOOR + (1 - EAR_FLOOR) * Math.sin(a), k = 1 / Math.hypot(l, r);
    return [l * k, r * k];
  }
  // Ships spawn between 5% and 95% of the screen width (in 1P and 2P), so that span is the full
  // stereo field: the edge of where a ship can appear is fully left or right, the centre stays
  // dead centre, and everything between is placed linearly. Beyond it (a ship leaving) stays at the edge.
  const FIELD_LO = 0.05, FIELD_HI = 0.95;
  const pan = xFrac => panPos(((xFrac ?? 0.5) - FIELD_LO) / (FIELD_HI - FIELD_LO) * 2 - 1);
  // Voice priority within a core: 0 allowed, 1 blocked, 2 shots and explosions. A free voice is
  // used first; otherwise the quietest voice that is already fading (or, for priority 1 and 2,
  // the quietest allowed voice), so the important sounds are never the ones dropped.
  // Voices first..23 of a core are free for sounds (the ambience bed holds 0..7 of core 0).
  // Nothing audible is ever cut: a voice is only reused once it has faded below -24 dB.
  // Only shots and explosions, if nothing at all is free, take the quietest fading voice.
  const QUIET = 0x800;
  function freeVoice(core, p, first) {
    const now = performance.now(), base = core * 24, span = 24 - first;
    for (let k = 0; k < span; k++) {
      const n = first + ((rr[core] - first + k + span) % span), i = base + n;
      if (env[i] === 0 && now >= busyUntil[i]) { rr[core] = n + 1 >= 24 ? first : n + 1; return n; }
    }
    let best = -1, bestLevel = Infinity;
    for (let n = first; n < 24; n++) {
      const i = base + n;
      if (prio[i] > p || now < offAt[i]) continue;
      if (env[i] < bestLevel) { bestLevel = env[i]; best = n; }
    }
    // The ambience only takes over a tail below -36 dB (its long tails must never be cut); with no
    // such voice, a soft note simply isn't added.
    if (best >= 0 && (bestLevel < (core === AMB ? QUIET >> 2 : QUIET) || p === 2)) return best;
    return -1;
  }

  // Loudness correction per timbre, measured as perceived (K-weighted) loudness on the same notes.
  // The pluck's excitation is smoothed, so it no longer needs a cap.
  const TIMBRE_GAIN = { sine: 1, tri: 1.2, square: 0.89, saw: 0.956, pluck: 1.24, bell: 0.76, specsq: 0.75, speccustom: 1.19, pad: 1.04, glass: 0.86, warm: 0.97,
    // ship pings, matched by perceived loudness (each ship's overtone recipe differs)
    ping_protector: 1.074, ping_falcon: 0.967, ping_swordfish: 0.951, ping_enterprise: 0.971, ping_serenity: 1.029, ping_normandy: 0.954, ping_pes: 0.966, ping_inbound: 1.100 };
  // Pitch tilt in dB per octave above 220 Hz, measured so every note of a timbre lands at the same
  // perceived (K-weighted) loudness.
  const tiltGain = (hz, tilt = mix.tilt) => Math.pow(10, (tilt * Math.log2(Math.max(hz, 1) / 220)) / 20);
  // The chord's held voices follow tilt and ambience-level changes (a new scape, a slider) gradually,
  // over about 300 ms, so their volumes never step.
  const bedGlide = { tilt: null, amb: null };

  // Busier traffic plays each sound a little quieter: the mix gets denser and only gently louder.
  const shipTimes = [];
  function density() {
    const now = performance.now();
    while (shipTimes.length && now - shipTimes[0] > 2000) shipTimes.shift();
    return Math.pow(1 + shipTimes.length / 2 / 2, -0.25);
  }

  // Bursts: when several action sounds start within 300 ms (a backlog of queries arriving at
  // once, a volley of shots), each starts a little quieter, so a pile-up sums to a sensible
  // level. Nothing already playing is turned down.
  const onsets = [];
  function burstGain() {
    const now = performance.now();
    while (onsets.length && now - onsets[0] > 300) onsets.shift();
    onsets.push(now);
    return 1 / Math.sqrt(onsets.length);
  }

  // Listening tap, off unless localStorage ph_sound_tap is '1': once a second the real output level
  // (peak and RMS after the output trim, as heard at master 1.0, so a muted listener still measures), the chord, the lead device, and the voices in
  // use, plus every sound event, kept in memory (the last 30,000 entries) and read with
  // PhSound.tap(). Nothing is sent anywhere. For checking by data what the ears report.
  const TAP = (() => { try { return localStorage.getItem('ph_sound_tap') === '1'; } catch { return false; } })();
  const tapBuf = []; let tapPeak = 0, tapMs = 0, tapN = 0, tapAcc = 0;
  const tapEv = o => { if (!TAP) return; tapBuf.push({ t: Math.round(performance.now()), ...o }); if (tapBuf.length > 30000) tapBuf.shift(); };
  function tapStatus(m, dt) {
    tapPeak = Math.max(tapPeak, m.peak || 0); tapMs += m.ms || 0; tapN++;
    if ((tapAcc += dt) < 1000) return;
    const g = CHIP_TRIM, db = v => v > 0 ? +(20 * Math.log10(v)).toFixed(1) : -120;
    tapEv({ kind: 'sec', peak: db(tapPeak * g), rms: db(Math.sqrt(tapMs / Math.max(1, tapN)) * g), chord, lead,
            voices: [0, 1].map(c => Array.from(env.slice(c * 24, c * 24 + 24)).filter(v => v > 0x40).length) });
    tapPeak = 0; tapMs = 0; tapN = 0; tapAcc = 0;
  }
  function play(o) {
    const core = o.core, p = o.prio || 0;
    const n = freeVoice(core, p, core === AMB ? BED_VOICES : 0);
    if (n < 0) return -1;
    const i = core * 24 + n;
    let inst = bank[core][o.inst];
    if (!inst) return -1;
    // Above the register's 4x ceiling, the octave-up sample (if this timbre has one); otherwise count it.
    for (const up of ['_hi', '_hi2']) if (o.hz / inst.hz * 0x1000 > 0x3FFF && bank[core][o.inst + up]) inst = bank[core][o.inst + up];
    if (o.hz / inst.hz * 0x1000 > 0x3FFF) clamped++;
    const [l, r] = pan(o.x);
    const vol = Math.min(0x3FFF, STAGE * o.vol * (TIMBRE_GAIN[o.inst] || 1) * (o.tilt ? tiltGain(o.hz) : 1) * (o.steady ? 1 : density())
                                * (core === ACT && !o.noBurst ? burstGain() : 1));
    const pitch = Math.max(1, Math.min(0x3FFF, Math.round(o.hz / inst.hz * 0x1000)));
    non[core] = o.noise ? non[core] | (1 << n) : non[core] & ~(1 << n);
    eon[core] = o.reverb ? eon[core] | (1 << n) : eon[core] & ~(1 << n);
    const now = performance.now(), d = o.delayMs || 0;
    busyUntil[i] = now + d + o.lenMs + 80; offAt[i] = now + d + o.lenMs; prio[i] = p;
    // The core-wide noise and reverb masks go now; the note itself starts after delayMs on the audio
    // thread's clock (sample-accurate, so flams like a double shot's two guns are exact every time).
    regs(core, [[A.NON0, non[core] & 0xFFFF], [A.NON1, non[core] >>> 16], [A.EON0, eon[core] & 0xFFFF], [A.EON1, eon[core] >>> 16]]);
    regs(core, [[V(n, 0), Math.round(vol * l) & 0x3FFF], [V(n, 2), Math.round(vol * r) & 0x3FFF],
          [V(n, 4), pitch], [V(n, 6), inst.addr >> 3], [V(n, 8), o.adsr1], [V(n, 0xA), o.adsr2],
          n < 16 ? [A.KON0, 1 << n] : [A.KON1, 1 << (n - 16)]], { gen: [[n, ++gen[core][n]]], delay: d });
    // The release is scheduled in the audio thread (sample-accurate, never throttled when the tab
    // is hidden), and skipped if this voice has been started again by then.
    regs(core, [n < 16 ? [A.KOF0, 1 << n] : [A.KOF1, 1 << (n - 16)]], { delay: d + o.lenMs, guard: { n, g: gen[core][n] } });
    env[i] = 0x7FFF; // counts as sounding until the next status update
    tapEv({ kind: 'play', core, inst: o.inst, hz: Math.round(o.hz), vol: Math.round(vol), x: +(o.x ?? 0.5).toFixed(2), prio: p });
    if (o.follow) followers.push({ core, n, i, vol, stamp: offAt[i], until: now + o.lenMs + 4000, getX: o.follow, x: o.x });
    return n;
  }

  // Per-kind rate limits, so heavy traffic stays musical.
  const recent = { ship: [], shot: [], boom: [], spark: [] };
  function allow(kind, perSecond) {
    const now = performance.now(), q = recent[kind];
    while (q.length && now - q[0] > 1000) q.shift();
    if (q.length >= perSecond) return false;
    q.push(now); return true;
  }

  // Sounds that follow their ship across the stereo field while they ring out.
  const followers = [];
  function moveFollowers() {
    const now = performance.now();
    for (let k = followers.length - 1; k >= 0; k--) {
      const f = followers[k];
      if (now > f.until || offAt[f.i] !== f.stamp) { followers.splice(k, 1); continue; }
      let x = f.getX();
      if (!Number.isFinite(x)) continue;
      x = Math.max(0, Math.min(1, x));
      if (Math.abs(x - f.x) < 0.002) continue;
      // A follower glides at most 6% of the field per update (20 ms): fast bolts still track, but a
      // jump (the window resizing, fullscreen) becomes a short glide instead of a click.
      f.x += Math.max(-0.06, Math.min(0.06, x - f.x));
      const [l, r] = pan(f.x);
      regs(f.core, [[V(f.n, 0), Math.round(f.vol * l) & 0x3FFF], [V(f.n, 2), Math.round(f.vol * r) & 0x3FFF]]);
    }
  }

  // The last few blocked sounds, for finding one by ear: PhSound.recent() right after hearing it.
  const recentBlocked = [];
  function ship(domain, blocked, xFrac, follow, side, client) {
    if (!on || !domain || !allow('ship', 12)) return;
    shipTimes.push(performance.now());
    (blocked ? res.qb : res.qa).push(performance.now());
    const quietFor = performance.now() - lastAllowedAt; // how long since the last allowed query
    lastQueryAt = performance.now(); if (!blocked) lastAllowedAt = lastQueryAt;
    tapEv({ kind: blocked ? 'blocked' : 'allowed', domain, client });
    feedDevice(client, parseDomain(domain).owner || 'ip');
    const v = familyVoice(domain, blocked, side);
    if (blocked && !mix.enemies) return;
    if (!blocked && !mix.friendlies) return;
    if (blocked) {
      recentBlocked.push({ domain, timbre: v.inst, grit: +v.grit.toFixed(2), hz: Math.round(v.hz), at: new Date().toLocaleTimeString('en-GB') });
      if (recentBlocked.length > 8) recentBlocked.shift();
      // A blocked note is at least 150 ms with a ~20 ms attack: a short note, never a pop.
      const adsr1 = (1 << 15) | ((9 + v.fl.attack) << 10) | (10 << 4) | 6, adsr2 = (1 << 15) | (1 << 14) | (16 << 8) | (1 << 5) | 13;
      play({ core: ACT, inst: v.inst, hz: v.hz, x: xFrac, lenMs: v.lenMs, vol: 2650 * mix.blocked, reverb: true, adsr1, adsr2, prio: 1, tilt: true });
    } else {
      // An allowed query feeds the ambience chord, then plays as a soft note on top of it: its
      // owner's signature (one of three soft timbres, and its note in the home scale, an octave
      // above the chord), a slow swell, a long fade, the same level every time. If no voice is
      // free it simply isn't added, so nothing cuts out.
      const SOFT = scape().soft, timbre = SOFT[fnv1a(parseDomain(domain).owner || 'ip') % SOFT.length];
      const pc = ((v.semi % 12) + 12) % 12;
      feedBed(parseDomain(domain).owner || 'ip', timbre, v.semi);
      if (!allow('spark', 5)) return;
      // Some owners simply live lower: the owner's name decides its register, permanently (about one
      // in five an octave down, a few two octaves down), so a domain always sounds the same and the
      // low tones come and go with who's active.
      const reg = fnv1a((parseDomain(domain).owner || 'ip') + '#register') % 100;
      const sc = scape();
      if (sc.noteEvery > 1 && (++noteCount % sc.noteEvery)) return;
      // The note, and for an arpeggio the next steps up the scale, 60 ms apart and each a little softer.
      const base = 12 + (reg < 4 ? -24 : reg < 22 ? -12 : 0) + sc.noteShift, k0 = PENTA.indexOf(pc);
      // An arpeggio thins out as traffic gets busy (three notes when calm, one at 3+ ships a second), so a
      // busy network doesn't turn the figures into a held high tone.
      const arp = sc.arp > 1 && shipTimes.length > 6 ? 1 : sc.arp > 1 && shipTimes.length > 3 ? 2 : sc.arp;
      // A note after 8 s of quiet would ring on its own over a thinned chord: it plays 3 dB softer and
      // fades faster (one release step, and never longer than Nebula's lonely fade), so it doesn't hang.
      const lonely = quietFor > 8000, rel = lonely ? Math.min(sc.release - 1, 15) : sc.release, lg = lonely ? 0.7 : 1;
      for (let k = 0; k < arp; k++) {
        const step = k0 + k, semi = base + 12 * Math.floor(step / 5) + PENTA[step % 5];
        play({ core: AMB, inst: timbre, hz: 220 * Math.pow(2, semi / 12) * v.tune, x: xFrac, lenMs: arp > 1 ? 500 : (sc.holdMs || 900),
               vol: 670 * mix.ambience * lg * (sc.noteGain || 1) * Math.pow(0.8, k) * Math.pow(10, (Math.random() - 0.5) * 0.8 / 20), delayMs: k * 60 + Math.random() * 6,
               reverb: true, tilt: true, steady: true, follow,
               adsr1: ((sc.attack + v.fl.attack) << 10) | 0xFF, adsr2: (1 << 15) | (1 << 14) | (14 << 8) | ((sc.sustainStep ?? 2) << 6) | (1 << 5) | rel });
      }
      return;
    }
    if (v.grit > 0 && mix.grit > 0) play({ core: ACT, inst: 'grain', hz: 440, x: xFrac, lenMs: 90,
      vol: Math.round((180 + v.grit * 420) * mix.grit), prio: blocked ? 1 : 0, adsr1: 0x00FF, adsr2: 0x1FC0 | (1 << 5) | 8 });
  }

  // ── The ambience chord ───────────────────────────────────────────────
  // Fourteen voices on core 0 hold a chord grown from the allowed traffic itself: each of the
  // most active domain owners holds one voice, playing its signature (its root note, in one
  // of two octaves below the soft notes, in its soft timbre, a few cents off by its name).
  // Each allowed query adds energy to its owner; energy fades with a 35 s time constant, so short lulls barely dent the chord.
  // Once a second the five strongest owners become the chord, so it changes shape as the
  // mix of who's talking changes. Voices swell in over a few seconds and fade out over many;
  // a voice is only retuned once silent, so nothing jumps. In a slow stretch energy drains far
  // slower, so a query a minute keeps the chord going and a full stop fades out over about 7 minutes.
  // Voices 0-7 hold owners, companions, and the home sub; 8-13 are the away chord's foundation, room
  // for one chord fading out while the next fades in, so a chord change is always heard at once.
  const BED_VOICES = 14, BED_VOL = 600, OWNER_SLOTS = 8;
  const PANS = [-0.45, 0.45, -0.25, 0.25, -0.6, 0.6, -0.1, 0.1, 0, 0, 0, 0, 0, 0];
  const slots = PANS.map(pan => ({ key: null, level: 0, target: 0, inst: 'pad', hz: 220, pan, written: -1 }));
  const energy = new Map();
  let bedRunning = false, sinceChord = 0, norm = 1;
  // Chords from devices: every device on the network has a home chord, picked from its name, and the
  // busiest device over the last few minutes pulls the harmony toward it. No domain's note ever
  // changes: the bass moves under the same notes, so they're heard as a new chord (A, C, D, E, G over
  // F is Fmaj13, over D D9sus4, over B-flat Bbmaj13#11). Home is today's chord, untouched. A chord
  // follows the home-centred cycle below, changes only in a lull (or a minute past its hold), crossfades over about
  // 10 s, and goes home after 5 minutes away, so long unchanging stretches stay the norm.
  // G was dropped (Michael: "just sounds like a chord", not spacey).
  // C was dropped too (Michael: too much "this is a chord" next to home).
  // Bb was dropped as well: its root sits a half-step above every A in the scale, so low and mid
  // voices rubbed (Michael heard it as weird and dissonant).
  const CHORDS = { home: 0, F: -4, D: 5, E: 7 };
  const DEVICE_CHORDS = ['home', 'F', 'D', 'E'];
  // What each one really is: the domain notes (A, C, D, E, G) over that bass.
  const CHORD_NAMES = { home: 'Am7(11)', F: 'Fmaj13', D: 'D9sus4', C: 'C6/9', Bb: 'B\u266Dmaj13\u266F11', E: 'Em7\u266D6(11)' };
  const chordSub = name => { let hz = 55 * Math.pow(2, CHORDS[name] / 12); while (hz >= 80) hz /= 2; while (hz < 40) hz *= 2; return hz; };
  const devices = new Map();
  let chord = 'home', chordSince = 0, chordHold = 300000, lead = '', lastQueryAt = 0, lastAllowedAt = 0, sinceRetire = 0, bedStartedAt = 0;
  function feedDevice(client, owner) {
    const key = client || ('owner:' + owner);
    devices.set(key, (devices.get(key) || 0) + 1);
  }
  function auditionChord(name) {
    chord = name; chordSince = performance.now(); chordHold = 150000; tapEv({ kind: 'chord', chord, audition: true });
    if (bedRunning) chooseChord(); // start the crossfade now, not at the next once-a-second pass
    return chord;
  }
  // Home is the center: an away chord holds 4-7 minutes and then always comes home; home holds 5-8
  // minutes, then goes to the chord of the busiest device that has one (the next busiest if the
  // busiest maps to home). If every active device maps home, after 12 minutes it goes to Fmaj13
  // anyway, so it never sits on one chord forever. Changes wait for a lull.
  const deviceChord = d => DEVICE_CHORDS[fnv1a(d + '#chord') % DEVICE_CHORDS.length];
  // Where the chord goes next, and which device pulls it there (shared with the Sound lab readout).
  // The scape tints the away chords a little (Deep space darker, Crystal brighter): one swap each.
  function chordTarget(held) {
    if (chord !== 'home') return { target: 'home', by: '' };
    const sw = c => (scape().chordSwap || {})[c] || c;
    for (const [d] of [...devices].filter(([, e]) => e > 1).sort((a, b) => b[1] - a[1])) { const c = sw(deviceChord(d)); if (c !== 'home') return { target: c, by: d }; }
    return { target: held > 720000 ? (scape().fallback || 'F') : null, by: '' };
  }
  function nextChord(nowMs) {
    const ranked = [...devices].filter(([, e]) => e > 1).sort((a, b) => b[1] - a[1]);
    lead = ranked.length ? ranked[0][0] : '';
    const held = nowMs - chordSince;
    if (held < chordHold) return;
    const { target } = chordTarget(held);
    if (!target || target === chord) return;
    if (nowMs - lastQueryAt < 1500 && held < chordHold + 60000) return; // wait for a lull
    chord = target; chordSince = nowMs;
    chordHold = (target === 'home' ? 300000 : 240000) + fnv1a(String(Math.floor(nowMs))) % 180000;
    tapEv({ kind: 'chord', chord, lead });
  }
  // Each owner remembers which of its notes it has been playing (decaying counts), so when
  // its voice returns it can come back on a different note. A voice holds for 12 to 20 s
  // (by name), then steps aside (a 4 s fade) and rests 12 to 20 s, so constantly busy owners take turns instead of
  // droning one note.
  function feedBed(owner, inst, semi) {
    let x = energy.get(owner);
    if (!x) {
      const H = fnv1a(owner + '#bed');
      x = { e: 0, inst, down: (H & 1) ? 12 : 0, cents: (H >>> 3) % 7 - 3, notes: new Map(),
            hold: 12000 + (H >>> 6) % 8000, rest: 12000 + (H >>> 12) % 8000, since: 0, restUntil: 0 };
      energy.set(owner, x);
    }
    x.e += 1;
    const pc = ((semi % 12) + 12) % 12;
    x.notes.set(pc, (x.notes.get(pc) || 0) + 1);
  }
  function noteHz(x, steps) {
    let best = 0, bestN = -1;
    for (const [pc, n] of x.notes) if (n > bestN) { bestN = n; best = pc; }
    const idx = Math.max(0, PENTA.indexOf(best)) + (steps || 0);
    const semi = 12 * Math.floor(idx / 5) + PENTA[idx % 5];
    return 220 * Math.pow(2, (semi - x.down + scape().bedShift) / 12 + x.cents / 1200);
  }
  const voicing = { placed: 0, moved: 0, skipped: 0 }; // how often the unison lock stepped in (debug)
  function chooseChord() {
    const now = performance.now();
    for (const sl of slots) {
      const x = sl.key && energy.get(sl.key);
      if (x && sl.target > 0 && now - x.since > x.hold) {
        x.restUntil = now + x.rest;
        for (const other of slots) if (other.key === sl.key || (other.key || '').startsWith(sl.key + '#')) other.resting = true;
      }
    }
    // Friendlies off: the chord fades out (and the ambience chip goes to sleep once it's silent).
    const ranked = !mix.friendlies ? [] : [...energy].filter(([, x]) => x.e > 0.15 && now >= x.restUntil).sort((a, b) => b[1].e - a[1].e).slice(0, chord === 'home' ? 5 : 4);
    const want = new Map();
    for (const [k, x] of ranked) want.set(k, { x, inst: x.inst, steps: 0, gain: 1 });
    // An owner back from its rest: a fresh hold and the next companion shape. If its old voice
    // has already gone silent, free it, so it comes back on its current note.
    for (const sl of slots) {
      if (!sl.key || !sl.resting || !want.has(sl.key)) continue;
      if (sl.level < 0.003) { sl.key = null; continue; }
      const x = want.get(sl.key).x;
      x.since = now; x.turn = (x.turn || 0) + 1; sl.resting = false;
    }
    // Quiet moments: with fewer than three voices, the busiest owners add two companions above
    // their note, in the other soft timbres at half level. Each time an owner's voice returns
    // from a rest, its companions take the next shape (scale steps above the note, always in
    // key): a minor triad, open fourths, a fifth and octave, a fourth and octave. They rest
    // with their owner, and fade away as more owners join.
    const SHAPES = [[1, 3], [2, 4], [3, 5], [2, 5]];
    fill: for (const [k, x] of ranked) {
      const shape = SHAPES[(x.turn || 0) % SHAPES.length];
      for (let c = 0; c < 2; c++) {
        if (want.size >= 3) break fill;
        want.set(`${k}#${x.turn || 0}.${c}`, { x, inst: SOFT_ALL[(SOFT_ALL.indexOf(x.inst) + 1 + c) % SOFT_ALL.length], steps: shape[c], gain: 0.5 });
      }
    }
    // A felt foundation for good headphones and speakers: a soft sine an octave or two below the
    // busiest owner's note (40 to 100 Hz), at a low level. It rests and returns with its owner.
    if (ranked.length) {
      const [k, x] = ranked[0];
      let hz = noteHz(x, 0);
      while (hz > 100) hz /= 2;
      if (chord === 'home') want.set(`${k}#sub`, { x, inst: 'sine', steps: 0, gain: 0.35, hz, sub: true });
    }
    if (chord !== 'home' && mix.friendlies) {
      // Away from home, the chord's own foundation: the sub, a bass pad an octave up, and the root again
      // an octave higher (the note that makes the same domain notes a new chord). It belongs to the
      // chord, not to an owner, so it doesn't vanish when an owner rests; it follows overall traffic.
      let e = 0; for (const o of energy.values()) e = Math.max(e, o.e);
      if (e > 0.15) {
        const x = { e }, root = chordSub(chord);
        want.set(`chord#sub@${chord}`, { x, inst: 'sine', steps: 0, gain: 0.45, hz: root, sub: true });
        want.set(`chord#bass@${chord}`, { x, inst: 'pad', steps: 0, gain: 0.75, hz: root * 2, sub: true });
      }
      // Above the foundation, the busiest owner's own note, voiced into the chord (160-330 Hz). It rests
      // and rotates with that owner, so the away chord's colour moves with live traffic like home does.
      if (ranked.length) {
        const [k, ox] = ranked[0];
        let hz = noteHz(ox, 0); while (hz > 330) hz /= 2; while (hz < 160) hz *= 2;
        want.set(`${k}#color@${chord}`, { x: ox, inst: 'pad', steps: 0, gain: 0.5, hz, sub: true });
      }
    }
    const level = w => Math.min(1, Math.sqrt(w.x.e / 4)) * w.gain;
    for (const sl of slots) { const w = sl.key && want.get(sl.key); sl.target = w ? level(w) : 0; }
    const list = [], gens = [];
    // The chord's foundation (sub and bass) claims a free voice first, so a chord change is heard at once.
    for (const [k, w] of [...want].sort((p, q) => (q[1].sub ? 1 : 0) - (p[1].sub ? 1 : 0))) {
      if (slots.some(sl => sl.key === k)) continue;
      const own = k.startsWith('chord#');
      const n = slots.findIndex((sl, j) => (own ? j >= OWNER_SLOTS : j < OWNER_SLOTS) && sl.level < 0.003 && sl.target === 0);
      if (n < 0) continue;
      const sl = slots[n], inst = bank[AMB][w.inst];
      let hz = w.hz || noteHz(w.x, w.steps);
      // Unison lock: a voice landing on a note another chord voice is already holding (within half a
      // semitone, the owners' few cents of tuning apart) takes that voice's exact pitch and drift, so the
      // pair reinforces instead of beating. Notes, octaves, and voices are otherwise exactly as before.
      voicing.placed++;
      let lockTo = -1;
      if (!globalThis.PH_NO_OPEN_VOICING) {
        lockTo = slots.findIndex((o, j) => j !== n && o.key && (o.level > 0.02 || o.target > 0) && Math.abs(1200 * Math.log2(hz / o.hz)) < 50);
        if (lockTo >= 0) { hz = slots[lockTo].hz; voicing.moved++; }
      }
      if (!w.steps && !w.sub) { w.x.since = now; w.x.turn = (w.x.turn || 0) + 1; }
      Object.assign(sl, { key: k, inst: w.inst, hz, level: 0, target: level(w), written: 0, resting: false, pitchReg: -1, keyed: true, driftOf: lockTo >= 0 ? (slots[lockTo].driftOf ?? lockTo) : n, pan: w.sub ? 0 : PANS[n] });
      // Silent retune: volume is already zero, then the voice restarts on the new note and timbre.
      list.push([V(n, 0), 0], [V(n, 2), 0], [V(n, 4), Math.round(hz / inst.hz * 0x1000)], [V(n, 6), inst.addr >> 3],
                n < 16 ? [A.KON0, 1 << n] : [A.KON1, 1 << (n - 16)]);
      gens.push([n, ++gen[AMB][n]]);
    }
    if (list.length) regs(AMB, list, { gen: gens });
  }
  function bedTick(dt) {
    // In a slow stretch (no allowed query for 20 s) energy drains far slower (120 s), so sparse traffic
    // keeps the chord alive and a full stop fades out over several minutes instead of about two.
    const slow = performance.now() - lastAllowedAt > 20000;
    const decay = Math.exp(-dt / (slow ? 120000 : 35000)), noteDecay = Math.exp(-dt / (slow ? 120000 : 30000));
    for (const [k, x] of energy) {
      x.e *= decay;
      for (const [pc, n] of x.notes) { const m = n * noteDecay; if (m < 0.02) x.notes.delete(pc); else x.notes.set(pc, m); }
      if (x.e < 0.01 && performance.now() >= x.restUntil) energy.delete(k);
    }
    if ((sinceChord += dt) >= 1000) { sinceChord = 0; nextChord(performance.now()); chooseChord(); }
    moveFollowers();
    // A lone chord voice with nothing else sounding (no other chord voice, no soft note) fades out
    // after 6 s instead of lingering as a single long tone.
    const audible = slots.filter(sl => sl.level > 0.02);
    let notes = false; for (let n = BED_VOICES; n < 24; n++) if (env[AMB * 24 + n] > 0x400) notes = true;
    const nowMs = performance.now();
    // Device activity fades with a 90 s time constant; the chord is re-judged once a second.
    const dd = Math.exp(-dt / 90000);
    for (const [d, e] of devices) { const v = e * dd; if (v < 0.05) devices.delete(d); else devices.set(d, v); }
    // Run-out guard: in a real quiet stretch (no allowed query for 40 s), a chord voice that has been
    // sounding for over 40 s steps aside, the brightest first, one every 12 s, so the long tones that
    // remain are the warm ones and none drones on.
    if (nowMs - lastAllowedAt > 40000 && (sinceRetire += dt) >= 12000) {
      sinceRetire = 0;
      const bright = sl => sl.hz * (sl.inst === 'glass' ? 1.5 : sl.inst === 'sine' || sl.inst === 'warm' ? 1.2 : 1);
      const old = slots.filter(sl => sl.target > 0 && !(sl.key || '').startsWith('chord#') && sl.audibleSince && nowMs - sl.audibleSince > 40000).sort((a, b) => bright(b) - bright(a))[0];
      if (old) {
        const x = energy.get((old.key || '').split('#')[0]);
        if (x) x.restUntil = nowMs + x.rest;
        old.target = 0; old.resting = true;
      }
    }
    if (audible.length === 1 && !notes) {
      const sl = audible[0];
      if (!sl.loneSince) sl.loneSince = nowMs;
      else if (nowMs - sl.loneSince > 6000) {
        const x = energy.get((sl.key || '').split('#')[0]);
        if (x) x.restUntil = nowMs + x.rest; // the owner rests, so the next chord pass keeps it out
        sl.target = 0; sl.resting = true;
      }
    } else for (const sl of slots) sl.loneSince = 0;
    let total = 0;
    // Levels move smoothly in decibels: no single update changes a voice by more than 0.4 dB
    // (a fade-in starts from -54 dB and climbs), so volume steps can't tick.
    const maxStep = Math.pow(10, 0.4 / 20);
    for (const sl of slots) {
      const moodVoice = /#(sub|bass|root|color)@/.test(sl.key || '');
      // Friendlies switched off: a quick fade (the 0.4 dB step limit keeps it smooth, about 1.5 s to silence).
      const tau = !mix.friendlies ? 300 : sl.target > sl.level ? (moodVoice ? 7000 : 2500) : moodVoice ? 7000 : sl.resting ? 6000 : 10000;
      let next = sl.level + (sl.target - sl.level) * (1 - Math.exp(-dt / tau));
      if (sl.level <= 0) next = sl.target > 0 ? 0.002 : 0;
      else next = Math.max(sl.level / maxStep, Math.min(sl.level * maxStep, next));
      if (sl.target === 0 && next < 0.001) next = 0;
      sl.level = next;
      if (next > 0.02) { if (!sl.audibleSince) sl.audibleSince = nowMs; } else sl.audibleSince = 0;
      total += sl.level;
    }
    // More notes share the space: each is turned down so a full chord isn't a loud one.
    norm += (1 / Math.sqrt(Math.max(1, total)) - norm) * (1 - Math.exp(-dt / 3000));
    const list = [], t = performance.now() / 1000;
    const gk = 1 - Math.exp(-dt / 300);
    bedGlide.tilt = bedGlide.tilt === null ? mix.tilt : bedGlide.tilt + (mix.tilt - bedGlide.tilt) * gk;
    bedGlide.amb = bedGlide.amb === null ? mix.ambience : bedGlide.amb + (mix.ambience - bedGlide.amb) * gk;
    slots.forEach((sl, n) => {
      const [gl, gr] = panPos(sl.pan);
      // Slow breathing, about +-1.5 dB over 9 to 14 s, different for each voice.
      const breathe = 1 + 0.18 * Math.sin(2 * Math.PI * t / (9 + n * 0.7) + n * 1.3);
      const v = Math.min(0x3FFF, STAGE * BED_VOL * sl.level * breathe * norm * bedGlide.amb * (TIMBRE_GAIN[sl.inst] || 1) * tiltGain(sl.hz, bedGlide.tilt));
      // Living tone: each voice drifts up to 2 cents at its own slow pace (25 to 70 s a cycle), so
      // the voices shimmer against each other like real instruments in a room, always back in tune.
      const inst = sl.key && sl.level > 0.002 && bank[AMB][sl.inst];
      if (inst) {
        const dn = sl.driftOf ?? n; // a locked unison drifts with its twin
        const cents = 2 * Math.sin(2 * Math.PI * t / (25 + dn * 3.4) + dn * 2.1);
        const raw = sl.hz * Math.pow(2, cents / 1200) / inst.hz * 0x1000;
        if (raw > 0x3FFF && sl.pitchReg !== 0x3FFF) clamped++;
        const pitch = Math.max(1, Math.min(0x3FFF, Math.round(raw)));
        if (pitch !== sl.pitchReg) { sl.pitchReg = pitch; list.push([V(n, 4), pitch]); }
      }
      if (Math.abs(v - sl.written) < 0.5) {
        // A silent voice is switched off (its volume is already zero, so nothing is heard): it stops
        // costing CPU, and the next chord pass keys it on again from silence anyway.
        if (sl.level === 0 && sl.target === 0 && sl.keyed) { sl.keyed = false; sl.key = null; sl.resting = false; list.push(n < 16 ? [A.KOF0, 1 << n] : [A.KOF1, 1 << (n - 16)]); }
        return;
      }
      sl.written = v;
      list.push([V(n, 0), Math.round(v * gl) & 0x3FFF], [V(n, 2), Math.round(v * gr) & 0x3FFF]);
    });
    if (list.length) regs(AMB, list);
  }
  function startBed() {
    const pad = bank[AMB].pad, list = [];
    slots.forEach((sl, n) => {
      Object.assign(sl, { key: null, level: 0, target: 0, inst: 'pad', hz: 220, written: 0, keyed: true });
      list.push([V(n, 0), 0], [V(n, 2), 0], [V(n, 4), Math.round(220 / pad.hz * 0x1000)], [V(n, 6), pad.addr >> 3],
                [V(n, 8), 0x00FF], [V(n, 0xA), 0x1FC0 | (1 << 5) | 16]);
      env[n] = 0x7FFF; busyUntil[n] = Infinity; offAt[n] = Infinity;
    });
    eon[AMB] |= (1 << BED_VOICES) - 1;
    regs(AMB, list.concat([[A.EON0, eon[AMB] & 0xFFFF], [A.KON0, (1 << BED_VOICES) - 1]]));
    bedStartedAt = chordSince = performance.now(); chord = 'home'; chordHold = 300000;
    bedRunning = true; // from now on bedTick runs on every status message from the audio thread
  }

  // Shots and explosions are samples in the same key as the ship voices: the shot pings the
  // target's own note, the explosion thumps on its family's root an octave down.
  // Envelopes: where the sustain level is full (0xF), the decay rate must be the slowest (0xF).
  // A decay of 0 is the chip's fastest: its first step halves the level before the phase ends,
  // a sudden -6 dB drop (a pop) right after the attack.
  const HOLD = { adsr1: 0x00FF, adsr2: 0x1FC0 | (1 << 5) | 11 };
  // Weapons. Every shot varies a little (a few cents, a fraction of a dB), and each ship's shots
  // use its own ping. Instant weapons: single (one ping), double (two guns, a few ms and cents
  // apart), beam (three guns, a quick in-key spread). Moving projectiles (seeker bolts and drone
  // missiles) launch a bolt on the target's note while its stereo position follows
  // the projectile's actual flight; the explosion lands at impact.
  const shipRec = {};
  const recFor = ship => shipRec[ship] || (shipRec[ship] = shipRecipe(ship));
  const jitterTune = () => Math.pow(2, ((Math.random() - 0.5) * 16) / 1200);
  const jitterLevel = () => Math.pow(10, ((Math.random() - 0.5) * 1.4) / 20);
  const stepHz = (v, steps) => { const i = v.idx + steps; return 220 * Math.pow(2, (12 * Math.floor(i / 5) + PENTA[i % 5]) / 12) * v.tune; };
  function launchBolt(v, lenMs, getX, x0, scale, oct) {
    play({ core: ACT, inst: 'bolt', hz: v.hz * (oct || 1) * jitterTune(), x: x0, lenMs, vol: 800 * (scale || 1) * mix.shots * jitterLevel(), noBurst: true,
           reverb: true, prio: 2, tilt: true, follow: getX, ...HOLD });
  }
  function shot(domain, xFrac, info) {
    if (!on || !mix.enemies || !allow('shot', 8)) return;
    tapEv({ kind: 'shot', domain, shot: (info && info.kind) || 'single' });
    const o = info || {}, v = familyVoice(domain, true, o.side || 1);
    const ship = bank[ACT]['ping_' + o.ship] ? o.ship : 'protector', inst = 'ping_' + ship;
    const shipTune = Math.pow(2, recFor(ship).cents / 1200);
    const fire = (delay, hz, x, scale) => play({ core: ACT, inst, hz: hz * shipTune * jitterTune(), x, lenMs: 750, delayMs: delay,
      vol: 1200 * mix.shots * scale * jitterLevel(), reverb: true, prio: 2, tilt: true, ...HOLD });
    if (o.kind === 'double') { fire(0, v.hz, xFrac, 0.8); fire(14, v.hz, xFrac, 0.8); }
    else if (o.kind === 'beam') [0, 2, 4].forEach((st, i) => fire(i * 9, stepHz(v, st), xFrac + (i - 1) * 0.01, 0.7));
    else if (o.kind === 'seeker' && o.bolts && o.W) {
      // A lone bolt stands with a single shot; a volley's longer tails overlap, so each of its bolts
      // is quieter (they skip the pile-up rule; five together land about 3.5 dB over a single shot).
      const volley = Math.pow(o.bolts.length, -0.25) * (o.bolts.length > 1 ? 0.84 : 1); // volleys -1.5 dB (Michael: a teeny bit loud)
      // Bolts alternate between the target's note and its octave: same-pitch bolts launched 30 ms apart
      // partly cancel each other, which made some volleys nearly vanish in flight.
      o.bolts.forEach((bl, bi) => {
        const W = o.W, at = (b, u) => ((1 - u) * (1 - u) * b.x0 + 2 * u * (1 - u) * b.cpx + u * u * b.x1) / W;
        const getX = () => at(bl, Math.max(0, Math.min(1, (performance.now() - bl.born) / bl.dur)));
        setTimeout(() => launchBolt(v, bl.dur + 40, getX, at(bl, 0), volley, bi % 2 ? 2 : 1), Math.max(0, bl.born - performance.now()));
      });
    } else fire(0, v.hz, xFrac, 1);
  }
  // Drone missiles: a dart (no glide) that tracks the missile across the stereo field. Drone 1's sits
  // an octave below the target's note, drone 2's on the note itself, so the two guns are told apart
  // while both answer in key.
  function missile(domain, m, W, side, gun) {
    if (!on || !mix.enemies || !m || !W || !allow('shot', 8)) return;
    tapEv({ kind: 'missile', domain });
    const v = familyVoice(domain, true, side || 1);
    // A homing missile lands up to 150 ms off its estimated flight time, so the dart lets go on the real
    // impact (the game marks the missile exploded); the scheduled release is only the backstop.
    const n = play({ core: ACT, inst: 'dart', hz: v.hz * (gun === 2 ? 1 : 0.5) * jitterTune(), x: m.x / W, lenMs: Math.min(1550, (m.dur || 300) + 150),
           vol: 1130 * mix.shots * jitterLevel(), reverb: true, prio: 2, tilt: true, follow: () => m.x / W, // 950 -> 1130, +1.5 dB (Michael: the whoosh in flight)
           adsr1: 0x00FF, adsr2: 0x1FC0 | (1 << 5) | 12 });
    if (n >= 0) {
      const g = gen[ACT][n], born = performance.now();
      const watch = () => {
        if (gen[ACT][n] !== g || performance.now() - born > 1550) return;
        if (m.exploded) regs(ACT, [n < 16 ? [A.KOF0, 1 << n] : [A.KOF1, 1 << (n - 16)]], { guard: { n, g } });
        else setTimeout(watch, 8);
      };
      setTimeout(watch, 8);
    }
    // The drone answers too: a soft ping on the intruder's own note at launch (quieter than the main
    // gun's), under the fuzzy dart, so the call and response holds when a drone takes the shot.
    play({ core: ACT, inst: 'ping_protector', hz: v.hz * jitterTune(), x: m.x / W, lenMs: 750, vol: 1200 * 0.45 * mix.shots * jitterLevel(),
           reverb: true, prio: 2, tilt: true, noBurst: true, follow: () => m.x / W, ...HOLD });
  }
  // A drone deploying or docking: quiet, in the home key (drone 2 a fifth above drone 1), panned live.
  function drone(event, which, getX) {
    if (!on || !mix.enemies || !getX) return;
    const x0 = getX(), hz = 220 * (which === 2 ? 1.5 : 1);
    play({ core: ACT, inst: event === 'dock' ? 'dock' : 'deploy', hz, x: x0, lenMs: event === 'dock' ? 800 : 700,
           vol: 850 * mix.shots * jitterLevel(), reverb: true, prio: 1, follow: getX, ...HOLD });
  }
  function boom(domain, xFrac, side) {
    if (!on || !mix.enemies || !allow('boom', 6)) return;
    tapEv({ kind: 'boom', domain });
    const v = familyVoice(domain, true, side || 1);
    const variant = 'boom' + Math.floor(Math.random() * 3);
    play({ core: ACT, inst: variant, hz: 110 * Math.pow(2, v.rootSemi / 12) * v.tune * jitterTune(), x: xFrac, lenMs: 1600,
           vol: 2250 * mix.explosions * jitterLevel(), reverb: true, prio: 2, ...HOLD });
  }

  // ── Buttons and the mix panel ──────────────────────────────────────────
  const css = (el, st) => Object.assign(el.style, st);
  const chrome = { font: '13px ui-monospace, monospace', color: '#d7e1f8', background: 'rgba(12,18,32,0.88)',
                   border: '1px solid rgba(89,223,139,0.6)', borderRadius: '6px' };
  const btn = document.createElement('button');
  btn.textContent = '♪ Sound: off';
  css(btn, { ...chrome, position: 'fixed', left: '12px', bottom: 'calc(var(--hud-h, 0px) + 10px)', zIndex: 9999, padding: '6px 12px', cursor: 'pointer' });
  const gear = document.createElement('button');
  gear.textContent = 'Sound lab';
  css(gear, { ...chrome, position: 'fixed', left: '140px', bottom: 'calc(var(--hud-h, 0px) + 10px)', zIndex: 9999, padding: '6px 10px', cursor: 'pointer' });
  const panel = document.createElement('div');
  css(panel, { ...chrome, position: 'fixed', left: '12px', bottom: 'calc(var(--hud-h, 0px) + 50px)', zIndex: 9999, padding: '10px 12px', width: 'min(344px, calc(100vw - 24px))',
               boxSizing: 'border-box', maxHeight: 'calc(100vh - var(--hud-h, 0px) - 70px)', overflowY: 'auto', display: 'none' });
  // Dev traffic layers: the switch's value, its label, and the short tag the readouts use.
  const TRAFFIC = [['0', 'Real only', ''], ['1', 'Busier (about 2x)', 'busier'], ['2', 'Way busier (about 5x)', 'way busier']];
  const trafficTag = () => (TRAFFIC[window.PhTraffic ? window.PhTraffic.level : 0] || TRAFFIC[0])[2];
  for (const el of [btn, gear, panel]) for (const ev of ['click', 'mousedown', 'pointerdown', 'touchstart', 'mousemove']) el.addEventListener(ev, e => e.stopPropagation());

  // The Sound lab: what plays, the scape, extra traffic, and a live look at the whole signal path.
  // Levels and rooms belong to the scape; there are no level sliders.
  let infoBox = null;
  function buildPanel() {
    panel.innerHTML = '';
    const row = (label, input) => {
      const r = document.createElement('label');
      css(r, { display: 'grid', gridTemplateColumns: '1fr 150px', gap: '6px', alignItems: 'center', margin: '3px 0' });
      const t = document.createElement('span'); t.textContent = label; r.append(t, input);
      panel.append(r);
    };
    // What plays: everything, the enemies (blocked ships, shots, explosions, drones), the friendlies
    // (allowed ships and the chord). A muted side's chip goes to sleep, so it costs nothing.
    const tog = (label, get, set) => {
      const c = document.createElement('input'); c.type = 'checkbox'; c.checked = get();
      c.addEventListener('change', () => set(c.checked)); row(label, c);
    };
    tog('Sound', () => on, v => { if (v !== on) btn.click(); });
    tog('Enemies', () => mix.enemies, v => { mix.enemies = v; saveMix(); });
    tog('Friendlies', () => mix.friendlies, v => { mix.friendlies = v; saveMix(); });
    const sel = (opts, cur, onChange) => {
      const x = document.createElement('select'); css(x, { ...chrome, padding: '2px' });
      for (const [v, label] of opts) x.add(new Option(label, v, false, v === cur));
      x.addEventListener('change', () => onChange(x.value)); return x;
    };
    const HW = { ps1: 'PS1', ps2: 'PS2', n64: 'N64' };
    row('Scape', sel(Object.entries(SCAPES).map(([k, sc]) => [k, `${sc.name} (${HW[sc.hw]})`]), mix.scape, v => { setScape(v); buildPanel(); }));
    // Dev: extra layers of this network's own traffic on top of the real thing (see game.js).
    row('Traffic', sel(TRAFFIC.map(([v, label]) => [v, label]), String(window.PhTraffic ? window.PhTraffic.level : 0),
      v => { if (window.PhTraffic) window.PhTraffic.level = +v; }));
    infoBox = document.createElement('div');
    css(infoBox, { color: '#9fb0c8', fontSize: '12px', margin: '4px 0 6px', lineHeight: '1.4' });
    panel.append(infoBox);
    updateInfo();
    // Audition: switch to any chord now, with the same crossfade a real change gets.
    const hdr = document.createElement('div'); hdr.textContent = 'Audition a chord (now: ' + CHORD_NAMES[chord] + ')';
    css(hdr, { margin: '6px 0 4px', opacity: '0.8' }); panel.append(hdr);
    for (const name of Object.keys(CHORDS)) {
      const x = document.createElement('button'); x.textContent = CHORD_NAMES[name];
      css(x, { ...chrome, padding: '3px 8px', marginRight: '6px', marginBottom: '4px', cursor: 'pointer', outline: name === chord ? '1px solid currentColor' : 'none' });
      x.addEventListener('click', () => { auditionChord(name); buildPanel(); }); panel.append(x);
    }
  }
  // The live readout, refreshed every second while the lab is open: what the sound is doing now,
  // the two chips side by side, and the signal path in order from sample to speaker. Built from DOM
  // nodes, not HTML, since device names come from the network.
  const mk = (tag, st, text) => { const e = document.createElement(tag); if (st) css(e, st); if (text != null) e.textContent = text; return e; };
  const mmss = ms => { const s = Math.max(0, Math.round(ms / 1000)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
  const devName = d => String(d || '').replace(/^owner:/, '');
  function meter(frac, color) {
    const bar = mk('span', { display: 'inline-block', width: '54px', height: '5px', borderRadius: '3px', background: 'rgba(215,225,248,0.12)',
                             verticalAlign: 'middle', marginRight: '6px', overflow: 'hidden' });
    bar.append(mk('span', { display: 'block', height: '100%', width: Math.round(100 * Math.max(0, Math.min(1, frac))) + '%', background: color || '#59df8b' }));
    return bar;
  }
  function updateInfo() {
    if (!infoBox) return;
    infoBox.textContent = '';
    if (!ctx) { infoBox.append(mk('div', { margin: '6px 0' }, 'Turn sound on to see what it is doing and the signal path.')); return; }
    const sc = scape(), L = res.last || {}, dev = ctx.sampleRate, chip = audioPath.chip, n64 = engineNow === 'n64', ps2 = sc.hw === 'ps2';
    const head = label => infoBox.append(mk('div', { margin: '10px 0 3px', fontSize: '10px', letterSpacing: '0.14em', color: '#59df8b', opacity: '0.85' }, label));
    const grid = cols => mk('div', { display: 'grid', gridTemplateColumns: cols, columnGap: '8px', rowGap: '2px', alignItems: 'baseline' });
    const cell = (g, v, st) => { const c = mk('div', { minWidth: '0', ...st }); if (v instanceof Node) c.append(v); else if (Array.isArray(v)) c.append(...v); else c.textContent = v; g.append(c); };
    const rows = (list, cols = '76px 1fr') => {
      const g = grid(cols);
      for (const [k, ...vals] of list) { cell(g, k, { color: '#d7e1f8', opacity: '0.7' }); for (const v of vals) cell(g, v, { color: '#d7e1f8' }); }
      infoBox.append(g);
    };

    // Now: the scape, the chord and where it goes next, and the traffic driving it.
    const now = performance.now(), held = now - chordSince, nx = chordTarget(held);
    const owners = slots.filter(sl => sl.key && !sl.key.includes('#') && sl.level > 0.02).length;
    const due = chordHold - held;
    const next = !bedRunning ? 'starts with the first allowed query'
      : !nx.target || nx.target === chord ? (chord === 'home' ? 'stays home until a device pulls it away' : 'holding')
      : `${CHORD_NAMES[nx.target]}${nx.by ? ` (${devName(nx.by)})` : ''}, ${due > 0 ? `in ${mmss(due)}` : 'due'} at the next lull`;
    const hwShort = n64 ? `N64, ${N64_NAMES[n64Game()]}` : ps2 ? 'PS2, cores chained' : 'PS1';
    const tag = trafficTag();
    head('NOW');
    rows([
      ['Scape', `${sc.name} · ${hwShort}`],
      ['Chord', `${CHORD_NAMES[chord]} · held ${mmss(held)}`],
      ['Next', next],
      ['Voicing', `${owners} owner${owners === 1 ? '' : 's'} holding it${lead ? `; busiest device ${devName(lead)}` : ''}`],
      ['Traffic', `${res.qa.length} allowed + ${res.qb.length} blocked a minute${tag ? ` (${tag})` : ''}`],
    ]);

    // The chips side by side.
    const PS_RAM = 455 * 1024;
    const room = core => n64
      ? (() => { const g = window.PhN64.GAMES[n64Game()]; const i = n64Room(core === AMB ? 'amb' : 'act'); return (g.settings[i] || [])[6] || `setting ${i}`; })()
      : window.PH_SPU_TABLES.REVERB_PRESETS[core === AMB ? mix.ambienceRoom : mix.actionRoom].name;
    const voices = core => {
      const asleep = L.asleep && L.asleep[core], n = core === AMB ? L.n0 : L.n1;
      if (core === AMB ? !mix.friendlies : !mix.enemies) return 'off (muted)';
      if (asleep) return 'asleep';
      return n == null ? '-' : [meter(n / 24, n >= 22 ? '#f0b44c' : null), `${n} / 24`];
    };
    const ram = core => { const b = ramUsed[core]; return n64 ? `${Math.round(b / 1024)} KB` : [meter(b / PS_RAM, b / PS_RAM > 0.9 ? '#f0b44c' : null), `${Math.round(b / 1024)} KB`]; };
    head(n64 ? 'VOICES (TWO SOFTWARE MIXERS)' : ps2 ? 'CORES' : 'CHIPS');
    const chipRows = [
      ['', 'Ambience', 'Action'],
      ['Plays', 'friendlies, chord', 'enemies, shots, drones'],
      ['Voices', voices(AMB), voices(ACT)],
      [n64 ? 'Samples' : 'Sound RAM', ram(AMB), ram(ACT)],
      ['Reverb', room(AMB), room(ACT)],
    ];
    if (!n64) chipRows.push(['Wet level', String(mix.ambienceWash), String(mix.actionWash)]);
    if (ps2) chipRows.push(['Chain', 'into action reverb', 'takes ambience in']);
    const g = grid('76px 1fr 1fr');
    chipRows.forEach(([k, a, b], i) => {
      const st = i === 0 ? { color: '#59df8b', opacity: '0.85', fontSize: '11px' } : { color: '#d7e1f8' };
      cell(g, k, { color: '#d7e1f8', opacity: '0.7' }); cell(g, a, st); cell(g, b, st);
    });
    infoBox.append(g);

    // The signal path, in order.
    const conv = Math.abs(dev - chip) < 1 ? 'none, the chip runs at the device rate'
      : dev % chip === 0 ? `exact ${dev / chip}x step` : '32-tap windowed sinc';
    const lvl = v => v == null ? '-' : `${v} dB`;
    head('SIGNAL PATH');
    rows([
      ['Hardware', n64 ? `Nintendo 64 RSP, ${window.PhN64.GAMES[n64Game()].name}'s sound driver`
                       : ps2 ? 'PlayStation 2 SPU2, two cores' : 'PlayStation SPU, two chips'],
      ['Samples', n64 ? '4-bit VADPCM, 16 samples per 9-byte frame, made at 25.6 kHz' : `4-bit ADPCM, 28 samples per 16-byte block${ps2 ? '; 2 s ensemble loops' : ''}`],
      ['Pitch', n64 ? 'RSP 4-tap resampler (64-phase table)' : '4-point Gaussian interpolation'],
      ['Envelope', n64 ? 'envelope mixer, 8-sample ramps, equal-power pan' : 'hardware ADSR per voice'],
      ['Reverb', n64 ? 'EAD reverb: stereo delay ring with decay, leak, and an 8-tap lowpass' : `PS reverb unit per ${ps2 ? 'core' : 'chip'}${ps2 ? ', ambience chained into action (trim -1.7 dB)' : ''}`],
      ['Mixing', n64 ? '64-bit float after 16-bit decode' : '64-bit float, no 16-bit rounding (real chip hiss at about -87 dB)'],
      ['Clock', `chip ${(chip / 1000).toFixed(chip % 1000 ? 3 : 1)} kHz → device ${dev / 1000} kHz; ${conv}`],
      ['Safety', 'limiter at -1 dBFS, only a ceiling'],
      ['Output', [meter((Number(L.rms) + 60) / 60), `${lvl(L.rms)} rms, ${lvl(L.pk)} peak`]],
      ['Cost', `sound CPU ${L.snd ?? '-'} of one core${L.fps ? `; ${L.fps} fps` : ''}`],
      ['Latency', `${audioPath.latencyMs} ms${ctx.playoutStats ? `; dropouts ${ctx.playoutStats.fallbackFramesEvents}` : ''}`],
    ]);
  }
  setInterval(() => { if (panel.style.display !== 'none') updateInfo(); }, 1000);
  gear.addEventListener('click', () => { const open = panel.style.display === 'none'; if (open) buildPanel(); panel.style.display = open ? 'block' : 'none'; });
  // A faint readout of the current chord (and how long it has held), bottom right just above the HUD.
  // It stays visible when the HUD auto-hides, dropping to the bottom edge instead.
  // Resource readout, left of the chord: what is using the machine, and which part. Frame costs come
  // from timing every animation-frame callback (the game's tick, the background's draw, this page's
  // own UI); the sound's comes from the audio thread timing itself. Updated once a second.
  const res = { sndBusy: 0, sndDt: 0, asleep: [0, 0], frames: 0, ms: { game: 0, background: 0, 'sound UI': 0, other: 0 }, since: performance.now(), text: '',
                qa: [], qb: [], peak: 0, ms2: 0, n2: 0 };
  {
    const raf = window.requestAnimationFrame.bind(window);
    const label = cb => cb.name === 'tick' ? 'game' : cb.name === 'draw' ? 'background' : cb.name === 'followHud' ? 'sound UI' : 'other';
    window.requestAnimationFrame = cb => raf(ts => { const a = performance.now(); try { cb(ts); } finally { res.ms[label(cb)] += performance.now() - a; if (cb.name === 'followHud') res.frames++; } });
  }
  function resText() {
    const now = performance.now(), secs = (now - res.since) / 1000;
    if (secs < 1) return res.text;
    const f = Math.max(1, res.frames), ms = k => (res.ms[k] / f).toFixed(1);
    const snd = res.sndDt > 0 ? (100 * res.sndBusy / res.sndDt).toFixed(1) + '%' : '-';
    let v0 = 0, v1 = 0; for (let n = 0; n < 24; n++) { if (env[n] > 0x40) v0++; if (env[24 + n] > 0x40) v1++; }
    const chip = (v, z) => z ? 'zz' : String(v);
    const mem = performance.memory ? ' \u00b7 heap ' + Math.round(performance.memory.usedJSHeapSize / 1048576) + ' MB' : '';
    const fps = Math.round(res.frames / secs), vs = `${chip(v0, res.asleep[0])}+${chip(v1, res.asleep[1])}`;
    // What the sound is responding to and putting out: queries a minute (the data), how many owners
    // are holding the chord, the output level after the chip trim, the scape, the device rate, the
    // Bluetooth/output lead, and dropouts (Chrome reports them).
    for (const q of [res.qa, res.qb]) while (q.length && now - q[0] > 60000) q.shift();
    const owners = slots.filter(sl => sl.key && !sl.key.includes('#') && sl.level > 0.02).length;
    const db = v => v > 0 ? Math.round(20 * Math.log10(v * CHIP_TRIM)) : -120;
    const rms = res.n2 ? db(Math.sqrt(res.ms2 / res.n2)) : -120, pk = db(res.peak);
    const drops = ctx && ctx.playoutStats ? ` \u00b7 dropouts ${ctx.playoutStats.fallbackFramesEvents}` : '';
    const lead = Math.round(ahead());
    res.last = { snd, v0: res.asleep[0] ? 'asleep' : v0, v1: res.asleep[1] ? 0 : v1, n0: v0, n1: v1, fps, asleep: res.asleep.slice(), rms, pk };
    res.text = innerWidth < 760
      ? `${fps}fps g${ms('game')} bg${ms('background')} snd${snd} v${vs} ${res.qa.length}+${res.qb.length}/m ${rms}dB  `
      : `${scape().name} \u00b7 ${engineNow === 'n64' ? `N64 ${N64_NAMES[n64Game()]}` : scape().hw === 'ps2' ? 'PS2 chained' : 'PS1'} \u00b7 ${ctx ? ctx.sampleRate / 1000 : '-'} kHz \u00b7 ${res.qa.length} allowed + ${res.qb.length} blocked /min${trafficTag() ? ` (${trafficTag()})` : ''} \u00b7 chord ${owners} owners \u00b7 out ${rms} dB (peak ${pk})${lead ? ` \u00b7 lead ${lead} ms` : ''}${drops}\n` +
        `${fps} fps \u00b7 game ${ms('game')} \u00b7 bg ${ms('background')} ms/frame \u00b7 sound ${snd} cpu, voices ${vs}${mem}   `;
    res.frames = 0; res.sndBusy = 0; res.sndDt = 0; for (const k in res.ms) res.ms[k] = 0; res.since = now; res.peak = 0; res.ms2 = 0; res.n2 = 0;
    return res.text;
  }
  const chordTag = document.createElement('div');
  css(chordTag, { position: 'fixed', right: '14px', bottom: 'calc(var(--hud-h, 0px) + 10px)', zIndex: 9998, font: '12px ui-monospace, monospace',
                  color: '#d7e1f8', opacity: '0.35', pointerEvents: 'none', display: 'none', letterSpacing: '0.04em', whiteSpace: 'pre' });
  document.addEventListener('DOMContentLoaded', () => document.body.append(btn, gear, panel, chordTag));
  // Sit just above the HUD (its height is the --hud-h CSS variable) and follow its auto-hide:
  // fade and slide away with it, and keep it up while the Mix panel is open, like its menus.
  (function followHud() {
    const hud = window.HUD, h = hud && hud.hideT ? hud.hideT : 0;
    if (hud && panel.style.display !== 'none') hud.revealAt = performance.now();
    const op = String(1 - h), pe = h > 0.5 ? 'none' : 'auto';
    for (const el of [btn, gear, panel]) { if (el.style.opacity !== op) el.style.opacity = op; if (el.style.pointerEvents !== pe) el.style.pointerEvents = pe; }
    const show = on && bedRunning ? 'block' : 'none';
    if (chordTag.style.display !== show) chordTag.style.display = show;
    if (show === 'block') {
      const secs = Math.max(0, Math.floor((performance.now() - chordSince) / 1000));
      const txt = '\u266A ' + CHORD_NAMES[chord] + '  ' + Math.floor(secs / 60) + ':' + String(secs % 60).padStart(2, '0');
      const full = resText() + txt;
      if (chordTag.textContent !== full) chordTag.textContent = full;
      const bottom = `calc(var(--hud-h, 0px) * ${(1 - h).toFixed(3)} + 10px)`;
      if (chordTag.style.bottom !== bottom) chordTag.style.bottom = bottom;
    }
    requestAnimationFrame(followHud);
  })();

  let reviveHooked = false, revive = () => {};
  async function start() {
    engineNow = ENGINE();
    await loadScript(url('spu-tables.js'));
    await loadScript(url('spu-core.js'));
    if (engineNow === 'n64') await loadScript(url('n64-core.js'));
    // Run at the device's own rate, and clock the chip to match it: a 48 kHz family device
    // gets the PS2's 48 kHz clock, a 44.1 kHz family device the PS1's. Then nothing is
    // converted, or only an exact 2x or 4x step (88.2, 96, 176.4, 192 kHz). Any other rate
    // gets one windowed-sinc conversion from 44.1 kHz. 'balanced' buffering trades a few ms
    // for fewer dropouts on an always-on screen.
    // The Mix panel's rate setting can pretend to be another setup: the context then runs at
    // that rate and the browser converts the result to the real device at the very end.
    try { const probe = new AudioContext(); audioPath.device = probe.sampleRate; await probe.close(); } catch {}
    const want = mix.rate === 'auto' ? (audioPath.device || 44100) : +mix.rate;
    try { ctx = new AudioContext({ sampleRate: want, latencyHint: 'balanced' }); } catch { ctx = new AudioContext(); }
    audioPath.context = ctx.sampleRate;
    if (!audioPath.device) audioPath.device = ctx.sampleRate;
    // N64 instruments are made at 25.6 kHz (a touch brighter than the 22.05 kHz typical of cartridge banks,
    // so enemy pops read N64 without being too on the nose), with 128-sample cycles (about 200 Hz).
    if (engineNow === 'n64') { audioPath.chip = window.PhN64.aiRate(window.PhN64.GAMES[n64Game()].rate); RATE = 25600; }
    else RATE = audioPath.chip = ctx.sampleRate % 48000 === 0 ? 48000 : 44100;
    audioPath.latencyMs = Math.round(((ctx.baseLatency || 0) + (ctx.outputLatency || 0)) * 1000);
    for (const f of ['spu-tables.js', 'spu-core.js', ...(engineNow === 'n64' ? ['n64-core.js'] : []), 'spu-worklet.js']) await ctx.audioWorklet.addModule(url(f));
    node = new AudioWorkletNode(ctx, 'ph-spu', { numberOfInputs: 0, outputChannelCount: [2], processorOptions: { cores: CORES, chipRate: audioPath.chip, engine: engineNow } });
    stage = ctx.createGain(); stage.gain.value = CHIP_TRIM;
    // No compressor: it pumped (audible ducking). Levels are set by the mix itself, and a
    // limiter sits at -1 dBFS purely as a safety ceiling; measured peaks stay far below it.
    const limit = ctx.createDynamicsCompressor();
    limit.threshold.value = -1; limit.knee.value = 0; limit.ratio.value = 20; limit.attack.value = 0.003; limit.release.value = 0.25;
    master = ctx.createGain();
    node.connect(stage); stage.connect(limit); limit.connect(master); master.connect(ctx.destination);
    // Status arrives 50 times a second on the audio thread's own clock, which keeps running when the
    // tab is hidden (browser timers don't), so the chord keeps evolving and fading correctly.
    node.port.onmessage = e => {
      const m = e.data;
      if (m.op === 'hello') {
        workletVersion = m.version || 0;
        if (workletVersion !== WORKLET_VERSION) { btn.textContent = '\u266A Sound: reload (stale files)'; console.warn('SPU: worklet version', workletVersion, 'expected', WORKLET_VERSION); }
      }
      else if (m.op === 'status') { env.set(m.env); res.sndBusy += m.busy || 0; res.peak = Math.max(res.peak, m.peak || 0); res.ms2 += m.ms || 0; res.n2++; res.sndDt += m.dt || 20; res.asleep = m.asleep || res.asleep; if (bedRunning) bedTick(Math.min(2000, m.dt || 20)); if (TAP) tapStatus(m, m.dt || 20); }
      else if (m.op === 'error') console.warn('SPU:', m.message);
    };
    const set = instruments(engineNow === 'n64' ? (src, o) => window.PhN64.encodeVadpcm(src, { ...o, rate: RATE }) : window.PhSpu.encodeAdpcm);
    // Each core gets only the samples it plays. Sample RAM must stay below the largest reverb work
    // area (Space Echo, F6C0h bytes at the top of the 512 KB).
    const AMB_ONLY = new Set(['pad', 'glass', 'warm', 'pad_hi', 'glass_hi', 'warm_hi', 'pad_hi2', 'glass_hi2', 'warm_hi2', 'deep_pad', 'deep_warm']), BOTH = new Set(['sine']);
    for (let core = 0; core < CORES; core++) {
      regs(core, [[A.ATTR, ATTR_ON], [A.MVOLL, 0x3FFF], [A.MVOLR, 0x3FFF]]);
      let addr = 0x1010;
      for (const [key, inst] of Object.entries(set)) {
        if (!BOTH.has(key) && (core === AMB) !== AMB_ONLY.has(key)) continue;
        if (addr + inst.data.length > (engineNow === 'n64' ? 0x80000 : 0x80000 - 0xF6C0)) { console.warn('SPU: sample RAM full, skipped', key); continue; }
        node.port.postMessage({ op: 'ram', core, addr, data: inst.data });
        bank[core][key] = { addr, hz: inst.hz };
        addr = (addr + inst.data.length + 15) & ~15;
      }
      ramUsed[core] = addr;
    }
    // Deep space's ensembles play their high notes on the regular octave-up samples (same timbre family).
    for (const name of ['pad', 'warm']) for (const up of ['_hi', '_hi2'])
      if (bank[AMB]['deep_' + name] && bank[AMB][name + up]) bank[AMB]['deep_' + name + up] = bank[AMB][name + up];
    // Phones interrupt audio (lock screen, a call, another app playing). When the page is back, pick
    // up where it left off; if the browser wants a tap first, the next tap anywhere resumes it.
    revive = () => { if (on && ctx && ctx.state !== 'running' && ctx.state !== 'closed') ctx.resume().catch(() => {}); };
    ctx.onstatechange = () => { if (!document.hidden) revive(); };
    if (!reviveHooked) {
      reviveHooked = true;
      document.addEventListener('visibilitychange', () => { if (!document.hidden) revive(); });
      document.addEventListener('pointerdown', () => revive(), { passive: true });
    }
    room[0] = room[1] = null;
    applyMix();
    startBed();
    if (panel.style.display !== 'none') buildPanel();
  }

  // Rebuild everything at a new rate (from the Mix panel), keeping sound on if it was.
  // An engine change (Crystal to or from N64 processing, or a different N64 game's output rate) rebuilds
  // the audio: fade out over about 150 ms first, so the switch is a quick dip, not a cut.
  async function restartSmooth() {
    if (master && ctx) { master.gain.setTargetAtTime(0, ctx.currentTime, 0.04); await new Promise(r => setTimeout(r, 180)); }
    await restart();
  }
  async function restart() {
    const wasOn = on;
    bedRunning = false;
    if (ctx) { try { await ctx.close(); } catch {} }
    ctx = null; node = null; on = false;
    env.fill(0); busyUntil.fill(0); offAt.fill(0); prio.fill(0);
    non[0] = non[1] = eon[0] = eon[1] = 0;
    if (wasOn) { await start(); on = true; await ctx.resume(); }
    btn.textContent = on ? '\u266A Sound: on' : '\u266A Sound: off';
    buildPanel();
  }

  btn.addEventListener('click', async () => {
    try {
      if (!ctx) await start();
      on = !on;
      if (on) await ctx.resume(); else await ctx.suspend();
      btn.textContent = on ? '♪ Sound: on' : '♪ Sound: off';
    } catch (err) {
      btn.textContent = '♪ Sound failed';
      console.warn('Sound could not start:', err);
    }
  });

  // debug(): a snapshot for checking the preview live (worklet version, sounding voices per core).
  function setScape(name) {
    if (!SCAPES[name]) return Object.keys(SCAPES);
    mix = { ...mix, ...SCAPES[name].mix, scape: name }; DEFAULTS = defaultsFor(name);
    saveMix();
    if (ctx && ENGINE() !== engineNow) restartSmooth(); else applyMix();
    return name;
  }
  const debug = () => ({ clamped, voicing, scape: mix.scape, workletVersion, expected: WORKLET_VERSION, assetV: ASSET_V, chord, lead, chordAgeS: Math.round((performance.now() - chordSince) / 1000), slots: slots.map(sl => sl.key ? `${sl.key.replace(/^[^#]*/, '')} ${Math.round(sl.hz)}Hz ${sl.level.toFixed(2)}/${sl.target.toFixed(2)}` : '-'), latencyMs: ctx ? Math.round(((ctx.baseLatency || 0) + (ctx.outputLatency || 0)) * 1000) : null, aheadMs: Math.round(ahead()), dropouts: ctx && ctx.playoutStats ? ctx.playoutStats.fallbackFramesEvents : 'n/a',
    sounding: [0, 1].map(c => Array.from(env.slice(c * 24, c * 24 + 24)).filter(v => v > 0).length) });
  // How far ahead the game should start sounds it can see coming: the output's latency (Bluetooth
  // headphones report 150-250 ms here), so the sound reaches the ears with the picture. Where the
  // browser doesn't report it, 0, and timing is as before.
  function ahead() {
    if (!on || !ctx || ctx.state !== 'running') return 0;
    const ms = ((ctx.outputLatency || 0) + (ctx.baseLatency || 0)) * 1000;
    return ms > 0 ? Math.min(400, ms) : 0;
  }
  window.PhSound = { ship, shot, boom, missile, drone, ahead, debug, recent: () => recentBlocked.slice().reverse(), tap: () => tapBuf.splice(0),
    // Audition a chord by ear: PhSound.tryChord('E'). It holds like any chord, then devices take over again.
    setScape,
    tryChord: name => (name in CHORDS ? auditionChord(name) : Object.keys(CHORDS)) };
})();
