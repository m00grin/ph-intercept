// SPU model tests: node --test tests/js/
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');

// Loaded as plain scripts into this realm, as the AudioWorklet does (a vm
// sandbox would slow every global lookup and skew the load test).
function load() {
  for (const f of ['spu-tables.js', 'spu-core.js']) {
    (0, eval)(fs.readFileSync(path.join(ROOT, 'static/js/sound', f), 'utf8') + `\n//# sourceURL=${f}`);
  }
  return { T: globalThis.PH_SPU_TABLES, P: globalThis.PhSpu };
}
const { T, P } = load();

const VOICE = (n, r) => 0x1F801C00 + n * 0x10 + r;
const KON0 = 0x1F801D88, KOF0 = 0x1F801D8C, ATTR = 0x1F801DAA, EON0 = 0x1F801D98, NON0 = 0x1F801D94, PMON0 = 0x1F801D90;
const MVOLL = 0x1F801D80, MVOLR = 0x1F801D82, EVOLL = 0x1F801D84, EVOLR = 0x1F801D86;
// Attack linear, fastest; sustain level max, sustain never moves; release fastest linear.
const ADSR1_FAST = 0x000F, ADSR2_HOLD = 0x1FC0;

function chip() {
  const s = new P.SPU();
  s.write16(ATTR, 0xC000);
  s.write16(MVOLL, 0x3FFF); s.write16(MVOLR, 0x3FFF);
  return s;
}
function voice(s, n, addr, { pitch = 0x1000, adsr1 = ADSR1_FAST, adsr2 = ADSR2_HOLD, vol = 0x3FFF } = {}) {
  s.write16(VOICE(n, 0x0), vol); s.write16(VOICE(n, 0x2), vol);
  s.write16(VOICE(n, 0x4), pitch); s.write16(VOICE(n, 0x6), addr >> 3);
  s.write16(VOICE(n, 0x8), adsr1); s.write16(VOICE(n, 0xA), adsr2);
}
function run(s, n) {
  const L = new Int32Array(n), R = new Int32Array(n), o = [0, 0];
  for (let k = 0; k < n; k++) { s.tick(o); L[k] = o[0]; R[k] = o[1]; }
  return { L, R };
}
function sine(n, freq, amp = 20000, rate = 44100) {
  const a = new Int16Array(n);
  for (let k = 0; k < n; k++) a[k] = Math.round(amp * Math.sin(2 * Math.PI * freq * k / rate));
  return a;
}

test('Gaussian table: 512 entries, and each four-way sum is 7F7Fh..7F81h as the spec says', () => {
  assert.equal(T.GAUSS.length, 512);
  assert.equal(T.GAUSS[0], -1);
  assert.equal(T.GAUSS[511], 0x59B3);
  for (let i = 0; i < 256; i++) {
    const sum = T.GAUSS[i] + T.GAUSS[0xFF - i] + T.GAUSS[0x100 + i] + T.GAUSS[0x1FF - i];
    assert.ok(sum >= 0x7F7F && sum <= 0x7F81, `i=${i} sum=${sum.toString(16)}`);
  }
});

test('Reverb tables: ten presets of 32 registers, and a symmetric 39-tap FIR', () => {
  const keys = Object.keys(T.REVERB_PRESETS), sony = keys;
  assert.equal(sony.length, 10);
  for (const k of keys) assert.equal(T.REVERB_PRESETS[k].regs.length, 32, k);
  assert.deepEqual(Array.from(T.REVERB_PRESETS.room.regs.slice(0, 3)), [0x007D, 0x005B, 0x6D80]);
  assert.equal(T.REVERB_PRESETS.hall.size, 0xADE0);
  assert.equal(T.REVERB_FIR.length, 39);
  for (let k = 0; k < 39; k++) assert.equal(T.REVERB_FIR[k], T.REVERB_FIR[38 - k]);
  assert.equal(T.REVERB_FIR[19], 0x4000);
});

