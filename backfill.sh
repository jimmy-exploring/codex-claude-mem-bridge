#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="$HOME/.codex/memories/claude-mem-bridge"
BRIDGE="$INSTALL_DIR/codex_to_claude_mem.py"

if [[ ! -x "$BRIDGE" ]]; then
  echo "ERROR: bridge not installed. Run ./install.sh first." >&2
  exit 1
fi

if [[ ! -d "$HOME/.codex/sessions" ]]; then
  echo "No ~/.codex/sessions directory found. Nothing to backfill."
  exit 0
fi

echo "This imports existing completed Codex turns from ~/.codex/sessions into native claude-mem history cards."
echo "It creates Codex prompt and session-summary cards, and skips legacy manual observations."
read -r -p "Continue? [y/N] " answer
case "$answer" in
  y|Y|yes|YES) ;;
  *) echo "Cancelled."; exit 0 ;;
esac

python3 - <<'PY' | while IFS= read -r transcript; do
from pathlib import Path

sessions = Path.home() / ".codex" / "sessions"
for path in sorted(sessions.glob("**/*.jsonl")):
    if path.is_file():
        print(path)
PY
  echo "Backfilling $transcript"
  python3 "$BRIDGE" --transcript "$transcript" --ignore-cursor --skip-observation < /dev/null
done

echo "Backfill complete. Refresh http://localhost:37777/."
