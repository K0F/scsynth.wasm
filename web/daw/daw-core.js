// daw-core.js — Pure DOM-free timeline state, fade envelopes, scheduler & persistence
// License: CC BY-SA 4.0 (Kryštof Pešek / kof & Techné)

export const STEM_BUSES = [10, 12, 14, 16];
export const STEM_LABELS = ["A:LEAD", "B:BODY", "C:BED", "D:GHOST"];
export const MULT_VALUES = [0.25, 0.5, 1.0, 2.0, 4.0];
export const MAX_TRACKS = 12;

let clipSeq = 1;

function clamp(v, lo, hi) {
  const n = Number(v);
  if (!Number.isFinite(n)) return lo;
  return n < lo ? lo : (n > hi ? hi : n);
}

function nextClipId(project) {
  const used = new Set((project?.clips || []).map((c) => c.id));
  while (used.has(`c${clipSeq}`)) clipSeq++;
  return `c${clipSeq++}`;
}

export function defaultMaster() {
  return {
    compAmt: 0.68,
    compThresh: 0.26,
    revMix: 0.34,
    revRoom: 0.84,
    dubFb: 0.48,
    dubSend: 0.22,
    mFlt: 0.0,
    mDrive: 1.15,
    masterGain: 0.96,
    tailSec: 4.0
  };
}

export function createStarterProject() {
  const project = {
    version: 1,
    name: "kof-daw-sketch",
    bpm: 110,
    autoRms: true,
    tracks: [
      { id: 0, name: "T1 LEAD",  stem: 0, mute: false, solo: false, gain: 1.00 },
      { id: 1, name: "T2 BODY",  stem: 1, mute: false, solo: false, gain: 0.90 },
      { id: 2, name: "T3 BED",   stem: 2, mute: false, solo: false, gain: 0.84 },
      { id: 3, name: "T4 GHOST", stem: 3, mute: false, solo: false, gain: 0.72 }
    ],
    clips: [],
    master: defaultMaster()
  };

  addClip(project, { track: 0, start: 0.0,  dur: 18.0, fadeIn: 3.0, fadeOut: 5.0, gain: 0.95, tempoMult: 1.0, spread: 0.50, sketchId: "kof_symbol",    label: "kof_symbol" });
  addClip(project, { track: 1, start: 4.0,  dur: 20.0, fadeIn: 4.5, fadeOut: 6.0, gain: 0.78, tempoMult: 1.0, spread: 0.70, sketchId: "kof_primes",    label: "kof_primes" });
  addClip(project, { track: 2, start: 8.0,  dur: 22.0, fadeIn: 5.0, fadeOut: 7.0, gain: 0.68, tempoMult: 0.5, spread: 0.85, sketchId: "kof_jedna",     label: "kof_jedna" });
  addClip(project, { track: 3, start: 14.0, dur: 18.0, fadeIn: 4.0, fadeOut: 6.0, gain: 0.52, tempoMult: 1.0, spread: 0.95, sketchId: "kof_reseter50", label: "kof_reseter50" });
  return project;
}

export function addTrack(project, opts = {}) {
  if (!project || !Array.isArray(project.tracks)) return null;
  if (project.tracks.length >= MAX_TRACKS) return null;
  const idx = project.tracks.length;
  const stem = clamp(opts.stem !== undefined ? Math.round(opts.stem) : (idx % 4), 0, 3);
  const tag = STEM_LABELS[stem].split(":")[1] || "STEM";
  const tr = {
    id: idx,
    name: typeof opts.name === "string" && opts.name.trim() ? opts.name.trim().slice(0, 20) : `T${idx + 1} ${tag}`,
    stem,
    mute: Boolean(opts.mute),
    solo: Boolean(opts.solo),
    gain: clamp(opts.gain !== undefined ? opts.gain : 0.9, 0.0, 1.5)
  };
  project.tracks.push(tr);
  return tr;
}

