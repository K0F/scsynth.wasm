# Browser Multitrack Timeline DAW (`web/daw/`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a zero-bloat browser multitrack timeline DAW at `web/daw/index.html` where clips are live SuperCollider generators with per-clip editable `.scd` code, visual `fade-in`/`fade-out` handles, a dual-stage shared Master FX chain (Glue Compander → Shared FreeVerb2 + Limiter), and one-click `.opus` render/download.

**Architecture:** Pure deterministic timeline state, envelope math, scheduler planning, snapping, and JSON persistence live in a DOM-free ES module (`web/daw/daw-core.js`) verified with Node's built-in `node --test`. The UI, `SuperSonic` (`scsynth.wasm`) dual-stage `kof_dj_mixer` engine, live `POST ../api/compile` hot-swapper, `xyscope.wasm`, and `MediaRecorder` + `webm2opus.js` `.opus` renderer live in `web/daw/index.html`, with navigation links added to `web/dj/index.html` and `web/index.html`.

**Tech Stack:** Vanilla ES Modules (zero frameworks, zero CDN), SuperSonic `scsynth.wasm` AudioWorklet, `kof_dj_mixer.scsyndef`, `xyscope.wasm`, `webm2opus.js`, `POST ../api/compile` (boxC bwrap `sclang`), Node.js `node --test` (unit tests).

**Spec:** `docs/superpowers/specs/2026-12-16-browser-daw-design.md`

## Global Constraints

- Zero external CDN dependencies and zero JS frameworks; pure vanilla HTML/CSS/ESM matching `web/dj/index.html` (`Semplice Regular` 8px/12px pixel typography, `--bg: #f6f6f3`, `--amber: #ffcc00`, `COEP: require-corp` safe).
- Zero backend changes: reuse existing `../api/compile`, `../catalog.json`, `../synthdefs/`, `../sketches/`, `../ss/supersonic.js`, `../core/`, `../js/xyscope.js`, `../js/webm2opus.js`, `../js/android-audio-keepalive.js`.
- Dual-stage `kof_dj_mixer` audio graph: `SRC_GROUP(100)` → 4 stereo stem buses (`10/12/14/16`) → `MIX_GROUP(200)`: `MIXER_NODE(2000)` (`out=20`, Glue Compander) → `MASTER_FX_NODE(2001)` (`out=0`, `bus0=20`, Shared `FreeVerb2` + Limiter).
- Browser real-time bounce downloads `.opus` (native `audio/ogg;codecs=opus` or lossless `webmToOggOpus()` remux) from `t = 0` through `projectEnd + master.tailSec`.
- Do not break or restructure `web/dj/index.html` or `web/index.html` beyond adding a single `<nav>` link to `daw/`.

## Review Focus

- **Overlapping fades (`fadeIn + fadeOut > dur`):** When a user drags fade handles past the midpoint or shrinks a clip, `computeClipEnvelope()` must scale both fades proportionally (never produce `NaN`, negative amp, or sudden jump).
- **Mute / Solo interaction:** When one or more tracks have `solo: true`, only soloed non-muted tracks play (and muted tracks never play even if soloed); toggling solo/mute mid-playback immediately frees silenced nodes on the next scheduler tick.
- **Scrubbing / seeking & deleted clips while playing:** Jumping the playhead or deleting an active clip must emit `/n_set amp 0` + `/n_free` for all invalidated nodes without leaking orphaned synths in `scsynth.wasm`.
- **Corrupt / partial `.json` project load:** `deserializeProject()` must reject invalid JSON cleanly and clamp out-of-range fields (`bpm`, `start < 0`, `dur < 0.25`, `track` out of bounds, `stem` out of `0..3`, `fadeIn/fadeOut < 0`, `gain` out of `0..1.5`).
- **Offline / failed `../api/compile` during clip edit or render:** Network/syntax errors must surface clearly in the editor status bar and abort render cleanly without leaving `MediaRecorder` stuck recording or `masterGain` muted at `0`.

---

### Task 1: Pure Timeline State, Envelope Math, Scheduler & Persistence (`web/daw/daw-core.js`)

**Files:**
- Create: `web/daw/daw-core.js`
- Test: `tests/daw-core.test.mjs`

