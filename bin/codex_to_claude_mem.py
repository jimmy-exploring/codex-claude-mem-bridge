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
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 37777
DEFAULT_PROJECT = "Codex"
DEFAULT_DB_PATH = Path.home() / ".claude-mem" / "claude-mem.db"
BRIDGE_DIR = Path.home() / ".codex" / "memories" / "claude-mem-bridge"
STATE_PATH = BRIDGE_DIR / "state.json"
LOG_PATH = BRIDGE_DIR / "bridge.log"
MAX_OBSERVATION_CHARS = 60000
MAX_SUMMARY_FIELD_CHARS = 1400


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
    if stripped.startswith("<turn_aborted>"):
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


def epoch_ms(timestamp: str | None = None) -> int:
    if timestamp:
        try:
            normalized = timestamp.replace("Z", "+00:00")
            return int(datetime.fromisoformat(normalized).timestamp() * 1000)
        except ValueError:
            pass
    return int(time.time() * 1000)


def iso_from_epoch_ms(value: int) -> str:
    return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def compact(text: str, limit: int = MAX_SUMMARY_FIELD_CHARS) -> str:
    cleaned = re.sub(r"\s+", " ", text).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 3)].rstrip() + "..."


def first_paragraph(text: str, limit: int = MAX_SUMMARY_FIELD_CHARS) -> str:
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    return compact(paragraphs[0] if paragraphs else text, limit)


def turn_title(text: str, limit: int = 90) -> str:
    title = compact(text.replace("\n", " "), limit)
    return title or "Codex conversation turn"


def extract_next_steps(text: str) -> str:
    lines = [line.strip(" -*\t") for line in text.splitlines()]
    candidates = [
        line
        for line in lines
        if line
        and re.search(r"\b(next|follow[- ]?up|todo|remaining|verify|run|open|refresh|check)\b", line, re.IGNORECASE)
    ]
    if candidates:
        return compact("; ".join(candidates[:4]))
    return "No explicit next steps were identified in the final Codex answer."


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


def assign_prompt_numbers(messages: list[dict[str, Any]]) -> None:
    prompt_number = 0
    for message in messages:
        if message["role"] == "user":
            prompt_number += 1
        message["prompt_number"] = prompt_number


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
    first_text = (first_user or turn[0])["text"]
    title_text = turn_title(first_text)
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


def format_history_summary(turn: list[dict[str, Any]], transcript_path: Path, turn_id: str) -> dict[str, str]:
    user_message = next((m for m in turn if m["role"] == "user"), turn[0])
    assistant_messages = [m for m in turn if m["role"] == "assistant"]
    final_message = next((m for m in reversed(assistant_messages) if m.get("phase") == "final_answer"), None)
    if final_message is None and assistant_messages:
        final_message = assistant_messages[-1]

    progress_messages = [m for m in assistant_messages if m is not final_message]
    progress_text = " ".join(m["text"] for m in progress_messages[:4])
    final_text = final_message["text"] if final_message else ""

    return {
        "request": turn_title(user_message["text"], 120),
        "investigated": compact(progress_text)
        or "Codex processed the user prompt and generated a response from the available workspace context.",
        "learned": first_paragraph(final_text)
        or "The Codex answer is stored with this prompt for future recall.",
        "completed": compact(final_text)
        or "Codex completed the turn without a visible final-answer message.",
        "next_steps": extract_next_steps(final_text),
        "notes": compact(f"Generated by codex-claude-mem-bridge from transcript {transcript_path}. Turn id: {turn_id}", 500),
    }