test('ADPCM decode: nibble 7 and 9 with shift 0, filter 0 give +7000h and -7000h', () => {
  const s = chip();
  const block = new Uint8Array(32);
  block[0] = 0x00; block[1] = 0;
  for (let j = 2; j < 16; j++) block[j] = 0x97;     // low nibble 7, high nibble 9
  block[17] = 7;                                    // silent self-loop after it
  s.writeRam(0x1000, block);
  voice(s, 0, 0x1000);
  s.write16(KON0, 1);
  const b = s.voices[0].buf;
  assert.equal(b[3], 0x7000);
  assert.equal(b[4], -0x7000);
});

test('ADPCM decode: shift 13..15 acts as 9, filter 5..7 as 4', () => {
  const s = chip();
  const block = new Uint8Array(32);
  block[0] = 0x0D; for (let j = 2; j < 16; j++) block[j] = 0x11; block[17] = 7;
  s.writeRam(0x1000, block); voice(s, 0, 0x1000); s.write16(KON0, 1);
  assert.equal(s.voices[0].buf[3], 1 << 3);
});

test('Encoder: a sine survives encode, decode, and interpolation above 30 dB SNR', () => {
  const pcm = sine(4410, 441);
  const adpcm = P.encodeAdpcm(pcm);
  assert.equal(adpcm.length % 16, 0);
  assert.equal(adpcm[adpcm.length - 16 + 1], 7, 'ends in a silent self-loop');
  const s = chip();
  s.writeRam(0x1000, adpcm);
  voice(s, 0, 0x1000);
  s.write16(KON0, 1);
  const { L } = run(s, 4000);
  let best = -Infinity;
  for (let lag = 0; lag < 6; lag++) {
    let sig = 0, err = 0;
    for (let k = 200; k < 3800; k++) {
      const x = pcm[k - lag] / 2; // voice and main volume each halve it
      sig += x * x; err += (x - L[k]) ** 2;
    }
    best = Math.max(best, 10 * Math.log10(sig / err));
  }
  assert.ok(best > 30, `SNR ${best.toFixed(1)} dB`);
});

test('Pitch 1000h plays one sample per tick: a block lasts 28 ticks', () => {
  const s = chip();
  s.writeRam(0x1000, P.encodeAdpcm(sine(28 * 10, 441), { loop: true }));
  voice(s, 0, 0x1000);
  s.write16(KON0, 1);
  run(s, 28);
  assert.equal(s.voices[0].cur, 0x1010);
  const h = chip();
  h.writeRam(0x1000, P.encodeAdpcm(sine(28 * 10, 441), { loop: true }));
  voice(h, 0, 0x1000, { pitch: 0x800 });
  h.write16(KON0, 1);
  run(h, 28);
  assert.equal(h.voices[0].cur, 0x1000, 'half speed is still in the first block');
  run(h, 28);
  assert.equal(h.voices[0].cur, 0x1010);
});

test('Pitch is capped at 4000h', () => {
  const s = chip();
  s.writeRam(0x1000, P.encodeAdpcm(sine(28 * 40, 441), { loop: true }));
  voice(s, 0, 0x1000, { pitch: 0xFFFF });
  s.write16(KON0, 1);
  run(s, 7);
  assert.equal(s.voices[0].cur, 0x1010, '4 samples a tick: 28 samples in 7 ticks');
});

test('One-shot: ENDX is set at the silent block and the voice falls silent', () => {
  const s = chip();
  s.writeRam(0x1000, P.encodeAdpcm(sine(280, 441)));
  voice(s, 0, 0x1000);
  s.write16(KON0, 1);
  assert.equal(s.read16(0x1F801D9C) & 1, 0);
  const { L } = run(s, 400);
  assert.equal(s.read16(0x1F801D9C) & 1, 1);
  assert.ok(L.slice(330).every(v => v === 0));
});

test('Looped sample keeps playing past its end, with ENDX set', () => {
  const s = chip();
  s.writeRam(0x1000, P.encodeAdpcm(sine(280, 441 * 2), { loop: true }));
  voice(s, 0, 0x1000);
  s.write16(KON0, 1);
  const { L } = run(s, 2000);
  assert.equal(s.read16(0x1F801D9C) & 1, 1);
  assert.ok(Math.max(...L.slice(1500)) > 5000);
});

