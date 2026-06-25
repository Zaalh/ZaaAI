import importlib
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def load_store(tmp_path, monkeypatch):
    import memory.memory_store as store

    store = importlib.reload(store)
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "jarvis_memory.db")
    return store


def test_insert_search_source_and_delete(tmp_path, monkeypatch):
    store = load_store(tmp_path, monkeypatch)

    session_id = store.start_session()
    message_id = store.add_message(session_id, "user", "alpha memory topic")
    call_id = store.add_tool_call(session_id, "demo_tool", {"topic": "alpha"}, "alpha result")
    artifact_id = store.add_artifact(
        session_id,
        kind="user_note",
        title="Alpha note",
        summary="alpha artifact summary",
    )

    results = store.search_sources("alpha", limit=10)
    refs = {(row["source_type"], row["source_id"]) for row in results}
    assert ("message", message_id) in refs
    assert ("tool_call", call_id) in refs
    assert ("artifact", artifact_id) in refs

    source = store.get_source("artifact", artifact_id)
    assert source["kind"] == "user_note"

    assert store.delete_source("artifact", artifact_id) is True
    assert store.get_source("artifact", artifact_id) is None
    refs_after = {
        (row["source_type"], row["source_id"])
        for row in store.search_sources("alpha", limit=10)
    }
    assert ("artifact", artifact_id) not in refs_after


def test_latest_and_list_sources(tmp_path, monkeypatch):
    store = load_store(tmp_path, monkeypatch)

    session_id = store.start_session()
    first = store.add_artifact(session_id, kind="file", title="one.txt", path="/tmp/one.txt")
    second = store.add_artifact(session_id, kind="file", title="two.txt", path="/tmp/two.txt")
    store.add_artifact(session_id, kind="user_note", title="note", summary="remember beta")

    latest = store.latest_artifact("file")
    assert latest["id"] == second
    assert latest["path"] == "/tmp/two.txt"

    files = store.list_sources(source_type="artifact", kind="file", limit=10)
    assert [row["id"] for row in files] == [second, first]

    notes = store.list_sources(source_type="artifact", kind="user_note", limit=10)
    assert len(notes) == 1
    assert notes[0]["summary"] == "remember beta"


def test_artifact_path_upsert(tmp_path, monkeypatch):
    store = load_store(tmp_path, monkeypatch)

    session_id = store.start_session()
    first = store.add_artifact(session_id, kind="file", title="old", path="/tmp/same.txt")
    second = store.add_artifact(session_id, kind="file", title="new", path="/tmp/same.txt")

    assert second == first
    source = store.get_source("artifact", first)
    assert source["title"] == "new"


def test_artifact_content_is_stored_and_searchable(tmp_path, monkeypatch):
    store = load_store(tmp_path, monkeypatch)

    session_id = store.start_session()
    artifact_id = store.add_artifact(
        session_id,
        kind="youtube_transcript",
        title="Transcript",
        path="/tmp/transcript.txt",
        summary="short summary",
        content="full transcript ending marker 77123",
    )

    source = store.get_source("artifact", artifact_id)
    assert source["content"] == "full transcript ending marker 77123"

    hits = store.search_sources("77123", limit=3)
    assert [(row["source_type"], row["source_id"]) for row in hits] == [
        ("artifact", artifact_id)
    ]
