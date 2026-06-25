# Jarvis Operations

## Start Jarvis Without VS Code

Open Terminal and run:

```bash
cd /Users/zaa/Mark-XLVI
.venv/bin/python main.py
```

Fallback if the virtualenv command is not available:

```bash
cd /Users/zaa/Mark-XLVI
uv run python main.py
```

This starts Jarvis outside VS Code/Codex. Closing VS Code then no longer stops or owns the Jarvis process.

## Check Whether Jarvis Is Still Running

```bash
pgrep -af "python|main.py|Jarvis|uvicorn|mcp|ollama"
```

For CPU usage:

```bash
ps aux | sort -nrk 3 | head -n 30
```

If Jarvis is off, there should be no `python ... main.py` process. `ollama serve` may still be running separately; that is normal and usually idle unless used.

## CPU Notes

Recent high CPU was not caused by Jarvis. The top processes were macOS `StorageManagementService`, VS Code renderer/GPU processes, `WindowServer`, `ContinuityCaptureAgent`, and `Stats.app`.

`StorageManagementService` is an Apple storage-analysis process used by System Settings storage views and background storage categorization. It can spike after file changes or when storage analysis runs.

Practical checks:

- Close VS Code if Jarvis is being started from Terminal.
- Close System Settings if the Storage page is open.
- Stop Stats.app temporarily if it is consuming CPU.
- Let `StorageManagementService` finish unless it stays high for a long time.

## Persistent Memory And Transcript Storage

Jarvis stores persistent memory in:

```text
memory/jarvis_memory.db
```

Important tables:

- `sessions`
- `messages`
- `tool_calls`
- `artifacts`
- `memory_fts`

YouTube transcript behavior:

- Transcript files may still be exported to Desktop.
- The Desktop path is only metadata/reference.
- The full transcript text is stored in SQLite in `artifacts.content`.
- Jarvis answers follow-up transcript questions from SQLite, not by reading Desktop through MCP.

This avoids failures such as:

```text
Access denied - path outside allowed directories: /Users/zaa/Desktop/...
```

## Memory Commands

Examples:

```text
onthoud dat mijn testproject mark memory heet
wat weet je nog over mark memory
toon laatste 5 artefacten
toon alle user_notes
toon bron artifact#7
vergeet artifact#7
vergeet alles over mark memory
```

`vergeet alles over X` is safe preview only. It does not delete automatically; it lists exact source ids that can be deleted with `vergeet artifact#7`, `vergeet message#12`, or `vergeet tool_call#3`.

## Tests

Run memory tests:

```bash
cd /Users/zaa/Mark-XLVI
uv run --no-sync pytest tests/test_memory_store.py tests/test_memory_commands.py
```

Current expected result:

```text
7 passed
```

