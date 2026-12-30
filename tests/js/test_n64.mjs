// N64 sound model tests: node --test tests/js/
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
for (const f of ['spu-tables.js', 'spu-core.js', 'n64-core.js']) {
  (0, eval)(fs.readFileSync(path.join(ROOT, 'static/js/sound', f), 'utf8') + `\n//# sourceURL=${f}`);
}
const N = globalThis.PhN64;

const VOICE = (n, r) => 0x1F801C00 + n * 0x10 + r;
const KON0 = 0x1F801D88, KON1 = 0x1F801D8A, KOF0 = 0x1F801D8C, KOF1 = 0x1F801D8E, EON0 = 0x1F801D98, EON1 = 0x1F801D9A, ATTR = 0x1F801DAA, EVOL = 0x1F801D84;
const RATE = N.aiRate(32000);
const sine = (len, cycles = 1, amp = 16000) => Float64Array.from({ length: len }, (_, i) => amp * Math.sin(2 * Math.PI * cycles * i / len));

function synth({ loop = true, wave = sine(64), ears = false } = {}) {
  const s = new N.Synth(RATE, ears);
  s.write16(ATTR, 0xC000);
  s.writeRam(0x1000, N.encodeVadpcm(wave, { loop, rate: Math.round(RATE) }));
  return s;
}
function note(s, n, { pitch = 0x1000, l = 0x3FFF, r = 0x3FFF, addr = 0x1000 } = {}) {
  s.write16(VOICE(n, 0), l); s.write16(VOICE(n, 2), r); s.write16(VOICE(n, 4), pitch); s.write16(VOICE(n, 6), addr >> 3);
  s.write16(VOICE(n, 8), 0x000F); s.write16(VOICE(n, 0xA), 0x1FC0);
  if (n < 16) s.write16(KON0, 1 << n); else s.write16(KON1, 1 << (n - 16));
}
function run(s, n) {
  const L = new Float64Array(n), R = new Float64Array(n), o = [0, 0];
  for (let i = 0; i < n; i++) { s.tick(o); L[i] = o[0]; R[i] = o[1]; }
  return { L, R };
}
const rms = a => Math.sqrt(a.reduce((t, v) => t + v * v, 0) / a.length);
const cycles = a => { let c = 0; for (let i = 1; i < a.length; i++) if (a[i - 1] < 0 && a[i] >= 0) c++; return c; };

test('the output rate is the video clock divided by a whole number', () => {
  assert.ok(Math.abs(RATE - 32006.45) < 0.01);
  assert.equal(N.VI_NTSC / N.aiRate(26800) % 1, 0);
});

test('the resampler table keeps the level: every phase adds up to about one', () => {
  for (let p = 0; p < 64; p++) {
    const sum = N.LUT[p * 4] + N.LUT[p * 4 + 1] + N.LUT[p * 4 + 2] + N.LUT[p * 4 + 3];
    assert.ok(Math.abs(sum / 32768 - 1) < 0.006, `phase ${p}: ${sum}`);
  }
});

test('the pan curve keeps the power', () => {
  for (let i = 0; i < 128; i++) assert.ok(Math.abs(N.EQ[i] ** 2 + N.EQ[127 - i] ** 2 - 1) < 1e-3);
});

test('a sample survives the encoder: noise well under the signal', () => {
  const src = Float64Array.from({ length: 1600 }, (_, i) => 9000 * Math.sin(i * 0.11) + 4000 * Math.sin(i * 0.37 + 1));
  const s = N.parseSample(N.encodeVadpcm(src, { rate: 32000 }));
  assert.equal(s.loop, false); assert.equal(s.rate, 32000); assert.equal(s.layers.length, 2);
  const L = s.layers[0], prev = new Int16Array(16), out = new Int16Array(16); let err = 0, sig = 0;
  for (let f = 0; f < L.nframes; f++) {
    N.decodeFrame(L.frames, f * 9, L.book, prev, out); prev.set(out);
    for (let i = 0; i < 16; i++) { err += (out[i] - src[f * 16 + i]) ** 2; sig += src[f * 16 + i] ** 2; }
  }
  assert.ok(10 * Math.log10(sig / err) > 25, `${10 * Math.log10(sig / err)} dB`);
});

test('silence, clipping, and a click all encode, and decoding never runs away', () => {
  const click = new Float64Array(320); click[5] = 60000; click[6] = -60000;
  for (const src of [new Float64Array(160), click, Float64Array.from({ length: 320 }, (_, i) => i % 2 ? 40000 : -40000), Float64Array.from({ length: 48 }, () => 12000)]) {
    const s = synth({ loop: false, wave: src }); note(s, 0);
    const { L } = run(s, 1000);
    assert.ok(L.every(Number.isFinite) && Math.max(...L.map(Math.abs)) <= 40000);
  }
});

