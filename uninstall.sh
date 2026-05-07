#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="$HOME/.codex/memories/claude-mem-bridge"
HOOKS_PATH="$HOME/.codex/hooks.json"
LAUNCH_LABEL="com.codex.claude-mem-bridge-watcher"
PLIST_PATH="$HOME/Library/LaunchAgents/${LAUNCH_LABEL}.plist"

launchctl bootout "gui/$(id -u)" "$LAUNCH_LABEL" >/dev/null 2>&1 || true
rm -f "$PLIST_PATH"

python3 - <<'PY'
from __future__ import annotations
import json
from pathlib import Path

hooks_path = Path.home() / ".codex" / "hooks.json"
needle = ".codex/memories/claude-mem-bridge/codex_to_claude_mem.py"
if not hooks_path.exists():
    raise SystemExit(0)
try:
    data = json.loads(hooks_path.read_text(encoding="utf-8"))
except json.JSONDecodeError:
    raise SystemExit(f"ERROR: invalid JSON in {hooks_path}; remove hook manually")

changed = False
for group in data.get("hooks", {}).get("Stop", []):
    if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
        continue
    old = group["hooks"]
    new = [h for h in old if not (isinstance(h, dict) and needle in str(h.get("command", "")))]
    if len(new) != len(old):
        group["hooks"] = new
        changed = True
if changed:
    hooks_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"Removed bridge hook from {hooks_path}")
else:
    print("Bridge hook was not present")
PY

echo "LaunchAgent removed."
echo "Bridge files remain at $INSTALL_DIR for logs/state. Remove them manually if desired:"
echo "  rm -rf '$INSTALL_DIR'"
echo "Already-saved claude-mem observations are untouched."
