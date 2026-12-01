// Reads the barcodes of one photo at its original resolution (before compress()), in a Web Worker.
// Message in: { id, file }; out: { id, symbols: [{ format, text, sid, box }] } | { id, error }.
// The .wasm is served from this folder (never the library's CDN default).
importScripts('zxing-reader.js');

ZXingWASM.prepareZXingModule({
  overrides: { locateFile: (path, prefix) => (path.endsWith('.wasm') ? new URL('zxing_reader.wasm', self.location.href).href : prefix + path) },
});

// DataBar omni / limited and ITF are left out: they find "symbols" in label texture and only ever carry a GTIN
const FORMATS = ['DataMatrix', 'QRCode', 'MicroQRCode', 'Code128', 'Code39', 'Code93', 'EAN13', 'EAN8', 'UPCA', 'UPCE', 'PDF417', 'Aztec', 'DataBarExp'];
const OPTIONS = { formats: FORMATS, tryHarder: true, tryRotate: true, tryInvert: false, tryDownscale: true, textMode: 'Plain', maxNumberOfSymbols: 32 };

function box(position, dx, dy, scale, w, h) {
  const pts = [position.topLeft, position.topRight, position.bottomLeft, position.bottomRight];
  const xs = pts.map((p) => p.x / scale + dx), ys = pts.map((p) => p.y / scale + dy);
  const r = (v) => Math.round(v * 10000) / 10000;
  return [r(Math.max(0, Math.min(...xs)) / w), r(Math.max(0, Math.min(...ys)) / h), r(Math.min(w, Math.max(...xs)) / w), r(Math.min(h, Math.max(...ys)) / h)];
}

const UPSCALE_BELOW = 2400;

// the whole photo, then 3×3 overlapping half-size tiles (small symbols on a wide shot), upscaled 2× on a small image
function* views(w, h) {
  yield [0, 0, w, h, 1, true];
  const tw = Math.floor(w / 2), th = Math.floor(h / 2);
  for (const scale of Math.max(w, h) <= UPSCALE_BELOW ? [1, 2] : [1]) {
    for (const y of [0, Math.floor(th / 2), th]) for (const x of [0, Math.floor(tw / 2), tw]) yield [x, y, tw, th, scale, false];
  }
}

function pixels(bmp, ctx, [x, y, vw, vh, scale]) {
  if (scale === 1) return ctx.getImageData(x, y, vw, vh);
  const big = new OffscreenCanvas(vw * scale, vh * scale).getContext('2d', { willReadFrequently: true });
  big.imageSmoothingQuality = 'high';
  big.drawImage(bmp, x, y, vw, vh, 0, 0, vw * scale, vh * scale);
  return big.getImageData(0, 0, vw * scale, vh * scale);
}

self.onmessage = async ({ data: { id, file } }) => {
  try {
    const bmp = await createImageBitmap(file);
    const { width: w, height: h } = bmp;
    const ctx = new OffscreenCanvas(w, h).getContext('2d', { willReadFrequently: true });
    ctx.drawImage(bmp, 0, 0);
    const found = new Map();
    for (const view of views(w, h)) {
      const [x, y, , , scale, whole] = view;
      const results = await ZXingWASM.readBarcodes(pixels(bmp, ctx, view), { ...OPTIONS, tryDownscale: whole });
      for (const r of results) {
        if (r.isValid && r.text && !found.has(r.text)) {
          found.set(r.text, { format: r.format, text: r.text, sid: r.symbologyIdentifier, box: box(r.position, x, y, scale, w, h) });
        }
      }
    }
    bmp.close();
    self.postMessage({ id, symbols: [...found.values()] });
  } catch (e) {
    self.postMessage({ id, error: String(e) });
  }
};
