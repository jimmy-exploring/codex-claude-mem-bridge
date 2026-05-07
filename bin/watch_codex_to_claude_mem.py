#!/usr/bin/env python3
"""Poll Codex transcripts and mirror completed turns into claude-mem.

This covers the current Codex process when hooks were installed mid-session and
not reloaded yet. The Stop hook remains the primary future path.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import time

BRIDGE = Path.home() / ".codex" / "memories" / "claude-mem-bridge" / "codex_to_claude_mem.py"
SESSIONS = Path.home() / ".codex" / "sessions"
LOG = Path.home() / ".codex" / "memories" / "claude-mem-bridge" / "watcher.log"
INTERVAL_SECONDS = 2
RECENT_TRANSCRIPTS = 3


def log(message: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {message}\n")


def recent_transcripts() -> list[Path]:
    if not SESSIONS.exists():
        return []
    paths = [p for p in SESSIONS.glob("**/*.jsonl") if p.is_file()]
    return sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)[:RECENT_TRANSCRIPTS]


def run_once() -> None:
    for transcript in recent_transcripts():
        try:
            subprocess.run([str(BRIDGE), "--transcript", str(transcript)], timeout=20, check=False)
        except Exception as exc:
            log(f"bridge failed for {transcript}: {exc!r}")


def main() -> int:
    log(f"watcher started pid={Path('/dev/null') and __import__('os').getpid()}")
    while True:
        run_once()
        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        log("watcher stopped")
        raise SystemExit(0)
    except Exception as exc:
        log(f"watcher crashed: {exc!r}")
        raise SystemExit(1)
