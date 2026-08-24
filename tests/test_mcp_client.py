import sys
import asyncio
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.mcp_client import MCPManager, mcp_schema_to_gemini, tool_input_schema


def test_tool_input_schema_supports_current_mcp_sdk_name():
    tool = SimpleNamespace(input_schema={"type": "object", "properties": {}})
    assert tool_input_schema(tool) == tool.input_schema


def test_tool_input_schema_supports_legacy_alias():
    tool = SimpleNamespace(inputSchema={"type": "string"})
    assert tool_input_schema(tool) == tool.inputSchema


def test_current_mcp_tool_schema_converts_for_gemini():
    schema = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    }
    converted = mcp_schema_to_gemini(tool_input_schema(SimpleNamespace(input_schema=schema)))
    assert converted == {
        "type": "OBJECT",
        "properties": {"query": {"type": "STRING"}},
        "required": ["query"],
    }


def test_mcp_roots_are_restricted_to_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    config_dir = workspace / "config"
    config_dir.mkdir(parents=True)
    manager = MCPManager(config_dir / "mcp_servers.json")

    result = asyncio.run(manager._list_roots(None))

    assert len(result.roots) == 1
    assert str(result.roots[0].uri).rstrip("/") == workspace.resolve().as_uri()
    assert result.roots[0].name == "ZaaAI workspace"


def test_config_accepts_remote_sse_server(tmp_path):
    config = tmp_path / "config" / "mcp_servers.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        '{"mcpServers":{"nightscout":{"url":"http://server.local:8793/sse"}}}',
        encoding="utf-8",
    )

    manager = MCPManager(config)

    assert manager._load_config()["nightscout"]["url"] == "http://server.local:8793/sse"
