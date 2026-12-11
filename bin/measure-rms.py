#!/usr/bin/env python3
"""
measure-rms.py — Offline NRT loudness measurement for all compiled .scsyndef sketches
in scsynth.wasm (kof / alex / joach).

Uses SuperCollider `scsynth -N` into /dev/shm (zero SSD wear) across parallel workers,
computes:
  - rms_db:        full-window RMS (dBFS, stereo energy)
  - active_rms_db: gated active RMS over 100ms frames (> -55 dBFS and > max_frame - 24 dB)
  - lufs:          ITU-R BS.1770-4 K-weighted integrated loudness (approx. gated LUFS)
  - peak_db:       sample peak (dBFS)
  - crest_db:      peak_db - active_rms_db
  - trim_db:       safe normalization gain to reach TARGET_DB (-18 dB) with Peak Ceiling Guard (-1.5 dBFS)
  - trim:          linear gain multiplier 10**(trim_db/20)
  - status:        "ok" | "silent" | "hot" | "nan"

Writes metrics directly into web/catalog.json (preserving all existing fields).
"""

import concurrent.futures
import json
import math
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
CATALOG_PATH = ROOT / "web" / "catalog.json"
SYNTHDEF_DIR = ROOT / "web" / "synthdefs"
SHM_DIR = Path("/dev/shm/scsynth_rms_measure")

SR = 48000
RENDER_SEC = 10.0
WARMUP_SEC = 1.0
TARGET_DB = -18.0
CEILING_DB = -1.5
MAX_BOOST_DB = 18.0
MAX_CUT_DB = -24.0
DEFAULT_TEST_AMP = 0.38  # same nominal amp used by /sc/dj/ decks


# ---- Minimal binary OSC packet & NRT score encoder ----
def osc_str(s: str) -> bytes:
    b = s.encode("utf-8") + b"\x00"
    pad = (4 - (len(b) % 4)) % 4
    return b + (b"\x00" * pad)


def osc_blob(data: bytes) -> bytes:
    pad = (4 - (len(data) % 4)) % 4
    return struct.pack(">I", len(data)) + data + (b"\x00" * pad)


def osc_msg(addr: str, *args) -> bytes:
    tags = [","]
    payload = []
    for a in args:
        if isinstance(a, int):
            tags.append("i")
            payload.append(struct.pack(">i", a))
        elif isinstance(a, float):
            tags.append("f")
            payload.append(struct.pack(">f", a))
        elif isinstance(a, str):
            tags.append("s")
            payload.append(osc_str(a))
        elif isinstance(a, (bytes, bytearray)):
            tags.append("b")
            payload.append(osc_blob(bytes(a)))
        else:
            raise TypeError(f"Unsupported OSC arg type: {type(a)}")
    return osc_str(addr) + osc_str("".join(tags)) + b"".join(payload)


def osc_bundle(timetag_sec: float, *msgs: bytes) -> bytes:
    sec = int(timetag_sec)
    frac = int((timetag_sec - sec) * (1 << 32))
    out = [b"#bundle\x00", struct.pack(">II", sec, frac)]
    for m in msgs:
        out.append(struct.pack(">I", len(m)))
        out.append(m)
    return b"".join(out)


def write_nrt_score(score_path: Path, synthdef_bytes: bytes, def_name: str, tempo: float, spread: float):
    b0 = osc_bundle(
        0.0,
        osc_msg("/d_recv", synthdef_bytes),
    )
    b1 = osc_bundle(
        0.02,
        osc_msg(
            "/s_new", def_name, 1000, 0, 0,
            "out", 0,
            "tempo", float(tempo),
            "amp", float(DEFAULT_TEST_AMP),
            "spread", float(spread),
        ),
    )
    b2 = osc_bundle(
        RENDER_SEC,
        osc_msg("/n_free", 1000),
    )
    with open(score_path, "wb") as f:
        for b in (b0, b1, b2):
            f.write(struct.pack(">I", len(b)))
            f.write(b)


