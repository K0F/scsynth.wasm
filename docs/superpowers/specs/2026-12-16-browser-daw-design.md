# Browser Multitrack Timeline DAW (`web/daw/index.html`) — Design Spec

**Date:** 2026-12-16  
**Repo:** `/home/kof/src/scsynth.wasm`  
**Target URL:** `/sc/daw/` (`web/daw/index.html`, linked from `web/dj/index.html` and `web/index.html`)  
**Author:** Techné (τέχνη) & Kof

---

## 1. Intent & Why

Extend the existing 4-deck live overlay mixer (`web/dj/index.html`) with a simple, zero-bloat multitrack timeline DAW in the browser. Instead of audio samples, clips on the timeline are live SuperCollider generator blocks (`.scsyndef` sketches from `catalog.json` or custom `.scd` code) whose source code remains directly editable per clip. Each clip has drag-adjustable timing, length, `fade-in`, and `fade-out`, all tracks feed a shared Master FX chain (glue compression + shared reverb), and a single `RENDER .OPUS` action bounces and downloads the finished mix.

## 2. Goals, Non-Goals & Constraints

### Goals
- **Sample-like workflow for synth generators:** Multi-track horizontal timeline (default 4 tracks, expandable up to 12 via `+ TRACK`) where clips can be dragged in time/across tracks, trimmed/resized, duplicated, deleted, and shaped with visual `fade-in` / `fade-out` handles.
- **Per-clip editable `.scd` source:** Selecting any clip opens its SuperCollider `.scd` source in a live code editor. `Ctrl+Enter` / `COMPILE CLIP` compiles it via the existing `POST ../api/compile` bubblewrap sandbox on `boxC` and loads the resulting `.scsyndef` bytes directly into `scsynth.wasm` (hot-swapping live if currently playing).
- **Shared Master FX chain:** Dual-stage `kof_dj_mixer.scsyndef` inside `scsynth.wasm`:
  - Stage 1 (`MIXER_NODE`, buses `10/12/14/16` → bus `20`): per-stem filtering, stereo dub delay, master filter, tape drive, and **Compander glue compression**.
  - Stage 2 (`MASTER_FX_NODE`, bus `20` → bus `0`): **Shared Master Reverb (`FreeVerb2`)** + final glue & brickwall `Limiter`.
- **One-click `.opus` render & download:** Real-time bounce from `t = 0` to `projectEnd + reverbTail` via `MediaRecorder` + existing `web/js/webm2opus.js` lossless Ogg/Opus remuxer, automatically triggering file download.
- **Lightweight project persistence:** Save/Load `.json` project file (including custom `.scd` source per clip) + `auto-save` in `localStorage` + one-click starter demo arrangement so the page plays immediately on first visit.
- **Zero bloat / visual parity:** Pure vanilla HTML/CSS/ES module JS matching `web/dj/index.html` pixel-monospace aesthetic, zero external CDN dependencies, zero backend changes.

### Non-Goals / Anti-Goals
- No server-side `/api/render` or MP3 backend daemon (deferred by choice of Approach 1).
- No piano-roll MIDI editor, audio sample waveform importer, or heavy DAW chrome (automation lanes per parameter, plugin racks, multi-window docking).
- Do not break or bloat `web/dj/index.html` (only add a small `<nav>` link to `../daw/`).

### Constraints
- Runs under `COEP: require-corp` (same headers as `/sc/dj/`).
- Uses only existing repo assets: `../ss/supersonic.js`, `../core/`, `../catalog.json`, `../synthdefs/`, `../sketches/`, `../js/xyscope.js`, `../js/webm2opus.js`, `../js/android-audio-keepalive.js`, and `../api/compile`.

---

## 3. Approaches Considered

1. **Standalone `web/daw/index.html` + Browser Real-Time `.opus` Bounce *(Selected)***
   - Clean dedicated page sharing `scsynth.wasm`, `kof_dj_mixer`, `catalog.json`, `../api/compile`, and `webm2opus.js`. Zero backend changes, works offline for catalog sketches, keeps `/sc/dj/` clean. Trade-off: render runs at `1×` real time and exports `.opus`.
2. **Standalone `web/daw/index.html` + Server-Side Offline `POST ../api/render` (`.opus`/`.mp3`)**
   - Faster offline export and native MP3 via `boxC`, but requires extending `sc-compile-server.py`, Nginx routing, and abuse/CPU sandboxing for long offline renders.
