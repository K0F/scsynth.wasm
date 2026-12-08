// Minimal self-hosted ISO/IEC 18004 QR Code encoder (Byte mode, EC Level L, Versions 1–20)
// Zero external dependencies, crisp 1-bit SVG output for scsynth.wasm & scsynth.wasm/dj.
// License: CC BY-SA 4.0 (Kryštof Pešek / kof & Techné)

const GF_EXP = new Uint8Array(512);
const GF_LOG = new Uint8Array(256);
(() => {
  let x = 1;
  for (let i = 0; i < 255; i++) {
    GF_EXP[i] = x;
    GF_LOG[x] = i;
    x <<= 1;
    if (x & 0x100) x ^= 0x11d;
  }
  for (let i = 255; i < 512; i++) GF_EXP[i] = GF_EXP[i - 255];
})();

function gfMul(a, b) {
  return (a === 0 || b === 0) ? 0 : GF_EXP[GF_LOG[a] + GF_LOG[b]];
}

function rsGenerator(deg) {
  let poly = new Uint8Array([1]);
  for (let i = 0; i < deg; i++) {
    const next = new Uint8Array(poly.length + 1);
    const root = GF_EXP[i];
    for (let j = 0; j < poly.length; j++) {
      next[j] ^= poly[j];
      next[j + 1] ^= gfMul(poly[j], root);
    }
    poly = next;
  }
  return poly;
}

function rsRemainder(data, ecLen) {
  const gen = rsGenerator(ecLen);
  const res = new Uint8Array(ecLen);
  for (let i = 0; i < data.length; i++) {
    const factor = data[i] ^ res[0];
    res.copyWithin(0, 1);
    res[ecLen - 1] = 0;
    if (factor !== 0) {
      for (let j = 0; j < ecLen; j++) res[j] ^= gfMul(gen[j + 1], factor);
    }
  }
  return res;
}

// EC Level L table for Versions 1..20: [totalCodewords, ecPerBlock, blocksG1, dataG1, blocksG2, dataG2]
const VER_L = [
  null,
  [26, 7, 1, 19, 0, 0],
  [44, 10, 1, 34, 0, 0],
  [70, 15, 1, 55, 0, 0],
  [100, 20, 1, 80, 0, 0],
  [134, 26, 1, 108, 0, 0],
  [172, 18, 2, 68, 0, 0],
  [196, 20, 2, 78, 0, 0],
  [242, 24, 2, 97, 0, 0],
  [292, 30, 2, 116, 0, 0],
  [346, 18, 2, 68, 2, 69],
  [404, 20, 4, 81, 0, 0],
  [466, 24, 2, 92, 2, 93],
  [532, 26, 4, 107, 0, 0],
  [581, 30, 3, 115, 1, 116],
  [655, 22, 5, 87, 1, 88],
  [733, 24, 5, 98, 1, 99],
  [815, 28, 1, 107, 5, 108],
  [901, 30, 5, 120, 1, 121],
  [991, 28, 3, 113, 4, 114],
  [1085, 28, 3, 107, 5, 108]
];

const ALIGN_POS = [
  null, [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34],
  [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50], [6, 30, 54],
  [6, 32, 58], [6, 34, 62], [6, 26, 46, 66], [6, 26, 48, 70],
  [6, 26, 50, 74], [6, 30, 54, 78], [6, 30, 56, 82], [6, 30, 58, 86],
  [6, 34, 62, 90]
];

function bchFormat(ecBits, mask) {
  const data = (ecBits << 3) | mask;
  let rem = data << 10;
  for (let i = 4; i >= 0; i--) {
    if (rem & (1 << (i + 10))) rem ^= 0x537 << i;
  }
  return ((data << 10) | rem) ^ 0x5412;
}

function bchVersion(ver) {
  let rem = ver << 12;
  for (let i = 5; i >= 0; i--) {
    if (rem & (1 << (i + 12))) rem ^= 0x1f25 << i;
  }
  return (ver << 12) | rem;
}

