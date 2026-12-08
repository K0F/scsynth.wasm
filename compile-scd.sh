#!/usr/bin/env bash
# compile-scd.sh — headless sclang kompilátor .scd -> .scsyndef (bez bootu scsynth)
set -euo pipefail
SCRIPT="${1:-$(dirname "$0")/compile_demo.scd}"
CONF="$(mktemp /tmp/sclang_noboot.XXXXXX.yaml)"
trap 'rm -f "$CONF"' EXIT
cat > "$CONF" <<'YAML'
includePaths: []
excludePaths: []
postInlineWarnings: false
excludeDefaultPaths: false
YAML
# Spustí sclang bez interaktivního vstupu a s 25s limitem; uzavře fds pro čistý exit
timeout 25 env QT_QPA_PLATFORM=offscreen sclang -a -l "$CONF" "$SCRIPT" </dev/null