# ---- ITU-R BS.1770-4 K-weighting (48 kHz pre-filter + RLB high-pass) ----
def biquad_filter(x: np.ndarray, b: tuple, a: tuple) -> np.ndarray:
    """Direct Form II Transposed vectorized across channels using scipy if available, else fast fallback."""
    try:
        from scipy.signal import lfilter
        return lfilter(b, a, x, axis=0)
    except Exception:
        # Pure-numpy block-wise fallback (still fast for 10s @ 48kHz via C-loop? No, Python loop is slow)
        # If scipy is unavailable, use exact FFT frequency-response filtering (O(N log N) in pure numpy!)
        n = x.shape[0]
        nfft = 1 << (n - 1).bit_length()
        freqs = np.fft.rfftfreq(nfft, d=1.0)
        z_inv = np.exp(-2j * np.pi * freqs)
        H = (b[0] + b[1] * z_inv + b[2] * (z_inv ** 2)) / (a[0] + a[1] * z_inv + a[2] * (z_inv ** 2))
        X = np.fft.rfft(x, n=nfft, axis=0)
        y = np.fft.irfft(X * H[:, None], n=nfft, axis=0)
        return y[:n]


# Exact BS.1770-4 coefficients for 48 kHz
K_STAGE1_B = (1.53512485958697, -2.69169618940638, 1.19839281085285)
K_STAGE1_A = (1.0, -1.69065929318241, 0.73248077421585)
K_STAGE2_B = (1.0, -2.0, 1.0)
K_STAGE2_A = (1.0, -1.99004745483398, 0.99007225036621)


def read_wav_float32(wav_path: Path) -> np.ndarray:
    """Read RIFF WAV (32-bit IEEE float or 16-bit PCM) into float64 ndarray shape (N, ch)."""
    data = wav_path.read_bytes()
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("Invalid WAV header")
    pos = 12
    fmt_code = 1
    channels = 2
    bits = 32
    audio_bytes = b""
    while pos + 8 <= len(data):
        cid = data[pos:pos + 4]
        csz = struct.unpack_from("<I", data, pos + 4)[0]
        pos += 8
        chunk = data[pos:pos + csz]
        pos += csz + (csz & 1)
        if cid == b"fmt ":
            fmt_code, channels, _sr, _br, _ba, bits = struct.unpack_from("<HHIIHH", chunk, 0)
        elif cid == b"data":
            audio_bytes = chunk
            break
    if not audio_bytes:
        return np.zeros((0, channels), dtype=np.float64)
    if fmt_code == 3 and bits == 32:
        arr = np.frombuffer(audio_bytes, dtype="<f4").astype(np.float64)
    elif fmt_code == 1 and bits == 16:
        arr = np.frombuffer(audio_bytes, dtype="<i2").astype(np.float64) / 32768.0
    elif fmt_code == 1 and bits == 24:
        raw = np.frombuffer(audio_bytes, dtype=np.uint8).reshape(-1, 3)
        vals = (raw[:, 0].astype(np.int32) | (raw[:, 1].astype(np.int32) << 8) | (raw[:, 2].astype(np.int32) << 16))
        vals = np.where(vals >= 0x800000, vals - 0x1000000, vals)
        arr = vals.astype(np.float64) / 8388608.0
    else:
        raise ValueError(f"Unsupported WAV format {fmt_code}/{bits}")
    n_frames = len(arr) // channels
    return arr[:n_frames * channels].reshape(n_frames, channels)