3. **Timeline Tab Inside `web/dj/index.html`**
   - Single URL, but `web/dj/index.html` is already 2,245 lines; mixing 4-deck live crossfader/Auto-DJ controls with a timeline editor makes both workflows cramped.

---

## 4. Architecture & Design

### 4.1 Audio Graph (`scsynth.wasm`)
- `SRC_GROUP (100)` — holds all currently sounding clip synth nodes (`nodeId >= 3000`). Any number of clips across up to 12 tracks can overlap simultaneously, routed to 4 stereo stem buses:
  - Bus `10` (`A:LEAD`), Bus `12` (`B:BODY`), Bus `14` (`C:BED`), Bus `16` (`D:GHOST`).
- `MIX_GROUP (200)` (`addAfter SRC_GROUP`):
  - `MIXER_NODE (2000)` (`kof_dj_mixer`, `addToHead`, `out = 20`, `bus0..3 = 10,12,14,16`): dub echo, global filter, tape drive, **Compander glue** (`compAmt`, `compThresh`).
  - `MASTER_FX_NODE (2001)` (`kof_dj_mixer`, `addToTail`, `out = 0`, `bus0 = 20`, `gain0 = 1.0`, `gain1..3 = 0`): **Shared FreeVerb2 (`revMix`, `revRoom`)** + final glue & `Limiter`.
- Master audio tap splits to `xyscope.wasm` (`128×128` 50 Hz scope + L/R dB meter) and `MediaStreamAudioDestinationNode` for `.opus` bounce.

### 4.2 Data Model (Project & Clips)
```js
project = {
  version: 1,
  name: "untitled",
  bpm: 110,
  tailSec: 4.0,
  autoRms: true,
  tracks: [
    { id: 0, name: "T1 LEAD", stem: 0, mute: false, solo: false, gain: 1.0 },
    { id: 1, name: "T2 BODY", stem: 1, mute: false, solo: false, gain: 0.9 },
    { id: 2, name: "T3 BED",  stem: 2, mute: false, solo: false, gain: 0.85 },
    { id: 3, name: "T4 GHOST",stem: 3, mute: false, solo: false, gain: 0.8 }
  ],
  clips: [
    {
      id: "c1",
      track: 0,
      start: 0.0,       // seconds
      dur: 16.0,        // seconds
      fadeIn: 3.0,      // seconds (0 .. dur)
      fadeOut: 4.0,     // seconds (0 .. dur)
      gain: 0.85,       // 0 .. 1.5
      tempoMult: 1.0,   // 0.25 | 0.5 | 1 | 2 | 4
      spread: 0.6,      // 0 .. 1
      sketchId: "kof_symbol",
      label: "kof_symbol",
      code: null,       // null = untouched catalog sketch; string = edited .scd
      customDef: null,  // compiled SynthDef name when custom
      customBytes: null // Uint8Array (not serialized to JSON; recompiled on load if code != null)
    }
  ],
  master: {
    compAmt: 0.68, compThresh: 0.26,
    revMix: 0.34, revRoom: 0.84,
    dubFb: 0.48, dubSend: 0.22,
    mFlt: 0.0, mDrive: 1.15, masterGain: 0.96
  }
}
```

### 4.3 Playback & Envelope Scheduler
- Tick loop every ~25 ms (`setInterval(25)` + `performance.now()` drift-free clock) when playing or rendering:
  - Computes `t = playhead` in seconds.
  - For every clip where `start <= t < start + dur` and its track is audible (respecting Mute/Solo):
    - If not yet spawned: ensures SynthDef is loaded (`/d_recv` for custom bytes or `sc.loadSynthDef(sketchId)`), spawns `/s_new` at `amp = 0.0` in `SRC_GROUP` on `DECK_BUSES[track.stem]`, tracks `activeNodes.set(clip.id, { nid, lastAmp })`.
    - Computes raised-cosine fade envelope:
      - `envIn  = fadeIn  > 0 && dt < fadeIn ? 0.5 - 0.5 * cos(pi * dt / fadeIn) : 1`
      - `envOut = fadeOut > 0 && rem < fadeOut ? 0.5 - 0.5 * cos(pi * rem / fadeOut) : 1`
      - `amp = 0.36 * trim * polyNorm * clip.gain * track.gain * envIn * envOut`
    - Sends `/n_set nid "amp" amp` whenever `|amp - lastAmp| > 0.002`.
  - For any `activeNodes` clip no longer in window (or muted/deleted): sends `/n_set nid "amp" 0` and `/n_free nid`, removes from map.
  - Seeking (clicking ruler) immediately frees all active nodes and resumes cleanly from the new `playhead`.
