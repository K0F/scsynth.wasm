#!/usr/bin/env python3
"""
sc-compile-server.py — Ephemeral bubblewrap-sandboxed headless sclang -> .scsyndef daemon.
Zero external dependencies (Python 3 stdlib only).

Defense-in-depth layers:
  1. Static token/path pre-filter blocking OS/IO/network/reflection primitives.
  2. Every sclang invocation runs in an ephemeral bubblewrap (`bwrap --unshare-all`)
     empty-rootfs micro-container (no /home, no /etc, no network, PID 1 isolated,
     --cap-drop ALL, --new-session, --die-with-parent, read-only /usr only).
  3. Kernel rlimits (prlimit: 1 MB max output file, 20 s CPU cap) + 25 s wall timeout.
  4. Daemon itself runs under systemd PrivateNetwork=yes, ProtectSystem=strict,
     ProtectHome=yes, speaking only over a UNIX domain socket to Nginx.
  5. SHA-256 LRU cache + per-IP rate limiting + serialized single compile lock.

License: CC BY-SA 4.0 (Kryštof Pešek / kof)
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import hashlib
import json
import os
import re
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict, deque

UNIX_SOCKET = os.environ.get("SC_COMPILE_SOCKET", "")
HOST = os.environ.get("SC_COMPILE_HOST", "127.0.0.1")
PORT = int(os.environ.get("SC_COMPILE_PORT", "8791"))
USE_BWRAP = os.environ.get("SC_COMPILE_BWRAP", "1") != "0"
MAX_BODY_BYTES = 12 * 1024
COMPILE_TIMEOUT = 25
CACHE_MAX = 64
RATE_LIMIT_WINDOW = 60.0
RATE_LIMIT_MAX = 12

FORBIDDEN_RE = re.compile(
    r"\b("
    r"unixCmd|unixCmdGetStdOut|unixCmdGetStdOutLines|systemCmd|runInTerminal|"
    r"Pipe|File|PathName|FileReader|TabFileReader|CSVFileReader|SoundFile|"
    r"Process|thisProcess|Platform|Main|LanguageConfig|Archive|Quarks|Quark|"
    r"NetAddr|OSCFunc|OSCdef|MIDIFunc|MIDIdef|MIDIIn|MIDIOut|SerialPort|HID|"
    r"Server|ServerOptions|Score|Recorder|Buffer|DiskIn|DiskOut|VDiskIn|"
    r"executeFile|compileFile|loadPaths|loadRelative|interpret|interpretPrint|"
    r"perform|performList|performMsg|tryPerform|getenv|setenv|exit|reboot|"
    r"Document|Window|View|WebView|OpenObject"
    r")\b",
    re.I,
)
FORBIDDEN_PATH_RE = re.compile(r'["\']\s*(/etc/|/proc/|/sys/|/home/|/root/|/var/|~/)')

compile_lock = threading.Lock()
cache: "OrderedDict[str, tuple[str, bytes, int]]" = OrderedDict()
rate_buckets: dict[str, deque] = {}
rate_lock = threading.Lock()


def strip_comments(src: str) -> str:
    no_block = re.sub(r"/\*.*?\*/", " ", src, flags=re.S)
    return re.sub(r"//[^\n]*", " ", no_block)


def check_safety(src: str) -> str | None:
    if not src or not src.strip():
        return "Empty source code."
    if len(src.encode("utf-8")) > MAX_BODY_BYTES:
        return f"Source exceeds {MAX_BODY_BYTES} byte limit."
    cleaned = strip_comments(src)
    m = FORBIDDEN_RE.search(cleaned)
    if m:
        return f"Blocked token for sandbox safety: '{m.group(0)}' (core synthesis UGens only)."
    mp = FORBIDDEN_PATH_RE.search(cleaned)
    if mp:
        return f"Blocked filesystem path literal: '{mp.group(0)}'."
    return None


def _match_brace_block(src: str, start: int) -> str | None:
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


def extract_proxy_body(src: str) -> tuple[str, str]:
    cleaned = strip_comments(src)
    if re.search(r"\bSynthDef\s*\(", cleaned):
        return "synthdef", src

    for m in re.finditer(r"~([a-zA-Z_]\w*)(?:\s*\[\s*0\s*\])?\s*=\s*\{", src):
        pname = m.group(1)
        if pname in {"master", "tempo", "tick", "counter"}:
            continue
        blk = _match_brace_block(src, m.end() - 1)
        if blk:
            return "func", blk

    for m in re.finditer(r"\bNdef\s*\(\s*\\([a-zA-Z_]\w*)\s*,\s*\{", src):
        blk = _match_brace_block(src, m.end() - 1)
        if blk:
            return "func", blk

    s = src.strip()
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1].strip()
    if s.startswith("{") and "}" in s:
        blk = _match_brace_block(s, 0)
        if blk:
            return "func", blk
    return "raw", src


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
    s = re.sub(r"\bDWGReverb(?:C1C3|3Band)?\.ar\s*\(", "kofDWGRev.value(", inner)
    s = re.sub(r"\bNumChannels\.(?:ar|kr)\s*\(", "kofNumCh.value(", s)
    return s


def build_user_scd(src: str, def_name: str, out_dir_inside: str) -> str:
    mode, body = extract_proxy_body(src)

    if mode == "synthdef":
        patched = re.sub(
            r"SynthDef\s*\(\s*(\\[a-zA-Z0-9_]+|\"[^\"]+\"|'[^']+')",
            f"SynthDef(\\\\{def_name}",
            body,
            count=1,
        )
        patched = re.sub(
            r"\)\s*\.\s*(add|play|send|store|load|writeDefFile)\s*(\([^)]*\))?\s*;?",
            f").writeDefFile({json.dumps(out_dir_inside)});",
            patched,
        )
        if ".writeDefFile(" not in patched:
            patched = patched.rstrip().rstrip(";") + f".writeDefFile({json.dumps(out_dir_inside)});"
        patched = rewrite_compat_ugens(patched)
        return f"(\n{SCLANG_SHIMS}{patched}\n)\n"

    inner = body.strip()
    if inner.startswith("{") and inner.endswith("}"):
        inner = inner[1:-1]
    inner = re.sub(r"~tempo\.(?:kr|ar)\b", "tempo", inner)
    inner = re.sub(r"~tempo\b", "tempo", inner)
    inner = rewrite_compat_ugens(inner)
    has_out = bool(re.search(r"\bOut\s*\.\s*ar\b", strip_comments(inner)))

    if re.match(r"\s*(\||arg\b)", inner):
        fn_expr = "{" + inner + "}"
        if has_out:
            return f"(\n{SCLANG_SHIMS}SynthDef(\\{def_name}, {fn_expr}).writeDefFile({json.dumps(out_dir_inside)});\n)\n"
        return (
            f"(\nSynthDef(\\{def_name}, {{ |out=0, tempo=1.5, amp=0.35, spread=0.5|\n"
            f"{SCLANG_SHIMS}"
            f"    var kofFn = {fn_expr};\n"
            f"    var kofSig = kofFn.value(tempo, amp, spread);\n"
            f"    kofSig = LeakDC.ar(kofSig);\n"
            f"    if(kofSig.isArray.not, {{ kofSig = [kofSig, kofSig] }});\n"
            f"    if(kofSig.size > 2, {{ kofSig = Splay.ar(kofSig, spread, amp) }}, {{ kofSig = kofSig * (amp * 2.0) }});\n"
            f"    Out.ar(out, kofSig.tanh);\n"
            f"}}).writeDefFile({json.dumps(out_dir_inside)});\n)\n"
        )

    if has_out:
        return (
            f"(\nSynthDef(\\{def_name}, {{ |out=0, tempo=1.5, amp=0.35, spread=0.5|\n"
            f"{SCLANG_SHIMS}"
            f"{inner}\n"
            f"}}).writeDefFile({json.dumps(out_dir_inside)});\n)\n"
        )

    return (
        f"(\nSynthDef(\\{def_name}, {{ |out=0, tempo=1.5, amp=0.35, spread=0.5|\n"
        f"{SCLANG_SHIMS}"
        f"    var kofSig = {{\n{inner}\n    }}.value;\n"
        f"    kofSig = LeakDC.ar(kofSig);\n"
        f"    if(kofSig.isArray.not, {{ kofSig = [kofSig, kofSig] }});\n"
        f"    if(kofSig.size > 2, {{ kofSig = Splay.ar(kofSig, spread, amp) }}, {{ kofSig = kofSig * (amp * 2.0) }});\n"
        f"    Out.ar(out, kofSig.tanh);\n"
        f"}}).writeDefFile({json.dumps(out_dir_inside)});\n)\n"
    )


def build_runner_scd(user_path_inside: str) -> str:
    return (
        "(\n"
        f"var kofCompiled = thisProcess.interpreter.compileFile({json.dumps(user_path_inside)});\n"
        "if(kofCompiled.isNil) {\n"
        "    \"ERROR: SuperCollider syntax error in sketch\".postln;\n"
        "    1.exit;\n"
        "} {\n"
        "    try {\n"
        "        kofCompiled.value;\n"
        "        \"COMPILE_OK\".postln;\n"
        "        0.exit;\n"
        "    } { |err|\n"
        "        (\"ERROR: \" ++ err.errorString).postln;\n"
        "        1.exit;\n"
        "    };\n"
        "};\n"
        ")\n"
    )


def compile_scd(src: str) -> tuple[bool, dict]:
    if not src or not src.strip():
        return False, {"error": "Empty source code."}
    if len(src.encode("utf-8")) > MAX_BODY_BYTES:
        return False, {"error": f"Source exceeds {MAX_BODY_BYTES} byte limit."}
    mode, body = extract_proxy_body(src)
    err = check_safety(body)
    if err:
        return False, {"error": err}

    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
    def_name = f"kof_live_{digest}"

    with compile_lock:
        if digest in cache:
            cache.move_to_end(digest)
            name, data, ms = cache[digest]
            return True, {"name": name, "data": data, "ms": ms, "cached": True}

        t0 = time.monotonic()
        tdir = tempfile.mkdtemp(prefix="sc_bwrap_")
        try:
            out_dir_host = os.path.join(tdir, "out")
            os.makedirs(out_dir_host, exist_ok=True)
            out_dir_inside = "/work/out" if USE_BWRAP else out_dir_host
            user_scd_host = os.path.join(tdir, "user.scd")
            user_scd_inside = "/work/user.scd" if USE_BWRAP else user_scd_host
            scd_path_host = os.path.join(tdir, "build.scd")
            with open(user_scd_host, "w", encoding="utf-8") as f:
                f.write(build_user_scd(src, def_name, out_dir_inside))
            with open(scd_path_host, "w", encoding="utf-8") as f:
                f.write(build_runner_scd(user_scd_inside))

            if USE_BWRAP and shutil.which("bwrap"):
                cmd = [
                    "bwrap",
                    "--unshare-all",
                    "--die-with-parent",
                    "--new-session",
                    "--cap-drop", "ALL",
                    "--tmpfs", "/",
                    "--ro-bind", "/usr", "/usr",
                    "--symlink", "usr/lib", "/lib",
                    "--symlink", "usr/bin", "/bin",
                    "--proc", "/proc",
                    "--dev", "/dev",
                    "--tmpfs", "/tmp",
                    "--bind", tdir, "/work",
                    "--chdir", "/work",
                    "--clearenv",
                    "--setenv", "HOME", "/tmp",
                    "--setenv", "DISPLAY", "",
                    "--setenv", "QT_QPA_PLATFORM", "offscreen",
                    "--setenv", "PATH", "/usr/bin:/bin",
                    "--setenv", "LANG", "C.UTF-8",
                    "/usr/bin/prlimit", "--fsize=1048576", "--cpu=20",
                    "/usr/bin/sclang", "-u", "57198", "/work/build.scd",
                ]
                run_env = None
            else:
                cmd = ["/usr/bin/sclang", "-u", "57198", scd_path_host]
                run_env = {
                    "PATH": "/usr/local/bin:/usr/bin:/bin",
                    "HOME": tdir,
                    "DISPLAY": "",
                    "QT_QPA_PLATFORM": "offscreen",
                    "LANG": "C.UTF-8",
                }

            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=COMPILE_TIMEOUT,
                env=run_env,
            )
            ms = int((time.monotonic() - t0) * 1000)
            def_path = os.path.join(out_dir_host, f"{def_name}.scsyndef")
            if os.path.isfile(def_path) and os.path.getsize(def_path) > 16:
                with open(def_path, "rb") as f:
                    data = f.read()
                if not data.startswith(b"SCgf"):
                    return False, {"error": "Output is not a valid SCgf SynthDef."}
                cache[digest] = (def_name, data, ms)
                if len(cache) > CACHE_MAX:
                    cache.popitem(last=False)
                return True, {"name": def_name, "data": data, "ms": ms, "cached": False}

            combined = (proc.stdout + "\n" + proc.stderr).splitlines()
            errs = [
                ln for ln in combined
                if any(k in ln for k in ("ERROR:", "WARNING:", "syntax error", "Parse error", "Message '", "not understood", "bwrap:"))
            ]
            msg = "\n".join(errs[-12:]) if errs else "\n".join(combined[-12:])
            return False, {"error": msg or "sclang failed to emit .scsyndef", "ms": ms}
        except subprocess.TimeoutExpired as exc:
            out_s = (exc.stdout or b"").decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err_s = (exc.stderr or b"").decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            tail = "\n".join((out_s + "\n" + err_s).splitlines()[-6:])
            return False, {"error": f"sclang timed out ({COMPILE_TIMEOUT}s). {tail}"}
        finally:
            shutil.rmtree(tdir, ignore_errors=True)


def check_rate(ip: str) -> bool:
    now = time.monotonic()
    with rate_lock:
        dq = rate_buckets.setdefault(ip, deque())
        while dq and now - dq[0] > RATE_LIMIT_WINDOW:
            dq.popleft()
        if len(dq) >= RATE_LIMIT_MAX:
            return False
        dq.append(now)
        return True


class Handler(BaseHTTPRequestHandler):
    def address_string(self):
        return "unix"

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/") in ("", "/health", "/compile", "/sc/api/compile"):
            self._send_json(200, {
                "ok": True,
                "compiler": "sclang",
                "sandbox": "bwrap-empty-rootfs" if USE_BWRAP else "plain",
                "cache": len(cache),
            })
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        if self.path.rstrip("/") not in ("/compile", "/sc/api/compile"):
            self._send_json(404, {"error": "Not found"})
            return

        ip = self.headers.get("X-Real-IP") or (self.client_address[0] if self.client_address else "unix")
        if not check_rate(str(ip)):
            self._send_json(429, {"error": "Rate limit exceeded (max 12 compiles/min)."})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length"})
            return
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json(413, {"error": f"Payload must be 1..{MAX_BODY_BYTES} bytes"})
            return

        raw = self.rfile.read(length)
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/json" in ctype:
            try:
                src = json.loads(raw.decode("utf-8")).get("code", "")
            except Exception:
                self._send_json(400, {"error": "Malformed JSON payload"})
                return
        else:
            src = raw.decode("utf-8", errors="replace")

        ok, res = compile_scd(src)
        if not ok:
            self._send_json(422, {"ok": False, "error": res.get("error", "Compile failed"), "ms": res.get("ms", 0)})
            return

        data = res["data"]
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-SynthDef-Name", res["name"])
        self.send_header("X-Compile-Ms", str(res["ms"]))
        self.send_header("X-Cache", "HIT" if res["cached"] else "MISS")
        self.send_header("X-Sandbox", "bwrap" if USE_BWRAP else "plain")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


class ThreadingUnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def main():
    if UNIX_SOCKET:
        if os.path.exists(UNIX_SOCKET):
            os.unlink(UNIX_SOCKET)
        srv = ThreadingUnixHTTPServer(UNIX_SOCKET, Handler)
        os.chmod(UNIX_SOCKET, 0o660)
        print(f"sc-compile-server listening on unix:{UNIX_SOCKET} (bwrap={USE_BWRAP})", flush=True)
        srv.serve_forever()
    else:
        srv = socketserver.ThreadingMixIn
        class ThreadingTCPHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
            daemon_threads = True
        srv = ThreadingTCPHTTPServer((HOST, PORT), Handler)
        print(f"sc-compile-server listening on http://{HOST}:{PORT} (bwrap={USE_BWRAP})", flush=True)
        srv.serve_forever()


if __name__ == "__main__":
    main()