def analyze_audio(x: np.ndarray) -> dict:
    start = int(WARMUP_SEC * SR)
    if x.shape[0] > start + SR:
        x = x[start:]
    if x.shape[0] == 0:
        return {"status": "silent", "rms_db": -90.0, "active_rms_db": -90.0, "lufs": -90.0, "peak_db": -90.0, "crest_db": 0.0, "trim_db": 0.0, "trim": 1.0}

    has_nan = not np.all(np.isfinite(x))
    if has_nan:
        x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)

    # Remove tiny DC for accurate RMS/LUFS
    dc = float(np.max(np.abs(np.mean(x, axis=0))))
    peak = float(np.max(np.abs(x)))
    peak_db = 20.0 * math.log10(peak) if peak > 1e-9 else -90.0

    # Full stereo RMS (mean square across L+R)
    ms_all = float(np.mean(x * x))
    rms_db = 10.0 * math.log10(ms_all) if ms_all > 1e-18 else -90.0

    # Gated active RMS over 100ms frames
    win = int(0.10 * SR)
    n_win = x.shape[0] // win
    if n_win > 0:
        frames = x[:n_win * win].reshape(n_win, win, x.shape[1])
        frame_ms = np.mean(frames * frames, axis=(1, 2))
        frame_db = np.where(frame_ms > 1e-18, 10.0 * np.log10(np.maximum(frame_ms, 1e-18)), -90.0)
        max_fdb = float(np.max(frame_db))
        gate = max(-55.0, max_fdb - 24.0)
        active_mask = frame_db >= gate
        if np.any(active_mask):
            active_ms = float(np.mean(frame_ms[active_mask]))
            active_rms_db = 10.0 * math.log10(active_ms) if active_ms > 1e-18 else -90.0
        else:
            active_rms_db = rms_db
    else:
        active_rms_db = rms_db

    # BS.1770-4 K-weighted integrated gated loudness (400ms overlapping 75% blocks)
    xk = biquad_filter(x, K_STAGE1_B, K_STAGE1_A)
    xk = biquad_filter(xk, K_STAGE2_B, K_STAGE2_A)
    blk = int(0.40 * SR)
    hop = int(0.10 * SR)
    if xk.shape[0] >= blk:
        starts = range(0, xk.shape[0] - blk + 1, hop)
        # BS.1770 sums channel mean-squares (L + R), -0.691 dB offset
        z_blocks = np.array([float(np.sum(np.mean(xk[s:s + blk] ** 2, axis=0))) for s in starts])
        l_blocks = np.where(z_blocks > 1e-18, -0.691 + 10.0 * np.log10(np.maximum(z_blocks, 1e-18)), -90.0)
        abs_pass = l_blocks > -70.0
        if np.any(abs_pass):
            mean_z1 = float(np.mean(z_blocks[abs_pass]))
            rel_thresh = (-0.691 + 10.0 * math.log10(mean_z1)) - 10.0
            rel_pass = abs_pass & (l_blocks > rel_thresh)
            if np.any(rel_pass):
                mean_z2 = float(np.mean(z_blocks[rel_pass]))
                lufs = -0.691 + 10.0 * math.log10(mean_z2) if mean_z2 > 1e-18 else -90.0
            else:
                lufs = -0.691 + 10.0 * math.log10(mean_z1)
        else:
            lufs = -90.0
    else:
        lufs = active_rms_db

    crest_db = peak_db - active_rms_db

    if has_nan:
        status = "nan"
    elif peak_db < -65.0 or active_rms_db < -68.0:
        status = "silent"
    elif peak_db > 0.5:
        status = "hot"
    else:
        status = "ok"

    # Compute safe trim_db: align perceptual loudness (60% LUFS + 40% active RMS) to TARGET_DB,
    # guarded by Peak Ceiling Guard (CEILING_DB) and clamped to [MAX_CUT_DB, MAX_BOOST_DB].
    if status == "silent":
        trim_db = 0.0
    else:
        ref_loudness = 0.6 * lufs + 0.4 * active_rms_db
        desired = TARGET_DB - ref_loudness
        peak_limited = CEILING_DB - peak_db
        trim_db = max(MAX_CUT_DB, min(MAX_BOOST_DB, min(desired, peak_limited)))

    trim = round(10.0 ** (trim_db / 20.0), 3)
    return {
        "status": status,
        "rms_db": round(rms_db, 1),
        "active_rms_db": round(active_rms_db, 1),
        "lufs": round(lufs, 1),
        "peak_db": round(peak_db, 1),
        "crest_db": round(crest_db, 1),
        "dc": round(dc, 4),
        "trim_db": round(trim_db, 1),
        "trim": trim,
    }


