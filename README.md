# Codex to claude-mem Bridge

Mirror visible Codex conversation turns into an existing local `claude-mem`
instance.

This repo does not include, copy, or publish your private `claude-mem` database,
Codex transcripts, API keys, or saved memories. It only installs a small local
bridge that reads Codex transcripts already on your machine and saves completed
turns through your own `claude-mem` API.

## What It Does

- Reads Codex transcript JSONL files from `~/.codex/sessions`.
- Extracts visible user prompts and final assistant answers.
- Skips system/developer/tool payloads, injected environment context, memory
  context blocks, and internal Codex approval-assessment prompts.
- Writes native `claude-mem` prompt and session-summary rows so the history UI
  can show Codex `PROMPT` and `SESSION SUMMARY` cards.
- Also saves each completed turn as a compatibility observation through:

```text
POST http://127.0.0.1:37777/api/memory/save
```

Saved prompt and session-summary rows show up in the normal `claude-mem` history
feed. Compatibility observations show up with titles like:

```text
Codex turn: ...
```

## Requirements

- macOS.
- Python 3 available as `python3`.
- Codex installed and writing transcripts under `~/.codex/sessions`.
- `claude-mem` installed and running locally with its viewer/API on
  `127.0.0.1:37777`.

## Quick Start

Clone the repo:

```bash
git clone https://github.com/jimmy2002916/codex-claude-mem-bridge.git
cd codex-claude-mem-bridge
```

Install and verify the bridge:

```bash
./install.sh
```

`install.sh` copies the bridge, installs the Codex hook, starts the watcher, and
runs verification automatically.

Send a new Codex message, wait for the Codex reply to finish, then refresh:

```text
http://localhost:37777/
```

Look for a `Codex turn: ...` observation.

## What Install Changes

The installer copies bridge files to:

```text
~/.codex/memories/claude-mem-bridge/
```

It adds a Codex Stop hook to:

```text
~/.codex/hooks.json
```

It installs and starts a macOS LaunchAgent:

```text
~/Library/LaunchAgents/com.codex.claude-mem-bridge-watcher.plist
```

The Stop hook is the primary path for future completed Codex turns. The watcher
also polls recent transcripts so the bridge can work when it is installed during
an already-running Codex session.

Install marks the current latest transcript position by default, so it does not
dump old Codex history into `claude-mem` immediately.

## Configuration

The bridge uses these defaults:

```text
CLAUDE_MEM_WORKER_HOST=127.0.0.1
CLAUDE_MEM_WORKER_PORT=37777
CLAUDE_MEM_PROJECT=Codex
CLAUDE_MEM_DB_PATH=~/.claude-mem/claude-mem.db
```

Set environment variables before running the bridge manually if your local
`claude-mem` API or database uses a different host, port, project name, or path.

Most users do not need to change anything.

## Optional Backfill

To import existing completed Codex transcript turns from `~/.codex/sessions`
as native prompt and session-summary cards, run:

```bash
./backfill.sh
```

Backfill asks for confirmation because it can create many Codex history cards.
It skips legacy manual observations.

## Troubleshooting

You can rerun verification at any time:

```bash
./verify.sh
```

Common results:

- `MISS bridge hook not installed`: run `./install.sh`.
- `WARN claude-mem API not reachable`: start or open `claude-mem`, then verify
  that `http://127.0.0.1:37777/api/health` works.
- No new Codex prompt/session-summary cards appear: send a fresh Codex message
  after install and wait for the assistant answer to finish. The first install
  intentionally skips old transcript content.

Bridge logs live here:

```text
~/.codex/memories/claude-mem-bridge/bridge.log
~/.codex/memories/claude-mem-bridge/watcher.log
```

## Uninstall

```bash
./uninstall.sh
```

This removes the Codex hook and LaunchAgent. It leaves bridge logs/state and
already-saved `claude-mem` observations untouched.

To remove the remaining bridge files after uninstall:

```bash
rm -rf ~/.codex/memories/claude-mem-bridge
```

## Privacy Notes

This bridge runs locally. It reads local Codex transcript files and posts the
selected visible turn text to your local `claude-mem` worker. It does not send
data to this GitHub repo or any remote service by itself.
