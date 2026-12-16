import test from "node:test";
import assert from "node:assert/strict";
import {
  STEM_BUSES,
  STEM_LABELS,
  MULT_VALUES,
  MAX_TRACKS,
  createStarterProject,
  addTrack,
  removeTrack,
  addClip,
  updateClip,
  duplicateClip,
  deleteClip,
  computeProjectEnd,
  isTrackAudible,
  computeClipEnvelope,
  computeClipAmp,
  planSchedulerTick,
  snapTime,
  serializeProject,
  deserializeProject
} from "../web/daw/daw-core.js";

test("starter project has 4 tracks, staggered clips, and dual-stage master defaults", () => {
  const p = createStarterProject();
  assert.equal(p.tracks.length, 4);
  assert.equal(p.clips.length, 4);
  assert.equal(STEM_BUSES.length, 4);
  assert.equal(STEM_LABELS.length, 4);
  assert.deepEqual(MULT_VALUES, [0.25, 0.5, 1.0, 2.0, 4.0]);
  assert.equal(p.master.compAmt, 0.68);
  assert.equal(p.master.revMix, 0.34);
  assert.equal(p.master.tailSec, 4.0);
  assert.ok(computeProjectEnd(p) >= 24.0);
});

test("computeClipEnvelope handles fade-in, sustain, fade-out, boundaries, and overlapping fades", () => {
  const clip = { start: 10, dur: 20, fadeIn: 4, fadeOut: 6 };
  assert.equal(computeClipEnvelope(clip, 9.99), 0);
  assert.equal(computeClipEnvelope(clip, 10.0), 0);
  assert.ok(Math.abs(computeClipEnvelope(clip, 12.0) - 0.5) < 1e-6);
  assert.equal(computeClipEnvelope(clip, 18.0), 1);
  assert.ok(Math.abs(computeClipEnvelope(clip, 27.0) - 0.5) < 1e-6);
  assert.equal(computeClipEnvelope(clip, 30.0), 0);

  // Overlapping fades: fadeIn + fadeOut (20) > dur (8) -> proportionally scaled to 4 + 4
  const overlap = { start: 0, dur: 8, fadeIn: 10, fadeOut: 10 };
  const mid = computeClipEnvelope(overlap, 4.0);
  assert.ok(Number.isFinite(mid) && mid > 0.99 && mid <= 1.0);
  const q1 = computeClipEnvelope(overlap, 2.0);
  const q3 = computeClipEnvelope(overlap, 6.0);
  assert.ok(Math.abs(q1 - 0.5) < 1e-6);
  assert.ok(Math.abs(q3 - 0.5) < 1e-6);
});

test("isTrackAudible respects mute and solo precedence", () => {
  const p = createStarterProject();
  assert.equal(isTrackAudible(p, 0), true);

  p.tracks[0].mute = true;
  assert.equal(isTrackAudible(p, 0), false);
  assert.equal(isTrackAudible(p, 1), true);

  p.tracks[1].solo = true;
  assert.equal(isTrackAudible(p, 1), true);
  assert.equal(isTrackAudible(p, 2), false);

  // Muted + soloed must remain silent
  p.tracks[1].mute = true;
  assert.equal(isTrackAudible(p, 1), false);
});

