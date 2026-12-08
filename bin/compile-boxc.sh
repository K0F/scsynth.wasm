#!/usr/bin/env bash
# compile-boxc.sh — compile .scd -> binary .scsyndef via headless sclang
# Works both locally and remotely on boxC (Raspberry Pi 4 aarch64, ~5s).
#
# Usage:
#   ./bin/compile-boxc.sh                       # compile locally into ./synthdefs & ./web/synthdefs
#   ./bin/compile-boxc.sh --remote boxC         # compile directly on boxC and fetch .scsyndef back
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT/compile_all.scd"
OUT_LOCAL="$ROOT/synthdefs"
WEB_OUT="$ROOT/web/synthdefs"

mkdir -p "$OUT_LOCAL" "$WEB_OUT"

if [ "${1:-}" = "--remote" ]; then
  HOST="${2:-boxC}"
  echo "[compile-boxc] compiling via headless sclang on $HOST..."
  RDIR="/tmp/scsynth_wasm_build_$$"
  ssh "$HOST" "mkdir -p '$RDIR/out'"
  scp -q "$SCRIPT" "$HOST:$RDIR/compile_all.scd"
  ssh "$HOST" "HOME='$RDIR' OUT_DIR='$RDIR/out' DISPLAY= QT_QPA_PLATFORM=offscreen timeout 45 sclang -u 57199 '$RDIR/compile_all.scd' </dev/null"
  scp -q "$HOST:$RDIR/out/*.scsyndef" "$OUT_LOCAL/"
  ssh "$HOST" "rm -rf '$RDIR'"
else
  echo "[compile-boxc] compiling via local headless sclang..."
  TDIR="$(mktemp -d /tmp/scsynth_wasm_local.XXXXXX)"
  trap 'rm -rf "$TDIR"' EXIT
  HOME="$TDIR" OUT_DIR="$OUT_LOCAL" DISPLAY= QT_QPA_PLATFORM=offscreen timeout 45 sclang -u 57199 "$SCRIPT" </dev/null
fi

cp -f "$OUT_LOCAL"/*.scsyndef "$WEB_OUT/"
ls -lh "$OUT_LOCAL"/*.scsyndef
