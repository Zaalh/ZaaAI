from __future__ import annotations

import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
DB_PATH = BASE_DIR / "memory" / "jarvis_memory.db"
_lock = Lock()
FTS_CONTENT_LIMIT = 12000


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    with _lock, _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                summary TEXT
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(session_id) REFERENCES sessions(id)
            );

            CREATE TABLE IF NOT EXISTS tool_calls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER,
                name TEXT NOT NULL,
                args_json TEXT,
                result_text TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(session_id) REFERENCES sessions(id)
            );

            CREATE TABLE IF NOT EXISTS artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER,
                kind TEXT NOT NULL,
                title TEXT,
                url TEXT,
                path TEXT,
                summary TEXT,
                content TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(session_id) REFERENCES sessions(id)
            );

            CREATE TABLE IF NOT EXISTS memory_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_type TEXT NOT NULL,
                source_id INTEGER NOT NULL,
                target_type TEXT NOT NULL,
                target_id INTEGER NOT NULL,
                relation TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                source_type,
                source_id UNINDEXED,
                content,
                tokenize = 'unicode61'
            );
            """
        )
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(artifacts)").fetchall()
        }
        if "content" not in columns:
            conn.execute("ALTER TABLE artifacts ADD COLUMN content TEXT")


def start_session() -> int | None:
    try:
        init_db()
        with _lock, _connect() as conn:
            cur = conn.execute(
                "INSERT INTO sessions (started_at) VALUES (?)",
                (_now(),),
            )
            return int(cur.lastrowid)
    except Exception as e:
        print(f"[MemoryStore] start_session failed: {e}")
        return None


def end_session(session_id: int | None, summary: str | None = None) -> None:
    if not session_id:
        return
    try:
        with _lock, _connect() as conn:
            conn.execute(
                "UPDATE sessions SET ended_at = ?, summary = COALESCE(?, summary) WHERE id = ?",
                (_now(), summary, session_id),
            )
    except Exception as e:
        print(f"[MemoryStore] end_session failed: {e}")


def _insert_fts(conn: sqlite3.Connection, source_type: str, source_id: int, content: str) -> None:
    if content.strip():
        content = content[:FTS_CONTENT_LIMIT]
        conn.execute(
            "INSERT INTO memory_fts (source_type, source_id, content) VALUES (?, ?, ?)",
            (source_type, source_id, content),
        )


def _fts_query(query: str) -> str:
    tokens = re.findall(r"[\w]+", query or "", flags=re.UNICODE)
    safe_tokens = [token.replace('"', "") for token in tokens if len(token) >= 3]
    return " OR ".join(f'"{token}"' for token in safe_tokens)


def _artifact_fts_text(
    kind: str,
    title: str | None,
    url: str | None,
    path: str | None,
    summary: str | None,
    content: str | None,
) -> str:
    searchable_content = ""
    if content:
        searchable_content = content[:FTS_CONTENT_LIMIT]
    return "\n".join(v for v in (kind, title, url, path, summary, searchable_content) if v)


def add_message(session_id: int | None, role: str, content: str) -> int | None:
    content = (content or "").strip()
    if not content:
        return None
    try:
        init_db()
        with _lock, _connect() as conn:
            cur = conn.execute(
                "INSERT INTO messages (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                (session_id, role, content, _now()),
            )
            message_id = int(cur.lastrowid)
            _insert_fts(conn, "message", message_id, f"{role}: {content}")
            return message_id
    except Exception as e:
        print(f"[MemoryStore] add_message failed: {e}")
        return None


def add_tool_call(
    session_id: int | None,
    name: str,
    args: dict[str, Any] | None,
    result: str | None,
) -> int | None:
    try:
        init_db()
        args_json = json.dumps(args or {}, ensure_ascii=False, sort_keys=True)
        result_text = (result or "").strip()
        with _lock, _connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO tool_calls (session_id, name, args_json, result_text, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, name, args_json, result_text, _now()),
            )
            call_id = int(cur.lastrowid)
            _insert_fts(conn, "tool_call", call_id, f"{name} {args_json} {result_text}")
            return call_id
    except Exception as e:
        print(f"[MemoryStore] add_tool_call failed: {e}")
        return None


def add_artifact(
    session_id: int | None,
    kind: str,
    title: str | None = None,
    url: str | None = None,
    path: str | None = None,
    summary: str | None = None,
    content: str | None = None,
) -> int | None:
    try:
        init_db()
        with _lock, _connect() as conn:
            if path:
                existing = conn.execute(
                    "SELECT id FROM artifacts WHERE kind = ? AND path = ? ORDER BY id DESC LIMIT 1",
                    (kind, path),
                ).fetchone()
                if existing:
                    artifact_id = int(existing["id"])
                    conn.execute(
                        """
                        UPDATE artifacts
                        SET title = COALESCE(?, title),
                            url = COALESCE(?, url),
                            summary = COALESCE(?, summary),
                            content = COALESCE(?, content)
                        WHERE id = ?
                        """,
                        (title, url, summary, content, artifact_id),
                    )
                    text = _artifact_fts_text(kind, title, url, path, summary, content)
                    conn.execute(
                        "DELETE FROM memory_fts WHERE source_type = ? AND source_id = ?",
                        ("artifact", artifact_id),
                    )
                    _insert_fts(conn, "artifact", artifact_id, text)
                    return artifact_id
            cur = conn.execute(
                """
                INSERT INTO artifacts (session_id, kind, title, url, path, summary, content, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (session_id, kind, title, url, path, summary, content, _now()),
            )
            artifact_id = int(cur.lastrowid)
            text = _artifact_fts_text(kind, title, url, path, summary, content)
            _insert_fts(conn, "artifact", artifact_id, text)
            return artifact_id
    except Exception as e:
        print(f"[MemoryStore] add_artifact failed: {e}")
        return None


