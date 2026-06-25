import asyncio
import importlib
import sys
import types
from types import SimpleNamespace
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class FakeUI:
    muted = True

    def __init__(self):
        self.logs = []

    def write_log(self, text):
        self.logs.append(text)

    def set_state(self, state):
        pass


def load_main(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace())
    fake_google = SimpleNamespace()
    fake_genai = SimpleNamespace()
    fake_types = SimpleNamespace(
        LiveConnectConfig=object,
        FunctionResponse=object,
        SessionResumptionConfig=object,
        SpeechConfig=object,
        VoiceConfig=object,
        PrebuiltVoiceConfig=object,
    )
    fake_google.genai = fake_genai
    fake_genai.types = fake_types
    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", fake_types)

    ui_module = types.ModuleType("ui")
    ui_module.JarvisUI = object
    monkeypatch.setitem(sys.modules, "ui", ui_module)

    action_specs = {
        "actions.file_processor": "file_processor",
        "actions.flight_finder": "flight_finder",
        "actions.open_app": "open_app",
        "actions.weather_report": "weather_action",
        "actions.send_message": "send_message",
        "actions.reminder": "reminder",
        "actions.computer_settings": "computer_settings",
        "actions.screen_processor": "screen_process",
        "actions.youtube_video": "youtube_video",
        "actions.desktop": "desktop_control",
        "actions.browser_control": "browser_control",
        "actions.file_controller": "file_controller",
        "actions.code_helper": "code_helper",
        "actions.dev_agent": "dev_agent",
        "actions.web_search": "web_search",
        "actions.computer_control": "computer_control",
        "actions.game_updater": "game_updater",
    }
    for module_name, attr_name in action_specs.items():
        module = types.ModuleType(module_name)
        setattr(module, attr_name, lambda *args, **kwargs: "ok")
        monkeypatch.setitem(sys.modules, module_name, module)

    mcp_module = types.ModuleType("core.mcp_client")
    mcp_module.MCPManager = object
    monkeypatch.setitem(sys.modules, "core.mcp_client", mcp_module)
    llm_module = types.ModuleType("core.llm_client")
    llm_module.call_llm = lambda *args, **kwargs: {"content": "", "tool_calls": []}
    monkeypatch.setitem(sys.modules, "core.llm_client", llm_module)

    import memory.memory_store as store

    store = importlib.reload(store)
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "jarvis_memory.db")

    import main

    main = importlib.reload(main)
    return main, store


def make_jarvis(main, store):
    jarvis = main.JarvisLive.__new__(main.JarvisLive)
    jarvis._memory_session_id = store.start_session()
    jarvis.ui = FakeUI()
    jarvis._dashboard = None
    jarvis._registered_artifact_paths = set()
    jarvis.speeches = []
    jarvis.speak = lambda text: jarvis.speeches.append(text)
    return jarvis


def test_explicit_note_query_source_and_exact_delete(tmp_path, monkeypatch):
    main, store = load_main(tmp_path, monkeypatch)
    jarvis = make_jarvis(main, store)

    assert asyncio.run(
        jarvis._handle_memory_command("onthoud dat command test topic 55101")
    )
    hits = store.search_sources("55101", limit=3)
    assert len(hits) == 1
    assert hits[0]["source_type"] == "artifact"

    assert asyncio.run(jarvis._handle_memory_command("wat weet je nog over 55101"))
    assert "artifact#" in jarvis.ui.logs[-1]

    source_id = hits[0]["source_id"]
    assert asyncio.run(jarvis._handle_memory_command(f"toon bron artifact#{source_id}"))
    assert "Bron artifact#" in jarvis.ui.logs[-1]

    assert asyncio.run(jarvis._handle_memory_command(f"vergeet artifact#{source_id}"))
    assert store.get_source("artifact", source_id) is None
    refs = {
        (row["source_type"], row["source_id"])
        for row in store.search_sources("55101", limit=5)
    }
    assert ("artifact", source_id) not in refs


def test_forget_preview_does_not_delete(tmp_path, monkeypatch):
    main, store = load_main(tmp_path, monkeypatch)
    jarvis = make_jarvis(main, store)

    artifact_id = store.add_artifact(
        jarvis._memory_session_id,
        kind="user_note",
        title="Preview note",
        summary="forget preview topic 55102",
    )

    assert asyncio.run(jarvis._handle_memory_command("vergeet alles over 55102"))
    assert "Ik verwijder niets automatisch" in jarvis.ui.logs[-1]
    assert f"artifact#{artifact_id}" in jarvis.ui.logs[-1]
    assert store.get_source("artifact", artifact_id) is not None


def test_list_sources_and_speak_response(tmp_path, monkeypatch):
    main, store = load_main(tmp_path, monkeypatch)
    jarvis = make_jarvis(main, store)

    store.add_artifact(
        jarvis._memory_session_id,
        kind="user_note",
        title="List note",
        summary="list command topic 55103",
    )

    assert asyncio.run(
        jarvis._handle_memory_command("toon alle user_notes", speak_response=True)
    )
    assert "Laatste opgeslagen bronnen" in jarvis.ui.logs[-1]
    assert jarvis.speeches
    assert "user_note" in jarvis.speeches[-1]