test("planSchedulerTick spawns, throttles amp updates, and frees ended/muted/deleted clips", () => {
  const p = createStarterProject();
  p.clips = [
    {
      id: "c1", track: 0, start: 2, dur: 8, fadeIn: 2, fadeOut: 2,
      gain: 1.0, tempoMult: 1.0, spread: 0.5, sketchId: "kof_symbol", label: "kof_symbol",
      code: null, customDef: null, customBytes: null
    }
  ];
  const active = new Map();
  const trimFn = () => 1.0;
  const defNameFn = (c) => c.customDef || c.sketchId;

  // Before clip start: nothing spawned
  let step = planSchedulerTick(p, 1.0, active, trimFn, defNameFn);
  assert.equal(step.spawn.length, 0);
  assert.equal(step.free.length, 0);

  // Inside fade-in (t=3.0): spawns clip at half-ramp amplitude
  step = planSchedulerTick(p, 3.0, active, trimFn, defNameFn);
  assert.equal(step.spawn.length, 1);
  assert.equal(step.spawn[0].clipId, "c1");
  assert.equal(step.spawn[0].bus, STEM_BUSES[0]);
  assert.ok(step.spawn[0].amp > 0.05);
  active.set("c1", { nid: 3001, lastAmp: step.spawn[0].amp, defName: "kof_symbol" });

  // Same time again: delta <= 0.002 -> no redundant update
  step = planSchedulerTick(p, 3.0, active, trimFn, defNameFn);
  assert.equal(step.update.length, 0);

  // Sustain (t=5.0): amplitude increased -> update emitted
  step = planSchedulerTick(p, 5.0, active, trimFn, defNameFn);
  assert.equal(step.update.length, 1);
  assert.ok(step.update[0].amp > active.get("c1").lastAmp);

  // Mute track while playing -> immediately scheduled for free
  p.tracks[0].mute = true;
  step = planSchedulerTick(p, 5.5, active, trimFn, defNameFn);
  assert.equal(step.free.length, 1);
  assert.equal(step.free[0].nid, 3001);

  // Unmute and jump past clip end -> free
  p.tracks[0].mute = false;
  step = planSchedulerTick(p, 10.5, active, trimFn, defNameFn);
  assert.equal(step.free.length, 1);
});

test("addTrack enforces MAX_TRACKS=12 and removeTrack keeps >=1 track while reindexing clips", () => {
  const p = createStarterProject();
  while (p.tracks.length < MAX_TRACKS) {
    assert.ok(addTrack(p) !== null);
  }
  assert.equal(p.tracks.length, 12);
  assert.equal(addTrack(p), null);

  // Track 1 removal removes clips on track 1 and shifts track >=2 down by 1
  const beforeTrack2 = p.clips.filter((c) => c.track === 2).map((c) => c.id);
  assert.equal(removeTrack(p, 1), true);
  assert.equal(p.tracks.length, 11);
  for (const id of beforeTrack2) {
    const c = p.clips.find((x) => x.id === id);
    assert.equal(c.track, 1);
  }

  // Cannot remove the last remaining track
  while (p.tracks.length > 1) removeTrack(p, p.tracks.length - 1);
  assert.equal(removeTrack(p, 0), false);
});

test("addClip, updateClip, duplicateClip, deleteClip, and snapTime behave cleanly", () => {
  const p = createStarterProject();
  const c = addClip(p, { track: 0, start: -5, dur: 0.05, fadeIn: -2, fadeOut: 99, gain: 5.0, sketchId: "kof_jedna" });
  assert.equal(c.start, 0);
  assert.equal(c.dur, 0.25);
  assert.equal(c.fadeIn, 0);
  assert.equal(c.gain, 1.5);

  const dup = duplicateClip(p, c.id);
  assert.ok(dup && dup.id !== c.id);
  assert.equal(dup.start, c.start + c.dur);

  updateClip(p, dup.id, { start: 5.0, dur: 12.0, code: "{ SinOsc.ar(200) * amp }" });
  assert.equal(dup.start, 5.0);
  assert.equal(dup.code, "{ SinOsc.ar(200) * amp }");

  assert.equal(deleteClip(p, dup.id), true);
  assert.equal(deleteClip(p, "nonexistent"), false);

  assert.equal(snapTime(3.37, 120, "off"), 3.37);
  assert.equal(snapTime(3.37, 120, "1s"), 3.0);
  assert.equal(snapTime(3.6, 120, "1s"), 4.0);
  // At 120 BPM, 1 bar (4 beats) = 2.0 s
  assert.equal(snapTime(3.2, 120, "bar"), 4.0);
});