export function removeTrack(project, trackIndex) {
  if (!project || !Array.isArray(project.tracks) || project.tracks.length <= 1) return false;
  if (trackIndex < 0 || trackIndex >= project.tracks.length) return false;
  project.tracks.splice(trackIndex, 1);
  project.tracks.forEach((tr, i) => { tr.id = i; });
  project.clips = project.clips
    .filter((c) => c.track !== trackIndex)
    .map((c) => (c.track > trackIndex ? { ...c, track: c.track - 1 } : c));
  return true;
}

function normalizeClip(project, raw, existingId = null) {
  const maxTrack = Math.max(0, project.tracks.length - 1);
  const dur = clamp(raw.dur !== undefined ? raw.dur : 16.0, 0.25, 3600.0);
  const start = clamp(raw.start !== undefined ? raw.start : 0.0, 0.0, 7200.0);
  const fadeIn = clamp(raw.fadeIn !== undefined ? raw.fadeIn : Math.min(3.0, dur * 0.25), 0.0, dur);
  const fadeOut = clamp(raw.fadeOut !== undefined ? raw.fadeOut : Math.min(4.0, dur * 0.30), 0.0, dur);
  const mult = MULT_VALUES.includes(Number(raw.tempoMult)) ? Number(raw.tempoMult) : 1.0;
  const sketchId = typeof raw.sketchId === "string" && raw.sketchId.trim() ? raw.sketchId.trim().slice(0, 128) : "kof_symbol";
  const label = typeof raw.label === "string" && raw.label.trim() ? raw.label.trim().slice(0, 48) : sketchId.slice(0, 48);
  const cleanCode = (typeof raw.code === "string" && raw.code.trim().length > 0) ? raw.code : null;
  let id = existingId;
  if (!id) {
    const used = new Set((project?.clips || []).map((c) => c.id));
    const cand = (typeof raw.id === "string" && raw.id.trim()) ? raw.id.trim().slice(0, 32) : "";
    id = (cand && !used.has(cand)) ? cand : nextClipId(project);
  }
  return {
    id,
    track: clamp(Math.round(raw.track !== undefined ? raw.track : 0), 0, maxTrack),
    start,
    dur,
    fadeIn,
    fadeOut,
    gain: clamp(raw.gain !== undefined ? raw.gain : 0.85, 0.0, 1.5),
    tempoMult: mult,
    spread: clamp(raw.spread !== undefined ? raw.spread : 0.6, 0.0, 1.0),
    sketchId,
    label,
    code: cleanCode,
    customDef: typeof raw.customDef === "string" && raw.customDef.trim() ? raw.customDef.trim() : null,
    customBytes: raw.customBytes instanceof Uint8Array ? raw.customBytes : null
  };
}

export function addClip(project, opts = {}) {
  const clip = normalizeClip(project, opts, null);
  project.clips.push(clip);
  return clip;
}

export function updateClip(project, clipId, patch = {}) {
  const idx = project.clips.findIndex((c) => c.id === clipId);
  if (idx < 0) return null;
  const merged = normalizeClip(project, { ...project.clips[idx], ...patch }, clipId);
  Object.assign(project.clips[idx], merged);
  return project.clips[idx];
}

export function duplicateClip(project, clipId) {
  const src = project.clips.find((c) => c.id === clipId);
  if (!src) return null;
  return addClip(project, {
    ...src,
    id: undefined,
    start: src.start + src.dur
  });
}

export function deleteClip(project, clipId) {
  const before = project.clips.length;
  project.clips = project.clips.filter((c) => c.id !== clipId);
  return project.clips.length < before;
}

export function computeProjectEnd(project) {
  if (!project || !Array.isArray(project.clips) || project.clips.length === 0) return 0;
  let end = 0;
  for (const c of project.clips) {
    const ce = c.start + c.dur;
    if (ce > end) end = ce;
  }
  return end;
}

export function isTrackAudible(project, trackIndex) {
  const tr = project?.tracks?.[trackIndex];
  if (!tr || tr.mute) return false;
  const anySolo = project.tracks.some((t) => t.solo);
  if (anySolo && !tr.solo) return false;
  return true;
}