**Interfaces:**
- Produces (named ESM exports from `web/daw/daw-core.js`):
  - `STEM_BUSES = [10, 12, 14, 16]`, `STEM_LABELS = ["A:LEAD", "B:BODY", "C:BED", "D:GHOST"]`, `MULT_VALUES = [0.25, 0.5, 1.0, 2.0, 4.0]`, `MAX_TRACKS = 12`
  - `createStarterProject(): Project`
  - `addTrack(project, opts?): Track | null` (returns `null` if `tracks.length >= MAX_TRACKS`)
  - `removeTrack(project, trackIndex): boolean` (keeps at least 1 track, removes clips on that track, reindexes clips on higher tracks)
  - `addClip(project, opts): Clip` (clamps `start >= 0`, `dur >= 0.25`, `fadeIn/fadeOut`, `gain` `0..1.5`, assigns unique `id`)
  - `updateClip(project, clipId, patch): Clip | null`
  - `duplicateClip(project, clipId): Clip | null` (places copy at `clip.start + clip.dur`, copies `code`/`customDef`/`customBytes`)
  - `deleteClip(project, clipId): boolean`
  - `computeProjectEnd(project): number` (max `clip.start + clip.dur`, `0` if empty)
  - `isTrackAudible(project, trackIndex): boolean`
  - `computeClipEnvelope(clip, t): number` (`0..1`, raised-cosine, proportional scaling when `fadeIn + fadeOut > dur`)
  - `computeClipAmp(clip, track, trim, activeCount, t): number` (`0.36 * trim * polyNorm * clip.gain * track.gain * env`, clamped `0..0.75`)
  - `planSchedulerTick(project, t, activeMap, trimFn, defNameFn): { spawn: Array, update: Array, free: Array }`
  - `snapTime(t, bpm, mode): number` (`mode`: `"off" | "1s" | "bar"`)
  - `serializeProject(project): string` (strips binary `customBytes`, keeps `code` string)
  - `deserializeProject(jsonStr): { ok: boolean, project?: Project, error?: string }`

- [ ] **Step 1: Write failing unit tests in `tests/daw-core.test.mjs`**

Cover:
1. `createStarterProject` produces 4 tracks, 4 staggered clips, valid `master` defaults (`compAmt: 0.68`, `revMix: 0.34`, `tailSec: 4.0`), `computeProjectEnd > 24`.
2. `computeClipEnvelope`: `0` outside `[start, start+dur]`, `0.5` at half of `fadeIn`/`fadeOut`, `1.0` in sustain, proportional scaling when `fadeIn=10, fadeOut=10, dur=8` (peak `<= 1`, no `NaN`, symmetric at midpoint).
3. `isTrackAudible`: mute silences track; solo isolates soloed tracks; muted + soloed remains silent.
4. `planSchedulerTick`: spawns entering clips at `amp` for `t`, emits `update` only when `|amp - lastAmp| > 0.002`, emits `free` when clip ends, is deleted, or its track is muted/un-soloed.
5. `addTrack` enforces `MAX_TRACKS = 12`; `removeTrack` prevents removing the last track and shifts clip `track` indices cleanly.
6. `snapTime` for `"off"`, `"1s"`, and `"bar"` (`bar = 240 / bpm`).
7. `serializeProject` / `deserializeProject`: strips `customBytes`, preserves `code` text, rejects malformed JSON (`ok: false`), clamps negative `start`, tiny `dur < 0.25`, out-of-range `bpm`/`gain`/`track`/`stem`.

- [ ] **Step 2: Run test to verify it fails**

Run: `node --test tests/daw-core.test.mjs`
Expected: FAIL (`ERR_MODULE_NOT_FOUND` for `../web/daw/daw-core.js`).

- [ ] **Step 3: Implement `web/daw/daw-core.js`**

Implement all exported functions cleanly with zero external imports and strict clamping matching the Interfaces and Review Focus above.

- [ ] **Step 4: Run tests to verify all pass**

Run: `node --test tests/daw-core.test.mjs`
Expected: PASS (all test cases pass, 0 failures).

- [ ] **Step 5: Commit Task 1**

```bash
git add docs/superpowers/specs/2026-12-16-browser-daw-design.md docs/superpowers/plans/2026-12-16-browser-daw.md web/daw/daw-core.js tests/daw-core.test.mjs
git commit -m "feat(daw): add pure timeline core, fade envelopes, scheduler planner, and unit tests"
```

---

### Task 2: Multitrack Timeline UI, Dual-Stage `scsynth.wasm` Audio Engine, Live `.scd` Compiler & `.opus` Renderer (`web/daw/index.html`)

**Files:**
- Create: `web/daw/index.html`

**Interfaces:**
- Consumes:
  - All exports from `./daw-core.js`
  - `SuperSonic` from `../ss/supersonic.js`
  - `createPixelXYScope` from `../js/xyscope.js`
  - `webmToOggOpus` from `../js/webm2opus.js`
  - `../js/android-audio-keepalive.js`
  - `../catalog.json`, `../sketches/<file>`, `../synthdefs/<id>.scsyndef`, `POST ../api/compile`
