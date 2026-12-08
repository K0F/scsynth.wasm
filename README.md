# scsynth.wasm — Core Text-Based Sound Synthesis in the Browser

> Creative Commons Attribution-ShareAlike 4.0 International (**CC BY-SA 4.0**)  
> Live single-deck archive: **https://kryštof.pešek.com/sc/**  
> Live 4-deck DJ overlay mixer: **https://kryštof.pešek.com/sc/dj/**

A minimal, zero-bloat, offline-first architecture for publishing **SuperCollider** sketches directly on the web without rendering audio files (no MP3, no FLAC, no WAV). Instead of streaming megabytes of pre-baked PCM waveforms, the server ships **pure text (`.scd`) and tiny compiled synthesis graphs (`.scsyndef`, 3–24 KB)**, while the browser computes real-time DSP inside an `AudioWorklet` running **`scsynth` in WebAssembly** — visualized on a strict **50.00 Hz (20.0 ms PAL)** phosphor **XYScope**.

---

## Why Core Text-Based Sound Synthesis

Recorded audio is a frozen shadow of a process. A SuperCollider sketch is a **compact, executable mathematical description of sound**:

| Representation | Size (415 infinite generative sketches, 2015–2026) | Editable / Live-Modulable | Determinism & Longevity |
| :--- | ---: | :--- | :--- |
| Pre-rendered FLAC / MP3 | 4 – 20 GB | No (static playback) | Fixed take |
| **Plain text `.scd` + `.scsyndef` + `scsynth.wasm`** | **2.81 MB** (avg **6.9 KB/sketch** + 2.7 MB shared engine) | **Yes** (live OSC `/n_set`, sandboxed online `sclang`, `#code=` URL sharing) | Real-time DSP computed directly on the listener's CPU |

By restricting sketches to **core SuperCollider UGens** (`SinOsc`, `LFSaw`, `VarSaw`, `LFPulse`, `Pulse`, `Formant`, `PinkNoise`, `WhiteNoise`, `BrownNoise`, `GrayNoise`, `Duty`, `Dseq`, `TWChoose`, `Select`/`SelectX`, `CombN`/`CombL`, `AllpassL`, `LPF`/`HPF`/`BPF`, `Compander`, `Normalizer`, `LeakDC`, `Decay2`, `RandSeed`, `Splay`), a single self-hosted `scsynth.wasm` binary can execute decades of archival live-coding sketches identically across platforms.

---

## Architecture

```
sketches/*.scd  (plain-text SuperCollider archive, CC BY-SA 4.0)
       │
       ▼  bin/compile-boxc.sh  (headless sclang on boxC RPi4, ~1.35 s for 5 defs)
synthdefs/*.scsyndef  (binary UGen graphs, 3.4 – 24 KB each)
       │
       ▼  HTTPS + COOP/COEP headers (SharedArrayBuffer zero-copy ring buffer)
browser: AudioWorklet (clockwork-scsynth.wasm) + live OSC (/d_recv, /s_new, /n_set)
       │
       ▼  ChannelSplitter(2) → AnalyserNode L/R
50.00 Hz (20.0 ms PAL) CRT Phosphor XYScope (beam-velocity intensity + decay)
```

