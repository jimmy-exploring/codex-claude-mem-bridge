#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="$HOME/.codex/memories/claude-mem-bridge"
HOOKS_PATH="$HOME/.codex/hooks.json"
LAUNCH_LABEL="com.codex.claude-mem-bridge-watcher"

echo "== Files =="
for path in \
  "$INSTALL_DIR/codex_to_claude_mem.py" \
  "$INSTALL_DIR/watch_codex_to_claude_mem.py" \
  "$HOOKS_PATH" \
  "$HOME/Library/LaunchAgents/${LAUNCH_LABEL}.plist"; do
  if [[ -e "$path" ]]; then
    echo "OK  $path"
  else
    echo "MISS $path"
  fi
done

echo
echo "== Hook =="
python3 - <<'PY'
from pathlib import Path
p = Path.home() / ".codex" / "hooks.json"
if not p.exists():
    print("MISS hooks.json")
    raise SystemExit(1)
text = p.read_text(encoding="utf-8")
needle = ".codex/memories/claude-mem-bridge/codex_to_claude_mem.py"
print("OK bridge hook installed" if needle in text else "MISS bridge hook not installed")
PY

echo
echo "== LaunchAgent =="
if launchctl print "gui/$(id -u)/${LAUNCH_LABEL}" >/tmp/codex-claude-mem-verify-launchctl.txt 2>&1; then
  grep -E "state =|pid =|program =" /tmp/codex-claude-mem-verify-launchctl.txt || cat /tmp/codex-claude-mem-verify-launchctl.txt
else
  cat /tmp/codex-claude-mem-verify-launchctl.txt
fi

echo
echo "== claude-mem API =="
python3 - <<'PY'
import urllib.request
try:
    with urllib.request.urlopen("http://127.0.0.1:37777/api/health", timeout=3) as r:
        print(f"OK API health HTTP {r.status}")
except Exception as exc:
    print(f"WARN claude-mem API not reachable at 127.0.0.1:37777: {exc}")
    print("Start/open claude-mem on this laptop, then test again.")
PY

echo
echo "== Recent saved Codex turns =="
if [[ -f "$HOME/.claude-mem/claude-mem.db" ]] && command -v sqlite3 >/dev/null 2>&1; then
  sqlite3 "$HOME/.claude-mem/claude-mem.db" "SELECT id,title,created_at FROM observations WHERE title LIKE 'Codex turn:%' ORDER BY id DESC LIMIT 5;" || true
else
  echo "No readable ~/.claude-mem/claude-mem.db or sqlite3 unavailable. Use the claude-mem web UI instead."
fi

echo
echo "== Recent Codex prompt cards =="
if [[ -f "$HOME/.claude-mem/claude-mem.db" ]] && command -v sqlite3 >/dev/null 2>&1; then
  sqlite3 "$HOME/.claude-mem/claude-mem.db" "SELECT up.id, up.prompt_number, substr(up.prompt_text,1,90), up.created_at FROM user_prompts up WHERE up.content_session_id LIKE 'codex-%' ORDER BY up.id DESC LIMIT 5;" || true
else
  echo "No readable ~/.claude-mem/claude-mem.db or sqlite3 unavailable. Use the claude-mem web UI instead."
fi

echo
echo "== Recent Codex session summary cards =="
if [[ -f "$HOME/.claude-mem/claude-mem.db" ]] && command -v sqlite3 >/dev/null 2>&1; then
  sqlite3 "$HOME/.claude-mem/claude-mem.db" "SELECT id, prompt_number, request, created_at FROM session_summaries WHERE memory_session_id LIKE 'codex-memory-%' ORDER BY id DESC LIMIT 5;" || true
else
  echo "No readable ~/.claude-mem/claude-mem.db or sqlite3 unavailable. Use the claude-mem web UI instead."
fi
