// webm2opus.js — Zero-dependency lossless WebM/Opus -> RFC 7845 Ogg/Opus (.opus) remuxer
// Extracts raw Opus packets from MediaRecorder's WebM (EBML) container and wraps them
// into a standard seekable Ogg/Opus stream with exact 48 kHz granule positions & duration.

const OGG_CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let i = 0; i < 256; i++) {
    let r = i << 24;
    for (let j = 0; j < 8; j++) {
      r = (r & 0x80000000) ? ((r << 1) ^ 0x04c11db7) : (r << 1);
    }
    t[i] = r >>> 0;
  }
  return t;
})();

function oggCrc32(bytes) {
  let crc = 0;
  for (let i = 0; i < bytes.length; i++) {
    crc = ((crc << 8) ^ OGG_CRC_TABLE[((crc >>> 24) ^ bytes[i]) & 0xff]) >>> 0;
  }
  return crc >>> 0;
}

// RFC 6716 Section 3.1 / 3.2: exact sample count at 48 kHz for an Opus packet
function opusPacketSamples48k(pkt) {
  if (!pkt || pkt.length < 1) return 0;
  const toc = pkt[0];
  const cfg = toc >> 3;
  let frameSamples;
  if (cfg < 12) {
    // SILK-only: 10, 20, 40, 60 ms
    frameSamples = [480, 960, 1920, 2880][cfg & 3];
  } else if (cfg < 16) {
    // Hybrid: 10, 20 ms
    frameSamples = [480, 960][cfg & 1];
  } else {
    // CELT-only: 2.5, 5, 10, 20 ms
    frameSamples = [120, 240, 480, 960][cfg & 3];
  }
  const code = toc & 3;
  let frames;
  if (code === 0) frames = 1;
  else if (code === 1 || code === 2) frames = 2;
  else frames = pkt.length >= 2 ? (pkt[1] & 0x3f) : 1;
  return frames * frameSamples;
}

function readEbmlId(buf, pos) {
  if (pos >= buf.length) return null;
  const b0 = buf[pos];
  let len = 1;
  let mask = 0x80;
  while (len <= 4 && (b0 & mask) === 0) {
    mask >>= 1;
    len++;
  }
  if (len > 4 || pos + len > buf.length) return null;
  let id = 0;
  for (let i = 0; i < len; i++) id = id * 256 + buf[pos + i];
  return { id, len };
}

function readEbmlVint(buf, pos) {
  if (pos >= buf.length) return null;
  const b0 = buf[pos];
  let len = 1;
  let mask = 0x80;
  while (len <= 8 && (b0 & mask) === 0) {
    mask >>= 1;
    len++;
  }
  if (len > 8 || pos + len > buf.length) return null;
  let val = b0 & (mask - 1);
  let allOnes = (val === (mask - 1));
  for (let i = 1; i < len; i++) {
    val = val * 256 + buf[pos + i];
    if (buf[pos + i] !== 0xff) allOnes = false;
  }
  return { val: allOnes ? -1 : val, len };
}

// Container EBML elements we descend into
const CONTAINER_IDS = new Set([
  0x18538067, // Segment
  0x1654ae6b, // Tracks
  0xae,       // TrackEntry
  0x1f43b675, // Cluster
  0xa0,       // BlockGroup
]);

function extractOpusFromWebm(buf) {
  let opusHead = null;
  const packets = [];

  function parseBlock(start, end) {
    const tn = readEbmlVint(buf, start);
    if (!tn) return;
    let p = start + tn.len;
    if (p + 3 > end) return;
    // 2 bytes relative timecode + 1 byte flags
    const flags = buf[p + 2];
    p += 3;
    const lacing = (flags >> 1) & 3;
    if (lacing === 0) {
      if (p < end) packets.push(buf.subarray(p, end));
      return;
    }
    if (p >= end) return;
    const nFrames = buf[p++] + 1;
    if (lacing === 2) {
      // Fixed-size lacing
      const fSize = Math.floor((end - p) / nFrames);
      for (let i = 0; i < nFrames && p + fSize <= end; i++) {
        packets.push(buf.subarray(p, p + fSize));
        p += fSize;
      }
    } else if (lacing === 1) {
      // Xiph lacing
      const sizes = [];
      for (let i = 0; i < nFrames - 1 && p < end; i++) {
        let s = 0;
        while (p < end) {
          const b = buf[p++];
          s += b;
          if (b < 255) break;
        }
        sizes.push(s);
      }
      for (const s of sizes) {
        if (p + s <= end) packets.push(buf.subarray(p, p + s));
        p += s;
      }
      if (p < end) packets.push(buf.subarray(p, end));
    } else if (lacing === 3) {
      // EBML lacing
      const sizes = [];
      let prev = 0;
      for (let i = 0; i < nFrames - 1 && p < end; i++) {
        const v = readEbmlVint(buf, p);
        if (!v) break;
        p += v.len;
        if (i === 0) {
          prev = v.val;
        } else {
          const bias = Math.pow(2, v.len * 7 - 1) - 1;
          prev += (v.val - bias);
        }
        sizes.push(prev);
      }
      for (const s of sizes) {
        if (s > 0 && p + s <= end) packets.push(buf.subarray(p, p + s));
        p += Math.max(0, s);
      }
      if (p < end) packets.push(buf.subarray(p, end));
    }
  }

  function walk(start, end) {
    let pos = start;
    while (pos < end) {
      const idInfo = readEbmlId(buf, pos);
      if (!idInfo) break;
      pos += idInfo.len;
      const szInfo = readEbmlVint(buf, pos);
      if (!szInfo) break;
      pos += szInfo.len;

      const elemEnd = (szInfo.val < 0) ? end : Math.min(end, pos + szInfo.val);

      if (CONTAINER_IDS.has(idInfo.id)) {
        walk(pos, elemEnd);
      } else if (idInfo.id === 0x63a2) {
        // CodecPrivate — look for "OpusHead"
        if (elemEnd - pos >= 19 &&
            buf[pos] === 0x4f && buf[pos + 1] === 0x70 &&
            buf[pos + 2] === 0x75 && buf[pos + 3] === 0x73 &&
            buf[pos + 4] === 0x48 && buf[pos + 5] === 0x65 &&
            buf[pos + 6] === 0x61 && buf[pos + 7] === 0x64) {
          opusHead = new Uint8Array(buf.subarray(pos, elemEnd));
        }
      } else if (idInfo.id === 0xa3 || idInfo.id === 0xa1) {
        // SimpleBlock (0xA3) or Block (0xA1)
        parseBlock(pos, elemEnd);
      }

      if (szInfo.val < 0) break;
      pos = elemEnd;
    }
  }

  walk(0, buf.length);

  if (!opusHead) {
    // Fallback standard RFC 7845 OpusHead: 2 ch, pre-skip 312, 48000 Hz
    opusHead = new Uint8Array(19);
    const dv = new DataView(opusHead.buffer);
    opusHead.set([0x4f, 0x70, 0x75, 0x73, 0x48, 0x65, 0x61, 0x64], 0); // "OpusHead"
    opusHead[8] = 1;                  // version
    opusHead[9] = 2;                  // channels
    dv.setUint16(10, 312, true);      // pre-skip
    dv.setUint32(12, 48000, true);    // input sample rate
    dv.setInt16(16, 0, true);         // output gain
    opusHead[18] = 0;                 // channel mapping family
  }

  return { opusHead, packets };
}