- **No `sclang` in WASM required:** `sclang` runs natively where it belongs (locally or headless on a Raspberry Pi 4 server `boxC` in ~1.35 s), emitting standard `SCgf` `.scsyndef` binaries.
- **Self-hosted runtime (zero CDN):** `web/core/wasm/clockwork-scsynth.wasm` (2.7 MB) + `web/core/workers/clockwork_audio_worklet.js` + `web/ss/supersonic.js` from [SuperSonic](https://github.com/samaaron/supersonic).
- **Strict 50 Hz XYScope:** fixed 20.0 ms accumulator clock (European 50 Hz PAL / power-grid cadence) plotting stereo `(L, R)` Lissajous trajectories with velocity-modulated beam brightness (`1 / (1 + k * |dv/dt|)`) and configurable phosphor persistence.
- **Interactive archive & OSC bus:** every sketch's original `.scd` code is loaded into an editable text area (copy, download, reset); users can upload their own `.scsyndef` directly into `/d_recv` or type raw OSC commands (`/n_set 1000 tempo 2.0`).

---

## Full Verified Sketch Catalog (`415` sketches · 2015–2026)

`bin/build-catalog.py` batch-compiles all standalone core-UGen sketches from `~/src/sc/kof/` (2015–2026, authentic git creation dates), parses every emitted `SCgf` binary SynthDef to extract exact UGen class names, and cross-checks every single UGen against null-terminated symbols (including LLVM suffix-merged literals) inside `web/core/wasm/clockwork-scsynth.wasm`.

- **415 verified sketches** (5 hand-tuned flagship sketches + 410 batch-compiled archival sketches across **12 years: 2015–2026**) — **2.81 MB total** (`web/catalog.json`).
- **Searchable web UI:** instant filter by sketch name, proxy, filename, UGen tags (`CombN`, `Formant`, `Duty`, `GVerb`, …), year pills (`2015`–`2026`), and one-click randomizer (`náhodná`).
- **Live URL sharing (`sdílet URL`):**
  - `#s=<id>` (plus optional `&t=&a=&sp=`) deep-links directly to any sketch in the 415-sketch catalog (e.g. `https://kryštof.pešek.com/sc/#s=kof_punktum_23_03_10`).
  - `#code=<base64url>` embeds arbitrary UTF-8 `.scd` edits directly inside the URL hash — opening the link loads the code and compiles & plays it live via `boxC`'s `bwrap` sandbox on the first `▶ RUN` click.

### Flagship Sketches (Pinned at Top)

| SynthDef | Source `.scd` | `.scsyndef` | Core UGen Architecture |
| :--- | :--- | ---: | :--- |
| `kof_symbol` | [`1501119427_Jul27_Thu_kof17.scd`](sketches/1501119427_Jul27_Thu_kof17.scd) | 12 KB | `Duty` / `Dseq` micro-ratios → `PinkNoise` + `Pulse` → `CombN` → `AllpassL` → `Normalizer` / `Compander` |
| `kof_switch1` | [`1500985784_Jul25_Tue_kof17.scd`](sketches/1500985784_Jul25_Tue_kof17.scd) | 3.4 KB | 50 Hz `LFSaw` / `VarSaw` / `WhiteNoise` / harmonic `SinOsc` switched via `Select` → `CombN` / `CombL` |
| `kof_jedna` | [`1501325628_Jul29_Sat_kof17.scd`](sketches/1501325628_Jul29_Sat_kof17.scd) | 22 KB | `TWChoose` pitch matrix → `Formant` + `VarSaw` × `SinOsc` crossfaded via `SelectX` → `CombN` / `LPF` |
| `kof_primes` | [`1509803404_Nov04_Sat_kof17.scd`](sketches/1509803404_Nov04_Sat_kof17.scd) | 24 KB | 12-voice `(1..12).nthPrime` polymetric `Duty` + `Decay2` envelopes → phase-modulated `SinOsc` |
| `kof_reseter50` | [`1514848789_Jan02_Tue_kof18.scd`](sketches/1514848789_Jan02_Tue_kof18.scd) | 4.8 KB | 50 Hz `SinOsc` phase-modulated by `SelectX` noise/osc bank with `RandSeed` reset at `50 * tempo` Hz |

---

## Compiling `.scd` → `.scsyndef` (Catalog Batch or Single Flagship)

Headless `sclang` compilation uses an isolated `HOME` (bypassing interactive `startup.scd` / server boot), `DISPLAY=`, `QT_QPA_PLATFORM=offscreen`, and dedicated UDP ports:

```bash
# Batch-compile & UGen-verify the entire ~/src/sc/kof/ archive into web/catalog.json
SC_WORKERS=6 python3 ./bin/build-catalog.py

# Compile flagship set locally or directly on Raspberry Pi 4 (boxC, ~1.35 s)
./bin/compile-boxc.sh
./bin/compile-boxc.sh --remote boxC
```

---

## 4-Deck Live Overlay DJ Mixer (`/sc/dj/`)

- **Native SuperCollider DSP Mixer (`kof_dj_mixer.scsyndef`, 11.6 KB):** runs inside `scsynth.wasm` in `MIX_GROUP` after all four live deck synths (`SRC_GROUP` on private stereo buses `10`, `12`, `14`, `16`).
- **Per-Deck Strip (A, B, C, D):** click-free `Lag.kr` level fader, `MUTE`/`SOLO`, live zero-copy VU meter (via SuperSonic `getRawTree().outPeak`), Pioneer/Xone-style bipolar `RLPF`/`RHPF` DJ filter, `X / THRU / Y` crossfader assignment, BPM sync ratio (`÷4`..`×4`), dub delay send, and per-deck live `.scd` hot-swap via `boxC`'s `bwrap` compiler without stopping the other three decks.
- **Shared Master FX Chain & Glue Compressor:** BPM-synced dotted-eighth stereo Dub Echo (`CombL` + `LPF`/`HPF`) → `FreeVerb2` → Master Bipolar DJ Filter → normalized Tape Drive → `Compander` Glue Bus Compressor with automatic makeup → brickwall `Limiter`.
- **Performance Tools:** Master BPM + Tap Tempo (`T`), keyboard triggers (`1–4` play, `Q/W/E/R` mute, `Esc` panic stop), direct browser recording (`● REC` → `.webm`/Opus), and full 4-deck `#set=` URL sharing.

---

## Live Sandboxed Online Compilation (`boxC` + `bubblewrap`)

The web editor supports direct online compilation (`Ctrl+Enter` / **COMPILE & RELOAD**) via `POST /sc/api/compile`, backed by `server/sc-compile-server.py` and `server/sc-compile.service`:

- **Ephemeral empty-rootfs micro-container (`bwrap --unshare-all`):** every `sclang` run executes inside a fresh user/PID/network/mount namespace with an empty `tmpfs` `/`, read-only `/usr`, zero `/home`, zero `/etc`, zero network interfaces, `--cap-drop ALL`, `--new-session`, `--die-with-parent`, and `prlimit --fsize=1048576 --cpu=20`.
- **Daemon isolation:** `sc-compile.service` runs as a dedicated unprivileged `sc-compile` user with `PrivateNetwork=yes`, `ProtectHome=yes`, speaking to Nginx exclusively over a UNIX domain socket (`/run/sc-compile/compile.sock`).
- **Pre-filter + SHA-256 LRU cache + rate limiting:** OS/file/socket primitives (`unixCmd`, `File`, `Pipe`, `NetAddr`, `Server`, …) are rejected before `sclang` launches; repeated hashes return from RAM cache in milliseconds.
- **Hot-reload:** the compiled `SCgf` `.scsyndef` binary streams straight back to the browser and reloads live via `/d_recv` + `/n_free` + `/s_new` with zero page reload.

---

## Nginx Configuration (SharedArrayBuffer / AudioWorklet)

For lowest-latency zero-copy OSC transport (`SharedArrayBuffer`), serve `web/` over HTTPS with cross-origin isolation headers (without them, SuperSonic automatically falls back to `postMessage` mode):

```nginx
location = /sc/api/compile {
    client_max_body_size 16k;
    proxy_pass http://unix:/run/sc-compile/compile.sock:/compile;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_read_timeout 30s;
    add_header Cross-Origin-Resource-Policy "same-origin" always;
}

location /sc/ {
    add_header Cross-Origin-Opener-Policy "same-origin" always;
    add_header Cross-Origin-Embedder-Policy "require-corp" always;
    add_header Cross-Origin-Resource-Policy "same-origin" always;
    try_files $uri $uri/ =404;
}
```

Ensure `application/wasm wasm;` is present in `/etc/nginx/mime.types`.

---

## Licensing

- **Sketches, web interface, 50 Hz XYScope, scripts & docs:** [CC BY-SA 4.0](LICENSE) — Kryštof Pešek (kof).
- **Embedded `scsynth` WASM engine (`web/core/`, `web/ss/`):** redistributed unmodified from [SuperSonic](https://github.com/samaaron/supersonic) / SuperCollider under **GPL-3.0-or-later**.

`--τέχνη & kof`