def latest_artifact(kind: str | None = None) -> dict[str, Any] | None:
    try:
        init_db()
        query = "SELECT * FROM artifacts"
        params: list[Any] = []
        if kind:
            query += " WHERE kind = ?"
            params.append(kind)
        query += " ORDER BY datetime(created_at) DESC, id DESC LIMIT 1"
        with _lock, _connect() as conn:
            row = conn.execute(query, params).fetchone()
            return dict(row) if row else None
    except Exception as e:
        print(f"[MemoryStore] latest_artifact failed: {e}")
        return None


def list_sources(source_type: str | None = None, kind: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or 10), 50))
    try:
        init_db()
        with _lock, _connect() as conn:
            if source_type == "message":
                rows = conn.execute(
                    """
                    SELECT *, 'message' AS source_type, id AS source_id
                    FROM messages
                    ORDER BY datetime(created_at) DESC, id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            elif source_type == "tool_call":
                rows = conn.execute(
                    """
                    SELECT *, 'tool_call' AS source_type, id AS source_id
                    FROM tool_calls
                    ORDER BY datetime(created_at) DESC, id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            else:
                query = """
                    SELECT *, 'artifact' AS source_type, id AS source_id
                    FROM artifacts
                """
                params: list[Any] = []
                if kind:
                    query += " WHERE kind = ?"
                    params.append(kind)
                query += " ORDER BY datetime(created_at) DESC, id DESC LIMIT ?"
                params.append(limit)
                rows = conn.execute(query, params).fetchall()
            return [dict(row) for row in rows]
    except Exception as e:
        print(f"[MemoryStore] list_sources failed: {e}")
        return []


def recent_context(limit: int = 12, max_chars: int = 3000) -> str:
    try:
        init_db()
        with _lock, _connect() as conn:
            messages = conn.execute(
                """
                SELECT role, content, created_at
                FROM messages
                ORDER BY datetime(created_at) DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            artifacts = conn.execute(
                """
                SELECT kind, title, url, path, summary, content, created_at
                FROM artifacts
                ORDER BY datetime(created_at) DESC, id DESC
                LIMIT 5
                """
            ).fetchall()

        lines = ["[RECENT PERSISTENT MEMORY]"]
        for row in reversed(messages):
            content = " ".join(str(row["content"]).split())
            if len(content) > 220:
                content = content[:217].rstrip() + "..."
            lines.append(f"- {row['created_at']} {row['role']}: {content}")

        if artifacts:
            lines.append("Recent artifacts:")
            for row in artifacts:
                label = row["title"] or row["url"] or row["path"] or row["kind"]
                summary = " ".join(str(row["summary"] or row["content"] or "").split())
                if len(summary) > 180:
                    summary = summary[:177].rstrip() + "..."
                lines.append(f"- {row['created_at']} {row['kind']}: {label} {summary}")

        lines.append("[END RECENT PERSISTENT MEMORY]")
        text = "\n".join(lines)
        return text[:max_chars]
    except Exception as e:
        print(f"[MemoryStore] recent_context failed: {e}")
        return ""


def search(query: str, limit: int = 6) -> list[dict[str, Any]]:
    query = (query or "").strip()
    if not query:
        return []
    try:
        init_db()
        safe_query = _fts_query(query)
        if not safe_query:
            return []
        with _lock, _connect() as conn:
            rows = conn.execute(
                """
                SELECT source_type, source_id, snippet(memory_fts, 2, '[', ']', ' ... ', 12) AS snippet
                FROM memory_fts
                WHERE memory_fts MATCH ?
                LIMIT ?
                """,
                (safe_query, limit),
            ).fetchall()
            return [dict(row) for row in rows]
    except Exception as e:
        print(f"[MemoryStore] search failed: {e}")
        return []


def _source_row(conn: sqlite3.Connection, source_type: str, source_id: int) -> dict[str, Any] | None:
    table_by_type = {
        "message": "messages",
        "tool_call": "tool_calls",
        "artifact": "artifacts",
    }
    table = table_by_type.get(source_type)
    if not table:
        return None
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (source_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["source_type"] = source_type
    data["source_id"] = source_id
    return data


def get_source(source_type: str, source_id: int) -> dict[str, Any] | None:
    try:
        init_db()
        with _lock, _connect() as conn:
            return _source_row(conn, source_type, source_id)
    except Exception as e:
        print(f"[MemoryStore] get_source failed: {e}")
        return None


def delete_source(source_type: str, source_id: int) -> bool:
    table_by_type = {
        "message": "messages",
        "tool_call": "tool_calls",
        "artifact": "artifacts",
    }
    table = table_by_type.get(source_type)
    if not table:
        return False
    try:
        init_db()
        with _lock, _connect() as conn:
            existing = _source_row(conn, source_type, source_id)
            if not existing:
                return False
            conn.execute(
                "DELETE FROM memory_fts WHERE source_type = ? AND source_id = ?",
                (source_type, source_id),
            )
            conn.execute(
                """
                DELETE FROM memory_links
                WHERE (source_type = ? AND source_id = ?)
                   OR (target_type = ? AND target_id = ?)
                """,
                (source_type, source_id, source_type, source_id),
            )
            conn.execute(f"DELETE FROM {table} WHERE id = ?", (source_id,))
            return True
    except Exception as e:
        print(f"[MemoryStore] delete_source failed: {e}")
        return False


def rebuild_artifact_fts() -> int:
    try:
        init_db()
        with _lock, _connect() as conn:
            rows = conn.execute("SELECT * FROM artifacts").fetchall()
            conn.execute("DELETE FROM memory_fts WHERE source_type = ?", ("artifact",))
            count = 0
            for row in rows:
                text = _artifact_fts_text(
                    row["kind"],
                    row["title"],
                    row["url"],
                    row["path"],
                    row["summary"],
                    row["content"],
                )
                _insert_fts(conn, "artifact", int(row["id"]), text)
                count += 1
            conn.execute("INSERT INTO memory_fts(memory_fts) VALUES('optimize')")
            return count
    except Exception as e:
        print(f"[MemoryStore] rebuild_artifact_fts failed: {e}")
        return 0


def search_sources(query: str, limit: int = 6) -> list[dict[str, Any]]:
    query = (query or "").strip()
    if not query:
        return []
    try:
        init_db()
        safe_query = _fts_query(query)
        if not safe_query:
            return []
        with _lock, _connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    source_type,
                    source_id,
                    snippet(memory_fts, 2, '[', ']', ' ... ', 16) AS snippet,
                    bm25(memory_fts) AS rank
                FROM memory_fts
                WHERE memory_fts MATCH ?
                ORDER BY rank
                LIMIT ?
                """,
                (safe_query, limit),
            ).fetchall()
            results = []
            seen: set[tuple[str, int]] = set()
            for row in rows:
                source_type = str(row["source_type"])
                source_id = int(row["source_id"])
                key = (source_type, source_id)
                if key in seen:
                    continue
                seen.add(key)
                source = _source_row(conn, source_type, source_id)
                if not source:
                    continue
                source["snippet"] = row["snippet"]
                source["rank"] = row["rank"]
                results.append(source)
            return results
    except Exception as e:
        print(f"[MemoryStore] search_sources failed: {e}")
        return []


def parse_youtube_transcript_result(result: str) -> dict[str, str | None] | None:
    import re

    match = re.search(r"Transcript saved:\s*(.+)", result or "")
    if not match:
        return None
    path = match.group(1).strip()
    url = None
    title = None
    try:
        text = Path(path).read_text(encoding="utf-8")
        url_match = re.search(r"^URL\s*:\s*(\S+)", text, re.MULTILINE)
        if url_match:
            url = url_match.group(1).strip()
        title_match = re.search(r"^Title\s*:\s*(.+)", text, re.MULTILINE)
        if title_match:
            title = title_match.group(1).strip()
    except Exception:
        pass
    return {"path": path, "url": url, "title": title}


def _artifact_has_content(kind: str, path: str) -> bool:
    try:
        init_db()
        with _lock, _connect() as conn:
            row = conn.execute(
                "SELECT content FROM artifacts WHERE kind = ? AND path = ? ORDER BY id DESC LIMIT 1",
                (kind, path),
            ).fetchone()
            return bool(row and row["content"])
    except Exception:
        return False


def import_existing_youtube_transcripts(session_id: int | None = None) -> int:
    init_db()
    # (root, recurse): the workspace is scanned recursively so transcripts in
    # outputs/transcripts/ are found; the legacy Desktop is scanned top-level
    # only, to avoid walking the user's entire Desktop tree.
    roots = [(BASE_DIR / "outputs", True), (Path.home() / "Desktop", False)]
    imported = 0
    for root, recurse in roots:
        if not root.exists():
            continue
        matches = root.rglob("youtube_transcript_*.txt") if recurse else root.glob("youtube_transcript_*.txt")
        for path in sorted(matches):
            path_str = str(path)
            if _artifact_has_content("youtube_transcript", path_str):
                continue
            parsed = parse_youtube_transcript_result(f"Transcript saved: {path}")
            if not parsed:
                continue
            try:
                text = path.read_text(encoding="utf-8")
                summary = text[:1200]
            except Exception:
                text = None
                summary = None
            artifact_id = add_artifact(
                session_id,
                kind="youtube_transcript",
                title=parsed.get("title"),
                url=parsed.get("url"),
                path=path_str,
                summary=summary,
                content=text,
            )
            if artifact_id:
                imported += 1
    return imported
