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
  const WORKLET_VERSION = 18;
  let workletVersion = 0;
  const TAU = Math.PI * 2;
  let RATE = 44100; // the chip clock, set at start: 44100 (PS1) or 48000 (PS2)
  const V = (n, r) => 0x1F801C00 + n * 0x10 + r;
  // A voice's start address. The PS1 takes it in 8-byte units (16 bits, so 512 KB); the PS2's SPU2
  // takes a 20-bit halfword address in two registers (high 4 bits, then low 16), reaching all 2 MB.
  // (On the PS2 the driver below turns it into the SPU2's pair; the 8-byte value can exceed 16 bits there.)
  const SSA = (n, addr) => [[V(n, 6), addr >> 3]];
  const A = { MVOLL: 0x1F801D80, MVOLR: 0x1F801D82, EVOLL: 0x1F801D84, EVOLR: 0x1F801D86, KON0: 0x1F801D88, KON1: 0x1F801D8A,
              KOF0: 0x1F801D8C, KOF1: 0x1F801D8E, NON0: 0x1F801D94, NON1: 0x1F801D96, EON0: 0x1F801D98, EON1: 0x1F801D9A, ATTR: 0x1F801DAA };
  const ATTR_ON = 0xC080;

  // Two chip cores, like the PlayStation 2's sound chip: core 0 plays the ambience (allowed
  // ships), core 1 the action (blocked ships, shots, explosions), each with its own reverb.
  const CORES = 2, AMB = 0, ACT = 1;
  let ctx = null, node = null, on = false, stage = null, master = null, analyser = null, limiter = null, recNode = null;
  const env = new Int16Array(24 * CORES);
  const busyUntil = new Float64Array(24 * CORES), offAt = new Float64Array(24 * CORES), prio = new Int8Array(24 * CORES);
  const non = [0, 0], eon = [0, 0], rr = [0, 0];
  const bank = [{}, {}]; // per core: instrument name -> { addr, hz }
  const audioPath = { device: 0, context: 0, chip: 0, latencyMs: 0 };

  const loadScript = src => new Promise((res, rej) => {
    const s = document.createElement('script'); s.src = src; s.onload = res; s.onerror = rej; document.head.appendChild(s);
  });
  const regs = (core, list, extra) => node && node.port.postMessage({ op: 'regs', core, list: engineNow === 'ps2' ? toSpu2(core, list) : list, ...extra });
  // Deep space's sound driver. The page speaks in PS1 register terms; on the PS2 each write goes to the
  // SPU2's own register instead, the way a PS2 game's sound library drives the chip, so the chip only
  // ever sees SPU2 addresses (it ignores the PS1's). Voice registers sit at 1F900000h + 10h per voice
  // (ADSR moved up a slot), start addresses become 20-bit halfword pairs at 1C0h + 0Ch per voice, key
  // on/off and noise live at 1A0h-1A6h and 184h, the reverb send is two gates (VMIXEL and VMIXER, wet
  // left and right), and the volumes are in the core's block at 760h. Core 1 is 400h (and 28h) higher.
  const SPU2_VOICE = { 0x0: 0x0, 0x2: 0x2, 0x4: 0x4, 0x8: 0x6, 0xA: 0x8, 0xC: 0xA };
  function toSpu2(core, list) {
    const out = [], M = 0x1F900000 + core * 0x400, VB = 0x1F900760 + core * 0x28;
    for (const [a, v] of list) {
      const off = a - 0x1F801C00;
      if (off >= 0 && off < 0x180) {
        const n = off >> 4, r = off & 0xF;
        if (r === 0x6 || r === 0xE) { const hw = v * 4, at = M + 0x1C0 + n * 0xC + (r === 0x6 ? 0 : 4); out.push([at, hw >>> 16], [at + 2, hw & 0xFFFF]); }
        else out.push([M + n * 0x10 + SPU2_VOICE[r], v]);
        continue;
      }
      switch (a) {
        case A.MVOLL: out.push([VB, v]); break;
        case A.MVOLR: out.push([VB + 2, v]); break;
        case A.EVOLL: out.push([VB + 4, v]); break;
        case A.EVOLR: out.push([VB + 6, v]); break;
        case A.KON0: out.push([M + 0x1A0, v]); break;
        case A.KON1: out.push([M + 0x1A2, v]); break;
        case A.KOF0: out.push([M + 0x1A4, v]); break;
        case A.KOF1: out.push([M + 0x1A6, v]); break;
        case A.NON0: out.push([M + 0x184, v]); break;
        case A.NON1: out.push([M + 0x186, v]); break;
        case A.EON0: out.push([M + 0x18C, v], [M + 0x194, v]); break;
        case A.EON1: out.push([M + 0x18E, v], [M + 0x196, v]); break;
        case A.ATTR: out.push([M + 0x19A, v & 0x3F80]); break;
        default: out.push([a, v]); // not a PS1 register this page uses: passed on, and the chip counts it if it's not its own
      }
    }
    return out;
  }
  const gen = [new Int32Array(24), new Int32Array(24)];

  // ── Instruments, generated here and encoded to SPU-ADPCM ───────────────
  function additive(len, harmonics) {
    const tmp = new Float64Array(len); let peak = 0;
    if (len > 4096) {
      // Long loops (Deep space's 8 s ensembles): each partial as a rotating phasor, re-anchored to the exact
      // sine every 1024 samples, instead of a Math.sin per partial per sample (about 20x faster; the
      // difference is below 1e-9 of full scale, far under the 16-bit step).
      for (const [h, a] of harmonics) {
        const w = TAU * h / len, cw = Math.cos(w), sw = Math.sin(w);
        let c = 1, sn = 0;
        for (let k = 0; k < len; k++) {
          if ((k & 1023) === 0) { c = Math.cos(w * k); sn = Math.sin(w * k); }
          tmp[k] += a * sn;
          const c2 = c * cw - sn * sw; sn = sn * cw + c * sw; c = c2;
        }
      }
      for (let k = 0; k < len; k++) peak = Math.max(peak, Math.abs(tmp[k]));
    }
    else for (let k = 0; k < len; k++) {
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
  const SOFT_RECIPES = { warm: [[1, 1], [2, 0.1], [3, 0.035]], pad: [[1, 1], [2, 0.32], [3, 0.12], [4, 0.05], [5, 0.02]], glass: [[1, 1], [3, 0.18], [5, 0.06]] };
  // Deep space's 8 s ensemble pads (see instruments): every partial with two quieter twins BREATH[k] cycles per
  // loop above and below it, so partial k breathes at BREATH[k] / 8 Hz. The A/B lab's variants use other rates.
  function deepEnsemble(name, BREATH, enc) {
    const L = 28 * Math.round(8 * RATE / 28), N = Math.round(214 * L / RATE);
    const h = SOFT_RECIPES[name].flatMap(([k, g]) => { const m = BREATH[k - 1] || 2; return [[k * N - m, g * 0.45], [k * N, g], [k * N + m, g * 0.45]]; });
    return { data: (enc || window.PhSpu.encodeAdpcm)(additive(L, h), { loop: true }), hz: RATE * N / L };
  }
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
      // Deep space's PS2-memory instruments: eight-second loops in which every partial has two quieter twins
      // a few cycles per loop above and below it, so the tone breathes like an ensemble (the motion is in the
      // sample; the pitch never moves). The fundamental breathes every 2 s as it always has; the overtones
      // breathe slower, each at its own rate (0.25 to 0.375 Hz), so the colour slowly turns inside the breath
      // instead of the whole tone moving in step. About 220 KB each at 48 kHz: room only the SPU2's 2 MB has
      // (they were 2 s loops of 55 KB, when they had to fit a PS1 chip's 512 KB).
      ...(engineNow !== 'ps2' ? {} : Object.fromEntries(['pad', 'warm'].map(name => ['deep_' + name, deepEnsemble(name, [4, 3, 2, 3, 2], enc)]))),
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
  // PS2 samples start after the hardware's 20 KB and end where core 0's reverb block begins: a core's work area
  // can span up to 128 KB (EEA is set in 128 KB steps), which the A/B lab's bigger rooms use.
  const PS2_SAMPLES = 0x5000, PS2_SAMPLE_END = 0x1C0000;
  // ── Deep space A/B lab ─────────────────────────────────────────────────
  // Switches in the Sound lab, for Deep space (the PS2) only. Every one off is Deep space exactly as it was.
  // Kept per browser, so a setting survives a reload; the lab shows what's on.
  const LAB_KEY = 'ph_sound_lab';
  const lab = { xfeed: false, variants: false, pairs: false, haas: false, room: '', depth: '' };
  try { Object.assign(lab, JSON.parse(localStorage.getItem(LAB_KEY) || '{}')); } catch {}
  const saveLab = () => { try { localStorage.setItem(LAB_KEY, JSON.stringify(lab)); } catch {} };
  const labOn = k => engineNow === 'ps2' && !!lab[k];
  // The ambience room: all of Sony's presets (Space Echo is Deep space's own), Sony's adjustable echo, and real games' settings.
  // Sony's names (libspu's modes; psx-spx calls STUDIO A/B/C Small/Medium/Large, SPACE Space Echo, ECHO Chaos
  // Echo, PIPE Half Echo). Then Sony's ECHO with libspu's delay and feedback settings (four of each, computed with
  // Sony's own arithmetic: ECHO is delay 127 feedback 127, DELAY delay 127 feedback 0). Then real games' settings:
  // the Sony room and the reverb depth (EVOL, 0-7FFFh) each game set, as documented in their decompilations and
  // source ports: PSX Doom and Final Doom per map (PsyDoom; one entry per distinct setting, named by a map that
  // uses it), Crash Team Racing's reverb table (CTR-ModSDK), Metal Gear Solid (mgs_reversing), and Tomb Raider
  // Chronicles (TOMB5). A game setting uses its own depth (the Depth switch doesn't apply).
  const LAB_ROOMS = [['', 'Space', 'sony'], ['room', 'Room', 'sony'], ['studio_small', 'Studio A', 'sony'], ['studio_medium', 'Studio B', 'sony'], ['studio_large', 'Studio C', 'sony'],
                     ['hall', 'Hall', 'sony'], ['half_echo', 'Pipe', 'sony'], ['reverb_off', 'Off', 'sony'],
                     ['chaos_echo', 'Echo (stock: delay 127, feedback 127)', 'echo'], ['delay', 'Delay (stock: delay 127, feedback 0)', 'echo'],
                     ...[32, 64, 96, 127].flatMap(d => [0, 64, 96, 127].filter(fb => d !== 127 || (fb !== 0 && fb !== 127)).map(fb => [`echo_${d}_${fb}`, `Echo: delay ${d}, feedback ${fb}`, 'echo'])),
                     ['game:doom_hangar', 'Doom: Hangar (Space, 0FFFh)', 'game', 'space_echo', 0x0FFF],
                     ['game:fdoom_canyon', 'Final Doom: Canyon (Space, 1FFFh)', 'game', 'space_echo', 0x1FFF],
                     ['game:doom_command_control', 'Doom: Command Control (Hall, 17FFh)', 'game', 'hall', 0x17FF],
                     ['game:doom_central_processing', 'Doom: Central Processing (Hall, 1FFFh)', 'game', 'hall', 0x1FFF],
                     ['game:doom_phobos_lab', 'Doom: Phobos Lab (Studio A, 23FFh)', 'game', 'studio_small', 0x23FF],
                     ['game:doom_toxin_refinery', 'Doom: Toxin Refinery (Studio B, 27FFh)', 'game', 'studio_medium', 0x27FF],
                     ['game:doom_phobos_anomaly', 'Doom: Phobos Anomaly (Studio B, 2DFFh)', 'game', 'studio_medium', 0x2DFF],
                     ['game:doom_computer_station', 'Doom: Computer Station (Studio C, 26FFh)', 'game', 'studio_large', 0x26FF],
                     ['game:doom_containment_area', 'Doom: Containment Area (Studio C, 2FFFh)', 'game', 'studio_large', 0x2FFF],
                     ['game:ctr_pipe', 'Crash Team Racing: Pipe, 2DFFh', 'game', 'half_echo', 0x2DFF],
                     ['game:ctr_room', 'Crash Team Racing: Room, 4FFFh', 'game', 'room', 0x4FFF],
                     ['game:ctr_studio_b', 'Crash Team Racing: Studio B, 37FFh', 'game', 'studio_medium', 0x37FF],
                     ['game:ctr_studio_a', 'Crash Team Racing: Studio A, 37FFh (menus)', 'game', 'studio_small', 0x37FF],
                     ['game:mgs', 'Metal Gear Solid: Studio C, 4000h', 'game', 'studio_large', 0x4000],
                     ['game:trc', 'Tomb Raider Chronicles: Studio B, 1FFFh', 'game', 'studio_medium', 0x1FFF]];
  const labGame = () => labOn('room') ? LAB_ROOMS.find(x => x[0] === lab.room && x[2] === 'game') : null;
  // Depth: how much of the room is heard (the reverb's output level, as games set it), x0.5, x1, or x1.6.
  const LAB_DEPTHS = [['light', 'Light', 0.5], ['', 'Normal', 1], ['heavy', 'Heavy', 1.6]];
  const labDepth = () => lab.depthX != null ? lab.depthX : (LAB_DEPTHS.find(d => d[0] === (lab.depth || '')) || LAB_DEPTHS[1])[2]; // depthX: any value (the loudness checks)
  // Where each ambience voice sits (-1 left .. +1 right), for the cross-fed reverb sends.
  const voicePan = new Float32Array(24);
  // Split reverb sends (the SPU2 gates each voice's reverb send per side; the PS1 can't). 'cross': a voice
  // left of centre feeds only the right side of the room, and the other way round, so its reverb blooms on
  // the far side. 'same': a side voice feeds only its own side, so the two sides of the room are fed by
  // different voices. Centre voices feed both, as before. Exactly what the gates do: no level tweak of ours
  // (the A/B level match keeps the loudness).
  const XF_EDGE = 0.2;
  function sendList(core) {
    if (engineNow !== 'ps2') return [[A.EON0, eon[core] & 0xFFFF], [A.EON1, eon[core] >>> 16]];
    let l = eon[core], r = eon[core];
    if (core === AMB && lab.xfeed) for (let n = 0; n < 24; n++) {
      if (!(eon[core] & (1 << n))) continue;
      const left = voicePan[n] < -XF_EDGE, right = voicePan[n] > XF_EDGE, same = lab.xfeed === 'same';
      if (left) { if (same) r &= ~(1 << n); else l &= ~(1 << n); } else if (right) { if (same) l &= ~(1 << n); else r &= ~(1 << n); }
    }
    const M = 0x1F900000 + core * 0x400; // VMIXEL and VMIXER: the wet gates, left and right
    return [[M + 0x18C, l & 0xFFFF], [M + 0x18E, l >>> 16], [M + 0x194, r & 0xFFFF], [M + 0x196, r >>> 16]];
  }
  const ambRoom = () => labOn('room') ? (labGame() ? labGame()[3] : lab.room) : mix.ambienceRoom;
  const ambWash = () => labGame() ? labGame()[4] / 0x7FFF : mix.ambienceWash * (engineNow === 'ps2' ? labDepth() : 1);
  // Voice roles, for the Sound lab's voice map (what each of a core's 24 voices is doing).
  const voiceRole = new Uint8Array(48); // 0 idle, 1 chord, 2 bass, 3 note, 4 partner, 5 enemy, 6 shot or effect
  // Pad variants: two more versions of each 8 s pad, breathing at their own rates (the fundamental at 0.375
  // and 0.625 Hz instead of 0.5, the overtones shuffled), built and loaded into the free sound RAM the first
  // time a switch needs them. Each owner always gets the same one.
  const VARIANTS = ['', '_b', '_c'], VARIANT_BREATH = { _b: [3, 5, 2, 4, 2], _c: [5, 3, 4, 2, 3] };
  const variantFor = owner => labOn('variants') && bank[AMB].deep_pad_b ? VARIANTS[fnv1a(String(owner) + '#var') % 3] : '';
  let variantsBusy = false;
  async function ensureVariants() {
    if (engineNow !== 'ps2' || !node || bank[AMB].deep_pad_b || variantsBusy) return;
    variantsBusy = true;
    const myNode = node, key = `ps2var|${RATE}`;
    let set = instCache.get(key);
    if (!set) {
      set = {};
      for (const name of ['pad', 'warm']) for (const suf of ['_b', '_c']) { await new Promise(r => setTimeout(r, 0)); set['deep_' + name + suf] = deepEnsemble(name, VARIANT_BREATH[suf]); }
      instCache.set(key, set);
    }
    if (node === myNode && engineNow === 'ps2') {
      let addr = ramUsed[AMB];
      for (const [k, inst] of Object.entries(set)) {
        if (addr + inst.data.length > PS2_SAMPLE_END) { console.warn('SPU: sample RAM full, skipped', k); continue; }
        node.port.postMessage({ op: 'ram', core: 0, addr, data: inst.data });
        bank[AMB][k] = bank[ACT][k] = { addr, hz: inst.hz, blocks: inst.data.length >> 4 };
        addr = (addr + inst.data.length + 15) & ~15;
      }
      ramUsed[AMB] = ramUsed[ACT] = addr;
    }
    variantsBusy = false;
  }
  // Stereo pairs: the four main chord voices (slots 0-3) each get a partner voice (14-17) playing the next
  // variant, from a different point in its loop, the two spread apart around the voice's place (equal
  // power, so the level holds). Switched on, a pair opens over about a second; off, it closes and the
  // partner stops.
  const PAIRED = [0, 1, 2, 3], PAIR_SPREAD = 0.35;
  const partnerOf = n => 14 + PAIRED.indexOf(n);
  let pairsLive = false; // partner voices reserved (on, or still closing)
  const bedReserve = () => 14 + (pairsLive ? PAIRED.length : 0);
  // Haas pairs: each friendly note as two voices, one on each side, the far side up to HAAS_MS later (by
  // how far off centre the ship is), timed to the chip sample. At the centre it's the same note as before.
  const HAAS_MS = 0.6;
  // Level match: every combination of switches keeps Deep space's loudness. The switches only change the
  // ambience, so only the ambience level is trimmed (shots and enemies, which set the peaks, are untouched).
  // The switches interact (recycling decides how many notes the pairs and Haas voices leave room for, and the
  // boosts compound), so each combination (sends|room|variants pairs haas) has its own trim
  // in dB, solved from its untrimmed loudness on the recorded traffic (BS.1770, the game's pacing), for both
  // sides on and for the friendlies alone (with the enemies off the ambience is the whole mix).
  // Ordered sends x room (LAB_ROOMS order) x voice (variants pairs haas as a 3-bit number) x mode (both
  // sides, friendlies only) x depth (light, normal, heavy), in 0.2 dB steps; and which ones are measured exactly
  // (each solved from rendered stems with BS.1770 gating), the rest estimated from a model of the stems.
  const LAB_TRIM_B64 = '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';
  const LAB_EXACT_B64 = '////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////';
  const b64 = t => Uint8Array.from(atob(t), ch => ch.charCodeAt(0));
  const LAB_TRIM = new Int8Array(b64(LAB_TRIM_B64).buffer), LAB_EXACT = b64(LAB_EXACT_B64), LAB_SENDS = [false, 'cross', 'same'];
  function labIndex() {
    const s = LAB_SENDS.indexOf(lab.xfeed || false), r = LAB_ROOMS.findIndex(x => x[0] === (lab.room || ''));
    return s < 0 || r < 0 ? -1 : (s * LAB_ROOMS.length + r) * 8 + ((+!!lab.variants << 2) | (+!!lab.pairs << 1) | +!!lab.haas);
  }
  // With the enemies off the ambience is the whole mix, so it has its own trims. (Enemies only: the switches change
  // nothing audible.) notrim: measuring the untrimmed level (the checks).
  function labTrimDb() {
    if (engineNow !== 'ps2' || lab.notrim) return 0;
    const c = labIndex(), d = LAB_DEPTHS.findIndex(x => x[0] === (lab.depth || ''));
    return c < 0 ? 0 : LAB_TRIM[c * 6 + (mix.enemies ? 0 : 3) + (d < 0 ? 1 : d)] * 0.2;
  }
  const labExact = () => { const c = labIndex(); return c >= 0 && !!(LAB_EXACT[c >> 3] & (1 << (c & 7))); };

  const ambLevel = () => mix.ambience * Math.pow(10, labTrimDb() / 20);
  // A partner voice (stereo pairs) can find a finished note's tail still on its voice: it fades that out first,
  // over PARTNER_FADE_MS, the way the hardware frees a voice.
  const PARTNER_FADE_MS = 300;
  const voiceVol = new Float32Array(96); // each voice's last written left and right volume
  // Fading a tail out to reuse its voice, the way the hardware does it: a fast exponential release (rate 10,
  // about 43 ms per e-fold, -60 dB in about 0.3 s) and a key-off, so the chip's own envelope fades it sample by
  // sample.
  function fadeVoice(core, n, ms) {
    const i = core * 24 + n;
    for (let k = followers.length - 1; k >= 0; k--) if (followers[k].core === core && followers[k].n === n) followers.splice(k, 1);
    regs(core, [[V(n, 0xA), 0x1FC0 | (1 << 5) | 10], n < 16 ? [A.KOF0, 1 << n] : [A.KOF1, 1 << (n - 16)]], { gen: [[n, ++gen[core][n]]] });
    voiceVol[i * 2] = voiceVol[i * 2 + 1] = 0;
    busyUntil[i] = performance.now() + ms + 20; offAt[i] = performance.now(); prio[i] = 0;
  }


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
    // long eight-second ensemble instruments that only its 2 MB sound memory makes room for, under Space
    // Echo on both cores; half as many friendly notes swelling in slowly, enemies an octave down. It uses all
    // four chords (Michael: D9sus4 is dark and moody enough here). Every query plays a friendly note, an
    // octave lower than the other scapes', as a soft swell (a 2.2 s rise released at 0.9 s, peaking about 8 dB
    // down: Michael liked it barely there, then wanted it slightly more, so gain 1 instead of 0.75). Under the
    // chord's foundation, a sine an octave below the sub (27 Hz and up): felt on subs and good headphones,
    // simply not reproduced by small speakers. The chord is spread 1.5x wider and each of its voices drifts
    // slowly across the field (about +-0.2 over 40 to 80 s), so it turns around you.
    deep: { name: 'Deep space', hw: 'ps2', soft: ['deep_warm', 'deep_pad', 'deep_warm'], noteShift: -12, bedShift: 0, attack: 15, attackStep: 2, release: 20, noteGain: 1, bedWidth: 1.5, bedDrift: 0.2, subOctave: 0.4,
            arp: 1, noteEvery: 1, blockedShift: -12, fallback: 'E',
            mix: { ambienceRoom: 'space_echo', ambienceWash: 0.58, actionRoom: 'space_echo', actionWash: 0.4, tilt: -2 } },
    // Crystal: the N64, through Star Fox 64's sound driver (its stage reverbs: Meteo's long cross-fed room
    // for the ambience, Corneria's for the action). Quick rising three-note figures; away chords lean a little
    // brighter (Em7b6(11) gives way to D9sus4).
    crystal: { name: 'Crystal', hw: 'n64', game: 'sf64', n64Rooms: { amb: 2, act: 1 }, soft: ['glass', 'pad', 'warm'], noteShift: 0, bedShift: 0, attack: 9, release: 13,
               arp: 3, noteEvery: 1, blockedShift: 0, noteGain: 0.7, chordSwap: { E: 'D' }, fallback: 'F', restGap: true, bassBreath: true, bedArp: true,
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
  // Each scape's hardware is its own engine: two PS1 chips (Nebula), one PS2 SPU2 with its two cores sharing
  // 2 MB (Deep space), or the N64 (Crystal). Switching between them rebuilds the audio.
  const ENGINE = () => scape().hw === 'n64' ? 'n64' : scape().hw === 'ps2' ? 'ps2' : 'ps1';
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
  let chainOn = false;
  // Per-scape level trim on the master: Deep space's chain made it 1.7 dB louder, and every-query friendlies at
  // gain 1 another 2.4 LU (-22.3 vs -24.7 LUFS on the recorded traffic), so it plays at its earlier loudness.
  const CHAIN_TRIM_DB = { deep: -4.1 };
  // Loudness per scape and per mode (both sides, enemies only, friendlies only), in dB on the master: every one
  // lands on -24 LUFS (BS.1770) for the 3 min recorded traffic played the way the game paces it (one ship every
  // 130 ms, shot and exploding 3.4 s after it appears), with true peaks at -5.8 dBTP or lower. Measured.
  const MODE_TRIM_DB = { nebula: { both: 0.11, enemies: 1.06, friendlies: 1.64 }, deep: { both: 3.17, enemies: 4.18, friendlies: 4.74 }, crystal: { both: 1.32, enemies: 0.53, friendlies: 3.98 } };
  const playMode = () => mix.enemies && mix.friendlies ? 'both' : mix.enemies ? 'enemies' : mix.friendlies ? 'friendlies' : 'both';
  const modeTrimDb = () => (MODE_TRIM_DB[mix.scape] || {})[playMode()] || 0;
  function applyMix(what) {
    if (!node) return;
    // The best of both: the PlayStation chip, clocked to the device (PS1 44.1 kHz or PS2 48 kHz, nothing
    // resampled), with the PS2's core chaining: the ambience chip's whole output also feeds the action
    // chip's reverb, a second room behind the first. Trimmed by its measured extra loudness per scape, so
    // switching it compares character, not level.
    // Every change glides (no steps, so no pops): the master level over about 50 ms, the chain amount in
    // the audio thread, and the reverb as below.
    const chained = scape().hw === 'ps2' && engineNow !== 'n64';
    // (A side switched on or off glides to its level over about half a second, under the chord's own fade.)
    if (!what || what === 'master' || what === 'chain' || what === 'mode') master.gain.setTargetAtTime(mix.master * Math.pow(10, ((chained ? CHAIN_TRIM_DB[mix.scape] || 0 : 0) + modeTrimDb()) / 20), ctx.currentTime, what === 'mode' ? 0.5 : 0.05);
    // (Chaining is a PS2 feature; the N64 path has its own reverb per game.)
    // Switching into a chained scape, the chain waits for the new rooms to settle (the reverbs restart at
    // about 0.2 s) and blends in slowly: snapped on at once, the ambience reverb's first big echo hit the
    // action reverb with its own and surged about 15 dB for a third of a second (Nebula to Deep space).
    if (!what || what === 'chain') {
      node.port.postMessage({ op: 'dropq', chain: true }); // a newer switch cancels a still-pending chain change
      const switching = chained && !chainOn && room[AMB] !== null;
      node.port.postMessage({ op: 'chain', amount: chained ? 1 : 0, ...(switching ? { delay: 1200, ms: 1500 } : {}) });
      chainOn = chained;
    }
    const roomKey = (k, core) => engineNow === 'n64' ? `${n64Game()}|${n64Room(core)}` : k;
    if (!what || what === 'ambienceRoom' || what === 'ambienceWash') setRoom(AMB, roomKey(ambRoom(), 'amb'), ambWash());
    if (!what || what === 'actionRoom' || what === 'actionWash') setRoom(ACT, roomKey(mix.actionRoom, 'act'), mix.actionWash);
  }
  // Reverb changes without pops: a new wash level glides there over 160 ms; a new room fades the reverb
  // out over 160 ms, is swapped in while silent (timed on the audio thread), then fades in over 400 ms.
  // The same room is never reloaded (that would wipe its tail).
  const room = [null, null], wash = [0, 0];
  // Where each core's reverb level is right now, from the last glide scheduled (a dropped glide stops there).
  const washGlide = [[], []];
  const washNow = core => {
    const now = performance.now(), gs = washGlide[core].filter(g => now >= g.t0 + g.delay);
    if (!gs.length) return washGlide[core].length ? washGlide[core][0].from : wash[core];
    const g = gs[gs.length - 1], x = Math.min(1, (now - g.t0 - g.delay) / g.ms);
    return g.from + (g.to - g.from) * x;
  };
  function glideWash(core, from, to, ms, delay) {
    washGlide[core].push({ t0: performance.now(), from, to, ms: Math.max(1, ms), delay: delay || 0 });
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
    // Anything an earlier switch still has queued on this core (its fades, its room swap) is dropped first.
    node.port.postMessage({ op: 'dropq', core, addrs: engineNow === 'ps2' ? toSpu2(core, [[A.EVOLL, 0], [A.EVOLR, 0]]).map(([a]) => a) : [A.EVOLL, A.EVOLR], reverb: key !== room[core] });
    const cur = washNow(core); washGlide[core] = []; // the dropped glides are forgotten too
    if (key === room[core]) { if (w !== wash[core] || Math.abs(cur - w) > 1e-3) { glideWash(core, cur, w, 160, 0); wash[core] = w; } return; }
    glideWash(core, cur, 0, 160, 0);
    node.port.postMessage({ op: 'reverb', core, key, delay: 180 });
    // The new room starts from an empty work area; for its first moments its echoes arrive unevenly (a
    // recording caught that as a quiet grainy flutter when it faded in at 0.2-0.6 s). It runs silent until
    // 0.9 s, by then a smooth wash, then fades in over 1.2 s.
    glideWash(core, 0, w, 1200, 900);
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
  let lastVol = 0;
  function play(o) {
    const core = o.core, p = o.prio || 0;
    const n = freeVoice(core, p, core === AMB ? bedReserve() : 0);
    if (n < 0) return -1;
    const i = core * 24 + n;
    let inst = bank[core][o.inst + (o.var || '')] || bank[core][o.inst];
    if (!inst) return -1;
    // Above the register's 4x ceiling, the octave-up sample (if this timbre has one); otherwise count it.
    for (const up of ['_hi', '_hi2']) if (o.hz / inst.hz * 0x1000 > 0x3FFF && bank[core][o.inst + up]) inst = bank[core][o.inst + up];
    if (o.hz / inst.hz * 0x1000 > 0x3FFF) clamped++;
    let [l, r] = pan(o.x);
    if (o.side === 'L') r = 0; else if (o.side === 'R') l = 0; // one side of a Haas pair
    const vol = Math.min(0x3FFF, STAGE * o.vol * (TIMBRE_GAIN[o.inst] || 1) * (o.tilt ? tiltGain(o.hz) : 1) * (o.steady ? 1 : density())
                                * (core === ACT && !o.noBurst ? burstGain() : 1));
    const pitch = Math.max(1, Math.min(0x3FFF, Math.round(o.hz / inst.hz * 0x1000)));
    non[core] = o.noise ? non[core] | (1 << n) : non[core] & ~(1 << n);
    eon[core] = o.reverb ? eon[core] | (1 << n) : eon[core] & ~(1 << n);
    const now = performance.now(), d = o.delayMs || 0;
    busyUntil[i] = now + d + o.lenMs + 80; offAt[i] = now + d + o.lenMs; prio[i] = p;
    voiceVol[i * 2] = Math.round(vol * l); voiceVol[i * 2 + 1] = Math.round(vol * r);
    // The core-wide noise and reverb masks go now; the note itself starts after delayMs on the audio
    // thread's clock (sample-accurate, so flams like a double shot's two guns are exact every time).
    if (core === AMB) voicePan[n] = Math.max(-1, Math.min(1, ((o.x ?? 0.5) - FIELD_LO) / (FIELD_HI - FIELD_LO) * 2 - 1));
    regs(core, [[A.NON0, non[core] & 0xFFFF], [A.NON1, non[core] >>> 16], ...sendList(core)]);
    regs(core, [[V(n, 0), Math.round(vol * l) & 0x3FFF], [V(n, 2), Math.round(vol * r) & 0x3FFF],
          [V(n, 4), pitch], ...SSA(n, inst.addr), [V(n, 8), o.adsr1], [V(n, 0xA), o.adsr2],
          n < 16 ? [A.KON0, 1 << n] : [A.KON1, 1 << (n - 16)]], { gen: [[n, ++gen[core][n]]], delay: d, exact: o.exact });
    // The release is scheduled in the audio thread (sample-accurate, never throttled when the tab
    // is hidden), and skipped if this voice has been started again by then.
    regs(core, [n < 16 ? [A.KOF0, 1 << n] : [A.KOF1, 1 << (n - 16)]], { delay: d + o.lenMs, guard: { n, g: gen[core][n] }, exact: o.exact });
    env[i] = 0x7FFF; // counts as sounding until the next status update
    voiceRole[i] = o.role || (core === AMB ? 3 : p === 1 ? 5 : 6); lastVol = vol;
    tapEv({ kind: 'play', core, inst: o.inst, hz: Math.round(o.hz), vol: Math.round(vol), x: +(o.x ?? 0.5).toFixed(2), prio: p });
    if (o.follow) followers.push({ core, n, i, vol, stamp: offAt[i], until: now + o.lenMs + 4000, getX: o.follow, x: o.x, side: o.side });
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
  // A Haas pair: the note on the left and right as separate voices, the side away from the ship later by up
  // to HAAS_MS. Both or neither: if only one voice was free, it plays the whole note as usual.
  function haasPlay(o) {
    const p = Math.max(-1, Math.min(1, ((o.x ?? 0.5) - FIELD_LO) / (FIELD_HI - FIELD_LO) * 2 - 1)), lag = HAAS_MS * Math.abs(p), d = o.delayMs || 0;
    const a = play({ ...o, side: 'L', exact: true, delayMs: d + (p > 0 ? lag : 0) });
    if (a < 0) return;
    const b = play({ ...o, side: 'R', exact: true, delayMs: d + (p < 0 ? lag : 0) });
    if (b < 0) { // no second voice: the first takes the whole note, before it starts
      const [l, r] = pan(o.x), f = followers.find(x => x.core === o.core && x.n === a);
      if (f) f.side = undefined;
      const vol = f ? f.vol : lastVol; // (queued after the first voice's own start writes, at the same sample)
      voiceVol[a * 2] = Math.round(vol * l); voiceVol[a * 2 + 1] = Math.round(vol * r);
      regs(o.core, [[V(a, 0), Math.round(vol * l) & 0x3FFF], [V(a, 2), Math.round(vol * r) & 0x3FFF]], { delay: d + (p > 0 ? lag : 0), exact: true });
    }
  }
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
      let [l, r] = pan(f.x);
      if (f.side === 'L') r = 0; else if (f.side === 'R') l = 0;
      voiceVol[f.i * 2] = Math.round(f.vol * l); voiceVol[f.i * 2 + 1] = Math.round(f.vol * r);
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
        const note = { core: AMB, inst: timbre, var: variantFor(parseDomain(domain).owner || 'ip'), hz: 220 * Math.pow(2, semi / 12) * v.tune, x: xFrac, lenMs: arp > 1 ? 500 : (sc.holdMs || 900),
               vol: 670 * ambLevel() * lg * (sc.noteGain || 1) * Math.pow(0.8, k) * Math.pow(10, (Math.random() - 0.5) * 0.8 / 20), delayMs: k * 60 + Math.random() * 6,
               reverb: true, tilt: true, steady: true, follow,
               adsr1: ((sc.attack + v.fl.attack) << 10) | ((sc.attackStep || 0) << 8) | 0xFF, adsr2: (1 << 15) | (1 << 14) | (14 << 8) | ((sc.sustainStep ?? 2) << 6) | (1 << 5) | rel };
        if (labOn('haas')) haasPlay(note); else play(note);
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
  const noteName = hz => { const m = Math.round(69 + 12 * Math.log2(hz / 440)); return ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'][((m % 12) + 12) % 12] + (Math.floor(m / 12) - 1); };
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
  const softFor = owner => { const S = scape().soft; return S[fnv1a(owner) % S.length]; };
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
    // An owner whose rest is over but whose last voice is still fading out sits this pass out, so a rest
    // is a real breath: without it, a slow fade outlasting the rest carried the same tone on for minutes.
    // Only while at least two other voices above 100 Hz are holding the chord, so it never thins to nothing.
    const holding = slots.filter(sl => sl.key && !sl.resting && sl.target > 0 && sl.level > 0.02 && sl.hz >= 100).length;
    // Only on a scape that asks for it (Crystal): Nebula and Deep space keep the long, slow build (Michael).
    const fading = new Set(); if (scape().restGap && holding >= 2) for (const sl of slots) if (sl.key && sl.resting && !sl.key.includes('#') && sl.level >= 0.003) fading.add(sl.key);
    const ranked = !mix.friendlies ? [] : [...energy].filter(([k, x]) => x.e > 0.15 && now >= x.restUntil && !fading.has(k)).sort((a, b) => b[1].e - a[1].e).slice(0, chord === 'home' ? 5 : 4);
    const want = new Map();
    // An owner's chord voice takes the current scape's timbre for that owner (as its notes do), not the one it was
    // first heard with: after a scape switch the old scape's timbre may not exist on the new chip.
    for (const [k, x] of ranked) want.set(k, { x, inst: softFor(k), steps: 0, gain: 1 });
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
        want.set(`${k}#${x.turn || 0}.${c}`, { x, inst: SOFT_ALL[(SOFT_ALL.indexOf(softFor(k)) + 1 + c) % SOFT_ALL.length], steps: shape[c], gain: 0.5 });
      }
    }
    // A felt foundation for good headphones and speakers: a soft sine an octave or two below the
    // busiest owner's note (40 to 100 Hz), at a low level. It rests and returns with its owner.
    if (ranked.length) {
      const [k, x] = ranked[0];
      let hz = noteHz(x, 0);
      while (hz > 100) hz /= 2;
      if (chord === 'home') {
        want.set(`${k}#sub`, { x, inst: 'sine', steps: 0, gain: 0.35, hz, sub: true });
        if (scape().subOctave && hz / 2 >= 27) want.set(`${k}#sub2`, { x, inst: 'sine', steps: 0, gain: 0.35 * scape().subOctave, hz: hz / 2, sub: true });
      }
    }
    if (chord !== 'home' && mix.friendlies) {
      // Away from home, the chord's own foundation: the sub, a bass pad an octave up, and the root again
      // an octave higher (the note that makes the same domain notes a new chord). It belongs to the
      // chord, not to an owner, so it doesn't vanish when an owner rests; it follows overall traffic.
      let e = 0; for (const o of energy.values()) e = Math.max(e, o.e);
      if (e > 0.15) {
        const x = { e }, root = chordSub(chord);
        want.set(`chord#sub@${chord}`, { x, inst: 'sine', steps: 0, gain: 0.45, hz: root, sub: true });
        if (scape().subOctave && root / 2 >= 27) want.set(`chord#sub2@${chord}`, { x, inst: 'sine', steps: 0, gain: 0.45 * scape().subOctave, hz: root / 2, sub: true });
        // The bass pad breathes: on for about 60 s, out for about 30 (the sub holds the root meanwhile),
        // so a long away stretch moves instead of droning on one held tone.
        const bassKey = `chord#bass@${chord}`, others = slots.filter(sl => sl.key && sl.key !== bassKey && !sl.resting && sl.target > 0 && sl.level > 0.02 && sl.hz >= 100).length;
        if (!scape().bassBreath || (now - chordSince) % 90000 < 60000 || others < 2) want.set(`chord#bass@${chord}`, { x, inst: 'pad', steps: 0, gain: 0.75, hz: root * 2, sub: true });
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
      // Bass spacing: below 160 Hz, two voices a step or two apart beat (the floor pulsed at 8 to 16 Hz:
      // two home subs a whole step apart overlapping in a handoff, or a low owner note against a low
      // companion). A new floor voice within 2.5 semitones of one still sounding: the chord's own
      // foundation goes in and the clashing voice is let go; a home sub waits for the old one to fade;
      // any other voice moves up an octave.
      if (lockTo < 0 && hz < 160) {
        const clashes = slots.filter((o, j) => j !== n && o.key && o.level > 0.01 && o.hz < 160 && (c => c > 0.5 && c < 2.5)(Math.abs(12 * Math.log2(hz / o.hz))));
        if (clashes.length) {
          voicing.floor = (voicing.floor || 0) + 1;
          if (own) for (const o of clashes) { o.target = 0; o.resting = true; }
          else if (w.sub) { for (const o of clashes) if (o.target === 0) o.quick = true; continue; } // the old sub, already leaving, goes quickly
          else {
            hz *= 2;
            // Moved up, it gets the same unison lock as any voice (else it can land a few cents off a voice there).
            const up = slots.findIndex((o, j) => j !== n && o.key && (o.level > 0.02 || o.target > 0) && Math.abs(1200 * Math.log2(hz / o.hz)) < 50);
            if (up >= 0) { hz = slots[up].hz; lockTo = up; voicing.moved++; }
          }
        }
      }
      if (!w.steps && !w.sub) { w.x.since = now; w.x.turn = (w.x.turn || 0) + 1; }
      Object.assign(sl, { key: k, inst: w.inst, hz, level: 0, target: level(w), written: 0, resting: false, quick: false, pitchReg: -1, keyed: true, driftOf: lockTo >= 0 ? (slots[lockTo].driftOf ?? lockTo) : n, pan: w.sub ? 0 : PANS[n] });
      voicePan[n] = /#(sub|bass)/.test(k) ? 0 : sl.pan * (scape().bedWidth || 1);
      voiceRole[n] = /#(sub|bass)/.test(k) ? 2 : 1;
      sl.var = variantFor(k.split('#')[0]);
      const vinst = bank[AMB][w.inst + sl.var] || inst;
      // Silent retune: volume is already zero, then the voice restarts on the new note and timbre.
      list.push([V(n, 0), 0], [V(n, 2), 0], [V(n, 4), Math.round(hz / inst.hz * 0x1000)], ...SSA(n, vinst.addr),
                n < 16 ? [A.KON0, 1 << n] : [A.KON1, 1 << (n - 16)]);
      gens.push([n, ++gen[AMB][n]]);
      if (sl.partner) keyPartner(n, list, gens); // its partner moves to the new note with it, also from silence
    }
    if (list.length) regs(AMB, labOn('xfeed') ? list.concat(sendList(AMB)) : list, { gen: gens });
  }
  // A partner voice: the slot's note on the next variant, started partway into its loop (so the two are
  // never in step), silent until bedTick opens the pair. Its loop start is set explicitly (LSA), since it
  // doesn't start at the beginning of the sample.
  function keyPartner(n, list, gens) {
    const sl = slots[n], pn = partnerOf(n), base = bank[AMB][sl.inst];
    const inst = bank[AMB][sl.inst + VARIANTS[(VARIANTS.indexOf(sl.var || '') + 1) % 3]] || base;
    if (!inst || !base) return;
    const off = Math.floor((inst.blocks || 1) * 0.37) * 16;
    non[AMB] &= ~(1 << pn); eon[AMB] |= 1 << pn;
    voicePan[pn] = Math.min(1, (sl.pan + PAIR_SPREAD) * (scape().bedWidth || 1)); voiceRole[pn] = 4;
    list.push([V(pn, 0), 0], [V(pn, 2), 0], [V(pn, 4), Math.round(sl.hz / base.hz * 0x1000)], ...SSA(pn, inst.addr + off), [V(pn, 0xE), inst.addr >> 3],
              [V(pn, 8), 0x00FF], [V(pn, 0xA), 0x1FC0 | (1 << 5) | 16], [A.NON0, non[AMB] & 0xFFFF], ...sendList(AMB), [A.KON0, 1 << pn]);
    gens.push([pn, ++gen[AMB][pn]]);
    env[pn] = 0x7FFF; busyUntil[pn] = Infinity; offAt[pn] = Infinity;
    sl.partner = true; sl.wkey = '';
  }
  // Once per bedTick: open, close, and start or stop the partners.
  function pairTick(dt) {
    if (!pairsLive) return;
    const list = [], gens = [], now = performance.now(), k = 1 - Math.exp(-dt / 400);
    let any = false;
    for (const n of PAIRED) {
      const sl = slots[n], pn = partnerOf(n);
      const want = labOn('pairs') && sl.key && sl.keyed && !/#(sub|bass)/.test(sl.key) && !!bank[AMB][sl.inst + '_b'];
      if (want && !sl.partner) {
        if (env[pn] <= 0x40 && now > busyUntil[pn]) { keyPartner(n, list, gens); sl.claim = 0; }
        else if (!sl.claim && now >= offAt[pn]) { fadeVoice(AMB, pn, PARTNER_FADE_MS); sl.claim = now; } // a finished tail is in the way: fade it
        else if (sl.claim && now > sl.claim + PARTNER_FADE_MS + 40) { keyPartner(n, list, gens); sl.claim = 0; }
      }
      sl.pb = (sl.pb || 0) + ((want && sl.partner ? 1 : 0) - (sl.pb || 0)) * k;
      if (!want && sl.partner && sl.pb < 0.01) {
        sl.pb = 0; sl.partner = false; sl.wkey = '';
        list.push([V(pn, 0), 0], [V(pn, 2), 0], [A.KOF0, 1 << pn]);
        busyUntil[pn] = now + 200; offAt[pn] = now; voiceRole[pn] = 0;
      }
      if (sl.partner || sl.pb > 0) any = true;
    }
    if (list.length) regs(AMB, list, { gen: gens });
    if (!any && !labOn('pairs')) pairsLive = false;
  }

  // A/B lab switches, live. The cross-fed sends change under a quick dip of the ambience reverb (120 ms
  // down, swap, 400 ms back), so the change is heard as a breath, never a click.
  function labSet(k, v) {
    lab[k] = v; saveLab();
    if (!node || engineNow !== 'ps2') return;
    if (k === 'xfeed') {
      node.port.postMessage({ op: 'dropq', core: AMB, addrs: toSpu2(AMB, [[A.EVOLL, 0], [A.EVOLR, 0]]).map(([a]) => a) });
      const cur = washNow(AMB), w = ambWash(); washGlide[AMB] = [];
      glideWash(AMB, cur, 0, 120, 0);
      regs(AMB, sendList(AMB), { delay: 130 });
      glideWash(AMB, 0, w, 400, 140);
      wash[AMB] = w;
    }
    else if (k === 'room') applyMix('ambienceRoom');
    else if (k === 'depth') applyMix('ambienceWash');
    else if (k === 'variants' && v) ensureVariants(); // new notes and chord voices pick them up from here on
    else if (k === 'pairs' && v) { ensureVariants(); pairsLive = true; }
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
    if (scape().bedArp) bedArpTick(dt);
    pairTick(dt);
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
    const maxStep = Math.pow(10, (nowMs < bedQuickUntil ? 0.8 : 0.4) / 20); // 0.8 dB in the quick return after a restart
    for (const sl of slots) {
      const moodVoice = /#(sub|bass|root|color)@/.test(sl.key || '');
      // Friendlies switched off: a quick fade (the 0.4 dB step limit keeps it smooth, about 1.5 s to silence).
      const tau = !mix.friendlies ? 300 : sl.target > sl.level ? (nowMs < bedQuickUntil ? 600 : moodVoice ? 7000 : 2500) : sl.quick ? 1000 : moodVoice ? 7000 : sl.resting ? 6000 : 10000;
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
    bedGlide.amb = bedGlide.amb === null ? ambLevel() : bedGlide.amb + (ambLevel() - bedGlide.amb) * gk;
    // The scape's chord width and drift glide too (snapped on a switch, they jumped every voice's pan: a click).
    bedGlide.w = bedGlide.w == null ? (scape().bedWidth || 1) : bedGlide.w + ((scape().bedWidth || 1) - bedGlide.w) * gk;
    bedGlide.d = bedGlide.d == null ? (scape().bedDrift || 0) : bedGlide.d + ((scape().bedDrift || 0) - bedGlide.d) * gk;
    slots.forEach((sl, n) => {
      const low = /#(sub|bass)/.test(sl.key || ''), sw = low ? 1 : bedGlide.w, sd = low ? 0 : bedGlide.d; // the sub and bass stay centred
      const [gl, gr] = panPos(Math.max(-1, Math.min(1, (sl.pan + sd * Math.sin(2 * Math.PI * t / (40 + ((n * 7.3) % 40)) + n * 1.7)) * sw)));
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
        if (pitch !== sl.pitchReg) { sl.pitchReg = pitch; list.push([V(n, 4), pitch]); if (sl.partner) list.push([V(partnerOf(n), 4), pitch]); }
      }
      // A stereo pair: the voice and its partner spread apart around the voice's place by up to PAIR_SPREAD,
      // equal power between them, opening and closing with sl.pb.
      if (sl.partner || sl.pb > 0) {
        const pb = sl.pb || 0, pos = (sl.pan + sd * Math.sin(2 * Math.PI * t / (40 + ((n * 7.3) % 40)) + n * 1.7)) * sw;
        const [al, ar] = panPos(Math.max(-1, Math.min(1, pos - PAIR_SPREAD * pb))), [bl, br] = panPos(Math.max(-1, Math.min(1, pos + PAIR_SPREAD * pb)));
        const va = v * Math.sqrt(1 - pb / 2), vb = v * Math.sqrt(pb / 2);
        const w4 = [va * al, va * ar, vb * bl, vb * br].map(x => Math.round(x) & 0x3FFF), key = w4.join(',');
        if (key !== sl.wkey) {
          sl.wkey = key; sl.written = v;
          list.push([V(n, 0), w4[0]], [V(n, 2), w4[1]]);
          if (sl.partner) list.push([V(partnerOf(n), 0), w4[2]], [V(partnerOf(n), 2), w4[3]]);
        }
        // Silent and done: switched off like any chord voice (pairTick then closes and stops the partner).
        if (sl.level === 0 && sl.target === 0 && sl.keyed) { sl.keyed = false; sl.key = null; sl.resting = false; list.push(n < 16 ? [A.KOF0, 1 << n] : [A.KOF1, 1 << (n - 16)]); }
        return;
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
  const instCache = new Map();
  // Crystal's chord arpeggio: every 2.5 to 5 s, one of the chord's own sounding notes (above 100 Hz), raised
  // an octave or two into the 300-900 Hz range, plays as a soft glass pluck from where that voice sits,
  // walking up and down through the chord's notes. The chord itself holds as before; this makes it melodic,
  // in the same plucked voice as Crystal's friendlies. Friendlies off: no arpeggio.
  const arp = { wait: 3000, i: 0, dir: 1 };
  function bedArpTick(dt) {
    if ((arp.wait -= dt) > 0) return;
    arp.wait = 2500 + Math.random() * 2500;
    if (!mix.friendlies) return;
    const notes = slots.filter(sl => sl.key && sl.level > 0.05 && sl.hz >= 100).sort((a, b) => a.hz - b.hz);
    if (notes.length < 2) return;
    if (arp.i >= notes.length) arp.i = notes.length - 1;
    const sl = notes[arp.i];
    arp.i += arp.dir; if (arp.i >= notes.length - 1 || arp.i <= 0) arp.dir = -arp.dir; arp.i = Math.max(0, Math.min(notes.length - 1, arp.i));
    let hz = sl.hz; while (hz < 300) hz *= 2; while (hz > 900) hz /= 2;
    const sc = scape();
    play({ core: AMB, inst: 'glass', hz, x: 0.5 + sl.pan / 2, lenMs: 400, vol: 670 * mix.ambience * 0.32, reverb: true, tilt: true, steady: true,
           adsr1: (sc.attack << 10) | 0xFF, adsr2: (1 << 15) | (1 << 14) | (14 << 8) | (2 << 6) | (1 << 5) | sc.release });
  }
  // After an engine restart (switching to or from Crystal) the network's memory is still here, so the chord
  // comes straight back: its voices are placed at once and rise quickly (0.6 s) for the first 4 s, instead of
  // rebuilding from silence over several seconds.
  let bedQuickUntil = 0;
  function startBed() {
    const pad = bank[AMB].pad, list = [];
    slots.forEach((sl, n) => {
      Object.assign(sl, { key: null, level: 0, target: 0, inst: 'pad', hz: 220, written: 0, keyed: true, var: '', partner: false, pb: 0, wkey: '' });
      list.push([V(n, 0), 0], [V(n, 2), 0], [V(n, 4), Math.round(220 / pad.hz * 0x1000)], ...SSA(n, pad.addr),
                [V(n, 8), 0x00FF], [V(n, 0xA), 0x1FC0 | (1 << 5) | 16]);
      env[n] = 0x7FFF; busyUntil[n] = Infinity; offAt[n] = Infinity;
    });
    eon[AMB] |= (1 << BED_VOICES) - 1;
    for (let n = 0; n < BED_VOICES; n++) { voicePan[n] = PANS[n] * (scape().bedWidth || 1); voiceRole[n] = 1; }
    pairsLive = labOn('pairs');
    regs(AMB, list.concat([...sendList(AMB), [A.KON0, (1 << BED_VOICES) - 1]]));
    bedStartedAt = chordSince = performance.now(); chord = 'home'; chordHold = 300000;
    if (energy.size) { bedQuickUntil = performance.now() + 4000; sinceChord = 1000; } // a restart: re-place the chord on the first tick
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
    // The beam's three notes sit in the same register as the scape's other shots: stepHz works from the unshifted
    // scale, so it takes the scape's enemy shift too (Deep space plays enemies an octave down; without it the
    // beam alone rang an octave above every other shot there, Michael: "a tiny bit too playful / bright").
    else if (o.kind === 'beam') [0, 2, 4].forEach((st, i) => fire(i * 9, stepHz(v, st) * Math.pow(2, scape().blockedShift / 12), xFrac + (i - 1) * 0.01, 0.7));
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
  const chrome = { font: "13px 'IBM Plex Mono', ui-monospace, monospace", color: '#d7e1f8', background: 'rgba(12,18,32,0.88)',
                   border: '1px solid rgba(89,223,139,0.6)', borderRadius: '6px' };
  const btn = document.createElement('button');
  btn.textContent = '♪ Sound: off';
  css(btn, { ...chrome, position: 'fixed', left: '12px', bottom: 'calc(var(--hud-h, 0px) + 10px)', zIndex: 9999, padding: '6px 12px', cursor: 'pointer' });
  const gear = document.createElement('button');
  gear.textContent = 'Sound lab';
  css(gear, { ...chrome, position: 'fixed', left: '140px', bottom: 'calc(var(--hud-h, 0px) + 10px)', zIndex: 9999, padding: '6px 10px', cursor: 'pointer' });
  const panel = document.createElement('div');
  css(panel, { ...chrome, position: 'fixed', left: '12px', bottom: 'calc(var(--hud-h, 0px) + 50px)', zIndex: 9999, padding: '12px 16px', width: 'min(1180px, calc(100vw - 24px))',
               boxSizing: 'border-box', maxHeight: 'calc(100vh - var(--hud-h, 0px) - 70px)', overflowY: 'auto', display: 'none' });
  // Dev traffic layers: the switch's value, its label, and the short tag the readouts use.
  const TRAFFIC = [['0', 'Real only', ''], ['1', 'Busier (about 2x)', 'busier'], ['2', 'Way busier (about 5x)', 'way busier']];
  const trafficTag = () => (TRAFFIC[window.PhTraffic ? window.PhTraffic.level : 0] || TRAFFIC[0])[2];
  for (const el of [btn, gear, panel]) for (const ev of ['click', 'mousedown', 'pointerdown', 'touchstart', 'mousemove']) el.addEventListener(ev, e => e.stopPropagation());

  // The Sound lab: what plays, the scape, extra traffic, and a live look at the whole signal path.
  // Levels and rooms belong to the scape; there are no level sliders.
  let infoBox = null, soundBox = null, hwBadge = null, scapeSel = null;
  // Saves the recorder's last 15 s as a 32-bit float WAV (the exact samples), with notes in its INFO comment:
  // scape, engine, rates, dropouts, latency, and how many seconds before the end each recent switch happened.
  function saveRecording(label) {
    if (!recNode) { label.textContent = 'Sound is off'; return; }
    label.textContent = 'Saving...';
    recNode.port.onmessage = e => {
      const { L, R, rate } = e.data, now = performance.now(), n = L.length;
      const notes = JSON.stringify({ scape: mix.scape, hardware: scape().hw, engine: engineNow === 'n64' ? 'N64 model' : 'PlayStation SPU model', rate, chip: audioPath.chip, seconds: +(n / rate).toFixed(2),
        savedAt: new Date().toISOString(), latencyMs: audioPath.latencyMs, dropouts: ctx && ctx.playoutStats ? ctx.playoutStats.fallbackFramesEvents : null, version: ASSET_V,
        switches: switchLog.filter(s => now - s.at < n / rate * 1000 + 5000).map(s => ({ from: s.from, to: s.to, secondsBeforeEnd: +((now - s.at) / 1000).toFixed(2) })) });
      const txt = new TextEncoder().encode(notes + '\0'), pad = txt.length & 1;
      const info = 4 + 8 + txt.length + pad, data = n * 2 * 4, size = 4 + (8 + 18) + (8 + info) + (8 + data);
      const buf = new ArrayBuffer(8 + size), v = new DataView(buf); let o = 0;
      const s4 = s => { for (let i = 0; i < 4; i++) v.setUint8(o++, s.charCodeAt(i)); }, u32 = x => { v.setUint32(o, x, true); o += 4; }, u16 = x => { v.setUint16(o, x, true); o += 2; };
      s4('RIFF'); u32(size); s4('WAVE');
      s4('fmt '); u32(18); u16(3); u16(2); u32(rate); u32(rate * 8); u16(8); u16(32); u16(0);
      s4('LIST'); u32(info); s4('INFO'); s4('ICMT'); u32(txt.length); new Uint8Array(buf, o, txt.length).set(txt); o += txt.length + pad;
      s4('data'); u32(data);
      for (let k = 0; k < n; k++) { v.setFloat32(o, L[k], true); v.setFloat32(o + 4, R[k], true); o += 8; }
      const d = new Date(), z = x => String(x).padStart(2, '0');
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([buf], { type: 'audio/wav' }));
      a.download = `ph-sound-${mix.scape}-${d.getFullYear()}${z(d.getMonth() + 1)}${z(d.getDate())}-${z(d.getHours())}${z(d.getMinutes())}${z(d.getSeconds())}.wav`;
      document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 5000);
      label.textContent = 'Saved'; setTimeout(() => { label.textContent = 'Save 15 s'; }, 2000);
    };
    recNode.port.postMessage('dump');
  }
  function buildPanel() {
    panel.innerHTML = '';
    // Top bar: what plays, the scape, the traffic, and the hardware in use (a lit badge).
    const bar = mk('div', { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 18px', paddingBottom: '7px', borderBottom: `1px solid ${RULE}` });
    // What plays: everything, the enemies (blocked ships, shots, explosions, drones), the friendlies
    // (allowed ships and the chord). A muted side's chip goes to sleep, so it costs nothing.
    const tog = (label, get, set) => {
      const l = mk('label', { display: 'inline-flex', alignItems: 'center', gap: '6px', cursor: 'pointer', color: TXT });
      const c = document.createElement('input'); c.type = 'checkbox'; c.checked = get();
      c.addEventListener('change', () => set(c.checked)); l.append(c, document.createTextNode(label)); bar.append(l); return c;
    };
    // Sound starts asynchronously, so this box follows the real state (see updateInfo).
    soundBox = tog('Sound', () => on, v => { if (v !== on) btn.click(); });
    tog('Enemies', () => mix.enemies, v => { mix.enemies = v; saveMix(); applyMix('mode'); });
    tog('Friendlies', () => mix.friendlies, v => { mix.friendlies = v; saveMix(); applyMix('mode'); });
    const sel = (opts, cur, onChange) => {
      const x = document.createElement('select'); css(x, { ...chrome, padding: '3px 4px' });
      for (const [v, label] of opts) x.add(new Option(label, v, false, v === cur));
      x.addEventListener('change', () => onChange(x.value)); return x;
    };
    const field = (label, input) => { const l = mk('label', { display: 'inline-flex', alignItems: 'center', gap: '8px', color: KEY }); l.append(document.createTextNode(label), input); bar.append(l); };
    const HW = { ps1: 'PS1', ps2: 'PS2', n64: 'N64' };
    field('Scape', scapeSel = sel(Object.entries(SCAPES).map(([k, sc]) => [k, `${sc.name} (${HW[sc.hw]})`]), mix.scape, v => { setScape(v); buildPanel(); }));
    // Dev: extra layers of this network's own traffic on top of the real thing (see game.js).
    field('Traffic', sel(TRAFFIC.map(([v, label]) => [v, label]), String(window.PhTraffic ? window.PhTraffic.level : 0),
      v => { if (window.PhTraffic) window.PhTraffic.level = +v; }));
    hwBadge = mk('div', { marginLeft: 'auto', font: "600 12px Orbitron, ui-monospace, sans-serif", letterSpacing: '0.08em', color: 'rgba(120,255,170,0.95)',
                          border: '1px solid rgba(50,215,120,0.55)', borderRadius: '4px', padding: '5px 12px', background: 'rgba(50,215,120,0.08)',
                          boxShadow: '0 0 12px rgba(50,215,120,0.22), inset 0 0 10px rgba(50,215,120,0.08)', textShadow: '0 0 6px rgba(50,215,120,0.6)', whiteSpace: 'nowrap' });
    bar.append(hwBadge);
    infoBox = mk('div', { color: '#9fb0c8', fontSize: '14px', lineHeight: '1.4' }); view = null;
    panel.append(bar);
    // Deep space's A/B lab: live switches, each one's first choice being Deep space exactly as it was.
    if (SCAPES[mix.scape].hw === 'ps2') {
      const strip = mk('div', { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '6px 12px', padding: '3px 0', borderBottom: `1px solid ${RULE}` });
      strip.append(mk('span', { font: "600 11px 'IBM Plex Mono', ui-monospace, monospace", letterSpacing: '0.14em', color: 'rgba(240,180,76,0.95)' }, 'A/B'));
      const seg = (label, opts, cur, pick, tip) => {
        const g = mk('span', { display: 'inline-flex', alignItems: 'center', gap: '6px', color: KEY, fontSize: '11px' }); g.title = tip;
        const box = mk('span', { display: 'inline-flex', border: '1px solid rgba(240,180,76,0.35)', borderRadius: '4px', overflow: 'hidden' });
        const btns = opts.map(([v, txt]) => { const b = mk('button', { font: "11px 'IBM Plex Mono', ui-monospace, monospace", border: 'none', padding: '1px 6px', cursor: 'pointer' }, txt); box.append(b); return [v, b]; });
        const paint = v => btns.forEach(([bv, b]) => { const sel = bv === v; b.style.background = sel ? 'rgba(240,180,76,0.24)' : 'rgba(8,11,16,0.92)'; b.style.color = sel ? 'rgba(255,214,140,1)' : TXT; });
        btns.forEach(([v, b]) => b.addEventListener('click', () => { pick(v); paint(v); }));
        paint(cur); g.append(document.createTextNode(label), box); strip.append(g);
      };
      seg('Sends', [[false, 'Normal'], ['cross', 'Cross'], ['same', 'Same']], lab.xfeed || false, v => labSet('xfeed', v),
        'Which side of the room each voice feeds (the SPU2 gates a voice\'s reverb send per side). Cross: a voice left of centre feeds only the right side, and the other way round. Same side: only its own side. The room level is matched to Normal. Switching dips the reverb for half a second.');
      { // The room: a dropdown (Sony's rooms, Sony's echo settings, real games).
        const g = mk('span', { display: 'inline-flex', alignItems: 'center', gap: '6px', color: KEY, fontSize: '11px' });
        g.title = 'The ambience room. Sony\'s presets by the names in Sony\'s sound library (Space is Deep space\'s own). Sony\'s echo: the ECHO mode with libspu\'s delay and feedback settings, computed with Sony\'s own arithmetic (it needs 96 KB of reverb memory, room only the PS2 has next to our samples; the echo repeats about every 0.17 s at delay 32 to 0.68 s at delay 127). Real games: the Sony room and reverb depth a game set (PSX Doom and Final Doom per map, Crash Team Racing, Metal Gear Solid, Tomb Raider Chronicles), from their decompilations; these use the game\'s own depth. Switching fades the room out and back in over about 2 s.';
        const x = document.createElement('select'); css(x, { ...chrome, font: "11px 'IBM Plex Mono', ui-monospace, monospace", padding: '1px 2px', color: 'rgba(255,214,140,1)', borderColor: 'rgba(240,180,76,0.35)', width: '128px' });
        const grp = label => { const o = document.createElement('optgroup'); o.label = label; x.append(o); return o; };
        const G = { sony: grp('Sony presets'), echo: grp('Sony echo (libspu delay and feedback)'), game: grp('Real games (Sony room + the game\'s depth)') };
        for (const [v, t, kind] of LAB_ROOMS) G[kind].append(new Option(t, v, false, v === (lab.room || '')));
        x.addEventListener('change', () => labSet('room', x.value));
        g.append(document.createTextNode('Room'), x); strip.append(g);
      }
      seg('Depth', LAB_DEPTHS.map(([v, t]) => [v, t]), lab.depth || '', v => labSet('depth', v),
        'How much of the room is heard: the reverb\'s output level, the setting games chose per scene (x0.5, x1, x1.6). Glides over about 0.2 s.');
      seg('Variants', [[false, 'Off'], [true, 'On']], !!lab.variants, v => labSet('variants', v),
        'Each domain gets its own version of the 8 s pad, breathing at its own rates. New notes and chord voices pick it up, so it phases in over about half a minute.');
      seg('Pairs', [[false, 'Off'], [true, 'On']], !!lab.pairs, v => labSet('pairs', v),
        'The four main chord voices each get a partner voice on another variant, the two spread apart around the voice\'s place. Opens and closes over about a second.');
      seg('Haas', [[false, 'Off'], [true, 'On']], !!lab.haas, v => labSet('haas', v),
        'Each friendly note as a left and a right voice, the side away from the ship up to 0.6 ms later, timed to the chip sample. New notes only.');
      panel.append(strip);
    }
    panel.append(infoBox);
    updateInfo();
  }
  // The live readout: what the sound is doing now, the output on a pair of VU meters, the two chips
  // side by side, and the signal path from sample to speaker. The layout is built once (again only
  // when the hardware changes) and its values are updated in place, so the panel never jumps in size.
  // Values go in as text, never HTML, since device names come from the network.
  const mk = (tag, st, text) => { const e = document.createElement(tag); if (st) css(e, st); if (text != null) e.textContent = text; return e; };
  const mmss = ms => { const s = Math.max(0, Math.round(ms / 1000)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
  const devName = d => String(d || '').replace(/^owner:/, '');
  const clamp01 = x => Math.max(0, Math.min(1, x || 0));
  const TXT = 'rgba(215,225,248,0.95)', KEY = 'rgba(175,200,238,0.75)', HEAD = 'rgba(50,215,120,0.9)', RULE = 'rgba(140,160,175,0.22)';
  const LED_OFF = 'rgba(140,160,175,0.14)', LED_G = 'rgba(50,215,120,0.95)', LED_A = '#f0b44c', LED_R = 'rgba(255,70,60,0.95)';
  const ledColor = pos => pos < 0.67 ? LED_G : pos < 0.9 ? LED_A : LED_R;

  // LED ladders (voices: one segment per voice; sound RAM). Voice ladders are redrawn ~20 times a second.
  const MAP_COLORS = [['rgba(150,160,175,0.7)', 'hardware'], ['rgba(50,215,120,0.85)', 'samples'], ['rgba(90,170,255,0.85)', 'reverb'], ['rgba(255,255,255,0.06)', 'free']];
  // The Sound RAM maps: each segment's width is its share of the memory (at least 2 px so the small ones show).
  function fillMaps() {
    const [HW, SMP, REV, FREE] = MAP_COLORS.map(c => c[0]), kb = b => Math.round(b / 1024).toLocaleString('en-US');
    const revSize = c => window.PH_SPU_TABLES.REVERB_PRESETS[c === AMB ? mix.ambienceRoom : mix.actionRoom].size;
    const draw = (m, total, segs, text, tip) => {
      const key = segs.map(s => s[1]).join(',') + text;
      if (m.key === key) return; m.key = key;
      m.bar.textContent = '';
      for (const [col, bytes] of segs) if (bytes > 0) m.bar.append(mk('span', { flex: `${bytes} 0 0`, minWidth: '2px', background: col }));
      m.t.textContent = text; m.box.title = tip;
    };
    if (engineNow === 'ps2') {
      const end0 = 0x1E0000, end1 = 0x200000, r0 = revSize(AMB), r1 = revSize(ACT), smp = ramUsed[AMB] - PS2_SAMPLES;
      const free = (end0 - r0 - ramUsed[AMB]) + (end1 - r1 - end0);
      draw(view.map[0], 0x200000, [[HW, PS2_SAMPLES], [SMP, smp], [FREE, end0 - r0 - ramUsed[AMB]], [REV, r0], [FREE, end1 - r1 - end0], [REV, r1]],
        `${kb(smp)} of ${kb(PS2_SAMPLE_END - PS2_SAMPLES)} KB samples, shared`,
        `0-4FFFh: the hardware's (capture and input buffers, 20 KB)\n5000h: samples, ${kb(smp)} KB (both cores play the same copy)\nfree: ${kb(free)} KB\ncore 0 reverb: ${kb(r0)} KB ending at 1DFFFFh\ncore 1 reverb: ${kb(r1)} KB ending at 1FFFFFh`);
    } else for (let c = 0; c < 2; c++) {
      const r = revSize(c), smp = ramUsed[c] - 0x1010;
      draw(view.map[c], 0x80000, [[HW, 0x1010], [SMP, smp], [FREE, 0x80000 - r - ramUsed[c]], [REV, r]],
        `${kb(smp)} of ${kb(0x80000 - 0xF6C0 - 0x1010)} KB`,
        `512 KB: 0-100Fh the hardware's (4 KB), samples ${kb(smp)} KB, reverb ${kb(r)} KB at the top`);
    }
  }
  // The voice map: one light per voice of the core, in the voice's own place, colored by what it plays and
  // brighter the louder its envelope. A chord voice (or its partner) counts only while it's audible (it
  // stays keyed on at zero volume between notes), everything else while its envelope is up.
  const ROLE_COLORS = [['rgba(50,215,120,0.95)', 'chord'], ['rgba(90,150,255,0.95)', 'bass'], ['rgba(110,230,230,0.95)', 'note'],
                       ['rgba(190,140,255,0.95)', 'pair'], ['rgba(255,80,70,0.95)', 'enemy'], ['#f0b44c', 'shot']];
  function voiceLevel(core, k) {
    if (core === AMB && k < BED_VOICES) return slots[k].key ? slots[k].level : 0;
    if (core === AMB && voiceRole[k] === 4) { const o = slots.find((sl, j) => PAIRED.includes(j) && sl.partner && partnerOf(j) === k); return o ? o.level * Math.sqrt((o.pb || 0) / 2) : 0; }
    return env[core * 24 + k] > 0x40 ? env[core * 24 + k] / 0x7FFF : 0;
  }
  function lightVoices(lad) {
    let count = 0;
    lad.cells.forEach((cell, k) => {
      const lv = voiceLevel(lad.core, k), on = lv > 0.002;
      if (on) count++;
      const col = on ? (ROLE_COLORS[(voiceRole[lad.core * 24 + k] || 1) - 1] || ROLE_COLORS[0])[0] : LED_OFF;
      const op = on ? (0.35 + 0.65 * Math.min(1, Math.sqrt(lv))).toFixed(2) : '1';
      if (cell._c !== col) { cell._c = col; cell.style.background = col; }
      if (cell._o !== op) { cell._o = op; cell.style.opacity = op; }
    });
    return count;
  }
  function ladder(segs, w) {
    const bar = mk('span', { display: 'inline-flex', gap: '1px', verticalAlign: 'middle', padding: '2px', background: 'rgba(8,11,16,0.92)',
                             borderRadius: '2px', border: `1px solid ${RULE}`, flex: 'none' });
    const cells = [];
    for (let i = 0; i < segs; i++) { const c = mk('span', { width: (w || 3) + 'px', height: '10px', borderRadius: '1px', background: LED_OFF }); cells.push(c); bar.append(c); }
    return { bar, cells, lit: -1 };
  }
  function lightLadder(el, lit) {
    if (lit === el.lit) return;
    el.lit = lit;
    const n = el.cells.length;
    el.cells.forEach((c, i) => {
      const on = i < lit, col = ledColor((i + 0.5) / n);
      c.style.background = on ? col : LED_OFF;
      c.style.boxShadow = on ? `0 0 3px ${col}` : 'none';
    });
  }

  // Level meters, left and right, on one canvas, drawn like the game's HUD, scaled in dBFS (0 is full
  // scale, the most a digital signal can be; nothing reads above it short of real clipping, which the
  // limiter at -1 dBFS prevents):
  //   - the needle: true RMS over the last 300 ms (fifteen 20 ms blocks, equally weighted), on a scale
  //     linear in dB from -48 to 0,
  //   - the marker: the true sample peak, held 1.5 s, then it drops with gravity,
  //   - the red zone and the PEAK lamp from -6 dBFS (a sample past -6 lights the lamp for half a second),
  //   - a phosphor afterglow behind the needle,
  //   - a stereo correlation bar underneath, over the same 300 ms (+1 mono, 0 wide, below 0 out of phase).
  // Everything here is the signal as it leaves the page (see outGain). Click to reset the holds.
  const DB_MIN = -48, PEAK_LAMP = Math.pow(10, -6 / 20), RED_DB = -6;
  const DB_MARKS = [[-48, '-48'], [-42, ''], [-36, '-36'], [-30, ''], [-24, '-24'], [-18, '-18'], [-12, '-12'], [-9, ''], [-6, '-6'], [-3, ''], [0, '0']];
  const vuCanvas = mk('canvas', { display: 'block', width: '100%', height: '0', margin: '4px 0 6px', cursor: 'pointer' });
  vuCanvas.title = 'Click to reset the peak holds';
  const needle = { pos: [0, 0], vel: [0, 0], t: 0, trail: [[], []], hold: [-120, -120], holdAt: [0, 0], holdV: [0, 0], corr: 1, pkMax: [0, 0] };
  vuCanvas.addEventListener('click', () => { needle.hold = [-120, -120]; needle.holdV = [0, 0]; needle.pkMax = [0, 0]; });
  // What leaves the page: the worklet's output, the stage trim, then the master gain (which carries the
  // PS2 chain trim). The limiter sits between the two gains, so its headroom is measured before master.
  const masterGain = () => (master ? master.gain.value : 1);
  // The browser's compressor (our limiter) adds automatic makeup gain even when it isn't compressing: per
  // the Web Audio spec's algorithm (Blink's, which Firefox and WebKit share), 1 / (its gain at 0 dBFS)^0.6.
  // With a hard knee, -1 dBFS and 20:1 that is +0.57 dB.
  const makeupGain = () => { if (!limiter) return 1; const th = limiter.threshold.value, full = th + (0 - th) / limiter.ratio.value; return Math.pow(10, -full * 0.6 / 20); };
  const outGain = () => CHIP_TRIM * makeupGain() * masterGain();
  const toDb = a => a > 0 ? 20 * Math.log10(a) : -120;
  const dbFrac = d => Math.max(0, Math.min(1, (d - DB_MIN) / -DB_MIN));
  function vuStep(now) {
    const dt0 = Math.min(0.05, needle.t ? (now - needle.t) / 1000 : 0); needle.t = now;
    const og = outGain();
    for (let c = 0; c < 2; c++) {
      const w = live.win[c]; let s = 0; for (const v of w) s += v;
      needle.pos[c] = w.length ? Math.sqrt(s / w.length) * og : 0;
    }
    const mg = og / CHIP_TRIM;
    for (let c = 0; c < 2; c++) {
      const pk = toDb(live.spk[c] * mg);
      if (pk >= needle.hold[c]) { needle.hold[c] = pk; needle.holdAt[c] = now; needle.holdV[c] = 0; }
      else if (now - needle.holdAt[c] > 1500) { needle.holdV[c] += 40 * dt0; needle.hold[c] = Math.max(pk, needle.hold[c] - needle.holdV[c] * dt0); }
      needle.pkMax[c] = Math.max(needle.pkMax[c], live.spk[c]);
      const tr = needle.trail[c]; tr.push(dbFrac(toDb(needle.pos[c]))); if (tr.length > 14) tr.shift();
    }
    // Correlation over the same 300 ms: sum(L*R) / sqrt(sum(L^2) * sum(R^2)); silence reads as +1.
    { let sl = 0, sr = 0, x = 0; for (let i = 0; i < live.win[0].length; i++) { sl += live.win[0][i]; sr += live.win[1][i]; x += live.winX[i]; }
      const den = Math.sqrt(sl * sr); needle.corr = den > 1e-12 ? Math.max(-1, Math.min(1, x / den)) : 1; }
  }
  const CORR_H = 24, VU_TOP = 14; // the strip along the top of each meter for its readouts
  function vuDraw(now) {
    const cv = vuCanvas, W = cv.clientWidth;
    if (!W) return;
    const gap = 10, fw = (W - gap) / 2, fh = Math.round(Math.min(108, fw * 0.54)) + VU_TOP, H = fh + CORR_H, dpr = window.devicePixelRatio || 1;
    if (cv.style.height !== H + 'px') cv.style.height = H + 'px';
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    const g = cv.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);
    for (let c = 0; c < 2; c++) vuFace(g, c * (fw + gap), 0, fw, fh, c, now);
    corrBar(g, 0, fh + 6, W, CORR_H - 8);
  }
  const roundRect = (g, rx, ry, rw, rh, r) => { g.beginPath(); g.moveTo(rx + r, ry); g.arcTo(rx + rw, ry, rx + rw, ry + rh, r); g.arcTo(rx + rw, ry + rh, rx, ry + rh, r); g.arcTo(rx, ry + rh, rx, ry, r); g.arcTo(rx, ry, rx + rw, ry, r); g.closePath(); };
  const MONO = "'IBM Plex Mono', ui-monospace, monospace";
  function vuFace(g, x, y, w, h, c, now) {
    roundRect(g, x + 0.5, y + 0.5, w - 1, h - 1, 4);
    g.fillStyle = 'rgba(8,11,16,0.92)'; g.fill();
    g.strokeStyle = 'rgba(140,160,175,0.32)'; g.lineWidth = 1; g.stroke();
    g.save(); roundRect(g, x, y, w, h, 4); g.clip();
    const hs = h - VU_TOP, A = 0.8, R = Math.min(hs * 1.0, (w / 2 - 16) / Math.sin(A) - 18), cx = x + w / 2, py = y + VU_TOP + hs * 0.3 + R;  // pivot below, +-46 degrees
    const ang = f => -A + 2 * A * f, at = (f, r) => [cx + r * Math.sin(ang(f)), py - r * Math.cos(ang(f))];
    const arc = (r, f1, f2) => { g.beginPath(); g.arc(cx, py, r, -Math.PI / 2 + ang(f1), -Math.PI / 2 + ang(f2)); };
    const fRed = dbFrac(RED_DB), nDb = toDb(needle.pos[c]), fn = dbFrac(nDb);
    // Scale: a dim track, the red zone from -6 dBFS, and a lit trace up to the needle (green, red past -6).
    g.lineCap = 'round';
    g.lineWidth = 3; g.strokeStyle = 'rgba(140,160,175,0.18)'; arc(R, 0, 1); g.stroke();
    g.strokeStyle = 'rgba(255,70,60,0.45)'; arc(R, fRed, 1); g.stroke();
    if (fn > 0.005) {
      g.shadowBlur = 6;
      g.shadowColor = g.strokeStyle = 'rgba(50,215,120,0.9)'; arc(R, 0, Math.min(fn, fRed)); g.stroke();
      if (fn > fRed) { g.shadowColor = g.strokeStyle = 'rgba(255,70,60,0.95)'; arc(R, fRed, fn); g.stroke(); }
      g.shadowBlur = 0;
    }
    g.lineCap = 'butt';
    const small = Math.max(10, Math.round(hs * 0.1));
    g.font = `${small}px ${MONO}`; g.textAlign = 'center'; g.textBaseline = 'middle';
    for (const [d, lab] of DB_MARKS) {
      const f = dbFrac(d), major = lab !== '', red = d >= RED_DB;
      const [x1, y1] = at(f, R + 4), [x2, y2] = at(f, R + (major ? 9 : 7));
      g.strokeStyle = red ? 'rgba(255,70,60,0.9)' : 'rgba(175,200,238,0.65)'; g.lineWidth = 1;
      g.beginPath(); g.moveTo(x1, y1); g.lineTo(x2, y2); g.stroke();
      if (major) { const [tx, ty] = at(f, R + 18); g.fillStyle = red ? 'rgba(255,70,60,0.95)' : 'rgba(195,208,240,0.85)'; g.fillText(lab, tx, ty); }
    }
    // Sample-peak marker: a glowing wedge on the arc, red in the red zone.
    if (needle.hold[c] > DB_MIN) {
      const hf = dbFrac(needle.hold[c]), red = needle.hold[c] >= RED_DB, col = red ? 'rgba(255,70,60,1)' : 'rgba(120,255,170,1)';
      const [ax, ay] = at(hf, R - 3), [bx1, by1] = at(hf - 0.018, R - 11), [bx2, by2] = at(hf + 0.018, R - 11);
      g.fillStyle = col; g.shadowColor = col; g.shadowBlur = 8;
      g.beginPath(); g.moveTo(ax, ay); g.lineTo(bx1, by1); g.lineTo(bx2, by2); g.closePath(); g.fill(); g.shadowBlur = 0;
    }
    // Labels: side + unit, RMS and held peak readouts, and the PEAK lamp.
    g.font = `600 ${Math.max(9, Math.round(h * 0.11))}px Orbitron, ui-monospace, sans-serif`; g.textAlign = 'left';
    g.fillStyle = 'rgba(215,225,248,0.85)'; g.fillText(c ? 'R' : 'L', x + 8, y + h - 12);
    g.fillStyle = 'rgba(175,200,238,0.5)'; g.fillText('dBFS', x + 8 + Math.round(h * 0.15), y + h - 12);
    const fmt = d => d <= -99 ? '-inf' : d.toFixed(1);
    g.font = `${Math.max(10, Math.round(h * 0.1))}px ${MONO}`;
    g.textAlign = 'left'; g.fillStyle = 'rgba(215,225,248,0.85)';
    g.fillText(`rms ${fmt(nDb)}`, x + 8, y + 11);
    g.textAlign = 'right'; g.fillStyle = needle.hold[c] > -1 ? 'rgba(255,70,60,1)' : needle.hold[c] >= RED_DB ? 'rgba(240,180,76,0.95)' : 'rgba(120,255,170,0.9)';
    g.fillText(`pk ${fmt(needle.hold[c])}`, x + w - 8, y + 11);
    const lit = now - live.led[c] < 500, lx = x + w - 10, ly = y + h - 12;
    g.fillStyle = lit ? 'rgba(255,70,60,0.95)' : 'rgba(140,160,175,0.6)'; g.fillText('PEAK', lx - 8, ly);
    g.beginPath(); g.arc(lx, ly, 3.2, 0, Math.PI * 2);
    g.fillStyle = lit ? 'rgba(255,70,60,1)' : 'rgba(140,160,175,0.25)'; g.shadowColor = 'rgba(255,70,60,1)'; g.shadowBlur = lit ? 8 : 0; g.fill(); g.shadowBlur = 0;
    // Phosphor afterglow, then the needle with its glow.
    const tr = needle.trail[c];
    for (let i = 0; i < tr.length - 1; i++) {
      const [tx, ty] = at(tr[i], R + 2), [ux, uy] = at(tr[i], R * 0.55);
      g.strokeStyle = `rgba(120,255,170,${(0.22 * (i + 1) / tr.length).toFixed(3)})`; g.lineWidth = 2;
      g.beginPath(); g.moveTo(ux, uy); g.lineTo(tx, ty); g.stroke();
    }
    const [nx, ny] = at(fn, R + 6), [bx, by] = at(fn, R * 0.42);
    g.strokeStyle = 'rgba(215,225,248,0.95)'; g.lineWidth = 1.5; g.shadowColor = 'rgba(215,225,248,0.7)'; g.shadowBlur = 4;
    g.beginPath(); g.moveTo(bx, by); g.lineTo(nx, ny); g.stroke(); g.shadowBlur = 0;
    g.restore();
  }
  function corrBar(g, x, y, w, h) {
    const lx = x + 52, rx = x + w - 52, bw = rx - lx, mid = lx + bw / 2;
    g.font = `${Math.max(11, Math.round(h * 0.8))}px ${MONO}`; g.textBaseline = 'middle'; g.textAlign = 'left';
    g.fillStyle = 'rgba(175,200,238,0.75)'; g.fillText('phase', x, y + h / 2);
    roundRect(g, lx, y + 2, bw, h - 4, 3); g.fillStyle = 'rgba(8,11,16,0.92)'; g.fill(); g.strokeStyle = 'rgba(140,160,175,0.32)'; g.stroke();
    // Below zero (out of phase) is the red half.
    g.fillStyle = 'rgba(255,70,60,0.12)'; g.fillRect(lx + 1, y + 3, bw / 2 - 1, h - 6);
    g.strokeStyle = 'rgba(175,200,238,0.35)'; g.beginPath(); g.moveTo(mid, y + 2); g.lineTo(mid, y + h - 2); g.stroke();
    const v = needle.corr, px = mid + v * bw / 2, col = v < 0 ? 'rgba(255,70,60,1)' : 'rgba(120,255,170,1)';
    g.fillStyle = col.replace(',1)', ',0.35)'); g.fillRect(Math.min(mid, px), y + 4, Math.abs(px - mid), h - 8);
    g.fillStyle = col; g.shadowColor = col; g.shadowBlur = 8; g.fillRect(px - 1.5, y + 2, 3, h - 4); g.shadowBlur = 0;
    g.textAlign = 'right'; g.fillStyle = 'rgba(215,225,248,0.85)'; g.fillText((v >= 0 ? '+' : '') + v.toFixed(2), x + w, y + h / 2);
    g.font = `${Math.max(8, Math.round(h * 0.6))}px ${MONO}`; g.fillStyle = 'rgba(175,200,238,0.45)';
    g.textAlign = 'left'; g.fillText('-1', lx + 4, y + h / 2); g.textAlign = 'right'; g.fillText('+1', rx - 4, y + h / 2);
  }

  // Spectrum: the final mix after the limiter, from an AnalyserNode (read only while the lab is open),
  // in 48 bands from 30 Hz to 16 kHz as LED columns with peak caps that hold, then fall with gravity.
  // A marker shows where the chord's bass note sits, so you can watch it move when the chord changes.
  const SPEC_BANDS = 48, SPEC_LO = 30, SPEC_HI = 16000, SPEC_FLOOR = -100, SPEC_TOP = -30;
  const specCanvas = mk('canvas', { display: 'block', width: '100%', height: '0', margin: '2px 0 8px' });
  const spec = { bins: null, lvl: new Float32Array(SPEC_BANDS), cap: new Float32Array(SPEC_BANDS), capAt: new Float64Array(SPEC_BANDS), capV: new Float32Array(SPEC_BANDS), t: 0 };
  const CHORD_ROOT = { home: 'A', F: 'F', D: 'D', E: 'E' };
  function specDraw(now) {
    const cv = specCanvas, W = cv.clientWidth;
    if (!W || !analyser) return;
    const H = Math.round(Math.min(104, Math.max(76, W * 0.2))), dpr = window.devicePixelRatio || 1;
    if (cv.style.height !== H + 'px') cv.style.height = H + 'px';
    if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
    if (!spec.bins || spec.bins.length !== analyser.frequencyBinCount) spec.bins = new Float32Array(analyser.frequencyBinCount);
    analyser.getFloatFrequencyData(spec.bins);
    const dt = Math.min(0.05, spec.t ? (now - spec.t) / 1000 : 0); spec.t = now;
    const nyq = ctx.sampleRate / 2, nb = spec.bins.length, binOf = f => Math.min(nb - 1, Math.max(0, Math.round(f / nyq * nb)));
    const fAt = i => SPEC_LO * Math.pow(SPEC_HI / SPEC_LO, i / SPEC_BANDS);
    for (let i = 0; i < SPEC_BANDS; i++) {
      const b0 = binOf(fAt(i)), b1 = Math.max(b0, binOf(fAt(i + 1)) - 1);
      let m = -200; for (let b = b0; b <= b1; b++) if (spec.bins[b] > m) m = spec.bins[b];
      const v = clamp01((m - SPEC_FLOOR) / (SPEC_TOP - SPEC_FLOOR));
      spec.lvl[i] = v > spec.lvl[i] ? v : Math.max(v, spec.lvl[i] - 1.6 * dt);
      if (spec.lvl[i] >= spec.cap[i]) { spec.cap[i] = spec.lvl[i]; spec.capAt[i] = now; spec.capV[i] = 0; }
      else if (now - spec.capAt[i] > 600) { spec.capV[i] += 1.4 * dt; spec.cap[i] = Math.max(spec.lvl[i], spec.cap[i] - spec.capV[i] * dt); }
    }
    const g = cv.getContext('2d');
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);
    roundRect(g, 0.5, 0.5, W - 1, H - 1, 4); g.fillStyle = 'rgba(8,11,16,0.92)'; g.fill(); g.strokeStyle = 'rgba(140,160,175,0.32)'; g.stroke();
    const px = 8, top = 8, bottom = H - 16, ph = bottom - top, cw = (W - 2 * px) / SPEC_BANDS, rows = Math.max(10, Math.floor(ph / 4));
    const xOf = f => px + (W - 2 * px) * Math.log(f / SPEC_LO) / Math.log(SPEC_HI / SPEC_LO);
    // Frequency grid and labels.
    g.font = `10px ${MONO}`; g.textAlign = 'center'; g.textBaseline = 'middle';
    for (const [f, l] of [[50, '50'], [100, '100'], [200, '200'], [500, '500'], [1000, '1k'], [2000, '2k'], [5000, '5k'], [10000, '10k']]) {
      const gx = xOf(f); g.strokeStyle = 'rgba(140,160,175,0.10)'; g.beginPath(); g.moveTo(gx, top); g.lineTo(gx, bottom); g.stroke();
      g.fillStyle = 'rgba(175,200,238,0.5)'; g.fillText(l, gx, H - 7);
    }
    // LED columns.
    for (let i = 0; i < SPEC_BANDS; i++) {
      const x0 = px + i * cw + 0.5, wcol = Math.max(1, cw - 1.5), lit = Math.round(spec.lvl[i] * rows);
      for (let r = 0; r < lit; r++) {
        const pos = (r + 0.5) / rows;
        g.fillStyle = pos < 0.67 ? 'rgba(50,215,120,0.85)' : pos < 0.88 ? 'rgba(240,180,76,0.9)' : 'rgba(255,70,60,0.95)';
        g.fillRect(x0, bottom - (r + 1) * (ph / rows) + 1, wcol, ph / rows - 1.2);
      }
      if (spec.cap[i] > 0.02) {
        const cy = bottom - spec.cap[i] * ph;
        g.fillStyle = 'rgba(215,225,248,0.9)'; g.shadowColor = 'rgba(215,225,248,0.8)'; g.shadowBlur = 4;
        g.fillRect(x0, cy - 1, wcol, 1.6); g.shadowBlur = 0;
      }
    }
    // The sub voice that is actually sounding (the loudest, if two overlap in a crossfade), at its real
    // pitch: on away chords the chord's bass, at home the busiest owner's note dropped to 40-100 Hz.
    let subSl = null;
    for (const sl of slots) if (sl.key && sl.key.includes('#sub') && sl.level > 0.02 && (!subSl || sl.level > subSl.level)) subSl = sl;
    if (subSl) {
      const f = subSl.hz, bx = xOf(f), NOTE = noteName(f);
      g.strokeStyle = 'rgba(120,255,170,0.75)'; g.setLineDash([2, 3]); g.beginPath(); g.moveTo(bx, top); g.lineTo(bx, bottom); g.stroke(); g.setLineDash([]);
      g.font = `600 10px Orbitron, ui-monospace, sans-serif`; g.textAlign = 'left';
      const label = `sub ${NOTE} \u00b7 ${f.toFixed(1)} Hz`, lw = g.measureText(label).width;
      roundRect(g, bx + 3, top - 1, lw + 8, 14, 3); g.fillStyle = 'rgba(8,11,16,0.92)'; g.fill(); g.strokeStyle = 'rgba(50,215,120,0.5)'; g.stroke();
      g.fillStyle = 'rgba(120,255,170,0.95)'; g.fillText(label, bx + 7, top + 6);
    }
  }

  // The readout's layout: sections of [key, label] rows; each value cell is filled in by fillInfo.
  let view = null;
  function buildInfo(sig) {
    infoBox.textContent = '';
    view = { sig, v: {}, lad: [], chordCards: {} };
    if (sig === 'off') { infoBox.append(mk('div', { margin: '12px 0 4px', color: TXT }, 'Turn sound on to see what it is doing, audition chords, and follow the signal path.')); return; }
    const n64 = engineNow === 'n64', ps2 = scape().hw === 'ps2';
    const head = (to, label) => to.append(mk('div', { margin: '10px 0 5px', fontSize: '12px', letterSpacing: '0.16em', fontWeight: '600', color: HEAD,
                                                       borderBottom: `1px solid ${RULE}`, paddingBottom: '3px' }, label));
    const grid = cols => mk('div', { display: 'grid', gridTemplateColumns: cols, columnGap: '12px', rowGap: '5px', alignItems: 'center' });
    const keyCell = text => mk('div', { color: KEY, fontSize: '13px', whiteSpace: 'nowrap' }, text);
    // Values that change size as they update stay on one line (cut short if need be), so nothing jumps.
    const ONE_LINE = { plays0: 1, plays1: 1, regmap: 1, ensemble: 1, busiest: 1, next: 1, chord: 1, traffic: 1, level: 1, cpu: 1, latency: 1, owners: 1, pkmax: 1, limiter: 1, fps: 1 };
    const valCell = key => { const e = mk('div', { color: TXT, minWidth: '0', overflowWrap: 'anywhere',
      ...(ONE_LINE[key] ? { whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' } : {}) }); view.v[key] = e; return e; };
    const rows = (to, list) => { const g = grid('92px minmax(0, 1fr)'); for (const [k, label] of list) g.append(keyCell(label), valCell(k)); to.append(g); };

    // Three columns side by side (they stack on narrow screens), then the signal path across the bottom.
    const cols = mk('div', { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(292px, 1fr))', columnGap: '24px', alignItems: 'start' });
    const colA = mk('div', { minWidth: '0' }), colB = mk('div', { minWidth: '0' }), colC = mk('div', { minWidth: '0' });
    cols.append(colA, colB, colC); infoBox.append(cols);

    head(colA, 'NOW');
    rows(colA, [['scape', 'Scape'], ['chord', 'Chord'], ['next', 'Next'], ['owners', 'On the chord'], ['busiest', 'Busiest'], ['traffic', 'Per minute']]);

    // Chords: big cards; the one playing glows, the next one is marked, and a click auditions any of
    // them with the same crossfade a real change gets. The bar underneath is the hold until the next change.
    head(colA, 'CHORDS · CLICK TO AUDITION');
    const cards = mk('div', { display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px' });
    for (const name of Object.keys(CHORDS)) {
      const card = mk('button', { ...chrome, display: 'block', textAlign: 'left', padding: '8px 10px', cursor: 'pointer', borderRadius: '5px',
                                  background: 'rgba(8,11,16,0.92)', border: `1px solid ${RULE}`, transition: 'box-shadow 0.3s, border-color 0.3s, background 0.3s' });
      const top = mk('div', { display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: '6px', whiteSpace: 'nowrap', overflow: 'hidden' });
      top.append(mk('span', { font: "600 16px Orbitron, ui-monospace, sans-serif", color: TXT, letterSpacing: '0.02em' }, CHORD_NAMES[name]));
      const tag = mk('span', { fontSize: '11px', letterSpacing: '0.1em', whiteSpace: 'nowrap', fontWeight: '600' });
      top.append(tag);
      // A chord this scape swaps out (Deep space trades D9sus4 for Em7b6(11), Crystal the reverse) is never
      // reached on its own here; it only plays when auditioned.
      const swappedOut = !!(scape().chordSwap || {})[name];
      // Two lines, each held to one line (cut short if need be), so the card never changes height.
      const sub = mk('div', { fontSize: '12px', color: KEY, marginTop: '3px', lineHeight: '1.35' });
      const one = { whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' };
      const bassLine = mk('div', one, name === 'home' ? 'bass -' : `bass ${noteName(chordSub(name))} \u00b7 ${chordSub(name).toFixed(1)} Hz`);
      sub.append(bassLine, mk('div', one, name === 'home' ? 'follows busiest owner' : swappedOut ? 'audition only here' : 'fixed root'));
      if (swappedOut) card.style.opacity = '0.6';
      card.append(top, sub);
      card.addEventListener('click', () => { auditionChord(name); updateInfo(); });
      card.addEventListener('mouseenter', () => { if (card.dataset.state !== 'playing') card.style.borderColor = 'rgba(175,200,238,0.6)'; });
      card.addEventListener('mouseleave', () => { card.dataset.state = ''; fillInfo(); });
      view.chordCards[name] = { card, tag, bassLine };
      cards.append(card);
    }
    colA.append(cards);
    const prog = mk('div', { height: '4px', marginTop: '8px', borderRadius: '2px', background: 'rgba(140,160,175,0.14)', overflow: 'hidden' });
    view.prog = mk('div', { height: '100%', width: '0%', background: 'rgba(50,215,120,0.85)', boxShadow: '0 0 6px rgba(50,215,120,0.8)' });
    prog.append(view.prog); colA.append(prog);

    head(colB, 'dBFS \u00b7 RMS 300 MS \u00b7 \u25B2 PEAK');
    { // The recorder's Save button sits at the right end of the levels header.
      const h = colB.lastChild; h.style.display = 'flex'; h.style.justifyContent = 'space-between'; h.style.alignItems = 'baseline';
      const rec = mk('button', { ...chrome, font: "600 11px 'IBM Plex Mono', ui-monospace, monospace", letterSpacing: '0.06em', padding: '1px 8px', cursor: 'pointer',
                                 color: 'rgba(255,120,110,1)', borderColor: 'rgba(255,70,60,0.6)', textTransform: 'none', whiteSpace: 'nowrap', flex: 'none' }, 'Save 15 s');
      rec.title = 'Saves the last 15 seconds of what is playing as a WAV (exact samples, with notes on recent scape switches)';
      rec.addEventListener('click', () => saveRecording(rec));
      h.append(rec);
    }
    colB.append(vuCanvas, specCanvas);
    rows(colB, [['level', 'Last second'], ['pkmax', 'Peak max'], ['limiter', 'Limiter']]);

    head(colC, n64 ? 'VOICE MIXERS' : ps2 ? 'CORES' : 'CHIPS');
    { // The voice map's colors, at the right end of the header.
      const h = colC.lastChild; h.style.display = 'flex'; h.style.justifyContent = 'space-between'; h.style.alignItems = 'baseline';
      const lg = mk('span', { display: 'inline-flex', gap: '8px', fontSize: '10px', letterSpacing: '0.04em', fontWeight: '400', color: KEY });
      for (const [col, txt] of ROLE_COLORS) { const it = mk('span', { whiteSpace: 'nowrap' }); it.append(mk('span', { display: 'inline-block', width: '6px', height: '8px', borderRadius: '1px', background: col, marginRight: '3px', verticalAlign: 'middle' }), txt); lg.append(it); }
      h.append(lg);
    }
    const g = grid('80px minmax(0, 1fr) minmax(0, 1fr)');
    g.append(mk('div'), mk('div', { color: HEAD, fontSize: '13px', fontWeight: '600' }, 'Ambience'), mk('div', { color: HEAD, fontSize: '13px', fontWeight: '600' }, 'Action'));
    const pair = (label, k) => g.append(keyCell(label), valCell(k + '0'), valCell(k + '1'));
    pair('Plays', 'plays');
    g.append(keyCell('Voices'));
    for (let c = 0; c < 2; c++) {
      const lad = ladder(24, 2), label = mk('span', { whiteSpace: 'nowrap' });
      const box = mk('div', { display: 'flex', flexWrap: 'wrap', alignItems: 'center', columnGap: '8px', rowGap: '2px', color: TXT, minWidth: '0' });
      box.append(lad.bar, label); g.append(box);
      lad.label = label; lad.core = c; view.lad[c] = lad;
    }
    if (n64) pair('Samples', 'ram');
    else {
      // Sound RAM drawn to scale (filled in by fillInfo): the hardware's own area, the samples, free space,
      // and each reverb's work area. The PS2's two cores share one 2 MB map; the PS1 has one per chip.
      g.append(keyCell('Sound RAM'));
      const mapCell = () => {
        const box = mk('div', { minWidth: '0' });
        const bar = mk('div', { display: 'flex', height: '10px', borderRadius: '2px', overflow: 'hidden', border: `1px solid ${RULE}`, background: 'rgba(8,11,16,0.92)' });
        const t = mk('div', { fontSize: '12px', color: TXT, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', marginTop: '2px' });
        box.append(bar, t); return { box, bar, t, key: '' };
      };
      view.map = engineNow === 'ps2' ? [mapCell()] : [mapCell(), mapCell()];
      if (view.map.length === 1) view.map[0].box.style.gridColumn = 'span 2';
      for (const m of view.map) g.append(m.box);
      g.append(mk('div'), (() => {
        const lg = mk('div', { gridColumn: 'span 2', display: 'flex', flexWrap: 'wrap', columnGap: '10px', fontSize: '11px', color: KEY });
        for (const [col, txt] of MAP_COLORS) { const it = mk('span', { whiteSpace: 'nowrap' }); it.append(mk('span', { display: 'inline-block', width: '8px', height: '8px', borderRadius: '1px', background: col, marginRight: '4px', verticalAlign: 'middle' }), txt); lg.append(it); }
        return lg;
      })());
    }
    pair('Reverb', 'room');
    if (!n64) pair('Wet level', 'wet');
    // How the page reaches the chip, and (Deep space) what its long instruments do.
    if (engineNow === 'ps2') { g.append(keyCell('Ensemble')); const e = valCell('ensemble'); e.style.gridColumn = 'span 2'; g.append(e); }
    colC.append(g);
    head(colC, 'SYSTEM');
    rows(colC, [['cpu', 'Sound CPU'], ['fps', 'Frame rate'], ['latency', 'Latency']]);

    // The signal path as a chain of lit stages, sample to speaker.
    head(infoBox, 'SIGNAL PATH');
    const chain = mk('div', { display: 'flex', flexWrap: 'wrap', alignItems: 'stretch', rowGap: '6px' });
    [['samples', 'Samples'], ['pitch', 'Pitch'], ['env', 'Envelope'], ['verb', 'Reverb'], ['mixing', 'Mixing'],
     ['hp', 'High-pass'], ['clock', 'Rate'], ['limit', 'Limiter'], ['out', 'Output']].forEach(([k, label], i) => {
      if (i) chain.append(mk('div', { alignSelf: 'center', color: 'rgba(50,215,120,0.75)', padding: '0 3px', fontSize: '14px', textShadow: '0 0 6px rgba(50,215,120,0.6)' }, '→'));
      const card = mk('div', { flex: '1 1 84px', minWidth: '84px', padding: '6px 8px', borderRadius: '4px', background: 'rgba(50,215,120,0.06)',
                               border: '1px solid rgba(50,215,120,0.3)', boxShadow: 'inset 0 0 12px rgba(50,215,120,0.06)' });
      card.append(mk('div', { fontSize: '11px', letterSpacing: '0.1em', color: 'rgba(120,255,170,0.95)', textTransform: 'uppercase', marginBottom: '2px', fontWeight: '600' }, label));
      // Exactly 3 lines in every scape (reserved, and held to 3; the full text is in the tooltip if ever cut).
      const val = mk('div', { color: TXT, fontSize: 'clamp(10px, 0.95vw, 13px)', lineHeight: '1.35', height: '4.05em', overflow: 'hidden', display: '-webkit-box', WebkitLineClamp: '3', WebkitBoxOrient: 'vertical', whiteSpace: 'pre-line' }); view.v[k] = val; card.append(val);
      chain.append(card);
    });
    infoBox.append(chain);
  }

  function fillInfo() {
    const set = (k, txt) => { const e = view.v[k]; if (e && e.textContent !== txt) { e.textContent = txt; e.title = txt; } };
    const sc = scape(), L = res.last || {}, dev = ctx.sampleRate, chip = audioPath.chip, n64 = engineNow === 'n64', ps2 = sc.hw === 'ps2';
    const now = performance.now(), held = now - chordSince, nx = chordTarget(held), due = chordHold - held;
    set('scape', `${sc.name} · ${n64 ? `N64, ${N64_NAMES[n64Game()]}` : ps2 ? 'PS2' : 'PS1'}`);
    set('chord', bedRunning ? `${CHORD_NAMES[chord]} · ${mmss(held)}` : 'waiting for traffic');
    set('next', !bedRunning || !nx.target || nx.target === chord ? (chord === 'home' ? 'stays home for now' : '-')
      : `${CHORD_NAMES[nx.target]} \u00b7 ${due > 0 ? `${mmss(due)} to ${mmss(due + 60000)}` : `at a lull, by ${mmss(due + 60000)}`}`);
    const owners = slots.filter(sl => sl.key && !sl.key.includes('#') && sl.level > 0.02).length;
    set('owners', `${owners} owner${owners === 1 ? '' : 's'}`);
    set('busiest', devName(lead) || '-');
    set('traffic', `${res.qa.length} allowed · ${res.qb.length} blocked`);
    const lvl = v => v == null ? '-' : `${v} dB`;
    set('level', `${lvl(L.rms)} rms · ${lvl(L.pk)} peak`);
    { const d = v => v > 0 ? (20 * Math.log10(v * makeupGain() * masterGain())).toFixed(1) : '-inf', worst = Math.max(needle.pkMax[0], needle.pkMax[1]);
      set('pkmax', `L ${d(needle.pkMax[0])} \u00b7 R ${d(needle.pkMax[1])} dBFS`);
      // The limiter's own report (the browser's compressor), and how far under its -1 dBFS threshold
      // the loudest sample since reset reached it (it sits before the master gain).
      const red = limiter ? limiter.reduction : 0, under = worst > 0 ? -1 - 20 * Math.log10(worst) : null;
      set('limiter', red < -0.05 ? `reducing ${(-red).toFixed(1)} dB now` : `idle${under != null ? ` \u00b7 peaks ${under.toFixed(1)} dB below` : ''}`); }
    set('cpu', `${L.snd ?? '-'} of one core`);
    set('fps', `${L.fps ?? '-'} fps`);
    set('latency', `${audioPath.latencyMs} ms${ctx.playoutStats ? ` \u00b7 ${ctx.playoutStats.fallbackFramesEvents} dropouts` : ''}`);
    // One line each (the full list in the tooltip), so the column stays short enough not to scroll.
    set('plays0', 'allowed, chord'); set('plays1', 'blocked, weapons');
    if (view.v.plays0) { view.v.plays0.title = 'allowed ships and the chord'; view.v.plays1.title = 'blocked ships, weapons, drones, explosions, and grit'; }
    for (let c = 0; c < 2; c++) {
      const lad = view.lad[c], muted = c === AMB ? !mix.friendlies : !mix.enemies, asleep = !!(L.asleep && L.asleep[c]);
      lad.state = muted ? 'muted' : asleep ? 'asleep' : 'live';
      lad.bar.style.opacity = lad.state === 'live' ? '1' : '0.4';
      if (lad.state !== 'live') { lightLadder(lad, 0); if (lad.label.textContent !== lad.state) lad.label.textContent = lad.state; }
      if (n64) set('ram' + c, `${Math.round(Math.max(0, ramUsed[c] - 0x1010) / 1024)} KB`);
      set('room' + c, n64 ? (() => { const g = window.PhN64.GAMES[n64Game()]; const i = n64Room(c === AMB ? 'amb' : 'act'); return (g.settings[i] || [])[6] || `setting ${i}`; })()
                          : c === AMB && labOn('room') ? (LAB_ROOMS.find(x => x[0] === lab.room) || [, lab.room])[1] : window.PH_SPU_TABLES.REVERB_PRESETS[c === AMB ? mix.ambienceRoom : mix.actionRoom].name);
      if (!n64) set('wet' + c, String(+(c === AMB ? ambWash() : mix.actionWash).toFixed(3)));
    }
    if (view.map) fillMaps();
    if (hwBadge) hwBadge.title = n64 ? '' : engineNow === 'ps2'
      ? 'Driven through the SPU2\'s own register map (1F900000h, core 1 at +400h), 20-bit halfword addresses, one 2 MB sound RAM for both cores'
      : 'Two PS1 SPUs, each driven through its own register map (1F801C00h), 16-bit addresses, 512 KB of sound RAM each';
    if (engineNow === 'ps2') { set('ensemble', labOn('variants') || labOn('pairs') ? `8 s loops, ${bank[AMB].deep_pad_b ? '3 variants' : 'loading'}${labOn('pairs') ? ', pairs' : ''}` : '8 s loops, 0.25 to 0.5 Hz'); view.v.ensemble.title = 'The ambience pads are 8 s loops: the tone breathes at 0.5 Hz (every 2 s), its overtones slower, at 0.375 and 0.25 Hz, so the color turns inside each breath'; }
    if (hwBadge) hwBadge.textContent = n64 ? `N64 RSP \u00b7 ${window.PhN64.GAMES[n64Game()].name} rate, reverbs` : ps2 ? 'PlayStation 2 SPU2 \u00b7 2 MB shared' : 'PlayStation SPU \u00d7 2';
    // Short lines (about 12 characters), so every card fits its three lines down to narrow windows.
    set('samples', n64 ? '4-bit VADPCM\nmade at\n25.6 kHz' : `4-bit ADPCM${ps2 ? '\n8 s loops' : ''}`);
    set('pitch', n64 ? 'RSP 4-tap\nresampler' : '4-point\nGaussian');
    set('env', n64 ? 'mixer ramps\n8 samples' : 'hardware\nADSR');
    // N64 reverb: the game's ring buffer with decay; leak and low-pass only where its settings use them.
    let n64verb = '';
    if (n64) {
      const g = window.PhN64.GAMES[n64Game()], rooms = ['amb', 'act'].map(s => g.settings[n64Room(s)]).filter(Boolean);
      const leak = rooms.some(r => r[2] || r[3]), lp = rooms.some(r => r[4] || r[5]);
      n64verb = `EAD ring\ndecay${leak ? ', leak' : ''}${lp ? '\n8-tap LP' : ''}`;
    }
    set('verb', n64 ? n64verb : ps2 ? 'per core\nambience\n\u2192 action' : 'one per chip');
    set('mixing', n64 ? '16-bit in\nfloat mix' : 'float\nno rounding');
    set('hp', '14 Hz\n4th-order');
    set('clock', Math.abs(dev - chip) < 1 ? `${dev / 1000} kHz\nnative${engineNow === 'ps2' && chip !== 48000 ? '\n(PS2: 48)' : ''}` : `${(chip / 1000).toFixed(chip % 1000 ? 3 : 1)} \u2192\n${dev / 1000} kHz\nKaiser sinc`);
    set('limit', `\u22121 dBFS\n20:1\n+${(20 * Math.log10(makeupGain())).toFixed(2)} makeup`);
    // Home's bass is the busiest owner's note dropped to 40-100 Hz: show the sub voice sounding now, if any.
    if (view.chordCards.home) {
      let s = null; for (const sl of slots) if (sl.key && /#sub$/.test(sl.key) && sl.level > 0.02 && (!s || sl.level > s.level)) s = sl;
      const txt = s ? `bass ${noteName(s.hz)} \u00b7 ${s.hz.toFixed(1)} Hz` : 'bass -';
      if (view.chordCards.home.bassLine.textContent !== txt) view.chordCards.home.bassLine.textContent = txt;
    }
    // Chord cards: playing glows green, the next one is marked amber with its countdown.
    for (const [name, { card, tag }] of Object.entries(view.chordCards)) {
      const state = name === chord && bedRunning ? 'playing' : bedRunning && nx.target === name && name !== chord ? 'next' : 'idle';
      const t2 = state === 'playing' ? '\u25B6 PLAYING' : state === 'next' ? 'NEXT' : '';
      if (tag.textContent !== t2) tag.textContent = t2;
      if (card.dataset.state === state) continue;
      card.dataset.state = state;
      tag.style.color = state === 'playing' ? 'rgba(120,255,170,1)' : 'rgba(240,180,76,0.95)';
      card.style.borderColor = state === 'playing' ? 'rgba(50,215,120,0.85)' : state === 'next' ? 'rgba(240,180,76,0.6)' : RULE;
      card.style.borderStyle = state === 'next' ? 'dashed' : 'solid';
      card.style.background = state === 'playing' ? 'rgba(50,215,120,0.12)' : 'rgba(8,11,16,0.92)';
      card.style.boxShadow = state === 'playing' ? '0 0 14px rgba(50,215,120,0.35), inset 0 0 12px rgba(50,215,120,0.12)' : 'none';
    }
    if (view.prog) view.prog.style.width = (bedRunning ? 100 * clamp01(held / chordHold) : 0).toFixed(1) + '%';
    // The configured trim (what the master gain is set to), not its value mid-glide during a switch.
    { const tr = 20 * Math.log10(mix.master) + (ps2 && !n64 ? CHAIN_TRIM_DB[mix.scape] || 0 : 0) + modeTrimDb();
      // The A/B lab's level match: the ambience trimmed by this combination's measured amount.
      const lt = labTrimDb(), est = engineNow === 'ps2' && !labExact(), db = x => `${x >= 0 ? '+' : '\u2212'}${Math.abs(x).toFixed(1)} dB`;
      // One item per line (the card holds three): the rate, the output trim, the A/B ambience trim (~ while estimated).
      set('out', [`${dev / 1000} kHz float`, Math.abs(tr) > 0.05 ? `trim ${db(tr)}` : '', Math.abs(lt) > 0.05 || est ? `amb ${est ? '~' : ''}${db(lt)}` : ''].filter(Boolean).join('\n')); }
  }

  let liveLast = 0;
  function liveTick() {
    if (panel.style.display === 'none' || !ctx || !view || view.sig === 'off') return;
    const now = performance.now();
    vuStep(now); vuDraw(now); specDraw(now);
    if (now - liveLast < 45) return;
    liveLast = now;
    for (const lad of view.lad) {
      if (!lad || lad.state !== 'live') continue;
      const n = lightVoices(lad);
      const s = `${n}/24`; if (lad.label.textContent !== s) lad.label.textContent = s;
    }
  }

  function updateInfo() {
    if (!infoBox) return;
    if (soundBox && soundBox.checked !== on) soundBox.checked = on;
    if (scapeSel && scapeSel.value !== mix.scape) scapeSel.value = mix.scape; // a scape set from elsewhere
    resText(); // refresh the once-a-second numbers here too, so they're current before the chord starts
    const sig = ctx ? `${engineNow}|${scape().hw}|${engineNow === 'n64' ? n64Game() : ''}` : 'off';
    if (!view || view.sig !== sig || !infoBox.firstChild) buildInfo(sig);
    if (sig !== 'off') fillInfo();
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
  // The Sound lab's live meters, from every 20 ms status: sounding voices per chip, and each side's
  // level (mean square) and peak for the VU pair, whose PEAK lamps latch here.
  const live = { v: [0, 0], lr: [0, 0, 0, 0, 0], win: [[], []], winX: [], spk: [0, 0], led: [-1e9, -1e9] };
  function liveFeed(m) {
    for (let c = 0; c < CORES; c++) { let n = 0; for (let k = 0; k < 24; k++) if (env[c * 24 + k] > 0x40) n++; live.v[c] = n; }
    if (m.lr) {
      live.lr = m.lr; const now = performance.now();
      live.winX.push(m.lr[4] || 0); if (live.winX.length > 15) live.winX.shift();
      for (let c = 0; c < 2; c++) { live.win[c].push(m.lr[c]); if (live.win[c].length > 15) live.win[c].shift(); live.spk[c] = m.lr[2 + c] * CHIP_TRIM; if (m.lr[2 + c] * outGain() > PEAK_LAMP) live.led[c] = now; }
    }
  }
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
    const db = v => v > 0 ? Math.round(20 * Math.log10(v * outGain())) : -120;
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
    liveTick();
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
    const limit = limiter = ctx.createDynamicsCompressor();
    limit.threshold.value = -1; limit.knee.value = 0; limit.ratio.value = 20; limit.attack.value = 0.003; limit.release.value = 0.25;
    master = ctx.createGain();
    node.connect(stage); stage.connect(limit); limit.connect(master); master.connect(ctx.destination);
    // The Sound lab's spectrum taps the final output (it's only read while the lab is open).
    analyser = ctx.createAnalyser(); analyser.fftSize = 8192; analyser.smoothingTimeConstant = 0.5; master.connect(analyser);
    // The recorder keeps the last 15 s of what is played, for the Sound lab's Save button.
    try { recNode = new AudioWorkletNode(ctx, 'ph-rec', { numberOfInputs: 1, numberOfOutputs: 0, channelCount: 2, channelCountMode: 'explicit', processorOptions: { seconds: 15 } }); master.connect(recNode); } catch { recNode = null; }
    // Status arrives 50 times a second on the audio thread's own clock, which keeps running when the
    // tab is hidden (browser timers don't), so the chord keeps evolving and fading correctly.
    node.port.onmessage = e => {
      const m = e.data;
      if (m.op === 'hello') {
        workletVersion = m.version || 0;
        if (workletVersion !== WORKLET_VERSION) { btn.textContent = '\u266A Sound: reload (stale files)'; console.warn('SPU: worklet version', workletVersion, 'expected', WORKLET_VERSION); }
      }
      else if (m.op === 'status') { env.set(m.env); res.ign = m.ign || 0; liveFeed(m); res.sndBusy += m.busy || 0; res.peak = Math.max(res.peak, m.peak || 0); res.ms2 += m.ms || 0; res.n2++; res.sndDt += m.dt || 20; res.asleep = m.asleep || res.asleep; if (bedRunning) bedTick(Math.min(2000, m.dt || 20)); if (TAP) tapStatus(m, m.dt || 20); }
      else if (m.op === 'error') console.warn('SPU:', m.message);
    };
    // Encoded instruments are kept per engine and rate: encoding the N64 set took about 0.9 s on the main
    // thread, so switching back to an engine already used skips it.
    const ikey = `${engineNow}|${RATE}`;
    let built = instCache.get(ikey);
    if (!built) { built = { set: instruments(engineNow === 'n64' ? (src, o) => window.PhN64.encodeVadpcm(src, { ...o, rate: RATE }) : window.PhSpu.encodeAdpcm), cycle: CYCLE }; instCache.set(ikey, built); }
    else CYCLE = built.cycle;
    const set = built.set;
    // A fresh chip: forget the last one's instruments (their addresses were in its memory, and some don't exist here).
    bank[AMB] = {}; bank[ACT] = {};
    // Each core gets only the samples it plays. Sample RAM must stay below the largest reverb work
    // area (Space Echo, F6C0h bytes at the top of the 512 KB).
    const AMB_ONLY = new Set(['pad', 'glass', 'warm', 'pad_hi', 'glass_hi', 'warm_hi', 'pad_hi2', 'glass_hi2', 'warm_hi2', 'deep_pad', 'deep_warm']), BOTH = new Set(['sine']);
    // The PS2: one shared 2 MB. Every sample goes in once, from 5000h (the first 20 KB is the hardware's),
    // and both cores play from the same copy. It ends below core 0's reverb work area, the lower of the
    // two (Space Echo, the largest room used, ending at 1E0000h).
    if (engineNow === 'ps2') {
      for (let core = 0; core < CORES; core++) regs(core, [[A.ATTR, ATTR_ON], [A.MVOLL, 0x3FFF], [A.MVOLR, 0x3FFF]]);
      let addr = PS2_SAMPLES;
      for (const [key, inst] of Object.entries(set)) {
        if (addr + inst.data.length > PS2_SAMPLE_END) { console.warn('SPU: sample RAM full, skipped', key); continue; }
        node.port.postMessage({ op: 'ram', core: 0, addr, data: inst.data });
        bank[AMB][key] = bank[ACT][key] = { addr, hz: inst.hz, blocks: inst.data.length >> 4 };
        addr = (addr + inst.data.length + 15) & ~15;
      }
      ramUsed[AMB] = ramUsed[ACT] = addr;
    }
    else for (let core = 0; core < CORES; core++) {
      regs(core, [[A.ATTR, ATTR_ON], [A.MVOLL, 0x3FFF], [A.MVOLR, 0x3FFF]]);
      let addr = 0x1010;
      for (const [key, inst] of Object.entries(set)) {
        if (key.startsWith('deep_')) continue; // Deep space's long ensembles live only in the PS2's memory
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
    if (engineNow === 'ps2' && (lab.variants || lab.pairs)) ensureVariants(); // the A/B lab's extra pads, if a switch is on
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
    ctx = null; node = null; analyser = null; limiter = null; recNode = null; on = false; chainOn = false;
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
  const switchLog = []; // recent scape switches, for the recorder's notes
  function setScape(name) {
    if (!SCAPES[name]) return Object.keys(SCAPES);
    switchLog.push({ at: performance.now(), from: mix.scape, to: name }); if (switchLog.length > 10) switchLog.shift();
    mix = { ...mix, ...SCAPES[name].mix, scape: name }; DEFAULTS = defaultsFor(name);
    saveMix();
    if (ctx && ENGINE() !== engineNow) restartSmooth(); else applyMix();
    return name;
  }
  const debug = () => ({ slotKeys: slots.map(sl => sl.key ? `${sl.key} ${sl.level.toFixed(3)}/${sl.target.toFixed(3)}` : '-'), engine: engineNow, ctxUp: !!ctx, bedRunning, bedAgeS: bedRunning ? +((performance.now() - bedStartedAt) / 1000).toFixed(2) : null, meters: { rmsDb: [0, 1].map(c => +toDb(needle.pos[c]).toFixed(2)), pkHoldDb: needle.hold.map(d => +d.toFixed(2)), pkMaxDb: needle.pkMax.map(v => +toDb(v * makeupGain() * masterGain()).toFixed(2)), corr: +needle.corr.toFixed(3), limiterReductionDb: limiter ? limiter.reduction : null, masterDb: +toDb(masterGain()).toFixed(2) }, clamped, voicing, scape: mix.scape, workletVersion, expected: WORKLET_VERSION, assetV: ASSET_V, chord, lead, chordAgeS: Math.round((performance.now() - chordSince) / 1000), slots: slots.map(sl => sl.key ? `${sl.key.replace(/^[^#]*/, '')} ${Math.round(sl.hz)}Hz ${sl.level.toFixed(2)}/${sl.target.toFixed(2)}` : '-'), latencyMs: ctx ? Math.round(((ctx.baseLatency || 0) + (ctx.outputLatency || 0)) * 1000) : null, aheadMs: Math.round(ahead()), dropouts: ctx && ctx.playoutStats ? ctx.playoutStats.fallbackFramesEvents : 'n/a',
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
    // The Deep space A/B lab from the console: PhSound.lab() shows it, PhSound.lab('pairs', true) sets one.
    lab: (k, v) => k === undefined ? { ...lab } : labSet(k, v),
    tryChord: name => (name in CHORDS ? auditionChord(name) : Object.keys(CHORDS)) };
})();
