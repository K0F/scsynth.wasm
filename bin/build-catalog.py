#!/usr/bin/env python3
"""
build-catalog.py — Batch-compile all clean core-UGen SuperCollider sketches
from ~/src/sc/kof/ into verified .scsyndef binaries compatible with clockwork-scsynth.wasm.

Runs a single headless sclang pass (a few seconds for hundreds of sketches),
then cross-checks every emitted SCgf binary's UGen names against the UGens
actually compiled inside web/core/wasm/clockwork-scsynth.wasm.

License: CC BY-SA 4.0 (Kryštof Pešek / kof)
"""
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = Path(os.environ.get("KOF_SC_SRC", str(Path.home() / "src/sc/kof")))
WASM_PATH = ROOT / "web/core/wasm/clockwork-scsynth.wasm"
OUT_DEFS = ROOT / "synthdefs"
WEB_DEFS = ROOT / "web/synthdefs"
OUT_SKETCHES = ROOT / "sketches"
WEB_SKETCHES = ROOT / "web/sketches"
WEB_CATALOG = ROOT / "web/catalog.json"

# Hard blockers (external plugins, disk/net/MIDI IO, buffers, custom classes)
BANNED_RE = re.compile(
    r"\b("
    r"Perlin3|DWGReverb|DWGPlucked|DWG|Buffer|DiskIn|DiskOut|VDiskIn|PlayBuf|BufRd|BufWr|RecordBuf|"
    r"SoundIn|AudioIn|OSCdef|OSCFunc|MIDIFunc|MIDIdef|MIDIIn|MIDIOut|NetAddr|SerialPort|"
    r"Server|File|Pipe|unixCmd|systemCmd|OpenObject|Pbind|Pdef|Tdef|Routine|Task|Fork|"
    r"FFT|IFFT|PV_|PitchShift|TGrains|GrainBuf|GrainIn|Warp1|MoogLadder|DFM1|Decimator|"
    r"BBandPass|BHiPass|BLowPass|BLowShelf|BHiShelf|BPeakEQ|BAllPass|JPverb|Greyhole|NHHall|"
    r"NumChannels|HarmonicOsc|MiBraids|MiPlaits|MiRings|MiClouds|VbJonVerb|WaveLoss|Squiz|"
    r"LoadBuf|SoundFile|b\s*=\s*Buffer|LocalBuf"
    r")\b"
)


def strip_comments(src: str) -> str:
    s = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
    return re.sub(r"//[^\n]*", " ", s)


def extract_all_proxies(src: str) -> list[tuple[str, str]]:
    """Return list of (proxy_name, '{ ... }') blocks from a ProxySpace .scd file."""
    found = []
    for m in re.finditer(r"~([a-zA-Z_]\w*)\s*=\s*\{", src):
        pname = m.group(1)
        if pname in {"master", "tempo", "tick", "counter", "reverb", "fx", "mix", "out", "rec"}:
            continue
        start = m.end() - 1
        depth = 0
        in_str = None
        i = start
        while i < len(src):
            ch = src[i]
            if in_str:
                if ch == "\\" and i + 1 < len(src):
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
            else:
                if ch in ('"', "'"):
                    in_str = ch
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        found.append((pname, src[start : i + 1]))
                        break
            i += 1
    return found


def extract_tempo(src: str) -> float:
    m = re.search(r"p\.bpm\s*\(\s*([0-9.]+)\s*\)", src)
    if m:
        try:
            bpm = float(m.group(1))
            if 20 <= bpm <= 400:
                return round(bpm / 60.0, 2)
        except ValueError:
            pass
    m = re.search(r"~tempo\s*=\s*\{\s*([0-9.]+)\s*/\s*([0-9.]+)\s*\}", src)
    if m:
        try:
            v = float(m.group(1)) / float(m.group(2))
            if 0.2 <= v <= 6.0:
                return round(v, 2)
        except Exception:
            pass
    return 1.5


