// Game sound through the SPU model. Loaded by settings.js only once someone turns sound on
// (browsers need a click or tap before audio). The game calls PhSound.ship(domain, blocked, xFrac) when a ship comes into view,
// PhSound.shot(domain, xFrac) when it fires at one, and PhSound.boom(domain, xFrac)
// when one blows up; all are no-ops until sound is on.
(function () {

  const BASE = '/static/js/sound/';
  // Every file this loads carries sound.js's own ?v= tag (from the page template), so a new version
  // is a new URL that can't come from the browser cache, and all the pieces always match.
  const ASSET_V = (document.currentScript && document.currentScript.src && new URL(document.currentScript.src).searchParams.get('v')) || '1';
  const url = f => BASE + f + '?v=' + encodeURIComponent(ASSET_V);
  // The worklet reports its version at start; a mismatch means a stale cached file.
  const WORKLET_VERSION = 21;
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
  let ctx = null, node = null, on = false, stage = null, master = null, guard = null, stereoOut = null, monoOut = null;
  const guardSeen = { tp: 0, red: 1 }; // the output guard's latest report: true peak (linear) and its lowest gain
  const env = new Int16Array(24 * CORES);
  const busyUntil = new Float64Array(24 * CORES), offAt = new Float64Array(24 * CORES), prio = new Int8Array(24 * CORES);
  const non = [0, 0], eon = [0, 0], rr = [0, 0];
  const bank = [{}, {}]; // per core: instrument name -> { addr, hz }
  const audioPath = { device: 0, context: 0, chip: 0, latencyMs: 0 };

  const loadScript = src => new Promise((res, rej) => {
    const s = document.createElement('script'); s.src = src; s.onload = res; s.onerror = rej; document.head.appendChild(s);
  });
  // Sounds are made only while the audio really runs: held by the browser until a tap, they would pile up instead.
  const live = () => on && !!ctx && ctx.state === 'running';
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
  // Long loops (Deep space's 8 s ensembles): each partial as a rotating phasor, re-anchored to the exact sine every
  // 1024 samples, instead of a Math.sin per partial per sample (about 20x faster; the difference is below 1e-9 of
  // full scale, far under the 16-bit step). A few partials at a time, with a turn for the page between them.
  function partial(tmp, h, a) {
    const len = tmp.length, w = TAU * h / len, cw = Math.cos(w), sw = Math.sin(w);
    let c = 1, sn = 0;
    for (let k = 0; k < len; k++) {
      if ((k & 1023) === 0) { c = Math.cos(w * k); sn = Math.sin(w * k); }
      tmp[k] += a * sn;
      const c2 = c * cw - sn * sw; sn = sn * cw + c * sw; c = c2;
    }
  }
  function additive(len, harmonics) {
    const tmp = new Float64Array(len); let peak = 0;
    for (let k = 0; k < len; k++) {
      let v = 0; for (const [h, a] of harmonics) v += a * Math.sin(TAU * h * k / len);
      tmp[k] = v; peak = Math.max(peak, Math.abs(v));
    }
    return Int16Array.from(tmp, v => Math.round(v / peak * 26000));
  }
  async function additiveLong(len, harmonics) {
    const tmp = new Float64Array(len); let peak = 0, t = performance.now();
    for (const [h, a] of harmonics) { partial(tmp, h, a); if (performance.now() - t > 4) { await yieldTask(); t = performance.now(); } }
    for (let k = 0; k < len; k++) peak = Math.max(peak, Math.abs(tmp[k]));
    if (performance.now() - t > 0) await yieldTask();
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

  // System sounds (warps, power, the carrier, start-up): sci-fi machinery. Their movement is in filters, gates, and
  // grain clouds baked into each sample, never in pitch. On PS1 and PS2 they're made at half the chip's rate and play
  // at half speed (half the sample RAM; nothing in them needs the top octave); on the N64 at its own rate.
  const fxRate = () => (RATE > 30000 ? 2 : 1);
  const FXLEN = { jetup: 0.7, jetdown: 0.85, charge: 0.9, shimmer: 0.7, hiss: 0.5, clunk: 0.4, powerdn: 0.9, coil: 0.3, lock: 0.42, horn: 0.55, burst: 0.27, zap: 0.3, lead: 0.42 };
  const FXNAT = { jetup: 440, jetdown: 440, charge: 110, shimmer: 440, hiss: 440, clunk: 220, powerdn: 110, coil: 440, lock: 440, horn: 220, burst: 440, zap: 220, lead: 220 };
  // The gunner's own stay under 3.5 kHz, so on PS1 and PS2 a quarter of the chip's rate is plenty, and they fit in what the PS1 has left.
  const GUN_FX = new Set(['coil', 'lock', 'horn', 'burst', 'zap', 'lead']);
  const fxDiv = name => fxRate() * (GUN_FX.has(name) && fxRate() > 1 ? 2 : 1);
  const COIL_LEN = { ps1: 0.3, ps2: 1.3, n64: 0.5 }; // each console has its own coil (below)
  const fxNat = name => (name === 'coil' && engineNow === 'ps2' ? 110 : FXNAT[name]); // Deep space's coil is made two octaves down
  const fxLen = name => (name === 'coil' && COIL_LEN[engineNow]) || (name === 'burst' && engineNow === 'ps2' ? 1.1 : FXLEN[name]);
  function fxBuf(name) { const d = fxDiv(name), sr = RATE / d, T = fxLen(name), n = Math.round(sr * T); return { d, sr, T, n, out: new Float64Array(n) }; }
  const fxDone = (b, peak, hp) => normalize(endFade(b.out, 0.08 / b.d), peak, (hp || 25) * b.d);
  const smooth = u => { u = Math.max(0, Math.min(1, u)); return u * u * (3 - 2 * u); };
  // Each chip builds its own: Nebula's PS1 warm and round, its jets in the middle of the band with a 4-bit edge;
  // Deep space's PS2 dark and huge, the band low and resonant (a vwoom more than a hiss), slow flanging, sparse
  // low glints; Crystal's N64 bright and glassy, the band high, ring-modulated sparkle, dense high glints.
  const FXCHIP = {
    ps1: { lo: 500, hi: 4800, q: 0.6, fl: 0.85, dly: 4, grit: 0.12, ring: 0, glint: [1800, 6400], grains: 150, glen: [0.006, 0.02], hissHz: 2500 },
    ps2: { lo: 220, hi: 2600, q: 0.32, fl: 0.92, dly: 7, grit: 0, ring: 0, glint: [700, 3000], grains: 90, glen: [0.014, 0.04], hissHz: 1500 },
    n64: { lo: 1000, hi: 7500, q: 0.5, fl: 0.8, dly: 2.5, grit: 0, ring: 0.35, glint: [2600, 9000], grains: 210, glen: [0.004, 0.012], hissHz: 3800 },
  };
  const fxc = () => FXCHIP[engineNow] || FXCHIP.ps1;
  // A jet: noise plus itself delayed (a flanger) whose delay sweeps, so the comb's teeth run through the rush, under
  // a resonant band opening (up: building to a peak, then cut) or closing (down: a roar going past and away).
  function jet(up) {
    const b = fxBuf(up ? 'jetup' : 'jetdown'), { sr, n, T, out } = b, r = rng(up ? 81 : 83), line = new Float64Array(1024), C = fxc();
    let low = 0, band = 0;
    for (let k = 0; k < n; k++) {
      const t = k / sr, u = t / T, e = smooth(u), x = r();
      const dly = (up ? C.dly - (C.dly - 0.4) * e : 0.4 + (C.dly - 0.4) * e) * sr / 1000, pos = k - dly, i0 = Math.floor(pos), fr = pos - i0;
      line[k & 1023] = x;
      const comb = x + C.fl * (i0 < 0 ? 0 : line[i0 & 1023] * (1 - fr) + line[(i0 + 1) & 1023] * fr);
      const f = 2 * Math.sin(Math.PI * Math.min(up ? C.lo + (C.hi - C.lo) * e : C.hi - (C.hi - C.lo) * 0.9 * e, sr * 0.16) / sr);
      low += f * band; band += f * (comb - low - C.q * band);
      const env = up ? Math.pow(Math.sin(Math.PI / 2 * Math.min(1, u / 0.85)), 2) * (u > 0.85 ? Math.exp(-(t - 0.85 * T) * 28) : 1)
                     : Math.min(1, t / 0.02) * Math.exp(-t * 3.4);
      const v = (band + 0.35 * low) * env;
      // Nebula's edge: a touch of the signal folded through a coarse step, the PS1's 4-bit grain made audible.
      out[k] = C.grit ? v + C.grit * Math.round(v * 3) / 3 : C.ring ? v * (1 - C.ring + C.ring * Math.sin(TAU * 2900 * t)) : v;
    }
    return fxDone(b, 24000, 40);
  }
  // Twelve harmonics of 110 Hz: the machinery's buzz.
  const buzz = (ph, hs = 12) => { let v = 0; for (let h = 1; h <= hs; h++) v += Math.sin(TAU * h * ph) / h; return v; };
  // Charging: the buzz ring-modulated by a slow sine so it growls, through a resonant low-pass opening, with sparks
  // crackling thicker as it fills. Ends at full charge.
  function charge() {
    const b = fxBuf('charge'), { sr, n, T, out } = b, r = rng(89);
    let low = 0, band = 0, spark = 0;
    for (let k = 0; k < n; k++) {
      const t = k / sr, e = smooth(t / T);
      if (r() > 0.998 - 0.03 * e) spark = 0.6 + 0.4 * r();
      const sp = spark * r(); spark *= 0.9;
      const x = buzz(110 * t) * (0.55 + 0.45 * Math.sin(TAU * 31 * t)) + 1.4 * sp;
      const f = 2 * Math.sin(Math.PI * Math.min(200 + 3800 * Math.pow(e, 1.5), sr * 0.16) / sr);
      low += f * band; band += f * (x - low - 0.22 * band);
      out[k] = low * (0.12 + 0.88 * e) * Math.min(1, t / 0.01);
    }
    return fxDone(b, 22000, 40);
  }
  // Powering down: the buzz through a low-pass closing, gated faster to slower (40 to 5 times a second) like a
  // failing supply, ending on a relay's click. The gate slows; the pitch never moves.
  function powerdn() {
    const b = fxBuf('powerdn'), { sr, n, T, out } = b, r = rng(91);
    let low = 0, band = 0, gph = 0, g = 1;
    for (let k = 0; k < n; k++) {
      const t = k / sr, e = smooth(t / (T * 0.85));
      gph += (40 - 35 * e) / sr; g += ((gph % 1 < 0.55 ? 1 : 0.06) - g) * (1 - Math.exp(-1 / (sr * 0.002)));
      const f = 2 * Math.sin(Math.PI * Math.min(3000 - 2850 * e, sr * 0.16) / sr);
      low += f * band; band += f * (buzz(110 * t) - low - 0.3 * band);
      const tc = t - 0.8, click = tc > 0 ? r() * Math.exp(-tc * 600) * 1.2 : 0;
      out[k] = low * g * (1 - 0.75 * e) * Math.min(1, t / 0.004) + click;
    }
    return fxDone(b, 22000, 40);
  }
  // A teleport's shimmer: a cloud of tiny metallic glints (6-20 ms grains, each two sines multiplied, at scattered
  // high frequencies) over a faint high wash, thickening then thinning. Grains, not notes.
  function shimmer() {
    const b = fxBuf('shimmer'), { sr, n, T, out } = b, r = rng(97), C = fxc();
    for (let gi = 0; gi < C.grains; gi++) {
      const s0 = T * 0.85 * ((r() + 1) / 2 + (r() + 1) / 2) / 2, f = Math.min(C.glint[0] + (C.glint[1] - C.glint[0]) * (r() + 1) / 2, sr * 0.38);
      const len = C.glen[0] + (C.glen[1] - C.glen[0]) * (r() + 1) / 2, amp = 0.3 + 0.35 * (r() + 1), k0 = Math.round(s0 * sr), m = Math.round(len * sr);
      for (let j = 0; j < m && k0 + j < n; j++) { const tt = j / sr; out[k0 + j] += amp * Math.sin(TAU * f * tt) * Math.sin(TAU * f * 1.414 * tt) * (0.5 - 0.5 * Math.cos(TAU * j / m)); }
    }
    let low = 0, band = 0;
    const f = 2 * Math.sin(Math.PI * Math.min(C.glint[1] * 0.9, sr * 0.16) / sr);
    for (let k = 0; k < n; k++) { const u = k / n; low += f * band; band += f * (r() - low - 0.5 * band); out[k] += 0.25 * band * Math.sin(Math.PI * Math.min(1, u / 0.9)); }
    return fxDone(b, 22000, 300);
  }
  // A hydraulic pssh: high noise, hard onset, fluttering as the pressure drops, falling away over half a second.
  function hiss() {
    const b = fxBuf('hiss'), { sr, n, out } = b, r = rng(101);
    let low = 0, band = 0;
    const f = 2 * Math.sin(Math.PI * Math.min(fxc().hissHz, sr * 0.16) / sr);
    for (let k = 0; k < n; k++) {
      const t = k / sr, x = r();
      low += f * band; const high = x - low - 0.9 * band; band += f * high;
      out[k] = high * Math.min(1, t / 0.005) * Math.exp(-t * 7) * (1 - 0.35 * (0.5 + 0.5 * Math.sin(TAU * 23 * t)));
    }
    return fxDone(b, 22000, 200);
  }
  // A clamp closing: a short metallic ring (inharmonic, like struck steel) over a felt thud, 4 ms onset. The thud's
  // drop from 110 to 70 Hz is over in 25 ms, an attack transient like the explosion's, not a glide.
  function clunk() {
    const b = fxBuf('clunk'), { sr, n, out } = b, parts = [[1, 1, 9], [2.76, 0.35, 22], [5.4, 0.18, 34], [8.9, 0.08, 48]];
    let sph = 0;
    for (let k = 0; k < n; k++) {
      const t = k / sr; let v = 0;
      for (const [q, a, dd] of parts) v += a * Math.sin(TAU * 220 * q * t) * Math.exp(-t * dd);
      sph += (70 + 40 * Math.exp(-t * 40)) / sr;
      out[k] = (v * 0.55 + 0.9 * Math.sin(TAU * sph) * Math.exp(-t * 18)) * (0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, t / 0.004)));
    }
    return fxDone(b, 26000, 36);
  }

  // Gunner mode's own. A gun coil running hot, in each console's voice: Nebula's an electric pluck whose upper harmonics
  // die first; Deep space's a dark, slow call from far off, two voices all but in tune; Crystal's a struck glass bell.
  function coil() {
    const b = fxBuf('coil'), { sr, n, out } = b, w = TAU * fxNat('coil');
    for (let k = 0; k < n; k++) {
      const t = k / sr; let v = 0, rise = 0.006;
      if (engineNow === 'ps2') {
        // The harmonics open late and close first, like a horn heard through a hull. The second voice sits 2 cents under and the swell
        // is slow, because the tune plays this at up to three times its own pitch, where more turns into a sour flutter.
        rise = 0.07;
        const o = smooth(t / 0.22) * Math.exp(-t * 2.6);
        for (let h = 1; h <= 6; h++) v += (Math.sin(w * h * t) + 0.6 * Math.sin(w * 0.9988 * h * t)) / Math.pow(h, 1.5) * (h === 1 ? 1 : Math.pow(o, 0.8 + 0.5 * h));
        v *= Math.exp(-t * 2.1) * (1 + 0.06 * Math.sin(TAU * 1.3 * t));
      } else if (engineNow === 'n64') {
        v = Math.sin(w * t + 1.5 * Math.exp(-t * 16) * Math.sin(w * 3.5 * t)) * Math.exp(-t * 6.5) + 0.22 * Math.sin(w * 4 * t) * Math.exp(-t * 15);
      } else {
        v = 0.3 * Math.sin(w * 3.5 * t) * Math.exp(-t * 45);
        for (let h = 1; h <= 7; h++) v += Math.sin(w * h * t) / Math.pow(h, 1.1) * Math.exp(-t * (7 + 6 * (h - 1)));
      }
      out[k] = v * (0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, t / rise)));
    }
    return fxDone(b, 24000, 60);
  }
  // Crystal's gun, the way a cartridge shooter's sounds were made: short, few harmonics, and gone. The laser snaps down
  // onto its note in its first 30 ms, with a tick of noise in front; the bite is all at the start, so it never rings.
  function zap() {
    const b = fxBuf('zap'), { sr, n, out } = b, w = TAU * fxNat('zap') / sr, r = rng(127); let ph = 0, low = 0;
    for (let k = 0; k < n; k++) {
      const t = k / sr;
      ph += w * Math.pow(2, Math.exp(-t / 0.008));
      low += (r() - low) * 0.25;
      out[k] = (Math.sin(ph + (0.35 + 1.9 * Math.exp(-t * 22)) * Math.sin(ph)) * Math.exp(-t * 11) + 0.5 * low * Math.exp(-t * 160)) * (0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, t / 0.003)));
    }
    return fxDone(b, 24000, 60);
  }
  // Its melody: a short synth-brass note that opens a moment after it starts and closes again before it stops.
  function brass() {
    const b = fxBuf('lead'), { sr, n, out } = b, w = TAU * fxNat('lead');
    for (let k = 0; k < n; k++) {
      const t = k / sr, open = 0.3 + 1.25 * smooth(t / 0.045) * Math.exp(-t * 7);
      out[k] = (Math.sin(w * t + open * Math.sin(w * t)) + 0.3 * Math.sin(2 * w * t + 0.6 * open * Math.sin(w * t))) * Math.exp(-t * 4.5) * smooth(t / 0.016);
    }
    return fxDone(b, 24000, 60);
  }
  // A targeting computer locking on: two short pulses, then the tone holds and rings away. The pulses are a gate with
  // soft edges; the pitch never moves.
  function lock() {
    const b = fxBuf('lock'), { sr, n, out } = b; let g = 0;
    for (let k = 0; k < n; k++) {
      const t = k / sr, open = t < 0.06 || (t > 0.1 && t < 0.16) || t > 0.2;
      g += ((open ? 1 : 0) - g) * (1 - Math.exp(-1 / (sr * 0.004)));
      const v = Math.sin(TAU * 440 * t) + 0.28 * Math.sin(TAU * 880 * t) + 0.14 * Math.sin(TAU * 1320 * t);
      out[k] = v * g * (0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, t / 0.008))) * (t > 0.2 ? Math.exp(-(t - 0.2) * 9) : 0.8);
    }
    return fxDone(b, 24000, 60);
  }
  // A hull bursting: a crack of noise that darkens as it falls, broken up into chunks of debris. Deep space's is heard
  // through the void instead: a smooth, heavy bloom on 55 and 110 Hz over a rumble kept under 200 Hz, with no crackle in it.
  function burst() {
    const b = fxBuf('burst'), { sr, n, out } = b, r = rng(103); let low = 0, band = 0, chunk = 1;
    if (engineNow === 'ps2') {
      const f = 2 * Math.sin(Math.PI * 130 / sr); let lp = 0;
      for (let k = 0; k < n; k++) {
        const t = k / sr;
        low += f * band; band += f * (r() - low - 0.9 * band); lp += (low - lp) * (1 - Math.exp(-TAU * 200 / sr));
        const tone = Math.sin(TAU * 55 * t) * Math.exp(-t * 3.5) + 0.7 * Math.sin(TAU * 110 * t) * Math.exp(-t * 5) + 0.3 * Math.sin(TAU * 220 * t) * Math.exp(-t * 9);
        out[k] = (tone + 2.2 * lp * Math.exp(-t * 3)) * (0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, t / 0.014)));
      }
      return fxDone(b, 24000, 30);
    }
    for (let k = 0; k < n; k++) {
      const t = k / sr, f = 2 * Math.sin(Math.PI * Math.min(400 + 2800 * Math.exp(-t * 14), sr * 0.16) / sr);
      if (r() > 0.99) chunk = 0.65 + 0.35 * r();
      low += f * band; band += f * (r() - low - 0.7 * band);
      out[k] = (band + 0.6 * low) * (0.4 + 0.6 * chunk) * (0.5 - 0.5 * Math.cos(Math.PI * Math.min(1, t / 0.004))) * Math.exp(-t * 11);
      chunk *= Math.exp(-1 / (sr * 0.03));
    }
    return fxDone(b, 24000, 60);
  }
  // The ship's engine, as a loop: a steady low rush of thrust. It's a band of rumble with its loudness evened out all the
  // way along, so it neither flutters nor gives away where it loops. The noise goes round the filters twice and the second
  // lap is kept, so the end runs into the start (cheap too: this is built while the player waits for a scape). No note in it.
  // base: the rate it plays at; lo and hi: the band in Hz; poles: how steeply it falls above that.
  function motorLoop() {
    const C = { ps1: { len: 3136, base: 5000, lo: 110, hi: 520, poles: 2, r: 107 }, ps2: { len: 24024, base: 12000, lo: 60, hi: 300, poles: 3, r: 109 }, n64: { len: 19200, base: 12000, lo: 130, hi: 420, poles: 3, r: 113 } }[engineNow];
    const n = C.len, r = rng(C.r); let out = new Float64Array(n).map(() => r());
    const pass = (hz, high) => {
      const c = 1 - Math.exp(-TAU * hz / C.base), next = new Float64Array(n); let y = 0;
      for (let k = 0; k < 2 * n; k++) { const x = out[k % n]; y += c * (x - y); if (k >= n) next[k - n] = high ? x - y : y; }
      out = next;
    };
    for (let i = 0; i < 3; i++) pass(C.lo, true);
    for (let i = 0; i < C.poles; i++) pass(C.hi, false);
    const half = Math.round(C.base * 0.02);
    for (let pass = 0; pass < 4; pass++) {
      let sum = 0; const lvl = new Float64Array(n);
      for (let k = -half; k <= half; k++) sum += out[(k + n) % n] ** 2;
      for (let k = 0; k < n; k++) { lvl[k] = Math.sqrt(sum / (2 * half + 1)); sum += out[(k + half + 1) % n] ** 2 - out[(k - half + n) % n] ** 2; }
      out = out.map((v, k) => v / (lvl[k] || 1));
    }
    let peak = 0; for (const v of out) peak = Math.max(peak, Math.abs(v));
    return { pcm: Int16Array.from(out, v => Math.round(v / peak * 24000)), hz: 100 * RATE / C.base }; // "100 Hz" plays it at base
  }
  // A salute: a soft brass swell, its harmonics opening as it rises and closing as it falls away.
  function horn() {
    const b = fxBuf('horn'), { sr, n, out } = b, top = fxc().hi / 4800;
    for (let k = 0; k < n; k++) {
      const t = k / sr, e = smooth(t / 0.14) * Math.exp(-Math.max(0, t - 0.14) * 4.5), open = (0.8 + 4 * e) * top; let v = 0;
      for (let h = 1; h <= 14; h++) v += Math.sin(TAU * 220 * h * t) / Math.sqrt(h) * Math.exp(-(h - 1) / open);
      out[k] = v * e;
    }
    return fxDone(b, 24000, 40);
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
  // Glass's 3rd and 5th harmonics land at 1.2-2 kHz on its usual notes (G4, C5), where hearing is sharpest, and
  // carried over the chord (Michael, 2026-12-01: "softer glass, mildly", sized to each scape's measured brightness).
  // Each console gets its own glass sample, as games shipped their own banks: Crystal (N64, 1-4 kHz zone 16 dB
  // above Deep space's) 3rd -3 dB / 5th -4.5 dB; Nebula (PS1, 9 dB above) -1.7 / -2.5; Deep space (PS2, darkest)
  // -0.5 / -0.75. Was [[1, 1], [3, 0.18], [5, 0.06]] on all three.
  const GLASS = { n64: [[1, 1], [3, 0.127], [5, 0.036]], ps1: [[1, 1], [3, 0.148], [5, 0.045]], ps2: [[1, 1], [3, 0.17], [5, 0.055]] };
  const SOFT_RECIPES = { warm: [[1, 1], [2, 0.1], [3, 0.035]], pad: [[1, 1], [2, 0.32], [3, 0.12], [4, 0.05], [5, 0.02]], get glass() { return GLASS[engineNow] || GLASS.ps1; } };
  // Deep space's 8 s ensemble pads (see instruments): every partial with two quieter twins BREATH[k] cycles per
  // loop above and below it, so partial k breathes at BREATH[k] / 8 Hz.
  function deepEnsemble(name, BREATH, enc) {
    const L = 28 * Math.round(8 * RATE / 28), N = Math.round(214 * L / RATE);
    const h = SOFT_RECIPES[name].flatMap(([k, g]) => { const m = BREATH[k - 1] || 2; return [[k * N - m, g * 0.45], [k * N, g], [k * N + m, g * 0.45]]; });
    return { data: additiveLong(L, h).then(pcm => enc(pcm, { loop: true })), hz: RATE * N / L };
  }
  // Gives the page a turn so a frame can draw, without the 1 s clamp hidden tabs put on chained timers.
  const yieldChan = new MessageChannel(), yieldWaiters = [];
  yieldChan.port1.onmessage = () => { const r = yieldWaiters.shift(); if (r) r(); };
  if (yieldChan.port1.unref) yieldChan.port1.unref(); // (offline checks in Node: an open port would keep the process alive)
  // In a visible page it waits for the next drawn frame (scheduler.yield would put this work ahead of the
  // game's frames and starve them, measured 0.84 s). Hidden, or where there are no frames, a plain task turn.
  const yieldTask = () => new Promise(r => {
    const turn = () => { yieldWaiters.push(r); yieldChan.port2.postMessage(0); };
    if (typeof document === 'undefined' || document.hidden || typeof requestAnimationFrame !== 'function') return turn();
    let done = false; const go = () => { if (!done) { done = true; turn(); } };
    requestAnimationFrame(() => setTimeout(go, 0)); setTimeout(go, 100);
  });
  // Every sample is compressed in a background worker (same encoders, same files); its result is awaited between
  // frames. Where there's no worker (or it fails) that happens here, as before.
  let encWorker = null, encSeq = 0; const encWaits = new Map();
  function encOffThread(src, opts, n64 = false) {
    const here = () => (n64 ? window.PhN64.encodeVadpcm(src, opts) : window.PhSpu.encodeAdpcm(src, opts));
    try {
      if (!encWorker) {
        encWorker = new Worker(url('encode-worker.js'));
        encWorker.onmessage = e => { const w = encWaits.get(e.data.id); encWaits.delete(e.data.id); if (w) e.data.out ? w.ok(e.data.out) : w.fail(); };
        encWorker.onerror = () => { for (const w of encWaits.values()) w.fail(); encWaits.clear(); encWorker = null; };
      }
      const id = ++encSeq, f32 = Float64Array.from(src);
      return new Promise(ok => { encWaits.set(id, { ok, fail: () => ok(here()) }); encWorker.postMessage({ id, src: f32, opts, n64 }, [f32.buffer]); });
    } catch { return here(); }
  }
  // Each instrument as a recipe (a function), so a new chip can build them a few at a time between frames.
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
    const octaveUps = () => Object.fromEntries(Object.entries(SOFT_RECIPES).flatMap(([name, h]) => [[2, '_hi'], [4, '_hi2']].map(([m, suf]) => [name + suf, () => (
      n64 ? { data: enc(additive(CYCLE, h.map(([k, g]) => [k * m, g])), { loop: true }), hz: RATE * m / CYCLE }
          : { data: enc(additive(CYCLE / m, h), { loop: true }), hz: RATE / (CYCLE / m) })])));
    // The computer's bleeps sit high, past 4x the plain timbres' own pitch: the square and the bell two octaves up.
    const bleep = h => () => (n64 ? { data: enc(additive(CYCLE, h.map(([k, g]) => [k * 4, g])), { loop: true }), hz: RATE * 4 / CYCLE }
                                  : { data: enc(additive(CYCLE / 4, h), { loop: true }), hz: RATE / (CYCLE / 4) });
    return {
      bleep_sq: bleep(harm(7, h => h % 2 ? Math.pow(h, -1.9) : 0)),
      bleep_bell: bleep([[1, 1], [3, 0.2], [5, 0.06]]),
      bleep_tri: bleep(harm(9, h => h % 2 ? ((h - 1) / 2 % 2 ? -1 : 1) / (h * h) : 0)),
      bleep_sine: bleep([[1, 1]]),
      sine: () => ({ data: enc(additive(CYCLE, [[1, 1]]), { loop: true }), hz: RATE / CYCLE }),
      // A sine with a faint body (2nd and 3rd harmonics), so long soft tails don't sound like test tones.
      warm: () => ({ data: enc(additive(CYCLE, [[1, 1], [2, 0.1], [3, 0.035]]), { loop: true }), hz: RATE / CYCLE }),
      tri: () => ({ data: enc(additive(CYCLE, harm(15, h => h % 2 ? ((h - 1) / 2 % 2 ? -1 : 1) / (h * h) : 0)), { loop: true }), hz: RATE / CYCLE }),
      square: () => ({ data: enc(additive(CYCLE, harm(7, h => h % 2 ? Math.pow(h, -1.9) : 0)), { loop: true }), hz: RATE / CYCLE }),
      saw: () => ({ data: enc(additive(CYCLE, harm(7, h => Math.pow(h, -1.8))), { loop: true }), hz: RATE / CYCLE }),
      pluck: () => ({ data: enc(pluck(220, 1.6)), hz: 220 }),
      bell: () => ({ data: enc(additive(CYCLE, [[1, 1], [3, 0.2], [5, 0.06]]), { loop: true }), hz: RATE / CYCLE }) /* the hollow tone as one clean looped cycle: a decaying one-shot gave the 4-bit format broadband fuzz */,
      specsq: () => ({ data: raw('77779999'), hz: RATE / 8 }),
      speccustom: () => ({ data: raw('7777CC44'), hz: RATE / 8 }),
      // Soft timbres for the ambience: a warm pad and a hollow glass tone.
      grain: () => ({ data: enc(grain()), hz: 440 }),
      pad: () => ({ data: enc(additive(CYCLE, [[1, 1], [2, 0.32], [3, 0.12], [4, 0.05], [5, 0.02]]), { loop: true }), hz: RATE / CYCLE }),
      glass: () => ({ data: enc(additive(CYCLE, SOFT_RECIPES.glass), { loop: true }), hz: RATE / CYCLE }),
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
      ...(engineNow !== 'ps2' ? {} : Object.fromEntries(['pad', 'warm'].map(name => ['deep_' + name, () => deepEnsemble(name, [4, 3, 2, 3, 2], encOffThread)]))),
      ...Object.fromEntries(Object.keys(SHIP_REGISTRY).map(s => [`ping_${s}`, () => ({ data: enc(ping(shipRecipe(s))), hz: 440 })])),
      bolt: () => ({ data: enc(bolt()), hz: 440 }),
      dart: () => ({ data: enc(dart()), hz: 440 }),
      deploy: () => ({ data: enc(servo(true)), hz: 440 }),
      dock: () => ({ data: enc(servo(false)), hz: 440 }),
      jetup: () => ({ data: enc(jet(true)), hz: FXNAT.jetup * fxRate() }),
      jetdown: () => ({ data: enc(jet(false)), hz: FXNAT.jetdown * fxRate() }),
      charge: () => ({ data: enc(charge()), hz: FXNAT.charge * fxRate() }),
      powerdn: () => ({ data: enc(powerdn()), hz: FXNAT.powerdn * fxRate() }),
      shimmer: () => ({ data: enc(shimmer()), hz: FXNAT.shimmer * fxRate() }),
      hiss: () => ({ data: enc(hiss()), hz: FXNAT.hiss * fxRate() }),
      clunk: () => ({ data: enc(clunk()), hz: FXNAT.clunk * fxRate() }),
      coil: () => ({ data: enc(coil()), hz: fxNat('coil') * fxDiv('coil') }),
      lock: () => ({ data: enc(lock()), hz: FXNAT.lock * fxDiv('lock') }),
      ...(engineNow !== 'n64' ? {} : { zap: () => ({ data: enc(zap()), hz: FXNAT.zap * fxDiv('zap') }), lead: () => ({ data: enc(brass()), hz: FXNAT.lead * fxDiv('lead') }) }),
      motor: () => { const m = motorLoop(); return { data: enc(m.pcm, { loop: true }), hz: m.hz }; },
      burst: () => ({ data: enc(burst()), hz: FXNAT.burst * fxDiv('burst') }),
      horn: () => ({ data: enc(horn()), hz: FXNAT.horn * fxDiv('horn') }),
      boom0: () => ({ data: enc(thump(11)), hz: 220 }),
      boom1: () => ({ data: enc(thump(23)), hz: 220 }),
      boom2: () => ({ data: enc(thump(37)), hz: 220 }),
    };
  }

  // ── Domain families ────────────────────────────────────────────────────
  function fnv1a(str) {
    let h = 0x811C9DC5;
    for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
    return h >>> 0;
  }
  const PENTA = [0, 3, 5, 7, 10];
  let clamped = 0, noteCount = 0, bends = 0;
  // PS2 samples start after the hardware's 20 KB and end where core 0's reverb block begins: a core's work area
  // can span up to 128 KB (EEA is set in 128 KB steps): room for any of the rooms.
  const PS2_SAMPLES = 0x5000, PS2_SAMPLE_END = 0x1C0000;
  // The reverb sends. The PS1 has one mask (EON); the SPU2 gates each side (VMIXEL, VMIXER), and here both sides
  // carry the same voices, as Sony's library sets them. (A/B tried 2026-12-01: cross-fed sides, other rooms, depths,
  // pad variants, stereo and Haas pairs, recycled tails; Michael kept Space, normal depth, normal sends.)
  function sendList(core) {
    if (engineNow !== 'ps2') return [[A.EON0, eon[core] & 0xFFFF], [A.EON1, eon[core] >>> 16]];
    const M = 0x1F900000 + core * 0x400, e = eon[core];
    return [[M + 0x18C, e & 0xFFFF], [M + 0x18E, e >>> 16], [M + 0x194, e & 0xFFFF], [M + 0x196, e >>> 16]];
  }
  try { localStorage.removeItem('ph_sound_lab'); } catch {} // the A/B lab's saved settings, no longer used
  // Voice roles, for the Sound lab's voice map (what each of a core's 24 voices is doing).
  const voiceRole = new Uint8Array(48); // 0 idle, 1 chord, 2 bass, 3 note, 5 enemy, 6 shot, 7 ship or menu effect (4 was a stereo-pair partner)
  let fxRole = 0;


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
    nebula: { name: 'Nebula', hw: 'ps1', startChord: 'home', chordSooner: 60000, fallbackAfter: 600000, bend: { after: 25000, dir: -1, ms: 2200, gap: 40000 }, bed: { hold: [8000, 5000], rest: [8000, 5000], restTau: 5000, back: 0.02 }, calm: { low: [14000, 40000], hold: 0.5, rest: 1.2, restTau: 2500, fatigue: [14000, 20000] }, bedCeil: 300, soft: ['warm', 'pad', 'glass'], noteShift: 0, bedShift: 0, attack: 12, release: 15, softGap: 4000, subLevel: 0.8, fatigue: [30000, 20000], bedVib: 3, homeThird: true, sustainStep: 0, holdMs: 1450,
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
    deep: { name: 'Deep space', hw: 'ps2', shotGain: 1.45, startChord: 'E', bed: { hold: [10000, 6000], rest: [9000, 6000], restTau: 6000, back: 0.015 }, bend: { after: 20000, octave: [36, 110], chance: 0.3, gap: 90000, ms: 5000 }, soft: ['deep_warm', 'deep_pad', 'deep_warm'], bedCeil: 300, noteShift: -12, bedShift: 0, attack: 15, attackStep: 2, release: 15, softGap: 6000, noteGain: 1, bedWidth: 1.5, bedDrift: 0.2, subOctave: 0.4, subLevel: 0.7, fatigue: [30000, 20000], bedVib: 2.5, bassBreath: [35000, 55000],
            arp: 1, noteEvery: 1, blockedShift: -12, fallback: 'E',
            mix: { ambienceRoom: 'space_echo', ambienceWash: 0.58, actionRoom: 'space_echo', actionWash: 0.4, tilt: -2 } },
    // Crystal: the N64, through Star Fox 64's sound driver (its stage reverbs: Meteo's long cross-fed room
    // for the ambience, Corneria's for the action). Quick rising three-note figures; away chords lean a little
    // brighter (Em7b6(11) gives way to D9sus4).
    crystal: { name: 'Crystal', hw: 'n64', startChord: 'F', chordSooner: 120000, fallbackAfter: 480000, bend: { after: 9000, dir: 1, ms: 700, gap: 24000 }, bed: { hold: [7000, 4000], rest: [7000, 4000], restTau: 4000, back: 0.02, memory: [12000, 40000] }, calm: { low: [14000, 40000], hold: 0.5, rest: 1.2, restTau: 2500, fatigue: [14000, 20000] }, bedCeil: 300, game: 'sf64', n64Rooms: { amb: 2, act: 1 }, soft: ['glass', 'pad', 'glass'], noteShift: 0, bedShift: 0, attack: 9, release: 12, subLevel: 0.8, fatigue: [30000, 20000],
               arp: 3, noteEvery: 1, blockedShift: 0, noteGain: 0.6, chordSwap: { E: 'D' }, fallback: 'F', restGap: true, bassBreath: true, bedArp: true,
               // Sparkle: baddies and shots carry a quiet copy an octave up with a short tail, a glassy edge the
               // PlayStation moods don't have (Michael, 2026-12-03: livelier, brighter, more its own).
               sparkle: { gain: 0.35, lenMs: 260 },
               enemyGain: 0.84, // its enemies' notes 1.5 dB down (Michael, 2026-12-30: a tiny bit too loud)
               // Light: a lighter bed and ring-out than the PlayStation moods (Michael, 2026-12-03: Crystal's drone
               // too dark and droney). The felt sub at this share, the away bass and colour voices in glass instead of
               // pad, and friendlies never more than an octave down.
               // The away bass in warm, not glass: glass's 5th partial put a held tone at 437 Hz over F2 (the last of
               // Crystal's drone, 2026-12-18); warm has none.
               light: { sub: 0.5, low: 'glass', bass: 'warm', minReg: -12 },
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
  let mix = { ...DEFAULTS, scape: DEFAULTS.scape, enemies: saved.enemies !== false, friendlies: saved.friendlies !== false, ui: saved.ui !== false };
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
  let volDb = 0;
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
  // Each scape's sub bass, below about 75 Hz, comes down this much (spu-worklet.js), and the whole mix takes a little of
  // that room back: the same for every scape, so they stay matched (Michael, 2026-12-30).
  const BASS_DB = { nebula: -2, deep: -3, crystal: -3.2 }, BASS_BACK_DB = 0.5;
  // Per-scape level trim on the master: Deep space's chain made it 1.7 dB louder, and every-query friendlies at
  // gain 1 another 2.4 LU (-22.3 vs -24.7 LUFS on the recorded traffic), so it plays at its earlier loudness.
  const CHAIN_TRIM_DB = { deep: -4.1 };
  // Loudness per scape and per mode (both sides, enemies only, friendlies only), in dB on the master, matched BY EAR
  // (Michael, 2026-12-01): every one has the same loudness above 150 Hz (BS.1770 after a 4th-order Butterworth
  // high-pass at 150 Hz, what ears at normal levels, earbuds, and small speakers mostly hear) as Nebula with both
  // sides on, which stays at -24 LUFS full range. Plain LUFS counts bass almost fully, so Deep space, with 39% of its
  // energy below 120 Hz, sounded quieter at the same LUFS. The standard since 2026-12-14 (Michael: "keep traffic match"):
  // each mood and mode, averaged over light, typical, and busy traffic (20, 86, and 270 allowed a minute, 5 min each,
  // paced like the game: one ship every 130 ms, shot and exploding 3.4 s after it appears), matches Nebula's by-ear
  // level in the same mode as dialed at sound v150. Deep space enemies-only sits 0.6 dB under it, trimmed for peaks.
  const MODE_TRIM_DB = { nebula: { both: 1.33, enemies: 0.82, friendlies: 3.65 }, deep: { both: 4.62, enemies: 5.52, friendlies: 6.41 }, crystal: { both: 1.89, enemies: 0.18, friendlies: 5.38 } };
  const playMode = () => mix.enemies && mix.friendlies ? 'both' : mix.enemies ? 'enemies' : mix.friendlies ? 'friendlies' : 'both';
  const modeTrimDb = () => (MODE_TRIM_DB[mix.scape] || {})[playMode()] || 0;
  // How loud the whole thing is at full volume, near what a music site plays at. While you only watch it stays under the
  // output guard; the busiest gunner fire leans on it by 2 to 3 dB at the very top.
  const LEVEL_DB = 5;
  const masterTarget = () => mix.master * Math.pow(10, (LEVEL_DB + ((scape().hw === 'ps2' && engineNow !== 'n64') ? CHAIN_TRIM_DB[mix.scape] || 0 : 0) + modeTrimDb() + BASS_BACK_DB + volDb) / 20);
  function applyMix(what) {
    if (!node) return;
    if (!what || what === 'mono') { if (node) node.port.postMessage({ op: 'ears', on: !mix.mono }); stereoOut.gain.setTargetAtTime(mix.mono ? 0 : 1, ctx.currentTime, 0.015); monoOut.gain.setTargetAtTime(mix.mono ? 1 : 0, ctx.currentTime, 0.015); }
    // The best of both: the PlayStation chip, clocked to the device (PS1 44.1 kHz or PS2 48 kHz, nothing
    // resampled), with the PS2's core chaining: the ambience chip's whole output also feeds the action
    // chip's reverb, a second room behind the first. Trimmed by its measured extra loudness per scape, so
    // switching it compares character, not level.
    // Every change glides (no steps, so no pops): the master level over about 50 ms, the chain amount in
    // the audio thread, and the reverb as below.
    const chained = scape().hw === 'ps2' && engineNow !== 'n64';
    // (A side switched on or off glides to its level over about half a second, under the chord's own fade.)
    // A fade in (sound on, or a mood crossfade) owns the master level until it lands; a volume change
    // meanwhile takes over from wherever the fade is, gliding to the new level.
    if (fadingIn) {
      if (what === 'master' && master && ctx && !switching) {
        easeTo(master.gain, ctx, masterTarget(), 0.15);
      }
    }
    else if (!what || what === 'master' || what === 'chain' || what === 'mode') easeTo(master.gain, ctx, masterTarget(), what === 'mode' ? 0.5 : 0.05);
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
    if (!what || what === 'ambienceRoom' || what === 'ambienceWash') setRoom(AMB, roomKey(mix.ambienceRoom, 'amb'), mix.ambienceWash);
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
  // Per-mood timbre trims for peaks: on the N64, speccustom (a blocked-ship timbre with a high peak for its
  // loudness) set Crystal's and Deep space's loudest moments, over the -3 dBTP standard on busy traffic (2026-12-13).
  // Deep space's explosions (mostly sub thump, so barely part of the by-ear level) come down 1.5 dB for the same reason.
  const BOOM_TRIM = { deep: 0.84 };
  const PEAK_TRIM = { nebula: { speccustom: 0.6 }, crystal: { speccustom: 0.6 }, deep: { speccustom: 0.6 } };
  // Friendlies layer (chord bed, friendly notes) per mood, matched by ear across light, typical, and busy traffic
  // (2026-12-13): Deep space's sat 4.7 dB and Crystal's 0.8 dB under Nebula's while their enemies matched, so the
  // layer comes up rather than the whole mix (whose peaks are the enemy arrivals).
  const AMB_TRIM_DB = { deep: 3, crystal: 0.8 };
  const AMB_ALL_DB = -1.5; // and all of them a little lower (Michael, 2026-12-30)
  const ambTrim = () => Math.pow(10, ((AMB_TRIM_DB[mix.scape] || 0) + AMB_ALL_DB) / 20);
  const TIMBRE_GAIN = { sine: 1, tri: 1.2, square: 0.89, saw: 0.956, pluck: 1.24, bell: 0.76, specsq: 0.75, speccustom: 1.19, pad: 1.04, glass: 0.86, warm: 0.97,
    // ship pings, matched by perceived loudness (each ship's overtone recipe differs)
    ping_protector: 1.074, ping_falcon: 0.967, ping_swordfish: 0.951, ping_enterprise: 0.971, ping_serenity: 1.029, ping_normandy: 0.954, ping_pes: 0.966, ping_inbound: 1.100 };
  // Pitch tilt in dB per octave above 220 Hz, measured so every note of a timbre lands at the same
  // perceived (K-weighted) loudness.
  const tiltGain = (hz, tilt = mix.tilt) => Math.pow(10, (tilt * Math.log2(Math.max(hz, 1) / 220)) / 20);
  // The chord's top (Michael, 2026-12-01: tones that carry): chord and friendly notes above A4 ease off 4 dB per
  // octave (C5 -1, G5 -3.3, C6 -5 dB). A pad's 2nd harmonic on C5-G5 lands at 1-1.6 kHz, where hearing is sharpest
  // and nothing else in these dark mixes lives, so it hung in the air. Voice volume only, like the tilt: no filter.
  const TOP_SHOULDER_DB = 4;
  const topGain = hz => Math.pow(10, -TOP_SHOULDER_DB * Math.max(0, Math.log2(Math.max(hz, 1) / 440)) / 20);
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
    const vol = Math.min(0x3FFF, STAGE * o.vol * (TIMBRE_GAIN[o.inst] || 1) * (PEAK_TRIM[mix.scape]?.[String(o.inst).replace(/_hi2?$/, '')] ?? 1) * (o.tilt ? tiltGain(o.hz) : 1) * (core === AMB && o.tilt ? topGain(o.hz) : 1) * (o.steady ? 1 : density())
                                * (core === ACT && !o.noBurst ? burstGain() : 1));
    const pitch = Math.max(1, Math.min(0x3FFF, Math.round(o.hz / inst.hz * 0x1000)));
    non[core] = o.noise ? non[core] | (1 << n) : non[core] & ~(1 << n);
    eon[core] = o.reverb ? eon[core] | (1 << n) : eon[core] & ~(1 << n);
    const now = performance.now(), d = o.delayMs || 0;
    busyUntil[i] = now + d + o.lenMs + 80; offAt[i] = now + d + o.lenMs; prio[i] = p;
    // The core-wide noise and reverb masks go now; the note itself starts after delayMs on the audio
    // thread's clock (sample-accurate, so flams like a double shot's two guns are exact every time).
    regs(core, [[A.NON0, non[core] & 0xFFFF], [A.NON1, non[core] >>> 16], ...sendList(core)]);
    regs(core, [[V(n, 0), Math.round(vol * l) & 0x3FFF], [V(n, 2), Math.round(vol * r) & 0x3FFF],
          [V(n, 4), pitch], ...SSA(n, inst.addr), [V(n, 8), o.adsr1], [V(n, 0xA), o.adsr2],
          n < 16 ? [A.KON0, 1 << n] : [A.KON1, 1 << (n - 16)]], { gen: [[n, ++gen[core][n]]], delay: d });
    // The release is scheduled in the audio thread (sample-accurate, never throttled when the tab
    // is hidden), and skipped if this voice has been started again by then.
    regs(core, [n < 16 ? [A.KOF0, 1 << n] : [A.KOF1, 1 << (n - 16)]], { delay: d + o.lenMs, guard: { n, g: gen[core][n] } });
    env[i] = 0x7FFF; // counts as sounding until the next status update
    voiceRole[i] = o.role || (fxRole || (core === AMB ? 3 : p === 1 ? 5 : 6));
    tapEv({ kind: 'play', core, inst: o.inst, hz: Math.round(o.hz), vol: Math.round(vol), x: +(o.x ?? 0.5).toFixed(2), prio: p });
    if (o.follow) followers.push({ core, n, i, vol, stamp: offAt[i], until: now + o.lenMs + 4000, getX: o.follow, x: o.x });
    return n;
  }

  // A mood's sparkle: the same note an octave up, quieter and shorter, at the lowest priority, so on a
  // full chip it's the first thing left out and never takes a voice from a real note.
  function sparkle(o) {
    const sp = scape().sparkle;
    if (!sp) return;
    // Only if the octave fits the pitch register (on its own sample or an octave-up one): past it the note is
    // capped and plays flat (Michael heard flat baddies popping in; 8 capped notes in 3 min of real traffic).
    const b = bank[o.core], hz = o.hz * 2;
    if (![o.inst, o.inst + '_hi', o.inst + '_hi2'].some(k => b[k] && hz / b[k].hz * 0x1000 <= 0x3FFF)) return;
    // 30 ms after the note: the same glassy edge, but its attack no longer lands on the note's (the two attacks
    // together pushed Crystal's peaks past -3 dBTP on busy traffic).
    play({ ...o, hz, vol: o.vol * sp.gain, lenMs: Math.min(o.lenMs, sp.lenMs), prio: 0, follow: undefined, delayMs: (o.delayMs || 0) + 30 });
  }

  // Per-kind rate limits, so heavy traffic stays musical.
  const recent = { ship: [], shot: [], boom: [], spark: [], fx: [], ui: [] };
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
    if (!live() || !domain || !allow('ship', 12)) return;
    shipTimes.push(performance.now());
    const quietFor = performance.now() - lastAllowedAt; // how long since the last allowed query
    lastQueryAt = performance.now(); if (!blocked) { lastAllowedAt = lastQueryAt; allowedRate += 1; }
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
      const note = { core: ACT, inst: v.inst, hz: v.hz, x: xFrac, lenMs: v.lenMs, vol: 2650 * mix.blocked * (scape().enemyGain || 1), reverb: true, adsr1, adsr2, prio: 1, tilt: true };
      play(note); sparkle(note);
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
      const base = 12 + Math.max((sc.light || {}).minReg ?? -24, reg < 4 ? -24 : reg < 22 ? -12 : 0) + sc.noteShift, k0 = PENTA.indexOf(pc);
      // An arpeggio thins out as traffic gets busy (three notes when calm, one at 3+ ships a second), so a
      // busy network doesn't turn the figures into a held high tone.
      const arp = sc.arp > 1 && shipTimes.length > 6 ? 1 : sc.arp > 1 && shipTimes.length > 3 ? 2 : sc.arp;
      // A note after 8 s of quiet would ring on its own over a thinned chord: it plays 3 dB softer and
      // fades faster (one release step, and never longer than Nebula's lonely fade), so it doesn't hang.
      const lonely = quietFor > 8000, rel = lonely ? Math.min(sc.release - 1, 15) : sc.release, lg = lonely ? 0.7 : 1;
      for (let k = 0; k < arp; k++) {
        const step = k0 + k, semi = base + 12 * Math.floor(step / 5) + PENTA[step % 5];
        const note = { core: AMB, inst: timbre, hz: 220 * Math.pow(2, semi / 12) * v.tune, x: xFrac, lenMs: arp > 1 ? 500 : (sc.holdMs || 900),
               vol: 670 * mix.ambience * ambTrim() * lg * (sc.noteGain || 1) * Math.pow(0.8, k) * Math.pow(10, (Math.random() - 0.5) * 0.8 / 20), delayMs: k * 60 + Math.random() * 6,
               reverb: true, tilt: true, steady: true, follow,
               adsr1: ((sc.attack + v.fl.attack) << 10) | ((sc.attackStep || 0) << 8) | 0xFF, adsr2: (1 << 15) | (1 << 14) | (14 << 8) | ((sc.sustainStep ?? 2) << 6) | (1 << 5) | rel };
        // Soft-note fatigue (busy owners re-sound the same notes every few seconds, and their tails overlapped into a
        // held mid-high tone: Michael, 2026-12-18). Each repeat of a pitch within 6 s plays 3 dB softer (down to 9 dB);
        // a pitch heard without a break (gaps under its tail) for 12 s rests for 15 s. The query still feeds the chord.
        const nowF = performance.now(), m = Math.round(12 * Math.log2(note.hz / 440)), F = SOFT_FATIGUE;
        if ((softRest.get(m) || 0) > nowF) continue;
        let run = softRuns.get(m);
        if (run && nowF - run.last > (sc.softGap || F.gap)) run = null;
        if (!run) { run = { start: nowF, last: nowF }; softRuns.set(m, run); }
        // How busy the pitch is counts across gaps too: many owners share a note (on most networks A), so it could
        // sound most of the time without any one run lasting (Crystal's A4, 2026-12-18).
        const hits = (softHits.get(m) || []).filter(at => nowF - at < F.window); hits.push(nowF); softHits.set(m, hits);
        note.vol *= Math.pow(F.step, Math.min(4, hits.length - 1));
        run.last = nowF;
        if (nowF - run.start > F.run) { softRest.set(m, nowF + F.rest); softRuns.delete(m); }
        play(note); makeRoom(note.hz, note.delayMs + note.lenMs);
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
  // Bed level per mood (dB): with the companion fix, Nebula's friendlies read 0.85 dB under their calibrated
  // level on two different traffic samples; Deep space and Crystal moved inconsistently (within 0.1 dB on one), so no trim.
  const BED_TRIM_DB = { nebula: 0.85 };
  // Measured at normal traffic, so it applies there only: it glides out (5 s) in a quiet stretch and stays
  // out for the first minute after sound starts (the bed is thinner in both, so it was never quieter there).
  let bedTrimDb = 0;
  const bedTrim = () => Math.pow(10, bedTrimDb / 20);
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
  // Each mood starts on its own chord, so switching to it is heard at once (Michael, 2026-12-03, to test):
  // Nebula on Am7(11), Deep space on Em7b6(11), Crystal on Fmaj13 (D9sus4 tried 2026-12-04, Fmaj13 won). A mood switch carries the chord that was
  // playing over to the new chip, then changes to the new mood's chord the usual gentle way.
  const startChordOf = () => scape().startChord || 'home';
  // Chord holds: away 4-7 min, home 5-8, each mood shortening both by its chordSooner (Michael, 2026-12-03:
  // Nebula a minute sooner, Crystal two).
  const holdFor = (c, nowMs) => (c === 'home' ? 300000 : 240000) - (scape().chordSooner || 0) + fnv1a(String(Math.floor(nowMs))) % 180000;
  let carryChord = null, chordMoveSeq = 0;
  function moveToStartChord() {
    const c = startChordOf(), now = performance.now();
    if (c === chord) return;
    chord = c; chordSince = now; chordHold = holdFor(c, now); tapEv({ kind: 'chord', chord, mood: true });
    if (bedRunning) chooseChord();
  }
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
  // busiest maps to home). If every active device maps home, after 12 minutes (Nebula 10, Crystal 8) it goes to its
  // mood's fallback anyway (Fmaj13; Deep space Em7b6(11)), so it never sits on one chord forever. Changes wait for a lull.
  const deviceChord = d => DEVICE_CHORDS[fnv1a(d + '#chord') % DEVICE_CHORDS.length];
  // Where the chord goes next, and which device pulls it there (shared with the Sound lab readout).
  // The scape tints the away chords a little (Deep space darker, Crystal brighter): one swap each.
  function chordTarget(held) {
    if (chord !== 'home') return { target: 'home', by: '' };
    const sw = c => (scape().chordSwap || {})[c] || c;
    for (const [d] of [...devices].filter(([, e]) => e > 1).sort((a, b) => b[1] - a[1])) { const c = sw(deviceChord(d)); if (c !== 'home') return { target: c, by: d }; }
    return { target: held > (scape().fallbackAfter || 720000) ? (scape().fallback || 'F') : null, by: '' };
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
    chordHold = holdFor(target, nowMs);
    tapEv({ kind: 'chord', chord, lead });
  }
  // Each owner remembers which of its notes it has been playing (decaying counts), so when
  // its voice returns it can come back on a different note. A voice holds for its mood's bed.hold (Nebula 8 to 13 s,
  // Deep space 10 to 16, Crystal 7 to 11, by name), then steps aside and rests (bed.rest), so constantly busy owners take turns instead of
  // droning one note.
  const softFor = owner => { const S = scape().soft; return S[fnv1a(owner) % S.length]; };
  // How each mood's chord moves: how long an owner's voice holds before resting, how long it rests, how
  // slowly a resting voice fades (time constant), and how far down it must fade before its owner can come
  // back. Each owner keeps its own place in the range (hf, rf), so voices don't all turn over together.
  // Nebula moves a little and stays soft, Deep space is the slowest, Crystal moves the most (Michael, 2026-12-03).
  // (Nebula keeps the 12-20 s hold: 10-16 s pushed its busy-traffic loudest 3 s up 2.8 dB.)
  const BED_DEFAULT = { hold: [12000, 8000], rest: [12000, 8000], restTau: 6000, back: 0.015 };
  // Note fatigue: owners share the pentatonic notes, so as one voice rests another owner (or a companion) on the
  // same note took over and the tone itself never stopped (sparse traffic: some note sounding 30 s+ for 48 to 87%
  // of the time, mid notes for up to 2.5 min). Each note's continuous run across all chord voices is tracked; past
  // the mood's fatigue[0] no new voice starts on it, past 1.5x the voices holding it rest one at a time, and once
  // it stops it sits out fatigue[1]. No owner's note changes: an owner on a tired note just waits its turn.
  // In a quiet stretch, where the bed is exposed, a voice below E4 doesn't start a whole step from one sounding.
  const FATIGUE_DEFAULT = [45000, 30000];
  // Calm: the first minute, and any quiet stretch, when few friendly notes cover the chord and a held tone is all there is
  // to hear. A mood with calm settings (Nebula and Crystal; Deep space already breathes this way) lets its chord come and
  // go sooner then: low: [ms on, ms in all] for the sub and bass, hold and rest: scales on the owners' voices.
  const calmNow = () => scape().calm && (quietBed || performance.now() - bedStartedAt < 60000) ? scape().calm : null;
  const fatigueOf = () => (calmNow() || {}).fatigue || scape().fatigue || FATIGUE_DEFAULT;
  const midiOf = hz => Math.round(69 + 12 * Math.log2(hz / 440));
  const noteRuns = new Map(), noteTired = new Map();
  // Quiet: fewer than about 12 allowed queries a minute (a 60 s running count), or none for 20 s.
  let quietBed = false, sinceFatigue = 0, allowedRate = 0;
  const isFoundation = k => /^chord#|#(sub|sub2|bass)(@|$)/.test(k || '');
  function noteTiredNow(m, nowMs) {
    const r = noteRuns.get(m);
    return (r && nowMs - r.start > fatigueOf()[0]) || (noteTired.get(m) || 0) > nowMs;
  }
  function trackNotes(nowMs) {
    const here = new Set();
    for (const sl of slots) if (sl.key && sl.level > 0.02 && !isFoundation(sl.key)) here.add(midiOf(pitchOf(sl)));
    for (const m of here) { const r = noteRuns.get(m); if (r && nowMs - r.last <= 1500) r.last = nowMs; else noteRuns.set(m, { start: nowMs, last: nowMs }); }
    for (const [m, r] of noteRuns) if (nowMs - r.last > 1500) {
      if (r.last - r.start > fatigueOf()[0]) noteTired.set(m, r.last + fatigueOf()[1]);
      noteRuns.delete(m);
    }
    for (const [m, u] of noteTired) if (u <= nowMs) noteTired.delete(m);
    // Past 1.5x fatigue, the longest-sounding voice on that note steps aside (one every 4 s).
    // At fatigue[0], every voice on that note steps aside together over 2.5 s (checked every 2 s): resting them one
    // at a time from 1.5x, each over its slow rest fade, let a note handed from owner to owner run 80 s (2026-12-14).
    if ((sinceFatigue += 1) < 2) return; // called once a second
    sinceFatigue = 0;
    let worst = null, age = fatigueOf()[0];
    for (const [m, r] of noteRuns) if (nowMs - r.start > age) { age = nowMs - r.start; worst = m; }
    if (worst === null) return;
    for (const sl of slots.filter(o => o.key && o.target > 0 && !isFoundation(o.key) && midiOf(pitchOf(o)) === worst)) {
      const x = energy.get(sl.key.split('#')[0]);
      if (x) x.restUntil = nowMs + restOf(x);
      for (const o of slots) if (o === sl || (o.key || '').startsWith(sl.key.split('#')[0] + '#')) { if (!isFoundation(o.key)) { o.target = 0; o.resting = true; o.tiredOut = true; } }
    }
    noteTired.set(worst, nowMs + fatigueOf()[1]); noteRuns.delete(worst);
  }
  // The friendlies are the music: a chord voice never lands a whole step (or less) from another chord voice
  // under RUB_TOP, in every mood, at every traffic level (Michael, 2026-12-14: "the hanging dissonance is the worst
  // part about the sound right now"). Voices placed in the same pass count, not only ones already sounding.
  const RUB_TOP = 523;
  const rubs = (a, b) => Math.min(a, b) < RUB_TOP && (c => c > 0.5 && c < 2.5)(Math.abs(12 * Math.log2(a / b)));
  // A friendly note is its owner's own pitch and never moves, so when it lands a whole step (or less) from a chord
  // voice, that chord voice makes room: it dips 12 dB for the note's length plus a second, then comes back.
  const SOFT_FATIGUE = { window: 10000, step: 0.75, gap: 5000, run: 12000, rest: 15000 };
  const softRuns = new Map(), softRest = new Map(), softHits = new Map();
  function makeRoom(hz, ms) {
    const until = performance.now() + ms + 1000;
    for (const sl of slots) if (sl.key && sl.level > 0.02 && rubs(hz, pitchOf(sl))) sl.duckUntil = Math.max(sl.duckUntil || 0, until);
  }
  function exposedRub(hz, n) {
    return slots.some((o, j) => j !== n && o.key && (o.level > 0.02 || o.target > 0) && rubs(hz, pitchOf(o)));
  }
  const bedOf = () => scape().bed || BED_DEFAULT;
  const holdOf = x => (bedOf().hold[0] + x.hf * bedOf().hold[1]) * (calmNow() || { hold: 1 }).hold;
  const restOf = x => (bedOf().rest[0] + x.rf * bedOf().rest[1]) * (calmNow() || { rest: 1 }).rest;
  function feedBed(owner, inst, semi) {
    let x = energy.get(owner);
    if (!x) {
      const H = fnv1a(owner + '#bed');
      x = { e: 0, inst, down: (H & 1) ? 12 : 0, cents: (H >>> 3) % 7 - 3, notes: new Map(),
            hf: ((H >>> 6) % 8000) / 8000, rf: ((H >>> 12) % 8000) / 8000, since: 0, restUntil: 0 };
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
      if (x && sl.target > 0 && now - x.since > holdOf(x)) {
        x.restUntil = now + restOf(x);
        for (const other of slots) if (other.key === sl.key || (other.key || '').startsWith(sl.key + '#')) other.resting = true;
      }
    }
    // Friendlies off: the chord fades out (and the ambience chip goes to sleep once it's silent).
    // An owner whose rest is over but whose last voice is still fading out sits this pass out, so a rest
    // is a real breath: without it, a slow fade outlasting the rest carried the same tone on for minutes.
    // Always, in every mood (Michael, 2026-12-03: single notes droned on too long in all three; one voice held
    // for over 3 minutes because a rest never got low before its owner came back). The voice only has to reach its
    // mood's floor (bed.back), not silence, so a rest dips low without the chord going quiet.
    const fading = new Set(); for (const sl of slots) if (sl.key && sl.resting && !sl.key.includes('#') && sl.level >= bedOf().back) fading.add(sl.key);
    const ranked = !mix.friendlies ? [] : [...energy].filter(([k, x]) => x.e > 0.15 && now >= x.restUntil && !fading.has(k) && (!noteTiredNow(midiOf(noteHz(x, 0)), now) || slots.some(sl => sl.key === k && sl.level > 0.02 && !sl.resting))).sort((a, b) => b[1].e - a[1].e).slice(0, quietBed ? 3 : chord === 'home' ? 5 : 4);
    const want = new Map();
    // An owner's chord voice takes the current scape's timbre for that owner (as its notes do), not the one it was
    // first heard with: after a scape switch the old scape's timbre may not exist on the new chip.
    for (const [k, x] of ranked) want.set(k, { x, inst: softFor(k), steps: 0, gain: 1 });
    // An owner back from its rest: a fresh hold and the next companion shape. If its old voice
    // has already gone silent, free it, so it comes back on its current note.
    for (const sl of slots) {
      if (!sl.key || !sl.resting || !want.has(sl.key)) continue;
      if (sl.level < 0.003) { sl.key = null; continue; }
      // Its note gone tired while it rested: it stays out until the note has had its rest.
      if (!isFoundation(sl.key) && noteTiredNow(midiOf(pitchOf(sl)), now)) { want.delete(sl.key); continue; }
      const x = want.get(sl.key).x;
      x.since = now; x.turn = (x.turn || 0) + 1; sl.resting = false; sl.tiredOut = false;
      if (sl.home && !sl.bend) { sl.bend = { from: sl.hz, to: sl.home, t0: performance.now(), ms: 1500 }; sl.home = null; }
    }
    // Quiet moments: with fewer than three voices, the busiest owners add two companions above
    // their note, in the other soft timbres at half level. Each time an owner's voice returns
    // from a rest, its companions take the next shape (scale steps above the note, always in
    // key): a minor triad, open fourths, a fifth and octave, a fourth and octave. They rest
    // with their owner, and fade away as more owners join.
    const SHAPES = [[1, 3], [2, 4], [3, 5], [2, 5]];
    const lt = { sub: 1, low: 'pad', ...scape().light };
    fill: for (const [k, x] of ranked) {
      // An owner placed this pass moves to its next turn as it's placed: name its companions for that turn now.
      // (Named for the old turn, they were renamed on the next pass and the first set was left fading: two owners
      // at startup filled all eight owner voices with near-silent companions, so one owner sat alone at full level.)
      const turn = (x.turn || 0) + (slots.some(sl => sl.key === k) ? 0 : 1);
      const shape = SHAPES[turn % SHAPES.length];
      for (let c = 0; c < 2; c++) {
        if (want.size >= (quietBed ? 2 : 3)) break fill; // quiet: a thinner bed
        want.set(`${k}#${turn}.${c}`, { x, inst: SOFT_ALL[(SOFT_ALL.indexOf(softFor(k)) + 1 + c) % SOFT_ALL.length], steps: shape[c], gain: 0.5 });
      }
    }
    // A felt foundation for good headphones and speakers: a soft sine an octave or two below the
    // busiest owner's note (40 to 100 Hz), at a low level. It rests and returns with its owner.
    // subLevel sets how much room the felt sines take in each mood's mix (Michael, 2026-12-10: still
    // there on big systems and headphones, a little less of the mix, Deep space most).
    const subLv = scape().subLevel ?? 1, calm = calmNow();
    if (ranked.length) {
      const [k, x] = ranked[0];
      let hz = noteHz(x, 0);
      while (hz > 100) hz /= 2;
      // The home sub breathes too (40 s on in 60, every mood): a pure sine passed from owner to owner held 86 s.
      if (chord === 'home' && (now - bedStartedAt) % (calm ? calm.low[1] : 60000) < (calm ? calm.low[0] : 40000)) {
        want.set(`${k}#sub`, { x, inst: 'sine', steps: 0, gain: 0.35 * lt.sub * subLv, hz, sub: true });
        if (scape().subOctave && hz / 2 >= 27) want.set(`${k}#sub2`, { x, inst: 'sine', steps: 0, gain: 0.35 * scape().subOctave * subLv, hz: hz / 2, sub: true });
        const third = scape().homeThird && homeThird(ranked, now);
        if (third) want.set(`chord#third@${third.pc}`, { x: { e: x.e }, inst: 'pad', steps: 0, gain: 0.35, hz: third.hz });
      }
    }
    if (chord !== 'home' && mix.friendlies) {
      // Away from home, the chord's own foundation: the sub, a bass pad an octave up, and the root again
      // an octave higher (the note that makes the same domain notes a new chord). It belongs to the
      // chord, not to an owner, so it doesn't vanish when an owner rests; it follows overall traffic.
      let e = 0; for (const o of energy.values()) e = Math.max(e, o.e);
      if (e > 0.15) {
        const x = { e }, root = chordSub(chord);
        // The foundation breathes in every mood at every traffic level (about 50 s on, 25 s out), so the away
        // chord's root isn't one tone held for minutes.
        const breathOut = (now - chordSince) % (calm ? calm.low[1] : 75000) >= (calm ? calm.low[0] : 50000);
        if (!breathOut) want.set(`chord#sub@${chord}`, { x, inst: 'sine', steps: 0, gain: 0.45 * lt.sub * subLv, hz: root, sub: true });
        if (!breathOut && scape().subOctave && root / 2 >= 27) want.set(`chord#sub2@${chord}`, { x, inst: 'sine', steps: 0, gain: 0.45 * scape().subOctave * subLv, hz: root / 2, sub: true });
        // The bass pad breathes: on for about 60 s, out for about 30 (the sub holds the root meanwhile),
        // so a long away stretch moves instead of droning on one held tone.
        const bassKey = `chord#bass@${chord}`, others = slots.filter(sl => sl.key && sl.key !== bassKey && !sl.resting && sl.target > 0 && sl.level > 0.02 && sl.hz >= 100).length;
        // bassBreath: true is about 60 s on in 90; a mood can set its own [on, cycle] (Deep space breathes sooner:
        // its low E sat under the whole first minute, Michael: "what it sits on so often is just.. not cool").
        const bb = calm ? calm.low : scape().bassBreath, [bOn, bCyc] = Array.isArray(bb) ? bb : [60000, 90000];
        // (A mood with its own [on, cycle] breathes even over a thin chord: Deep space's bass held on through it.)
        if (!breathOut && (!bb || (now - chordSince) % bCyc < bOn || (others < 2 && !Array.isArray(bb)))) want.set(`chord#bass@${chord}`, { x, inst: lt.bass || lt.low, steps: 0, gain: 0.75, hz: root * 2, sub: true });
      }
      // Above the foundation, the busiest owner's own note, voiced into the chord (150-300 Hz, under the bed's ceiling). It rests
      // and rotates with that owner, so the away chord's colour moves with live traffic like home does.
      if (ranked.length) {
        const [k, ox] = ranked[0];
        let hz = noteHz(ox, 0); while (hz > 300) hz /= 2; while (hz < 150) hz *= 2;
        want.set(`${k}#color@${chord}`, { x: ox, inst: lt.low, steps: 0, gain: 0.5, hz, sub: true });
      }
    }
    const level = w => Math.min(1, Math.sqrt(w.x.e / 4)) * w.gain;
    for (const sl of slots) { const w = sl.key && want.get(sl.key); sl.target = w ? level(w) : 0; if (w) sl.tiredOut = false; }
    // A foundation voice breathing out (the sub and bass of this chord, or the home sub) fades over about 4 s: on the
    // 10 s chord-change fade it never got quiet before breathing back in (bass held 60 s+, 2026-12-14).
    for (const sl of slots) if (sl.key && sl.target === 0 && (sl.key.endsWith(`@${chord}`) || (chord === 'home' && /#sub2?$/.test(sl.key)))) sl.breathOut = true; else if (sl.target > 0) sl.breathOut = false;
    const list = [], gens = [];
    // The chord's foundation (sub and bass) claims a free voice first, so a chord change is heard at once.
    for (const [k, w] of [...want].sort((p, q) => (q[1].sub ? 1 : 0) - (p[1].sub ? 1 : 0))) {
      if (slots.some(sl => sl.key === k)) continue;
      const own = k.startsWith('chord#');
      const n = slots.findIndex((sl, j) => (own ? j >= OWNER_SLOTS : j < OWNER_SLOTS) && sl.level < 0.003 && sl.target === 0);
      if (n < 0) continue;
      const sl = slots[n], inst = bank[AMB][w.inst];
      // Mid-switch (the old chip still playing out its fade while the new scape is already chosen), the new
      // scape's timbre may not be loaded yet: this voice waits for the next pass.
      if (!inst) continue;
      let hz = w.hz || noteHz(w.x, w.steps);
      // Register ceiling (bedCeil): Nebula's and Deep space's held chord voices (owners at up to G4, companions stacked
      // up to G5, the home third at C5) sat in the mid register for 30-75 s, and their pads' overtones were the
      // mid-high drone (Michael, 2026-12-18: "need to be fucking fixed"). Above the ceiling a voice folds down an
      // octave; the soft notes on top still carry the high register, briefly.
      if (scape().bedCeil && !w.sub) while (hz > scape().bedCeil) hz /= 2;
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
      // The felt sub and the bass sit below every owner note; the colour voice (160-330 Hz) is checked like the rest.
      if ((!w.sub || k.includes('#color@')) && (noteTiredNow(midiOf(hz), now) || exposedRub(hz, n))) continue;
      if (!w.steps && !w.sub) { w.x.since = now; w.x.turn = (w.x.turn || 0) + 1; }
      Object.assign(sl, { key: k, inst: w.inst, hz, home: null, bend: null, bent: false, duck: 1, duckUntil: 0, level: 0, target: level(w), written: 0, resting: false, quick: false, tiredOut: false, breathOut: false, pitchReg: -1, keyed: true, driftOf: lockTo >= 0 ? (slots[lockTo].driftOf ?? lockTo) : n, pan: w.sub ? 0 : PANS[n] });
      voiceRole[n] = /#(sub|bass)/.test(k) ? 2 : 1;
      // Silent retune: volume is already zero, then the voice restarts on the new note and timbre.
      list.push([V(n, 0), 0], [V(n, 2), 0], [V(n, 4), Math.round(hz / inst.hz * 0x1000)], ...SSA(n, inst.addr),
                n < 16 ? [A.KON0, 1 << n] : [A.KON1, 1 << (n - 16)]);
      gens.push([n, ++gen[AMB][n]]);
    }
    if (list.length) regs(AMB, list, { gen: gens });
  }
  // A chord voice held too long bends to a neighbouring note of the scale and stays there until it rests:
  // Nebula down (after 25 s), Crystal up, quickly (after 14 s). Deep space instead, now and then, drops a
  // voice a full octave into the sub-bass (Michael, 2026-12-03). Once per audible stretch, one bend at a time,
  // never the sub or bass, never past the pitch register, and never onto a note that clashes (a semitone,
  // tritone, or major seventh from any voice sounding) or doubles one. The glide is quick in the middle
  // (smootherstep), so the passing pitches go by fast. A bent voice glides home when it returns from a rest.
  let lastBendAt = -1e9;
  const pitchOf = o => o.bend ? o.bend.to : o.hz;
  // A mood with homeThird fills in a bare home chord. The busiest owners on most networks (Apple, Google, Akamai)
  // land on G and D, so the home chord was often only fifths, hollow and droning (Michael, 2026-12-13). When the
  // owners' notes hold no third between them, a soft chord voice adds the scale note that makes one, at least a
  // minor third from every owner note so it never rubs. Owner notes never change. It breathes (14 s on in 40; with its fade, about 25 s heard), so it
  // never becomes the held tone itself.
  function homeThird(ranked, nowMs) {
    if (!mix.friendlies || (nowMs - bedStartedAt) % 40000 >= 14000) return null;
    const hzs = ranked.map(([, x]) => noteHz(x, 0));
    for (const sl of slots) if (sl.key && !sl.key.includes('#') && sl.level > 0.05) hzs.push(pitchOf(sl));
    if (hzs.length < 2) return null;
    const pcs = [...new Set(hzs.map(h => ((midiOf(h) % 12) + 12) % 12))];
    const isThird = d => [3, 4, 8, 9].includes(((d % 12) + 12) % 12);
    if (pcs.some((a, i) => pcs.some((b, j) => j > i && isThird(a - b)))) return null;
    const scalePcs = PENTA.map(p => (((midiOf(220) + p + scape().bedShift) % 12) + 12) % 12);
    let best = null;
    for (const pc of scalePcs) {
      if (pcs.includes(pc)) continue;
      const thirds = pcs.filter(q => isThird(pc - q)).length;
      if (!thirds) continue;
      // The note's octave in 150 to 700 Hz that sits furthest from every owner note (none closer than 2.5 semitones;
      // over G and D in two octaves, only the E above them is clear of both D's).
      for (let m = midiOf(150); m <= midiOf(700); m++) {
        if (((m % 12) + 12) % 12 !== pc) continue;
        const hz = 440 * Math.pow(2, (m - 69) / 12), gap = Math.min(...hzs.map(h => Math.abs(12 * Math.log2(hz / h))));
        if (gap < 2.5 || noteTiredNow(m, nowMs)) continue;
        const score = thirds * 10 + Math.min(gap, 7);
        if (!best || score > best.score) best = { pc, hz, score };
      }
    }
    return best;
  }
  function clashes(sl, to) {
    for (const o of slots) {
      if (o === sl || !o.key || o.level <= 0.02) continue;
      const st = 12 * Math.log2(to / pitchOf(o)), pc = ((st % 12) + 12) % 12;
      if (Math.abs(st) < 0.5) return true; // doubles a held note
      if (rubs(to, pitchOf(o))) return true; // a whole step or less from a held note
      if ([1, 6, 11].some(b => Math.abs(pc - b) < 0.5)) return true;
    }
    return false;
  }
  function bendCheck(sl, inst, nowMs) {
    const bd = scape().bend;
    if (!bd || sl.bend || !sl.audibleSince) { if (!sl.audibleSince) sl.bent = false; return; }
    // A voice fading into its rest may bend too: that slow fade is where a held tone lingers longest.
    if (sl.bent || nowMs - sl.audibleSince < bd.after) return;
    if (slots.some(o => o.bend) || nowMs - lastBendAt < (bd.gap || 0)) return;
    sl.bent = true;
    const go = to => { sl.home = sl.home || sl.hz; sl.bend = { from: sl.hz, to, t0: nowMs, ms: bd.ms }; lastBendAt = nowMs; bends++; };
    if (bd.octave) {
      const to = sl.hz / 2;
      if (Math.random() < bd.chance && to >= bd.octave[0] && to <= bd.octave[1] && !clashes(sl, to)) go(to);
      return;
    }
    const ref = 220 * Math.pow(2, scape().bedShift / 12), r = Math.round(12 * Math.log2(sl.hz / ref));
    const inKey = q => PENTA.includes(((q % 12) + 12) % 12);
    for (let q = r + bd.dir, tries = 0; tries < 8; q += bd.dir, tries++) {
      if (!inKey(q)) continue;
      const to = sl.hz * Math.pow(2, (q - r) / 12);
      if (to / inst.hz * 0x1000 > 0x3FFF || to < 100) return;
      if (clashes(sl, to)) continue;
      go(to);
      return;
    }
  }
  function bedTick(dt) {
    // In a slow stretch (no allowed query for 20 s) energy drains far slower (120 s), so sparse traffic
    // keeps the chord alive and a full stop fades out over several minutes instead of about two.
    const slow = performance.now() - lastAllowedAt > 20000;
    // A mood can keep a shorter memory (bed.memory: [normal, slow]); Crystal's follows the traffic closely.
    const mem = bedOf().memory || [35000, 120000];
    const decay = Math.exp(-dt / (slow ? mem[1] : mem[0])), noteDecay = Math.exp(-dt / (slow ? 120000 : 30000));
    for (const [k, x] of energy) {
      x.e *= decay;
      for (const [pc, n] of x.notes) { const m = n * noteDecay; if (m < 0.02) x.notes.delete(pc); else x.notes.set(pc, m); }
      if (x.e < 0.01 && performance.now() >= x.restUntil) energy.delete(k);
    }
    allowedRate *= Math.exp(-dt / 60000);
    quietBed = slow || (allowedRate < 12 && performance.now() - bedStartedAt > 60000); // the count needs a minute to fill
    const trimTo = quietBed || performance.now() - bedStartedAt < 60000 ? 0 : (BED_TRIM_DB[mix.scape] || 0);
    bedTrimDb += (trimTo - bedTrimDb) * (1 - Math.exp(-dt / 5000));
    if ((sinceChord += dt) >= 1000) { sinceChord = 0; trackNotes(performance.now()); nextChord(performance.now()); chooseChord(); }
    if (scape().bedArp) bedArpTick(dt);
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
        if (x) x.restUntil = nowMs + restOf(x);
        old.target = 0; old.resting = true;
      }
    }
    if (audible.length === 1 && !notes) {
      const sl = audible[0];
      if (!sl.loneSince) sl.loneSince = nowMs;
      else if (nowMs - sl.loneSince > 6000) {
        const x = energy.get((sl.key || '').split('#')[0]);
        if (x) x.restUntil = nowMs + restOf(x); // the owner rests, so the next chord pass keeps it out
        sl.target = 0; sl.resting = true;
      }
    } else for (const sl of slots) sl.loneSince = 0;
    let total = 0;
    // Levels move smoothly in decibels: no single update changes a voice by more than 0.4 dB
    // (a fade-in starts from -54 dB and climbs), so volume steps can't tick.
    const maxStep = Math.pow(10, (!mix.friendlies ? 0.9 : nowMs < bedQuickUntil ? 0.8 : 0.4) / 20); // 0.8 dB in the quick return after a restart; 0.9 dB (about 1.2 s) when friendlies go off
    for (const sl of slots) {
      const moodVoice = /#(sub|bass|root|color)@/.test(sl.key || '');
      // Friendlies switched off: a quick fade (0.9 dB steps, about 1.2 s to silence, still no ticks).
      const tau = !mix.friendlies ? 300 : sl.target > sl.level ? (nowMs < bedQuickUntil ? 600 : moodVoice ? 7000 : bedOf().rise ?? 2500) : sl.quick ? 1000 : sl.tiredOut ? 2500 : sl.breathOut ? 4000 : moodVoice ? 7000 : sl.resting ? (calmNow() || bedOf()).restTau : bedOf().fall ?? 10000;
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
    // Calm (Nebula and Crystal): a voice that rises while the others are out is one tone swelling in the open, so it stays
    // about 10 dB back until there's company at a level near its own.
    const heard = sl => (sl.key && sl.hz >= 100 ? sl.level : 0), company = calmNow() ? slots.reduce((sum, sl) => sum + heard(sl), 0) : 0;
    for (const sl of slots) {
      const own = heard(sl), to = company && own > 0.02 ? Math.min(1, 0.3 + 0.9 * (company - own) / own) : 1;
      sl.alone = sl.level < 0.01 ? to : (sl.alone ?? 1) + (to - (sl.alone ?? 1)) * (1 - Math.exp(-dt / (to < (sl.alone ?? 1) ? 350 : 900)));
    }
    const gk = 1 - Math.exp(-dt / 300);
    bedGlide.tilt = bedGlide.tilt === null ? mix.tilt : bedGlide.tilt + (mix.tilt - bedGlide.tilt) * gk;
    const ambTo = mix.ambience * ambTrim();
    bedGlide.amb = bedGlide.amb === null ? ambTo : bedGlide.amb + (ambTo - bedGlide.amb) * gk;
    // The scape's chord width and drift glide too (snapped on a switch, they jumped every voice's pan: a click).
    bedGlide.w = bedGlide.w == null ? (scape().bedWidth || 1) : bedGlide.w + ((scape().bedWidth || 1) - bedGlide.w) * gk;
    bedGlide.d = bedGlide.d == null ? (scape().bedDrift || 0) : bedGlide.d + ((scape().bedDrift || 0) - bedGlide.d) * gk;
    slots.forEach((sl, n) => {
      const low = /#(sub|bass)/.test(sl.key || ''), sw = low ? 1 : bedGlide.w, sd = low ? 0 : bedGlide.d; // the sub and bass stay centred
      const [gl, gr] = panPos(Math.max(-1, Math.min(1, (sl.pan + sd * Math.sin(2 * Math.PI * t / (40 + ((n * 7.3) % 40)) + n * 1.7)) * sw)));
      // Slow breathing, about +-1.5 dB over 9 to 14 s, different for each voice.
      const breathe = 1 + 0.18 * Math.sin(2 * Math.PI * t / (9 + n * 0.7) + n * 1.3);
      // Making room for a friendly note: down in about 150 ms, back over about 1.2 s.
      const duckTo = nowMs < (sl.duckUntil || 0) ? 0.25 : 1;
      sl.duck = (sl.duck ?? 1) + (duckTo - (sl.duck ?? 1)) * (1 - Math.exp(-dt / (duckTo < (sl.duck ?? 1) ? 150 : 1200)));
      const v = Math.min(0x3FFF, STAGE * BED_VOL * bedTrim() * startSwell(nowMs) * sl.level * sl.duck * sl.alone * breathe * norm * bedGlide.amb * (TIMBRE_GAIN[sl.inst] || 1) * tiltGain(sl.hz, bedGlide.tilt) * topGain(sl.hz));
      // Living tone: each voice drifts up to 2 cents at its own slow pace (25 to 70 s a cycle), so
      // the voices shimmer against each other like real instruments in a room, always back in tune.
      const inst = sl.key && sl.level > 0.002 && bank[AMB][sl.inst];
      if (inst) {
        const dn = sl.driftOf ?? n; // a locked unison drifts with its twin
        // A mood with bedVib moves more: up to that many cents over 12 to 30 s, so a held note never sits as one
        // steady test tone (Michael, 2026-12-13: Nebula's "single-tone with no vibrato drone"; 2026-12-14, halved
        // and slowed from 6 cents over 6 to 13 s: "a little too womp wompy").
        const vib = scape().bedVib, cents = vib ? vib * Math.sin(2 * Math.PI * t / (12 + dn * 1.3) + dn * 2.1) : 2 * Math.sin(2 * Math.PI * t / (25 + dn * 3.4) + dn * 2.1);
        if (!low) bendCheck(sl, inst, nowMs);
        let hzNow = sl.hz;
        if (sl.bend) {
          const b = sl.bend, x = Math.min(1, (nowMs - b.t0) / b.ms), e = x * x * x * (x * (6 * x - 15) + 10);
          hzNow = b.from * Math.pow(b.to / b.from, e);
          if (x >= 1) { sl.hz = b.to; sl.bend = null; }
        }
        const raw = hzNow * Math.pow(2, cents / 1200) / inst.hz * 0x1000;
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
  const instCache = new Map(), instPending = new Map();
  // An engine's instruments, built a few at a time between frames so the game keeps moving (in one go the
  // N64 set froze it for about 1 s, the PS2 set for about 2 s), then kept for the page's life. A mood switch
  // builds the new set while the old chip plays on as normal, and only then swaps (so the old bed doesn't
  // freeze mid-switch and the volume keeps working). The engine's clock and cycle are set around each
  // recipe only, so the chip that's playing never sees another engine's values.
  const CHIP_RATE_OF = { n64: 25600, ps2: 48000, ps1: 44100 };
  function buildInstruments(engine) {
    const rate = CHIP_RATE_OF[engine], ikey = `${engine}|${rate}`;
    if (instCache.has(ikey)) return Promise.resolve(instCache.get(ikey));
    if (instPending.has(ikey)) return instPending.get(ikey);
    const job = (async () => {
      await loadScript(url('spu-tables.js'));
      await loadScript(url('spu-core.js'));
      if (engine === 'n64') await loadScript(url('n64-core.js'));
      const keep = () => ({ engineNow, RATE, CYCLE }), put = v => { engineNow = v.engineNow; RATE = v.RATE; CYCLE = v.CYCLE; };
      const was = keep(); put({ engineNow: engine, RATE: rate, CYCLE });
      const recipes = instruments(engine === 'n64' ? (src, o) => encOffThread(src, { ...o, rate: RATE }, true) : (src, o) => encOffThread(src, o));
      const mine = keep(); put(was);
      const set = {}; let t = performance.now();
      for (const [k, make] of Object.entries(recipes)) {
        const back = keep(); put(mine);
        try { set[k] = make(); } finally { put(back); }
        if (set[k].data && set[k].data.then) set[k].data = await set[k].data;
        if (performance.now() - t > 6) { await yieldTask(); t = performance.now(); }
      }
      const built = { set, cycle: mine.CYCLE }; instCache.set(ikey, built);
      return built;
    })();
    instPending.set(ikey, job);
    return job.finally(() => instPending.delete(ikey));
  }
  // Crystal's chord arpeggio: every 2.5 to 5 s, one of the chord's own sounding notes (above 100 Hz), raised
  // an octave or two into the 300-900 Hz range, plays as a soft glass pluck from where that voice sits,
  // walking up and down through the chord's notes. The chord itself holds as before; this makes it melodic,
  // in the same plucked voice as Crystal's friendlies. Friendlies off: no arpeggio.
  const arp = { wait: 3000, i: 0, dir: 1 };
  function bedArpTick(dt) {
    if ((arp.wait -= dt) > 0) return;
    // Rarer, lower, quieter, and never one of its last two notes again: its notes in 300-900 Hz every 2.5-5 s were
    // half of Crystal's remaining mid-high drone (2026-12-18).
    arp.wait = 4500 + Math.random() * 4000;
    if (!mix.friendlies) return;
    const notes = slots.filter(sl => sl.key && sl.level > 0.05 && sl.hz >= 100).sort((a, b) => a.hz - b.hz);
    if (notes.length < 2) return;
    if (arp.i >= notes.length) arp.i = notes.length - 1;
    const sl = notes[arp.i];
    arp.i += arp.dir; if (arp.i >= notes.length - 1 || arp.i <= 0) arp.dir = -arp.dir; arp.i = Math.max(0, Math.min(notes.length - 1, arp.i));
    let hz = sl.hz; while (hz < 300) hz *= 2; while (hz > 600) hz /= 2;
    if ((arp.last || []).some(h => Math.abs(h / hz - 1) < 0.02)) return;
    arp.last = [...(arp.last || []).slice(-1), hz];
    const sc = scape();
    play({ core: AMB, inst: 'glass', hz, x: 0.5 + sl.pan / 2, lenMs: 400, vol: 670 * mix.ambience * ambTrim() * 0.22, reverb: true, tilt: true, steady: true,
           adsr1: (sc.attack << 10) | 0xFF, adsr2: (1 << 15) | (1 << 14) | (14 << 8) | (2 << 6) | (1 << 5) | sc.release });
  }
  // After an engine restart (switching to or from Crystal) the network's memory is still here, so the chord
  // comes straight back: its voices are placed at once and rise quickly (0.6 s) for the first 4 s, instead of
  // rebuilding from silence over several seconds.
  let bedQuickUntil = 0;
  // First impression: on a fresh start (sound turned on, or remembered on load; not a mood switch's engine
  // restart) the whole bed swells in from -12 dB over 15 s on a smooth curve, so the chord arrives as one
  // gentle swell while it forms, instead of the first owner's note standing alone up front.
  let freshStartAt = -1e9;
  const startSwell = nowMs => { const x = Math.min(1, Math.max(0, (nowMs - freshStartAt) / 15000)); return 0.25 + 0.75 * x * x * (3 - 2 * x); };
  function startBed() {
    const pad = bank[AMB].pad, list = [];
    slots.forEach((sl, n) => {
      Object.assign(sl, { key: null, level: 0, target: 0, inst: 'pad', hz: 220, written: 0, keyed: true });
      list.push([V(n, 0), 0], [V(n, 2), 0], [V(n, 4), Math.round(220 / pad.hz * 0x1000)], ...SSA(n, pad.addr),
                [V(n, 8), 0x00FF], [V(n, 0xA), 0x1FC0 | (1 << 5) | 16]);
      env[n] = 0x7FFF; busyUntil[n] = Infinity; offAt[n] = Infinity;
    });
    eon[AMB] |= (1 << BED_VOICES) - 1;
    for (let n = 0; n < BED_VOICES; n++) voiceRole[n] = 1;
    regs(AMB, list.concat([...sendList(AMB), [A.KON0, (1 << BED_VOICES) - 1]]));
    bedStartedAt = chordSince = performance.now(); chord = carryChord || startChordOf(); carryChord = null; chordHold = holdFor(chord, chordSince);
    if (energy.size) { bedQuickUntil = performance.now() + 4000; sinceChord = 1000; } // a restart: re-place the chord on the first tick
    else freshStartAt = performance.now();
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
  // How loud shots are in this scape: Deep space's sit 3.2 dB up (Michael, 2026-12-30: too soft, then still too soft).
  const shotsVol = () => mix.shots * (scape().shotGain || 1);
  function launchBolt(v, lenMs, getX, x0, scale, oct) {
    play({ core: ACT, inst: 'bolt', hz: v.hz * (oct || 1) * jitterTune(), x: x0, lenMs, vol: 800 * (scale || 1) * shotsVol() * jitterLevel(), noBurst: true,
           reverb: true, prio: 2, tilt: true, follow: getX, ...HOLD });
  }
  // Gunner mode: a shot the player fired has a body under its ping, so the trigger feels like it moves something.
  // A sub hit on the chord's bass, a short thump, a mechanical kick, and a low ping on the scale. That's the call, the same for
  // every shot. A hit gets an answer HIT_MS later: the target's own note, its explosion, and the hull bursting.
  const HIT_MS = 90, SEEK_MS = 330;   // a seeker volley answers when it lands
  const GUN_GAIN = { nebula: 0.85, deep: 0.86, crystal: 0.79 };
  // The low ping's riff for each chord, as steps of the domains' scale: its root and the notes that settle on it.
  const GUN_RIFF = { home: [0, 3, 0, 1], F: [1, 4, 5, 4], D: [2, 0, 2, 3], E: [-2, -1, -2, 2] }; // A E A C, C G A G, D A D E, E G E D
  // Hold the trigger and the riff turns into a melody. After RUN_MS the gun's coil takes over and wanders through the
  // chord's own notes, its range opening up as it goes; by HOT_MS it's at its fullest. No two holds take the same path, but
  // it isn't a dice roll either: it keeps going the way it was heading, and often repeats the phrase it just played, as it
  // was or moved along the chord, which is what makes it a tune.
  const RUN_MS = 6000, HOT_MS = 26000;
  const GUN_TONES = { home: [0, 1, 3], F: [0, 1, 4], D: [0, 2, 3], E: [-2, -1, 2] }; // steps of the scale, repeating every octave (5)
  // lo and span: where it plays and how wide (at first, at its fullest). turn, leap, pass: the odds of turning around, of
  // skipping a chord note, and of stepping through a note between them. phrase and echo: how long a phrase is, and the odds
  // of hearing it again. rest: shots it lets go by.
  const GUN_FLAVOR = {
    nebula: { lo: 0, span: [4, 8], turn: 0.25, leap: 0.2, pass: 0.18, phrase: 4, echo: 0.5, rest: 0.06, vol: 950 },  // a rolling tune; later a second note between shots
    deep: { lo: 0, span: [5, 8], turn: 0.3, leap: 0.25, pass: 0.2, phrase: 4, echo: 0.6, rest: 0.1, vol: 2150 },  // a slow, dark tune, a note every other shot, over a low pulse; it opens up in steps (deepLayers)
    crystal: { lo: 1, span: [4, 8], turn: 0.2, leap: 0.3, pass: 0.12, phrase: 4, echo: 0.6, rest: 0.08, grows: true, vol: 1150 },  // a short brass tune over the laser, sparse at first; glass answers it, then falls between its notes
  };
  const mel = { at: null, twice: false, dir: 1, phrase: [], replay: [] };
  function melody(f, held) {
    const tones = GUN_TONES[chord] || GUN_TONES[startChordOf()], pcs = tones.map(t => (t + 5) % 5);
    const open = Math.min(1, (held - RUN_MS) / (HOT_MS - RUN_MS)), hi = f.lo + f.span[0] + Math.round((f.span[1] - f.span[0]) * open), notes = [];
    for (let i = f.lo; i <= hi; i++) if (pcs.includes((i + 10) % 5)) notes.push(i);
    const near = v => notes.reduce((b, x, i) => Math.abs(x - v) < Math.abs(notes[b] - v) ? i : b, 0);
    let step;
    if (mel.replay.length) {
      let i = near(mel.replay.shift());
      if (notes[i] === mel.at && mel.twice) i += i ? -1 : 1; // an echo pushed against the edge of the range would stick on one note
      step = notes[i];
    } else if (mel.at == null) step = notes[Math.floor(Math.random() * Math.min(3, notes.length))];
    else {
      const i = near(mel.at);
      const grown = f.grows ? open : 1;   // a tune that grows starts on plain steps along the chord
      if (Math.random() < f.turn) mel.dir = -mel.dir;
      if (i + mel.dir < 0 || i + mel.dir >= notes.length) mel.dir = -mel.dir;
      const to = notes[Math.max(0, Math.min(notes.length - 1, i + mel.dir * (Math.random() < f.leap * grown ? 2 : 1)))];
      step = Math.abs(to - mel.at) > 1 && Math.random() < f.pass * grown ? mel.at + mel.dir : to;
    }
    mel.twice = step === mel.at; mel.at = step; mel.phrase.push(step);
    if (mel.phrase.length >= f.phrase) {
      if (Math.random() < f.echo) { const by = [0, 0, 1, -1, 2][Math.floor(Math.random() * 5)]; mel.replay = mel.phrase.map(v => v + by); }
      mel.phrase = [];
    }
    return step;
  }
  // The body of a shot in each scape. sub: [octave over the chord's bass, ms, level], thump: [the same], kick: [speed, level].
  // Nebula's is a solid mechanical kick, Deep space's a long low push with the metal kept behind it, Crystal's a quick, tight tap under its laser.
  const GUN_BODY = {
    nebula: { sub: [2, 200, 2700], thump: [2, 260, 2000], kick: [0.9, 900] },
    deep: { sub: [2, 380, 1700], thump: [3, 420, 2100], kick: [0.9, 850] },
    crystal: { sub: [2, 150, 2500], thump: [4, 150, 1400], kick: [1.2, 420] },
  };
  // What the top two levels add on top, each scape in its own rhythm (beat: 0 to 3, over and over). Nebula's is a crisp puff
  // of air on every shot, Deep space's a low horn on the chord's root every fourth, Crystal's a scatter of ice off the beat, once a round at first.
  const GUN_AIR = {
    nebula: (x, g) => smp('hiss', 2.4, { x, vol: 420 * g, fixed: true }),
deep: (x, g, beat) => { if (beat === 0) pitched('horn', (GUN_TONES[chord] || GUN_TONES[startChordOf()])[0], { x: 1 - x, lenMs: 1100, vol: 620 * g }); },
    crystal: (x, g, beat, held) => { if (beat === 3 || (beat === 1 && held > HOT_MS / 2)) smp('shimmer', beat === 1 ? 2.2 : 2.9, { x: x + (beat - 2) * 0.12, vol: 300 * g }); },
  };
  let gunStep = 0, shotBeat = 0;
  const pitched = (inst, step, o) => smp(inst, scaleHz(step) / fxNat(inst), { ...o, fixed: true });
  // power (1 to 4) is what the player has earned: each level hits a little harder, and the top two add a blast of air.
  // The answer to a hit: the hull bursts, then one of the scape's own endings, never the same one twice running. Nebula's
  // are a wreck coming apart, Deep space's slow and heavy, Crystal's breaking glass.
  const CALL = 0.58, REPLY = { nebula: 0.26, deep: 0.55, crystal: 0.285 }, BESIDE = { nebula: 0.18, deep: 0.36, crystal: 0.17 };   // the gun; the answer; an extra ship caught beside the target
  const ENDINGS = {
    nebula: { speed: [0.7, 1.05], vol: 2600, ends: [
      () => {},
      (x, at, g) => smp('hiss', 1.7, { x, vol: 620 * g, delayMs: at + 60 }),
      (x, at, g) => smp('clunk', 1.5 + Math.random() * 0.8, { x, vol: 1000 * g, delayMs: at + 70 }),
      (x, at, g) => smp('burst', 1.6, { x: x + 0.05, vol: 1500 * g, fixed: true, delayMs: at + 110 }),
    ] },
    deep: { onBass: true, vol: 2300, ends: [
      (x, at, g) => sub({ x, oct: 1, lenMs: 380, vol: 1000 * g, decay: 12, delayMs: at + 40 }),
      (x, at, g) => pitched('coil', GUN_TONES[chord in GUN_TONES ? chord : startChordOf()][1] - 5, { x, lenMs: 1500, vol: 800 * g, delayMs: at + 140 }),
      (x, at, g) => smp('burst', bassHz() / 110, { x: 1 - x, vol: 1100 * g, fixed: true, delayMs: at + 260 }),
      (x, at, g) => pitched('coil', GUN_TONES[chord in GUN_TONES ? chord : startChordOf()][0], { x, lenMs: 1500, vol: 800 * g, delayMs: at + 100 }),
    ] },
    crystal: { speed: [1.15, 1.7], vol: 2300, ends: [
      (x, at, g) => smp('shimmer', 2.3 + Math.random() * 0.5, { x, vol: 900 * g, delayMs: at + 20 }),
      (x, at, g) => smp('burst', 2.3, { x: x + 0.05, vol: 1500 * g, fixed: true, delayMs: at + 70 }),
      (x, at, g) => [2, 1, 0].forEach((k, i) => pitched('coil', GUN_TONES[chord in GUN_TONES ? chord : startChordOf()][k] + 5, { x: x + (i - 1) * 0.04, vol: 480 * g, delayMs: at + 30 + i * 55 })),
      (x, at, g) => smp('clunk', 3.2, { x, vol: 1000 * g, delayMs: at + 60 }),
    ] },
  };
  // The ship's engine while the player flies: a soft idle that opens up with speed. It has revs of its own that ease after
  // the ship's speed, so it spools up and settles instead of jumping. The rush gets fuller and brighter as the same loop
  // comes in at faster rates, with one steady hum on the chord's bass in it: warm and forward in Nebula, a soft low whirr in Crystal
  // (a clear high note held that long gets annoying, and so does hiss), and deep and smooth in Deep space, where the engine rings out into the
  // reverb (far) as if the space around it had no end. Nothing throbs and no two voices share a
  // note, so nothing wobbles.
  // idle: the level at rest, against 1 at full speed. rush: [rate, level, how much of it is there at rest]. hum: [[wave, octave, level, how much is there at rest (all of it if left out)]].
  const MOTOR_GAIN = 0.6;   // the whole engine's level: it sits well behind the gun and the music
  const MOTOR = {
    nebula: { up: 380, down: 750, idle: 0.3, rush: [[1, 400, 0.8], [1.6, 270, 0.15], [2.4, 120, 0]], hum: [['tri', 2, 215]] },
    deep: { up: 520, down: 1000, idle: 0.33, rush: [[1, 480, 1], [1.6, 300, 0.1]], hum: [['warm', 1, 330], ['warm', 2, 260], ['warm', 4, 90]], far: true },
    crystal: { up: 320, down: 650, idle: 0.36, rush: [[1.4, 400, 0.7], [2, 250, 0.1]], hum: [['tri', 2, 260], ['tri', 4, 50]] },
  };
  const eng = { sets: [], state: null, at: -1e9, x: 0.5, revs: 0, timer: null, last: 0 };
  const motorReset = () => { eng.sets = []; eng.state = null; if (eng.timer) clearInterval(eng.timer); eng.timer = null; eng.revs = 0; };
  // Called every frame with { x, speed (0 to 1), ship } while the player flies, and with null when they don't.
  function motor(state) {
    eng.state = live() && node && mix.enemies ? state : null; eng.at = performance.now();
    if (eng.state && !eng.timer) { eng.last = eng.at; eng.x = eng.state.x; eng.timer = setInterval(motorTick, 12); }
  }
  // A long hold at zero volume; motorTick does the rest. Priority 3: nothing else may take the voice.
  function motorVoice(inst, hz, vol, rest, far) {
    const n = play({ core: ACT, inst, hz, x: eng.x, lenMs: 1e9, vol: 0, reverb: !!far, prio: 3, noBurst: true, steady: true, ...HOLD });
    return n < 0 ? [] : [{ n, g: gen[ACT][n], vol: STAGE * MOTOR_GAIN * vol, rest, was: '' }];
  }
  function motorTick() {
    const now = performance.now(), dt = Math.min(200, now - eng.last), st = now - eng.at < 400 ? eng.state : null; eng.last = now;
    if (!node) return motorReset();
    const f = MOTOR[mix.scape] || MOTOR.nebula, want = st ? Math.max(0, Math.min(1, st.speed)) : 0;
    if (st) eng.x += (st.x - eng.x) * (1 - Math.exp(-dt / 60));
    eng.revs += (want - eng.revs) * (1 - Math.exp(-dt / (want > eng.revs ? f.up : f.down)));
    // The hum follows the chord and the ship; the rush only changes with the scape.
    const rushKey = mix.scape, humKey = st ? [mix.scape, chord, st.ship].join() : '';
    for (const s of eng.sets) if (!st || s.key !== (s.hum ? humKey : rushKey)) s.out = true;
    if (st && !eng.sets.some(s => !s.out && !s.hum)) eng.sets.push({ key: rushKey, hum: false, level: 0, voices: f.rush.flatMap(([rate, vol, rest]) => motorVoice('motor', 100 * rate, vol, rest, f.far)) });
    if (st && !eng.sets.some(s => !s.out && s.hum)) {
      const cents = recFor(bank[ACT]['ping_' + st.ship] ? st.ship : 'protector').cents;
      eng.sets.push({ key: humKey, hum: true, level: 0, voices: f.hum.flatMap(([inst, oct, vol, rest = 1]) => motorVoice(inst, bassHz() * oct * Math.pow(2, cents / 1200), vol * (TIMBRE_GAIN[inst] || 1), rest, f.far)) });
    }
    const revs = smooth(eng.revs), body = f.idle + (1 - f.idle) * revs, [l, r] = pan(eng.x), list = [];
    for (const s of eng.sets) {
      s.level = Math.max(0, Math.min(1, s.level + (s.out ? -dt / 600 : dt / 600)));
      const fade = smooth(s.level);
      for (const v of s.voices) {
        if (gen[ACT][v.n] !== v.g) continue;
        const vol = v.vol * fade * mix.shots * body * (v.rest + (1 - v.rest) * revs);
        const L = Math.round(vol * l) & 0x3FFF, R = Math.round(vol * r) & 0x3FFF, key = L + ',' + R;
        if (key !== v.was) { v.was = key; list.push([V(v.n, 0), L], [V(v.n, 2), R]); }
        if (s.out && s.level === 0) {
          list.push(v.n < 16 ? [A.KOF0, 1 << v.n] : [A.KOF1, 1 << (v.n - 16)]);
          prio[ACT * 24 + v.n] = 0; offAt[ACT * 24 + v.n] = now; busyUntil[ACT * 24 + v.n] = now + 80;
        }
      }
    }
    if (list.length) regs(ACT, list);
    eng.sets = eng.sets.filter(s => !(s.out && s.level === 0));
    if (!eng.sets.length && !st) { clearInterval(eng.timer); eng.timer = null; eng.revs = 0; }
  }
  let lastEnd = -1;
  function burstAnswer(x, at) {
    const f = ENDINGS[mix.scape] || ENDINGS.nebula, g = REPLY[mix.scape] * mix.explosions * (GUN_GAIN[mix.scape] || 1) * jitterLevel();
    smp('burst', f.onBass ? bassHz() / 55 * jitterTune() : f.speed[0] + (f.speed[1] - f.speed[0]) * Math.random(), { x, vol: f.vol * g, fixed: true, delayMs: at });
    let i = Math.floor(Math.random() * f.ends.length);
    if (i === lastEnd) i = (i + 1 + Math.floor(Math.random() * (f.ends.length - 1))) % f.ends.length;
    lastEnd = i;
    f.ends[i](x, at, g);
  }
  // Deep space grows a layer at a time as the trigger stays down (open, 0 to 1), and everything it adds sits under the tune or
  // behind it, never over it: each note comes back from the far side, then again from beyond that; a huge low horn sounds the
  // chord's root; and at the end the tune gets its own shadow an octave down, over slow swells of sub.
  // The tune itself steps back as the rest joins, so a long hold gets wider, not louder.
  function deepLayers(step, open, x, vol) {
    const root = (GUN_TONES[chord] || GUN_TONES[startChordOf()])[0];
    if (open > 0.15) pitched('coil', step, { x: 0.08 + 0.84 * (deepSide ^= 1), lenMs: 1200, vol: vol * (0.2 + 0.14 * open), delayMs: 620 });
    if (open > 0.4) pitched('coil', step, { x: 0.92 - 0.84 * deepSide, lenMs: 1200, vol: vol * 0.15, delayMs: 1240 });
    if (open > 0.4 && ++deepTurn % 6 === 0) pitched('horn', root - 5, { x: 0.5, lenMs: 2600, vol: vol * 0.5 });
    if (open >= 1) {
      pitched('coil', step - 5, { x: 1 - x, lenMs: 1500, vol: vol * 0.4 });
      if (deepTurn % 6 === 3) sub({ x: 0.5, oct: 1, lenMs: 1300, vol: vol * 0.4, decay: 14 });
    }
  }
  let deepSide = 0, deepTurn = 0;
  const semi = (inst, n, o) => smp(inst, 220 * Math.pow(2, (n + fxv().shift) / 12) / fxNat(inst), { ...o, fixed: true });
  const reel = (n, fill) => { const at = Array.from({ length: n }, () => []); fill((i, ...v) => at[Math.floor(i)].push([i % 1, ...v])); return at; };
  const REELS = {
    nebula: { key: 'home', beat: 3, gain: 1.35, at: reel(103, put => {
      const b = [-5, 0, 3];
      [[b, b, b, b], [b, b, b, b], [[-4, 0, 3], [-4, 0, 3], [-4, 1, 5], [-4, 1, 5]], [[-5, -1, 5], b, [-5, 0, 2], [-7, -1, 2]], [b, b, b, b],
        [[-5, 2, 5], [-5, 2, 5], [-5, 2, 5], [-5, 2, 5]], [b, b, [-4, 0, 5], [-4, 0, 5]], [[-5, -2, 3], [-5, -2, 3], [-4, -2, 2], [-4, -2, 2]], [[-5, -2, 3], [-5, -2, 3]]]
        .forEach((bar, m) => bar.forEach((t, q) => t.forEach((n, k) => put(m * 12 + q * 3 + k, 'coil', n, k ? 0.62 : 0.75))));
      [[0, 0], [12, -2], [24, -4], [30, -7], [36, -5], [42, -5], [48, 0], [60, -5], [72, 0], [78, -7], [84, -2], [90, -2], [96, 3]].forEach(([i, n]) => put(i, 'horn', n - 12, 0.5));
      [[57, 7], [59.25, 7], [60, 7], [69, 7], [71.25, 7], [72, 7], [78, 8], [84, 7], [90, 5], [93, 10], [96, 3]].forEach(([i, n]) => { put(i, 'coil', n + 12, 0.95); put(i, 'horn', n, 0.45); });
    }) },
    deep: { key: 'E', beat: 2, gain: 0.92, at: reel(84, put => {
      const fig = [7, 6, 7, 8, 7, 6];
      for (let i = 0; i < 16; i += 0.5) put(i, 'coil', fig[(i * 2) % 6] + 12, 0.2 + i * 0.012, 170);
      for (const [from, up] of [[16, 0], [48, 1]]) {
        let i = from;
        for (const [n, len] of [[3, 4], [2, 4], [2, 2], [0, 2], [2, 2], [3, 2], [6, 4], [6, 2], [7, 2], [-2, 4], [-2, 2]]) {
          put(i, 'coil', n, 1); put(i, 'horn', n, 0.55); if (up) put(i, 'coil', n + 12, 0.5);
          i += len;
        }
        for (let k = 0; k < 3; k++) { put(i + k * 2 / 3, 'coil', -2, 0.9, 300); put(i + k * 2 / 3, 'horn', -2, 0.5); }
        for (let k = 1; k < 30; k += 2) put(from + k, 'coil', fig[k % 6] + 12, 0.16, 170);
      }
      put(80, 'coil', 3, 1); put(80, 'horn', 3, 0.6);
    }) },
    crystal: { key: 'home', beat: 4, gain: 1.18, at: reel(80, put => {
      let i = 0;
      for (const [n, len] of [[7, 4], [8, 3.5], [10, 0.25], [8, 0.25], [7, 8], [7, 4], [12, 3], [14, 1], [11, 8], [14, 4], [12, 2], [9, 2], [10, 8], [10, 4], [8, 2], [5, 2], [7, 8], [12, 4], [12, 2], [11, 2], [12, 8]]) {
        put(i, 'lead', n, 1);
        for (let k = 2; k < len; k += 2) put(i + k, 'lead', n, 0.6 - k * 0.05);
        i += len;
      }
      [[0, 0], [4, 5], [8, 0], [16, 0], [20, -4], [24, -5], [32, -5], [36, 0], [38, 2], [40, -5], [48, 3], [52, -4], [54, -2], [56, 3], [64, 0], [68, 5], [70, 7], [72, 0]].forEach(([k, n]) => put(k, 'coil', n, 0.8));
      [[8, 0, -5], [24, -5, -5], [40, -5, -7], [56, 3, 2]].forEach(([k, n, m]) => { put(k + 4, 'coil', n, 0.45); put(k + 5, 'coil', n, 0.45); put(k + 6, 'coil', n, 0.5); put(k + 7, 'coil', m, 0.5); });
    }) },
  };
  const roll = { i: null, n: 0, held: 0, last: -Infinity, next: false };
  function reelAt(held) {
    const now = performance.now(), r = REELS[mix.scape];
    if (!r || held < roll.held || held < RUN_MS || roll.scape !== mix.scape) roll.i = null;
    roll.held = held; roll.scape = mix.scape;
    if (!r || held < RUN_MS) return null;
    if (roll.i === null) {
      if (!roll.next && (held < 40000 || now - roll.last < 900000 || ++roll.n % 8 || Math.random() > 0.03)) return null;
      roll.next = false; roll.last = now; roll.i = 0;
      if (chord !== r.key) { auditionChord(r.key); roll.i = -20; }
      else chordHold = Math.max(chordHold, now - chordSince + 45000);
    }
    const i = roll.i++;
    if (i < 0) return null;
    if (i >= r.at.length) { roll.i = null; return null; }
    return { notes: r.at[i], down: i % r.beat === 0, gain: r.gain };
  }
  function gunBody(x, g, ship, power, held, gap) {
    const lvl = g * (0.95 + 0.07 * power) * shotsVol() * (GUN_GAIN[mix.scape] || 1);
    const b = GUN_BODY[mix.scape] || GUN_BODY.nebula, deep = mix.scape === 'deep', beat = shotBeat++ & 3;
    // Deep space's drum is in slow time: a full hit every fourth shot, and only a soft push under the ones between.
    const drum = deep && beat ? 0.4 : 1, snap = deep && beat ? 0.6 : 1;
    const song = reelAt(held), ease = !song ? 1 : song.down ? 0.7 : 0.3;
    const low = ease * lvl / (scape().shotGain || 1);   // the bottom of the shot, which stays put when a scape's shots are turned up
    sub({ x, oct: b.sub[0], lenMs: b.sub[1], vol: b.sub[2] * low * drum * jitterLevel(), decay: 11 });
    if (!deep || !beat) play({ core: ACT, inst: 'boom' + (gunStep % 3), hz: bassHz() * b.thump[0] * jitterTune(), x, lenMs: b.thump[1], vol: b.thump[2] * low * (deep ? 1.19 : 1) * jitterLevel(), reverb: true, prio: 2, noBurst: true, steady: true, ...HOLD });
    smp('clunk', onBass('clunk', b.kick[0]), { x, vol: b.kick[1] * lvl * snap * ease });
    if (song) {
      const full = 1.2 * song.gain * (GUN_FLAVOR[mix.scape] || GUN_FLAVOR.nebula).vol * lvl;
      for (const [late, inst, n, v, lenMs] of song.notes) semi(inst, n, { x: inst === 'horn' ? 1 - x : x, vol: full * v, delayMs: late * gap, lenMs: lenMs || 0 });
      return;
    }
    if (power > 2) GUN_AIR[mix.scape in GUN_AIR ? mix.scape : 'nebula'](x, lvl, beat, held);
    if (held >= RUN_MS) {
      const f = GUN_FLAVOR[mix.scape] || GUN_FLAVOR.nebula, full = held >= HOT_MS, open = Math.min(1, (held - RUN_MS) / (HOT_MS - RUN_MS));
      // Deep space takes its time: the tune moves on every other shot, and a low pulse on the riff fills the ones between.
      if (deep && beat & 1) { pitched('coil', (GUN_RIFF[chord] || GUN_RIFF[startChordOf()])[(gunStep++ >> 1) & 3], { x: 1 - x, lenMs: 420, vol: 1000 * lvl * jitterLevel() }); return; }
      if (Math.random() < f.rest + (f.grows ? 0.3 * (1 - open) : 0)) return;
      const note = (step, scale, delayMs) => pitched('coil', step, { x, lenMs: deep ? 1700 : 0, vol: 1.2 * f.vol * lvl * scale * jitterLevel(), delayMs });
      const first = melody(f, held);
      if (mix.scape === 'crystal') {
        const root = (GUN_RIFF[chord] || GUN_RIFF[startChordOf()])[0], glass = (step, scale, delayMs) => pitched('coil', step, { x: 1 - x, vol: f.vol * lvl * scale * jitterLevel(), delayMs });
        pitched('zap', root, { x, vol: 700 * lvl * jitterLevel() });
        pitched('lead', first, { x, vol: 1.2 * f.vol * lvl * jitterLevel() });
        if (full) { glass(melody(f, held), 0.4, gap / 3); glass(melody(f, held), 0.3, gap * 2 / 3); }
        else if (open > 0.35 && beat === 3) glass(first + 5, 0.3, gap / 2);
        return;
      }
      note(first, deep ? 1.1 - 0.25 * open : full ? 0.8 : 1, 0);
      if (deep) return deepLayers(first, open, x, 1.2 * f.vol * lvl);
      if (!full) return;
      note(melody(f, held), 0.5, gap / 2);
      return;
    }
    mel.at = null; mel.phrase = []; mel.replay = [];
    const turn = gunStep++ & 3, step = (GUN_RIFF[chord] || GUN_RIFF[startChordOf()])[turn];
    if (mix.scape === 'deep') {
      // A slow pulse from the bottom of the hull, with its octave to carry it on small speakers; the last note of each round comes back from the far side.
      pitched('coil', step, { x, lenMs: 700, vol: 1500 * lvl * jitterLevel() });
      pitched('coil', step + 5, { x, lenMs: 450, vol: 1500 * lvl * jitterLevel() });
      if (turn === 3) pitched('coil', step, { x: 1 - x, lenMs: 1300, vol: 600 * lvl, delayMs: 430 });
      return;
    }
    if (mix.scape === 'crystal') {
      // One plain note to start with, the root, and a second one closing each round. The rest of the riff comes in after a few
      // seconds, with a touch of glass on its last note.
      const riff = GUN_RIFF[chord] || GUN_RIFF[startChordOf()], full = held > 2800;
      pitched('zap', full ? step : riff[turn === 3 ? 1 : 0], { x, vol: 1500 * lvl * jitterLevel() });
      if (turn === 3 && full) pitched('coil', step + 5, { x: 1 - x, vol: 300 * lvl * jitterLevel(), delayMs: gap / 2 });
      return;
    }
    play({ core: ACT, inst: 'ping_' + ship, hz: scaleHz(step) * jitterTune(), x, lenMs: 420,
      vol: 800 * lvl * jitterLevel(), reverb: true, prio: 2, tilt: true, noBurst: true, ...HOLD });
  }
  function shot(domain, xFrac, info) {
    if (!live() || !mix.enemies || !allow('shot', 8)) return;
    const o = info || {}, ship = bank[ACT]['ping_' + o.ship] ? o.ship : 'protector', inst = 'ping_' + ship;
    if (o.gunner) {
      gunBody(xFrac, CALL, ship, o.gunner, o.held || 0, o.gap || 200);
      if (!o.miss) burstAnswer(xFrac, o.kind === 'seeker' ? SEEK_MS : HIT_MS);
    }
    if (o.miss || o.body) return;
    tapEv({ kind: 'shot', domain, shot: o.kind || 'single' });
    const v = familyVoice(domain, true, o.side || 1);
    const shipTune = Math.pow(2, recFor(ship).cents / 1200), part = o.gunner ? REPLY[mix.scape] : o.beside ? BESIDE[mix.scape] : 1;
    const fire = (delay, hz, x, scale) => {
      const note = { core: ACT, inst, hz: hz * shipTune * jitterTune(), x, lenMs: 750, delayMs: delay + (part < 1 ? HIT_MS : 0),
        vol: 1200 * shotsVol() * scale * part * jitterLevel(), reverb: true, prio: 2, tilt: true, ...HOLD };
      play(note); sparkle(note);
    };
    // Upgraded threats' shots sit a little lower (Michael, 2026-12-18): the double's two notes 14 ms apart summed
    // well over a single shot (0.8 each, now 0.55), and the beam's three (0.7, now 0.55).
    if (o.kind === 'double') { fire(0, v.hz, xFrac, 0.55); fire(14, v.hz, xFrac, 0.55); }
    // The beam's three notes sit in the same register as the scape's other shots: stepHz works from the unshifted
    // scale, so it takes the scape's enemy shift too (Deep space plays enemies an octave down; without it the
    // beam alone rang an octave above every other shot there, Michael: "a tiny bit too playful / bright").
    else if (o.kind === 'beam') [0, 2, 4].forEach((st, i) => fire(i * 9, stepHz(v, st) * Math.pow(2, scape().blockedShift / 12), xFrac + (i - 1) * 0.01, 0.55));
    else if (o.kind === 'seeker' && o.bolts && o.W) {
      // A lone bolt stands with a single shot; a volley's longer tails overlap, so each of its bolts
      // is quieter (they skip the pile-up rule; five together land about 3.5 dB over a single shot).
      const volley = Math.pow(o.bolts.length, -0.25) * (o.bolts.length > 1 ? 0.84 : 1); // volleys -1.5 dB (Michael: a teeny bit loud)
      // Bolts alternate between the target's note and its octave: same-pitch bolts launched 30 ms apart
      // partly cancel each other, which made some volleys nearly vanish in flight.
      o.bolts.forEach((bl, bi) => {
        const W = o.W, at = (b, u) => ((1 - u) * (1 - u) * b.x0 + 2 * u * (1 - u) * b.cpx + u * u * b.x1) / W;
        const getX = () => at(bl, Math.max(0, Math.min(1, (performance.now() - bl.born) / bl.dur)));
        setTimeout(() => launchBolt(v, bl.dur + 40, getX, at(bl, 0), volley * part, bi % 2 ? 2 : 1), Math.max(0, bl.born - performance.now()));
      });
    } else fire(0, v.hz, xFrac, 1);
  }
  // Drone missiles: a dart (no glide) that tracks the missile across the stereo field. Drone 1's sits
  // an octave below the target's note, drone 2's on the note itself, so the two guns are told apart
  // while both answer in key.
  function missile(domain, m, W, side, gun) {
    if (!live() || !mix.enemies || !m || !W || !allow('shot', 8)) return;
    tapEv({ kind: 'missile', domain });
    const v = familyVoice(domain, true, side || 1);
    // A homing missile lands up to 150 ms off its estimated flight time, so the dart lets go on the real
    // impact (the game marks the missile exploded); the scheduled release is only the backstop.
    const n = play({ core: ACT, inst: 'dart', hz: v.hz * (gun === 2 ? 1 : 0.5) * jitterTune(), x: m.x / W, lenMs: Math.min(1550, (m.dur || 300) + 150),
           vol: 1130 * shotsVol() * jitterLevel(), reverb: true, prio: 2, tilt: true, follow: () => m.x / W, // 950 -> 1130, +1.5 dB (Michael: the whoosh in flight)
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
    play({ core: ACT, inst: 'ping_protector', hz: v.hz * jitterTune(), x: m.x / W, lenMs: 750, vol: 1200 * 0.45 * shotsVol() * jitterLevel(),
           reverb: true, prio: 2, tilt: true, noBurst: true, follow: () => m.x / W, ...HOLD });
  }
  // A drone deploying or docking: quiet, in the home key (drone 2 a fifth above drone 1), panned live.
  function drone(event, which, getX) {
    if (!live() || !mix.enemies || !getX) return;
    const x0 = getX(), hz = 220 * (which === 2 ? 1.5 : 1);
    play({ core: ACT, inst: event === 'dock' ? 'dock' : 'deploy', hz, x: x0, lenMs: event === 'dock' ? 800 : 700,
           vol: 850 * shotsVol() * jitterLevel(), reverb: true, prio: 1, follow: getX, ...HOLD });
  }
  // mine: the player's own hit, answering after the gun (1), or a ship caught beside it (2). landed: a seeker volley just
  // arrived, so the answer is due now.
  function boom(domain, xFrac, side, mine, landed) {
    if (!live() || !mix.enemies || !allow('boom', 6)) return;
    tapEv({ kind: 'boom', domain });
    const v = familyVoice(domain, true, side || 1);
    const variant = 'boom' + Math.floor(Math.random() * 3);
    play({ core: ACT, inst: variant, hz: 110 * Math.pow(2, v.rootSemi / 12) * v.tune * jitterTune(), x: xFrac, lenMs: 1600, delayMs: mine && !landed ? HIT_MS : 0,
           vol: 2250 * mix.explosions * (BOOM_TRIM[mix.scape] || 1) * (mine ? (mine === 2 ? BESIDE : REPLY)[mix.scape] : 1) * jitterLevel(), reverb: true, prio: 2, ...HOLD });
  }

  // ── System sounds ──────────────────────────────────────────────────────
  // Warps, power down and start-up, the carrier, the gun check, a ship's comms, and the menus, as sci-fi
  // machinery: jets, charge-ups, teleport shimmer, hydraulics, relays, and computer chatter. Pitched parts sit on the
  // playing chord's bass or the domains' five notes (A C D E G), so nothing clashes with the music. Each mood has its
  // own: Deep space slower and darker, Crystal quicker and brighter, and each its own computer voice (the chip's
  // raw square on Nebula, a rounder square an octave down on Deep space, a hollow bell on Crystal). They play
  // whatever ENEMIES and FRIENDLIES are set to: they're the ship's, not the traffic's.
  const FX = {
    nebula: { soft: 'warm', bleep: 'bleep_tri', shift: 0, rel: 15, air: 1, chat: 40, verb: true, ring: 8 },
    deep: { soft: 'deep_warm', bleep: 'bleep_sine', shift: -12, rel: 17, air: 0.75, chat: 60, verb: true, ring: 11 },
    crystal: { soft: 'glass', bleep: 'bleep_bell', shift: 0, rel: 12, air: 1.2, chat: 30, verb: false, ring: 9 },
  };
  const fxv = () => FX[mix.scape] || FX.nebula;
  // Level trims, measured so each mood's warps and menu sounds land at the same loudness (Michael, 2026-12-18:
  // the warp too loud, the menus lower and the same across moods). fxGain scales every system sound while it's set.
  const WARP_GAIN = { nebula: 0.29, deep: 0.17, crystal: 0.42 }, SHIP_GAIN = { nebula: 0.5, deep: 0.4, crystal: 0.6 }, UI_GAIN = { nebula: 0.35, deep: 0.31, crystal: 0.22 };
  const CRT_TRIM = { on: { deep: 0.72, crystal: 1.4 }, off: { deep: 0.73, crystal: 2.5 } };
  let fxGain = 1;
  // Step i of the domains' scale from A3 (0 = A3, 5 = A4, -5 = A2), in the mood's register.
  const scaleHz = i => 220 * Math.pow(2, (12 * Math.floor(i / 5) + PENTA[((i % 5) + 5) % 5] + fxv().shift) / 12);
  const bassHz = () => chordSub(chord in CHORDS ? chord : startChordOf()); // 40-80 Hz
  // Envelopes in the chip's own terms: attack (higher is slower), then a hold at full level (decay null) or an
  // exponential fade while held (higher is slower), then the exponential release (higher is slower).
  const adsr = (attack, decay, release) => ({ adsr1: ((attack & 0x1F) << 10) | 0xFF,
    adsr2: decay == null ? 0x1FC0 | (1 << 5) | release : (1 << 15) | (1 << 14) | (decay << 8) | (2 << 6) | (1 << 5) | release });
  function tone(o) {
    const core = o.core ?? ACT;
    return play({ core, inst: o.inst || fxv().bleep, hz: o.hz, x: o.x ?? 0.5, lenMs: o.lenMs || 200, delayMs: o.delayMs || 0,
      vol: o.vol * fxGain, reverb: o.reverb !== false, tilt: true, steady: true, noBurst: true, prio: o.prio ?? (core === AMB ? 1 : 2),
      adsr1: o.adsr1, adsr2: o.adsr2 });
  }
  // One of the system samples at a speed (1 = as made). The noise ones also run at the mood's pace, except where
  // the timing follows an animation (fixed).
  function smp(inst, speed, o = {}) {
    const sp = speed * (FXNAT[inst] === 440 && !o.fixed ? fxv().air : 1);
    return play({ core: ACT, inst, hz: fxNat(inst) * sp, x: o.x ?? 0.5, lenMs: Math.min(o.lenMs || Infinity, fxLen(inst) * 1000 / sp + 30), delayMs: o.delayMs || 0,
      vol: o.vol * fxGain, reverb: o.reverb !== false, prio: 2, noBurst: true, steady: true, ...HOLD });
  }
  // The speed that puts a pitched sample (the buzz, the clamp) on the chord's bass, in the octave from lo to 2 lo.
  const onBass = (inst, lo) => { let sp = bassHz() / FXNAT[inst]; while (sp < lo) sp *= 2; while (sp >= lo * 2) sp /= 2; return sp; };
  // A sub hit on the chord's bass: a sine with a fast fall, felt more than heard.
  // Deep space's weight: a long low hull thoom (the chord's bass, an octave down, with the low blast under it).
  const DEEP = () => mix.scape === 'deep';
  const thoom = (x, vol, delayMs = 0) => {
    tone({ inst: 'sine', hz: bassHz(), x, lenMs: 700, delayMs, vol, ...adsr(2, 13, 14) });
    play({ core: ACT, inst: 'boom0', hz: bassHz(), x, lenMs: 1800, delayMs, vol: vol * 0.7 * fxGain, reverb: true, prio: 2, noBurst: true, steady: true, ...HOLD });
  };
  const sub = (o = {}) => tone({ inst: 'sine', hz: bassHz() * (o.oct || 2), x: o.x ?? 0.5, lenMs: o.lenMs || 160, delayMs: o.delayMs || 0, vol: o.vol || 1000, ...adsr(2, o.decay || 10, 11) });
  // Computer chatter: quick dry bleeps on the domains' notes, in a fixed pattern per seed, so each moment has its own.
  function chatter(seed, count, o = {}) {
    const v = fxv(), r = rng(seed);
    for (let k = 0; k < count; k++) {
      tone({ hz: scaleHz(8 + Math.floor((r() + 1) * 3.5)), x: (o.x ?? 0.5) + 0.12 * r(), delayMs: (o.delayMs || 0) + k * v.chat,
        lenMs: v.chat * 0.6, vol: (o.vol || 260) * (0.75 + 0.25 * r()), reverb: v.verb, ...adsr(1, 6, v.ring - 2) });
    }
  }
  // Each one follows its animation in game.js (times in ms from the moment the state changes).
  function fx(kind, o = {}) {
    if (!live() || !node || !allow('fx', 12)) return;
    const x = o.x ?? 0.5, v = fxv();
    tapEv({ kind: 'fx', fx: kind });
    fxGain = (kind === 'warpOut' || kind === 'warpIn' ? WARP_GAIN : kind === 'quote' ? {} : SHIP_GAIN)[mix.scape] || 1; fxRole = 7;
    try { fxBody(kind, o, x, v); } finally { fxGain = 1; fxRole = 0; }
  }
  function fxBody(kind, o, x, v) {
    switch (kind) {
      case 'warpOut': {
        // 0: the flash and shockwave, a jump engine firing; 120-300: the streak away, a roar tearing off, the ship
        // breaking up in a shimmer. Each mood its own: Nebula a warm thunderclap through gas; Deep space a sonar ping, then slower and huge, the
        // blast an octave down and two jets split wide; Crystal nothing tuned, glinting dust and a bright whoosh.
        const boom = (hz, vol, delayMs = 0) => play({ core: ACT, inst: 'boom1', hz, x, lenMs: 2200, delayMs, vol: vol * fxGain, reverb: true, prio: 2, noBurst: true, steady: true, ...HOLD });
        if (mix.scape === 'deep') {
          // The drive's sonar ping goes out first, into the void's echo.
          tone({ inst: 'bleep_sine', hz: scaleHz(10), x, lenMs: 120, vol: 520, ...adsr(1, 12, 14) });
          boom(bassHz(), 1800);
          sub({ x, oct: 1, lenMs: 420, vol: 1500, decay: 13 });
          smp('clunk', 0.35, { x, vol: 1000 });
          smp('hiss', 1.5, { x, vol: 700, fixed: true });
          smp('jetdown', 0.9, { x: x - 0.35, vol: 1100, delayMs: 60, fixed: true });
          smp('jetdown', 0.95, { x: x + 0.35, vol: 1100, delayMs: 85, fixed: true });
          smp('shimmer', 0.8, { x: x - 0.3, vol: 650, delayMs: 100 });
          smp('shimmer', 0.85, { x: x + 0.3, vol: 650, delayMs: 140 });
        } else if (mix.scape === 'crystal') {
          // Light through glass, nothing tuned: the ship breaks into glinting dust and a bright whoosh carries it off.
          smp('shimmer', 1.8, { x, vol: 1000 });
          smp('hiss', 3.2, { x, vol: 700, fixed: true });
          sub({ x, lenMs: 120, vol: 800 });
          smp('jetdown', 1.6, { x, vol: 1000, delayMs: 40, fixed: true });
          smp('shimmer', 2.4, { x: x - 0.2, vol: 600, delayMs: 120 });
          smp('shimmer', 2.6, { x: x + 0.2, vol: 500, delayMs: 180 });
        } else {
          boom(bassHz() * 2, 1700);
          smp('hiss', 1.8, { x, vol: 800, fixed: true });
          smp('clunk', 0.5, { x, vol: 950 });
          sub({ x, oct: 1, lenMs: 260, vol: 1500, decay: 11 });
          smp('jetdown', 1.25, { x, vol: 1250, delayMs: 60, fixed: true });
          smp('shimmer', 1.5, { x, vol: 750, delayMs: 100 });
        }
        break; }
      case 'warpIn':
        // 0-250: the streak racing in, a roar building to the arrival; 250: the ship lands; 200-475: it
        // materializes in the shimmer. Deep space lands with a deep impact, wide; Crystal's dust gathers back into a ship; Nebula with a warm chunk and the vents.
        if (mix.scape === 'deep') {
          smp('jetup', 2.4, { x: x - 0.3, vol: 950, fixed: true });
          smp('jetup', 2.3, { x: x + 0.3, vol: 950, fixed: true });
          smp('shimmer', 0.8, { x: x - 0.25, vol: 750, delayMs: 200 });
          smp('shimmer', 0.85, { x: x + 0.25, vol: 750, delayMs: 230 });
          play({ core: ACT, inst: 'boom2', hz: bassHz() * 1.5, x, lenMs: 1800, delayMs: 250, vol: 1300 * fxGain, reverb: true, prio: 2, noBurst: true, steady: true, ...HOLD });
          sub({ x, oct: 1, vol: 1300, delayMs: 250, lenMs: 300, decay: 12 });
          tone({ inst: 'bleep_sine', hz: scaleHz(10), x, lenMs: 120, vol: 420, delayMs: 260, ...adsr(1, 12, 14) });
        } else if (mix.scape === 'crystal') {
          // The whoosh racing in, then the dust gathering back into a ship.
          smp('jetup', 2.4, { x, vol: 950, fixed: true });
          smp('shimmer', 2.4, { x: x - 0.2, vol: 550, delayMs: 150 });
          smp('shimmer', 2.6, { x: x + 0.2, vol: 550, delayMs: 190 });
          sub({ x, vol: 800, lenMs: 120, delayMs: 250 });
          smp('shimmer', 1.8, { x, vol: 900, delayMs: 250 });
          smp('hiss', 2.4, { x, vol: 500, delayMs: 255, fixed: true });
        } else {
          smp('jetup', 2.4, { x, vol: 1100, fixed: true });
          smp('shimmer', 1.2, { x, vol: 900, delayMs: 200 });
          smp('clunk', 0.7, { x, vol: 1000, delayMs: 250 });
          sub({ x, vol: 1200, delayMs: 250 });
          smp('hiss', 1.6, { x, vol: 550, delayMs: 270, fixed: true });
        }
        break;
      // Each mood's ship is its own picture (see .claude/SOUND_DESIGN_LANGUAGE.md). Nebula: a small ship in a lit cloud,
      // soft and close, things breathe out in warm gas and glow. Deep space: a capital ship in the void, every event
      // landing with the hull's thoom, an octave down. Crystal: a ship made of light, quick and dry, glass ticks and
      // glinting dust, nothing heavy and nothing that hangs.
      case 'powerDown':
        // 0-800: the supply failing as the engine flickers out, the ship going dark at 800, then it settles.
        if (DEEP()) {
          smp('powerdn', 0.75, { x, vol: 1150 });
          thoom(x, 1100, 800);
          smp('hiss', 0.6, { x, vol: 500, delayMs: 840, fixed: true });
        } else if (mix.scape === 'crystal') {
          // The light going out: the supply stutters out quick and bright, a glass tick, the dust settling.
          smp('powerdn', 1.25, { x, vol: 950 });
          smp('clunk', 2.6, { x, vol: 600, delayMs: 790 });
          smp('shimmer', 1.4, { x, vol: 600, delayMs: 800 });
        } else {
          // The glow fading: the supply stutters out, and the ship breathes out a long warm sigh of gas.
          smp('powerdn', 1, { x, vol: 1000 });
          tone({ inst: 'tri', hz: bassHz() * 2, x, lenMs: 900, vol: 520, ...adsr(6, null, 15) });
          smp('hiss', 0.7, { x, vol: 600, delayMs: 800, fixed: true });
        }
        break;
      case 'carrierIn':
        // The carrier rises fast and settles slow (2.2 s): a big roar that fades as it slows, over its reactor's hum.
        if (mix.scape === 'crystal') {
          smp('jetdown', 0.6, { vol: 1000, fixed: true });
          smp('shimmer', 1.2, { vol: 600, delayMs: 300 });
          sub({ oct: 2, lenMs: 900, vol: 600, decay: 13 });
          break;
        }
        smp('jetdown', DEEP() ? 0.32 : 0.42, { vol: 1050, fixed: true });
        tone({ inst: DEEP() ? 'saw' : 'tri', hz: bassHz() * (DEEP() ? 0.5 : 2), lenMs: 2400, vol: DEEP() ? 650 : 560, ...adsr(8, null, 15) });
        sub({ oct: 1, lenMs: 2400, vol: DEEP() ? 800 : 700, decay: 15 });
        break;
      case 'dock':
        // The moment the ship reaches its bay.
        if (DEEP()) {
          // Huge clamps an octave down, each with the hull's thoom, a long pressure seal, sonar.
          smp('clunk', onBass('clunk', 0.7), { x, vol: 1400 });
          thoom(x, 1000);
          smp('clunk', onBass('clunk', 0.7) * 2 / 3, { x, vol: 1150, delayMs: 160 });
          smp('hiss', 0.6, { x, vol: 900, delayMs: 220, fixed: true });
          chatter(23, 2, { x, vol: 240, delayMs: 700 });
        } else if (mix.scape === 'crystal') {
          // Two glass ticks as the ship clicks into place, a glint sealing it, the bells answering.
          smp('clunk', 2.6, { x, vol: 1000 });
          smp('clunk', 3.2, { x, vol: 800, delayMs: 70 });
          smp('shimmer', 2, { x, vol: 750, delayMs: 100 });
          chatter(23, 2, { x, vol: 220, delayMs: 380 });
        } else {
          // A soft clunk on the chord's bass, a warm breath of gas as it seals, the computer's boops.
          smp('clunk', onBass('clunk', 0.7) * 2, { x, vol: 1100 });
          sub({ x, vol: 800, lenMs: 220 });
          smp('hiss', 0.8, { x, vol: 850, delayMs: 120, fixed: true });
          chatter(23, 2, { x, vol: 220, delayMs: 500 });
        }
        break;
      case 'startup':
        // 0-360: ignition, the engine's flare; 360-860: it flickers, relays catching; then the computer's checks;
        // 360-1800: the reactor charging, full as the ship launches.
        if (DEEP()) {
          smp('jetdown', 1.3, { x, vol: 850, fixed: true });
          thoom(x, 1000);
          smp('charge', 0.45, { x, vol: 1100, delayMs: 360 });
          [420, 610, 800].forEach((d, k) => smp('clunk', 0.9, { x, vol: 550 + k * 80, delayMs: d }));
        } else if (mix.scape === 'crystal') {
          // The light catching: a bright flare of dust, glass ticks with the flicker, a bright quick charge.
          smp('shimmer', 1.6, { x, vol: 900 });
          smp('jetdown', 2.6, { x, vol: 700, fixed: true });
          smp('charge', 0.9, { x, vol: 900, delayMs: 360 });
          [420, 610, 800].forEach((d, k) => smp('clunk', 2.8, { x, vol: 420 + k * 60, delayMs: d }));
        } else {
          // The glow coming up: a soft ignition puff, a warm hum swelling under the charge, soft relays.
          smp('hiss', 1.2, { x, vol: 700, fixed: true });
          sub({ x, vol: 800 });
          tone({ inst: 'tri', hz: bassHz() * 2, x, lenMs: 1500, delayMs: 300, vol: 480, ...adsr(11, null, 13) });
          smp('charge', 0.625, { x, vol: 950, delayMs: 360 });
          [420, 610, 800].forEach((d, k) => smp('clunk', 1.4, { x, vol: 380 + k * 50, delayMs: d }));
        }
        chatter(37, Math.max(3, Math.floor(300 / v.chat)), { x, vol: 230, delayMs: 900 });
        break;
      case 'gunUp': {
        const q = mix.scape === 'crystal' ? 0.6 : 1;   // Crystal's chimes carry further
        // Gunner mode, a level earned: the gun charges and locks in, on the chord's own notes.
        smp('charge', 1.6, { x, vol: 700 * q });
        (GUN_RIFF[chord] || GUN_RIFF.home).slice(0, 2).concat(5).forEach((st, k) => tone({ hz: scaleHz(st + 5), x, delayMs: 40 + k * 70, lenMs: 90, vol: 780 * q, ...adsr(1, 9, v.ring) }));
        smp('clunk', onBass('clunk', 1.2), { x, vol: 620 * q, delayMs: 230 });
        break; }
      case 'gunStreak': {
        // Gunner mode, hits in a row without a miss: the targeting computer locks on. Longer streaks add a brass salute
        // on the chord: two notes, then three with the low end under them.
        const run = GUN_TONES[chord] || GUN_TONES.home, at = o.delayMs || 0, q = mix.scape === 'crystal' ? 0.8 : 1;
        pitched('lock', run[0] + 5, { x, vol: 1200 * q, delayMs: at });
        if (o.n > 1) run.slice(0, o.n).forEach((st, k) => pitched('horn', st, { x: x + (k - 1) * 0.12, vol: 950 * q, delayMs: at + 200 + k * 110 }));
        if (o.n > 2) sub({ x, oct: 1, lenMs: 420, vol: 1050 * q, decay: 13, delayMs: at + 420 });
        break; }
      case 'gunSave': {
        // Gunner mode, a satellite took a mistake: a bright ping as it goes, lower with each one, and a tick of static.
        const run = GUN_TONES[chord] || GUN_TONES.home, q = mix.scape === 'crystal' ? 0.8 : 1;
        pitched('lock', run[Math.min(2, o.n || 0)] + 5, { x, vol: 850 * q, delayMs: 50 });
        smp('hiss', 2.6, { x, vol: 420 * q, delayMs: 40, fixed: true });
        break; }
      case 'gunLost': {
        // Gunner mode, the streak is over: the lock lets go, two soft notes falling and a relay dropping out.
        const run = GUN_TONES[chord] || GUN_TONES.home, q = mix.scape === 'crystal' ? 0.8 : 1;
        pitched('lock', run[1] + 5, { x, vol: 800 * q, delayMs: 70 });
        pitched('lock', run[0], { x, vol: 900 * q, delayMs: 230 });
        smp('clunk', 1.6, { x, vol: 420 * q, delayMs: 230 });
        break; }
      case 'gunBump':
        // Gunner mode, flying into one: hull on hull, a heavy clang with the enemy bursting against it.
        sub({ x, oct: 1, lenMs: 380, vol: 3200, decay: 12 });
        smp('burst', DEEP() ? bassHz() / 55 : mix.scape === 'crystal' ? 1 : 0.6, { x, vol: 2300, fixed: true });
        smp('clunk', onBass('clunk', 0.6), { x: x - 0.04, vol: 2300 });
        smp('clunk', onBass('clunk', 0.6) * 1.5, { x: x + 0.04, vol: 1300, delayMs: 55 });
        if (mix.scape === 'crystal') smp('shimmer', 1.9, { x, vol: 900, delayMs: 60 });
        else smp('clunk', onBass('clunk', 0.3), { x, vol: 1300, delayMs: 170 });
        break;
      case 'gunHurt':
        // Gunner mode, one got past: the hull takes the hit, and the gun drops a level.
        sub({ x, oct: 1, lenMs: 320, vol: 4200, decay: 12 });
        play({ core: ACT, inst: 'boom1', hz: bassHz() * 2, x, lenMs: 900, vol: 4000 * fxGain, reverb: true, prio: 2, noBurst: true, steady: true, ...HOLD });
        smp('clunk', onBass('clunk', 0.45), { x, vol: 2600 });
        [5, 3, 0].forEach((st, k) => tone({ hz: scaleHz(st), x, delayMs: 90 + k * 95, lenMs: 90, vol: 1700, ...adsr(1, 8, v.ring) }));
        break;
      case 'gunCheck': {
        // The gun check: the ship's own shot, quiet, on A and then E ("check, check").
        const inst = bank[ACT]['ping_' + o.ship] ? 'ping_' + o.ship : 'ping_protector';
        play({ core: ACT, inst, hz: scaleHz(o.n ? 3 : 0) * 2, x, lenMs: 600, vol: 520 * fxGain, reverb: true, prio: 2, noBurst: true, steady: true, tilt: true, ...HOLD });
        break; }
      case 'launch':
        // 0-550: the launch plume, blasting and fading.
        if (DEEP()) {
          smp('clunk', 0.8, { x, vol: 600 });
          smp('hiss', 0.7, { x, vol: 1000, delayMs: 20, fixed: true });
          smp('jetdown', 1.05, { x, vol: 1250, fixed: true });
          thoom(x, 1100);
          play({ core: ACT, inst: 'boom0', hz: bassHz() * 1.5, x, lenMs: 1600, vol: 1000 * fxGain, reverb: true, prio: 2, noBurst: true, steady: true, ...HOLD });
        } else if (mix.scape === 'crystal') {
          // A glass tick lets go, the bright whoosh, a trail of glinting dust.
          smp('clunk', 2.6, { x, vol: 600 });
          smp('jetdown', 1.9, { x, vol: 1150, fixed: true });
          sub({ x, vol: 800, lenMs: 120 });
          smp('shimmer', 2.2, { x, vol: 700, delayMs: 60 });
        } else {
          // The clamps let go softly, a big warm puff of gas, the thrust blooming out.
          smp('clunk', 1.3, { x, vol: 550 });
          smp('hiss', 0.9, { x, vol: 1000, delayMs: 20, fixed: true });
          smp('jetdown', 1.5, { x, vol: 1150, fixed: true });
          sub({ x, vol: 1000, lenMs: 220 });
        }
        break;
      case 'carrierOut':
        // The carrier drops away faster and faster (1.8 s): a roar building as it goes, cut as it leaves the screen.
        smp('jetup', DEEP() ? 0.42 : mix.scape === 'crystal' ? 0.7 : 0.55, { vol: 850, fixed: true });
        tone({ inst: DEEP() ? 'saw' : 'tri', hz: bassHz() * (DEEP() ? 0.5 : 2), lenMs: 250, vol: 620, ...adsr(9, null, 16) });
        break;
      case 'quote':
        // A ship talking: a radio's ksh, three dry blips in the mood's computer voice, and the ksh again as the key lets go.
        smp('hiss', 2.2, { x, vol: 320, reverb: false });
        [10, 8, 10].forEach((st, k) => tone({ hz: scaleHz(st), x, delayMs: 60 + k * 65, lenMs: 35, vol: 260, reverb: false, ...adsr(2, 8, 9) }));
        if (DEEP()) [10, 8, 10].forEach((st, k) => tone({ hz: scaleHz(st), x: 1 - x, delayMs: 300 + k * 65, lenMs: 35, vol: 100, ...adsr(2, 8, 12) }));
        smp('hiss', 2.6, { x, vol: 220, reverb: false, delayMs: 270 });
        break;
    }
  }
  // The menus, windows, and list updates: the computer's own bleeps, short and dry. Open steps up, close steps down,
  // on jumps up, off comes down, a tick is one tiny blip, saving a ship runs a little chatter before the confirm.
  // A list update starts with chatter and a relay, ticks over while it works, and confirms with a shimmer when done.
  // FX in the SETTINGS window turns these off; the ship's own sounds stay.
  const UI_FIGURES = { open: [[13, 1], [15, 0.8]], close: [[15, 0.9], [13, 0.7]], on: [[13, 1], [18, 0.8]], off: [[18, 0.8], [13, 0.7]],
                       save: [[13, 1], [15, 0.9], [18, 0.85]], tick: [[17, 0.3]], tap: [[15, 0.75]],
                       listStart: [[10, 0.7], [13, 0.8]], listWork: [[13, 0.5]], listDone: [[13, 1], [15, 0.9], [18, 1]], listFail: [[15, 0.8], [11, 0.7]],
                       scanStart: [[10, 0.8]], scanDone: [[13, 0.9], [17, 1]], scanFail: [[15, 0.8], [11, 0.7]] };
  let lastUi = -1e9, lastTick = -1e9;
  function ui(kind, o = {}) {
    if (!live() || !node || mix.ui === false) return;
    // A tick never doubles up with anything; the others only skip a repeat of their own kind (a menu closing as the window it opened appears).
    const now = performance.now();
    if (kind === 'tick' ? now - Math.max(lastUi, lastTick) < 120 : now - lastUi < 120) return;
    if (!allow('ui', 10)) return;
    if (kind === 'tick') lastTick = now; else lastUi = now;
    const v = fxv(), fig = UI_FIGURES[kind] || UI_FIGURES.tap;
    let lead = o.delayMs || 0;
    tapEv({ kind: 'ui', ui: kind });
    fxGain = UI_GAIN[mix.scape] || 1; fxRole = 7;
    try { uiBody(kind, v, fig, lead); } finally { fxGain = 1; fxRole = 0; }
  }
  function uiBody(kind, v, fig, lead) {
    // The CRT filter, timed to its flash (game.css crt-power-on 460 ms, crt-power-off 420 ms). On: the set's relay
    // thunks, static crackles across the glass, and the degauss hum swells and dies as the picture blooms. Off: the
    // picture collapses with a zip of static and a small pop as the dot goes out.
    if (kind === 'crtOn') {
      fxGain *= CRT_TRIM.on[mix.scape] || 1;
      smp('clunk', 0.9, { vol: 700 });
      smp('hiss', 1.3, { vol: 520, delayMs: 20, fixed: true });
      smp('shimmer', 2, { vol: 330, delayMs: 40 });
      tone({ inst: 'saw', hz: bassHz() * 2, lenMs: 380, vol: 430, delayMs: 30, ...adsr(6, 11, 12) });
      return;
    }
    if (kind === 'crtOff') {
      fxGain *= CRT_TRIM.off[mix.scape] || 1;
      smp('hiss', 3, { vol: 1050, fixed: true });
      sub({ lenMs: 90, vol: 1050, delayMs: 380, decay: 8 });
      tone({ hz: scaleHz(15), delayMs: 380, lenMs: 25, vol: 340, reverb: false, ...adsr(1, 6, 6) });
      return;
    }
    if (kind === 'save') { chatter(53, 4, { vol: 200 }); lead = 4 * v.chat; }
    if (kind === 'listStart') { chatter(59, 4, { vol: 200 }); smp('clunk', 1.8, { vol: 380, delayMs: 4 * v.chat }); lead = 5 * v.chat; }
    if (kind === 'listDone') smp('shimmer', 1.6, { vol: 520, delayMs: 2 * v.chat });
    // A ship scan (scan.js, at least 450 ms before the readout): the computer pings the ship, then reads it as chatter
    // over the mood's sensor texture: Nebula a soft breath through the gas, Deep space the sonar (its echo comes from
    // the figure below), Crystal a sweep of glinting dust. The readout lands with a confirm.
    if (kind === 'scanStart') {
      chatter(61, Math.max(4, Math.floor(380 / v.chat)), { vol: 190, delayMs: v.chat * 1.5 });
      if (mix.scape === 'nebula') smp('hiss', 1.6, { vol: 380, delayMs: 30, fixed: true });
      if (mix.scape === 'crystal') smp('shimmer', 2.4, { vol: 420, delayMs: 30 });
    }
    if (kind === 'scanDone' && mix.scape !== 'deep') smp('shimmer', mix.scape === 'crystal' ? 2.2 : 1.6, { vol: 300, delayMs: v.chat });
    // The arrow touching bottom: a soft tap of the clamp under the blip.
    if (kind === 'listWork' && DEEP()) smp('clunk', 2.2, { vol: 260, delayMs: lead });
    const len = kind === 'tick' ? 18 : v.chat * 0.75;
    // The same figure in each mood's own material. Nebula: a low round boop that swells in, over a padded thump, with a
    // breath of gas on anything bigger than a tick. Crystal: a struck glass tick with the bell only as the glint on top.
    // Deep space: the sonar's sine.
    fig.forEach(([st, g], k) => {
      const at = lead + k * v.chat * 1.1, soft = g * (kind === 'tick' ? (mix.scape === 'nebula' ? 0.5 : 0.95) : kind === 'listWork' ? 1.4 : 1);
      if (mix.scape === 'nebula') {
        tone({ hz: scaleHz(st - 6), delayMs: at, lenMs: len + 22, vol: 195 * soft, ...adsr(8, 9, 10) });
        smp('clunk', 0.8, { vol: 72 * soft, delayMs: at });
      } else if (mix.scape === 'crystal') {
        smp('clunk', 3.7, { vol: 250 * soft, delayMs: at, reverb: false });
        tone({ hz: scaleHz(st), delayMs: at, lenMs: 12, vol: 480 * soft, reverb: false, ...adsr(1, 5, 7) });
      } else tone({ hz: scaleHz(st), delayMs: at, lenMs: len, vol: 450 * g, reverb: v.verb, ...adsr(1, 7, v.ring) });
    });
    if (mix.scape === 'nebula' && kind !== 'tick' && kind !== 'listWork') smp('hiss', 0.7, { vol: 95, delayMs: lead });
    if (mix.scape === 'crystal' && kind !== 'tick' && kind !== 'listWork') smp('shimmer', 2.6, { vol: 160, delayMs: lead + 20 });
    // Deep space: the sonar's ping comes back off the hull (the figure again, softer, from the other side), and
    // anything bigger than a tick lands with a low body under it.
    if (DEEP() && kind !== 'tick') {
      fig.forEach(([st, g], k) => tone({ hz: scaleHz(st), x: 0.2, delayMs: lead + 240 + k * v.chat * 1.1, lenMs: len, vol: 170 * g, ...adsr(1, 7, v.ring + 1) }));
      sub({ oct: 2, lenMs: 120, vol: 700, delayMs: lead, decay: 12 });
    }
  }
  function setMenuSounds(v) { mix.ui = !!v; saveMix(); }


  // ── Start, stop, and the SETTINGS window's controls ─────────────────────
  let reviveHooked = false, revive = () => {};
  // The chip in a plain worker (spu-worker.js), for a page with no AudioWorklet. It hands over finished blocks, and
  // each is booked to start exactly where the last one ends. LEAD is how much sound is booked ahead; a page too busy
  // to keep that up books more.
  const BLOCK = 512;
  function workerNode(c, options) {
    return new Promise((ready, failed) => {
      const worker = new Worker(url('spu-worker.js')), out = c.createGain(), held = [], rate = c.sampleRate;
      let handler, said = false, next = 0, asked = 0;
      const port = {
        postMessage: m => worker.postMessage({ m }),
        get onmessage() { return handler; },
        set onmessage(f) { handler = f; if (f) for (const m of held.splice(0)) f({ data: m }); },
      };
      const made = { port, lead: 0.08, late: 0, connect: to => out.connect(to) };
      const booked = () => Math.max(0, next / rate - c.currentTime) + asked * BLOCK / rate;
      const pump = () => { if (c.state !== 'closed') while (booked() < made.lead) { asked++; worker.postMessage({ pull: BLOCK }); } };
      worker.onmessage = e => {
        const d = e.data;
        if (d.m) {
          if (handler) handler({ data: d.m }); else if (handler === undefined) held.push(d.m);
          if (!said) { said = true; ready(made); pump(); }
          return;
        }
        asked--;
        if (c.state === 'closed') return;
        if (next < (c.currentTime + 0.004) * rate) {
          if (next) { made.late++; made.lead = Math.min(0.3, made.lead * 1.4); }
          next = Math.ceil((c.currentTime + 0.02) * rate);
        }
        const buf = c.createBuffer(2, BLOCK, rate), src = c.createBufferSource();
        buf.copyToChannel(d.L, 0); buf.copyToChannel(d.R, 1);
        src.buffer = buf; src.connect(out);
        src.onended = () => { src.disconnect(); pump(); };
        src.start(next / rate); next += BLOCK;
        pump();
      };
      worker.onerror = err => { worker.terminate(); failed(new Error('sound worker: ' + (err.message || 'could not load'))); };
      const close = c.close.bind(c);
      c.close = () => { worker.terminate(); return close(); };
      worker.postMessage({ start: { rate, options } });
    });
  }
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
    // Not during a mood switch: the old chip is still playing then, and opening and closing a throwaway context
    // beside it can glitch the output (Michael heard a pop going Crystal to Nebula, 2026-12-04). The device
    // rate found when sound came on still holds.
    if (!(switching && audioPath.device)) try { const probe = new AudioContext(); audioPath.device = probe.sampleRate; await probe.close(); } catch {}
    const want = mix.rate === 'auto' ? (audioPath.device || 44100) : +mix.rate;
    try { ctx = new AudioContext({ sampleRate: want, latencyHint: 'balanced' }); } catch { ctx = new AudioContext(); }
    audioPath.context = ctx.sampleRate;
    if (!audioPath.device) audioPath.device = ctx.sampleRate;
    // N64 instruments are made at 25.6 kHz (a touch brighter than the 22.05 kHz typical of cartridge banks,
    // so enemy pops read N64 without being too on the nose), with 128-sample cycles (about 200 Hz).
    if (engineNow === 'n64') { audioPath.chip = window.PhN64.aiRate(window.PhN64.GAMES[n64Game()].rate); RATE = 25600; }
    // Each console at its own clock (Michael, 2026-12-01): the PS1 always at 44.1 kHz, the PS2 always at 48 kHz, as
    // the hardware runs, so reverb delays and every timing are the console's own. A device at another rate gets the
    // worklet's Kaiser converter (images 146 dB or more down, flat to 20 kHz); a matching device gets nothing.
    else RATE = audioPath.chip = engineNow === 'ps2' ? 48000 : 44100;
    audioPath.latencyMs = Math.round(((ctx.baseLatency || 0) + (ctx.outputLatency || 0)) * 1000);
    const options = { cores: CORES, chipRate: audioPath.chip, engine: engineNow, bass: BASS_DB[mix.scape] || 0, mono: ctx.destination.maxChannelCount === 1 };
    const worklet = !!ctx.audioWorklet && typeof AudioWorkletNode === 'function';
    if (worklet) {
      for (const f of ['spu-tables.js', 'spu-core.js', ...(engineNow === 'n64' ? ['n64-core.js'] : []), 'spu-worklet.js']) await ctx.audioWorklet.addModule(url(f));
      node = new AudioWorkletNode(ctx, 'ph-spu', { numberOfInputs: 0, outputChannelCount: [2], processorOptions: options });
    } else node = await workerNode(ctx, options);
    stage = ctx.createGain(); stage.gain.value = CHIP_TRIM;
    // No compressor (one pumped, audibly). Levels are set by the mix itself; the last stage is our output guard, a
    // -1 dBTP safety ceiling that is bit-transparent until a true peak would cross it (measured peaks stay far below).
    // It replaced the browser's DynamicsCompressor, which (measured, offline) added +0.57 dB and 6 ms of delay.
    master = ctx.createGain();
    if (fadingIn) master.gain.value = 0;
    if (worklet) {
      guard = new AudioWorkletNode(ctx, 'ph-guard', { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [2], channelCount: 2, channelCountMode: 'explicit' });
      guard.port.onmessage = e => { if (e.data.op === 'guard') { guardSeen.tp = Math.max(guardSeen.tp, e.data.tp); guardSeen.red = Math.min(guardSeen.red, e.data.red); guardSeen.now = e.data.red; } };
    } else {
      // Without a worklet: untouched up to the same ceiling, and flat above it.
      const top = Math.pow(10, -1.2 / 20);
      guard = ctx.createWaveShaper();
      guard.curve = Float32Array.from({ length: 4097 }, (_, k) => Math.max(-top, Math.min(top, k / 2048 - 1)));
    }
    node.connect(stage); stage.connect(master); master.connect(guard);
    // The output, stereo or summed to mono (a listening check: what a mono speaker or phone plays). The mono path
    // is a one-channel node, which the browser fills with (left + right) / 2 and the speakers get on both sides;
    // switching crossfades the two paths over about 50 ms. The meters and the recorder see the stereo mix.
    stereoOut = ctx.createGain(); monoOut = ctx.createGain();
    monoOut.channelCount = 1; monoOut.channelCountMode = 'explicit'; monoOut.channelInterpretation = 'speakers';
    // A device that reports one output channel plays mono; anything else gets the stereo mix (built to sum cleanly).
    mix.mono = ctx.destination.maxChannelCount === 1;
    stereoOut.gain.value = mix.mono ? 0 : 1; monoOut.gain.value = mix.mono ? 1 : 0;
    guard.connect(stereoOut); guard.connect(monoOut); stereoOut.connect(ctx.destination); monoOut.connect(ctx.destination);
    // Status arrives 50 times a second on the audio thread's own clock, which keeps running when the
    // tab is hidden (browser timers don't), so the chord keeps evolving and fading correctly.
    node.port.onmessage = e => {
      const m = e.data;
      if (m.op === 'hello') {
        workletVersion = m.version || 0;
        if (workletVersion !== WORKLET_VERSION) { failed = 'stale'; console.warn('SPU: worklet version', workletVersion, 'expected', WORKLET_VERSION); }
      }
      else if (m.op === 'status') { env.set(m.env); if (bedRunning) bedTick(Math.min(2000, m.dt || 20)); if (TAP) tapStatus(m, m.dt || 20); }
      else if (m.op === 'error') console.warn('SPU:', m.message);
    };
    // Encoded instruments are kept per engine and rate: encoding the N64 set took about 0.9 s on the main
    // thread, so switching back to an engine already used skips it.
    const built = await buildInstruments(engineNow);
    CYCLE = built.cycle;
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
    // Phones interrupt audio (lock screen, a call, another app playing). When the page is back, pick
    // up where it left off; if the browser wants a tap first, the next tap anywhere resumes it.
    revive = () => { if (on && ctx && ctx.state !== 'running' && ctx.state !== 'closed') ctx.resume().catch(() => {}); };
    ctx.onstatechange = () => { if (!document.hidden) revive(); };
    if (!reviveHooked) {
      reviveHooked = true;
      document.addEventListener('visibilitychange', () => { if (!document.hidden) revive(); });
      // Caught on the way in, so a tap inside a window that keeps its clicks to itself counts too. Phones count a
      // touch when it ends, and a key works as well.
      for (const ev of ['pointerdown', 'pointerup', 'touchend', 'click', 'keydown']) window.addEventListener(ev, () => revive(), { capture: true, passive: true });
    }
    room[0] = room[1] = null;
    applyMix();
    startBed();
  }

  // Rebuild everything at a new rate (from the Mix panel), keeping sound on if it was.
  // An engine change (Crystal to or from N64 processing, or a different N64 game's output rate) rebuilds
  // the audio: fade out over about 150 ms first, so the switch is a quick dip, not a cut.
  // Switching scapes swaps the whole chip. The old one keeps playing while the new one is built, then
  // they cross over equal-power (sine in, cosine out) over XFADE_S, so the level never dips or bumps,
  // and the old chip is closed once it's silent. Switches queue, so fast clicking stays clean.
  const XFADE_S = 1.8;
  let fadingIn = false, switchQueue = Promise.resolve();
  const fadingOut = new Set();
  const curve = (from, to, shape) => Float32Array.from({ length: 64 }, (_, i) => from + (to - from) * shape(i / 63));
  // Where each level is on its way to, worked out here: Firefox reports the last value set, not where a fade has got to.
  const paths = new WeakMap();
  function holdNow(g, t) {
    const path = paths.get(g), v = path ? path(t) : g.value;
    g.cancelScheduledValues(0); g.setValueAtTime(v, t);
    return v;
  }
  function glideTo(g, c, shape, to, secs = XFADE_S) {
    const t = c.currentTime, v = holdNow(g, t), t0 = t + 0.005;
    g.setValueAtTime(v, t0);
    // Short ramps, not setValueCurveAtTime: Firefox can't cut one of those short once it has begun.
    curve(v, to, shape).forEach((x, i) => { if (i) g.linearRampToValueAtTime(x, t0 + secs * i / 63); });
    paths.set(g, at => v + (to - v) * shape(Math.max(0, Math.min(1, (at - t0) / secs))));
  }
  function easeTo(g, c, to, tau) {
    const t = c.currentTime, v = holdNow(g, t), t0 = t + 0.005;
    g.setTargetAtTime(to, t0, tau);
    paths.set(g, at => to + (v - to) * Math.exp(-Math.max(0, at - t0) / tau));
  }
  // Everything slow (building a chip, swapping it) goes through one line, so quick clicks can't build two at once.
  // `wanted` is what the switch says right now; each step looks at it again after a wait.
  let wanted = false, swapOld = null, fadeSeq = 0;
  const line = job => { const run = switchQueue.then(job); switchQueue = run.catch(() => {}); return run; };
  async function settled() { let q; do { q = switchQueue; await q; } while (q !== switchQueue); }
  function forget() {
    bedRunning = false;
    ctx = null; node = null; guard = null; master = null; chainOn = false;
    env.fill(0); busyUntil.fill(0); offAt.fill(0); prio.fill(0);
    non[0] = non[1] = eon[0] = eon[1] = 0; motorReset();
  }
  // Build the chip. If any part fails, nothing half-built stays behind, so the next try starts clean.
  async function assemble() {
    try { await start(); }
    catch (err) { const c = ctx; forget(); if (c) c.close().catch(() => {}); throw err; }
  }
  // Let the audio run, and fade in once it does: right away, or at the tap the browser is waiting for.
  function wake() {
    const c = ctx;
    on = true;
    c.resume().catch(() => {}).then(() => {
      if (c !== ctx || !on || c.state !== 'running') return;
      const n = ++fadeSeq;
      fadingIn = true;
      glideTo(master.gain, c, x => Math.sin(x * Math.PI / 2), masterTarget(), FADE_ON_S);
      setTimeout(() => { if (n === fadeSeq && c === ctx && on) { fadingIn = false; applyMix('master'); } }, FADE_ON_S * 1000 + 50);
    });
  }
  function restartSmooth() {
    return line(async () => {
      if (!ctx) return; // nothing built: the next start uses the new mood
      if (wanted && on && ctx.state === 'running') {
        // The new mood's instruments first, with the old mood still playing as normal.
        try { await buildInstruments(ENGINE()); } catch (err) { console.warn('SPU: instruments', err); }
      }
      if (ENGINE() === engineNow) { applyMix(); return; } // switched back meanwhile: nothing to swap
      if (!wanted || !on || ctx.state !== 'running') return restart();
      const old = swapOld = { ctx, node, master };
      carryChord = chord; // the new chip starts on the chord that's playing
      switching = true;
      old.node.port.onmessage = null; // the new chip's status drives the bed and the lights from here
      fadingIn = true;
      forget();
      try {
        await assemble();
        await Promise.race([ctx.resume().catch(() => {}), new Promise(r => setTimeout(r, 3000))]);
        if (!wanted) await ctx.suspend(); // turned off meanwhile: the old one has faded, this one waits
        else {
          fadeSeq++;
          glideTo(master.gain, ctx, x => Math.sin(x * Math.PI / 2), masterTarget());
          glideTo(old.master.gain, old.ctx, x => 1 - Math.cos(x * Math.PI / 2), 0);
          const n = fadeSeq;
          setTimeout(() => { if (n === fadeSeq && on) { fadingIn = false; applyMix('master'); } }, XFADE_S * 1000 + 50);
          // Then the chord moves to the new mood's own, a moment after the chips have crossed over.
          const seq = ++chordMoveSeq;
          setTimeout(() => { if (seq === chordMoveSeq && on && bedRunning) moveToStartChord(); }, XFADE_S * 1000 + 800);
        }
      } catch (err) {
        console.warn('SPU: scape switch failed', err);
        failed = 'error'; on = false;
      } finally { switching = false; swapOld = null; }
      fadingOut.add(old.ctx);
      setTimeout(() => { fadingOut.delete(old.ctx); old.ctx.close().catch(() => {}); }, XFADE_S * 1000 + 300);
    });
  }
  async function restart() {
    const c = ctx;
    forget();
    if (c) await c.close().catch(() => {});
    if (!wanted) return;
    fadingIn = true;
    try { await assemble(); } catch (err) { failed = 'error'; on = false; console.warn('Sound could not start:', err); return; }
    if (wanted) wake();
  }

  // On or off. Starting needs a click or tap somewhere in the page's history (the browser's rule);
  // without one the audio waits, and the next tap anywhere starts it (see revive above).
  // Turning sound on or off fades (in 0.8 s, out 0.6 s) instead of cutting. Flipping it again mid-fade
  // turns the fade around from wherever it is.
  const FADE_ON_S = 0.8, FADE_OFF_S = 0.6;
  let starting = false, failed = '', onSeq = 0;
  async function setOn(v) {
    const seq = ++onSeq;
    wanted = !!v;
    if (failed !== 'stale') failed = '';
    try {
      if (v) {
        starting = !ctx || !on;
        await line(async () => { if (wanted && !ctx) { fadingIn = true; await assemble(); } });
        await settled();
        if (seq !== onSeq || !ctx) return;
        if (ctx.state !== 'running') { fadingIn = true; paths.set(master.gain, () => 0); holdNow(master.gain, ctx.currentTime); }
        wake();
        starting = false;
      } else {
        on = false; starting = false; fadingIn = true; fadeSeq++;
        const sounding = switching ? swapOld : { ctx, master };
        if (sounding && sounding.ctx && sounding.master) glideTo(sounding.master.gain, sounding.ctx, x => 1 - Math.cos(x * Math.PI / 2), 0, FADE_OFF_S);
        await new Promise(r => setTimeout(r, FADE_OFF_S * 1000 + 40));
        if (seq === onSeq) for (const c of fadingOut) c.suspend().catch(() => {});
        await settled();
        if (seq === onSeq && ctx) await ctx.suspend();
      }
    } catch (err) {
      if (seq === onSeq) { failed = 'error'; on = false; starting = false; }
      console.warn('Sound could not start:', err);
    }
  }
  // 'waiting' means the browser is holding audio until a tap. A mood switch (no chip for a moment, or a new one
  // still starting) is not that, so it reads as on.
  let switching = false;
  const state = () => failed ? failed : starting ? 'starting' : !on ? 'off' : switching || (ctx && ctx.state === 'running') ? 'on' : 'waiting';
  // Volume only ever cuts: 0 dB is the measured level, lower is quieter, nothing goes above it.
  function setVolume(db) { volDb = Math.max(-60, Math.min(0, +db || 0)); applyMix('master'); }
  function setPlays(enemies, friendlies) {
    const cut = mix.friendlies && !friendlies;
    mix.enemies = !!enemies; mix.friendlies = !!friendlies; saveMix(); applyMix('mode');
    // Friendlies off: their notes still ringing get a quicker release (Deep space's long swells took
    // many seconds otherwise). The chip reads the release rate every step, so this bends the fade in place.
    if (cut && node) for (let n = 0; n < 24; n++) {
      const i = AMB * 24 + n;
      if (voiceRole[i] !== 3 || env[i] <= 0) continue;
      regs(AMB, [[V(n, 0xA), (1 << 15) | (1 << 14) | (14 << 8) | (1 << 5) | 14], n < 16 ? [A.KOF0, 1 << n] : [A.KOF1, 1 << (n - 16)]]);
    }
  }
  // What the chip is doing right now, for the SETTINGS window's live view: each voice's envelope level
  // (from the audio thread's 50-a-second status, so reading it costs nothing) and a line of real facts.
  const ROOM_NAMES = { room: 'Room', studio_small: 'Small studio', studio_medium: 'Medium studio', studio_large: 'Large studio',
                       hall: 'Hall', half_echo: 'Half echo', space_echo: 'Space echo' };
  function chipView() {
    const kb = b => Math.round(b / 1024);
    const hw = engineNow === 'n64' ? 'N64 RSP' : engineNow === 'ps2' ? 'PS2 SPU2, 2 cores' : '2 \u00d7 PS1 SPU';
    const rows = engineNow === 'ps2' ? ['CORE 0', 'CORE 1'] : engineNow === 'n64' ? ['RSP', ''] : ['SPU 1', 'SPU 2'];
    const verb = engineNow === 'n64' ? 'game reverb' : (ROOM_NAMES[mix.actionRoom] || 'reverb') + ' reverb';
    const ram = engineNow === 'ps2' ? `samples ${kb(ramUsed[AMB] - PS2_SAMPLES)} / ${kb(PS2_SAMPLE_END - PS2_SAMPLES)} KB`
              : engineNow === 'n64' ? `samples ${kb(Math.max(ramUsed[AMB], ramUsed[ACT]))} / 512 KB`
              : `samples ${kb(Math.max(ramUsed[AMB], ramUsed[ACT]) - 0x1010)} / ${kb(0x80000 - 0xF6C0 - 0x1010)} KB`;
    const rate = audioPath.chip ? `${+(audioPath.chip / 1000).toFixed(1)} kHz` : '';
    // The spec sheet the settings window shows under the lights: label, value.
    const room = engineNow === 'n64' ? `${N64_NAMES[n64Game()]}` : ROOM_NAMES[mix.actionRoom] || '';
    const out = audioPath.context ? `${+(audioPath.context / 1000).toFixed(1)} kHz${audioPath.latencyMs ? ` \u00b7 ${audioPath.latencyMs} ms` : ''}` : '';
    const spec = ctx ? [['CHORD', CHORD_NAMES[chord] || ''], ['CHIP', hw], ['REVERB', room], ['CLOCK', rate], ['SAMPLES', ram.replace('samples ', '')], ['OUTPUT', out]].filter(r => r[1]) : [];
    return { env, roles: voiceRole, rows, voices: 24, chord: CHORD_NAMES[chord] || '', facts: ctx ? [hw, verb, rate, ram].filter(Boolean).join(' \u00b7 ') : '', spec };
  }

  // debug(): a snapshot for checking the preview live (worklet version, sounding voices per core).
  const switchLog = []; // recent scape switches, for the recorder's notes
  function setScape(name) {
    if (!SCAPES[name]) return Object.keys(SCAPES);
    switchLog.push({ at: performance.now(), from: mix.scape, to: name }); if (switchLog.length > 10) switchLog.shift();
    mix = { ...mix, ...SCAPES[name].mix, scape: name }; DEFAULTS = defaultsFor(name);
    saveMix();
    if (engineNow && ENGINE() !== engineNow) restartSmooth(); else applyMix();
    return name;
  }
  const debug = () => ({ path: !node ? null : node.lead ? 'worker' : 'worklet', late: node && node.late || 0, gain: master ? (paths.get(master.gain) || (() => master.gain.value))(ctx.currentTime) : null, ctxState: ctx && ctx.state, slotKeys: slots.map(sl => sl.key ? `${sl.key} ${sl.level.toFixed(3)}/${sl.target.toFixed(3)}` : '-'), engine: engineNow, ctxUp: !!ctx, bedRunning, bedAgeS: bedRunning ? +((performance.now() - bedStartedAt) / 1000).toFixed(2) : null, guard: { reductionDb: +(20 * Math.log10(guardSeen.now ?? 1)).toFixed(2), truePeakDb: guardSeen.tp > 0 ? +(20 * Math.log10(guardSeen.tp)).toFixed(2) : null }, clamped, bends, voicing, scape: mix.scape, workletVersion, expected: WORKLET_VERSION, assetV: ASSET_V, chord, lead, chordAgeS: Math.round((performance.now() - chordSince) / 1000), slots: slots.map(sl => sl.key ? `${sl.key.replace(/^[^#]*/, '')} ${Math.round(sl.hz)}Hz ${sl.level.toFixed(2)}/${sl.target.toFixed(2)}` : '-'), latencyMs: ctx ? Math.round(((ctx.baseLatency || 0) + (ctx.outputLatency || 0)) * 1000) : null, aheadMs: Math.round(ahead()), dropouts: ctx && ctx.playoutStats ? ctx.playoutStats.fallbackFramesEvents : 'n/a',
    sounding: [0, 1].map(c => Array.from(env.slice(c * 24, c * 24 + 24)).filter(v => v > 0).length) });
  // How far ahead the game should start sounds it can see coming: the output's latency (Bluetooth
  // headphones report 150-250 ms here), so the sound reaches the ears with the picture. Where the
  // browser doesn't report it, 0, and timing is as before.
  function ahead() {
    if (!on || !ctx || ctx.state !== 'running') return 0;
    const ms = ((ctx.outputLatency || 0) + (ctx.baseLatency || 0) + (node && node.lead || 0)) * 1000;
    return ms > 0 ? Math.min(400, ms) : 0;
  }
  window.PhSound = { ship, shot, boom, missile, drone, engine: motor, fx, ui, setMenuSounds, ahead, debug, recent: () => recentBlocked.slice().reverse(), tap: () => tapBuf.splice(0),
    setOn, state, setVolume, setPlays, chipView, scape: () => mix.scape, loaded: true,
    // Audition a chord by ear: PhSound.tryChord('E'). It holds like any chord, then devices take over again.
    setScape,
    encore: () => { roll.next = true; },
    tryChord: name => (name in CHORDS ? auditionChord(name) : Object.keys(CHORDS)) };
})();
