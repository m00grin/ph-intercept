// Runs SPU models in the audio thread. Load spu-tables.js and spu-core.js
// into the same AudioWorklet first. processorOptions.cores sets how many chips
// run side by side (each with its own RAM, voices, and reverb), summed to one
// stereo output. The page drives them with messages:
//   { op: 'ram', core, addr, data }        write bytes to a core's sound RAM (on the PS2, the shared RAM)
//   { op: 'regs', core, list: [[a, v]] }   write 16-bit registers, in order
//   { op: 'reverb', core, key }            load a reverb preset into a core
//   'regs' may carry delay (ms): the writes then happen that much later, counted
//   in chip samples (immune to browser timer throttling), skipped if guard {n, g}
//   no longer matches the generation set by a later message's gen [[n, g]].
// and receives { op: 'status', env, endx, dt } 50 times a second, where env holds
// 24 envelope levels per core, core after core, and dt is the audio time (ms)
// since the last status, a clock that keeps running in background tabs.
// processorOptions.chipRate clocks the chips: 44100 (the PS1's clock) or 48000
// (the PS2's output rate). When it equals the device rate nothing is converted.
(function () {
  const { SPU } = globalThis.PhSpu;

  // Rate converter, for a device that doesn't run at the chip's rate (a 96 or 192 kHz DAC, or an odd rate).
  // A Kaiser-windowed sinc designed for the actual two rates: flat to 20 kHz (or 90% of the lower Nyquist,
  // whichever is lower), at least 140 dB down from the lower Nyquist on, so every image or alias is buried
  // under the noise of a 24-bit DAC. Length from Kaiser's formula (up to 256 taps). An exact 2x or 4x step
  // uses exact filter phases, nothing interpolated; any other ratio takes 4096 phases, blended linearly
  // (the blend's error is under -140 dB at that spacing). All in 64-bit floats.
  const STOP_DB = 140, MAX_TAPS = 256;
  function i0(x) { let s = 1, t = 1; for (let k = 1; k < 60; k++) { t *= (x / (2 * k)) * (x / (2 * k)); s += t; if (t < 1e-20 * s) break; } return s; }
  function designConverter(chipRate, devRate) {
    const edge = Math.min(chipRate, devRate) / 2, fpass = Math.min(20000, edge * 0.9), fstop = edge;
    const fc = (fpass + fstop) / 2 / chipRate, df = (fstop - fpass) / chipRate; // in cycles per chip sample
    const beta = 0.1102 * (STOP_DB - 8.7);
    const taps = Math.min(MAX_TAPS, (Math.ceil((STOP_DB - 7.95) / (14.36 * df)) + 7) & ~7);
    const L = devRate / chipRate, exact = Number.isInteger(L) && L <= 8;
    const phases = exact ? L : 4096, t = new Float64Array((phases + 1) * taps), ib = i0(beta);
    for (let ph = 0; ph <= phases; ph++) {
      const frac = ph / phases; let sum = 0;
      for (let k = 0; k < taps; k++) {
        const x = k - (taps / 2 - 1) - frac, u = (k - frac + 1) / taps * 2 - 1;
        const sinc = x === 0 ? 2 * fc : Math.sin(2 * Math.PI * fc * x) / (Math.PI * x);
        const win = Math.abs(u) >= 1 ? 0 : i0(beta * Math.sqrt(1 - u * u)) / ib;
        t[ph * taps + k] = sinc * win; sum += t[ph * taps + k];
      }
      for (let k = 0; k < taps; k++) t[ph * taps + k] /= sum;
    }
    return { table: t, taps, phases, exact, fpass, fstop };
  }

  class PhSpuProcessor extends AudioWorkletProcessor {
    constructor(options) {
      super();
      const n = Math.max(1, Math.min(2, (options.processorOptions && options.processorOptions.cores) || 1));
      const chipRate = (options.processorOptions && options.processorOptions.chipRate) || 44100;
      // Which hardware runs here: the PlayStation chip, or (Crystal's N64 processing) the Nintendo 64 model
      // in n64-core.js. Both take the same register writes, sample uploads, and room settings.
      const engine = (options.processorOptions && options.processorOptions.engine) || 'ps1';
      // Deep space's PS2 is one SPU2: both cores share a single 2 MB sound RAM. The PS1 scapes run two
      // separate PS1 chips with 512 KB each.
      const mem = engine === 'ps2' ? globalThis.PhSpu.spu2Memory(true) : null;
      this.cores = Array.from({ length: n }, (_, c) => engine === 'n64' ? new globalThis.PhN64.Synth(chipRate, true) : new SPU(mem ? { precise: true, ears: chipRate, spu2: mem, core: c } : { precise: true, ears: chipRate }));
      this.o = [0, 0];
      this.ratio = chipRate / sampleRate;   // chip samples per output sample
      if (this.ratio !== 1) {
        this.cv = designConverter(chipRate, sampleRate);
        this.histL = new Float64Array(this.cv.taps * 2); this.histR = new Float64Array(this.cv.taps * 2);
        this.hpos = 0; this.frac = 0;
      }
      this.env = new Int16Array(24 * n);
      // The floor: a 4th-order Butterworth high-pass at 14 Hz on the summed output (two biquads).
      // Flat in the audible bass (-0.04 dB at 25 Hz, -0.01 at 31), -36 dB at 5 Hz, so the chip's
      // slow ADPCM drift and any infrasound never reach the speakers.
      this.hp = [0.5411961, 1.3065630].map(Q => {
        const w0 = 2 * Math.PI * 14 / chipRate, cw = Math.cos(w0), al = Math.sin(w0) / (2 * Q), a0 = 1 + al;
        return { b0: (1 + cw) / 2 / a0, b1: -(1 + cw) / a0, b2: (1 + cw) / 2 / a0, a1: -2 * cw / a0, a2: (1 - al) / a0 };
      });
      // And a ceiling: an 8th-order Butterworth low-pass (four biquads) at 20.5 kHz, or 46.5% of a lower chip rate
      // (the N64's 32 kHz: 14.9 kHz). It removes the faint images the half-rate reverb leaves near Nyquist and
      // leaves the audible top alone: flat within 0.01 dB to 19 kHz, -0.45 dB at 20 kHz (at 48 kHz). It adds
      // nothing; the chip's own softness on top (its Gaussian interpolation) is the console's, untouched. (It was a
      // 2nd-order at 18 kHz: -0.6 dB at 15 kHz, -3 dB at 18 kHz, -8 dB at 20 kHz.)
      {
        const fc = Math.min(20500, chipRate * 0.465);
        for (const Q of [0.5097956, 0.6013449, 0.8999762, 2.5629154]) {
          const w0 = 2 * Math.PI * fc / chipRate, cw = Math.cos(w0), al = Math.sin(w0) / (2 * Q), a0 = 1 + al;
          this.hp.push({ b0: (1 - cw) / 2 / a0, b1: (1 - cw) / a0, b2: (1 - cw) / 2 / a0, a1: -2 * cw / a0, a2: (1 - al) / a0 });
        }
      }
      // A low shelf: the sub bass comes down a little (bass, in dB, below about 75 Hz), so it's still there on good speakers
      // and headphones but doesn't use up the level the rest could have.
      const bass = (options.processorOptions && options.processorOptions.bass) || 0;
      if (bass) {
        const A = Math.pow(10, bass / 40), w0 = 2 * Math.PI * 75 / chipRate, cw = Math.cos(w0), q = 2 * Math.sqrt(A) * Math.sin(w0) / Math.SQRT2, a0 = (A + 1) + (A - 1) * cw + q;
        this.hp.push({ b0: A * ((A + 1) - (A - 1) * cw + q) / a0, b1: 2 * A * ((A - 1) - (A + 1) * cw) / a0, b2: A * ((A + 1) - (A - 1) * cw - q) / a0, a1: -2 * ((A - 1) + (A + 1) * cw) / a0, a2: ((A + 1) + (A - 1) * cw - q) / a0 });
      }
      this.setEars(!(options.processorOptions && options.processorOptions.mono));
      this.hpL = this.hp.map(() => [0, 0, 0, 0]); this.hpR = this.hp.map(() => [0, 0, 0, 0]);
      this.statusEvery = Math.round(sampleRate / 50);
      this.sinceStatus = 0;
      this.chipRate = chipRate; this.chipSamples = 0; this.lastStatusAt = 0;
      this.queue = []; this.gen = this.cores.map(() => new Int32Array(24));
      // A core with every voice off and its reverb tail below -96 dBFS for a second goes to sleep:
      // its reverb memory is cleared (so it wakes from true silence) and it stops computing until
      // the page writes to it again. Saves most of the CPU in quiet stretches.
      this.asleep = new Uint8Array(n); this.quiet = new Float64Array(n); this.cmax = new Float64Array(n);
      this.port.onmessage = e => this.handle(e.data);
      this.peak = 0; this.sumsq = 0; this.nsq = 0; this.sqL = 0; this.sqR = 0; this.sLR = 0; this.pkL = 0; this.pkR = 0;
      // Time spent in process(), for the page's resource readout. Date.now() is only whole milliseconds,
      // but a quantum's start lands anywhere within one, so the sum is right on average.
      this.clock = globalThis.performance && performance.now ? () => performance.now() : () => Date.now();
      this.busy = 0;
      this.chain = -0; this.chainTarget = -0; // -0: doubles from the start (see extWetL in spu-core.js) this.chainK = 1 - Math.exp(-1 / (0.05 * chipRate));
      this.port.postMessage({ op: 'hello', version: 21 }); // must match WORKLET_VERSION in sound.js
    }

    handle(m) {
      const spu = this.cores[m.core || 0];
      try {
        if (!spu) throw new Error('no core ' + m.core);
        if (m.op === 'ram') spu.writeRam(m.addr, m.data);
        else if (m.op === 'regs') {
          if (m.gen) for (const [n, g] of m.gen) this.gen[m.core || 0][n] = g;
          this.wake(m.core || 0);
          if (m.delay > 0) this.queue.push({ at: this.chipSamples + Math.round(m.delay * this.chipRate / 1000), core: m.core || 0, list: m.list, guard: m.guard });
          else for (const [a, v] of m.list) spu.write16(a, v);
        }
        // A newer switch drops what an earlier one still has queued: its reverb fades and room swap on this core
        // (addrs = EVOLL/EVOLR, reverb: true), or a pending chain change (chain: true). Without this, a quick
        // Nebula -> Deep space -> Nebula left a delayed chain-on firing in Nebula, and fades could interleave.
        else if (m.op === 'dropq') {
          const ad = new Set(m.addrs || []), c = m.core || 0;
          this.queue = this.queue.filter(q => !((m.chain && q.chain != null) || (q.core === c && ((m.reverb && q.reverb) || (ad.size && q.list && q.list.every(([a]) => ad.has(a)))))));
        }
        else if (m.op === 'ears') this.setEars(!!m.on);
        else if (m.op === 'reverb') {
          // A room swap can be timed (the page fades the reverb out first, then swaps it while silent).
          if (m.delay > 0) this.queue.push({ at: this.chipSamples + Math.round(m.delay * this.chipRate / 1000), core: m.core || 0, reverb: m.key });
          else spu.loadReverbPreset(m.key);
        }
        // The chain amount glides there (see chip()), by default over about 50 ms; a switch into a chained
        // scape can ask for a later, slower glide (delay and ms), so it blends in once the new rooms settle.
        else if (m.op === 'chain') {
          if (m.delay > 0) this.queue.push({ at: this.chipSamples + Math.round(m.delay * this.chipRate / 1000), core: 1, chain: +m.amount || 0, ms: m.ms });
          else this.setChain(+m.amount || 0, m.ms);
        }
      } catch (err) {
        this.port.postMessage({ op: 'error', message: String(err && err.message || err) });
      }
    }

    // One chip sample into this.sl / this.sr, all cores summed (float, so the sum never clips here).
    chip() {
      let l = 0, r = 0;
      const o = this.o;
      for (let c = 0; c < this.cores.length; c++) {
        // PS2 (SPU2) chaining: core 0's whole output (voices and its reverb) also feeds core 1's reverb.
        if (c === 1 && this.chain !== this.chainTarget) {
          // The chain amount glides over about 50 ms, so switching it on or off never steps.
          this.chain += (this.chainTarget - this.chain) * this.chainK;
          if (Math.abs(this.chain - this.chainTarget) < 1e-4) { this.chain = this.chainTarget; if (!this.chain) this.cores[1].extWetL = this.cores[1].extWetR = 0; }
        }
        if (c === 1) {
          // Always run (times 0 when the chain is off), so turning the chain on starts no new code path:
          // a first-time branch here made V8 recompile the chip loop mid-stream (a one-off audio-thread spike).
          const cl = l * this.chain, cr = r * this.chain;
          this.cores[1].extWetL = cl; this.cores[1].extWetR = cr;
          if (this.asleep[1] && (cl > 1 || cl < -1 || cr > 1 || cr < -1)) this.wake(1);
        }
        if (this.asleep[c]) continue;
        this.cores[c].tick(o); l += o[0]; r += o[1];
        const a = Math.abs(o[0]) + Math.abs(o[1]); if (a > this.cmax[c]) this.cmax[c] = a;
      }
      this.sl = this.highpass(l, this.hpL) / 32768; this.sr = this.highpass(r, this.hpR) / 32768;
      this.chipSamples++;
    }

    highpass(x, zs) {
      for (let i = 0; i < this.hp.length; i++) {
        const f = this.hp[i], z = zs[i], y = f.b0 * x + f.b1 * z[0] + f.b2 * z[1] - f.a1 * z[2] - f.a2 * z[3];
        z[1] = z[0]; z[0] = x; z[3] = z[2]; z[2] = y; x = y;
      }
      return x;
    }

    // The time gap between the ears, off when both sides play through one speaker (it would only comb there).
    setEars(on) { for (const c of this.cores) if (c.ears) c.ears.set(on, c.voices); }

    wake(c) { if (this.asleep[c]) { this.asleep[c] = 0; this.quiet[c] = 0; } }

    // Once per render quantum: count how long each core has been silent with no voice running.
    sleepCheck(frames) {
      for (let c = 0; c < this.cores.length; c++) {
        if (this.asleep[c]) continue;
        const spu = this.cores[c];
        let idle = this.cmax[c] < 1;
        if (idle) for (let n = 0; n < 24; n++) { const v = spu.voices[n]; if (v.phase !== 0 || v.env.level !== 0) { idle = false; break; } }
        this.cmax[c] = 0;
        this.quiet[c] = idle ? this.quiet[c] + frames : 0;
        if (this.quiet[c] >= sampleRate) {
          this.asleep[c] = 1;
          spu.sleepReset();
        }
      }
    }

    runQueue() {
      if (!this.queue.length) return;
      const keep = [];
      for (const q of this.queue) {
        if (q.at > this.chipSamples) { keep.push(q); continue; }
        if (q.guard && this.gen[q.core][q.guard.n] !== q.guard.g) continue;
        if (q.reverb) { this.wake(q.core); this.cores[q.core].loadReverbPreset(q.reverb); continue; }
        if (q.chain != null) { this.setChain(q.chain, q.ms); continue; }
        this.wake(q.core);
        for (const [a, v] of q.list) this.cores[q.core].write16(a, v);
      }
      this.queue = keep;
    }

    setChain(amount, ms) {
      this.chainTarget = amount;
      this.chainK = 1 - Math.exp(-1 / ((ms > 0 ? ms / 1000 : 0.05) * this.chipRate));
    }

    process(inputs, outputs) {
      const began = this.clock();
      this.runQueue();
      const out = outputs[0];
      const L = out[0], R = out[1] || out[0];
      if (this.ratio === 1) {
        for (let k = 0; k < L.length; k++) { this.chip(); L[k] = this.sl; R[k] = this.sr; }
      } else {
        const { table: T, taps: N, phases: P, exact } = this.cv, hl = this.histL, hr = this.histR;
        for (let k = 0; k < L.length; k++) {
          this.frac += this.ratio;
          while (this.frac >= 1) {
            this.chip();
            this.hpos = (this.hpos + 1) % N;
            hl[this.hpos] = hl[this.hpos + N] = this.sl;
            hr[this.hpos] = hr[this.hpos + N] = this.sr;
            this.frac -= 1;
          }
          const base = this.hpos + 1;
          let l = 0, r = 0;
          if (exact) {
            // An exact 2x or 4x step: frac only takes the values 0, 1/L, 2/L ..., each an exact phase.
            const a = Math.round(this.frac * P) * N;
            for (let j = 0; j < N; j++) { const c = T[a + j]; l += c * hl[base + j]; r += c * hr[base + j]; }
          } else {
            const pf = this.frac * P, p0 = pf | 0, w = pf - p0, a = p0 * N, b = a + N;
            for (let j = 0; j < N; j++) { const c = T[a + j] + (T[b + j] - T[a + j]) * w; l += c * hl[base + j]; r += c * hr[base + j]; }
          }
          L[k] = l; R[k] = r;
        }
      }
      this.sleepCheck(L.length);
      // Output level since the last status (peak and mean square, both channels together for the listening
      // tap, and each side for the Sound lab's VU meters).
      for (let k = 0; k < L.length; k++) {
        const a = L[k], b = R[k], aa = Math.abs(a), bb = Math.abs(b);
        this.sqL += a * a; this.sqR += b * b; this.sLR += a * b;
        if (aa > this.pkL) this.pkL = aa;
        if (bb > this.pkR) this.pkR = bb;
      }
      this.sumsq = this.sqL + this.sqR; this.peak = Math.max(this.pkL, this.pkR);
      this.nsq += 2 * L.length;
      this.sinceStatus += L.length;
      if (this.sinceStatus >= this.statusEvery) {
        this.sinceStatus = 0;
        for (let c = 0; c < this.cores.length; c++) for (let n = 0; n < 24; n++) this.env[c * 24 + n] = this.cores[c].voices[n].env.level;
        let endx = 0;
        for (let c = 0; c < this.cores.length; c++) endx += this.cores[c].endx;
        const dt = (this.chipSamples - this.lastStatusAt) * 1000 / this.chipRate;
        this.lastStatusAt = this.chipSamples;
        this.port.postMessage({ op: 'status', env: this.env, endx, dt, ign: this.cores.reduce((a, c) => a + (c.ps1Ignored || 0), 0), peak: this.peak, ms: this.sumsq / Math.max(1, this.nsq), lr: [this.sqL * 2 / Math.max(1, this.nsq), this.sqR * 2 / Math.max(1, this.nsq), this.pkL, this.pkR, this.sLR * 2 / Math.max(1, this.nsq)], busy: this.busy, asleep: Array.from(this.asleep) });
        this.peak = 0; this.sumsq = 0; this.nsq = 0; this.busy = 0; this.sqL = 0; this.sqR = 0; this.sLR = 0; this.pkL = 0; this.pkR = 0;
      }
      this.busy += this.clock() - began;
      return true;
    }
  }

  registerProcessor('ph-spu', PhSpuProcessor);

  // The Sound lab's recorder: the last few seconds (processorOptions.seconds, default 15) of exactly what
  // the page sends to the speakers, kept in a loop; 'dump' sends a copy back, oldest sample first.
  // The output guard, the last stage before the speakers (after every level setting): a safety ceiling at -1 dBTP
  // that is exactly transparent until it's needed. Each sample is delayed 1 ms (the lookahead); when a sample comes
  // within 6 dB of the ceiling, its true peak is estimated (4x oversampled, a 48-tap windowed-sinc interpolator, as
  // true peak is defined), and if anything in the next 1 ms would cross -1 dBTP the gain eases down over that
  // millisecond and back up over about 100 ms. Otherwise the gain is exactly 1.0 and the output is the input,
  // bit for bit. (It replaces the browser's compressor: same ceiling, but that one added +0.57 dB, delayed 6 ms,
  // and watched sample peaks only.) Reports its true peak and any reduction about 10 times a second.
  registerProcessor('ph-guard', class extends AudioWorkletProcessor {
    constructor() {
      super();
      this.L = Math.max(16, Math.round(sampleRate * 0.001));
      this.dl = new Float32Array(this.L + 1); this.dr = new Float32Array(this.L + 1); this.req = new Float32Array(this.L + 1).fill(1);
      this.w = 0; this.g = 1; this.low = 0;
      this.ceil = Math.pow(10, -1.2 / 20); this.pre = Math.pow(10, -7 / 20); // aims 0.2 dB under -1 dBTP: the short 4x interpolator can read the worst inter-sample peaks about 0.1 dB low
      this.kA = 1 - Math.exp(-5 / this.L); this.kR = 1 - Math.exp(-1 / (0.1 * sampleRate));
      // 4x interpolator: phases 1..3 between samples, 12 taps each (Kaiser window, beta 8)
      const T = 12, beta = 8, i0 = x => { let s = 1, t = 1; for (let k = 1; k < 40; k++) { t *= (x / (2 * k)) ** 2; s += t; } return s; };
      this.ph = [1, 2, 3].map(p => { const f = p / 4, c = new Float64Array(T); let sum = 0;
        for (let k = 0; k < T; k++) { const x = k - (T / 2 - 1) - f, u = (k - f + 1) / T * 2 - 1; const sinc = x === 0 ? 1 : Math.sin(Math.PI * x) / (Math.PI * x);
          c[k] = sinc * (Math.abs(u) < 1 ? i0(beta * Math.sqrt(1 - u * u)) / i0(beta) : 0); sum += c[k]; }
        for (let k = 0; k < T; k++) c[k] /= sum; return c; });
      this.hl = new Float64Array(T * 2); this.hr = new Float64Array(T * 2); this.hp = 0; this.T = T;
      this.tpMax = 0; this.minG = 1; this.since = 0;
    }
    truePeak(h, pos) {
      let m = 0;
      for (const c of this.ph) { let y = 0; for (let k = 0; k < this.T; k++) y += c[k] * h[pos + 1 + k]; m = Math.max(m, Math.abs(y)); }
      return m;
    }
    process(inputs, outputs) {
      const inp = inputs[0], out = outputs[0], n = out[0].length;
      const xl = inp && inp[0] ? inp[0] : null, xr = inp && inp[1] ? inp[1] : xl;
      const L = this.L, oL = out[0], oR = out[1] || out[0];
      for (let k = 0; k < n; k++) {
        const a = xl ? xl[k] : 0, b = xr ? xr[k] : 0;
        this.hp = (this.hp + 1) % this.T; this.hl[this.hp] = this.hl[this.hp + this.T] = a; this.hr[this.hp] = this.hr[this.hp + this.T] = b;
        let r = 1;
        const sp = Math.max(Math.abs(a), Math.abs(b));
        if (sp > this.pre) {
          const tp = Math.max(sp, this.truePeak(this.hl, this.hp), this.truePeak(this.hr, this.hp));
          if (tp > this.tpMax) this.tpMax = tp;
          if (tp > this.ceil) { r = this.ceil / tp; this.low = L + 1; }
        } else if (sp > this.tpMax) this.tpMax = sp;
        const w = this.w; this.dl[w] = a; this.dr[w] = b; this.req[w] = r;
        let wm = 1;
        if (this.low > 0) { this.low--; for (let j = 0; j <= L; j++) if (this.req[j] < wm) wm = this.req[j]; }
        if (wm < this.g) this.g += (wm - this.g) * this.kA;
        else if (this.g < 1) { this.g += (1 - this.g) * this.kR; if (1 - this.g < 1e-7) this.g = 1; }
        const rd = (w + 1) % (L + 1); // the oldest sample in the line: delayed by L
        oL[k] = this.dl[rd] * this.g; oR[k] = this.dr[rd] * this.g;
        if (this.g < this.minG) this.minG = this.g;
        this.w = rd;
      }
      if ((this.since += n) >= sampleRate / 10) {
        this.port.postMessage({ op: 'guard', tp: this.tpMax, red: this.minG });
        this.since = 0; this.tpMax = 0; this.minG = 1;
      }
      return true;
    }
  });

  registerProcessor('ph-rec', class extends AudioWorkletProcessor {
    constructor(o) {
      super();
      const s = (o && o.processorOptions && o.processorOptions.seconds) || 15;
      this.n = Math.round(sampleRate * s); this.L = new Float32Array(this.n); this.R = new Float32Array(this.n); this.pos = 0; this.filled = 0;
      this.port.onmessage = e => {
        if (e.data !== 'dump') return;
        const n = this.filled, L = new Float32Array(n), R = new Float32Array(n), start = (this.pos - n + this.n) % this.n;
        for (let k = 0; k < n; k++) { const j = (start + k) % this.n; L[k] = this.L[j]; R[k] = this.R[j]; }
        this.port.postMessage({ L, R, rate: sampleRate }, [L.buffer, R.buffer]);
      };
    }
    process(inputs) {
      const c = inputs[0];
      if (c && c[0]) {
        const a = c[0], b = c[1] || c[0];
        for (let k = 0; k < a.length; k++) { this.L[this.pos] = a[k]; this.R[this.pos] = b[k]; this.pos = (this.pos + 1) % this.n; }
        this.filled = Math.min(this.n, this.filled + a.length);
      }
      return true;
    }
  });
})();