- **Recompile hot-swap:** Editing a clip's `.scd` and pressing `Ctrl+Enter` compiles via `POST ../api/compile`, stores `customDef` + `customBytes`, sends `/d_recv` to `scsynth.wasm`, and if the clip is currently sounding, immediately frees its old node and respawns it at the current envelope amplitude.

### 4.4 UI Layout & Interactions
1. **Top Transport Bar:** `▶ PLAY / ❚❚ PAUSE [Space]`, `■ STOP`, `⟳ LOOP`, timecode `00:00.0 / 00:00.0`, `BPM`, `ZOOM -/+`, `SNAP (off/1s/bar)`, `+ TRACK`, `● RENDER .OPUS` (with live progress + `CANCEL`), `SAVE .JSON`, `LOAD .JSON`, `CLEAR`, nav links (`← /sc/`, `← /sc/dj/`).
2. **Main Split Workspace:**
   - **Left Collapsible Catalog Rail (~240 px):** Search + author pills (`all/kof/alex/joach`) + list of 540+ sketches; clicking `+` or double-clicking a sketch drops a new clip (default 16 s, 3 s fade-in / 4 s fade-out) onto the selected track at the playhead (or end of track).
   - **Right Multitrack Timeline:**
     - Sticky time ruler at top (click/drag to scrub playhead, bar/second ticks).
     - Track headers on left (`T1 LEAD`, stem selector `A/B/C/D`, `M` mute, `S` solo, track gain slider, delete track).
     - Timeline lanes with clip blocks rendered in high-contrast pixel style:
       - Clip body drag → move horizontally in time and vertically across tracks.
       - Left/right edge handles → resize start/duration.
       - Top-left / top-right fade triangles → drag `fadeIn` / `fadeOut` directly on the clip with shaded envelope ramps rendered inside the block.
       - Visual badge `★` / `⚡` when clip has custom edited `.scd` code.
3. **Bottom Inspector & Master Console (2 columns):**
   - **Left — Selected Clip Inspector & Live `.scd` Editor:** numeric/slider controls for `start`, `dur`, `fadeIn`, `fadeOut`, `gain`, `tempoMult`, `spread`, `Duplicate [Ctrl+D]`, `Delete [Del]`, plus `<textarea>` with `.scd` source, `⚡ COMPILE CLIP (Ctrl+Enter)`, `Reset to catalog`, and compile status line.
   - **Right — Shared Master FX & Scope:** compact `128×128` `xyscope.wasm` + L/R meter + sliders for **Glue Compander** (`Comp Amt`, `Threshold`), **Shared Master Reverb** (`Rev Mix`, `Rev Room`), `Dub Send/Fb`, `Master Filter`, `Tape Drive`, `Master Gain`, and `Tail (s)`.

### 4.5 Render `.opus` Flow
1. Preload all catalog `.scsyndef`s and compile any uncompiled custom-code clips before starting recording (so bounce never stalls mid-stream).
2. Set `playhead = 0`, mute-safe stop any active nodes, start `MediaRecorder` (`audio/ogg;codecs=opus` native or `audio/webm;codecs=opus` @ 192 kbps).
3. Play timeline through `projectEnd + master.tailSec`; at `projectEnd`, all clips have faded out and only the shared master reverb/dub tail decays cleanly; in the final `1.2 s` of tail, ramp `MASTER_FX_NODE` `masterGain` smoothly to `0`, then stop `MediaRecorder` and restore `masterGain`.
4. Remux via `webmToOggOpus()` if needed and trigger download of `<project-name>-<timestamp>.opus`.

### 4.6 Builder Decisions (Defaults Proposed)
- **Starter template:** Load a 4-track, ~32 s demo arrangement on first visit (using 4 fast featured sketches with staggered fade-ins/fade-outs) so Kof can hit `Space` immediately and hear it work.
- **Navigation links:** Add a subtle `daw (/sc/daw/)` link to `web/dj/index.html` and `web/index.html` headers.
- **Clip JSON serialization:** Save raw `.scd` text in `clip.code` (not huge base64 `.scsyndef` binaries); on project load, any custom `.scd` clips automatically recompile on demand via `../api/compile`.
- **Keyboard shortcuts:** `Space` Play/Pause, `Esc` Stop, `Delete`/`Backspace` remove selected clip (outside inputs/editor), `Ctrl+D` duplicate clip, `Ctrl+Enter` compile `.scd` in editor.