function buildOpusTags(vendor = "kof-dj / scsynth.wasm") {
  const enc = new TextEncoder().encode(vendor);
  const out = new Uint8Array(8 + 4 + enc.length + 4);
  const dv = new DataView(out.buffer);
  out.set([0x4f, 0x70, 0x75, 0x73, 0x54, 0x61, 0x67, 0x73], 0); // "OpusTags"
  dv.setUint32(8, enc.length, true);
  out.set(enc, 12);
  dv.setUint32(12 + enc.length, 0, true); // 0 user comments
  return out;
}

function makeOggPage(headerType, granulePos, serial, seqNo, packetList) {
  const segs = [];
  let payloadLen = 0;
  for (const pkt of packetList) {
    payloadLen += pkt.length;
    let rem = pkt.length;
    while (rem >= 255) {
      segs.push(255);
      rem -= 255;
    }
    segs.push(rem);
  }
  const page = new Uint8Array(27 + segs.length + payloadLen);
  const dv = new DataView(page.buffer);
  page.set([0x4f, 0x67, 0x67, 0x53], 0); // "OggS"
  page[4] = 0;                           // stream_structure_version
  page[5] = headerType;
  const gBig = BigInt(granulePos);
  dv.setUint32(6, Number(gBig & 0xffffffffn), true);
  dv.setUint32(10, Number((gBig >> 32n) & 0xffffffffn), true);
  dv.setUint32(14, serial >>> 0, true);
  dv.setUint32(18, seqNo >>> 0, true);
  dv.setUint32(22, 0, true);             // CRC placeholder
  page[26] = segs.length;
  for (let i = 0; i < segs.length; i++) page[27 + i] = segs[i];
  let off = 27 + segs.length;
  for (const pkt of packetList) {
    page.set(pkt, off);
    off += pkt.length;
  }
  dv.setUint32(22, oggCrc32(page), true);
  return page;
}

/**
 * Losslessly remuxes a WebM/Opus ArrayBuffer or Uint8Array into RFC 7845 Ogg/Opus (.opus).
 * @param {ArrayBuffer|Uint8Array} input
 * @param {string} [vendor]
 * @returns {Uint8Array}
 */
export function webmToOggOpus(input, vendor = "kof-dj / scsynth.wasm") {
  const buf = input instanceof Uint8Array ? input : new Uint8Array(input);
  const { opusHead, packets } = extractOpusFromWebm(buf);
  if (packets.length === 0) {
    throw new Error("webmToOggOpus: no Opus packets found in WebM stream");
  }

  const preSkip = new DataView(opusHead.buffer, opusHead.byteOffset, opusHead.byteLength).getUint16(10, true);
  const serial = 0x6b6f6631; // "kof1"
  const pages = [];
  let seq = 0;

  // Page 0: BOS OpusHead, Page 1: OpusTags
  pages.push(makeOggPage(0x02, 0, serial, seq++, [opusHead]));
  pages.push(makeOggPage(0x00, 0, serial, seq++, [buildOpusTags(vendor)]));

  // Data pages (~1 s / <= 240 lacing segments per page)
  let granule = preSkip;
  let batch = [];
  let batchSegs = 0;

  for (let i = 0; i < packets.length; i++) {
    const pkt = packets[i];
    const pktSegs = Math.floor(pkt.length / 255) + 1;
    if (batch.length > 0 && (batchSegs + pktSegs > 250 || batch.length >= 50)) {
      pages.push(makeOggPage(0x00, granule, serial, seq++, batch));
      batch = [];
      batchSegs = 0;
    }
    batch.push(pkt);
    batchSegs += pktSegs;
    granule += opusPacketSamples48k(pkt);
  }
  if (batch.length > 0) {
    pages.push(makeOggPage(0x04, granule, serial, seq++, batch)); // EOS
  }

  let total = 0;
  for (const p of pages) total += p.length;
  const out = new Uint8Array(total);
  let off = 0;
  for (const p of pages) {
    out.set(p, off);
    off += p.length;
  }
  return out;
}
