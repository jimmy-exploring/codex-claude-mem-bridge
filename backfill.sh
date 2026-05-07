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

echo "This imports existing completed Codex turns from ~/.codex/sessions into claude-mem."
echo "It may create many 'Codex turn: ...' observations."
read -r -p "Continue? [y/N] " answer
case "$answer" in
  y|Y|yes|YES) ;;
  *) echo "Cancelled."; exit 0 ;;
esac

find "$HOME/.codex/sessions" -name '*.jsonl' -type f -print0 \
  | sort -z \
  | while IFS= read -r -d '' transcript; do
      echo "Backfilling $transcript"
      python3 "$BRIDGE" --transcript "$transcript" --allow-incomplete
    done

echo "Backfill complete. Refresh http://localhost:37777/."