export function computeClipEnvelope(clip, t) {
  if (!clip || clip.dur <= 0) return 0;
  const dt = t - clip.start;
  if (dt < 0 || dt >= clip.dur) return 0;

  let fi = Math.max(0, Number(clip.fadeIn) || 0);
  let fo = Math.max(0, Number(clip.fadeOut) || 0);
  const sum = fi + fo;
  if (sum > clip.dur && sum > 0) {
    const ratio = clip.dur / sum;
    fi *= ratio;
    fo *= ratio;
  }

  let env = 1.0;
  if (fi > 0 && dt < fi) {
    env *= 0.5 - 0.5 * Math.cos(Math.PI * (dt / fi));
  }
  const rem = clip.dur - dt;
  if (fo > 0 && rem < fo) {
    env *= 0.5 - 0.5 * Math.cos(Math.PI * (rem / fo));
  }
  return clamp(env, 0.0, 1.0);
}

export function computeClipAmp(clip, track, trim, activeCount, t) {
  const env = computeClipEnvelope(clip, t);
  if (env <= 0) return 0;
  const n = Math.max(1, Number(activeCount) || 1);
  const polyNorm = 1.0 / Math.sqrt(0.45 + 0.55 * n);
  const trGain = track ? clamp(track.gain, 0.0, 1.5) : 1.0;
  const trm = clamp(trim !== undefined ? trim : 1.0, 0.05, 4.0);
  const amp = 0.36 * trm * polyNorm * clamp(clip.gain, 0.0, 1.5) * trGain * env;
  return clamp(amp, 0.0, 0.75);
}

export function planSchedulerTick(project, t, activeMap, trimFn, defNameFn) {
  const spawn = [];
  const update = [];
  const free = [];
  const want = [];

  for (const clip of project.clips) {
    if (t >= clip.start && t < clip.start + clip.dur && isTrackAudible(project, clip.track)) {
      want.push(clip);
    }
  }
  const wantIds = new Set(want.map((c) => c.id));
  const activeCount = Math.max(1, want.length);
  const baseHz = clamp(project.bpm || 110, 30, 260) / 60.0;

  // Free active nodes that ended, were deleted, muted/un-soloed, or changed synthdef
  for (const [clipId, info] of activeMap.entries()) {
    const clip = wantIds.has(clipId) ? want.find((c) => c.id === clipId) : null;
    if (!clip) {
      free.push({ clipId, nid: info.nid });
      continue;
    }
    const wantDef = defNameFn ? defNameFn(clip) : (clip.customDef || clip.sketchId);
    if (info.defName && info.defName !== wantDef) {
      free.push({ clipId, nid: info.nid });
    }
  }
  const freeingIds = new Set(free.map((f) => f.clipId));

  for (const clip of want) {
    const track = project.tracks[clip.track];
    const trim = project.autoRms && trimFn ? trimFn(clip) : 1.0;
    const amp = computeClipAmp(clip, track, trim, activeCount, t);
    const defName = defNameFn ? defNameFn(clip) : (clip.customDef || clip.sketchId);
    const bus = STEM_BUSES[clamp(track ? track.stem : 0, 0, 3)];
    const tempoHz = clamp(baseHz * (clip.tempoMult || 1.0), 0.15, 8.0);
    const cur = activeMap.get(clip.id);

    if (!cur || freeingIds.has(clip.id)) {
      spawn.push({
        clipId: clip.id,
        clip,
        defName,
        bus,
        tempoHz,
        amp,
        spread: clip.spread
      });
    } else {
      const ampChanged = Math.abs(amp - cur.lastAmp) > 0.002;
      const busChanged = cur.bus !== undefined && cur.bus !== bus;
      const tempoChanged = cur.tempoHz !== undefined && Math.abs(tempoHz - cur.tempoHz) > 0.001;
      const spreadChanged = cur.spread !== undefined && Math.abs(clip.spread - cur.spread) > 0.005;
      if (ampChanged || busChanged || tempoChanged || spreadChanged) {
        update.push({
          clipId: clip.id,
          nid: cur.nid,
          amp,
          bus: busChanged ? bus : undefined,
          tempoHz: tempoChanged ? tempoHz : undefined,
          spread: spreadChanged ? clip.spread : undefined
        });
      }
    }
  }

  return { spawn, update, free };
}

