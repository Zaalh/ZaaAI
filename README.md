# ZaaAI
### Cross-Platform Personal AI Assistant

> 📺 **[Watch the full setup video on YouTube](https://www.youtube.com/watch?v=BhOsnGC_sAA)**

A real-time voice AI that can hear, see, understand, and control your computer — on any OS. Supporting Windows, macOS, and Linux. Built with Gemini integration for maximum stability and performance, delivering zero subscriptions and total digital autonomy.

---

## ✨ Overview

ZaaAI is a fully connected, highly persistent, and remote-accessible personal assistant. It bridges the gap between your mobile device, desktop OS, and human intent. Through real-time Gemini reasoning, ZaaAI allows you to control your PC from your phone, share large files securely, and maintain deep contextual conversations across sessions.

It's not just an assistant — it's an extension of your digital life.

---

## 🚀 Capabilities

### Core Features
| Feature | Description |
|---|---|
| 🎙️ Real-time Voice | Ultra-low latency conversation in any language |
| 🖥️ System Control | Launch apps, manage files, execute terminal commands |
| 🧩 Autonomous Tasks | High-level planning for complex, multi-step goals |
| 👁️ Visual Awareness | Real-time screen processing and webcam vision |
| 🧠 Persistent Memory | Deeply remembers your projects, preferences, and personal context |
| ⌨️ Hybrid Input | Seamlessly switch between keyboard typing and voice commands |
| 🔌 MCP Integration | Extend Jarvis with local stdio and remote SSE MCP servers, including Nightscout CGM |

---

## What's New in ZaaAI

- 📱 **Full Remote Phone Control** — Take command of your entire desktop operating system directly from your smartphone, anywhere, anytime.
- 🧠 **Advanced Long-Term Memory** — Upgraded memory architecture allows Jarvis to contextually remember past interactions, preferences, and complex workflows across reboots.
- 🚀 **Powered by Gemini Integration** — Re-engineered from the ground up to utilize the full speed and precision of the Google Gemini API for ultimate reasoning and stability.
- ⚡ **Next-Gen Performance & Stability** — Comprehensive system-wide optimizations delivering faster response times and rock-solid execution on Windows, Mac, and Linux.
- 📂 **Advanced File Handling & Hybrid Input** — Fluidly switch between voice or keyboard input, and drag-and-drop code, PDFs, or images for instant analysis and automation.
- 🔒 **Secure Mobile File Sharing** — Wirelessly and securely share files or entire folders up to 500 MB from your phone directly to your computer with complete privacy.
- 🔌 **MCP Server Support** — Plug in local stdio or remote HTTP/SSE [Model Context Protocol](https://modelcontextprotocol.io) servers — configured with web fetch, Wikipedia, filesystem, Chrome DevTools, macOS automation, and Nightscout CGM.
- 🔐 **Hardened Security & Improved macOS Control** — Tighter command execution safeguards and deeper native control on macOS for safer, more reliable automation.

---

## 🔌 MCP Servers

Jarvis loads external tools at startup from `config/mcp_servers.json`. Each server's tools become available as `mcp__<server>__<tool>`. Bundled servers:

| Server | Purpose |
|---|---|
| `fetch` | Fetch and read web pages on demand |
| `wikipedia` | Search and read Wikipedia articles |
| `fs` | Read/write files in an allowed directory |
| `chrome-devtools` | Drive and inspect Chrome via DevTools |
| `macos` | Native macOS automation |
| `nightscout` | Live CGM, glucose history, TIR, per-day statistics, treatments, and hypo-risk analysis over remote SSE |

To add your own, drop a new entry into `config/mcp_servers.json`. Keys starting with `_` are ignored, so you can disable a server by prefixing its name.

Local stdio servers use `command` and `args`. Remote legacy SSE servers use a
`url` plus optional connection/read timeouts:

```json
{
  "mcpServers": {
    "nightscout": {
      "url": "http://100.117.181.117:8793/sse",
      "connect_timeout": 5,
      "initialize_timeout": 10,
      "read_timeout": 300
    }
  }
}
```

The production Nightscout endpoint is reachable through Tailscale. Its health
endpoint is `http://100.117.181.117:8793/health`. Jarvis isolates startup
failures, so an unavailable remote server does not prevent the other MCP tools
or the assistant itself from starting.

---

## 🔎 Web Search

Jarvis picks its search backend via `web_search_backend` in `config/api_keys.json` (or the `WEB_SEARCH_BACKEND` env var):

| Backend | Description |
|---|---|
| `searxng` *(default)* | Private, self-hosted metasearch — no API key, full privacy |
| `gemini` | Google Search grounding via the Gemini API |
| `ddg` | DuckDuckGo search |
| `auto` | Try SearXNG first, fall back automatically |

For the self-hosted SearXNG backend, start the local instance (defaults to `http://127.0.0.1:8080`, override with `searxng_url` / `SEARXNG_URL`):

```bash
./scripts/start_searxng.sh
```

## 🩸 Local CGM endpoints

Jarvis tries `zaamacserver` and `zaamacserver.local` by default. To use private
LAN or Tailscale addresses, copy `config/cgm.example.json` to
`config/cgm.json` and list the addresses in preferred order. The local file is
ignored by Git. You can also set a comma-separated `CGM_BASE_URLS` environment
variable. Jarvis tests each address until it receives usable CGM data and then
reuses the successful address first.

For advanced CGM analytics, the remote `nightscout` MCP exposes ten tools under
the `mcp__nightscout__*` prefix. Eight are read-only. `log_treatment` and
`log_activity` write health records and should only be called after explicit
user intent. Set `MCP_READ_ONLY=true` on the server to block both write tools.

---

## ⚡ Quick Start

```bash
git clone https://github.com/Zaalh/ZaaAI.git
cd ZaaAI
pip install -r requirements.txt
playwright install
python main.py

```

> ⚠️ **Installation Note:** To keep the repository lightweight, some OS-specific dependencies are not bundled in `requirements.txt`. If you run into a `ModuleNotFoundError`, simply install the missing package via `pip install <module_name>` for your specific system.

---

## 📋 Requirements

| Requirement | Details |
| --- | --- |
| **OS** | Windows 10/11, macOS, or Linux |
| **Python** | 3.11 or 3.12 |
| **Microphone** | Required for voice interaction |
| **API Key** | Free Gemini API key |

---

## ⚠️ License

Personal and non-commercial use only.
Licensed under **[Creative Commons BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)**.

---

## 👤 Connect with the Creator

Engineered by a developer building a real-world JARVIS-style assistant.
⭐ **Star the repository to support ZaaAI.**

| Platform | Link |
| --- | --- |
| YouTube | [@FatihMakes](https://www.youtube.com/@FatihMakes) |
| Instagram | [@fatihmakes](https://www.instagram.com/fatihmakes) |
