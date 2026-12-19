#!/usr/bin/env python3
"""
build-catalog.py — Batch-compile all clean core-UGen SuperCollider sketches
from ~/src/sc/{kof, alex SC, jachym} into verified .scsyndef binaries
compatible with clockwork-scsynth.wasm.

Runs parallel headless sclang chunks, then cross-checks every emitted SCgf
binary's UGen names against the UGens actually compiled inside
web/core/wasm/clockwork-scsynth.wasm.

License: CC BY-SA 4.0 (Kryštof Pešek / kof, Alex, Joach)
"""
from concurrent.futures import ThreadPoolExecutor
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
SC_ROOT = Path(os.environ.get("KOF_SC_ROOT", str(Path.home() / "src/sc")))
SRC_DIR = Path(os.environ.get("KOF_SC_SRC", str(SC_ROOT / "kof")))
ALEX_DIR = Path(os.environ.get("ALEX_SC_SRC", str(SC_ROOT / "alex SC")))
JOACH_DIR = Path(os.environ.get("JOACH_SC_SRC", str(SC_ROOT / "jachym")))
WASM_PATH = ROOT / "web/core/wasm/clockwork-scsynth.wasm"
OUT_DEFS = ROOT / "synthdefs"
WEB_DEFS = ROOT / "web/synthdefs"
OUT_SKETCHES = ROOT / "sketches"
WEB_SKETCHES = ROOT / "web/sketches"
WEB_CATALOG = ROOT / "web/catalog.json"

# Hard blockers (external plugins, disk/net/MIDI IO, buffers, custom classes)
BANNED_RE = re.compile(
    r"\b("
    r"DWGPlucked|DWGBowed|DWGSoundBoard|Buffer|DiskIn|DiskOut|VDiskIn|PlayBuf|BufRd|BufWr|RecordBuf|"
    r"SoundIn|AudioIn|OSCdef|OSCFunc|MIDIFunc|MIDIdef|MIDIIn|MIDIOut|NetAddr|SerialPort|"
    r"Server|File|Pipe|unixCmd|systemCmd|OpenObject|Pbind|Pdef|Tdef|Routine|Task|Fork|"
    r"FFT|IFFT|PV_|TGrains|GrainBuf|GrainIn|Warp1|MoogLadder|DFM1|"
    r"JPverb|Greyhole|NHHall|"
    r"HarmonicOsc|MiBraids|MiPlaits|MiRings|MiClouds|VbJonVerb|WaveLoss|Squiz|"
    r"LoadBuf|SoundFile|b\s*=\s*Buffer|LocalBuf|AutoIDE|RedPhasor|SinTone"
    r")\b"
)

SCLANG_SHIMS = (
    "    var kofNumCh = { |in, n=2|\n"
    "      var arr = in.asArray;\n"
    "      if(n <= 1, { Mix(arr) }, { if(n == 2, { Splay.ar(arr) }, { Array.fill(n, { |i| arr.wrapAt(i) }) }) });\n"
    "    };\n"
    "    var kofDWGRev = { |in, len=2000, c1=1, c3=10, mix=1, mul=1, add=0|\n"
    "      var mono = Mix(in.asArray);\n"
    "      var lval = len.asArray.mean;\n"
    "      var room = if(lval.isNumber, { (lval / 100.0).clip(10, 120) }, { 50 });\n"
    "      var c1val = c1.asArray.mean;\n"
    "      var rtime = (2.5 / c1val.max(0.05)).clip(0.3, 12.0);\n"
    "      var wet = GVerb.ar(mono, room, rtime, 0.5, 0.5, 15, 0.0, 0.5, 0.5) * 0.5;\n"
    "      var dry = Splay.ar(in.asArray);\n"
    "      (((dry * (1.0 - mix)) + (wet * mix)) * mul) + add;\n"
    "    };\n"
)


def rewrite_compat_ugens(inner: str) -> str:
    """Rewrite DWGReverb* -> GVerb shim and NumChannels -> Splay/Mix shim (non-destructive, compile-time only)."""
    s = re.sub(r"\bDWGReverb(?:C1C3|3Band)?\.ar\s*\(", "kofDWGRev.value(", inner)
    s = re.sub(r"\bNumChannels\.(?:ar|kr)\s*\(", "kofNumCh.value(", s)
    return s


