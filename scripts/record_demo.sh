#!/usr/bin/env bash
# Reproducible demo GIF script for AgentBoxx (uses throwaway folders only).
#
# Supports either:
#   - VHS (https://github.com/charmbracelet/vhs)
#   - asciinema + agg (https://asciinema.org, https://github.com/asciinema/agg)
#
# Usage:
#   ./scripts/record_demo.sh [output.gif]

set -euo pipefail

OUTPUT_GIF="${1:-demo.gif}"
DEMO_DIR="$(mktemp -d "${TMPDIR:-/tmp}/agentboxx-demo.XXXXXX")"
DATA_HOME="$(mktemp -d "${TMPDIR:-/tmp}/agentboxx-demo-data.XXXXXX")"
trap 'rm -rf "$DEMO_DIR" "$DATA_HOME"' EXIT

run_demo_commands() {
  export AGENTBOXX_HOME="$DATA_HOME"
  if ! command -v agentboxx >/dev/null 2>&1; then
    export PYTHONPATH="$(pwd)${PYTHONPATH:+:$PYTHONPATH}"
    AGENTBOXX="python3 -m agentboxx"
  else
    AGENTBOXX="agentboxx"
  fi

  echo "# 1. Create a throwaway project folder"
  mkdir -p "$DEMO_DIR/proj"
  echo "hello world" > "$DEMO_DIR/proj/README.md"
  cat "$DEMO_DIR/proj/README.md"

  echo ""
  echo "# 2. Run a destructive command inside the sandbox"
  $AGENTBOXX run "$DEMO_DIR/proj" -- /bin/sh -c 'rm -rf /workspace/* && echo "box wiped"'

  echo ""
  echo "# 3. Original file is completely untouched"
  cat "$DEMO_DIR/proj/README.md"

  echo ""
  echo "# 4. Make a real edit, review with diff, apply, then undo"
  $AGENTBOXX discard
  $AGENTBOXX run "$DEMO_DIR/proj" -- /bin/sh -c 'echo "hello agentboxx" > README.md'
  $AGENTBOXX diff
  $AGENTBOXX apply
  cat "$DEMO_DIR/proj/README.md"
  $AGENTBOXX undo
  cat "$DEMO_DIR/proj/README.md"
}

if [ "${1:-}" = "--run-inner" ]; then
  run_demo_commands
  exit 0
fi

if command -v vhs >/dev/null 2>&1; then
  TAPE="$(mktemp "${TMPDIR:-/tmp}/agentboxx-demo.XXXXXX.tape")"
  trap 'rm -f "$TAPE"; rm -rf "$DEMO_DIR" "$DATA_HOME"' EXIT
  cat > "$TAPE" <<EOF
Output "$OUTPUT_GIF"
Set FontSize 16
Set Width 960
Set Height 540
Type "bash scripts/record_demo.sh --run-inner"
Enter
Sleep 8s
EOF
  vhs "$TAPE"
  echo "Recorded $OUTPUT_GIF with VHS."
elif command -v asciinema >/dev/null 2>&1 && command -v agg >/dev/null 2>&1; then
  CAST="$(mktemp "${TMPDIR:-/tmp}/agentboxx-demo.XXXXXX.cast")"
  trap 'rm -f "$CAST"; rm -rf "$DEMO_DIR" "$DATA_HOME"' EXIT
  asciinema rec --overwrite --command "bash scripts/record_demo.sh --run-inner" "$CAST"
  agg "$CAST" "$OUTPUT_GIF"
  echo "Recorded $OUTPUT_GIF with asciinema + agg."
else
  cat <<'EOF'
No GIF recorder found (need either 'vhs' OR 'asciinema' + 'agg').

Install one of them:
  - VHS: https://github.com/charmbracelet/vhs
  - asciinema + agg: https://asciinema.org  &  https://github.com/asciinema/agg

You can still run the demo directly in your terminal with:
  bash scripts/record_demo.sh --run-inner
EOF
  exit 1
fi
