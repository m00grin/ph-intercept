// Compresses the samples off the page's main thread: a console's whole set is too much for the frames of a running game
// (Crystal's dropped about 20 the first time it was picked). The same encoders as the page, from the same files.
importScripts('spu-tables.js' + self.location.search, 'spu-core.js' + self.location.search, 'n64-core.js' + self.location.search);
self.onmessage = e => {
  const { id, src, opts, n64 } = e.data;
  try {
    const out = n64 ? self.PhN64.encodeVadpcm(src, opts) : self.PhSpu.encodeAdpcm(src, opts);
    self.postMessage({ id, out }, [out.buffer]);
  } catch (err) { self.postMessage({ id, error: String(err) }); }
};