def strip_comments(src: str) -> str:
    s = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
    return re.sub(r"//[^\n]*", " ", s)


def match_brace(src: str, start: int) -> str | None:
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
                    return src[start : i + 1]
        i += 1
    return None


def extract_all_proxies(src: str, include_indexed: bool = False) -> list[tuple[str, str]]:
    """Return list of (proxy_name, '{ ... }') blocks from a ProxySpace .scd file."""
    found = []
    pat = r"~([a-zA-Z_]\w*)(?:\s*\[\s*0\s*\])?\s*=\s*\{" if include_indexed else r"~([a-zA-Z_]\w*)\s*=\s*\{"
    for m in re.finditer(pat, src):
        pname = m.group(1)
        if pname in {"master", "tempo", "tick", "counter", "reverb", "fx", "mix", "out", "rec"}:
            continue
        body = match_brace(src, m.end() - 1)
        if body:
            found.append((pname, body))
    return found


def extract_all_ndefs(src: str) -> list[tuple[str, str]]:
    found = []
    for m in re.finditer(r"\bNdef\s*\(\s*\\([a-zA-Z_]\w*)\s*,\s*\{", src):
        pname = m.group(1)
        body = match_brace(src, m.end() - 1)
        if body:
            found.append((pname, body))
    return found


def extract_all_plays(src: str) -> list[tuple[str, str]]:
    found = []
    for m in re.finditer(r"\}\s*\.play\b", src):
        end_idx = m.start()
        depth = 0
        i = end_idx
        while i >= 0:
            if src[i] == "}":
                depth += 1
            elif src[i] == "{":
                depth -= 1
                if depth == 0:
                    body = src[i : end_idx + 1]
                    if len(body) >= 40:
                        found.append(("play", body))
                    break
            i -= 1
    return found


def extract_all_synthdefs(src: str) -> list[tuple[str, str]]:
    found = []
    for m in re.finditer(r"\b(?:Proxy)?SynthDef\s*\(\s*\\([a-zA-Z_]\w*)\s*,\s*\{", src):
        pname = m.group(1)
        body = match_brace(src, m.end() - 1)
        if body:
            found.append((pname, body))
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
    m = re.search(r"TempoClock\s*\(\s*([0-9.]+)\s*/\s*60\s*\)", src)
    if m:
        try:
            bpm = float(m.group(1))
            if 20 <= bpm <= 400:
                return round(bpm / 60.0, 2)
        except ValueError:
            pass
    return 1.5


def load_git_dates(sc_root: Path) -> dict[str, str]:
    """Read earliest git commit date (YYYY-MM-DD) for every *.scd in ~/src/sc."""
    dates: dict[str, str] = {}
    try:
        r = subprocess.run(
            ["git", "-C", str(sc_root), "log", "--format=DATE %cs", "--name-only", "--", "*.scd"],
            capture_output=True, text=True, timeout=20
        )
        cur = None
        for ln in r.stdout.splitlines():
            if ln.startswith("DATE "):
                cur = ln[5:].strip()
            elif ln.endswith(".scd") and cur:
                # git log walks newest->oldest, so overwriting keeps earliest creation date
                dates[ln] = cur
    except Exception:
        pass
    return dates


def parse_date_from_filename(rel_path: str, fname: str, git_dates: dict[str, str], default_year: str = "2016") -> tuple[str, str]:
    m = re.match(r"^(\d{9,10})_", fname)
    if m:
        ts = int(m.group(1))
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d"), dt.strftime("%Y")
    # Match YYYY-MM-DD anywhere in filename (e.g. conflicted copy 2014-10-21)
    m_iso = re.search(r"(201[0-9]|202[0-6])-(\d{2})-(\d{2})", fname)
    if m_iso:
        return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}", m_iso.group(1)
    # Match YYMMDD in Joach filenames (e.g. Ja_141125, 151008, Ja_Komedie_151008)
    m_yymmdd = re.search(r"(?:^|[_\s-])(1[3-9]|2[0-6])(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:[^0-9]|$)", fname)
    if m_yymmdd:
        yr = f"20{m_yymmdd.group(1)}"
        return f"{yr}-{m_yymmdd.group(2)}-{m_yymmdd.group(3)}", yr
    if rel_path in git_dates:
        d = git_dates[rel_path]
        return d, d[:4]
    return f"{default_year}-01-01", default_year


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


