# Jarvis Operations

## Start Jarvis Without VS Code

Open Terminal and run:

```bash
cd /Users/gijs/ZaaAI
.venv/bin/python main.py
```

Fallback if the virtualenv command is not available:

```bash
cd /Users/gijs/ZaaAI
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
onthoud dat mijn testproject zaaai memory heet
wat weet je nog over zaaai memory
toon laatste 5 artefacten
toon alle user_notes
toon bron artifact#7
vergeet artifact#7
vergeet alles over zaaai memory
```

`vergeet alles over X` is safe preview only. It does not delete automatically; it lists exact source ids that can be deleted with `vergeet artifact#7`, `vergeet message#12`, or `vergeet tool_call#3`.

## Tests

Run the complete test suite:

```bash
cd /Users/gijs/ZaaAI
.venv/bin/pytest -q
```

Current expected result:

```text
30 passed
```

## MCP And Nightscout Operations

At a healthy startup Jarvis currently loads 59 MCP tools from six servers:

- 49 filesystem, fetch, Wikipedia, Chrome DevTools, and macOS tools
- 10 remote Nightscout tools

The Nightscout endpoints are:

```text
SSE:    http://100.117.181.117:8793/sse
Health: http://100.117.181.117:8793/health
```

Check production health from this Mac:

```bash
curl -s http://100.117.181.117:8793/health
ssh zaa@100.117.181.117 \
  'docker inspect glucosecgm-nightscout-mcp --format "health={{.State.Health.Status}} running={{.State.Running}}"'
```

Restart only the remote MCP service:

```bash
ssh zaa@100.117.181.117 \
  'cd "/Users/zaa/Documents/Glucose CGM" && docker compose -f docker-compose.nightscout.yml restart nightscout-mcp'
```

The SSE server accepts `/message?sessionId=...` and keeps a separate transport
per session, so multiple clients can connect without displacing one another.
Jarvis applies a ten-second initialization timeout to prevent an unhealthy
remote server from hanging startup.
