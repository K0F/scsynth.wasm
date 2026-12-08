// Pixel-accurate 1:1 integer-Bresenham CRT XYScope wrapper
// Loads freestanding pure-C WebAssembly module (xyscope.wasm, ~2 KB, zero libc)
// with zero-copy WASM linear-memory ImageData blit (+ identical JS fallback).
// License: CC BY-SA 4.0 (Kryštof Pešek / kof & Techné)

export function createPixelXYScope(canvas, wasmUrl = null) {
  const ctx = canvas.getContext("2d", { alpha: false });
  ctx.imageSmoothingEnabled = false;

  const W = canvas.width | 0;
  const H = canvas.height | 0;
  const CX = W >> 1;
  const CY = H >> 1;
  const R = Math.floor(Math.min(W, H) * 0.43);

  // WASM state (activates asynchronously as soon as xyscope.wasm streams in)
  let wasmEx = null;
  let wasmBufL = null;
  let wasmBufR = null;
  let wasmImg = null;
  let backend = "js";

  const resolvedUrl = wasmUrl || new URL("./xyscope.wasm", import.meta.url).href;
  (async () => {
    try {
      const resp = await fetch(resolvedUrl);
      if (!resp.ok) return;
      const bytes = await resp.arrayBuffer();
      const { instance } = await WebAssembly.instantiate(bytes, {});
      const ex = instance.exports;
      ex.xy_init(W, H);
      wasmBufL = new Float32Array(ex.memory.buffer, ex.xy_get_bufl(), 1024);
      wasmBufR = new Float32Array(ex.memory.buffer, ex.xy_get_bufr(), 1024);
      const rgbaView = new Uint8ClampedArray(ex.memory.buffer, ex.xy_get_rgba(), W * H * 4);
      wasmImg = new ImageData(rgbaView, W, H);
      wasmEx = ex;
      backend = "wasm";
    } catch {}
  })();

  // Identical pure-JS fallback while WASM loads (first ~5 ms)
  const fb = new Float32Array(W * H);
  const graticule = new Uint8Array(W * H);
  const img = ctx.createImageData(W, H);
  const u8 = img.data;
  for (let x = 0; x < W; x += 4) graticule[CY * W + x] = 1;
  for (let y = 0; y < H; y += 4) graticule[y * W + CX] = 1;
  for (let a = 0; a < 360; a += 3) {
    const rad = (a * Math.PI) / 180;
    const gx = Math.round(CX + Math.cos(rad) * R);
    const gy = Math.round(CY + Math.sin(rad) * R);
    if (gx >= 0 && gx < W && gy >= 0 && gy < H) graticule[gy * W + gx] = 1;
  }
  graticule[CY * W + CX] = 2;

  function plot(x, y, e) {
    if (x < 0 || x >= W || y < 0 || y >= H) return;
    const idx = y * W + x;
    const v = fb[idx] + e;
    fb[idx] = v > 1.0 ? 1.0 : v;
  }

  function bresenham(x0, y0, x1, y1, e) {
    let dx = Math.abs(x1 - x0), dy = -Math.abs(y1 - y0);
    const sx = x0 < x1 ? 1 : -1, sy = y0 < y1 ? 1 : -1;
    let err = dx + dy, guard = 0;
    while (guard++ < W + H) {
      plot(x0, y0, e);
      if (x0 === x1 && y0 === y1) break;
      const e2 = err << 1;
      if (e2 >= dy) { err += dy; x0 += sx; }
      if (e2 <= dx) { err += dx; y0 += sy; }
    }
  }

  function render({ anL, anR, bufL, bufR, playing, mode, phosphor, decay, idlePhase }) {
    const [cr, cg, cb] = phosphor;
    const modeInt = mode === "both" ? 1 : 0;

    if (wasmEx) {
      let n = 0;
      if (playing && anL && anR) {
        anL.getFloatTimeDomainData(wasmBufL);
        anR.getFloatTimeDomainData(wasmBufR);
        n = wasmBufL.length;
      }
      wasmEx.xy_render(n, playing ? 1 : 0, modeInt, cr, cg, cb, decay, idlePhase);
      ctx.putImageData(wasmImg, 0, 0);
      return { peakL: wasmEx.xy_peak_l(), peakR: wasmEx.xy_peak_r(), backend };
    }

    // JS fallback path
    const keep = Math.max(0.04, 1.0 - decay);
    for (let i = 0; i < fb.length; i++) {
      const v = fb[i] * keep;
      fb[i] = v < 0.015 ? 0 : v;
    }
    let peakL = 0, peakR = 0;
    if (playing && anL && anR && bufL && bufR) {
      anL.getFloatTimeDomainData(bufL);
      anR.getFloatTimeDomainData(bufR);
      const N = bufL.length;
      let px = Math.round(CX + bufL[0] * R), py = Math.round(CY - bufR[0] * R);
      for (let i = 1; i < N; i++) {
        const l = bufL[i], r = bufR[i];
        if (Math.abs(l) > peakL) peakL = Math.abs(l);
        if (Math.abs(r) > peakR) peakR = Math.abs(r);
        const x = Math.round(CX + l * R), y = Math.round(CY - r * R);
        const steps = Math.max(Math.abs(x - px), Math.abs(y - py));
        bresenham(px, py, x, y, Math.min(0.95, 0.20 + 1.65 / (1 + steps * 0.45)));
        px = x; py = y;
      }
    } else {
      const steps = 96, rad = R * 0.30;
      let px = Math.round(CX + Math.sin(idlePhase) * rad), py = CY;
      for (let i = 1; i <= steps; i++) {
        const a = (i / steps) * Math.PI * 2;
        const x = Math.round(CX + Math.sin(a * 3 + idlePhase) * rad);
        const y = Math.round(CY + Math.sin(a * 2) * rad);
        bresenham(px, py, x, y, 0.36);
        px = x; py = y;
      }
    }
    const bgR = 5, bgG = 6, bgB = 5;
    for (let i = 0, o = 0; i < fb.length; i++, o += 4) {
      const v = fb[i], g = graticule[i];
      if (v > 0) {
        u8[o] = bgR + ((cr - bgR) * v) | 0;
        u8[o + 1] = bgG + ((cg - bgG) * v) | 0;
        u8[o + 2] = bgB + ((cb - bgB) * v) | 0;
      } else if (g) {
        const gv = g === 2 ? 48 : 30;
        u8[o] = gv; u8[o + 1] = gv + 3; u8[o + 2] = gv;
      } else {
        u8[o] = bgR; u8[o + 1] = bgG; u8[o + 2] = bgB;
      }
      u8[o + 3] = 255;
    }
    ctx.putImageData(img, 0, 0);
    return { peakL, peakR, backend };
  }

  return { render };
}