def rewrite_local_tilde_vars(inner: str) -> tuple[str, bool]:
    """
    Inside Ndef / {}.play blocks (especially Alex's), authors often use ~sig = ...; ~trig = ...
    as local env variables. If every referenced ~var (besides ~tempo) is assigned within the
    block, rewrite them into local `var _t_<name>;` declarations so SynthDef compiles cleanly.
    Returns (rewritten_inner, ok).
    """
    clean = strip_comments(inner)
    assigned = set(re.findall(r"~([a-zA-Z_]\w*)\s*=(?!=)", clean))
    used = set(re.findall(r"~([a-zA-Z_]\w*)", clean)) - {"tempo"}
    external = used - assigned
    if external:
        return inner, False
    if not assigned:
        return inner, True

    decl = "var " + ", ".join(f"_t_{v}" for v in sorted(assigned)) + ";\n"
    rewritten = inner
    for v in sorted(assigned, key=len, reverse=True):
        rewritten = re.sub(rf"~{v}\b", f"_t_{v}", rewritten)
    # Place var decl right after any existing arg/|...| header if present
    m_hdr = re.match(r"^(\s*(?:\|[^|]*\||arg\b[^;]*;)\s*)", rewritten, flags=re.S)
    if m_hdr:
        rewritten = m_hdr.group(1) + decl + rewritten[m_hdr.end():]
    else:
        rewritten = decl + rewritten
    return rewritten, True


