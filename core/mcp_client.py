"""
MCP (Model Context Protocol) client for ZaaAI.

Loads external MCP servers from  config/mcp_servers.json , lists their tools,
converts the tool schemas to Gemini Live `function_declarations`, and routes
tool calls back to the correct server.

Why this is written manually instead of using the SDK's native MCP support:
    The Gemini *Live* API (aio.live.connect / native audio) does NOT support
    automatic MCP execution — that is a `generate_content`-only feature. So we
    register MCP tools as plain function declarations and dispatch the loop
    (tool_call -> call_tool -> send_tool_response) ourselves in main.py.

macOS Sequoia hardening:
    GUI-launched processes inherit a minimal PATH, so MCP server commands
    (npx / uvx / node / python) are often "not found" when Jarvis is started
    from a .app bundle or IDE. We therefore (1) resolve the command to an
    absolute path and (2) pass an explicit env whose PATH includes the common
    Homebrew locations, so MCP works regardless of how Jarvis was launched.

Config format (config/mcp_servers.json):
    {
      "mcpServers": {
        "filesystem": {
          "command": "npx",
          "args": ["-y", "@modelcontextprotocol/server-filesystem", "/Users/me/Documents"]
        }
      }
    }
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import asyncio
from contextlib import AsyncExitStack
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, types as mcp_types
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client

# Tool names are prefixed so MCP tools never collide with built-in tools and
# main.py can route them with a simple  name.startswith(MCP_PREFIX)  check.
MCP_PREFIX = "mcp__"

# Extra directories that must be on PATH for spawned servers, regardless of how
# Jarvis itself was launched (terminal vs Finder/.app vs IDE).
_EXTRA_PATHS = [
    "/usr/local/bin",                       # Homebrew (Intel) — node/npx/uvx live here
    "/opt/homebrew/bin",                    # Homebrew (Apple Silicon)
    str(Path.home() / ".local" / "bin"),    # uv / pipx user installs
]

# JSON-Schema type  ->  Gemini Schema type (uppercase).
_TYPE_MAP = {
    "object":  "OBJECT",
    "string":  "STRING",
    "number":  "NUMBER",
    "integer": "INTEGER",
    "boolean": "BOOLEAN",
    "array":   "ARRAY",
}


def augmented_env(base: dict | None = None) -> dict:
    """Return os.environ with the Homebrew/user-bin dirs guaranteed on PATH."""
    env = dict(os.environ if base is None else base)
    parts = env.get("PATH", "").split(os.pathsep) if env.get("PATH") else []
    for p in _EXTRA_PATHS:
        if p not in parts:
            parts.append(p)
    env["PATH"] = os.pathsep.join([p for p in parts if p])
    return env


def resolve_command(command: str, env: dict) -> str | None:
    """Resolve a server command to an absolute path using the augmented PATH.

    Absolute/relative paths that exist are returned as-is; bare commands like
    "npx" are looked up so GUI-launched processes (minimal PATH) still work.
    """
    if os.path.isabs(command) or os.sep in command:
        return command if os.path.exists(command) else None
    return shutil.which(command, path=env.get("PATH"))


def mcp_schema_to_gemini(schema: dict | None) -> dict:
    """Convert an MCP tool inputSchema (JSON Schema) to a Gemini parameters schema.

    Keeps only what the Gemini Live API understands (type, description, enum,
    properties, items, required) and drops unsupported constructs ($ref,
    anyOf/oneOf/allOf, additionalProperties) rather than failing.
    """
    if not schema or not isinstance(schema, dict):
        return {"type": "OBJECT", "properties": {}}

    jtype = schema.get("type")
    if isinstance(jtype, list):                       # e.g. ["string", "null"]
        jtype = next((t for t in jtype if t != "null"), "string")
    gtype = _TYPE_MAP.get(jtype, "STRING")

    out: dict = {"type": gtype}
    if schema.get("description"):
        out["description"] = schema["description"]
    if schema.get("enum"):
        out["enum"] = schema["enum"]

    if gtype == "OBJECT":
        props = schema.get("properties") or {}
        out["properties"] = {k: mcp_schema_to_gemini(v) for k, v in props.items()}
        required = [r for r in (schema.get("required") or []) if r in props]
        if required:
            out["required"] = required
    elif gtype == "ARRAY":
        out["items"] = mcp_schema_to_gemini(schema.get("items") or {"type": "string"})

    return out


def tool_input_schema(tool) -> dict:
    """Read an MCP Tool schema across old and new Python SDK releases."""
    schema = getattr(tool, "input_schema", None)
    if schema is None:
        schema = getattr(tool, "inputSchema", None)
    return schema if isinstance(schema, dict) else {}


def _result_to_text(result) -> str:
    """Flatten an MCP call_tool result into a string for the model."""
    parts = []
    for item in (getattr(result, "content", None) or []):
        text = getattr(item, "text", None)
        if text:
            parts.append(text)
        elif getattr(item, "type", None):
            parts.append(f"[{item.type} content]")
    out = "\n".join(parts).strip()
    if getattr(result, "isError", False):
        return f"MCP tool error: {out or 'unknown error'}"
    return out or "Done."


class MCPManager:
    """Manages MCP server sessions and exposes their tools to the Live session."""

    def __init__(self, config_path: Path, log: logging.Logger | None = None):
        self.config_path = Path(config_path)
        self.log = log or logging.getLogger("jarvis")
        self._stack = AsyncExitStack()
        self._routes: dict[str, tuple[ClientSession, str]] = {}  # prefixed -> (session, orig)
        self.declarations: list[dict] = []

    def _load_config(self) -> dict:
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            return data.get("mcpServers", {}) or {}
        except FileNotFoundError:
            return {}
        except Exception as e:
            self.log.error(f"❌ MCP config invalid ({self.config_path}): {e}")
            return {}

    async def _list_roots(self, _context) -> mcp_types.ListRootsResult:
        """Advertise only the Jarvis workspace to MCP servers that support roots."""
        workspace = self.config_path.resolve().parent.parent
        return mcp_types.ListRootsResult(
            roots=[
                mcp_types.Root(
                    uri=workspace.as_uri(),
                    name="ZaaAI workspace",
                )
            ]
        )

    async def start(self) -> None:
        """Connect to every configured server. Failures are isolated and logged."""
        servers = self._load_config()
        if not servers:
            self.log.info("ℹ️  No MCP servers configured (config/mcp_servers.json).")
            return

        for name, spec in servers.items():
            if name.startswith("_"):
                continue
            try:
                await self._connect_one(name, spec)
            except Exception as e:
                # One broken server must never take down the assistant.
                self.log.error(f"❌ MCP server '{name}' failed to start: {e}")

        self.log.info(
            f"🔌 MCP ready: {len(self.declarations)} tool(s) from "
            f"{len({r[0] for r in self._routes.values()})} server(s)."
        )

    async def _connect_one(self, name: str, spec: dict) -> None:
        url = str(spec.get("url") or "").strip()
        if url:
            headers = spec.get("headers") or None
            read, write = await self._stack.enter_async_context(
                sse_client(
                    url,
                    headers=headers,
                    timeout=float(spec.get("connect_timeout", 5)),
                    sse_read_timeout=float(spec.get("read_timeout", 300)),
                )
            )
            await self._register_session(
                name,
                read,
                write,
                initialize_timeout=float(spec.get("initialize_timeout", 10)),
            )
            return

        command = spec.get("command")
        if not command:
            self.log.error(f"❌ MCP server '{name}' has no 'command'.")
            return

        env = augmented_env(
            {**os.environ, **spec["env"]} if spec.get("env") else None
        )
        resolved = resolve_command(command, env)
        if not resolved:
            self.log.error(
                f"❌ MCP server '{name}': command '{command}' not found on PATH. "
                f"Install it (e.g. node/npx or uv) or use an absolute path."
            )
            return

        params = StdioServerParameters(
            command=resolved,
            args=spec.get("args", []),
            env=env,
            cwd=spec.get("cwd"),
        )
        errlog = sys.stderr
        if spec.get("stderr_log"):
            errlog_path = Path(spec["stderr_log"]).expanduser()
            if not errlog_path.is_absolute():
                errlog_path = self.config_path.resolve().parent.parent / errlog_path
            errlog_path.parent.mkdir(parents=True, exist_ok=True)
            errlog = errlog_path.open("a", encoding="utf-8")
            self._stack.callback(errlog.close)
        read, write = await self._stack.enter_async_context(
            stdio_client(params, errlog=errlog)
        )
        await self._register_session(name, read, write)

    async def _register_session(
        self,
        name: str,
        read,
        write,
        initialize_timeout: float = 20,
    ) -> None:
        """Initialize one connected transport and register its MCP tools."""
        session = await self._stack.enter_async_context(
            ClientSession(read, write, list_roots_callback=self._list_roots)
        )
        await asyncio.wait_for(session.initialize(), timeout=initialize_timeout)

        tools = (await session.list_tools()).tools
        for tool in tools:
            prefixed = f"{MCP_PREFIX}{name}__{tool.name}"
            description = tool.description or tool.name
            if name == "chrome-devtools":
                description = (
                    "Use ONLY for explicit Chrome DevTools/debugging tasks: "
                    "inspect element, console logs, network requests, performance, "
                    "DOM diagnostics, or developer tooling. Do NOT use for normal "
                    "browsing, opening websites, searches, clicks, forms, or links; "
                    "use browser_control/computer_control for the user's normal "
                    f"Chrome profile/current window. DevTools tool: {description}"
                )
            self.declarations.append({
                "name": prefixed,
                "description": description,
                "parameters": mcp_schema_to_gemini(tool_input_schema(tool)),
            })
            self._routes[prefixed] = (session, tool.name)
        self.log.info(f"🔌 MCP '{name}': {len(tools)} tool(s) loaded.")

    def owns(self, name: str) -> bool:
        return name in self._routes

    async def call(self, name: str, args: dict) -> str:
        """Invoke an MCP tool by its prefixed name and return text for the model."""
        route = self._routes.get(name)
        if route is None:
            return f"Unknown MCP tool: {name}"
        session, orig = route
        result = await session.call_tool(orig, args or {})
        return _result_to_text(result)

    async def stop(self) -> None:
        try:
            await self._stack.aclose()
        except Exception as e:
            self.log.warning(f"MCP shutdown warning: {e}")