def store_codex_history(
    db_path: Path,
    project: str,
    session_id: str,
    transcript_path: Path,
    turn: list[dict[str, Any]],
    turn_id: str,
) -> tuple[bool, str]:
    if not db_path.exists():
        return False, f"claude-mem database not found: {db_path}"

    user_message = next((m for m in turn if m["role"] == "user"), None)
    if user_message is None:
        return False, "turn has no user prompt"

    prompt_number = int(user_message.get("prompt_number") or 1)
    content_session_id = f"codex-{session_id}"
    memory_session_id = f"codex-memory-{session_id}"
    started_at_ms = epoch_ms(user_message.get("timestamp"))
    started_at = user_message.get("timestamp") or iso_from_epoch_ms(started_at_ms)
    summary_time_ms = epoch_ms(turn[-1].get("timestamp"))
    summary_time = turn[-1].get("timestamp") or iso_from_epoch_ms(summary_time_ms)
    summary = format_history_summary(turn, transcript_path, turn_id)

    try:
        with sqlite3.connect(db_path, timeout=5) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute(
                """
                INSERT OR IGNORE INTO sdk_sessions (
                  content_session_id, memory_session_id, project, user_prompt,
                  started_at, started_at_epoch, status, prompt_counter, custom_title
                )
                VALUES (?, ?, ?, ?, ?, ?, 'active', ?, 'Codex')
                """,
                (
                    content_session_id,
                    memory_session_id,
                    project,
                    user_message["text"],
                    started_at,
                    started_at_ms,
                    prompt_number,
                ),
            )
            conn.execute(
                """
                UPDATE sdk_sessions
                SET
                  project = ?,
                  prompt_counter = CASE
                    WHEN COALESCE(prompt_counter, 0) < ? THEN ?
                    ELSE prompt_counter
                  END,
                  custom_title = COALESCE(custom_title, 'Codex')
                WHERE content_session_id = ?
                """,
                (project, prompt_number, prompt_number, content_session_id),
            )

            existing_prompt = conn.execute(
                """
                SELECT id FROM user_prompts
                WHERE content_session_id = ? AND prompt_number = ?
                LIMIT 1
                """,
                (content_session_id, prompt_number),
            ).fetchone()
            if existing_prompt is None:
                conn.execute(
                    """
                    INSERT INTO user_prompts (
                      content_session_id, prompt_number, prompt_text,
                      created_at, created_at_epoch
                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (content_session_id, prompt_number, user_message["text"], started_at, started_at_ms),
                )

            existing_summary = conn.execute(
                """
                SELECT id FROM session_summaries
                WHERE memory_session_id = ? AND prompt_number = ? AND notes LIKE ?
                LIMIT 1
                """,
                (memory_session_id, prompt_number, f"%Turn id: {turn_id}%"),
            ).fetchone()
            if existing_summary is None:
                conn.execute(
                    """
                    INSERT INTO session_summaries (
                      memory_session_id, project, request, investigated, learned,
                      completed, next_steps, notes, prompt_number,
                      discovery_tokens, created_at, created_at_epoch
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        memory_session_id,
                        project,
                        summary["request"],
                        summary["investigated"],
                        summary["learned"],
                        summary["completed"],
                        summary["next_steps"],
                        summary["notes"],
                        prompt_number,
                        summary_time,
                        summary_time_ms,
                    ),
                )
        return True, f"stored prompt #{prompt_number} and session summary for {content_session_id}"
    except sqlite3.Error as exc:
        return False, f"sqlite error: {exc}"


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
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("CLAUDE_MEM_DB_PATH", DEFAULT_DB_PATH)))
    parser.add_argument("--state", type=Path, default=STATE_PATH)
    parser.add_argument("--transcript", type=Path, help="override transcript path for manual testing")
    parser.add_argument("--session-id", default="", help="override session id for manual testing")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--mark-current", action="store_true", help="record current transcript end without posting")
    parser.add_argument("--ignore-cursor", action="store_true", help="process visible transcript turns from the beginning")
    parser.add_argument("--allow-incomplete", action="store_true", help="post turns without a final assistant answer")
    parser.add_argument("--skip-history", action="store_true", help="skip native claude-mem prompt/session-summary rows")
    parser.add_argument("--skip-observation", action="store_true", help="skip legacy manual observation save")
    args = parser.parse_args()

    hook_input = read_hook_input()
    transcript_raw = str(args.transcript or hook_input.get("transcript_path") or "")
    if not transcript_raw:
        log("missing transcript_path")
        return 0

    transcript_path = Path(transcript_raw).expanduser()
    session_id = args.session_id or str(hook_input.get("session_id") or transcript_path.stem)
    state = load_json(args.state, {"transcripts": {}, "saved_turns": [], "saved_history_turns": []})
    transcripts = state.setdefault("transcripts", {})
    saved_turns = set(state.setdefault("saved_turns", []))
    saved_history_turns = set(state.setdefault("saved_history_turns", []))

    messages = extract_messages(transcript_path)
    if not messages:
        log(f"no visible messages in {transcript_path}")
        return 0
    assign_prompt_numbers(messages)

    transcript_key = str(transcript_path)
    last_line = 0 if args.ignore_cursor else int(transcripts.get(transcript_key, {}).get("last_line", 0))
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
    history_saved = 0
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
        title, text = format_turn(turn, transcript_path, session_id)
        observation_done = args.skip_observation or turn_id in saved_turns
        history_done = args.skip_history or turn_id in saved_history_turns

        if args.dry_run:
            print("---")
            print(title)
            print(text[:2000])
            if not args.skip_history:
                print("")
                print(f"[would write native claude-mem prompt/session summary to {args.db}]")
            posted += 1
            continue

        if not observation_done:
            ok, result = post_memory(args.host, args.port, args.project, title, text)
            if ok:
                saved_turns.add(turn_id)
                observation_done = True
                posted += 1
                log(f"saved observation {turn_id}: {title} -> {result[:300]}")
            else:
                failed += 1
                log(f"failed observation {turn_id}: {title} -> {result}")

        if not history_done:
            ok, result = store_codex_history(args.db.expanduser(), args.project, session_id, transcript_path, turn, turn_id)
            if ok:
                saved_history_turns.add(turn_id)
                history_done = True
                history_saved += 1
                log(f"saved native history {turn_id}: {result}")
            else:
                failed += 1
                log(f"failed native history {turn_id}: {result}")

        if observation_done and history_done:
            processed_lines.append(turn_max_line)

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
    state["saved_history_turns"] = list(saved_history_turns)[-1000:]
    save_json(args.state, state)
    log(
        f"complete posted={posted} history_saved={history_saved} failed={failed} "
        f"transcript={transcript_path} last_line={last_line} max_line={max_line}"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        log(f"unexpected error: {exc!r}")
        raise SystemExit(0)
