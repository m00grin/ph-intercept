// Game sound through the SPU model. Dev preview: does nothing unless the page
// URL has ?sound=1, then shows a button (browsers need a click before audio).
// The game calls PhSound.ship(domain, blocked, xFrac) when a ship comes into view,
// PhSound.shot(domain, xFrac) when it fires at one, and PhSound.boom(domain, xFrac)
// when one blows up; all are no-ops until sound is on.
(function () {
  window.PhSound = { ship() {}, shot() {}, boom() {} };
  if (!/[?&]sound=1(&|$)/.test(location.search)) return;

  const BASE = '/static/js/sound/';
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
  const bank = {};
  const audioPath = { device: 0, context: 0, chip: 0, latencyMs: 0 };

  const loadScript = src => new Promise((res, rej) => {
    const s = document.createElement('script'); s.src = src; s.onload = res; s.onerror = rej; document.head.appendChild(s);
  });
  const regs = (core, list) => node && node.port.postMessage({ op: 'regs', core, list });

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
    const n = Math.round(RATE * seconds), pcm = new Int16Array(n);
    const parts = [[1, 1, 1.2], [2.76, 0.5, 2.5], [5.4, 0.25, 4], [8.93, 0.12, 6]];
    for (let k = 0; k < n; k++) {
      const t = k / RATE; let v = 0;
      for (const [r, a, dc] of parts) v += a * Math.exp(-t * dc) * Math.sin(TAU * freq * r * t);
      pcm[k] = Math.round(v / 1.9 * 26000);
    }
    return pcm;
  }
  function rng(seed) {
    let x = seed >>> 0 || 1;
    return () => ((x = (Math.imul(x, 1103515245) + 12345) >>> 0) / 4294967296) * 2 - 1;
  }
  function normalize(f, peakTo) {
    let peak = 1e-9; for (const v of f) peak = Math.max(peak, Math.abs(v));
    return Int16Array.from(f, v => Math.round(v / peak * peakTo));
  }
  // A shot: a tuned mallet ping (a short upward blip into the note, two soft overtones).
  function ping() {
    const n = Math.round(RATE * 0.6), out = new Float64Array(n);
    let ph = 0;
    for (let k = 0; k < n; k++) {
      const t = k / RATE, f = 440 * Math.pow(2, (4 * Math.exp(-t * 90)) / 12);
      ph += f / RATE;
      let v = Math.sin(TAU * ph) + 0.35 * Math.sin(TAU * 2 * ph) * Math.exp(-t * 14) + 0.12 * Math.sin(TAU * 3 * ph) * Math.exp(-t * 24);
      out[k] = v * Math.min(1, t / 0.004) * Math.exp(-t * 6);
    }
    return normalize(out, 26000);
  }
  // An explosion: a falling sub thump and noise through a resonant filter tuned to 220 Hz (so it
  // can be played in key), slowly sagging, with a 12 ms onset so it lands without a click.
  function thump(seed) {
    const n = Math.round(RATE * 1.4), out = new Float64Array(n), r = rng(seed);
    let ph = 0, low = 0, band = 0;
    for (let k = 0; k < n; k++) {
      const t = k / RATE;
      ph += (40 + 45 * Math.exp(-t * 12)) / RATE;
      const sub = Math.sin(TAU * ph) * Math.exp(-t * 6);
      const fc = 220 * Math.pow(2, (-3 * (1 - Math.exp(-t * 2.5))) / 12);
      const f = 2 * Math.sin(Math.PI * fc / RATE), q = 0.035;
      const x = r();
      low += f * band; band += f * (x - low - q * band);
      const body = band * 0.22 * Math.min(1, t / 0.01) * Math.exp(-t * 2.6);
      out[k] = (sub * 0.8 + body) * Math.min(1, t / 0.012);
    }
    return normalize(out, 27000);
  }

  // Grit: a short grain of band-passed noise (about 1.1 kHz, fairly narrow) with a soft rise and fall, a
  // texture, not a click.
  function grain() {
    const n = Math.round(RATE * 0.09), out = new Float64Array(n), r = rng(29);
    const f = 2 * Math.sin(Math.PI * 1100 / RATE), q = 0.5;
    let low = 0, band = 0;
    for (let k = 0; k < n; k++) {
      const t = k / n;
      low += f * band; band += f * (r() - low - q * band);
      out[k] = band * Math.pow(Math.sin(Math.PI * Math.min(1, t * 1.6)), 2) * (1 - t);
    }
    return normalize(out, 24000);
  }

  const CYCLE = 224;
  function instruments(enc) {
    return {
      sine: { data: enc(additive(CYCLE, [[1, 1]]), { loop: true }), hz: RATE / CYCLE },
      tri: { data: enc(additive(CYCLE, harm(15, h => h % 2 ? ((h - 1) / 2 % 2 ? -1 : 1) / (h * h) : 0)), { loop: true }), hz: RATE / CYCLE },
      square: { data: enc(additive(CYCLE, harm(7, h => h % 2 ? Math.pow(h, -1.9) : 0)), { loop: true }), hz: RATE / CYCLE },
      saw: { data: enc(additive(CYCLE, harm(7, h => Math.pow(h, -1.8))), { loop: true }), hz: RATE / CYCLE },
      pluck: { data: enc(pluck(220, 1.6)), hz: 220 },
      bell: { data: enc(bell(440, 1.6)), hz: 440 },
      specsq: { data: rawPattern('77779999'), hz: RATE / 8 },
      speccustom: { data: rawPattern('7777CC44'), hz: RATE / 8 },
      // Soft timbres for the ambience: a warm pad and a hollow glass tone.
      grain: { data: enc(grain()), hz: 440 },
      pad: { data: enc(additive(CYCLE, [[1, 1], [2, 0.32], [3, 0.12], [4, 0.05], [5, 0.02]]), { loop: true }), hz: RATE / CYCLE },
      glass: { data: enc(additive(CYCLE, [[1, 1], [3, 0.18], [5, 0.06]]), { loop: true }), hz: RATE / CYCLE },
      ping: { data: enc(ping()), hz: 440 },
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
  const MULTI = new Set(['co.uk', 'org.uk', 'ac.uk', 'gov.uk', 'me.uk', 'com.au', 'net.au', 'org.au', 'co.jp', 'ne.jp', 'or.jp',
    'co.nz', 'com.br', 'com.cn', 'co.in', 'co.za', 'com.mx', 'com.tr', 'co.kr', 'com.sg', 'com.hk', 'com.ar', 'co.il']);
  const TIMBRES = ['sine', 'tri', 'square', 'saw', 'pluck', 'bell', 'specsq', 'speccustom'];
  const SOFT = ['sine', 'pad', 'glass'];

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
  function familyVoice(domain, blocked) {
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
    const idx = rootIdx + step;
    const semi = 12 * Math.floor(idx / 5) + PENTA[idx % 5];
    return { inst, semi, rootSemi: PENTA[rootIdx], hz: 220 * Math.pow(2, semi / 12), grit, lenMs: Math.max(60, (blocked ? 120 : 260) - depth * 25) };
  }

  // ── Mix settings (saved in this browser) ───────────────────────────────
  const ROOMS = ['room', 'studio_small', 'studio_medium', 'studio_large', 'hall', 'half_echo', 'space_echo'];
  const DEFAULTS = { master: 1, ambience: 1, ambienceWash: 0.45, ambienceRoom: 'hall', blocked: 1, shots: 1,
                     explosions: 1, grit: 1, actionWash: 0.22, actionRoom: 'hall', tilt: -0.5, width: 1, rate: 'auto', v: 2 };
  const RATES = [22050, 32000, 44100, 48000, 88200, 96000, 176400, 192000];
  let mix = { ...DEFAULTS };
  try { Object.assign(mix, JSON.parse(localStorage.getItem('ph_sound_mix') || '{}')); } catch {}
  // Settings saved before the tilt was re-measured (v2) take the new default tilt.
  if ((mix.v || 1) < 2) { mix.tilt = DEFAULTS.tilt; mix.v = 2; }
  const saveMix = () => { try { localStorage.setItem('ph_sound_mix', JSON.stringify(mix)); } catch {} };

  // The chip mixes at full main volume so its 16-bit output keeps every bit; the level
  // is set afterwards in floating point, where it costs no resolution. Measured (ITU-R
  // BS.1770 loudness) so typical traffic sits around -24 LUFS and busy traffic around -19,
  // in the range of normal device audio (broadcast TV is -23, music streaming about -14),
  // with true peaks at or below -3 dBTP.
  const CHIP_TRIM = 0.97;
  // Voices run this much hotter inside the chip than their nominal levels, so the mix uses more
  // of the chip's 16-bit range (worst measured peak about -5 dBFS, nothing clamps); CHIP_TRIM
  // takes the same amount back off in float, so the output level is unchanged.
  const STAGE = 2;
  function applyMix(what) {
    if (!node) return;
    if (!what || what === 'master') master.gain.value = mix.master;
    if (!what || what === 'ambienceRoom') node.port.postMessage({ op: 'reverb', core: AMB, key: mix.ambienceRoom });
    if (!what || what === 'actionRoom') node.port.postMessage({ op: 'reverb', core: ACT, key: mix.actionRoom });
    const ew = v => Math.round(Math.max(0, Math.min(1, v)) * 0x7FFF);
    regs(AMB, [[A.EVOLL, ew(mix.ambienceWash)], [A.EVOLR, ew(mix.ambienceWash)]]);
    regs(ACT, [[A.EVOLL, ew(mix.actionWash)], [A.EVOLR, ew(mix.actionWash)]]);
  }

  // ── Voices ─────────────────────────────────────────────────────────────
  // Stereo placement follows the screen exactly: the left edge is fully left, the centre is
  // dead centre, and positions between use the constant-power (sine/cosine) law, which puts
  // phantom images where they belong. mix.width narrows the whole field if wanted.
  function panPos(p) {
    const x = Math.max(-1, Math.min(1, p * mix.width)), a = (x + 1) * Math.PI / 4;
    return [Math.cos(a), Math.sin(a)];
  }
  const pan = xFrac => panPos((xFrac ?? 0.5) * 2 - 1);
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
    if (best >= 0 && (bestLevel < QUIET || p === 2)) return best;
    return -1;
  }

  // Loudness correction per timbre, measured as perceived (K-weighted) loudness on the same notes.
  // The pluck's excitation is smoothed, so it no longer needs a cap.
  const TIMBRE_GAIN = { sine: 1, tri: 1.2, square: 0.89, saw: 0.956, pluck: 1.24, bell: 1.86, specsq: 0.75, speccustom: 1.19, pad: 1.04, glass: 0.86 };
  // Pitch tilt in dB per octave above 220 Hz, measured so every note of a timbre lands at the same
  // perceived (K-weighted) loudness.
  const tiltGain = hz => Math.pow(10, (mix.tilt * Math.log2(Math.max(hz, 1) / 220)) / 20);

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

  function play(o) {
    const core = o.core, p = o.prio || 0;
    const n = freeVoice(core, p, core === AMB ? BED_VOICES : 0);
    if (n < 0) return -1;
    const i = core * 24 + n;
    const inst = bank[o.inst];
    const [l, r] = pan(o.x);
    const vol = Math.min(0x3FFF, STAGE * o.vol * (TIMBRE_GAIN[o.inst] || 1) * (o.tilt ? tiltGain(o.hz) : 1) * (o.steady ? 1 : density())
                                * (core === ACT ? burstGain() : 1));
    const pitch = Math.max(1, Math.min(0x3FFF, Math.round(o.hz / inst.hz * 0x1000)));
    non[core] = o.noise ? non[core] | (1 << n) : non[core] & ~(1 << n);
    eon[core] = o.reverb ? eon[core] | (1 << n) : eon[core] & ~(1 << n);
    const now = performance.now();
    busyUntil[i] = now + o.lenMs + 80; offAt[i] = now + o.lenMs; prio[i] = p;
    regs(core, [[A.NON0, non[core] & 0xFFFF], [A.NON1, non[core] >>> 16], [A.EON0, eon[core] & 0xFFFF], [A.EON1, eon[core] >>> 16],
          [V(n, 0), Math.round(vol * l) & 0x3FFF], [V(n, 2), Math.round(vol * r) & 0x3FFF],
          [V(n, 4), pitch], [V(n, 6), inst.addr >> 3], [V(n, 8), o.adsr1], [V(n, 0xA), o.adsr2],
          n < 16 ? [A.KON0, 1 << n] : [A.KON1, 1 << (n - 16)]]);
    const keyOff = () => { if (offAt[i] === now + o.lenMs) regs(core, [n < 16 ? [A.KOF0, 1 << n] : [A.KOF1, 1 << (n - 16)]]); };
    setTimeout(keyOff, o.lenMs);
    env[i] = 0x7FFF; // counts as sounding until the next status update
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
      f.x = x;
      const [l, r] = pan(x);
      regs(f.core, [[V(f.n, 0), Math.round(f.vol * l) & 0x3FFF], [V(f.n, 2), Math.round(f.vol * r) & 0x3FFF]]);
    }
  }

  function ship(domain, blocked, xFrac, follow) {
    if (!on || !domain || !allow('ship', 12)) return;
    shipTimes.push(performance.now());
    const v = familyVoice(domain, blocked);
    if (blocked) {
      const adsr1 = (1 << 15) | (8 << 10) | (10 << 4) | 6, adsr2 = (1 << 15) | (1 << 14) | (16 << 8) | (1 << 5) | 13;
      play({ core: ACT, inst: v.inst, hz: v.hz, x: xFrac, lenMs: v.lenMs, vol: 3050 * mix.blocked, reverb: true, adsr1, adsr2, prio: 1, tilt: true });
    } else {
      // An allowed query feeds the ambience chord, then plays as a soft note on top of it: its
      // owner's signature (one of three soft timbres, and its note in the home scale, an octave
      // above the chord), a slow swell, a long fade, the same level every time. If no voice is
      // free it simply isn't added, so nothing cuts out.
      const timbre = SOFT[fnv1a(parseDomain(domain).owner || 'ip') % SOFT.length];
      const pc = ((v.semi % 12) + 12) % 12;
      feedBed(parseDomain(domain).owner || 'ip', timbre, v.semi);
      if (!allow('spark', 5)) return;
      const semi = 12 + pc;
      play({ core: AMB, inst: timbre, hz: 220 * Math.pow(2, semi / 12), x: xFrac, lenMs: 420, vol: 800 * mix.ambience,
             reverb: true, tilt: true, steady: true, follow,
             adsr1: (12 << 10) | 0xFF, adsr2: (1 << 15) | (1 << 14) | (20 << 8) | (1 << 5) | 15 });
      return;
    }
    if (v.grit > 0 && mix.grit > 0) play({ core: ACT, inst: 'grain', hz: 440, x: xFrac, lenMs: 90,
      vol: Math.round((250 + v.grit * 650) * mix.grit), prio: blocked ? 1 : 0, adsr1: 0x00FF, adsr2: 0x1FC0 | (1 << 5) | 8 });
  }

  // ── The ambience chord ───────────────────────────────────────────────
  // Eight voices on core 0 hold a chord grown from the allowed traffic itself: each of the
  // most active domain owners holds one voice, playing its signature (its root note, in one
  // of two octaves below the soft notes, in its soft timbre, a few cents off by its name).
  // Each allowed query adds energy to its owner; energy fades with a 12 s time constant.
  // Once a second the five strongest owners become the chord, so it changes shape as the
  // mix of who's talking changes. Voices swell in over a few seconds and fade out over many;
  // a voice is only retuned once silent, so nothing jumps. With no traffic the chord rolls
  // off to near silence over about a minute.
  const BED_VOICES = 8, BED_VOL = 450;
  const PANS = [-0.45, 0.45, -0.25, 0.25, -0.6, 0.6, -0.1, 0.1];
  const slots = PANS.map(pan => ({ key: null, level: 0, target: 0, inst: 'pad', hz: 220, pan, written: -1 }));
  const energy = new Map();
  let bedTimer = 0, sinceChord = 0, norm = 1;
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
    return 220 * Math.pow(2, (semi - x.down) / 12 + x.cents / 1200);
  }
  function chooseChord() {
    const now = performance.now();
    for (const sl of slots) {
      const x = sl.key && energy.get(sl.key);
      if (x && sl.target > 0 && now - x.since > x.hold) {
        x.restUntil = now + x.rest;
        for (const other of slots) if (other.key === sl.key || (other.key || '').startsWith(sl.key + '#')) other.resting = true;
      }
    }
    const ranked = [...energy].filter(([, x]) => x.e > 0.15 && now >= x.restUntil).sort((a, b) => b[1].e - a[1].e).slice(0, 5);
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
        want.set(`${k}#${x.turn || 0}.${c}`, { x, inst: SOFT[(SOFT.indexOf(x.inst) + 1 + c) % SOFT.length], steps: shape[c], gain: 0.5 });
      }
    }
    const level = w => Math.min(1, Math.sqrt(w.x.e / 4)) * w.gain;
    for (const sl of slots) { const w = sl.key && want.get(sl.key); sl.target = w ? level(w) : 0; }
    const list = [];
    for (const [k, w] of want) {
      if (slots.some(sl => sl.key === k)) continue;
      const n = slots.findIndex(sl => sl.level < 0.003 && sl.target === 0);
      if (n < 0) break;
      const sl = slots[n], inst = bank[w.inst], hz = noteHz(w.x, w.steps);
      if (!w.steps) { w.x.since = now; w.x.turn = (w.x.turn || 0) + 1; }
      Object.assign(sl, { key: k, inst: w.inst, hz, level: 0, target: level(w), written: 0, resting: false });
      // Silent retune: volume is already zero, then the voice restarts on the new note and timbre.
      list.push([V(n, 0), 0], [V(n, 2), 0], [V(n, 4), Math.round(hz / inst.hz * 0x1000)], [V(n, 6), inst.addr >> 3],
                n < 16 ? [A.KON0, 1 << n] : [A.KON1, 1 << (n - 16)]);
    }
    if (list.length) regs(AMB, list);
  }
  function bedTick(dt) {
    const decay = Math.exp(-dt / 12000), noteDecay = Math.exp(-dt / 30000);
    for (const [k, x] of energy) {
      x.e *= decay;
      for (const [pc, n] of x.notes) { const m = n * noteDecay; if (m < 0.02) x.notes.delete(pc); else x.notes.set(pc, m); }
      if (x.e < 0.01 && performance.now() >= x.restUntil) energy.delete(k);
    }
    if ((sinceChord += dt) >= 1000) { sinceChord = 0; chooseChord(); }
    moveFollowers();
    let total = 0;
    // Levels move smoothly in decibels: no single update changes a voice by more than 0.4 dB
    // (a fade-in starts from -54 dB and climbs), so volume steps can't tick.
    const maxStep = Math.pow(10, 0.4 / 20);
    for (const sl of slots) {
      const tau = sl.target > sl.level ? 2500 : sl.resting ? 4000 : 8000;
      let next = sl.level + (sl.target - sl.level) * (1 - Math.exp(-dt / tau));
      if (sl.level <= 0) next = sl.target > 0 ? 0.002 : 0;
      else next = Math.max(sl.level / maxStep, Math.min(sl.level * maxStep, next));
      if (sl.target === 0 && next < 0.001) next = 0;
      sl.level = next;
      total += sl.level;
    }
    // More notes share the space: each is turned down so a full chord isn't a loud one.
    norm += (1 / Math.sqrt(Math.max(1, total)) - norm) * (1 - Math.exp(-dt / 3000));
    const list = [], t = performance.now() / 1000;
    slots.forEach((sl, n) => {
      const [gl, gr] = panPos(sl.pan);
      // Slow breathing, about +-1.5 dB over 9 to 14 s, different for each voice.
      const breathe = 1 + 0.18 * Math.sin(2 * Math.PI * t / (9 + n * 0.7) + n * 1.3);
      const v = Math.min(0x3FFF, STAGE * BED_VOL * sl.level * breathe * norm * mix.ambience * (TIMBRE_GAIN[sl.inst] || 1) * tiltGain(sl.hz));
      if (Math.abs(v - sl.written) < 0.5) return;
      sl.written = v;
      list.push([V(n, 0), Math.round(v * gl) & 0x3FFF], [V(n, 2), Math.round(v * gr) & 0x3FFF]);
    });
    if (list.length) regs(AMB, list);
  }
  function startBed() {
    const pad = bank.pad, list = [];
    slots.forEach((sl, n) => {
      Object.assign(sl, { key: null, level: 0, target: 0, inst: 'pad', hz: 220, written: 0 });
      list.push([V(n, 0), 0], [V(n, 2), 0], [V(n, 4), Math.round(220 / pad.hz * 0x1000)], [V(n, 6), pad.addr >> 3],
                [V(n, 8), 0x00FF], [V(n, 0xA), 0x1FC0 | (1 << 5) | 16]);
      env[n] = 0x7FFF; busyUntil[n] = Infinity; offAt[n] = Infinity;
    });
    eon[AMB] |= (1 << BED_VOICES) - 1;
    regs(AMB, list.concat([[A.EON0, eon[AMB] & 0xFFFF], [A.KON0, (1 << BED_VOICES) - 1]]));
    clearInterval(bedTimer);
    let last = performance.now();
    bedTimer = setInterval(() => { const now = performance.now(); bedTick(Math.min(1000, now - last)); last = now; }, 20);
  }

  // Shots and explosions are samples in the same key as the ship voices: the shot pings the
  // target's own note, the explosion thumps on its family's root an octave down.
  // Envelopes: where the sustain level is full (0xF), the decay rate must be the slowest (0xF).
  // A decay of 0 is the chip's fastest: its first step halves the level before the phase ends,
  // a sudden -6 dB drop (a pop) right after the attack.
  const HOLD = { adsr1: 0x00FF, adsr2: 0x1FC0 | (1 << 5) | 8 };
  function shot(domain, xFrac) {
    if (!on || !allow('shot', 6)) return;
    const v = familyVoice(domain, true);
    play({ core: ACT, inst: 'ping', hz: v.hz, x: xFrac, lenMs: 450, vol: 1200 * mix.shots, reverb: true, prio: 2, tilt: true, ...HOLD });
  }
  function boom(domain, xFrac) {
    if (!on || !allow('boom', 6)) return;
    const v = familyVoice(domain, true);
    const variant = 'boom' + Math.floor(Math.random() * 3);
    play({ core: ACT, inst: variant, hz: 110 * Math.pow(2, v.rootSemi / 12), x: xFrac, lenMs: 1000, vol: 2250 * mix.explosions,
           reverb: true, prio: 2, ...HOLD });
  }

  // ── Buttons and the mix panel ──────────────────────────────────────────
  const css = (el, st) => Object.assign(el.style, st);
  const chrome = { font: '13px ui-monospace, monospace', color: '#d7e1f8', background: 'rgba(12,18,32,0.88)',
                   border: '1px solid rgba(89,223,139,0.6)', borderRadius: '6px' };
  const btn = document.createElement('button');
  btn.textContent = '♪ Sound: off';
  css(btn, { ...chrome, position: 'fixed', left: '12px', bottom: 'calc(var(--hud-h, 0px) + 10px)', zIndex: 9999, padding: '6px 12px', cursor: 'pointer' });
  const gear = document.createElement('button');
  gear.textContent = 'Mix';
  css(gear, { ...chrome, position: 'fixed', left: '140px', bottom: 'calc(var(--hud-h, 0px) + 10px)', zIndex: 9999, padding: '6px 10px', cursor: 'pointer' });
  const panel = document.createElement('div');
  css(panel, { ...chrome, position: 'fixed', left: '12px', bottom: 'calc(var(--hud-h, 0px) + 50px)', zIndex: 9999, padding: '10px 12px', width: '300px', display: 'none' });
  for (const el of [btn, gear, panel]) for (const ev of ['click', 'mousedown', 'pointerdown', 'touchstart', 'mousemove']) el.addEventListener(ev, e => e.stopPropagation());

  const SLIDERS = [
    ['master', 'Master', 0, 1.5, 0.01], ['ambience', 'Ambience (allowed)', 0, 2, 0.01], ['ambienceWash', 'Ambience wash', 0, 1, 0.01],
    ['blocked', 'Blocked', 0, 2, 0.01], ['shots', 'Shots', 0, 2, 0.01], ['explosions', 'Explosions', 0, 2, 0.01],
    ['actionWash', 'Action wash', 0, 1, 0.01], ['grit', 'Grit (machine-made names)', 0, 2, 0.01], ['tilt', 'High-note tilt (dB/oct)', -6, 3, 0.5],
    ['width', 'Stereo width', 0, 1, 0.01],
  ];
  function buildPanel() {
    panel.innerHTML = '';
    const row = (label, input, val) => {
      const r = document.createElement('label');
      css(r, { display: 'grid', gridTemplateColumns: '1fr 110px 44px', gap: '6px', alignItems: 'center', margin: '3px 0' });
      const t = document.createElement('span'); t.textContent = label; r.append(t, input);
      if (val) r.append(val);
      panel.append(r);
    };
    for (const [key, label, min, max, step] of SLIDERS) {
      const inp = document.createElement('input');
      Object.assign(inp, { type: 'range', min, max, step, value: mix[key] });
      const val = document.createElement('span'); val.textContent = (+mix[key]).toFixed(2); css(val, { textAlign: 'right', color: '#59df8b' });
      inp.addEventListener('input', () => { mix[key] = +inp.value; val.textContent = (+inp.value).toFixed(2); saveMix(); applyMix(key); });
      row(label, inp, val);
    }
    for (const [key, label] of [['ambienceRoom', 'Ambience room'], ['actionRoom', 'Action room']]) {
      const sel = document.createElement('select');
      css(sel, { ...chrome, padding: '2px' });
      for (const k of ROOMS) sel.add(new Option(window.PH_SPU_TABLES ? window.PH_SPU_TABLES.REVERB_PRESETS[k].name : k, k, false, mix[key] === k));
      sel.addEventListener('change', () => { mix[key] = sel.value; saveMix(); applyMix(key); });
      row(label, sel);
    }
    const rsel = document.createElement('select');
    css(rsel, { ...chrome, padding: '2px' });
    rsel.add(new Option(`Auto (your device${audioPath.device ? ', ' + audioPath.device / 1000 + ' kHz' : ''})`, 'auto', false, mix.rate === 'auto'));
    for (const r of RATES) rsel.add(new Option(`${r / 1000} kHz`, String(r), false, String(mix.rate) === String(r)));
    rsel.addEventListener('change', () => { mix.rate = rsel.value; saveMix(); restart(); });
    row('Sample rate', rsel);
    const info = document.createElement('div');
    css(info, { color: '#7f8ca8', fontSize: '12px', margin: '8px 0 6px', lineHeight: '1.4' });
    const c = audioPath.context, chip = audioPath.chip, era = chip === 48000 ? 'PS2 clock' : 'PS1 clock';
    const how = !c ? '' : c === chip ? 'native, nothing converted'
      : c % chip === 0 ? `an exact ${c / chip}x step up to ${c / 1000} kHz`
      : `one windowed-sinc conversion to ${c / 1000} kHz (measured over 110 dB clean)`;
    const sim = c && audioPath.device && c !== audioPath.device
      ? ` Simulating ${/^(8|11|18)/.test(String(c / 1000)) ? 'an' : 'a'} ${c / 1000} kHz setup: your browser converts the result to your real ${audioPath.device / 1000} kHz at the very end.` : '';
    info.textContent = !c ? 'Turn sound on to see the audio path.'
      : `Running at ${c / 1000} kHz. Chip on the ${era} (${chip / 1000} kHz): ${how}.${sim} Output latency about ${audioPath.latencyMs} ms.`;
    panel.append(info);
    const b = (label, fn) => { const x = document.createElement('button'); x.textContent = label; css(x, { ...chrome, padding: '3px 8px', marginRight: '6px', cursor: 'pointer' }); x.addEventListener('click', fn); panel.append(x); return x; };
    b('Reset', () => { mix = { ...DEFAULTS }; saveMix(); applyMix(); buildPanel(); });
    const copy = b('Copy settings', async () => {
      try { await navigator.clipboard.writeText(JSON.stringify(mix)); copy.textContent = 'Copied'; } catch { copy.textContent = 'Copy failed'; }
      setTimeout(() => { copy.textContent = 'Copy settings'; }, 1500);
    });
  }
  gear.addEventListener('click', () => { const open = panel.style.display === 'none'; if (open) buildPanel(); panel.style.display = open ? 'block' : 'none'; });
  document.addEventListener('DOMContentLoaded', () => document.body.append(btn, gear, panel));
  // Sit just above the HUD (its height is the --hud-h CSS variable) and follow its auto-hide:
  // fade and slide away with it, and keep it up while the Mix panel is open, like its menus.
  (function followHud() {
    const hud = window.HUD, h = hud && hud.hideT ? hud.hideT : 0;
    if (hud && panel.style.display !== 'none') hud.revealAt = performance.now();
    const op = String(1 - h), pe = h > 0.5 ? 'none' : 'auto';
    for (const el of [btn, gear, panel]) { if (el.style.opacity !== op) el.style.opacity = op; if (el.style.pointerEvents !== pe) el.style.pointerEvents = pe; }
    requestAnimationFrame(followHud);
  })();

  async function start() {
    await loadScript(BASE + 'spu-tables.js');
    await loadScript(BASE + 'spu-core.js');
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
    RATE = audioPath.chip = ctx.sampleRate % 48000 === 0 ? 48000 : 44100;
    audioPath.latencyMs = Math.round(((ctx.baseLatency || 0) + (ctx.outputLatency || 0)) * 1000);
    for (const f of ['spu-tables.js', 'spu-core.js', 'spu-worklet.js']) await ctx.audioWorklet.addModule(BASE + f);
    node = new AudioWorkletNode(ctx, 'ph-spu', { numberOfInputs: 0, outputChannelCount: [2], processorOptions: { cores: CORES, chipRate: RATE } });
    stage = ctx.createGain(); stage.gain.value = CHIP_TRIM;
    // No compressor: it pumped (audible ducking). Levels are set by the mix itself, and a
    // limiter sits at -1 dBFS purely as a safety ceiling; measured peaks stay far below it.
    const limit = ctx.createDynamicsCompressor();
    limit.threshold.value = -1; limit.knee.value = 0; limit.ratio.value = 20; limit.attack.value = 0.003; limit.release.value = 0.25;
    master = ctx.createGain();
    node.connect(stage); stage.connect(limit); limit.connect(master); master.connect(ctx.destination);
    node.port.onmessage = e => { if (e.data.op === 'status') env.set(e.data.env); else if (e.data.op === 'error') console.warn('SPU:', e.data.message); };
    const set = instruments(window.PhSpu.encodeAdpcm);
    for (let core = 0; core < CORES; core++) {
      regs(core, [[A.ATTR, ATTR_ON], [A.MVOLL, 0x3FFF], [A.MVOLR, 0x3FFF]]);
      let addr = 0x1010;
      for (const [key, inst] of Object.entries(set)) {
        node.port.postMessage({ op: 'ram', core, addr, data: inst.data });
        bank[key] = { addr, hz: inst.hz };
        addr = (addr + inst.data.length + 15) & ~15;
      }
    }
    applyMix();
    startBed();
    if (panel.style.display !== 'none') buildPanel();
  }

  // Rebuild everything at a new rate (from the Mix panel), keeping sound on if it was.
  async function restart() {
    const wasOn = on;
    clearInterval(bedTimer);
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

  window.PhSound = { ship, shot, boom };
})();
