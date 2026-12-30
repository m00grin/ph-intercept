// The chip on a page without an AudioWorklet. Browsers keep that for https and localhost, so a page opened at a home
// server's own address (http://192.168.1.20:4653) has none. Here the same chip code from spu-worklet.js runs in a plain
// worker, and the page plays the finished blocks back to back (workerNode in sound.js).
//   in:  { start: { rate, options } }, { m } (a message for the chip), { pull: frames }
//   out: { m } (a message from the chip), { L, R } (the next block)
let chip = null;
const kinds = {};
self.AudioWorkletProcessor = class { constructor() { this.port = { onmessage: null, postMessage: m => self.postMessage({ m }) }; } };
self.registerProcessor = (name, kind) => { kinds[name] = kind; };
self.onmessage = e => {
  const d = e.data;
  if (d.start) {
    self.sampleRate = d.start.rate;
    importScripts(...['spu-tables.js', 'spu-core.js', 'n64-core.js', 'spu-worklet.js'].map(f => f + self.location.search));
    chip = new kinds['ph-spu']({ processorOptions: d.start.options });
  } else if (d.m) chip.port.onmessage({ data: d.m });
  else if (d.pull) {
    const L = new Float32Array(d.pull), R = new Float32Array(d.pull);
    for (let k = 0; k < d.pull; k += 128) chip.process([], [[L.subarray(k, k + 128), R.subarray(k, k + 128)]]);
    self.postMessage({ L, R }, [L.buffer, R.buffer]);
  }
};