test('a loop must be whole frames, and anything that is not a sample is refused', () => {
  assert.throws(() => N.encodeVadpcm(sine(100), { loop: true }), /multiple of 16/);
  assert.equal(N.parseSample(null), null);
  assert.equal(N.parseSample(new Uint8Array([1, 2, 3])), null);
});

test('a looped note holds its pitch, at its own rate and on the octave-up layer', () => {
  for (const [wave, pitch, ratio] of [[sine(64), 0x1000, 1], [sine(64), 0x1800, 1.5], [sine(64), 0x3000, 3], [sine(112), 0x2800, 2.5]]) {
    const s = synth({ wave }); note(s, 0, { pitch });
    run(s, 2000);
    const n = 32000, want = n / wave.length * ratio, got = cycles(run(s, n).L);
    assert.ok(Math.abs(got - want) <= want * 0.002 + 1, `${ratio}: ${got} for ${want}`);
  }
});

test('a glide past an octave moves to the higher layer without stopping', () => {
  const s = synth(); note(s, 0, { pitch: 0x1800 });
  run(s, 1000);
  s.write16(VOICE(0, 4), 0x2800);
  const { L } = run(s, 4000);
  assert.ok(rms(L) > 1000);
  assert.equal(s.voices[0].layer, s.voices[0].smp.layers[1]);
});

test('a one-shot ends by itself, and key off lets a loop go', () => {
  const once = synth({ loop: false, wave: sine(320, 5) }); note(once, 3);
  run(once, 2000);
  assert.equal(once.voices[3].phase, 0); assert.equal(rms(run(once, 100).L), 0);
  for (const n of [2, 20]) {
    const held = synth(); note(held, n);
    assert.ok(rms(run(held, 2000).L) > 1000);
    held.write16(n < 16 ? KOF0 : KOF1, n < 16 ? 1 << n : 1 << (n - 16));
    run(held, 64000);
    assert.ok(rms(run(held, 500).L) < 1);
  }
});

test('a note on an empty address is silent, not an error', () => {
  const s = synth(); note(s, 0, { addr: 0x8000 });
  assert.equal(rms(run(s, 500).L), 0);
});

test('volume places a note: hard left has nothing on the right', () => {
  const s = synth(); note(s, 0, { r: 0 });
  const { L, R } = run(s, 4000);
  assert.ok(rms(L) > 1000); assert.ok(rms(R) < rms(L) * 1e-3);
});

test('the time gap between the ears moves and clears', () => {
  const s = synth({ ears: true }); note(s, 0, { l: 0x3FFF, r: 0x0800 });
  const a = run(s, 3000);
  s.write16(VOICE(0, 0), 0x0800); s.write16(VOICE(0, 2), 0x3FFF);
  const b = run(s, 6000);
  assert.ok(rms(a.L) > rms(a.R) && rms(b.R.slice(4000)) > rms(b.L.slice(4000)));
  s.sleepReset();
  assert.ok(run(s, 500).L.every(Number.isFinite));
});

test('nothing comes out while the chip is muted', () => {
  const s = synth(); note(s, 0); s.write16(ATTR, 0);
  assert.equal(rms(run(s, 1000).L), 0);
});

test("every game's reverb rings on, fades, and stays bounded", () => {
  for (const [game, g] of Object.entries(N.GAMES)) g.settings.forEach((set, i) => {
    const s = synth({ loop: false, wave: sine(640, 9) });
    s.loadReverbPreset(`${game}|${i}`); assert.ok(s.verb, `${game} ${i}`);
    s.write16(EVOL, 0x7FFF); s.write16(EON0, 1); s.write16(EON1, 0);
    note(s, 0);
    run(s, 700);
    const tail = run(s, set[0] * 2), later = run(s, 400000).L.slice(-set[0]);
    assert.ok(rms(tail.L) > 10, `${game} ${i} is dry`);
    assert.ok(rms(later) < rms(tail.L) * 0.05, `${game} ${i} never fades`);
    s.sleepReset(); assert.equal(rms(run(s, set[0] + 10).L), 0);
  });
});

test('a reverb that does not exist, and "off", mean none', () => {
  const s = synth();
  for (const key of ['sf64|off', 'sf64|99', 'nothing|0', undefined]) { s.loadReverbPreset('sf64|0'); s.loadReverbPreset(key); assert.equal(s.verb, null); }
});

test('all 24 voices at once run faster than they play', () => {
  const s = synth({ ears: true }); s.loadReverbPreset('sf64|1'); s.write16(EVOL, 0x4000); s.write16(EON0, 0xFFFF); s.write16(EON1, 0xFF);
  for (let n = 0; n < 24; n++) note(s, n, { pitch: 0x800 + n * 0x180 });
  run(s, 8000);
  const t = performance.now(); run(s, 32000);
  assert.ok(performance.now() - t < 700, `${performance.now() - t} ms for a second of sound`);
});