export function encodeQR(text) {
  const bytes = new TextEncoder().encode(text);
  let ver = 0;
  for (let v = 1; v < VER_L.length; v++) {
    const [, , b1, d1, b2, d2] = VER_L[v];
    const capBits = (b1 * d1 + b2 * d2) * 8;
    const ccBits = v < 10 ? 8 : 16;
    if (4 + ccBits + bytes.length * 8 <= capBits) { ver = v; break; }
  }
  if (!ver) return null;

  const [, ecLen, b1, d1, b2, d2] = VER_L[ver];
  const totalDataCw = b1 * d1 + b2 * d2;
  const bits = [];
  const pushBits = (val, n) => { for (let i = n - 1; i >= 0; i--) bits.push((val >>> i) & 1); };

  pushBits(0b0100, 4); // Byte mode
  pushBits(bytes.length, ver < 10 ? 8 : 16);
  for (const b of bytes) pushBits(b, 8);
  const maxBits = totalDataCw * 8;
  for (let i = 0; i < 4 && bits.length < maxBits; i++) bits.push(0);
  while (bits.length & 7) bits.push(0);
  const padBytes = [0xec, 0x11];
  let pi = 0;
  while (bits.length < maxBits) pushBits(padBytes[pi++ & 1], 8);

  const dataCw = new Uint8Array(totalDataCw);
  for (let i = 0; i < totalDataCw; i++) {
    let v = 0;
    for (let j = 0; j < 8; j++) v = (v << 1) | bits[i * 8 + j];
    dataCw[i] = v;
  }

  // Split into RS blocks & interleave
  const blocks = [];
  const ecs = [];
  let off = 0;
  for (let i = 0; i < b1; i++) {
    const blk = dataCw.subarray(off, off + d1); off += d1;
    blocks.push(blk); ecs.push(rsRemainder(blk, ecLen));
  }
  for (let i = 0; i < b2; i++) {
    const blk = dataCw.subarray(off, off + d2); off += d2;
    blocks.push(blk); ecs.push(rsRemainder(blk, ecLen));
  }

  const stream = [];
  const maxD = Math.max(d1, d2);
  for (let i = 0; i < maxD; i++) {
    for (const blk of blocks) if (i < blk.length) stream.push(blk[i]);
  }
  for (let i = 0; i < ecLen; i++) {
    for (const ec of ecs) stream.push(ec[i]);
  }

  // Build matrix
  const size = ver * 4 + 17;
  const mat = new Uint8Array(size * size);
  const fn = new Uint8Array(size * size); // 1 = function module
  const setFn = (r, c, dark) => { mat[r * size + c] = dark ? 1 : 0; fn[r * size + c] = 1; };

  const placeFinder = (r0, c0) => {
    for (let dr = -1; dr <= 7; dr++) {
      for (let dc = -1; dc <= 7; dc++) {
        const r = r0 + dr, c = c0 + dc;
        if (r < 0 || r >= size || c < 0 || c >= size) continue;
        const inOuter = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6;
        const dark = inOuter && (
          dr === 0 || dr === 6 || dc === 0 || dc === 6 ||
          (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4)
        );
        setFn(r, c, dark);
      }
    }
  };
  placeFinder(0, 0);
  placeFinder(0, size - 7);
  placeFinder(size - 7, 0);

  // Timing patterns
  for (let i = 8; i < size - 8; i++) {
    if (!fn[6 * size + i]) setFn(6, i, (i & 1) === 0);
    if (!fn[i * size + 6]) setFn(i, 6, (i & 1) === 0);
  }
  // Dark module
  setFn(4 * ver + 9, 8, true);

  // Alignment patterns (skip only the 3 corner finder patterns, NOT the timing lines)
  const ap = ALIGN_POS[ver];
  const apLast = ap.length ? ap[ap.length - 1] : 0;
  for (const r0 of ap) {
    for (const c0 of ap) {
      if ((r0 === 6 && c0 === 6) || (r0 === 6 && c0 === apLast) || (r0 === apLast && c0 === 6)) continue;
      for (let dr = -2; dr <= 2; dr++) {
        for (let dc = -2; dc <= 2; dc++) {
          const dark = Math.max(Math.abs(dr), Math.abs(dc)) !== 1;
          setFn(r0 + dr, c0 + dc, dark);
        }
      }
    }
  }

  // Reserve format info areas
  for (let i = 0; i <= 8; i++) {
    if (i !== 6) {
      fn[8 * size + i] = 1;
      fn[i * size + 8] = 1;
    }
  }
  for (let i = 0; i < 8; i++) fn[8 * size + (size - 1 - i)] = 1;
  for (let i = 0; i < 7; i++) fn[(size - 1 - i) * size + 8] = 1;

  // Version info (v >= 7)
  if (ver >= 7) {
    const vbits = bchVersion(ver);
    for (let i = 0; i < 18; i++) {
      const bit = (vbits >>> i) & 1;
      const a = Math.floor(i / 3), b = size - 11 + (i % 3);
      setFn(a, b, bit);
      setFn(b, a, bit);
    }
  }

  // Place data bits in upward/downward 2-column zig-zag
  let bitIdx = 0;
  const totalBits = stream.length * 8;
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5;
    const upward = ((right + (right < 6 ? 1 : 0)) & 2) === 0;
    for (let step = 0; step < size; step++) {
      const r = upward ? (size - 1 - step) : step;
      for (let dx = 0; dx < 2; dx++) {
        const c = right - dx;
        if (fn[r * size + c]) continue;
        let dark = 0;
        if (bitIdx < totalBits) {
          dark = (stream[bitIdx >>> 3] >>> (7 - (bitIdx & 7))) & 1;
          bitIdx++;
        }
        mat[r * size + c] = dark;
      }
    }
  }

  // Evaluate masks 0..7 and pick lowest penalty
  const maskFns = [
    (r, c) => ((r + c) & 1) === 0,
    (r, c) => (r & 1) === 0,
    (r, c) => c % 3 === 0,
    (r, c) => (r + c) % 3 === 0,
    (r, c) => ((Math.floor(r / 2) + Math.floor(c / 3)) & 1) === 0,
    (r, c) => ((r * c) % 2) + ((r * c) % 3) === 0,
    (r, c) => ((((r * c) % 2) + ((r * c) % 3)) & 1) === 0,
    (r, c) => ((((r + c) % 2) + ((r * c) % 3)) & 1) === 0
  ];

  const writeFormat = (m, maskId) => {
    const fbits = bchFormat(0b01, maskId); // EC Level L = 01
    for (let i = 0; i <= 5; i++) m[8 * size + i] = (fbits >>> (14 - i)) & 1;
    m[8 * size + 7] = (fbits >>> 8) & 1;
    m[8 * size + 8] = (fbits >>> 7) & 1;
    m[7 * size + 8] = (fbits >>> 6) & 1;
    for (let i = 9; i < 15; i++) m[(14 - i) * size + 8] = (fbits >>> (14 - i)) & 1;
    for (let i = 0; i < 8; i++) m[8 * size + (size - 1 - i)] = (fbits >>> i) & 1;
    for (let i = 0; i < 7; i++) m[(size - 1 - i) * size + 8] = (fbits >>> (14 - i)) & 1;
  };

  let bestMask = 0, bestPen = Infinity, bestMat = null;
  for (let mId = 0; mId < 8; mId++) {
    const cand = mat.slice();
    const mf = maskFns[mId];
    for (let r = 0; r < size; r++) {
      for (let c = 0; c < size; c++) {
        if (!fn[r * size + c] && mf(r, c)) cand[r * size + c] ^= 1;
      }
    }
    writeFormat(cand, mId);
    // Quick standard penalty (runs + 2x2 blocks + balance)
    let pen = 0, darkCount = 0;
    for (let r = 0; r < size; r++) {
      let runR = 1, runC = 1;
      for (let c = 0; c < size; c++) {
        const v = cand[r * size + c];
        if (v) darkCount++;
        if (c > 0) {
          if (v === cand[r * size + c - 1]) runR++;
          else { if (runR >= 5) pen += 3 + (runR - 5); runR = 1; }
          if (cand[c * size + r] === cand[(c - 1) * size + r]) runC++;
          else { if (runC >= 5) pen += 3 + (runC - 5); runC = 1; }
        }
        if (r > 0 && c > 0) {
          const s = v + cand[r * size + c - 1] + cand[(r - 1) * size + c] + cand[(r - 1) * size + c - 1];
          if (s === 0 || s === 4) pen += 3;
        }
      }
      if (runR >= 5) pen += 3 + (runR - 5);
      if (runC >= 5) pen += 3 + (runC - 5);
    }
    pen += Math.abs(Math.round((darkCount * 100) / (size * size)) - 50) * 2;
    if (pen < bestPen) { bestPen = pen; bestMask = mId; bestMat = cand; }
  }

  return { size, version: ver, mask: bestMask, modules: bestMat };
}

export function qrToSvg(text, { margin = 4, fg = "#111111", bg = "#ffffff", pxSize = 144 } = {}) {
  const qr = encodeQR(text);
  if (!qr) return null;
  const { size, modules } = qr;
  const vb = size + margin * 2;
  let path = "";
  for (let r = 0; r < size; r++) {
    let c = 0;
    while (c < size) {
      if (!modules[r * size + c]) { c++; continue; }
      const start = c;
      while (c < size && modules[r * size + c]) c++;
      path += `M${start + margin},${r + margin}h${c - start}v1h-${c - start}z`;
    }
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${vb} ${vb}" width="${pxSize}" height="${pxSize}" shape-rendering="crispEdges" role="img" aria-label="QR kód sdílecího odkazu"><rect width="${vb}" height="${vb}" fill="${bg}"/><path fill="${fg}" d="${path}"/></svg>`;
}