def prepare_inner_for_synthdef(c: dict) -> str | None:
    """Return sclang SynthDef body expression or None if unbuildable."""
    body = c["body"].strip()
    if not (body.startswith("{") and body.endswith("}")):
        return None
    inner = body[1:-1]
    inner = re.sub(r"~tempo\.(?:kr|ar)\b", "tempo", inner)
    inner = re.sub(r"~tempo\b", "tempo", inner)
    inner = rewrite_compat_ugens(inner)

    # Kof classic continuous proxy path (100% preserved behavior)
    if c["kind"] == "kof_proxy":
        if re.match(r"\s*(\||arg\b)", inner):
            return None
        return (
            f'  SynthDef(\\{c["id"]}, {{ |out=0, tempo={c["tempo"]}, amp=0.35, spread=0.5|\n'
            f'{SCLANG_SHIMS}'
            f'    var kofSig = {{\n{inner}\n    }}.value;\n'
            f'    kofSig = LeakDC.ar(kofSig);\n'
            f'    if(kofSig.isArray.not, {{ kofSig = [kofSig, kofSig] }});\n'
            f'    if(kofSig.size > 2, {{ kofSig = Splay.ar(kofSig, spread, amp) }}, {{ kofSig = kofSig * (amp * 2.0) }});\n'
            f'    Out.ar(out, kofSig.tanh);\n'
            f'  }}).writeDefFile("{{BATCH_OUT}}");\n'
        )

    # Alex / Joach blocks: convert locally-assigned ~vars to local vars
    inner, ok = rewrite_local_tilde_vars(inner)
    if not ok:
        return None

    # Make enveloped / triggered instruments play rhythmically & continuously on tempo
    # instead of freeing themselves after 1 note or staying silent waiting for Pbind triggers.
    inner = re.sub(r"doneAction\s*:\s*2\b", "doneAction: 0", inner)
    inner = re.sub(r"\\[a-zA-Z_]\w*\.tr(?:\s*\([^)]*\))?", "Impulse.kr(tempo * 0.5)", inner)
    # Replace \gate.kr(...) with pulsing gate so ADSR synths breathe continuously
    inner = re.sub(r"\\gate\.kr\s*\([^)]*\)", "LFPulse.kr(tempo * 0.5, 0, 0.55)", inner)
    inner = re.sub(r"\\gate\.kr\b", "LFPulse.kr(tempo * 0.5, 0, 0.55)", inner)
    # Give sensible defaults to bare named controls like \freq.kr, \f2.kr, \n.kr, \vol.kr
    inner = re.sub(r"\\freq\.kr\b(?!\s*\()", "110", inner)
    inner = re.sub(r"\\f2\.kr\b(?!\s*\()", "220", inner)
    inner = re.sub(r"\\d\.kr\b(?!\s*\()", "12", inner)
    inner = re.sub(r"\\n\.kr\b(?!\s*\()", "0.5", inner)

    # Check if block has arg/|...| parameters (typical for SynthDef / ProxySynthDef)
    m_pipe = re.match(r"^\s*\|([^|]*)\|", inner, flags=re.S)
    m_arg = re.match(r"^\s*arg\s+([^;]*);", inner, flags=re.S)
    arg_bindings = ""
    rest = inner
    if m_pipe or m_arg:
        raw_args = m_pipe.group(1) if m_pipe else m_arg.group(1)
        rest = inner[(m_pipe.end() if m_pipe else m_arg.end()):]
        decls = []
        defaults_map = {
            "out": "out",
            "amp": "amp",
            "tempo": "tempo",
            "spread": "spread",
            "gate": "LFPulse.kr(tempo * 0.5, 0, 0.55)",
            "trig": "Impulse.kr(tempo * 0.5)",
            "t_trig": "Impulse.kr(tempo * 0.5)",
            "sustain": "(1.2 / tempo.max(0.25))",
            "dur": "(1.0 / tempo.max(0.25))",
            "freq": "110",
            "f2": "220",
            "top": "2.5",
            "voln": "0.35",
            "vol": "0.5",
            "rq": "0.3",
            "dust": "12",
            "speed": "tempo",
            "pan": "0",
            "atk": "0.02",
            "rel": "0.6",
            "dec": "0.3",
        }
        var_names = []
        assigns = []
        for part in raw_args.split(","):
            part = part.strip()
            if not part:
                continue
            if "=" in part:
                k, v = part.split("=", 1)
                k = k.strip()
                v = v.strip()
            else:
                k = part.strip()
                v = None
            if not re.match(r"^[a-zA-Z_]\w*$", k):
                return None
            if k in ("out", "tempo", "amp", "spread"):
                continue
            var_names.append(k)
            if k in ("gate", "trig", "t_trig"):
                assigns.append(f"{k} = {defaults_map[k]};")
            elif v is not None and v != "":
                assigns.append(f"{k} = {v};")
            else:
                assigns.append(f"{k} = {defaults_map.get(k, '0.5')};")
        if var_names:
            arg_bindings = "var " + ", ".join(var_names) + ";\n" + "\n".join(assigns) + "\n"

    # If the block ends with Out.ar(bus, sig), capture sig instead of raw Out.ar
    # so DJ mixer private bus routing (`out`) and LeakDC/Splay/tanh safety ALWAYS apply!
    has_out = bool(re.search(r"\bOut\s*\.\s*ar\s*\(", strip_comments(rest)))
    if has_out:
        # Rewrite `Out.ar(busExpr, sigExpr)` -> `(sigExpr)` for common single-Out SynthDefs
        # Use simple balanced-paren rewrite on the last Out.ar(...)
        matches = list(re.finditer(r"\bOut\s*\.\s*ar\s*\(", rest))
        if len(matches) != 1:
            return None
        m = matches[0]
        p_start = m.end() - 1
        depth = 0
        comma_pos = -1
        end_pos = -1
        i = p_start
        while i < len(rest):
            ch = rest[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end_pos = i
                    break
            elif ch == "," and depth == 1 and comma_pos == -1:
                comma_pos = i
            i += 1
        if comma_pos == -1 or end_pos == -1:
            return None
        sig_expr = rest[comma_pos + 1 : end_pos].strip()
        rest = rest[:m.start()] + f"({sig_expr})" + rest[end_pos + 1:]

    # Also ensure var declarations stay at top of inner closure (SuperCollider requires var before statements)
    if arg_bindings:
        # Extract any leading `var ...;` statements from `rest` and merge them above `assigns`
        leading_vars = []
        while True:
            mv = re.match(r"^\s*var\s+([^;]+);", rest, flags=re.S)
            if not mv:
                break
            leading_vars.append(mv.group(1).strip())
            rest = rest[mv.end():]
        if leading_vars:
            # Separate arg_bindings into its var line and assigns
            ab_lines = arg_bindings.splitlines()
            ab_var_line = ab_lines[0]
            ab_assigns = "\n".join(ab_lines[1:])
            merged_rest_vars = "\n".join(f"var {lv};" for lv in leading_vars)
            final_inner = f"{ab_var_line}\n{merged_rest_vars}\n{ab_assigns}\n{rest}"
        else:
            final_inner = f"{arg_bindings}\n{rest}"
    else:
        final_inner = rest

    return (
        f'  SynthDef(\\{c["id"]}, {{ |out=0, tempo={c["tempo"]}, amp=0.35, spread=0.5|\n'
        f'{SCLANG_SHIMS}'
        f'    var kofSig = {{\n{final_inner}\n    }}.value;\n'
        f'    kofSig = LeakDC.ar(kofSig);\n'
        f'    if(kofSig.isArray.not, {{ kofSig = [kofSig, kofSig] }});\n'
        f'    if(kofSig.size > 2, {{ kofSig = Splay.ar(kofSig, spread, amp) }}, {{ kofSig = kofSig * (amp * 2.0) }});\n'
        f'    Out.ar(out, kofSig.tanh);\n'
        f'  }}).writeDefFile("{{BATCH_OUT}}");\n'
    )


def collect_author_candidates(author: str, src_dir: Path, git_dates: dict[str, str], seen_ids: set[str]) -> list[dict]:
    if not src_dir.is_dir():
        print(f"[WARN] Source dir missing for {author}: {src_dir}")
        return []

    cands = []
    files = sorted(src_dir.glob("*.scd")) if author == "kof" else sorted(src_dir.rglob("*.scd"))
    default_year = {"kof": "2016", "alex": "2015", "joach": "2015"}.get(author, "2016")

    for p in files:
        txt = p.read_text(encoding="utf-8", errors="replace")
        if len(txt) < 100 or len(txt) > 14000:
            continue

        rel_from_sc = str(p.relative_to(SC_ROOT))
        date_str, year_str = parse_date_from_filename(rel_from_sc, p.name, git_dates, default_year)

        chosen = None
        if author == "kof":
            proxies = extract_all_proxies(txt, include_indexed=False)
            for pname, body in proxies:
                clean = strip_comments(body)
                if BANNED_RE.search(clean):
                    continue
                other_proxies = [x for x in re.findall(r"~([a-zA-Z_]\w*)", clean) if x != "tempo"]
                if other_proxies:
                    continue
                if not re.search(r"\.ar\b", clean):
                    continue
                chosen = ("kof_proxy", pname, body)
                break
        else:
            # Priority 1: continuous proxy / Ndef / {}.play (no doneAction:2, no .tr)
            blocks = []
            for pname, b in extract_all_proxies(txt, include_indexed=True):
                blocks.append(("proxy", pname, b))
            for pname, b in extract_all_ndefs(txt):
                blocks.append(("ndef", pname, b))
            for pname, b in extract_all_plays(txt):
                blocks.append(("play", pname, b))
            for pname, b in extract_all_synthdefs(txt):
                blocks.append(("synthdef", pname, b))

            # Pass 1: clean continuous blocks
            for kind, pname, body in blocks:
                if kind == "synthdef":
                    continue
                clean = strip_comments(body)
                if BANNED_RE.search(clean) or not re.search(r"\.ar\b", clean):
                    continue
                if re.search(r"doneAction\s*:\s*2\b", clean) or re.search(r"\\[a-zA-Z_]\w*\.tr\b", clean):
                    continue
                _, ok_tilde = rewrite_local_tilde_vars(body[1:-1])
                if not ok_tilde:
                    continue
                chosen = (kind, pname, body)
                break

            # Pass 2: triggered / enveloped proxies, Ndefs, and SynthDefs
            if not chosen:
                for kind, pname, body in blocks:
                    clean = strip_comments(body)
                    if BANNED_RE.search(clean) or not re.search(r"\.ar\b", clean):
                        continue
                    _, ok_tilde = rewrite_local_tilde_vars(body[1:-1])
                    if not ok_tilde:
                        continue
                    chosen = (kind, pname, body)
                    break

        if not chosen:
            continue

        kind, pname, body = chosen
        if author == "kof":
            m_ts = re.match(r"^(\d{9,10})_", p.name)
            if m_ts:
                base_id = sanitize_id(f"kof_{year_str}_{pname}_{m_ts.group(1)[-4:]}")
                label = f"~{pname}"
            else:
                stem = sanitize_id(p.stem)
                base_id = sanitize_id(f"kof_{stem}")
                label = f"{p.stem} (~{pname})" if stem.lower() != pname.lower() else p.stem
            web_fname = p.name
        else:
            stem_clean = sanitize_id(p.stem)
            base_id = sanitize_id(f"{author}_{stem_clean}")
            pretty_stem = re.sub(r"\s+", " ", p.stem).strip()
            if pname and pname != "play" and pname.lower() not in pretty_stem.lower():
                label = f"[{author}] {pretty_stem} (~{pname})"
            else:
                label = f"[{author}] {pretty_stem}"
            web_fname = f"{author}__{stem_clean}.scd"

        if base_id in seen_ids:
            base_id = sanitize_id(f"{base_id}_{year_str}")
        if base_id in seen_ids:
            idx = 2
            while sanitize_id(f"{base_id}_{idx}") in seen_ids:
                idx += 1
            base_id = sanitize_id(f"{base_id}_{idx}")
        seen_ids.add(base_id)

        cands.append({
            "id": base_id,
            "author": author,
            "kind": kind,
            "label": label,
            "proxy": pname,
            "file": web_fname,
            "orig_file": rel_from_sc,
            "path": p,
            "date": date_str,
            "year": year_str,
            "tempo": extract_tempo(txt),
            "body": body,
        })

    print(f"  [{author}] found {len(cands)} candidates in {src_dir}")
    return cands


def main():
    if not SRC_DIR.is_dir():
        print(f"ERROR: {SRC_DIR} not found", file=sys.stderr)
        return 1

    wasm_raw = load_wasm_bytes(WASM_PATH)
    print(f"Loaded {len(wasm_raw)} bytes from {WASM_PATH.name}", flush=True)
    git_dates = load_git_dates(SC_ROOT)

    seen_ids: set[str] = set()
    candidates: list[dict] = []
    candidates.extend(collect_author_candidates("kof", SRC_DIR, git_dates, seen_ids))
    candidates.extend(collect_author_candidates("alex", ALEX_DIR, git_dates, seen_ids))
    candidates.extend(collect_author_candidates("joach", JOACH_DIR, git_dates, seen_ids))
    print(f"Total standalone core-UGen candidates: {len(candidates)}")

    tdir = Path(tempfile.mkdtemp(prefix="sc_batch_"))
    batch_out = tdir / "defs"
    batch_out.mkdir()

    valid_cands = []
    for c in candidates:
        sc_block = prepare_inner_for_synthdef(c)
        if not sc_block:
            continue
        c["sc_block"] = sc_block.replace("{BATCH_OUT}", str(batch_out))
        valid_cands.append(c)

    chunk_size = 45
    chunks = [valid_cands[i : i + chunk_size] for i in range(0, len(valid_cands), chunk_size)]
    print(f"Compiling {len(valid_cands)} sketches in {len(chunks)} parallel chunks...", flush=True)

    def run_chunk(idx_chunk):
        idx, ch = idx_chunk
        cdir = tdir / f"c_{idx}"
        cdir.mkdir()
        lines = [
            "(",
            "var okCount = 0, failCount = 0;",
        ]
        for c in ch:
            def_name = c["id"]
            block = (
                f'try {{\n'
                f'{c["sc_block"]}'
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

    OUT_DEFS.mkdir(parents=True, exist_ok=True)
    WEB_DEFS.mkdir(parents=True, exist_ok=True)
    OUT_SKETCHES.mkdir(parents=True, exist_ok=True)
    WEB_SKETCHES.mkdir(parents=True, exist_ok=True)

    # Keep the 5 hand-tuned flagship sketches at the top
    flagship = [
        {"id": "kof_symbol",    "author": "kof", "label": "kof_symbol ★",    "proxy": "symbol",    "file": "1501119427_Jul27_Thu_kof17.scd", "date": "2017-07-27", "year": "2017", "tempo": 1.50, "spread": 0.50, "amp": 0.35, "featured": True},
        {"id": "kof_switch1",   "author": "kof", "label": "kof_switch1 ★",   "proxy": "switch1",   "file": "1500985784_Jul25_Tue_kof17.scd", "date": "2017-07-25", "year": "2017", "tempo": 1.00, "spread": 0.95, "amp": 0.35, "featured": True},
        {"id": "kof_jedna",     "author": "kof", "label": "kof_jedna ★",     "proxy": "jedna",     "file": "1501325628_Jul29_Sat_kof17.scd", "date": "2017-07-29", "year": "2017", "tempo": 4.00, "spread": 0.50, "amp": 0.35, "featured": True},
        {"id": "kof_primes",    "author": "kof", "label": "kof_primes ★",    "proxy": "primes",    "file": "1509803404_Nov04_Sat_kof17.scd", "date": "2017-11-04", "year": "2017", "tempo": 1.50, "spread": 0.50, "amp": 0.30, "featured": True},
        {"id": "kof_reseter50", "author": "kof", "label": "kof_reseter50 ★", "proxy": "reseter50", "file": "1514848789_Jan02_Tue_kof18.scd", "date": "2018-01-02", "year": "2018", "tempo": 1.05, "spread": 0.50, "amp": 0.30, "featured": True},
    ]
    flagship_ids = {f["id"] for f in flagship} | {"kof_dj_mixer"}
    flagship_files = {f["file"] for f in flagship} | {"kof_dj_mixer.scd"}

    for d in (OUT_DEFS, WEB_DEFS):
        for old in d.glob("*.scsyndef"):
            if old.stem not in flagship_ids:
                old.unlink()
    for d in (OUT_SKETCHES, WEB_SKETCHES):
        for old in d.glob("*.scd"):
            if old.name not in flagship_files:
                old.unlink()

    entries = []
    for f in flagship:
        dp = OUT_DEFS / f'{f["id"]}.scsyndef'
        if not dp.exists():
            continue
        data = dp.read_bytes()
        ugens = sorted(set(u for u in parse_scsyndef_ugens(data) if u not in {"Control", "BinaryOpUGen", "UnaryOpUGen", "MulAdd", "Out", "Sum3", "Sum4"}))
        f["bytes"] = len(data)
        f["ugens"] = ugens[:8]
        entries.append(f)

    unsupported_ugens: dict[str, int] = {}
    added_by_author = {"kof": 0, "alex": 0, "joach": 0}
    skipped_heavy = 0

    for c in valid_cands:
        if c["file"] in flagship_files:
            continue
        dp = batch_out / f'{c["id"]}.scsyndef'
        if not dp.exists():
            continue
        data = dp.read_bytes()
        if len(data) < 64 or len(data) > 65536:
            skipped_heavy += 1
            continue
        ugens = parse_scsyndef_ugens(data)
        if not ugens:
            continue
        missing = [u for u in set(ugens) if not ugen_in_wasm(u, wasm_raw)]
        if missing:
            for u in missing:
                unsupported_ugens[u] = unsupported_ugens.get(u, 0) + 1
            continue

        shutil.copyfile(dp, OUT_DEFS / f'{c["id"]}.scsyndef')
        shutil.copyfile(dp, WEB_DEFS / f'{c["id"]}.scsyndef')
        shutil.copyfile(c["path"], OUT_SKETCHES / c["file"])
        shutil.copyfile(c["path"], WEB_SKETCHES / c["file"])

        interesting = sorted(set(u for u in ugens if u not in {"Control", "BinaryOpUGen", "UnaryOpUGen", "MulAdd", "Out", "Sum3", "Sum4", "LeakDC", "Splay", "Pan2"}))
        entries.append({
            "id": c["id"],
            "author": c["author"],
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
        added_by_author[c["author"]] = added_by_author.get(c["author"], 0) + 1

    entries.sort(key=lambda e: (0 if e.get("featured") else 1, e["date"], e["author"], e["proxy"].lower()))
    total_bytes = sum(e["bytes"] for e in entries)
    years = sorted(set(e["year"] for e in entries))
    authors = {a: sum(1 for e in entries if e.get("author", "kof") == a) for a in ("kof", "alex", "joach")}

    catalog = {
        "name": "scsynth.wasm — Kof + Alex + Joach SuperCollider Text-Based Synthesis Archive",
        "license": "CC BY-SA 4.0",
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "count": len(entries),
        "authors": authors,
        "total_bytes": total_bytes,
        "years": years,
        "entries": entries,
    }
    WEB_CATALOG.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    shutil.rmtree(tdir, ignore_errors=True)

    print(f"VERIFIED CATALOG: {len(entries)} sketches (authors={authors}), total {total_bytes/1024:.1f} KB, years={years}")
    print(f"Skipped >64KB heavy graphs: {skipped_heavy}")
    if unsupported_ugens:
        top_miss = sorted(unsupported_ugens.items(), key=lambda kv: -kv[1])[:12]
        print("Filtered out due to UGens missing in clockwork-scsynth.wasm:", top_miss)
    return 0


if __name__ == "__main__":
    sys.exit(main())