test('ADSR: fastest linear attack is +7 << 11 a tick, then decay to the sustain level', () => {
  const s = chip();
  s.writeRam(0x1000, P.encodeAdpcm(sine(2800, 441), { loop: true }));
  voice(s, 0, 0x1000, { adsr1: 0x0000 | (0x0 << 4) | 0x7 }); // sustain level (7+1)*800h
  s.write16(KON0, 1);
  run(s, 1);
  assert.equal(s.voices[0].env.level, 7 << 11);
  run(s, 2);
  assert.equal(s.voices[0].env.level, 0x7FFF);
  run(s, 200);
  assert.ok(Math.abs(s.voices[0].env.level - 0x4000) < 0x300, `level ${s.voices[0].env.level.toString(16)}`);
});

test('ADSR: a rate with every bit set never moves', () => {
  const s = chip();
  s.writeRam(0x1000, P.encodeAdpcm(sine(2800, 441), { loop: true }));
  voice(s, 0, 0x1000, { adsr1: (0x1F << 10) | (3 << 8) | 0xF });
  s.write16(KON0, 1);
  run(s, 5000);
  assert.equal(s.voices[0].env.level, 0);
});

test('Key off: release runs down to zero and the voice turns off', () => {
  const s = chip();
  s.writeRam(0x1000, P.encodeAdpcm(sine(2800, 441), { loop: true }));
  voice(s, 0, 0x1000, { adsr2: ADSR2_HOLD | 0x0A }); // linear release, shift 10
  s.write16(KON0, 1);
  run(s, 50);
  s.write16(KOF0, 1);
  run(s, 20000);
  assert.equal(s.voices[0].env.level, 0);
  assert.equal(s.voices[0].phase, P.PHASE_OFF);
});

test('Exponential release reaches zero too', () => {
  const s = chip();
  s.writeRam(0x1000, P.encodeAdpcm(sine(2800, 441), { loop: true }));
  voice(s, 0, 0x1000, { adsr2: ADSR2_HOLD | 0x20 | 0x08 });
  s.write16(KON0, 1);
  run(s, 50);
  s.write16(KOF0, 1);
  run(s, 44100);
  assert.equal(s.voices[0].phase, P.PHASE_OFF);
});

test('Noise voice: the generator steps and is deterministic', () => {
  const a = chip(), b = chip();
  for (const s of [a, b]) {
    s.write16(ATTR, 0xC000 | (0xF << 10) | (3 << 8));
    s.writeRam(0x1000, P.encodeAdpcm(sine(2800, 441), { loop: true }));
    voice(s, 0, 0x1000);
    s.write16(NON0, 1);
    s.write16(KON0, 1);
  }
  const x = run(a, 500).L, y = run(b, 500).L;
  assert.deepEqual(Array.from(x), Array.from(y));
  assert.ok(new Set(Array.from(x.slice(100))).size > 50);
});

test('Muted SPU outputs silence', () => {
  const s = chip();
  s.write16(ATTR, 0x8000);
  s.writeRam(0x1000, P.encodeAdpcm(sine(2800, 441), { loop: true }));
  voice(s, 0, 0x1000); s.write16(KON0, 1);
  assert.ok(run(s, 500).L.every(v => v === 0));
});

test('Pitch modulation: voice 1 runs at a different rate when modulated by voice 0', () => {
  const make = pmon => {
    const s = chip();
    s.writeRam(0x1000, P.encodeAdpcm(sine(28 * 200, 30, 30000), { loop: true }));
    voice(s, 0, 0x1000, { vol: 0 });
    voice(s, 1, 0x1000);
    if (pmon) s.write16(PMON0, 2);
    s.write16(KON0, 3);
    run(s, 1000);  // first part of a cycle, while voice 0 is still positive
    return s.voices[1].cur;
  };
  assert.notEqual(make(true), make(false));
});

