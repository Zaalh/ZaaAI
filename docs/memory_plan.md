# Jarvis Persistent Memory Plan

Operational usage, terminal startup, CPU checks, and memory commands are documented in [operations.md](operations.md).

## Goal

Give Jarvis reliable memory across restarts without letting noisy or stale memories degrade behavior.

The first version should preserve source data and make recall auditable. Interpretation, summarization, and embeddings come later.

## MVP Scope

### Phase 1: Persistent Event Log

Add a local SQLite database at `memory/jarvis_memory.db`.

Tables:

- `sessions`
- `messages`
- `tool_calls`
- `artifacts`

Store:

- User messages
- Assistant replies
- Tool calls
- Tool results
- Artifacts with kind, URL/path/title/summary, created time
- Artifact content when needed, e.g. full YouTube transcript text
- YouTube transcripts as one artifact type, not the whole memory design

Do not add automatic fact extraction yet.

### Phase 2: Artifact Recall

Make artifact memory reliable first.

When Jarvis creates or uses an artifact:

- Save file path or URL
- Save full content in SQLite when later access should not depend on filesystem permissions
- Save type/kind, e.g. YouTube transcript, browser page, uploaded file, generated report
- Save title/name if available
- Save short summary if available
- Link artifact to current session

Target behavior:

- "Go back to that video"
- "What was the Van Dissel video about?"
- "Open the last YouTube transcript"
- "Continue talking about the previous transcript"
- "What file did we just work on?"
- "What did we do with the browser earlier?"

These should work after restart.

### Phase 3: FTS5 Retrieval

Use SQLite FTS5 over:

- User messages
- Assistant messages
- Tool results
- Artifact metadata
- Transcript summaries

Do not inject full transcripts by default. Retrieve compact snippets and artifact references.

### Phase 4: Prompt Integration

At prompt build time:

- Retrieve a small set of relevant memory snippets for the current query
- Include source labels such as session time, artifact path, or URL
- Keep a strict character/token budget

Memory should be read-only context at this stage. It should not silently drive tool actions without confirmation.

### Phase 5: Explicit Memory Commands

Support commands:

- "What do you remember about X?"
- "What did I say last time about X?"
- "Remember this"
- "Show memory sources"
- "Forget X"

Implemented for text mode:

- "wat weet je nog over X"
- "wat herinner je je over X"
- "zoek in je geheugen naar X"
- "toon geheugen over X"
- "toon bronnen"
- "onthoud dat X"
- "toon laatste 10 artefacten"
- "toon alle user_notes"
- "toon bron artifact#7"
- "vergeet artifact#7"
- "vergeet alles over X" as safe preview with exact source ids

Still pending:

- Earlier pre-model interception for raw Live audio, if the audio stack is changed

Forgetting starts with exact records or artifact IDs. Semantic forget requests only show candidates and do not delete automatically.

## Not In MVP

- Embeddings
- Vector database
- Automatic fact extraction
- Background summarizer
- Complex semantic forgetting
- Full transcript semantic search

## Design Principles

- Store source data first.
- Derived summaries can be regenerated.
- Every recalled memory should have a source.
- Preserve episodic context: session, timestamp, participants, tool/action, URL/path.
- Prefer SQLite + FTS5 before embeddings.
- Keep prompt injection small and relevant.
- Avoid allowing memory to override fresh user instructions.
- Retrieval must be context-aware, not only keyword/similarity based.
- When uncertain, show the source and say memory confidence is low instead of guessing.

## Implementation Order

1. Add `memory/memory_store.py` with schema creation and insert helpers. Done.
2. Wire message logging into text and voice paths. Done.
3. Wire tool call/result logging into `_execute_tool`. Done.
4. Register YouTube transcript artifacts after `transcribe`. Done.
5. Add source-aware artifact recall for "last video", "previous transcript", and named topics. Partial: latest artifact and latest YouTube transcript recall are implemented.
6. Add FTS5 search helper. Done.
7. Add source-aware FTS retrieval with record metadata. Done.
8. Add minimal memory retrieval to text prompt. Partial: recent context and source-aware FTS snippets are injected.
9. Add minimal memory retrieval to Gemini Live prompt. Partial: recent context is injected.
10. Add explicit "what do you remember about X" and source display commands. Done for text mode.
11. Add explicit "remember that X" note capture. Done for text mode.
12. Add exact source display commands such as "toon bron artifact#7". Done for text mode.
13. Add exact source deletion commands such as "vergeet artifact#7". Done for text mode.
14. Intercept explicit memory commands in Gemini text mode. Done.
15. Handle explicit memory commands from Live input transcripts and speak the local memory answer. Done.
16. Add source list/browser commands. Done.
17. Register generic browser/file artifacts from tool calls. Done.
18. Add tests for insert, search, artifact recall, explicit notes, delete, and list browsing. Done.
19. Add command-level tests for explicit notes, recall, source display, exact delete, safe forget preview, list browsing, and voice speak responses. Done.

## Retrieval Rules

Memory retrieval should rank by:

- Explicit match to current topic or entity
- Recent session/context continuity
- Artifact type requested by the user
- Exact URL/path/title matches
- Source confidence

Avoid retrieving old memories just because they share common words. For example, a generic "corona" memory should not override a current YouTube transcript about a specific witness.

## Schema Notes

Minimum useful columns:

- `sessions`: `id`, `started_at`, `ended_at`, `summary`
- `messages`: `id`, `session_id`, `role`, `content`, `created_at`
- `tool_calls`: `id`, `session_id`, `name`, `args_json`, `result_text`, `created_at`
- `artifacts`: `id`, `session_id`, `kind`, `title`, `url`, `path`, `summary`, `created_at`
- `artifacts.content`: full text for important local artifacts such as transcripts; path is reference/export metadata
- `memory_links`: `source_type`, `source_id`, `target_type`, `target_id`, `relation`

Use FTS5 virtual tables for searchable text, but keep normalized source tables as ground truth.

## Acceptance Tests

- After restart, Jarvis can find the last YouTube transcript artifact.
- After restart, "what did we say about Van Dissel?" retrieves relevant prior context.
- Jarvis can show the source URL/path for a recalled video memory.
- No full transcript is injected unless explicitly requested.
- If no relevant memory is found, Jarvis says so instead of guessing.
- If two YouTube transcripts discuss corona, Jarvis selects the one matching the named witness or last active video.
- If memory retrieval returns weak matches only, Jarvis asks a clarifying question.

## Research Check

Recent memory work supports this phased approach:

- Preserve episodic source context, because detached memory fragments can collapse different situations into one misleading recall.
- Keep raw episodes/artifacts as ground truth and treat summaries as derived data.
- Combine retrieval with source/context validation; do not rely only on semantic similarity.
- Local-first SQLite/FTS-style retrieval is a reasonable first layer before embeddings.
