// labelCodes(file) -> Promise<[{ format, text, sid, box }]>: the barcodes of a picked photo, read in a Web Worker on the
// original file (compress() halves the resolution, small DataMatrix symbols do not survive it). Never rejects: [] when
// the browser has no Worker / OffscreenCanvas / WebAssembly, on an error or after TIMEOUT_MS (the server reads again).
const labelCodes = (() => {
  const TIMEOUT_MS = 20000;
  const pool = { workers: [], next: 0, waiting: new Map(), seq: 0 };
  const base = new URL('.', document.currentScript?.src || location.href).href;

  function worker() {
    if (!pool.workers.length) {
      const n = Math.min(2, Math.max(1, (navigator.hardwareConcurrency || 2) - 2));
      for (let i = 0; i < n; i++) {
        const w = new Worker(new URL('worker.js', base));
        w.onmessage = ({ data }) => {
          const done = pool.waiting.get(data.id);
          pool.waiting.delete(data.id);
          done?.(data.symbols || []);
        };
        pool.workers.push(w);
      }
    }
    return pool.workers[pool.next++ % pool.workers.length];
  }

  return function labelCodes(file) {
    if (!window.Worker || !window.OffscreenCanvas || !window.WebAssembly) return Promise.resolve([]);
    const id = `b${++pool.seq}`;
    return new Promise((resolve) => {
      const timer = setTimeout(() => { pool.waiting.delete(id); resolve([]); }, TIMEOUT_MS);
      pool.waiting.set(id, (symbols) => { clearTimeout(timer); resolve(symbols); });
      try {
        worker().postMessage({ id, file });
      } catch (_) {
        clearTimeout(timer);
        pool.waiting.delete(id);
        resolve([]);
      }
    });
  };
})();