def load_git_dates(src_dir: Path) -> dict[str, str]:
    """Read earliest git commit date (YYYY-MM-DD) for every kof/*.scd in one fast git log pass."""
    dates: dict[str, str] = {}
    try:
        r = subprocess.run(
            ["git", "-C", str(src_dir.parent), "log", "--format=DATE %cs", "--name-only", "--", "kof/*.scd"],
            capture_output=True, text=True, timeout=15
        )
        cur = None
        for ln in r.stdout.splitlines():
            if ln.startswith("DATE "):
                cur = ln[5:].strip()
            elif ln.startswith("kof/") and cur:
                # git log walks newest->oldest, so overwriting keeps the earliest creation date
                dates[ln[4:]] = cur
    except Exception:
        pass
    return dates


def parse_date_from_filename(fname: str, git_dates: dict[str, str]) -> tuple[str, str]:
    m = re.match(r"^(\d{9,10})_", fname)
    if m:
        ts = int(m.group(1))
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d"), dt.strftime("%Y")
    if fname in git_dates:
        d = git_dates[fname]
        return d, d[:4]
    return "2016-01-01", "2016"


def parse_scsyndef_ugens(data: bytes) -> list[str]:
    """Parse SCgf version 1 or 2 binary SynthDef to extract exact UGen class names."""
    if len(data) < 12 or data[:4] != b"SCgf":
        return []
    ver = struct.unpack(">I", data[4:8])[0]
    pos = 8
    num_defs = struct.unpack(">H", data[pos : pos + 2])[0]
    pos += 2
    ugens = []
    if num_defs < 1:
        return []

    def read_pstr(p: int) -> tuple[str, int]:
        ln = data[p]
        return data[p + 1 : p + 1 + ln].decode("ascii", errors="replace"), p + 1 + ln

    def read_cnt(p: int) -> tuple[int, int]:
        if ver >= 2:
            return struct.unpack(">I", data[p : p + 4])[0], p + 4
        return struct.unpack(">H", data[p : p + 2])[0], p + 2

    try:
        _, pos = read_pstr(pos)  # def name
        num_const, pos = read_cnt(pos)
        pos += num_const * 4
        num_params, pos = read_cnt(pos)
        pos += num_params * 4
        num_pnames, pos = read_cnt(pos)
        for _ in range(num_pnames):
            _, pos = read_pstr(pos)
            pos += 4 if ver >= 2 else 2
        num_ugens, pos = read_cnt(pos)
        for _ in range(num_ugens):
            uname, pos = read_pstr(pos)
            ugens.append(uname)
            pos += 1  # calc rate
            n_in, pos = read_cnt(pos)
            n_out, pos = read_cnt(pos)
            pos += 2  # special index
            pos += n_in * (8 if ver >= 2 else 4)
            pos += n_out * 1
    except Exception:
        return []
    return ugens


def load_wasm_bytes(wasm_path: Path) -> bytes:
    return wasm_path.read_bytes()


def ugen_in_wasm(uname: str, wasm_raw: bytes) -> bool:
    """Check if UGen name exists as a null-terminated string (including LLVM suffix-merged literals)."""
    return (uname.encode("ascii", errors="ignore") + b"\x00") in wasm_raw


