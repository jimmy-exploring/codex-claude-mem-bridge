#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="$HOME/.codex/memories/claude-mem-bridge"
HOOKS_PATH="$HOME/.codex/hooks.json"
LAUNCH_LABEL="com.codex.claude-mem-bridge-watcher"
PLIST_PATH="$HOME/Library/LaunchAgents/${LAUNCH_LABEL}.plist"
PYTHON_BIN="$(command -v python3 || true)"

if [[ -z "$PYTHON_BIN" ]]; then
  echo "ERROR: python3 not found in PATH" >&2
  exit 1
fi

mkdir -p "$INSTALL_DIR" "$HOME/.codex" "$HOME/Library/LaunchAgents"
cp "$ROOT_DIR/bin/codex_to_claude_mem.py" "$INSTALL_DIR/codex_to_claude_mem.py"
cp "$ROOT_DIR/bin/watch_codex_to_claude_mem.py" "$INSTALL_DIR/watch_codex_to_claude_mem.py"
chmod +x "$INSTALL_DIR/codex_to_claude_mem.py" "$INSTALL_DIR/watch_codex_to_claude_mem.py"

"$PYTHON_BIN" - <<'PY'
from __future__ import annotations
import json
import os
from pathlib import Path

hooks_path = Path.home() / ".codex" / "hooks.json"
bridge = Path.home() / ".codex" / "memories" / "claude-mem-bridge" / "codex_to_claude_mem.py"
command = f'"{bridge}"'

if hooks_path.exists():
    try:
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"ERROR: invalid JSON in {hooks_path}: {exc}")
else:
    data = {"hooks": {}}

hooks = data.setdefault("hooks", {})
stop = hooks.setdefault("Stop", [])
if not stop:
    stop.append({"hooks": []})
if not isinstance(stop[0], dict):
    stop[0] = {"hooks": []}
if not isinstance(stop[0].get("hooks"), list):
    stop[0]["hooks"] = []

existing = [h.get("command") for group in stop if isinstance(group, dict) for h in group.get("hooks", []) if isinstance(h, dict)]
if command not in existing:
    stop[0]["hooks"].append({"type": "command", "command": command, "timeout": 10})

backup = hooks_path.with_suffix(".json.bak")
if hooks_path.exists() and not backup.exists():
    backup.write_text(hooks_path.read_text(encoding="utf-8"), encoding="utf-8")
hooks_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
print(f"Installed Codex Stop hook in {hooks_path}")
PY

# Mark the current transcript end so install does not dump old history by default.
LATEST_TRANSCRIPT=""
if [[ "${CODEX_CLAUDE_MEM_SKIP_MARK_CURRENT:-0}" != "1" ]]; then
  LATEST_TRANSCRIPT="$($PYTHON_BIN - <<'PY'
from pathlib import Path
sessions = Path.home() / ".codex" / "sessions"
paths = [] if not sessions.exists() else [p for p in sessions.glob("**/*.jsonl") if p.is_file()]
if paths:
    print(max(paths, key=lambda p: p.stat().st_mtime))
PY
)"
fi
if [[ -n "${LATEST_TRANSCRIPT:-}" ]]; then
  "$PYTHON_BIN" "$INSTALL_DIR/codex_to_claude_mem.py" --transcript "$LATEST_TRANSCRIPT" --mark-current || true
  echo "Marked current transcript end: $LATEST_TRANSCRIPT"
fi

cat > "$PLIST_PATH" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LAUNCH_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${INSTALL_DIR}/watch_codex_to_claude_mem.py</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${INSTALL_DIR}/watcher.stdout.log</string>
  <key>StandardErrorPath</key>
  <string>${INSTALL_DIR}/watcher.stderr.log</string>
</dict>
</plist>
PLIST

plutil -lint "$PLIST_PATH"
launchctl bootout "gui/$(id -u)/$LAUNCH_LABEL" >/dev/null 2>&1 || true
launchctl bootout "gui/$(id -u)" "$PLIST_PATH" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
launchctl kickstart -k "gui/$(id -u)/$LAUNCH_LABEL"

echo "Installed LaunchAgent: $PLIST_PATH"
echo "Installed bridge files: $INSTALL_DIR"

if [[ "${CODEX_CLAUDE_MEM_SKIP_VERIFY:-0}" != "1" ]]; then
  echo
  echo "Running verification..."
  "$ROOT_DIR/verify.sh"
fi

echo
echo "Done. Send a Codex test message, wait for the reply to finish, then refresh http://localhost:37777/."
