// A model of the PlayStation Sound Processing Unit (SPU), written from the
// psx-spx hardware documentation: 512 KB of sound RAM, 24 ADPCM voices with
// 4-point Gaussian interpolation, ADSR and sweep envelopes, pitch modulation,
// the noise generator, and the reverb unit running in the same RAM at 22.05 kHz.
// It runs at the chip's own 44.1 kHz and is driven through the real register map.
// No DOM use, so it runs in an AudioWorklet and in Node alike.
(function () {
  const T = globalThis.PH_SPU_TABLES;
  const G = T.GAUSS, FPOS = T.FILTER_POS, FNEG = T.FILTER_NEG, FIR = T.REVERB_FIR;
  // The FIR's nonzero taps: the even ones, plus the centre tap (19).
  const FIR_EVEN = [];
  for (let k = 0; k < 39; k += 2) if (FIR[k] !== 0) FIR_EVEN.push(k);
  const FIR_NZ = FIR_EVEN.concat([19]);

  const RAM_SIZE = 0x80000;
  const NUM_VOICES = 24;
  const REG_BASE = 0x1F801C00;
  // The PS2's SPU2: one 2 MB sound RAM shared by both cores. Its addresses are 20-bit halfword
  // addresses, so the voice start addresses and the reverb work area are set through the SPU2's own
  // registers (below); everything else is the same chip. The first 2800h halfwords (20 KB) belong to
  // the hardware (voice 1/3 capture, each core's dry and wet output capture, and the input buffers),
  // so sample data starts at 5000h bytes. Each core's reverb work area ends on a 128 KB boundary;
  // Sony's sound library put core 0's at the top of the 1.875 MB mark and core 1's at the very top.
  const SPU2_RAM = 0x200000, SPU2_SAMPLES = 0x5000, SPU2_REV_END = [0x1E0000, 0x200000];
  const SPU2_ADDR = 0x1F9001C0; // per voice: SSAH, SSAL, LSAH, LSAL, NAXH, NAXL (0Ch bytes each)
  const SPU2_BASE = 0x1F900000, SPU2_ESAH = 0x1F9002E0, SPU2_ESAL = 0x1F9002E2, SPU2_EEAH = 0x1F90033C;
  // The SPU2's reverb coefficients (IIR_VOL, COMB1-4_VOL, WALL_VOL, APF1/2_VOL, IN_COEF_L/R) in PS1 register order.
  const SPU2_COEF_TO_PS1 = [2, 3, 4, 5, 6, 7, 8, 9, 30, 31];
  // Memory both cores of one SPU2 use: sound RAM, the precise-mode reverb store, and the decode cache.
  function spu2Memory(precise) {
    const ram = new Uint8Array(SPU2_RAM), m = { size: SPU2_RAM, ram, ram16: new Int16Array(ram.buffer), revBuf: precise ? new Float32Array(SPU2_RAM >> 1) : null };
    if (precise) { const nb = SPU2_RAM >> 4; Object.assign(m, { dcOk: new Uint8Array(nb), dcIn: new Int32Array(nb * 2), dcOut: new Int32Array(nb * 2), dcData: new Int16Array(nb * 28) }); }
    return m;
  }

  const clamp16 = v => (v < -32768 ? -32768 : v > 32767 ? 32767 : v);
  const s16 = v => (v << 16) >> 16;
  // 16 x 16 products can exceed int32 inside the reverb sums, so divide in floating point.
  const mul15 = (a, b) => Math.floor((a * b) / 32768), mul15i = mul15, mulExact = (a, b) => (a * b) / 32768;

  const PHASE_OFF = 0, PHASE_ATTACK = 1, PHASE_DECAY = 2, PHASE_SUSTAIN = 3, PHASE_RELEASE = 4;

  // One envelope generator, shared by ADSR and volume sweep ("Envelope Operation
  // depending on Shift/Step/Mode/Direction").
  class Envelope {
    constructor() {
      this.level = 0; this.counter = 0;
      this.shift = 0; this.step = 0; this.rateMask = 0x7F;
      this.decreasing = false; this.exponential = false; this.phaseNeg = false;
      this.prep();
    }

    set(shift, step, decreasing, exponential, phaseNeg, rateMask) {
      this.shift = shift; this.step = step;
      this.decreasing = decreasing; this.exponential = exponential; this.phaseNeg = phaseNeg;
      this.rateMask = rateMask;
      this.counter = 0;
      this.prep();
    }

    // The parts of a step that depend only on the rate settings, worked out once per set() instead of
    // on every tick (the same values tick() used to compute each time).
    prep() {
      const shift = this.shift, stepValue = this.step;
      let step = 7 - stepValue;
      if (this.decreasing !== this.phaseNeg) step = ~step;
      this.baseStep = step << Math.max(0, 11 - shift);
      this.baseInc = 0x8000 >> Math.max(0, shift - 11);
      this.never = (stepValue | (shift << 2)) === this.rateMask;
    }

    tick() {
      const shift = this.shift;
      let step = this.baseStep, inc = this.baseInc;
      if (this.exponential && !this.decreasing && this.level > 0x6000) {
        if (shift < 10) step >>= 2;
        else if (shift >= 11) inc >>= 2;
        else { step >>= 1; inc >>= 1; }
      } else if (this.exponential && this.decreasing) {
        step = (step * this.level) >> 15;
      }
      // All rate bits set means the envelope never steps.
      if (!this.never) inc = Math.max(inc, 1);

      this.counter += inc;
      if ((this.counter & 0x8000) === 0) return;
      this.counter = 0;

      let level = this.level + step;
      if (!this.decreasing) level = clamp16(level);
      else if (this.phaseNeg) level = level < -32768 ? -32768 : level > 0 ? 0 : level;
      else level = level < 0 ? 0 : level;
      this.level = level;
    }
  }

  // The gap between the ears. A sound off to one side reaches the far ear a little later, up to 0.6 ms, and that gap is
  // most of how you place it. Each voice's place is read back from its own two volumes, and its dry sound is written ahead
  // into the far ear's line by that many samples, so a voice costs next to nothing and the reverb is left as it was. A still sound
  // sits on a whole sample (nothing is filtered); a moving one slides there, never faster than SLEW (under 4 cents).
  const EAR_MS = 0.6, EAR_SLEW = 0.002, EAR_EDGE = 0.66; // EDGE: a hard-panned voice's angle from the centre (sound.js, EAR_FLOOR)
  class Ears {
    constructor(rate) { this.full = rate * EAR_MS / 1000; this.max = 0; this.L = new Float64Array(64); this.R = new Float64Array(64); this.p = 0; }
    // Where a voice's gap should be, in samples: positive delays the left ear, negative the right.
    place(vo) {
      const l = Math.abs(vo.volL.level), r = Math.abs(vo.volR.level);
      vo.gapTo = l + r === 0 ? 0 : Math.round(Math.max(-1, Math.min(1, (Math.atan2(r, l) - Math.PI / 4) / EAR_EDGE)) * this.max);
      if (vo.gap === vo.gapTo) this.start(vo); else vo.gapMoving = true;
    }
    // A new note starts where it belongs. gapAt is the settled gap, a whole number, which is all a still sound needs.
    start(vo) { vo.gap = vo.gapTo; vo.gapAt = vo.gapTo | 0; vo.gapMoving = false; }
    set(on, voices) { this.max = on ? this.full : 0; for (const vo of voices) this.place(vo); }
    // A moving sound: one step toward its place, then both ears.
    slide(vo, l, r) {
      const d = vo.gapTo - vo.gap;
      if (Math.abs(d) <= EAR_SLEW) this.start(vo); else vo.gap += d > 0 ? EAR_SLEW : -EAR_SLEW;
      const g = vo.gap;
      this.late(this.L, g > 0 ? g : 0, l); this.late(this.R, g < 0 ? -g : 0, r);
    }
    // Writes v into a line, g samples from now.
    late(line, g, v) {
      const i = g | 0, f = g - i, at = (this.p + i) & 63;
      line[at] += v * (1 - f); if (f) line[(at + 1) & 63] += v * f;
    }
    clear() { this.L.fill(0); this.R.fill(0); }
  }

  // A voice's left or right volume: direct (bit 15 clear) or a sweep envelope.
  class VolumeChannel {
    constructor() { this.reg = 0; this.env = new Envelope(); this.sweeping = false; }
    write(v) {
      this.reg = v & 0xFFFF;
      if (v & 0x8000) {
        this.sweeping = true;
        this.env.set((v >> 2) & 0x1F, v & 3, !!(v & 0x2000), !!(v & 0x4000), !!(v & 0x1000), 0x7F);
      } else {
        this.sweeping = false;
        this.env.level = ((v << 17) >> 17) * 2;
      }
    }
    tick() { if (this.sweeping) this.env.tick(); }
    get level() { return this.env.level; }
  }

  class Voice {
    constructor() {
      this.volL = new VolumeChannel(); this.volR = new VolumeChannel();
      this.gap = 0; this.gapTo = 0; this.gapAt = 0; this.gapMoving = false;
      this.pitch = 0;
      this.ssa = 0;              // start address register (8-byte units)
      this.lsa = 0;              // loop (repeat) address register (8-byte units)
      this.adsr1 = 0; this.adsr2 = 0;
      this.env = new Envelope();
      this.phase = PHASE_OFF;
      this.cur = 0;              // current block, byte address
      this.counter = 0;          // pitch counter
      this.flags = 0;            // flag byte of the block being played
      this.buf = new Int16Array(31); // 3 samples of history, then the 28 of this block
      this.old = 0; this.older = 0;  // ADPCM predictor state
      this.outx = 0;             // last output, read by the next voice's pitch modulation
    }

    get sustainLevel() { return Math.min(0x7FFF, ((this.adsr1 & 0xF) + 1) * 0x800); }

    enterAttack() {
      const a = this.adsr1;
      this.phase = PHASE_ATTACK;
      this.env.set((a >> 10) & 0x1F, (a >> 8) & 3, false, !!(a & 0x8000), false, 0x7F);
    }
    enterDecay() {
      this.phase = PHASE_DECAY;
      this.env.set((this.adsr1 >> 4) & 0xF, 0, true, true, false, 0x7F);
    }
    enterSustain() {
      const b = this.adsr2;
      this.phase = PHASE_SUSTAIN;
      this.env.set((b >> 8) & 0x1F, (b >> 6) & 3, !!(b & 0x4000), !!(b & 0x8000), false, 0x7F);
    }
    enterRelease() {
      const b = this.adsr2;
      this.phase = PHASE_RELEASE;
      this.env.set(b & 0x1F, 0, true, !!(b & 0x20), false, 0x7F);
    }

    tickAdsr() {
      if (this.phase === PHASE_OFF) return;
      this.env.tick();
      const lvl = this.env.level;
      if (this.phase === PHASE_ATTACK) { if (lvl >= 0x7FFF) this.enterDecay(); }
      else if (this.phase === PHASE_DECAY) { if (lvl <= this.sustainLevel) this.enterSustain(); }
      else if (this.phase === PHASE_RELEASE) { if (lvl <= 0) { this.env.level = 0; this.phase = PHASE_OFF; } }
    }
  }

  class SPU {
    // opts.precise keeps the arithmetic of the voice mix and the reverb unrounded (the same
    // samples, interpolation, envelopes, reverb formula, and delays). The hardware rounds to
    // 16 bits at every multiply and in every reverb store; with many voices ringing, those
    // errors add up to a steady white hiss around -90 dBFS. Without it, the chip is bit-exact.
    // opts.spu2 (a spu2Memory()) and opts.core (0 or 1) make this one core of a PS2 SPU2: the two
    // cores share that memory, and each has its own voices, registers, and reverb work area.
    constructor(opts) {
      this.precise = !!(opts && opts.precise);
      this.ears = opts && opts.ears ? new Ears(opts.ears) : null; // opts.ears: the chip's rate, to time the two ears apart (precise only)
      const mem = opts && opts.spu2;
      this.spu2 = !!mem;
      this.ramSize = mem ? mem.size : RAM_SIZE;
      this.ramMask = this.ramSize - 1;
      // Where this core's reverb work area ends (exclusive): the top of RAM on the PS1, the core's own
      // 128 KB boundary on the SPU2 (set by EEAH).
      this.revEnd = mem ? SPU2_REV_END[(opts.core || 0) & 1] : RAM_SIZE;
      this.vaddr = mem ? new Uint16Array(NUM_VOICES * 6) : null; // the SPU2 address registers as written
      this.esaH = 0;
      if (mem) {
        this.ram = mem.ram; this.ram16 = mem.ram16; this.revBuf = mem.revBuf;
        if (mem.dcOk) { this.dcOk = mem.dcOk; this.dcIn = mem.dcIn; this.dcOut = mem.dcOut; this.dcData = mem.dcData; }
      } else {
        this.ram = new Uint8Array(RAM_SIZE);
        this.ram16 = new Int16Array(this.ram.buffer);
        this.revBuf = this.precise ? new Float32Array(RAM_SIZE >> 1) : null;
        // Decoded-block cache (precise mode, where the reverb lives outside sound RAM so samples can't
        // change underneath): a 16-byte ADPCM block always decodes to the same 28 samples from the same
        // predictor history, so each block keeps its last decode, keyed by that history. Identical output,
        // much less work: looping chord voices and repeated shots decode each block once.
        if (this.precise) {
          const nb = RAM_SIZE >> 4;
          this.dcOk = new Uint8Array(nb); this.dcIn = new Int32Array(nb * 2); this.dcOut = new Int32Array(nb * 2);
          this.dcData = new Int16Array(nb * 28);
        }
      }
      this.voices = Array.from({ length: NUM_VOICES }, () => new Voice());
      this.mvolL = new VolumeChannel(); this.mvolR = new VolumeChannel();
      this.evolL = 0; this.evolR = 0;
      this.pmon = 0; this.non = 0; this.eon = 0; this.endx = 0;
      // Per-voice routing. The PS1's EON sends a voice to the reverb on both sides, and every voice is always
      // in the dry mix. The SPU2 gates each side separately: VMIXL/VMIXR (dry) and VMIXEL/VMIXER (wet).
      this.eonR = 0; this.dryLm = 0xFFFFFF; this.dryRm = 0xFFFFFF;
      this.core = (opts && opts.core) || 0; this.mmix = 0; this.avolL = 0x7FFF; this.avolR = 0x7FFF; this.revHL = new Uint16Array(48);
      this.ps1Ignored = 0; // PS1-address writes an SPU2 core ignored (there should be none)
      this.attr = 0;
      this.esa = 0; this.revCur = 0;
      this.rev = this.spu2 ? new Float64Array(32) : new Int32Array(32);   // reverb registers in the PS1's order and units (8-byte units for addresses), sign-extended
      this.noiseLevel = 0; this.noiseTimer = 0;
      this.tickCount = 0;
      const Buf = this.precise ? Float64Array : Int32Array;
      this.firInL = new Buf(64); this.firInR = new Buf(64);
      this.firOutL = new Buf(64); this.firOutR = new Buf(64);
      this.firPos = 0; this.oddParity = 1;
      this.revL = 0; this.revR = 0;    // latest reverb output (22.05 kHz)
      this.extWetL = -0; this.extWetR = -0; // SPU2 core chaining input (see tick); -0 so V8 stores them as doubles from the start (an int-to-double change mid-stream recompiled the chip loop)
    }

    // Called when the host puts this chip to sleep: clear the reverb's memory so it wakes from true silence.
    // Only this core's own work area: on the SPU2 the other core's reverb lives in the same memory.
    sleepReset() {
      if (this.ears) this.ears.clear();
      if (this.revBuf) this.revBuf.fill(0, this.esa * 4, this.revEnd >> 1);
      else this.ram16.fill(0, this.spu2 ? this.esa * 4 : 0x40000 - (0xF6C0 >> 1), this.revEnd >> 1);
      this.firInL.fill(0); this.firInR.fill(0); this.firOutL.fill(0); this.firOutR.fill(0); this.revL = this.revR = 0;
    }

    // ── Sound RAM ────────────────────────────────────────────────────────
    writeRam(byteAddr, bytes) {
      if (byteAddr < 0 || byteAddr + bytes.length > this.ramSize) throw new RangeError('outside SPU RAM');
      this.ram.set(bytes, byteAddr);
      if (this.dcOk) this.dcOk.fill(0);
    }

    // ── Register map ─────────────────────────────────────────────────────
    write16(addr, value) {
      const v = value & 0xFFFF;
      if (this.spu2) { this.write16spu2(addr, v); return; }
      const off = addr - REG_BASE;
      if (off >= 0 && off < 0x180) {
        const n = off >> 4, r = off & 0xF, vo = this.voices[n];
        switch (r) {
          case 0x0: vo.volL.write(v); if (this.ears) this.ears.place(vo); break;
          case 0x2: vo.volR.write(v); if (this.ears) this.ears.place(vo); break;
          case 0x4: vo.pitch = v; break;
          case 0x6: vo.ssa = v; break;
          case 0x8: vo.adsr1 = v; break;
          case 0xA: vo.adsr2 = v; break;
          case 0xC: vo.env.level = s16(v); break;
          case 0xE: vo.lsa = v; break;
        }
        return;
      }
      if (addr >= 0x1F801DC0 && addr < 0x1F801E00) { this.rev[(addr - 0x1F801DC0) >> 1] = s16(v); return; }
      switch (addr) {
        case 0x1F801D80: this.mvolL.write(v); break;
        case 0x1F801D82: this.mvolR.write(v); break;
        case 0x1F801D84: this.evolL = s16(v); break;
        case 0x1F801D86: this.evolR = s16(v); break;
        case 0x1F801D88: this.keyOn(v); break;
        case 0x1F801D8A: this.keyOn((v & 0xFF) << 16); break;
        case 0x1F801D8C: this.keyOff(v); break;
        case 0x1F801D8E: this.keyOff((v & 0xFF) << 16); break;
        case 0x1F801D90: this.pmon = (this.pmon & 0xFF0000) | (v & 0xFFFE); break;
        case 0x1F801D92: this.pmon = (this.pmon & 0xFFFF) | ((v & 0xFF) << 16); break;
        case 0x1F801D94: this.non = (this.non & 0xFF0000) | v; break;
        case 0x1F801D96: this.non = (this.non & 0xFFFF) | ((v & 0xFF) << 16); break;
        case 0x1F801D98: this.eon = this.eonR = (this.eon & 0xFF0000) | v; break;
        case 0x1F801D9A: this.eon = this.eonR = (this.eon & 0xFFFF) | ((v & 0xFF) << 16); break;
        case 0x1F801DA2: this.esa = v; this.revCur = v * 8; break;
        case 0x1F801DAA: this.attr = v; break;
      }
    }

    // ── SPU2 register map (PS2 native mode) ─────────────────────────────
    // Core 0's registers start at 1F900000h and core 1's 400h higher; the volume and reverb-coefficient
    // block is at 1F900760h, 28h per core. A core only answers to its own addresses, and not to the
    // PS1's at all (counted in ps1Ignored). Everything lands in the same chip state the PS1 path uses:
    // the voices, envelopes, and reverb are the same hardware; the map and the address widths differ.
    write16spu2(addr, v) {
      const off = addr - SPU2_BASE;
      if (off < 0 || off >= 0x800) { this.ps1Ignored++; return; }
      if (off >= 0x760) {
        const r = off - 0x760 - this.core * 0x28;
        if (r < 0 || r >= 0x28) return;
        switch (r) {
          case 0x00: this.mvolL.write(v); return;
          case 0x02: this.mvolR.write(v); return;
          case 0x04: this.evolL = s16(v); return;
          case 0x06: this.evolR = s16(v); return;
          case 0x08: this.avolL = s16(v); return; // external input (core 1: core 0's output)
          case 0x0A: this.avolR = s16(v); return;
        }
        // IIR_VOL, COMB1-4_VOL, WALL_VOL, APF1/2_VOL, IN_COEF_L/R: the PS1's vIIR ... vRIN, same values.
        if (r >= 0x14) this.rev[SPU2_COEF_TO_PS1[(r - 0x14) >> 1]] = s16(v);
        return;
      }
      const r = off - this.core * 0x400;
      if (r < 0 || r >= 0x400) return;
      if (r < 0x180) {
        const vo = this.voices[r >> 4];
        switch (r & 0xF) {
          case 0x0: vo.volL.write(v); if (this.ears) this.ears.place(vo); break;
          case 0x2: vo.volR.write(v); if (this.ears) this.ears.place(vo); break;
          case 0x4: vo.pitch = v; break;
          case 0x6: vo.adsr1 = v; break;
          case 0x8: vo.adsr2 = v; break;
          case 0xA: vo.env.level = s16(v); break;
        }
        return;
      }
      if (r >= 0x1C0 && r < 0x2E0) {
        // SSA and LSA as 20-bit halfword addresses (high 4 bits, then the low 16, 8-halfword aligned),
        // kept here in the chip's 8-byte units. NAX (the current address) isn't written by the page.
        const i = (r - 0x1C0) >> 1, n = (i / 6) | 0, k = i % 6, vo = this.voices[n];
        this.vaddr[i] = v;
        const hw = (h, l) => (((this.vaddr[n * 6 + h] & 0xF) << 16) | (this.vaddr[n * 6 + l] & 0xFFF8)) >> 2;
        if (k < 2) vo.ssa = hw(0, 1); else if (k < 4) vo.lsa = hw(2, 3);
        return;
      }
      if (r >= 0x2E0 && r < 0x340) {
        // Reverb addresses: 20-bit halfword values, high half first. ESA, the 22 offsets, then EEA.
        const i = (r - 0x2E0) >> 1; this.revHL[i] = v;
        const pair = i >> 1, val = ((this.revHL[pair * 2] & 0xF) << 16) | this.revHL[pair * 2 + 1];
        if (pair === 0) { if (i & 1) { this.esa = val / 4; this.revCur = val * 2; } }
        else if (pair === 23) this.revEnd = Math.min(this.ramSize, (((this.revHL[46] & 0xF) << 16) | 0xFFFF) * 2 + 2);
        else this.rev[pair <= 2 ? pair - 1 : pair + 7] = val / 4; // halfwords to the PS1's 8-byte units
        return;
      }
      switch (r) {
        case 0x180: this.pmon = (this.pmon & 0xFF0000) | (v & 0xFFFE); break;
        case 0x182: this.pmon = (this.pmon & 0xFFFF) | ((v & 0xFF) << 16); break;
        case 0x184: this.non = (this.non & 0xFF0000) | v; break;
        case 0x186: this.non = (this.non & 0xFFFF) | ((v & 0xFF) << 16); break;
        case 0x188: this.dryLm = (this.dryLm & 0xFF0000) | v; break;
        case 0x18A: this.dryLm = (this.dryLm & 0xFFFF) | ((v & 0xFF) << 16); break;
        case 0x18C: this.eon = (this.eon & 0xFF0000) | v; break;
        case 0x18E: this.eon = (this.eon & 0xFFFF) | ((v & 0xFF) << 16); break;
        case 0x190: this.dryRm = (this.dryRm & 0xFF0000) | v; break;
        case 0x192: this.dryRm = (this.dryRm & 0xFFFF) | ((v & 0xFF) << 16); break;
        case 0x194: this.eonR = (this.eonR & 0xFF0000) | v; break;
        case 0x196: this.eonR = (this.eonR & 0xFFFF) | ((v & 0xFF) << 16); break;
        case 0x198: this.mmix = v & (this.core ? 0xFFF : 0xFF0); break;
        // ATTR: bit 7 turns the reverb on, bits 8-13 clock the noise (as on the PS1); the SPU2 has no
        // enable or mute bits here, so the core is always on and unmuted.
        case 0x19A: this.attr = 0xC000 | (v & 0x3F80); break;
        case 0x1A0: this.keyOn(v); break;
        case 0x1A2: this.keyOn((v & 0xFF) << 16); break;
        case 0x1A4: this.keyOff(v); break;
        case 0x1A6: this.keyOff((v & 0xFF) << 16); break;
        case 0x340: this.endx &= 0xFF0000; break;
        case 0x342: this.endx &= 0xFFFF; break;
      }
    }

    read16(addr) {
      const off = addr - REG_BASE;
      if (off >= 0 && off < 0x180) {
        const vo = this.voices[off >> 4];
        switch (off & 0xF) {
          case 0x0: return vo.volL.reg;
          case 0x2: return vo.volR.reg;
          case 0x4: return vo.pitch;
          case 0x6: return vo.ssa;
          case 0x8: return vo.adsr1;
          case 0xA: return vo.adsr2;
          case 0xC: return vo.env.level & 0xFFFF;
          case 0xE: return vo.lsa;
        }
      }
      if (addr >= 0x1F801DC0 && addr < 0x1F801E00) return this.rev[(addr - 0x1F801DC0) >> 1] & 0xFFFF;
      switch (addr) {
        case 0x1F801D9C: return this.endx & 0xFFFF;
        case 0x1F801D9E: return (this.endx >> 16) & 0xFF;
        case 0x1F801DA2: return this.esa;
        case 0x1F801DAA: return this.attr;
      }
      return 0;
    }

    keyOn(mask) {
      for (let n = 0; n < NUM_VOICES; n++) {
        if (!(mask & (1 << n))) continue;
        const vo = this.voices[n];
        vo.cur = vo.ssa * 8;
        vo.counter = 0;
        vo.old = 0; vo.older = 0;
        vo.buf.fill(0);
        vo.env.level = 0;
        if (this.ears) this.ears.start(vo);
        vo.enterAttack();
        this.endx &= ~(1 << n);
        this.decodeBlock(vo);
      }
    }

    keyOff(mask) {
      for (let n = 0; n < NUM_VOICES; n++) {
        if ((mask & (1 << n)) && this.voices[n].phase !== PHASE_OFF) this.voices[n].enterRelease();
      }
    }

    // Decode the 16-byte block at vo.cur into vo.buf[3..30].
    decodeBlock(vo) {
      const ram = this.ram, a = vo.cur;
      const header = ram[a];
      let shift = header & 0xF;
      if (shift > 12) shift = 9;
      const filter = Math.min((header >> 4) & 7, 4);
      const f0 = FPOS[filter], f1 = FNEG[filter];
      vo.flags = ram[a + 1];
      if (vo.flags & 4) vo.lsa = a >> 3;
      let old = vo.old, older = vo.older;
      const buf = vo.buf, dc = this.dcOk && (a & 15) === 0 ? a >> 4 : -1;
      if (dc >= 0 && this.dcOk[dc] && this.dcIn[dc * 2] === old && this.dcIn[dc * 2 + 1] === older) {
        const d = this.dcData, base = dc * 28;
        for (let j = 0; j < 28; j++) buf[3 + j] = d[base + j];
        vo.old = this.dcOut[dc * 2]; vo.older = this.dcOut[dc * 2 + 1];
        return;
      }
      const inOld = old, inOlder = older;
      for (let j = 0; j < 28; j++) {
        const byte = ram[a + 2 + (j >> 1)];
        const t = (((j & 1) ? byte >> 4 : byte) << 28) >> 28;
        const s = clamp16((t << (12 - shift)) + ((old * f0 + older * f1 + 32) >> 6));
        buf[3 + j] = s;
        older = old; old = s;
      }
      vo.old = old; vo.older = older;
      if (dc >= 0) {
        const d = this.dcData, base = dc * 28;
        for (let j = 0; j < 28; j++) d[base + j] = buf[3 + j];
        this.dcIn[dc * 2] = inOld; this.dcIn[dc * 2 + 1] = inOlder; this.dcOut[dc * 2] = old; this.dcOut[dc * 2 + 1] = older;
        this.dcOk[dc] = 1;
      }
    }

    // Called when a voice has played all 28 samples of its block.
    nextBlock(n, vo) {
      const flags = vo.flags;
      vo.buf[0] = vo.buf[28]; vo.buf[1] = vo.buf[29]; vo.buf[2] = vo.buf[30];
      if (flags & 1) {
        this.endx |= (1 << n);
        vo.cur = vo.lsa * 8;
        if (!(flags & 2)) { vo.phase = PHASE_OFF; vo.env.level = 0; }
      } else {
        vo.cur = (vo.cur + 16) & this.ramMask;
      }
      this.decodeBlock(vo);
    }

    tickNoise() {
      const a = this.attr;
      const step = ((a >> 8) & 3) + 4, shift = (a >> 10) & 0xF;
      this.noiseTimer -= step;
      if (this.noiseTimer < 0) {
        const l = this.noiseLevel;
        const parity = ((l >> 15) ^ (l >> 12) ^ (l >> 11) ^ (l >> 10) ^ 1) & 1;
        this.noiseLevel = ((l << 1) | parity) & 0xFFFF;
        this.noiseTimer += 0x20000 >> shift;
        if (this.noiseTimer < 0) this.noiseTimer += 0x20000 >> shift;
      }
    }

    // ── Reverb ──────────────────────────────────────────────────────────
    loadReverbPreset(key) {
      const p = T.REVERB_PRESETS[key];
      if (!p) throw new Error('unknown reverb preset ' + key);
      const end = this.revEnd, start = (end - p.size) & ~7;
      this.ram.fill(0, start, end);
      if (this.dcOk) this.dcOk.fill(0);
      if (this.revBuf) this.revBuf.fill(0, start >> 1, end >> 1);
      if (this.spu2) {
        // The same preset, as Sony's PS2 library sets it: offsets as 20-bit halfword addresses (the PS1's
        // 8-byte units times 4), coefficients into the core's volume block.
        const c = this.core, w = (a, val) => { this.write16(a + c * 0x400, (val >>> 16) & 0xF); this.write16(a + c * 0x400 + 2, val & 0xFFFF); };
        w(SPU2_ESAH, start >> 1);
        for (let i = 0; i < 32; i++) {
          const k = SPU2_COEF_TO_PS1.indexOf(i);
          if (k >= 0) this.write16(SPU2_BASE + 0x760 + c * 0x28 + 0x14 + k * 2, p.regs[i]);
          else w(SPU2_BASE + 0x2E4 + 4 * (i < 2 ? i : i - 8), (p.regs[i] & 0xFFFF) * 4);
        }
      }
      else {
        this.write16(0x1F801DA2, start >> 3);
        for (let i = 0; i < 32; i++) this.write16(0x1F801DC0 + i * 2, p.regs[i]);
      }
      return start;
    }

    revAddr(rel) {
      const start = this.esa * 8, size = this.revEnd - start;
      let a = this.revCur + rel - start;
      a = ((a % size) + size) % size;
      return (start + a) & ~1;
    }
    rr(off8, adj) { return (this.revBuf || this.ram16)[this.revAddr(off8 * 8 + adj) >> 1]; }
    rw(off8, v) { (this.revBuf || this.ram16)[this.revAddr(off8 * 8) >> 1] = clamp16(v); }

    // The reverb's IIR and all-pass stages (methods rather than per-step closures: same math, no garbage).
    iir(mul15, input, dSrc, mDst, vWALL, vIIR) {
      const prev = this.rr(mDst, -2);
      let v = mul15(input + mul15(this.rr(dSrc, 0), vWALL) - prev, vIIR) + prev;
      if (vIIR === -32768) v = -v;
      this.rw(mDst, v);
    }
    apf(mul15, enabled, x, mAddr, d, vol) {
      const delayed = this.rr(mAddr - d, 0);
      x = x - mul15(vol, delayed);
      if (enabled) this.rw(mAddr, x);
      return mul15(clamp16(x), vol) + delayed;
    }

    // One 22.05 kHz step of the reverb formula; inputs are already resampled.
    stepReverb(inL, inR) {
      const R = this.rev, mul15 = this.precise ? mulExact : mul15i;
      const dAPF1 = R[0] & 0xFFFF, dAPF2 = R[1] & 0xFFFF;
      const vIIR = R[2], vCOMB1 = R[3], vCOMB2 = R[4], vCOMB3 = R[5], vCOMB4 = R[6], vWALL = R[7];
      const vAPF1 = R[8], vAPF2 = R[9];
      const mLSAME = R[10] & 0xFFFF, mRSAME = R[11] & 0xFFFF, mLCOMB1 = R[12] & 0xFFFF, mRCOMB1 = R[13] & 0xFFFF, mLCOMB2 = R[14] & 0xFFFF, mRCOMB2 = R[15] & 0xFFFF;
      const dLSAME = R[16] & 0xFFFF, dRSAME = R[17] & 0xFFFF, mLDIFF = R[18] & 0xFFFF, mRDIFF = R[19] & 0xFFFF, mLCOMB3 = R[20] & 0xFFFF, mRCOMB3 = R[21] & 0xFFFF;
      const mLCOMB4 = R[22] & 0xFFFF, mRCOMB4 = R[23] & 0xFFFF, dLDIFF = R[24] & 0xFFFF, dRDIFF = R[25] & 0xFFFF, mLAPF1 = R[26] & 0xFFFF, mRAPF1 = R[27] & 0xFFFF;
      const mLAPF2 = R[28] & 0xFFFF, mRAPF2 = R[29] & 0xFFFF, vLIN = R[30], vRIN = R[31];
      const enabled = !!(this.attr & 0x80);

      const Lin = mul15(vLIN, inL), Rin = mul15(vRIN, inR);
      if (enabled) {
        this.iir(mul15, Lin, dLSAME, mLSAME, vWALL, vIIR);
        this.iir(mul15, Rin, dRSAME, mRSAME, vWALL, vIIR);
        this.iir(mul15, Lin, dRDIFF, mLDIFF, vWALL, vIIR);
        this.iir(mul15, Rin, dLDIFF, mRDIFF, vWALL, vIIR);
      }
      let Lout = mul15(vCOMB1, this.rr(mLCOMB1, 0)) + mul15(vCOMB2, this.rr(mLCOMB2, 0)) +
                 mul15(vCOMB3, this.rr(mLCOMB3, 0)) + mul15(vCOMB4, this.rr(mLCOMB4, 0));
      let Rout = mul15(vCOMB1, this.rr(mRCOMB1, 0)) + mul15(vCOMB2, this.rr(mRCOMB2, 0)) +
                 mul15(vCOMB3, this.rr(mRCOMB3, 0)) + mul15(vCOMB4, this.rr(mRCOMB4, 0));

      Lout = this.apf(mul15, enabled, Lout, mLAPF1, dAPF1, vAPF1);
      Rout = this.apf(mul15, enabled, Rout, mRAPF1, dAPF1, vAPF1);
      Lout = this.apf(mul15, enabled, Lout, mLAPF2, dAPF2, vAPF2);
      Rout = this.apf(mul15, enabled, Rout, mRAPF2, dAPF2, vAPF2);

      this.revL = mul15(clamp16(Lout), this.evolL);
      this.revR = mul15(clamp16(Rout), this.evolR);

      const start = this.esa * 8, next = this.revCur + 2;
      this.revCur = next >= this.revEnd ? start : Math.max(start, next);
    }

    // ── One 44.1 kHz output sample; returns [left, right] as int16 ─────
    // The precise path of tick(), written out on its own: the same arithmetic in the same order (so
    // the same samples, bit for bit), without the per-sample mode checks and with the hot state in
    // locals. tick() hands off to it whenever the chip is precise.
    tickPrecise(out) {
      const precise = true;
      this.tickNoise();
      const noise = s16(this.noiseLevel);
      const non = this.non, eon = this.eon, eonR = this.eonR, dryLm = this.dryLm, dryRm = this.dryRm, pmon = this.pmon, voices = this.voices, ears = this.ears, eL = ears && ears.L, eR = ears && ears.R, ep = ears ? ears.p : 0;
      let dryL = 0, dryR = 0, wetL = 0, wetR = 0;
      let prevOut = 0;
      for (let n = 0; n < NUM_VOICES; n++) {
        const vo = voices[n], env = vo.env;
        if (vo.phase === PHASE_OFF && env.level === 0) { vo.outx = 0; prevOut = 0; continue; }

        const counter = vo.counter, idx = counter >> 12, i = (counter >> 4) & 0xFF;
        const b = vo.buf;
        let sample = (G[0xFF - i] * b[idx] + G[0x1FF - i] * b[idx + 1] + G[0x100 + i] * b[idx + 2] + G[i] * b[idx + 3]) / 32768;
        if (non & (1 << n)) sample = noise;

        vo.tickAdsr();
        const outx = sample * env.level / 32768;
        const vl = vo.volL, vr = vo.volR;
        if (vl.sweeping) vl.env.tick();
        if (vr.sweeping) vr.env.tick();
        const l = outx * vl.env.level / 32768;
        const r = outx * vr.env.level / 32768;
        const bit = 1 << n;
        const dl = dryLm & bit ? l : 0, dr = dryRm & bit ? r : 0, g = vo.gapAt;
        if (vo.gapMoving) ears.slide(vo, dl, dr);
        else if (g === 0) { dryL += dl; dryR += dr; }
        else if (g > 0) { eL[(ep + g) & 63] += dl; dryR += dr; }
        else { dryL += dl; eR[(ep - g) & 63] += dr; }
        if (eon & bit) wetL += l;
        if (eonR & bit) wetR += r;

        let step = vo.pitch;
        if (n > 0 && (pmon & (1 << n))) {
          const factor = Math.round(prevOut) + 0x8000;
          step = ((s16(step) * factor) >> 15) & 0xFFFF;
        }
        if (step > 0x3FFF) step = 0x4000;
        vo.counter += step;
        while ((vo.counter >> 12) >= 28) {
          vo.counter -= 28 << 12;
          this.nextBlock(n, vo);
        }
        vo.outx = outx;
        prevOut = outx;
      }

      if (ears) { dryL += eL[ep]; dryR += eR[ep]; eL[ep] = 0; eR[ep] = 0; ears.p = (ep + 1) & 63; }

      // On a PS2 (SPU2) another core's output can join this core's reverb input (core 0 into core 1);
      // the host sets extWetL/R per sample. Zero on a PS1, which leaves every sample unchanged.
      wetL += this.extWetL; wetR += this.extWetR;
      // Reverb input is low-passed and decimated to 22.05 kHz; its output is
      // zero-stuffed back to 44.1 kHz through the same 39-tap FIR.
      const p = this.firPos = (this.firPos + 1) & 63;
      this.firInL[p] = clamp16(wetL); this.firInR[p] = clamp16(wetR);
      const odd = (this.tickCount++ & 1) === 1;
      if (odd) {
        this.oddParity = p & 1;
        let aL = 0, aR = 0;
        for (let j = 0; j < FIR_NZ.length; j++) {
          const k = FIR_NZ[j], c = FIR[k], q = (p - k) & 63;
          aL += c * this.firInL[q]; aR += c * this.firInR[q];
        }
        this.stepReverb(clamp16(precise ? aL / 32768 : Math.floor(aL / 32768)), clamp16(precise ? aR / 32768 : Math.floor(aR / 32768)));
        this.firOutL[p] = this.revL; this.firOutR[p] = this.revR;
      } else {
        this.firOutL[p] = 0; this.firOutR[p] = 0;
      }
      // Only every other slot holds a reverb sample, so only taps of one parity can be nonzero.
      let oL = 0, oR = 0;
      if (((p - this.oddParity) & 1) === 0) {
        for (let j = 0; j < FIR_EVEN.length; j++) {
          const k = FIR_EVEN[j], c = FIR[k], q = (p - k) & 63;
          oL += c * this.firOutL[q]; oR += c * this.firOutR[q];
        }
      } else {
        const q = (p - 19) & 63;
        oL = FIR[19] * this.firOutL[q]; oR = FIR[19] * this.firOutR[q];
      }
      oL = clamp16(precise ? oL / 16384 : Math.floor(oL / 16384)); oR = clamp16(precise ? oR / 16384 : Math.floor(oR / 16384));

      this.mvolL.tick(); this.mvolR.tick();
      let L = clamp16(clamp16(dryL) + oL), Rr = clamp16(clamp16(dryR) + oR);
      L = clamp16(precise ? L * this.mvolL.level / 32768 : (L * this.mvolL.level) >> 15);
      Rr = clamp16(precise ? Rr * this.mvolR.level / 32768 : (Rr * this.mvolR.level) >> 15);
      const muted = !(this.attr & 0x8000) || !(this.attr & 0x4000);
      out[0] = muted ? 0 : L; out[1] = muted ? 0 : Rr;
      return out;
    }

    tick(out) {
      if (this.precise) return this.tickPrecise(out);
      const precise = false;
      this.tickNoise();
      const noise = s16(this.noiseLevel);
      let dryL = 0, dryR = 0, wetL = 0, wetR = 0;
      let prevOut = 0;
      for (let n = 0; n < NUM_VOICES; n++) {
        const vo = this.voices[n];
        if (vo.phase === PHASE_OFF && vo.env.level === 0) { vo.outx = 0; prevOut = 0; continue; }

        const idx = vo.counter >> 12;
        const i = (vo.counter >> 4) & 0xFF;
        const b = vo.buf;
        let sample = precise
          ? (G[0xFF - i] * b[idx] + G[0x1FF - i] * b[idx + 1] + G[0x100 + i] * b[idx + 2] + G[i] * b[idx + 3]) / 32768
          : ((G[0xFF - i] * b[idx]) >> 15) + ((G[0x1FF - i] * b[idx + 1]) >> 15) +
            ((G[0x100 + i] * b[idx + 2]) >> 15) + ((G[i] * b[idx + 3]) >> 15);
        if (this.non & (1 << n)) sample = noise;

        vo.tickAdsr();
        const outx = precise ? sample * vo.env.level / 32768 : (sample * vo.env.level) >> 15;
        vo.volL.tick(); vo.volR.tick();
        const l = precise ? outx * vo.volL.level / 32768 : (outx * vo.volL.level) >> 15;
        const r = precise ? outx * vo.volR.level / 32768 : (outx * vo.volR.level) >> 15;
        const bit = 1 << n;
        if (this.dryLm & bit) dryL += l;
        if (this.dryRm & bit) dryR += r;
        if (this.eon & bit) wetL += l;
        if (this.eonR & bit) wetR += r;

        let step = vo.pitch;
        if (n > 0 && (this.pmon & (1 << n))) {
          const factor = Math.round(prevOut) + 0x8000;
          step = ((s16(step) * factor) >> 15) & 0xFFFF;
        }
        if (step > 0x3FFF) step = 0x4000;
        vo.counter += step;
        while ((vo.counter >> 12) >= 28) {
          vo.counter -= 28 << 12;
          this.nextBlock(n, vo);
        }
        vo.outx = outx;
        prevOut = outx;
      }

      // On a PS2 (SPU2) another core's output can join this core's reverb input (core 0 into core 1);
      // the host sets extWetL/R per sample. Zero on a PS1, which leaves every sample unchanged.
      wetL += this.extWetL; wetR += this.extWetR;
      // Reverb input is low-passed and decimated to 22.05 kHz; its output is
      // zero-stuffed back to 44.1 kHz through the same 39-tap FIR.
      const p = this.firPos = (this.firPos + 1) & 63;
      this.firInL[p] = clamp16(wetL); this.firInR[p] = clamp16(wetR);
      const odd = (this.tickCount++ & 1) === 1;
      if (odd) {
        this.oddParity = p & 1;
        let aL = 0, aR = 0;
        for (let j = 0; j < FIR_NZ.length; j++) {
          const k = FIR_NZ[j], c = FIR[k], q = (p - k) & 63;
          aL += c * this.firInL[q]; aR += c * this.firInR[q];
        }
        this.stepReverb(clamp16(precise ? aL / 32768 : Math.floor(aL / 32768)), clamp16(precise ? aR / 32768 : Math.floor(aR / 32768)));
        this.firOutL[p] = this.revL; this.firOutR[p] = this.revR;
      } else {
        this.firOutL[p] = 0; this.firOutR[p] = 0;
      }
      // Only every other slot holds a reverb sample, so only taps of one parity can be nonzero.
      let oL = 0, oR = 0;
      if (((p - this.oddParity) & 1) === 0) {
        for (let j = 0; j < FIR_EVEN.length; j++) {
          const k = FIR_EVEN[j], c = FIR[k], q = (p - k) & 63;
          oL += c * this.firOutL[q]; oR += c * this.firOutR[q];
        }
      } else {
        const q = (p - 19) & 63;
        oL = FIR[19] * this.firOutL[q]; oR = FIR[19] * this.firOutR[q];
      }
      oL = clamp16(precise ? oL / 16384 : Math.floor(oL / 16384)); oR = clamp16(precise ? oR / 16384 : Math.floor(oR / 16384));

      this.mvolL.tick(); this.mvolR.tick();
      let L = clamp16(clamp16(dryL) + oL), Rr = clamp16(clamp16(dryR) + oR);
      L = clamp16(precise ? L * this.mvolL.level / 32768 : (L * this.mvolL.level) >> 15);
      Rr = clamp16(precise ? Rr * this.mvolR.level / 32768 : (Rr * this.mvolR.level) >> 15);
      const muted = !(this.attr & 0x8000) || !(this.attr & 0x4000);
      out[0] = muted ? 0 : L; out[1] = muted ? 0 : Rr;
      return out;
    }

    // Render n samples at 44.1 kHz into float arrays (-1..1).
    render(left, right, n) {
      const o = [0, 0];
      for (let k = 0; k < n; k++) {
        this.tick(o);
        left[k] = o[0] / 32768; right[k] = o[1] / 32768;
      }
    }
  }

  // ── SPU-ADPCM encoder (for sounds generated in code) ───────────────────
  // Picks, per 28-sample block, the filter and shift with the least error,
  // simulating the decoder exactly so the predictor state never drifts.
  function encodeAdpcm(source, opts) {
    const loop = !!(opts && opts.loop);
    let pcm = source, nBlocks = Math.max(1, Math.ceil(pcm.length / 28));
    // One encoding pass from a given predictor state (the two previous decoded samples).
    // firstFilter0 forces filter 0 (no prediction) on the first block.
    function pass(old, older, firstFilter0) {
      const out = new Uint8Array((nBlocks + (loop ? 0 : 1)) * 16);
      const nib = new Int8Array(28), best = new Int8Array(28);
      for (let b = 0; b < nBlocks; b++) {
        let bestErr = Infinity, bestF = 0, bestS = 0, bestOld = 0, bestOlder = 0;
        for (let f = 0; f < (firstFilter0 && b === 0 ? 1 : 5); f++) {
          const f0 = FPOS[f], f1 = FNEG[f];
          for (let sh = 0; sh <= 12; sh++) {
            const scale = 1 << (12 - sh);
            let o = old, oo = older, err = 0;
            for (let j = 0; j < 28; j++) {
              const x = pcm[b * 28 + j] || 0;
              const pred = (o * f0 + oo * f1 + 32) >> 6;
              let t = Math.round((x - pred) / scale);
              t = t < -8 ? -8 : t > 7 ? 7 : t;
              const s = clamp16((t << (12 - sh)) + pred);
              const d = x - s;
              err += d * d;
              if (err >= bestErr) break;
              nib[j] = t; oo = o; o = s;
            }
            if (err < bestErr) { bestErr = err; bestF = f; bestS = sh; bestOld = o; bestOlder = oo; best.set(nib); }
          }
        }
        const base = b * 16;
        out[base] = (bestF << 4) | bestS;
        let flags = 0;
        if (loop && b === 0) flags |= 4;
        if (loop && b === nBlocks - 1) flags |= 3;
        out[base + 1] = flags;
        for (let j = 0; j < 28; j += 2) out[base + 2 + (j >> 1)] = (best[j] & 0xF) | ((best[j + 1] & 0xF) << 4);
        old = bestOld; older = bestOlder;
      }
      // A one-shot ends in a silent block that loops on itself (and sets ENDX), as the hardware needs.
      if (!loop) out[nBlocks * 16 + 1] = 7;
      return { out, old, older };
    }
    if (!loop) return pass(0, 0, false).out;
    // A loop is entered from silence once (at key on) and from its own end on every pass after.
    // Encode it starting from the state it ends in, repeating until that state is stable, so
    // every repeat decodes exactly. Only the very first pass, under the attack, starts from
    // silence instead. If it doesn't settle, fall back to an unpredicted first block, which
    // decodes the same from any state.
    // Some loops alternate between end states; repeating the cycle two to four times usually
    // settles them (a 28-sample multiple stays block-aligned).
    for (let reps = 1; reps <= (source.length % 28 === 0 ? 4 : 1); reps++) {
      pcm = new Int16Array(source.length * reps);
      for (let k = 0; k < reps; k++) pcm.set(source, k * source.length);
      nBlocks = Math.ceil(pcm.length / 28);
      let r = pass(0, 0, false);
      for (let k = 0; k < 8; k++) {
        const next = pass(r.old, r.older, false);
        if (next.old === r.old && next.older === r.older) return next.out;
        r = next;
      }
    }
    pcm = source; nBlocks = Math.max(1, Math.ceil(pcm.length / 28));
    return pass(0, 0, true).out;
  }

  // Pitch register value that plays a sample recorded at `rate` Hz at `semitones` above its pitch.
  function pitchFor(rate, semitones) {
    const p = Math.round((rate / 44100) * 0x1000 * Math.pow(2, (semitones || 0) / 12));
    return Math.max(0, Math.min(0x3FFF, p));
  }

  globalThis.PhSpu = { Ears, SPU, Voice, encodeAdpcm, pitchFor, RAM_SIZE, NUM_VOICES, REG_BASE, PHASE_OFF, spu2Memory, SPU2_RAM, SPU2_SAMPLES, SPU2_REV_END, SPU2_ADDR };
})();