- Produces:
  - Self-contained `/sc/daw/` web page implementing:
    1. **Dual-stage `kof_dj_mixer` boot (`ensureBoot()`):** `realTimeMemorySize: 65536`, `SRC_GROUP(100)` + `MIX_GROUP(200)`, `MIXER_NODE(2000)` (`out=20`, buses `10/12/14/16`, Glue Compander + Dub + Master Filter + Tape Drive) → `MASTER_FX_NODE(2001)` (`out=0`, `bus0=20`, Shared `FreeVerb2` + final Limiter), audio tap to `xyscope.wasm` (`128×128`) and `MediaStreamAudioDestinationNode`.
    2. **Interactive Multitrack Timeline:**
       - Top transport bar (`▶ PLAY / ❚❚ PAUSE [Space]`, `■ STOP [Esc]`, `⟳ LOOP`, timecode, `BPM`, `ZOOM -/+`, `SNAP`, `+ TRACK`, `● RENDER .OPUS`, `SAVE .JSON`, `LOAD .JSON`, `CLEAR`).
       - Left catalog rail (search, author pills, click `+` or double-click sketch to insert clip on active track).
       - Ruler with click/drag playhead scrubbing; track headers (`name`, stem `A/B/C/D`, `M`, `S`, gain, `×` remove).
       - Clip blocks with pointer drag (move time + track), left/right edge resize, top-left/top-right `fadeIn`/`fadeOut` drag handles with SVG/canvas ramp overlay, custom code badge (`⚡`), and double-click on empty lane to drop a clip.
    3. **Clip Inspector & Live `.scd` Editor:**
       - Sliders/inputs for `start`, `dur`, `fadeIn`, `fadeOut`, `gain`, `tempoMult`, `spread`, `Duplicate [Ctrl+D]`, `Delete [Del]`.
       - `<textarea>` loading `clip.code ?? fetch(../sketches/<file>)`, `⚡ COMPILE CLIP (Ctrl+Enter)` via `POST ../api/compile` storing `customDef` + `customBytes`, sending `/d_recv`, and hot-swapping live if the clip is currently active; `Reset to catalog` button; clear compile error banner.
    4. **Master FX Panel & Scope:**
       - `128×128` `xyscope.wasm` + L/R dB meter, live sliders wired to `MIXER_NODE` (`compAmt`, `compThresh`, `dubFb`, `dubSend`, `mFlt`, `mDrive`) and `MASTER_FX_NODE` (`revMix`, `revRoom`, `masterGain`), plus `Tail (s)`.
    5. **Real-Time `.opus` Bounce (`startRenderOpus()`):**
       - Preloads every catalog `.scsyndef` used in the project and compiles any clips with `clip.code && !clip.customBytes` before starting `MediaRecorder` (aborting cleanly with status message if compilation fails).
       - Runs from `t = 0` to `projectEnd + master.tailSec`, updates progress bar, smoothly ramps `MASTER_FX_NODE` `masterGain` to `0` over the last `min(1.2, tailSec * 0.5)` seconds, stops `MediaRecorder`, restores `masterGain`, remuxes via `webmToOggOpus()` when needed, and downloads `<name>-<timestamp>.opus`.
       - `CANCEL` button cleanly stops recorder, frees all nodes, and restores `masterGain`.
    6. **Persistence:** `localStorage` autosave (`kof_sc_daw_v1`), `SAVE .JSON` download, `LOAD .JSON` file picker with validation error display.

- [ ] **Step 1: Write `web/daw/index.html`**

Build the complete page in the exact visual style of `web/dj/index.html` (`Semplice Regular` 8px/12px, light paper surface, dark CRT scope, amber accents) wiring every control to `./daw-core.js` and `SuperSonic`.

- [ ] **Step 2: Syntax-check the inline `<script type="module">` JS via Node**

Run: Extract `<script type="module">` from `web/daw/index.html` and run `node --check` (using `esm` syntax check) to verify zero syntax errors and valid imports against `./daw-core.js`.
Expected: Exit code 0, zero syntax errors.

- [ ] **Step 3: Serve `web/` locally with COEP/COOP headers and verify HTTP 200 for `/daw/`, `/daw/daw-core.js`, `/catalog.json`, `/ss/supersonic.js`, `/js/webm2opus.js`**

Run a quick ephemeral local HTTP check (`curl -sfI`) confirming all relative asset paths referenced by `web/daw/index.html` exist on disk and return 200.
Expected: Every referenced local asset resolves with HTTP 200 (0 broken paths).

- [ ] **Step 4: Commit Task 2**

```bash
git add web/daw/index.html
git commit -m "feat(daw): implement browser multitrack timeline DAW with live .scd editing and .opus render"
```

---

### Task 3: Cross-Link Navigation (`web/dj/index.html`, `web/index.html`), Sync & Verification

**Files:**
- Modify: `web/dj/index.html:556-560`
- Modify: `web/index.html:504-509`

**Interfaces:**
- Consumes: `web/daw/index.html` (`/sc/daw/`)
- Produces: Navigation links between `/sc/`, `/sc/dj/`, and `/sc/daw/`.

- [ ] **Step 1: Add `timeline DAW (/sc/daw/)` link to `<nav>` in `web/dj/index.html` and `web/index.html`**

Keep changes minimal (one `<a>` line in each file's nav bar).

- [ ] **Step 2: Run full verification suite**

Run:
1. `node --test tests/daw-core.test.mjs` — Expected: all tests PASS.
2. Verify all relative `href`/`src`/`import` URLs in `web/daw/index.html`, `web/dj/index.html`, and `web/index.html` point to existing files.
3. `git status` and `git diff --stat` to confirm zero unintended changes.

- [ ] **Step 3: Commit & push to `origin` and `boxc` (and deploy to live webroot on `boxC` if configured)**

```bash
git add web/dj/index.html web/index.html
git commit -m "feat(nav): link /sc/daw/ multitrack timeline DAW from /sc/ and /sc/dj/"
git push origin main && git push boxc main
```
