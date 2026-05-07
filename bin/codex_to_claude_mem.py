#!/usr/bin/env python3
"""Mirror Codex visible conversation turns into claude-mem.

Designed for Codex Stop hooks. Reads hook JSON from stdin, extracts newly
appended user/assistant text messages from the Codex JSONL transcript, and
stores the new visible turn(s) as manual claude-mem observations.

This intentionally avoids system/developer/tool payloads and skips injected
AGENTS/environment/memory context blocks so claude-mem contains what the user
expects to find: user prompts and assistant answers.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 37777
DEFAULT_PROJECT = "IdeaProjects"
BRIDGE_DIR = Path.home() / ".codex" / "memories" / "claude-mem-bridge"
STATE_PATH = BRIDGE_DIR / "state.json"
LOG_PATH = BRIDGE_DIR / "bridge.log"
MAX_OBSERVATION_CHARS = 60000


MEMORY_TAG_RE = re.compile(r"<(?:hindsight_memories|relevant_memories)>[\s\S]*?</(?:hindsight_memories|relevant_memories)>")
INTERNAL_USER_PROMPT_PREFIXES = (
    "The following is the Codex agent history whose request action you are assessing.",
    "The following is the Codex agent history added since your last approval assessment.",
)


def log(message: str) -> None:
    try:
        BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {message}\n")
    except Exception:
        pass


def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def read_hook_input() -> dict[str, Any]:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        log(f"invalid hook JSON: {exc}")
        return {}


def strip_memory_tags(text: str) -> str:
    return MEMORY_TAG_RE.sub("", text).strip()


def is_injected_context(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if stripped.startswith("# AGENTS.md instructions for ") and "<environment_context>" in stripped:
        return True
    if stripped.startswith("<environment_context>") and stripped.endswith("</environment_context>"):
        return True
    if any(stripped.startswith(prefix) for prefix in INTERNAL_USER_PROMPT_PREFIXES):
        return True
    return False


def block_text(block: dict[str, Any]) -> str:
    block_type = block.get("type")
    if block_type in {"input_text", "output_text", "text"}:
        return str(block.get("text") or "")
    if block_type in {"input_image", "image"}:
        return "[image attached]"
    return ""


def extract_messages(transcript_path: Path) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    try:
        handle = transcript_path.open("r", encoding="utf-8", errors="replace")
    except OSError as exc:
        log(f"cannot open transcript {transcript_path}: {exc}")
        return messages

    with handle:
        for line_no, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue

            if entry.get("type") != "response_item":
                continue
            payload = entry.get("payload")
            if not isinstance(payload, dict):
                continue
            if payload.get("type") != "message":
                continue
            role = payload.get("role")
            if role not in {"user", "assistant"}:
                continue

            parts: list[str] = []
            for block in payload.get("content") or []:
                if isinstance(block, dict):
                    text = block_text(block).strip()
                    if text:
                        parts.append(text)
            text = strip_memory_tags("\n".join(parts)).strip()
            if is_injected_context(text):
                continue
            if not text:
                continue

            messages.append(
                {
                    "line": line_no,
                    "timestamp": entry.get("timestamp") or "",
                    "role": role,
                    "text": text,
                    "phase": payload.get("phase") or "",
                }
            )
    return messages


def visible_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    turns: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for message in messages:
        if message["role"] == "user":
            if current:
                turns.append(current)
            current = [message]
        else:
            if not current:
                current = [message]
            else:
                current.append(message)
    if current:
        turns.append(current)
    return turns


def format_turn(turn: list[dict[str, Any]], transcript_path: Path, session_id: str) -> tuple[str, str]:
    first_user = next((m for m in turn if m["role"] == "user"), None)
    first_text = (first_user or turn[0])["text"].replace("\n", " ").strip()
    title_text = first_text[:90] + ("..." if len(first_text) > 90 else "")
    title = f"Codex turn: {title_text}" if title_text else "Codex visible conversation turn"

    lines = [
        "Codex visible conversation turn",
        f"Session: {session_id or 'unknown'}",
        f"Transcript: {transcript_path}",
        "",
    ]
    for message in turn:
        label = "User" if message["role"] == "user" else "Assistant"
        timestamp = f" ({message['timestamp']})" if message.get("timestamp") else ""
        lines.append(f"{label}{timestamp}:")
        lines.append(message["text"].strip())
        lines.append("")
    text = "\n".join(lines).strip()
    if len(text) > MAX_OBSERVATION_CHARS:
        text = text[:MAX_OBSERVATION_CHARS] + "\n\n[truncated by codex_to_claude_mem.py]"
    return title, text


def post_memory(host: str, port: int, project: str, title: str, text: str, timeout: float = 5.0) -> tuple[bool, str]:
    payload = json.dumps({"title": title, "text": text, "project": project}, ensure_ascii=False).encode("utf-8")
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(
            "POST",
            "/api/memory/save",
            body=payload,
            headers={"Content-Type": "application/json", "Content-Length": str(len(payload))},
        )
        response = conn.getresponse()
        body = response.read().decode("utf-8", "replace")
        if 200 <= response.status < 300:
            return True, body
        return False, f"HTTP {response.status}: {body[:500]}"
    except Exception as exc:
        return False, repr(exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass


def deterministic_id(turn: list[dict[str, Any]], transcript_path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(str(transcript_path).encode("utf-8"))
    for message in turn:
        digest.update(str(message.get("line", "")).encode("utf-8"))
        digest.update(message.get("role", "").encode("utf-8"))
        digest.update(message.get("text", "").encode("utf-8"))
    return digest.hexdigest()[:24]


def main() -> int:
    parser = argparse.ArgumentParser(description="Mirror Codex Stop-hook transcript turns into claude-mem")
    parser.add_argument("--host", default=os.environ.get("CLAUDE_MEM_WORKER_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(os.environ.get("CLAUDE_MEM_WORKER_PORT", DEFAULT_PORT)))
    parser.add_argument("--project", default=os.environ.get("CLAUDE_MEM_PROJECT", DEFAULT_PROJECT))
    parser.add_argument("--state", type=Path, default=STATE_PATH)
    parser.add_argument("--transcript", type=Path, help="override transcript path for manual testing")
    parser.add_argument("--session-id", default="", help="override session id for manual testing")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--mark-current", action="store_true", help="record current transcript end without posting")
    parser.add_argument("--allow-incomplete", action="store_true", help="post turns without a final assistant answer")
    args = parser.parse_args()

    hook_input = read_hook_input()
    transcript_raw = str(args.transcript or hook_input.get("transcript_path") or "")
    if not transcript_raw:
        log("missing transcript_path")
        return 0

    transcript_path = Path(transcript_raw).expanduser()
    session_id = args.session_id or str(hook_input.get("session_id") or transcript_path.stem)
    state = load_json(args.state, {"transcripts": {}, "saved_turns": []})
    transcripts = state.setdefault("transcripts", {})
    saved_turns = set(state.setdefault("saved_turns", []))

    messages = extract_messages(transcript_path)
    if not messages:
        log(f"no visible messages in {transcript_path}")
        return 0

    transcript_key = str(transcript_path)
    last_line = int(transcripts.get(transcript_key, {}).get("last_line", 0))
    max_line = max(int(m["line"]) for m in messages)

    if args.mark_current:
        transcripts[transcript_key] = {"last_line": max_line, "updated_at": time.time()}
        save_json(args.state, state)
        log(f"marked current transcript at line {max_line}: {transcript_path}")
        return 0

    new_messages = [m for m in messages if int(m["line"]) > last_line]
    if not new_messages:
        transcripts[transcript_key] = {"last_line": max_line, "updated_at": time.time()}
        save_json(args.state, state)
        log(f"no new visible messages after line {last_line}: {transcript_path}")
        return 0

    posted = 0
    failed = 0
    processed_lines: list[int] = []
    for turn in visible_turns(new_messages):
        if not any(message["role"] == "user" for message in turn):
            continue
        if not args.allow_incomplete and not any(
            message["role"] == "assistant" and message.get("phase") == "final_answer" for message in turn
        ):
            continue
        turn_max_line = max(int(message["line"]) for message in turn)
        turn_id = deterministic_id(turn, transcript_path)
        if turn_id in saved_turns:
            processed_lines.append(turn_max_line)
            continue
        title, text = format_turn(turn, transcript_path, session_id)
        if args.dry_run:
            print("---")
            print(title)
            print(text[:2000])
            posted += 1
            continue

        ok, result = post_memory(args.host, args.port, args.project, title, text)
        if ok:
            saved_turns.add(turn_id)
            processed_lines.append(turn_max_line)
            posted += 1
            log(f"saved turn {turn_id}: {title} -> {result[:300]}")
        else:
            failed += 1
            log(f"failed turn {turn_id}: {title} -> {result}")

    if args.dry_run:
        log(f"dry-run complete would_post={posted} transcript={transcript_path} last_line={last_line} max_line={max_line}")
        return 0

    if processed_lines:
        transcripts[transcript_key] = {"last_line": max(processed_lines), "updated_at": time.time()}
    else:
        # Keep last_line unchanged on complete failure or incomplete in-progress turns so the next hook retries.
        transcripts.setdefault(transcript_key, {"last_line": last_line, "updated_at": time.time()})

    # Bound state size.
    state["saved_turns"] = list(saved_turns)[-1000:]
    save_json(args.state, state)
    log(f"complete posted={posted} failed={failed} transcript={transcript_path} last_line={last_line} max_line={max_line}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        log(f"unexpected error: {exc!r}")
        raise SystemExit(0)
