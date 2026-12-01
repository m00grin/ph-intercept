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
      this.cores = Array.from({ length: n }, (_, c) => engine === 'n64' ? new globalThis.PhN64.Synth(chipRate) : new SPU(mem ? { precise: true, spu2: mem, core: c } : { precise: true }));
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
      // And a ceiling: a 2nd-order Butterworth low-pass at 18 kHz (-0.01 dB at 4 kHz, the top of
      // the actual content) that removes the faint image the half-rate reverb leaves near Nyquist.
      {
        const w0 = 2 * Math.PI * Math.min(18000, chipRate * 0.42) / chipRate, cw = Math.cos(w0), al = Math.sin(w0) / (2 * Math.SQRT1_2), a0 = 1 + al;
        this.hp.push({ b0: (1 - cw) / 2 / a0, b1: (1 - cw) / a0, b2: (1 - cw) / 2 / a0, a1: -2 * cw / a0, a2: (1 - al) / a0 });
      }
      this.hpL = [[0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]]; this.hpR = [[0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]];
      this.statusEvery = Math.round(sampleRate / 50);
      this.sinceStatus = 0;
      this.chipRate = chipRate; this.chipSamples = 0; this.lastStatusAt = 0;
      this.queue = []; this.xq = []; this.gen = this.cores.map(() => new Int32Array(24));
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
      this.port.postMessage({ op: 'hello', version: 18 }); // must match WORKLET_VERSION in sound.js
    }

    handle(m) {
      const spu = this.cores[m.core || 0];
      try {
        if (!spu) throw new Error('no core ' + m.core);
        if (m.op === 'ram') spu.writeRam(m.addr, m.data);
        else if (m.op === 'regs') {
          if (m.gen) for (const [n, g] of m.gen) this.gen[m.core || 0][n] = g;
          this.wake(m.core || 0);
          // exact: applied on the exact chip sample (checked every sample), for the Haas pairs' sub-millisecond
          // offsets; everything else is applied at the start of the next 128-sample render block, as always.
          if (m.delay > 0 && m.exact) { this.xq.push({ at: this.chipSamples + Math.round(m.delay * this.chipRate / 1000), core: m.core || 0, list: m.list, guard: m.guard }); this.xq.sort((a, b) => a.at - b.at); }
          else if (m.delay > 0) this.queue.push({ at: this.chipSamples + Math.round(m.delay * this.chipRate / 1000), core: m.core || 0, list: m.list, guard: m.guard });
          else for (const [a, v] of m.list) spu.write16(a, v);
        }
        // A newer switch drops what an earlier one still has queued: its reverb fades and room swap on this core
        // (addrs = EVOLL/EVOLR, reverb: true), or a pending chain change (chain: true). Without this, a quick
        // Nebula -> Deep space -> Nebula left a delayed chain-on firing in Nebula, and fades could interleave.
        else if (m.op === 'dropq') {
          const ad = new Set(m.addrs || []), c = m.core || 0;
          this.queue = this.queue.filter(q => !((m.chain && q.chain != null) || (q.core === c && ((m.reverb && q.reverb) || (ad.size && q.list && q.list.every(([a]) => ad.has(a)))))));
        }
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
      if (this.xq.length && this.xq[0].at <= this.chipSamples) this.runExact();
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

    runExact() {
      const xq = this.xq;
      while (xq.length && xq[0].at <= this.chipSamples) {
        const q = xq.shift();
        if (q.guard && this.gen[q.core][q.guard.n] !== q.guard.g) continue;
        this.wake(q.core);
        for (const [a, v] of q.list) this.cores[q.core].write16(a, v);
      }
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