def measure_one(entry: dict) -> tuple[str, dict]:
    sid = entry["id"]
    sdef = SYNTHDEF_DIR / f"{sid}.scsyndef"
    if not sdef.exists():
        return sid, {"status": "missing", "trim_db": 0.0, "trim": 1.0}

    score_path = SHM_DIR / f"{sid}.osc"
    wav_path = SHM_DIR / f"{sid}.wav"
    try:
        write_nrt_score(
            score_path,
            sdef.read_bytes(),
            sid,
            tempo=entry.get("tempo", 1.5),
            spread=entry.get("spread", 0.5),
        )
        proc = subprocess.run(
            [
                "scsynth",
                "-N", str(score_path), "_", str(wav_path),
                str(SR), "WAV", "float",
                "-o", "2", "-i", "0", "-m", "65536", "-u", "0",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=15,
        )
        if proc.returncode != 0 or not wav_path.exists():
            return sid, {"status": "err", "trim_db": 0.0, "trim": 1.0}
        audio = read_wav_float32(wav_path)
        metrics = analyze_audio(audio)
        return sid, metrics
    except Exception:
        return sid, {"status": "err", "trim_db": 0.0, "trim": 1.0}
    finally:
        score_path.unlink(missing_ok=True)
        wav_path.unlink(missing_ok=True)


def main():
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    SHM_DIR.mkdir(parents=True, exist_ok=True)

    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    entries = data["entries"]
    todo = entries[:limit] if limit > 0 else entries
    workers = min(8, os.cpu_count() or 4)
    t0 = time.time()
    print(f"[*] Measuring {len(todo)} sketches via scsynth -N ({RENDER_SEC}s @ {SR} Hz, {workers} workers, target {TARGET_DB} dB, ceiling {CEILING_DB} dBFS)...")

    results = {}
    done = 0
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as ex:
        for sid, metrics in ex.map(measure_one, todo, chunksize=1):
            results[sid] = metrics
            done += 1
            if done % 50 == 0 or done == len(todo):
                dt = time.time() - t0
                print(f"  [{done:3d}/{len(todo)}] {dt:5.1f}s elapsed")

    # Attach to catalog
    if limit == 0:
        for e in entries:
            m = results.get(e["id"])
            if not m:
                continue
            e["rms_db"] = m.get("rms_db", -90.0)
            e["active_rms_db"] = m.get("active_rms_db", -90.0)
            e["lufs"] = m.get("lufs", -90.0)
            e["peak_db"] = m.get("peak_db", -90.0)
            e["trim_db"] = m.get("trim_db", 0.0)
            e["trim"] = m.get("trim", 1.0)
            e["loudness_status"] = m.get("status", "ok")

        data["loudness_target_db"] = TARGET_DB
        data["loudness_ceiling_db"] = CEILING_DB
        data["loudness_measured_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        CATALOG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Summary statistics by author
    by_author = {}
    status_counts = {}
    for e in todo:
        m = results[e["id"]]
        st = m.get("status", "err")
        status_counts[st] = status_counts.get(st, 0) + 1
        a = e.get("author", "kof")
        by_author.setdefault(a, []).append((e["id"], m))

    print("\n=== SUMMARY ===")
    print("Status counts:", status_counts)
    for a, items in sorted(by_author.items()):
        valid = [m for _, m in items if m.get("status") in ("ok", "hot")]
        if not valid:
            continue
        lufs_vals = sorted(m["lufs"] for m in valid)
        rms_vals = sorted(m["active_rms_db"] for m in valid)
        peak_vals = sorted(m["peak_db"] for m in valid)
        trim_vals = sorted(m["trim_db"] for m in valid)
        mid = len(valid) // 2
        print(
            f"  {a:6s} (n={len(valid):3d}/{len(items):3d}): "
            f"median LUFS={lufs_vals[mid]:+5.1f}  activeRMS={rms_vals[mid]:+5.1f}  "
            f"peak={peak_vals[mid]:+5.1f}  trim={trim_vals[mid]:+5.1f} dB  "
            f"(LUFS range {lufs_vals[0]:+.1f}..{lufs_vals[-1]:+.1f})"
        )

    valid_all = [(sid, m) for sid, m in results.items() if m.get("status") in ("ok", "hot")]
    valid_all.sort(key=lambda kv: kv[1]["lufs"])
    print("\nQuietest 5:")
    for sid, m in valid_all[:5]:
        print(f"  {sid:52s} LUFS={m['lufs']:+6.1f} RMS={m['active_rms_db']:+6.1f} PK={m['peak_db']:+6.1f} -> trim={m['trim_db']:+5.1f} dB (x{m['trim']})")
    print("Loudest 5:")
    for sid, m in valid_all[-5:]:
        print(f"  {sid:52s} LUFS={m['lufs']:+6.1f} RMS={m['active_rms_db']:+6.1f} PK={m['peak_db']:+6.1f} -> trim={m['trim_db']:+5.1f} dB (x{m['trim']})")

    try:
        SHM_DIR.rmdir()
    except OSError:
        pass


if __name__ == "__main__":
    main()
