// Encodes long PlayStation samples off the page's main thread (Deep space's eight-second ensembles took about
// 0.33 s each there, a visible freeze when switching to it). The same encoder as the page, from the same files.
importScripts('spu-tables.js' + self.location.search, 'spu-core.js' + self.location.search);
self.onmessage = e => {
  const { id, src, opts } = e.data;
  try {
    const out = self.PhSpu.encodeAdpcm(src, opts);
    self.postMessage({ id, out }, [out.buffer]);
  } catch (err) { self.postMessage({ id, error: String(err) }); }
};
