// Runs SPU models in the audio thread. Load spu-tables.js and spu-core.js
// into the same AudioWorklet first. processorOptions.cores sets how many chips
// run side by side (each with its own RAM, voices, and reverb), summed to one
// stereo output. The page drives them with messages:
//   { op: 'ram', core, addr, data }        write bytes to a core's sound RAM
//   { op: 'regs', core, list: [[a, v]] }   write 16-bit registers, in order
//   { op: 'reverb', core, key }            load a reverb preset into a core
// and receives { op: 'status', env, endx } about 20 times a second, where env
// holds 24 envelope levels per core, core after core.
// processorOptions.chipRate clocks the chips: 44100 (the PS1's clock) or 48000
// (the PS2's output rate). When it equals the device rate nothing is converted.
(function () {
  const { SPU } = globalThis.PhSpu;

  // Windowed-sinc resampler for devices that don't run at 44.1 kHz: 32 taps,
  // Blackman-Harris window, 512 phases with linear interpolation between them.
  const TAPS = 32, PHASES = 512;
  function sincTable(cutoff) {
    const t = new Float32Array((PHASES + 1) * TAPS);
    for (let ph = 0; ph <= PHASES; ph++) {
      const frac = ph / PHASES;
      let sum = 0;
      for (let k = 0; k < TAPS; k++) {
        const x = k - (TAPS / 2 - 1) - frac;
        const s = x === 0 ? 1 : Math.sin(Math.PI * cutoff * x) / (Math.PI * cutoff * x);
        const w = (k - frac + 1) / TAPS;
        const win = 0.35875 - 0.48829 * Math.cos(2 * Math.PI * w) + 0.14128 * Math.cos(4 * Math.PI * w) - 0.01168 * Math.cos(6 * Math.PI * w);
        t[ph * TAPS + k] = s * cutoff * win; sum += t[ph * TAPS + k];
      }
      for (let k = 0; k < TAPS; k++) t[ph * TAPS + k] /= sum;
    }
    return t;
  }

  class PhSpuProcessor extends AudioWorkletProcessor {
    constructor(options) {
      super();
      const n = Math.max(1, Math.min(2, (options.processorOptions && options.processorOptions.cores) || 1));
      this.cores = Array.from({ length: n }, () => new SPU());
      this.o = [0, 0];
      const chipRate = (options.processorOptions && options.processorOptions.chipRate) || 44100;
      this.ratio = chipRate / sampleRate;   // chip samples per output sample
      if (this.ratio !== 1) {
        this.table = sincTable(Math.min(1, 1 / this.ratio) * 0.94);
        this.histL = new Float32Array(TAPS * 2); this.histR = new Float32Array(TAPS * 2);
        this.hpos = 0; this.frac = 0;
      }
      this.env = new Int16Array(24 * n);
      this.statusEvery = Math.round(sampleRate / 20);
      this.sinceStatus = 0;
      this.port.onmessage = e => this.handle(e.data);
    }

    handle(m) {
      const spu = this.cores[m.core || 0];
      try {
        if (!spu) throw new Error('no core ' + m.core);
        if (m.op === 'ram') spu.writeRam(m.addr, m.data);
        else if (m.op === 'regs') for (const [a, v] of m.list) spu.write16(a, v);
        else if (m.op === 'reverb') spu.loadReverbPreset(m.key);
      } catch (err) {
        this.port.postMessage({ op: 'error', message: String(err && err.message || err) });
      }
    }

    // One chip sample into this.sl / this.sr, all cores summed (float, so the sum never clips here).
    chip() {
      let l = 0, r = 0;
      const o = this.o;
      for (let c = 0; c < this.cores.length; c++) { this.cores[c].tick(o); l += o[0]; r += o[1]; }
      this.sl = l / 32768; this.sr = r / 32768;
    }

    process(inputs, outputs) {
      const out = outputs[0];
      const L = out[0], R = out[1] || out[0];
      if (this.ratio === 1) {
        for (let k = 0; k < L.length; k++) { this.chip(); L[k] = this.sl; R[k] = this.sr; }
      } else {
        const T = this.table, hl = this.histL, hr = this.histR;
        for (let k = 0; k < L.length; k++) {
          this.frac += this.ratio;
          while (this.frac >= 1) {
            this.chip();
            this.hpos = (this.hpos + 1) % TAPS;
            hl[this.hpos] = hl[this.hpos + TAPS] = this.sl;
            hr[this.hpos] = hr[this.hpos + TAPS] = this.sr;
            this.frac -= 1;
          }
          const pf = this.frac * PHASES, p0 = pf | 0, w = pf - p0;
          const a = p0 * TAPS, b = a + TAPS, base = this.hpos + 1;
          let l = 0, r = 0;
          for (let j = 0; j < TAPS; j++) {
            const c = T[a + j] + (T[b + j] - T[a + j]) * w;
            l += c * hl[base + j]; r += c * hr[base + j];
          }
          L[k] = l; R[k] = r;
        }
      }
      this.sinceStatus += L.length;
      if (this.sinceStatus >= this.statusEvery) {
        this.sinceStatus = 0;
        for (let c = 0; c < this.cores.length; c++) for (let n = 0; n < 24; n++) this.env[c * 24 + n] = this.cores[c].voices[n].env.level;
        let endx = 0;
        for (let c = 0; c < this.cores.length; c++) endx += this.cores[c].endx;
        this.port.postMessage({ op: 'status', env: this.env, endx });
      }
      return true;
    }
  }

  registerProcessor('ph-spu', PhSpuProcessor);
})();