export function snapTime(t, bpm, mode) {
  const v = Math.max(0, Number(t) || 0);
  if (mode === "1s") return Math.round(v);
  if (mode === "bar") {
    const bar = 240.0 / clamp(bpm || 110, 30, 260);
    return Math.round(v / bar) * bar;
  }
  return v;
}

export function serializeProject(project) {
  const clean = {
    version: 1,
    name: typeof project.name === "string" ? project.name : "untitled",
    bpm: clamp(project.bpm, 30, 260),
    autoRms: Boolean(project.autoRms),
    tracks: project.tracks.map((tr, i) => ({
      id: i,
      name: tr.name,
      stem: clamp(tr.stem, 0, 3),
      mute: Boolean(tr.mute),
      solo: Boolean(tr.solo),
      gain: clamp(tr.gain, 0, 1.5)
    })),
    clips: project.clips.map((c) => ({
      id: c.id,
      track: c.track,
      start: Number(c.start.toFixed(4)),
      dur: Number(c.dur.toFixed(4)),
      fadeIn: Number(c.fadeIn.toFixed(4)),
      fadeOut: Number(c.fadeOut.toFixed(4)),
      gain: Number(c.gain.toFixed(4)),
      tempoMult: c.tempoMult,
      spread: Number(c.spread.toFixed(4)),
      sketchId: c.sketchId,
      label: c.label,
      code: c.code
    })),
    master: { ...defaultMaster(), ...(project.master || {}) }
  };
  return JSON.stringify(clean, null, 2);
}

export function deserializeProject(jsonStr) {
  let raw;
  try {
    raw = JSON.parse(jsonStr);
  } catch (err) {
    return { ok: false, error: `Neplatný JSON: ${err.message}` };
  }
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return { ok: false, error: "Projekt musí být JSON objekt." };
  }
  const dm = defaultMaster();
  const rm = (raw.master && typeof raw.master === "object") ? raw.master : {};
  const project = {
    version: 1,
    name: typeof raw.name === "string" && raw.name.trim() ? raw.name.trim().slice(0, 64) : "untitled",
    bpm: clamp(raw.bpm !== undefined ? raw.bpm : 110, 30, 260),
    autoRms: raw.autoRms !== undefined ? Boolean(raw.autoRms) : true,
    tracks: [],
    clips: [],
    master: {
      compAmt:    clamp(rm.compAmt    !== undefined ? rm.compAmt    : dm.compAmt,    0.0, 1.0),
      compThresh: clamp(rm.compThresh !== undefined ? rm.compThresh : dm.compThresh, 0.08, 0.90),
      revMix:     clamp(rm.revMix     !== undefined ? rm.revMix     : dm.revMix,     0.0, 0.85),
      revRoom:    clamp(rm.revRoom    !== undefined ? rm.revRoom    : dm.revRoom,    0.1, 0.98),
      dubFb:      clamp(rm.dubFb      !== undefined ? rm.dubFb      : dm.dubFb,      0.0, 0.90),
      dubSend:    clamp(rm.dubSend    !== undefined ? rm.dubSend    : dm.dubSend,    0.0, 0.80),
      mFlt:       clamp(rm.mFlt       !== undefined ? rm.mFlt       : dm.mFlt,      -1.0, 1.0),
      mDrive:     clamp(rm.mDrive     !== undefined ? rm.mDrive     : dm.mDrive,     0.6, 4.0),
      masterGain: clamp(rm.masterGain !== undefined ? rm.masterGain : dm.masterGain, 0.0, 1.5),
      tailSec:    clamp(rm.tailSec    !== undefined ? rm.tailSec    : dm.tailSec,    0.5, 20.0)
    }
  };

  if (Array.isArray(raw.tracks) && raw.tracks.length > 0) {
    for (const tr of raw.tracks.slice(0, MAX_TRACKS)) {
      addTrack(project, tr && typeof tr === "object" ? tr : {});
    }
  } else {
    for (let i = 0; i < 4; i++) addTrack(project, { stem: i });
  }

  if (Array.isArray(raw.clips)) {
    for (const c of raw.clips) {
      if (c && typeof c === "object") {
        addClip(project, { ...c, customDef: null, customBytes: null });
      }
    }
  }
  return { ok: true, project };
}