test("serializeProject strips binary bytes and deserializeProject validates & clamps corrupt input", () => {
  const p = createStarterProject();
  p.clips[0].code = "{ PinkNoise.ar(amp) }";
  p.clips[0].customDef = "kof_custom_1";
  p.clips[0].customBytes = new Uint8Array([1, 2, 3, 4]);

  const json = serializeProject(p);
  assert.equal(json.includes("customBytes"), false);

  const parsed = deserializeProject(json);
  assert.equal(parsed.ok, true);
  assert.equal(parsed.project.clips[0].code, "{ PinkNoise.ar(amp) }");
  assert.equal(parsed.project.clips[0].customBytes, null);

  // Reject invalid JSON
  assert.equal(deserializeProject("{not valid json").ok, false);
  assert.equal(deserializeProject("null").ok, false);

  // Clamp out-of-range fields gracefully
  const hostile = JSON.stringify({
    name: "bad",
    bpm: 9999,
    tracks: [{ name: "T1", stem: 99, gain: 99 }],
    clips: [{ id: "x", track: 99, start: -10, dur: 0, fadeIn: -5, fadeOut: -3, gain: -2, sketchId: "kof_symbol" }],
    master: { compAmt: 5, revMix: -2, tailSec: 500 }
  });
  const res = deserializeProject(hostile);
  assert.equal(res.ok, true);
  assert.ok(res.project.bpm <= 260);
  assert.equal(res.project.tracks[0].stem, 3);
  assert.equal(res.project.clips[0].track, 0);
  assert.equal(res.project.clips[0].start, 0);
  assert.equal(res.project.clips[0].dur, 0.25);
  assert.equal(res.project.clips[0].fadeIn, 0);
  assert.equal(res.project.clips[0].gain, 0);
  assert.ok(res.project.master.compAmt <= 1.0);
  assert.ok(res.project.master.revMix >= 0.0);
  assert.ok(res.project.master.tailSec <= 20.0);
});

test("computeClipAmp scales down smoothly with polyphony and clamps safely", () => {
  const clip = { start: 0, dur: 10, fadeIn: 0, fadeOut: 0, gain: 1.0 };
  const track = { gain: 1.0 };
  const a1 = computeClipAmp(clip, track, 1.0, 1, 5.0);
  const a8 = computeClipAmp(clip, track, 1.0, 8, 5.0);
  assert.ok(a1 > a8 && a8 > 0);
  assert.ok(computeClipAmp(clip, track, 4.0, 1, 5.0) <= 0.75);
});

test("review fixes: exact t===start with fadeIn=0, duplicate clip IDs, empty code, and live bus/tempo/spread updates", () => {
  // Exact boundary t === clip.start when fadeIn === 0 must be 1.0 (not 0)
  assert.equal(computeClipEnvelope({ start: 0, dur: 10, fadeIn: 0, fadeOut: 2 }, 0), 1.0);
  assert.equal(computeClipEnvelope({ start: 5, dur: 10, fadeIn: 0, fadeOut: 2 }, 5), 1.0);

  // Duplicate clip IDs in JSON must be deduplicated, and whitespace code normalized to null
  const dupJson = JSON.stringify({
    tracks: [{ name: "T1", stem: 0 }],
    clips: [
      { id: "dup", track: 0, start: 0, dur: 5, sketchId: "kof_symbol", code: "   " },
      { id: "dup", track: 0, start: 6, dur: 5, sketchId: "kof_primes", label: "x".repeat(120) }
    ]
  });
  const res = deserializeProject(dupJson);
  assert.equal(res.ok, true);
  assert.equal(res.project.clips.length, 2);
  assert.notEqual(res.project.clips[0].id, res.project.clips[1].id);
  assert.equal(res.project.clips[0].code, null);
  assert.ok(res.project.clips[1].label.length <= 48);

  // Live bus/tempoHz/spread changes while playing must emit scheduler updates
  const p = res.project;
  const c = p.clips[0];
  const active = new Map();
  let step = planSchedulerTick(p, 2.0, active, () => 1.0, (x) => x.sketchId);
  assert.equal(step.spawn.length, 1);
  active.set(c.id, {
    nid: 3001,
    lastAmp: step.spawn[0].amp,
    defName: step.spawn[0].defName,
    bus: step.spawn[0].bus,
    tempoHz: step.spawn[0].tempoHz,
    spread: step.spawn[0].spread
  });

  // Change stem bus, tempoMult, and spread mid-playback
  p.tracks[0].stem = 3;
  c.tempoMult = 2.0;
  c.spread = 0.95;
  step = planSchedulerTick(p, 2.0, active, () => 1.0, (x) => x.sketchId);
  assert.equal(step.update.length, 1);
  assert.equal(step.update[0].bus, STEM_BUSES[3]);
  assert.ok(step.update[0].tempoHz > active.get(c.id).tempoHz);
  assert.equal(step.update[0].spread, 0.95);
});