function impulseReverb(key, ticks) {
  const s = chip();
  s.write16(ATTR, 0xC080);
  s.loadReverbPreset(key);
  s.write16(EVOLL, 0x7FFF); s.write16(EVOLR, 0x7FFF);
  const imp = new Int16Array(28 * 4); for (let k = 0; k < 28; k++) imp[k] = 30000;
  s.writeRam(0x1000, P.encodeAdpcm(imp));
  voice(s, 0, 0x1000);
  s.write16(EON0, 1);
  s.write16(KON0, 1);
  return { s, ...run(s, ticks) };
}

test('Reverb: the hall preset leaves a tail long after the dry sound stops', () => {
  const { s, L, R } = impulseReverb('hall', 44100);
  const tail = L.slice(4410, 22050);
  assert.ok(tail.some(v => Math.abs(v) > 50), 'tail present');
  assert.ok([...L, ...R].every(v => v >= -32768 && v <= 32767));
  assert.ok(s.revCur >= s.esa * 8 && s.revCur < 0x80000);
});

test('Reverb: the off preset adds nothing after the dry sound', () => {
  const { L } = impulseReverb('reverb_off', 8000);
  assert.ok(L.slice(1000).every(v => v === 0));
});

test('Reverb: chaos echo stays inside 16-bit range', () => {
  const { L, R } = impulseReverb('chaos_echo', 44100);
  assert.ok([...L, ...R].every(v => v >= -32768 && v <= 32767));
});

test('Every preset runs without leaving its work area', () => {
  for (const key of Object.keys(T.REVERB_PRESETS)) {
    const { s } = impulseReverb(key, 4000);
    assert.ok(s.revCur >= s.esa * 8 && s.revCur < 0x80000, key);
  }
});

test('Load: one second of 24 voices with reverb renders far faster than real time', () => {
  const s = chip();
  s.write16(ATTR, 0xC080);
  s.loadReverbPreset('studio_large');
  s.write16(EVOLL, 0x3000); s.write16(EVOLR, 0x3000);
  s.writeRam(0x1000, P.encodeAdpcm(sine(28 * 100, 441, 3000), { loop: true }));
  for (let n = 0; n < 24; n++) voice(s, n, 0x1000, { pitch: 0x800 + n * 0x40, vol: 0x0800 });
  s.write16(EON0, 0xFFFF); s.write16(0x1F801D9A, 0xFF);
  s.write16(KON0, 0xFFFF); s.write16(0x1F801D8A, 0xFF);
  const L = new Float32Array(44100), R = new Float32Array(44100);
  s.render(L, R, 1000);
  const t0 = performance.now();
  s.render(L, R, 44100);
  const ms = performance.now() - t0;
  console.log(`    1 s of 24 voices + reverb rendered in ${ms.toFixed(1)} ms`);
  assert.ok(ms < 250, `${ms} ms`);
});

test('Looped samples decode the same on every pass after the first (no seam glitch)', () => {
  for (const harmonics of [[[1, 1]], [[1, 1], [2, 0.32], [3, 0.12], [4, 0.05], [5, 0.02]], [[1, 1], [2, 0.3], [3, 0.2], [4, 0.15], [5, 0.1], [6, 0.08], [7, 0.06]]]) {
    const len = 224, pcm = new Int16Array(len);
    let peak = 0; const tmp = [];
    for (let k = 0; k < len; k++) { let v = 0; for (const [h, a] of harmonics) v += a * Math.sin(2 * Math.PI * h * k / len); tmp.push(v); peak = Math.max(peak, Math.abs(v)); }
    tmp.forEach((v, k) => { pcm[k] = Math.round(v / peak * 26000); });
    const s = chip();
    s.writeRam(0x1000, P.encodeAdpcm(pcm, { loop: true }));
    const vo = s.voices[0]; vo.ssa = 0x200; vo.pitch = 0x1000; s.keyOn(1);
    const dec = []; const grab = () => { for (let j = 3; j < 31; j++) dec.push(vo.buf[j]); };
    grab(); for (let b = 0; b < 8 * 12 - 1; b++) { s.nextBlock(0, vo); grab(); }
    let worst = 0;
    for (let c = 2; c < 12; c++) for (let i = 0; i < len; i++) worst = Math.max(worst, Math.abs(dec[c * len + i] - pcm[i]));
    assert.ok(worst < 400, `loop error ${worst} of 26000`);
  }
});