def sanitize_id(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", s).strip("_")[:48]


def main():
    if not SRC_DIR.is_dir():
        print(f"ERROR: {SRC_DIR} not found", file=sys.stderr)
        return 1

    wasm_raw = load_wasm_bytes(WASM_PATH)
    print(f"Loaded {len(wasm_raw)} bytes from {WASM_PATH.name} (checking null-terminated UGen symbols incl. suffix-merged literals)", flush=True)
    git_dates = load_git_dates(SRC_DIR)

    # Collect clean candidate sketches
    candidates = []
    seen_ids = set()
    for p in sorted(SRC_DIR.glob("*.scd")):
        txt = p.read_text(encoding="utf-8", errors="replace")
        if len(txt) < 120 or len(txt) > 9000:
            continue
        proxies = extract_all_proxies(txt)
        if not proxies:
            continue
        # Pick the first clean standalone proxy (no references to other ~proxies besides ~tempo)
        chosen = None
        for pname, body in proxies:
            clean = strip_comments(body)
            if BANNED_RE.search(clean):
                continue
            # Reject references to other proxies (~kick, ~a, etc.) except ~tempo
            other_proxies = [x for x in re.findall(r"~([a-zA-Z_]\w*)", clean) if x != "tempo"]
            if other_proxies:
                continue
            if not re.search(r"\.ar\b", clean):
                continue
            chosen = (pname, body)
            break
        if not chosen:
            continue

        pname, body = chosen
        date_str, year_str = parse_date_from_filename(p.name, git_dates)
        m_ts = re.match(r"^(\d{9,10})_", p.name)
        if m_ts:
            base_id = sanitize_id(f"kof_{year_str}_{pname}_{m_ts.group(1)[-4:]}")
            label = f"~{pname}"
        else:
            stem = sanitize_id(p.stem)
            base_id = sanitize_id(f"kof_{stem}")
            label = f"{p.stem} (~{pname})" if stem.lower() != pname.lower() else p.stem
        if base_id in seen_ids:
            base_id = sanitize_id(f"{base_id}_{year_str}")
        if base_id in seen_ids:
            continue
        seen_ids.add(base_id)
        candidates.append({
            "id": base_id,
            "label": label,
            "proxy": pname,
            "file": p.name,
            "path": p,
            "date": date_str,
            "year": year_str,
            "tempo": extract_tempo(txt),
            "body": body,
        })

    print(f"Found {len(candidates)} standalone core-UGen candidates across {SRC_DIR}")

    # Compile candidates in parallel chunks (12 per sclang process, 4 workers)
    # so one pathological multichannel expansion never stalls the whole archive.
    from concurrent.futures import ThreadPoolExecutor

    tdir = Path(tempfile.mkdtemp(prefix="sc_batch_"))
    batch_out = tdir / "defs"
    batch_out.mkdir()

    valid_cands = []
    for c in candidates:
        inner = c["body"].strip()[1:-1]
        if re.match(r"\s*(\||arg\b)", inner):
            continue
        valid_cands.append(c)

    chunk_size = 45
    chunks = [valid_cands[i : i + chunk_size] for i in range(0, len(valid_cands), chunk_size)]
    print(f"Compiling {len(valid_cands)} sketches in {len(chunks)} parallel chunks (4 workers)...", flush=True)

    def run_chunk(idx_chunk):
        idx, ch = idx_chunk
        cdir = tdir / f"c_{idx}"
        cdir.mkdir()
        lines = [
            "(",
            "var okCount = 0, failCount = 0;",
        ]
        for c in ch:
            inner = c["body"].strip()[1:-1]
            inner = re.sub(r"~tempo\.kr\b", "tempo", inner)
            inner = re.sub(r"~tempo\b", "tempo", inner)
            def_name = c["id"]
            block = (
                f'try {{\n'
                f'  SynthDef(\\{def_name}, {{ |out=0, tempo={c["tempo"]}, amp=0.35, spread=0.5|\n'
                f'    var kofSig = {{\n{inner}\n    }}.value;\n'
                f'    kofSig = LeakDC.ar(kofSig);\n'
                f'    if(kofSig.isArray.not, {{ kofSig = [kofSig, kofSig] }});\n'
                f'    if(kofSig.size > 2, {{ kofSig = Splay.ar(kofSig, spread, amp) }}, {{ kofSig = kofSig * (amp * 2.0) }});\n'
                f'    Out.ar(out, kofSig.tanh);\n'
                f'  }}).writeDefFile("{batch_out}");\n'
                f'  true;\n'
                f'}} {{ |err| false; }};\n'
            )
            ufile = cdir / f"{def_name}.scd"
            ufile.write_text(f"(\n{block})\n", encoding="utf-8")
            lines.append(
                f'{{ var fn = thisProcess.interpreter.compileFile("{ufile}"); '
                f'if(fn.notNil and: {{ fn.value == true }}) {{ okCount = okCount + 1 }} {{ failCount = failCount + 1 }}; }}.value;'
            )
        lines.append('("CHUNK_DONE ok=" ++ okCount ++ " fail=" ++ failCount).postln;')
        lines.append("0.exit;")
        lines.append(")")
        bfile = cdir / "chunk.scd"
        bfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
        env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(cdir),
            "DISPLAY": "",
            "QT_QPA_PLATFORM": "offscreen",
            "LANG": "C.UTF-8",
        }
        try:
            r = subprocess.run(
                ["sclang", "-u", str(57200 + (idx % 40)), str(bfile)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=90,
                env=env,
            )
            for ln in r.stdout.splitlines():
                if "CHUNK_DONE" in ln:
                    print(f"  chunk {idx:02d}: {ln.strip()}", flush=True)
            return True
        except subprocess.TimeoutExpired:
            print(f"  chunk {idx:02d}: TIMEOUT", flush=True)
            return False

    ok_chunks = 0
    workers = int(os.environ.get("SC_WORKERS", "4"))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(run_chunk, enumerate(chunks)):
            if res:
                ok_chunks += 1
    print(f"Completed {ok_chunks}/{len(chunks)} chunks; emitted {len(list(batch_out.glob('*.scsyndef')))} raw .scsyndef files", flush=True)

    # Verify every emitted .scsyndef against clockwork-scsynth.wasm UGens and size limits
    OUT_DEFS.mkdir(parents=True, exist_ok=True)
    WEB_DEFS.mkdir(parents=True, exist_ok=True)
    OUT_SKETCHES.mkdir(parents=True, exist_ok=True)
    WEB_SKETCHES.mkdir(parents=True, exist_ok=True)

    # Keep the 5 hand-tuned flagship sketches at the top
    flagship = [
        {"id": "kof_symbol",    "label": "kof_symbol ★",    "proxy": "symbol",    "file": "1501119427_Jul27_Thu_kof17.scd", "date": "2017-07-27", "year": "2017", "tempo": 1.50, "spread": 0.50, "amp": 0.35, "featured": True},
        {"id": "kof_switch1",   "label": "kof_switch1 ★",   "proxy": "switch1",   "file": "1500985784_Jul25_Tue_kof17.scd", "date": "2017-07-25", "year": "2017", "tempo": 1.00, "spread": 0.95, "amp": 0.35, "featured": True},
        {"id": "kof_jedna",     "label": "kof_jedna ★",     "proxy": "jedna",     "file": "1501325628_Jul29_Sat_kof17.scd", "date": "2017-07-29", "year": "2017", "tempo": 4.00, "spread": 0.50, "amp": 0.35, "featured": True},
        {"id": "kof_primes",    "label": "kof_primes ★",    "proxy": "primes",    "file": "1509803404_Nov04_Sat_kof17.scd", "date": "2017-11-04", "year": "2017", "tempo": 1.50, "spread": 0.50, "amp": 0.30, "featured": True},
        {"id": "kof_reseter50", "label": "kof_reseter50 ★", "proxy": "reseter50", "file": "1514848789_Jan02_Tue_kof18.scd", "date": "2018-01-02", "year": "2018", "tempo": 1.05, "spread": 0.50, "amp": 0.30, "featured": True},
    ]
    flagship_ids = {f["id"] for f in flagship} | {"kof_dj_mixer"}
    flagship_files = {f["file"] for f in flagship} | {"kof_dj_mixer.scd"}

    # Clean previous non-flagship generated files for deterministic catalog output
    for d in (OUT_DEFS, WEB_DEFS):
        for old in d.glob("*.scsyndef"):
            if old.stem not in flagship_ids:
                old.unlink()
    for d in (OUT_SKETCHES, WEB_SKETCHES):
        for old in d.glob("*.scd"):
            if old.name not in flagship_files:
                old.unlink()

    entries = []
    # Add flagship first
    for f in flagship:
        dp = OUT_DEFS / f'{f["id"]}.scsyndef'
        if not dp.exists():
            continue
        data = dp.read_bytes()
        ugens = sorted(set(u for u in parse_scsyndef_ugens(data) if u not in {"Control", "BinaryOpUGen", "UnaryOpUGen", "MulAdd", "Out", "Sum3", "Sum4"}))
        f["bytes"] = len(data)
        f["ugens"] = ugens[:8]
        entries.append(f)

    # Now verify and add batch-compiled sketches
    unsupported_ugens = {}
    added = 0
    skipped_heavy = 0
    for c in candidates:
        if c["file"] in flagship_files:
            continue
        dp = batch_out / f'{c["id"]}.scsyndef'
        if not dp.exists():
            continue
        data = dp.read_bytes()
        # Skip huge graphs (> 64 KB) to keep real-time AudioWorklet CPU crisp
        if len(data) < 64 or len(data) > 65536:
            skipped_heavy += 1
            continue
        ugens = parse_scsyndef_ugens(data)
        if not ugens:
            continue
        # Verify every UGen exists in clockwork-scsynth.wasm
        missing = [u for u in set(ugens) if not ugen_in_wasm(u, wasm_raw)]
        if missing:
            for u in missing:
                unsupported_ugens[u] = unsupported_ugens.get(u, 0) + 1
            continue

        # Copy verified .scsyndef and .scd into repo & web/
        shutil.copyfile(dp, OUT_DEFS / f'{c["id"]}.scsyndef')
        shutil.copyfile(dp, WEB_DEFS / f'{c["id"]}.scsyndef')
        shutil.copyfile(c["path"], OUT_SKETCHES / c["file"])
        shutil.copyfile(c["path"], WEB_SKETCHES / c["file"])

        interesting = sorted(set(u for u in ugens if u not in {"Control", "BinaryOpUGen", "UnaryOpUGen", "MulAdd", "Out", "Sum3", "Sum4", "LeakDC", "Splay", "Pan2"}))
        entries.append({
            "id": c["id"],
            "label": c["label"],
            "proxy": c["proxy"],
            "file": c["file"],
            "date": c["date"],
            "year": c["year"],
            "tempo": c["tempo"],
            "spread": 0.50,
            "amp": 0.35,
            "bytes": len(data),
            "ugens": interesting[:8],
            "featured": False,
        })
        added += 1

    # Sort: featured first, then chronological by date & proxy name
    entries.sort(key=lambda e: (0 if e.get("featured") else 1, e["date"], e["proxy"].lower()))
    total_bytes = sum(e["bytes"] for e in entries)
    years = sorted(set(e["year"] for e in entries))

    catalog = {
        "name": "scsynth.wasm — Kof SuperCollider Text-Based Synthesis Archive",
        "license": "CC BY-SA 4.0",
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "count": len(entries),
        "total_bytes": total_bytes,
        "years": years,
        "entries": entries,
    }
    WEB_CATALOG.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    shutil.rmtree(tdir, ignore_errors=True)

    print(f"VERIFIED CATALOG: {len(entries)} sketches (5 flagship + {added} batch), total {total_bytes/1024:.1f} KB, years={years}")
    print(f"Skipped >64KB heavy graphs: {skipped_heavy}")
    if unsupported_ugens:
        top_miss = sorted(unsupported_ugens.items(), key=lambda kv: -kv[1])[:12]
        print("Filtered out due to UGens missing in clockwork-scsynth.wasm:", top_miss)
    return 0


if __name__ == "__main__":
    sys.exit(main())
