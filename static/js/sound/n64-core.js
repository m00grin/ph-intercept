// A model of the Nintendo 64's audio path, written from public documentation and reverse-engineering
// notes (n64brew, Nintendo's "Intro to the N64", and the libultra audio library as documented by the
// decompilation community). The N64 has no sound chip: the CPU builds a command list each frame and
// the RSP runs Nintendo's audio microcode over it. This models what that microcode and the library do:
//   - VADPCM: 9-byte frames of 16 samples, order-2 prediction from a per-sample codebook (the
//     tabledesign / vadpcm_enc pair), decoded exactly as the microcode does.
//   - The resampler: 4 taps from the microcode's 64-phase table, pitch in 1/32768 steps, and the
//     library's ceiling of just under one octave up (banks used keymaps above that; so does this).
//   - The envelope mixer: volume and pan ramped every 8 samples, pan and the dry/wet split on the
//     library's 128-step equal-power curve.
//   - Reverb, which on the N64 belonged to each game's sound driver: Nintendo EAD's stereo ring buffer
//     with decay, left/right leak, and low-pass, with the real settings of Super Mario 64, Mario Kart
//     64, Ocarina of Time, Majora's Mask, and Star Fox 64 taken from their decompiled source, each at
//     its own output rate. Drivers that fold the sends to mono first are left out.
//   - The audio interface: the output rate is the video clock divided by a whole number (NTSC), so
//     "32 kHz" is really 32006.45 Hz.
// The voice control surface is the same register map the PlayStation model uses (volume, pitch,
// start address, ADSR, key on/off, reverb send), so the page drives either console the same way; here
// the envelope is the driver's, applied through the mixer's ramps, as N64 sound drivers did in software.
// Arithmetic is kept unrounded after decoding (the same choice as the PlayStation model's precise mode).
(function () {
  const { Voice } = globalThis.PhSpu;
  const REG_BASE = 0x1F801C00, NUM_VOICES = 24;

  // The RSP audio microcode's resample table: 64 phases of 4 taps, Q15.
  const LUT = Int16Array.from([
    3129, 26285, 3398, -33, 2873, 26262, 3679, -40, 2628, 26217, 3971, -48, 2394, 26150, 4276, -56,
    2173, 26061, 4592, -65, 1963, 25950, 4920, -74, 1764, 25817, 5260, -84, 1576, 25663, 5611, -95,
    1399, 25487, 5974, -106, 1233, 25291, 6347, -118, 1077, 25075, 6732, -130, 932, 24838, 7127, -143,
    796, 24583, 7532, -156, 671, 24309, 7947, -170, 554, 24016, 8371, -184, 446, 23706, 8804, -198,
    347, 23379, 9246, -212, 257, 23036, 9696, -226, 174, 22678, 10153, -240, 99, 22304, 10618, -254,
    31, 21917, 11088, -268, -30, 21517, 11564, -280, -84, 21104, 12045, -293, -132, 20679, 12531, -304,
    -173, 20244, 13020, -314, -210, 19799, 13512, -323, -241, 19345, 14006, -330, -267, 18882, 14501, -336,
    -289, 18413, 14997, -340, -306, 17937, 15493, -341, -320, 17456, 15988, -340, -330, 16970, 16480, -337,
    -337, 16480, 16970, -330, -340, 15988, 17456, -320, -341, 15493, 17937, -306, -340, 14997, 18413, -289,
    -336, 14501, 18882, -267, -330, 14006, 19345, -241, -323, 13512, 19799, -210, -314, 13020, 20244, -173,
    -304, 12531, 20679, -132, -293, 12045, 21104, -84, -280, 11564, 21517, -30, -268, 11088, 21917, 31,
    -254, 10618, 22304, 99, -240, 10153, 22678, 174, -226, 9696, 23036, 257, -212, 9246, 23379, 347,
    -198, 8804, 23706, 446, -184, 8371, 24016, 554, -170, 7947, 24309, 671, -156, 7532, 24583, 796,
    -143, 7127, 24838, 932, -130, 6732, 25075, 1077, -118, 6347, 25291, 1233, -106, 5974, 25487, 1399,
    -95, 5611, 25663, 1576, -84, 5260, 25817, 1764, -74, 4920, 25950, 1963, -65, 4592, 26061, 2173,
    -56, 4276, 26150, 2394, -48, 3971, 26217, 2628, -40, 3679, 26262, 2873, -33, 3398, 26285, 3129,
  ]);
  // libultra's equal-power curve for pan and dry/wet: 128 steps of a quarter cosine.
  const EQ = Float64Array.from({ length: 128 }, (_, i) => Math.round(32767 * Math.cos(i / 127 * Math.PI / 2)) / 32767);
  const MAX_RATIO = 1.99996, UNITY = 32768;
  const VI_NTSC = 48681812;
  const aiRate = want => VI_NTSC / Math.round(VI_NTSC / want);

  // There was no single "N64 reverb": each game's sound driver brought its own. These are Nintendo
  // EAD's games, whose driver keeps left and right apart from the start, with every setting taken
  // from the game's decompiled source (nothing estimated). Per setting:
  //   [ring buffer length in samples at the game's output rate, decay (Q15), leak right-into-left,
  //    leak left-into-right (Q15, signed), low-pass row left, row right (0 = none)]
  // Left out: settings whose ring buffer runs at a reduced rate, and Ocarina/Majora's second tap and
  // reverb-to-reverb mixing (no kept setting uses them).
  const GAMES = {
    // n64decomp/sm64 src/audio/data.c (US session presets at 32000 Hz)
    sm64: { name: "Super Mario 64", rate: 32000, settings: [
      [3072, 12287, 0, 0, 0, 0],
      [2560, 18431, 0, 0, 0, 0],
      [4096, 12287, 0, 0, 0, 0],
      [3584, 16383, 0, 0, 0, 0],
      [3072, 20479, 0, 0, 0, 0],
      [2048, 14335, 0, 0, 0, 0],
      [2048, 12287, 0, 0, 0, 0] ] },
    // n64decomp/mk64 src/audio/audio_session_presets.c
    mk64: { name: "Mario Kart 64", rate: 26800, settings: [
      [2560, 20479, 0, 0, 0, 0],
      [1280, 24575, 0, 0, 0, 0] ] },
    // zeldaret/oot src/audio/game/session_config.c
    oot: { name: "Ocarina of Time", rate: 32000, settings: [
      [3072, 12288, 0, 0, 0, 0],
      [2048, 2048, 0, 0, 0, 0],
      [3072, 6144, 0, 0, 11, 11],
      [3584, 10240, 0, 0, 7, 7],
      [5120, 20480, 4096, 4096, 7, 7],
      [4096, 20480, 6144, 6144, 7, 7],
      [4096, 23552, 8192, 8192, 4, 4],
      [3072, 24576, 4096, 4096, 10, 10],
      [3072, 26624, 5120, 5120, 6, 6],
      [2048, 0, 0, 0, 0, 0],
      [4096, 20480, 0, 0, 0, 0] ] },
    // zeldaret/mm src/audio/session_config.c
    mm: { name: "Majora's Mask", rate: 32000, settings: [
      [3072, 12288, 0, 0, 0, 0],
      [2048, 2048, 0, 0, 0, 0],
      [3072, 6144, 0, 0, 11, 11],
      [3584, 10240, 0, 0, 7, 7],
      [3072, 26624, 5120, 5120, 6, 6],
      [4096, 20480, 6144, 6144, 7, 7],
      [4096, 23552, 8192, 8192, 4, 4],
      [3072, 24576, 4096, 4096, 10, 10],
      [5120, 20480, -12288, 12288, 0, 0],
      [2048, 0, 0, 0, 0, 0],
      [4096, 20480, 0, 0, 0, 0],
      [5120, 6144, 0, 0, 11, 11] ] },
    // sonicdcer/sf64 src/audio/audio_context.c
    sf64: { name: "Star Fox 64", rate: 32000, settings: [
      [3072, 12288, 0, 0, 0, 0, "Shared default (every stage)"],
      [4096, 16384, -12288, 12288, 0, 0, "Corneria, training"],
      [3584, 25600, 4096, 4096, 0, 0, "Meteo"],
      [4096, 16384, 0, 0, 0, 0, "Titania, Katina"],
      [3072, 20480, 0, 0, 0, 0, "Sector X, Sector Y"],
      [4096, 24576, 0, 0, 0, 0, "Zoness, Solar"],
      [3072, 22528, 0, 0, 0, 0, "Venom"],
      [3584, 20480, 0, 0, 0, 0, "Macbeth"],
      [3584, 12288, 0, 0, 0, 0, "Andross"],
      [3072, 26624, 0, 0, 0, 0, "Opening"],
      [1536, 12288, 0, 0, 0, 0, "Title, game over"] ] },
  };
  // The low-pass filters Ocarina of Time and Majora's Mask put on their reverb (identical tables in
  // both games' data.c), 8 taps each in Q15, row = cutoff setting.
  const LPF = Int16Array.from([
    0, 0, 0, 32767, 0, 0, 0, 0,
    3854, 4188, 4398, 4469, 4398, 4188, 3854, 3416,
    3415, 4314, 4915, 5126, 4915, 4314, 3415, 2351,
    2636, 4433, 5762, 6252, 5762, 4433, 2636, 849,
    1334, 4196, 6646, 7609, 6646, 4196, 1334, -802,
    -265, 3421, 7292, 8944, 7292, 3421, -265, -1863,
    -1558, 2065, 7146, 9546, 7146, 2065, -1558, -1682,
    -2353, 726, 7441, 11028, 7441, 726, -2353, -697,
    -2252, -693, 7121, 11962, 7121, -693, -2252, 668,
    -1373, -1819, 6299, 12298, 6299, -1819, -1373, 1484,
    -213, -2740, 5843, 13680, 5843, -2740, -213, 1494,
    980, -3081, 4883, 14286, 4883, -3081, 980, 590,
    1769, -2973, 3866, 14981, 3866, -2973, 1769, -568,
    2023, -2554, 2911, 16397, 2911, -2554, 2023, -1391,
    1766, -1918, 2016, 19800, 2016, -1918, 1766, -1564,
    841, -853, 863, 26829, 863, -853, 841, -820,
  ]);

  // ── VADPCM ──────────────────────────────────────────────────────────────
  const clamp16 = v => (v < -32768 ? -32768 : v > 32767 ? 32767 : v);

  // Decode one 9-byte frame into out[0..15], from the previous frame's output (prev[14], prev[15]).
  function decodeFrame(d, off, book, prev, out) {
    const hdr = d[off], scale = hdr >> 4, b = ((hdr & 0xF) % (book.length >> 4)) << 4;
    const res = decodeFrame.res;
    for (let k = 0; k < 8; k++) {
      const byte = d[off + 1 + k];
      res[k * 2] = (((byte >> 4) << 28) >> 28) << scale;
      res[k * 2 + 1] = (((byte & 0xF) << 28) >> 28) << scale;
    }
    for (let h = 0; h < 2; h++) {
      const l1 = h ? out[6] : prev[14], l2 = h ? out[7] : prev[15], r0 = h * 8;
      for (let i = 0; i < 8; i++) {
        let acc = (res[r0 + i] << 11) + book[b + i] * l1 + book[b + 8 + i] * l2;
        for (let j = 0; j < i; j++) acc += res[r0 + j] * book[b + 8 + i - 1 - j];
        out[r0 + i] = clamp16(acc >> 11);
      }
    }
  }
  decodeFrame.res = new Int32Array(16);

  // Order-2 predictors: book1 is the response to the older sample, book2 to the newer, both Q11.
  function bookFor(a1, a2) {
    const resp = (older, newer) => { const y = []; let y2 = older, y1 = newer; for (let k = 0; k < 8; k++) { const v = a1 * y1 + a2 * y2; y.push(v); y2 = y1; y1 = v; } return y; };
    return [...resp(1, 0), ...resp(0, 1)].map(v => Math.max(-32768, Math.min(32767, Math.round(v * 2048))));
  }

  // Codebook design (the tabledesign step): up to four order-2 predictors, refined the
  // Linde-Buzo-Gray way: each 16-sample frame joins the predictor that predicts it best, then each
  // predictor is re-solved exactly (least squares) from the statistics of its own frames.
  function designBook(pcm) {
    const fr = [];
    for (let f = 0; f + 16 <= pcm.length; f += 16) {
      const c = new Float64Array(6); // x.x, x.x1, x.x2, x1.x1, x1.x2, x2.x2
      for (let i = f; i < f + 16; i++) {
        const x = pcm[i], x1 = i > 0 ? pcm[i - 1] : 0, x2 = i > 1 ? pcm[i - 2] : 0;
        c[0] += x * x; c[1] += x * x1; c[2] += x * x2; c[3] += x1 * x1; c[4] += x1 * x2; c[5] += x2 * x2;
      }
      if (c[0] > 1) fr.push(c);
    }
    if (!fr.length) return bookFor(0, 0);
    const err = (c, a) => c[0] - 2 * a[0] * c[1] - 2 * a[1] * c[2] + a[0] * a[0] * c[3] + 2 * a[0] * a[1] * c[4] + a[1] * a[1] * c[5];
    const solve = cs => {
      const t = new Float64Array(6); for (const c of cs) for (let k = 0; k < 6; k++) t[k] += c[k];
      const det = t[3] * t[5] - t[4] * t[4];
      let a1 = 0, a2 = 0;
      if (Math.abs(det) > 1e-9 * (t[3] * t[5] + 1)) { a1 = (t[1] * t[5] - t[2] * t[4]) / det; a2 = (t[2] * t[3] - t[1] * t[4]) / det; }
      else if (t[3] > 0) a1 = t[1] / t[3];
      // Keep the predictor stable (poles inside the unit circle) so decoding can't run away.
      a2 = Math.max(-0.9999, Math.min(0.9999, a2)); a1 = Math.max(-(1 - a2) * 0.99995, Math.min((1 - a2) * 0.99995, a1)) || 0;
      return [a1, a2];
    };
    let preds = [solve(fr)];
    while (preds.length < 4 && preds.length < fr.length) {
      preds = preds.flatMap(([a1, a2]) => [[a1 * 1.02 + 0.01, a2], [a1 * 0.98 - 0.01, a2 * 0.98]]).slice(0, 4);
      for (let it = 0; it < 10; it++) {
        const groups = preds.map(() => []);
        for (const c of fr) { let best = 0, be = Infinity; preds.forEach((a, k) => { const e = err(c, a); if (e < be) { be = e; best = k; } }); groups[best].push(c); }
        preds = preds.map((a, k) => groups[k].length ? solve(groups[k]) : a);
      }
    }
    return preds.flatMap(([a1, a2]) => bookFor(a1, a2));
  }

  // Encode frames (the vadpcm_enc step): per frame, the predictor and scale with the least error,
  // searched closed-loop through the exact decoder.
  function encodeFrames(pcm, book, state) {
    const nf = pcm.length >> 4, out = new Uint8Array(nf * 9), npred = book.length >> 4;
    const prev = Int16Array.from(state), trial = new Int16Array(16), best = new Int16Array(16), bytes = new Uint8Array(9), bestBytes = new Uint8Array(9);
    for (let f = 0; f < nf; f++) {
      const x = pcm.subarray(f * 16, f * 16 + 16);
      let bestErr = Infinity;
      for (let p = 0; p < npred; p++) {
        // Open-loop residual size picks the scales worth trying.
        let peak = 0; { let y2 = prev[14], y1 = prev[15]; const b = p << 4;
          for (let i = 0; i < 8; i++) { const pr = (book[b + i] * y2 + book[b + 8 + i] * y1) / 2048; peak = Math.max(peak, Math.abs(x[i] - pr)); }
          for (let i = 8; i < 16; i++) peak = Math.max(peak, Math.abs(x[i] - x[i - 1])); }
        let s0 = 0; while (s0 < 12 && peak > 7 * (1 << s0)) s0++;
        for (let s = Math.max(0, s0 - 2); s <= Math.min(12, s0 + 1); s++) {
          bytes[0] = (s << 4) | p;
          const b = p << 4, nib = new Int8Array(16);
          // Choose each nibble against the decoder's own running prediction.
          for (let h = 0; h < 2; h++) {
            const r0 = h * 8;
            for (let i = 0; i < 8; i++) {
              const l1 = h ? trial[6] : prev[14], l2 = h ? trial[7] : prev[15];
              let pred = book[b + i] * l1 + book[b + 8 + i] * l2;
              for (let j = 0; j < i; j++) pred += (nib[r0 + j] << s) * book[b + 8 + i - 1 - j];
              let n = Math.round((x[r0 + i] * 2048 - pred) / 2048 / (1 << s));
              n = n < -8 ? -8 : n > 7 ? 7 : n;
              nib[r0 + i] = n;
              trial[r0 + i] = clamp16(((n << s) * 2048 + pred) >> 11);
            }
          }
          for (let k = 0; k < 8; k++) bytes[1 + k] = ((nib[k * 2] & 0xF) << 4) | (nib[k * 2 + 1] & 0xF);
          decodeFrame(bytes, 0, book, prev, trial);
          let err = 0; for (let i = 0; i < 16; i++) { const e = x[i] - trial[i]; err += e * e; }
          if (err < bestErr) { bestErr = err; best.set(trial); bestBytes.set(bytes); }
        }
      }
      out.set(bestBytes, f * 9); prev.set(best);
    }
    return { frames: out, end: prev };
  }

  // Halve a sample's rate with a windowed-sinc low-pass: the octave-up keymap layer.
  function octaveUp(pcm, loop) {
    const n = pcm.length >> 1, out = new Float64Array(n), T = 15;
    for (let i = 0; i < n; i++) {
      let acc = 0, wsum = 0;
      for (let k = -T; k <= T; k++) {
        let j = 2 * i + k; if (loop) j = ((j % pcm.length) + pcm.length) % pcm.length; else if (j < 0 || j >= pcm.length) continue;
        const x = k * 0.45, s = k === 0 ? 0.45 : Math.sin(Math.PI * x) / (Math.PI * k), w = 0.5 + 0.5 * Math.cos(Math.PI * k / (T + 1));
        acc += pcm[j] * s * w; wsum += s * w;
      }
      out[i] = acc / wsum;
    }
    return out;
  }

  // Container ("the bank entry"): magic, flags, layer count; per layer: frames, loop frame, loop
  // state, codebook, frame data. Loops are whole frames (single cycles are 16-sample multiples).
  function encodeVadpcm(source, opts) {
    const loop = !!(opts && opts.loop);
    const layers = [];
    const mk = src => {
      if (loop && src.length % 16) throw new Error('VADPCM loop length must be a multiple of 16 samples');
      const len = Math.ceil(src.length / 16) * 16, pcm = new Float64Array(len); pcm.set(src);
      for (let i = 0; i < len; i++) pcm[i] = Math.max(-32768, Math.min(32767, pcm[i]));
      const book = Int16Array.from(designBook(pcm));
      if (!loop) { const { frames } = encodeFrames(pcm, book, new Int16Array(16)); return { book, frames, loopFrame: -1, state: new Int16Array(16) }; }
      // A loop is encoded from its own steady state: two passes settle the predictor, the third is kept.
      const three = new Float64Array(len * 3); for (let r = 0; r < 3; r++) three.set(pcm, r * len);
      const settle = encodeFrames(three.subarray(0, len * 2), book, new Int16Array(16));
      const kept = encodeFrames(pcm, book, settle.end);
      return { book, frames: kept.frames, loopFrame: 0, state: Int16Array.from(settle.end) };
    };
    layers.push(mk(source));
    // A loop must stay a whole number of 16-sample frames at half length too (a 112-sample cycle
    // halves to 56, which padding would detune by 231 cents), so the octave layer is made from as
    // many repeats of the cycle as that takes.
    let reps = 1; if (loop) while (((source.length * reps) >> 1) % 16) reps++;
    const src2 = reps === 1 ? source : Float64Array.from({ length: source.length * reps }, (_, i) => source[i % source.length]);
    layers.push(mk(octaveUp(src2, loop)));
    let size = 8; for (const L of layers) size += 8 + 32 + 2 + L.book.length * 2 + L.frames.length;
    const buf = new Uint8Array(size), dv = new DataView(buf.buffer); let o = 0;
    buf[0] = 0x56; buf[1] = 0x41; buf[2] = loop ? 1 : 0; buf[3] = layers.length; dv.setUint32(4, (opts && opts.rate) || 0, true); o = 8;
    for (const L of layers) {
      dv.setUint32(o, L.frames.length / 9, true); dv.setInt32(o + 4, L.loopFrame, true); o += 8;
      for (let i = 0; i < 16; i++, o += 2) dv.setInt16(o, L.state[i], true);
      dv.setUint16(o, L.book.length >> 4, true); o += 2;
      for (let i = 0; i < L.book.length; i++, o += 2) dv.setInt16(o, L.book[i], true);
      buf.set(L.frames, o); o += L.frames.length;
    }
    return buf;
  }

  function parseSample(buf) {
    if (!buf || buf[0] !== 0x56 || buf[1] !== 0x41) return null;
    const dv = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
    const s = { loop: !!buf[2], rate: dv.getUint32(4, true), layers: [] }; let o = 8;
    for (let l = 0; l < buf[3]; l++) {
      const nframes = dv.getUint32(o, true), loopFrame = dv.getInt32(o + 4, true); o += 8;
      const state = new Int16Array(16); for (let i = 0; i < 16; i++, o += 2) state[i] = dv.getInt16(o, true);
      const np = dv.getUint16(o, true); o += 2;
      const book = new Int16Array(np * 16); for (let i = 0; i < book.length; i++, o += 2) book[i] = dv.getInt16(o, true);
      const frames = buf.subarray(o, o + nframes * 9); o += nframes * 9;
      s.layers.push({ nframes, loopFrame, state, book, frames });
    }
    return s;
  }

  // ── EAD reverb ──────────────────────────────────────────────────────────
  // Per frame the driver reads the oldest samples of a stereo ring buffer, adds them to the output,
  // scales them by the decay, leaks some of each side into the other, adds every note's own stereo
  // send, low-passes each side (Ocarina, Majora), and writes them back. Done here sample by sample,
  // which is the same arithmetic: every step is per sample except the filter, which keeps its state.
  class EadVerb {
    constructor([delay, decay, leakRtl, leakLtr, lpL, lpR]) {
      this.n = delay; this.decay = decay / 32768; this.rtl = leakRtl / 32768; this.ltr = leakLtr / 32768;
      this.L = new Float32Array(delay); this.R = new Float32Array(delay); this.p = 0;
      this.firL = lpL ? Array.from(LPF.subarray(lpL * 8, lpL * 8 + 8), c => c / 32768) : null;
      this.firR = lpR ? Array.from(LPF.subarray(lpR * 8, lpR * 8 + 8), c => c / 32768) : null;
      this.hL = new Float64Array(8); this.hR = new Float64Array(8); this.h = 0;
    }
    // y[n] = sum of c[k] x[n-k] over 8 taps (the microcode's FILTER, sample order unswapped).
    fir(c, hist, x) {
      hist[this.h] = x; let y = 0;
      for (let k = 0; k < 8; k++) y += c[k] * hist[(this.h - k) & 7];
      return y;
    }
    step(sendL, sendR, out) {
      const p = this.p;
      let l = this.L[p], r = this.R[p];
      out[0] = l * (32767 / 32768); out[1] = r * (32767 / 32768);
      l *= this.decay; r *= this.decay;
      if (this.rtl || this.ltr) { const sl = l; l += r * this.rtl; r += sl * this.ltr; }
      l += sendL; r += sendR;
      if (this.firL) l = this.fir(this.firL, this.hL, l);
      if (this.firR) r = this.fir(this.firR, this.hR, r);
      this.h = (this.h + 1) & 7;
      this.L[p] = l; this.R[p] = r;
      this.p = p + 1 === this.n ? 0 : p + 1;
    }
    clear() { this.L.fill(0); this.R.fill(0); this.hL.fill(0); this.hR.fill(0); }
  }

  // ── One synthesizer (the page runs two: ambience and action) ────────────
  class Synth {
    constructor(outRate, ears) {
      this.rate = outRate; this.ears = ears ? new globalThis.PhSpu.Ears(outRate) : null;
      this.voices = Array.from({ length: NUM_VOICES }, () => {
        const v = new Voice();
        Object.assign(v, { smp: null, layer: null, frame: 0, dec: new Int16Array(16), prev: new Int16Array(16), dpos: 16,
          gap: 0, gapTo: 0, gapAt: 0, gapMoving: false, w0: 0, w1: 0, w2: 0, w3: 0, acc: 0, gL: 0, gR: 0, wL: 0, wR: 0, dL: 0, dR: 0, dwL: 0, dwR: 0, ramp: 0 });
        return v;
      });
      this.samples = new Map(); this.eon = 0; this.evol = 0; this.attr = 0;
      this.verb = null; this.eo = [0, 0];
    }
    writeRam(addr, data) { this.samples.set(addr, parseSample(data)); }
    // key is "game|setting index" (see GAMES); "off" switches the reverb off.
    loadReverbPreset(key) {
      const [game, idx] = String(key).split('|'), g = GAMES[game];
      this.verb = g && idx !== 'off' && g.settings[+idx] ? new EadVerb(g.settings[+idx]) : null;
    }
    sleepReset() { if (this.ears) this.ears.clear(); if (this.verb) this.verb.clear(); }
    write16(addr, value) {
      const v = value & 0xFFFF, off = addr - REG_BASE;
      if (off >= 0 && off < 0x180) {
        const vo = this.voices[off >> 4];
        switch (off & 0xF) {
          case 0x0: vo.volL.write(v); if (this.ears) this.ears.place(vo); break;
          case 0x2: vo.volR.write(v); if (this.ears) this.ears.place(vo); break;
          case 0x4: vo.pitch = v; break;
          case 0x6: vo.ssa = v; break;
          case 0x8: vo.adsr1 = v; break;
          case 0xA: vo.adsr2 = v; break;
        }
        return;
      }
      switch (addr) {
        case 0x1F801D84: this.evol = (v << 16) >> 16; break;
        case 0x1F801D88: this.keyOn(v); break;
        case 0x1F801D8A: this.keyOn((v & 0xFF) << 16); break;
        case 0x1F801D8C: this.keyOff(v); break;
        case 0x1F801D8E: this.keyOff((v & 0xFF) << 16); break;
        case 0x1F801D98: this.eon = (this.eon & 0xFF0000) | v; break;
        case 0x1F801D9A: this.eon = (this.eon & 0xFFFF) | ((v & 0xFF) << 16); break;
        case 0x1F801DAA: this.attr = v; break;
      }
    }
    keyOn(mask) {
      for (let n = 0; n < NUM_VOICES; n++) {
        if (!(mask & (1 << n))) continue;
        const vo = this.voices[n];
        vo.smp = this.samples.get(vo.ssa * 8) || null;
        vo.layer = null; vo.frame = 0; vo.prev.fill(0); vo.dpos = 16; vo.w0 = vo.w1 = vo.w2 = vo.w3 = 0; vo.acc = 0;
        if (this.ears) this.ears.start(vo);
        vo.gL = vo.gR = vo.wL = vo.wR = 0; vo.ramp = 0;
        vo.env.level = 0; vo.enterAttack();
        if (!vo.smp) { vo.phase = 0; vo.env.level = 0; }
      }
    }
    keyOff(mask) { for (let n = 0; n < NUM_VOICES; n++) if ((mask & (1 << n)) && this.voices[n].phase !== 0) this.voices[n].enterRelease(); }

    // The next decoded sample of a voice (0 once a one-shot has ended).
    pull(vo) {
      if (vo.dpos >= 16) {
        const L = vo.layer;
        if (vo.frame >= L.nframes) {
          if (L.loopFrame < 0) { vo.phase = 0; vo.env.level = 0; return 0; }
          vo.frame = L.loopFrame; vo.prev.set(L.state);
        }
        decodeFrame(L.frames, vo.frame * 9, L.book, vo.prev, vo.dec);
        vo.prev.set(vo.dec); vo.frame++; vo.dpos = 0;
      }
      return vo.dec[vo.dpos++];
    }

    tick(out) {
      let dryL = 0, dryR = 0, auxL = 0, auxR = 0;
      // The page's wash level is the driver's reverb amount, 0 to 127.
      const wetK = Math.min(127, Math.max(0, Math.round(Math.abs(this.evol) / 0x7FFF * 127)));
      const verb = this.verb, ears = this.ears, eL = ears && ears.L, eR = ears && ears.R, ep = ears ? ears.p : 0;
      for (let n = 0; n < NUM_VOICES; n++) {
        const vo = this.voices[n];
        if (vo.phase === 0 && vo.env.level === 0) continue;
        const smp = vo.smp;
        // Pitch: the register's 4.12 ratio, carried to this output rate; above the resampler's
        // ceiling the octave-up layer plays at half the ratio (a keymap).
        // The layer is picked when the note starts, and only ever moves up (a slow drift across the
        // boundary must not flip it back and forth).
        let ratio = vo.pitch / 4096 * (smp.rate || this.rate) / this.rate;
        if (!vo.layer) vo.layer = ratio > MAX_RATIO && smp.layers[1] ? smp.layers[1] : smp.layers[0];
        else if (ratio > MAX_RATIO && vo.layer === smp.layers[0] && smp.layers[1]) {
          vo.layer = smp.layers[1]; vo.frame = Math.min(vo.layer.nframes - 1, vo.frame >> 1); vo.dpos = 16;
        }
        if (vo.layer !== smp.layers[0]) ratio /= 2;
        if (ratio > MAX_RATIO) ratio = MAX_RATIO;
        const step = Math.round(ratio * UNITY) * 2;
        const ph = (vo.acc & 0xFC00) >> 8;
        const s = (vo.w0 * LUT[ph] + vo.w1 * LUT[ph + 1] + vo.w2 * LUT[ph + 2] + vo.w3 * LUT[ph + 3]) / 32768;
        vo.acc += step;
        for (let k = vo.acc >> 16; k > 0; k--) { vo.w0 = vo.w1; vo.w1 = vo.w2; vo.w2 = vo.w3; vo.w3 = this.pull(vo); }
        vo.acc &= 0xFFFF;
        vo.tickAdsr();
        // The mixer: every 8 samples, new targets from the envelope, volume, pan, and send; ramped between.
        if (vo.ramp === 0) {
          const l = vo.volL.level, r = vo.volR.level, amp = vo.env.level / 32768 * Math.hypot(l, r) / 32768;
          const p = Math.round(Math.atan2(Math.abs(r), Math.abs(l)) / (Math.PI / 2) * 127);
          // EAD keeps the dry sound at full level and sends to the reverb linearly.
          const fx = (this.eon & (1 << n)) && verb ? wetK : 0;
          const dry = 1, wet = fx / 127;
          const pl = amp * EQ[p], pr = amp * EQ[127 - p];
          vo.dL = (pl * dry - vo.gL) / 8; vo.dR = (pr * dry - vo.gR) / 8; vo.dwL = (pl * wet - vo.wL) / 8; vo.dwR = (pr * wet - vo.wR) / 8;
          vo.ramp = 8;
        }
        vo.gL += vo.dL; vo.gR += vo.dR; vo.wL += vo.dwL; vo.wR += vo.dwR; vo.ramp--;
        const g = vo.gapAt, dl = s * vo.gL, dr = s * vo.gR;
        if (vo.gapMoving) ears.slide(vo, dl, dr);
        else if (g === 0) { dryL += dl; dryR += dr; }
        else if (g > 0) { eL[(ep + g) & 63] += dl; dryR += dr; }
        else { dryL += dl; eR[(ep - g) & 63] += dr; }
        auxL += s * vo.wL; auxR += s * vo.wR;
      }
      if (ears) { dryL += eL[ep]; dryR += eR[ep]; eL[ep] = 0; eR[ep] = 0; ears.p = (ep + 1) & 63; }
      let wL = 0, wR = 0;
      if (this.verb) { this.verb.step(auxL, auxR, this.eo); wL = this.eo[0]; wR = this.eo[1]; }
      const on = (this.attr & 0xC000) === 0xC000;
      out[0] = on ? dryL + wL : 0; out[1] = on ? dryR + wR : 0;
      return out;
    }
  }

  globalThis.PhN64 = { Synth, encodeVadpcm, parseSample, decodeFrame, aiRate, LUT, EQ, GAMES, LPF, VI_NTSC };
})();
