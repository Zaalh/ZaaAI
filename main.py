import asyncio
import re
import socket
import threading
import json
import sys
import logging
import traceback
from types import SimpleNamespace
from datetime import datetime
from pathlib import Path

import sounddevice as sd
from google import genai
from google.genai import types
from ui import JarvisUI
from memory.memory_manager import (
    load_memory, update_memory, format_memory_for_prompt,
)
from memory.memory_store import (
    add_artifact,
    add_message,
    add_tool_call,
    delete_source,
    get_source,
    import_existing_youtube_transcripts,
    latest_artifact,
    list_sources,
    parse_youtube_transcript_result,
    recent_context,
    search_sources as search_memory_sources,
    start_session,
)

from actions.file_processor import file_processor
from actions.flight_finder     import flight_finder
from actions.open_app          import open_app
from actions.weather_report    import weather_action
from actions.send_message      import send_message
from actions.reminder          import reminder
from actions.computer_settings import computer_settings
from actions.screen_processor  import screen_process
from actions.youtube_video     import youtube_video
from actions.desktop           import desktop_control
from actions.browser_control   import browser_control
from actions.file_controller   import file_controller
from actions.code_helper       import code_helper
from actions.dev_agent         import dev_agent
from actions.web_search        import web_search as web_search_action
from actions.computer_control  import computer_control
from actions.game_updater      import game_updater
from actions.cgm_reader        import cgm_reader
from core.mcp_client           import MCPManager
from core.llm_client           import call_llm


def _prefer_ipv4_dns():
    """Make getaddrinfo return IPv4 addresses first.

    google-genai's Live API connects over a websocket whose client tries
    resolved addresses sequentially with a fixed open-timeout. On networks
    where IPv6 is advertised but not actually routable, the IPv6 addresses
    (returned first by default) each hang until timeout, so the handshake
    never completes and JARVIS gets stuck in a reconnect loop even though
    IPv4 works fine. Reordering IPv4 first (without dropping IPv6) lets it
    connect immediately while still falling back to IPv6 if IPv4 fails.
    """
    _orig_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(*args, **kwargs):
        results = _orig_getaddrinfo(*args, **kwargs)
        return sorted(results, key=lambda r: 0 if r[0] == socket.AF_INET else 1)

    socket.getaddrinfo = getaddrinfo


_prefer_ipv4_dns()


def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


BASE_DIR        = get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
PROMPT_PATH     = BASE_DIR / "core" / "prompt.txt"
MCP_CONFIG_PATH = BASE_DIR / "config" / "mcp_servers.json"
LIVE_MODEL          = "models/gemini-2.5-flash-native-audio-preview-12-2025"
CHANNELS            = 1
SEND_SAMPLE_RATE    = 16000
RECEIVE_SAMPLE_RATE = 24000
CHUNK_SIZE          = 1024


def _build_logger() -> logging.Logger:
    """File + console logger so tool routing stays visible and is persisted.

    Writes timestamped lines to logs/jarvis.log (kept across runs) and mirrors
    them to stdout. The file rotates at 1 MB (keeping 3 backups) so it never
    grows unbounded, and each run starts with a session banner so separate
    sessions are easy to tell apart in the single append-only file.
    """
    from logging.handlers import RotatingFileHandler

    log = logging.getLogger("jarvis")
    if log.handlers:                     # already configured (e.g. reimport)
        return log
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")

    log_dir = BASE_DIR / "logs"
    log_dir.mkdir(exist_ok=True)
    fh = RotatingFileHandler(
        log_dir / "jarvis.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    log.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(sh)

    log.info("═" * 18 + f" SESSIE START {datetime.now():%Y-%m-%d %H:%M:%S} " + "═" * 18)
    return log


LOG = _build_logger()


class LiveSessionExpired(Exception):
    """Raised when the Gemini Live websocket times out and should reconnect."""


def _is_live_deadline_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return (
        "1011" in text
        and "deadline expired" in text
    )


def _get_api_key() -> str:
    with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        return (
            "You are JARVIS, Tony Stark's AI assistant. "
            "Be concise, direct, and always use the provided tools to complete tasks. "
            "Never simulate or guess results — always call the appropriate tool."
        )

_CTRL_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)
_YOUTUBE_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:youtube\.com|youtu\.be)/[^\s]+",
    re.IGNORECASE,
)

def _clean_transcript(text: str) -> str:
    text = _CTRL_RE.sub("", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", text)
    return text.strip()

TOOL_DECLARATIONS = [
    {
        "name": "open_app",
        "description": (
            "Opens any application on the computer. "
            "Use this whenever the user asks to open, launch, or start an installed app or program. "
            "Do not use this for websites, URLs, domains, searches, or browser navigation; use browser_control instead. "
            "Always call this tool for installed apps — never just say you opened it."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "app_name": {
                    "type": "STRING",
                    "description": "Exact name of the application (e.g. 'WhatsApp', 'Chrome', 'Spotify')"
                }
            },
            "required": ["app_name"]
        }
    },
    {
        "name": "web_search",
        "description": "Searches the web for any information.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query":  {"type": "STRING", "description": "Search query"},
                "mode":   {"type": "STRING", "description": "search (default) or compare"},
                "items":  {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Items to compare"},
                "aspect": {"type": "STRING", "description": "price | specs | reviews"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "weather_report",
        "description": "Gives the weather report to user",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "city": {"type": "STRING", "description": "City name"}
            },
            "required": ["city"]
        }
    },
    {
        "name": "send_message",
        "description": "Sends a text message via WhatsApp, Telegram, or other messaging platform.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "receiver":     {"type": "STRING", "description": "Recipient contact name"},
                "message_text": {"type": "STRING", "description": "The message to send"},
                "platform":     {"type": "STRING", "description": "Platform: WhatsApp, Telegram, etc."}
            },
            "required": ["receiver", "message_text", "platform"]
        }
    },
    {
        "name": "reminder",
        "description": "Sets a timed reminder using Task Scheduler.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "date":    {"type": "STRING", "description": "Date in YYYY-MM-DD format"},
                "time":    {"type": "STRING", "description": "Time in HH:MM format (24h)"},
                "message": {"type": "STRING", "description": "Reminder message text"}
            },
            "required": ["date", "time", "message"]
        }
    },
    {
        "name": "youtube_video",
        "description": (
            "Controls YouTube. Use for: playing videos, summarizing a video's content, "
            "transcribing a video's transcript, getting video info, or showing trending videos. "
            "Prefer this tool over MCP tools for YouTube video analysis or transcript-based "
            "summaries. When the user provides a YouTube URL, pass that exact URL in the url "
            "parameter; do not search for it or replace it with another video. If the user asks "
            "to transcribe, use action='transcribe', not action='summarize'."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "play | summarize | transcribe | get_info | trending (default: play)"},
                "query":  {"type": "STRING", "description": "Search query for play action"},
                "save":   {"type": "BOOLEAN", "description": "Save summary to Notepad (summarize only)"},
                "region": {"type": "STRING", "description": "Country code for trending e.g. TR, US"},
                "url":    {"type": "STRING", "description": "Exact YouTube video URL for play, summarize, and get_info actions"},
            },
            "required": []
        }
    },
    {
        "name": "screen_process",
        "description": (
            "Captures and analyzes the screen or webcam image. "
            "MUST be called when user asks what is on screen, what you see, "
            "analyze my screen, look at camera, etc. "
            "You have NO visual ability without this tool. "
            "After calling this tool, stay SILENT — the vision module speaks directly."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "angle": {"type": "STRING", "description": "'screen' to capture display, 'camera' for webcam. Default: 'screen'"},
                "text":  {"type": "STRING", "description": "The question or instruction about the captured image"}
            },
            "required": ["text"]
        }
    },
    {
        "name": "computer_settings",
        "description": (
            "Controls the computer: volume, brightness, window management, keyboard shortcuts, "
            "typing text on screen, closing apps, fullscreen, dark mode, WiFi, restart, shutdown, "
            "tab management, zoom, screenshots, lock screen, refresh/reload page. "
            "Use for ANY single simple OS/browser keyboard command such as reload, tab switching, "
            "zoom, close, fullscreen, and other current-window actions. "
            "Do NOT use this for scrolling — scrolling and any directional page movement belong to computer_control."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "Exact action name. Volume: 'volume_up', 'volume_down', 'volume_mute', or 'volume_set' (with value 0-100). Also: 'brightness_up', 'brightness_down', 'dark_mode', 'wifi_on', 'wifi_off', 'lock_screen', 'fullscreen', etc."},
                "description": {"type": "STRING", "description": "Natural language description of what to do"},
                "value":       {"type": "STRING", "description": "Optional value: e.g. volume level 0-100 for volume_set, text to type, etc."}
            },
            "required": []
        }
    },
    {
        "name": "browser_control",
        "description": (
            "Controls any web browser. Use for: opening websites, searching the web, "
            "navigation, URL changes, searches, and new tabs. "
            "Always pass the 'browser' parameter when the user specifies a browser (e.g. 'open in Edge', "
            "'use Firefox', 'open Chrome'). The user prefers their own normal Chrome profile; use normal Chrome "
            "for current-window URL/search/new_tab. Do not use browser='jarvis_chrome'. "
            "Multiple browsers can run simultaneously. "
            "On macOS, Chrome go_to/search/new_tab use the user's frontmost existing Chrome window by default. "
            "For the user's current Chrome window, browser_control can also handle visible actions such as "
            "scroll, press, type, click, back, forward, reload, get_url, inspect_page, and screenshot without opening a separate Chrome. "
            "Use inspect_page before ambiguous clicks to list visible DOM links/buttons/inputs with text, hrefs, selectors, and screen centers. "
            "For complex visible element targeting, computer_control screen_click is used internally. "
            "Set current_window=false only when a Playwright-controlled non-current browser session is required."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "go_to | search | click | type | scroll | fill_form | smart_click | smart_type | get_text | inspect_page | get_url | press | new_tab | close_tab | screenshot | back | forward | reload | switch | list_browsers | close | close_all"},
                "browser":     {"type": "STRING", "description": "Target browser: chrome | edge | firefox | opera | operagx | brave | vivaldi | safari. Use chrome/current window by default for the user's own profile. Do not use jarvis_chrome. Omit to use the currently active browser."},
                "url":         {"type": "STRING", "description": "URL for go_to / new_tab action"},
                "query":       {"type": "STRING", "description": "Search query for search action"},
                "engine":      {"type": "STRING", "description": "Search engine: google | bing | duckduckgo | yandex (default: google)"},
                "selector":    {"type": "STRING", "description": "CSS selector for click/type"},
                "text":        {"type": "STRING", "description": "Text to click or type"},
                "description": {"type": "STRING", "description": "Element description for smart_click/smart_type"},
                "direction":   {"type": "STRING", "description": "up | down for scroll"},
                "amount":      {"type": "INTEGER", "description": "Scroll amount in pixels (default: 500)"},
                "limit":       {"type": "INTEGER", "description": "Maximum number of visible elements to return for inspect_page (default: 80)"},
                "key":         {"type": "STRING", "description": "Key name for press action (e.g. Enter, Escape, F5)"},
                "path":        {"type": "STRING", "description": "Save path for screenshot"},
                "incognito":   {"type": "BOOLEAN", "description": "Open in private/incognito mode"},
                "clear_first": {"type": "BOOLEAN", "description": "Clear field before typing (default: true)"},
                "current_window": {"type": "BOOLEAN", "description": "macOS Chrome only: for go_to/search/new_tab, use the user's frontmost existing Chrome window. Defaults to true for Chrome navigation; set false for a Playwright-controlled Chrome session."},
            },
            "required": ["action"]
        }
    },
    {
        "name": "file_controller",
        "description": "Manages files and folders: list, create, delete, move, copy, rename, read, write, find, disk usage.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "list | create_file | create_folder | delete | move | copy | rename | read | write | find | largest | disk_usage | organize_desktop | info"},
                "path":        {"type": "STRING", "description": "File/folder path or shortcut: desktop, downloads, documents, home"},
                "destination": {"type": "STRING", "description": "Destination path for move/copy"},
                "new_name":    {"type": "STRING", "description": "New name for rename"},
                "content":     {"type": "STRING", "description": "Content for create_file/write"},
                "name":        {"type": "STRING", "description": "File name to search for"},
                "extension":   {"type": "STRING", "description": "File extension to search (e.g. .pdf)"},
                "count":       {"type": "INTEGER", "description": "Number of results for largest"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "desktop_control",
        "description": "Controls the desktop: wallpaper, organize, clean, list, stats.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "wallpaper | wallpaper_url | organize | clean | list | stats | task"},
                "path":   {"type": "STRING", "description": "Image path for wallpaper"},
                "url":    {"type": "STRING", "description": "Image URL for wallpaper_url"},
                "mode":   {"type": "STRING", "description": "by_type or by_date for organize"},
                "task":   {"type": "STRING", "description": "Natural language desktop task"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "code_helper",
        "description": "Writes, edits, explains, runs, or builds code files.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "write | edit | explain | run | build | auto (default: auto)"},
                "description": {"type": "STRING", "description": "What the code should do or what change to make"},
                "language":    {"type": "STRING", "description": "Programming language (default: python)"},
                "output_path": {"type": "STRING", "description": "Where to save the file"},
                "file_path":   {"type": "STRING", "description": "Path to existing file for edit/explain/run/build"},
                "code":        {"type": "STRING", "description": "Raw code string for explain"},
                "args":        {"type": "STRING", "description": "CLI arguments for run/build"},
                "timeout":     {"type": "INTEGER", "description": "Execution timeout in seconds (default: 30)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "dev_agent",
        "description": "Builds complete multi-file projects from scratch: plans, writes files, installs deps, opens VSCode, runs and fixes errors.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "description":  {"type": "STRING", "description": "What the project should do"},
                "language":     {"type": "STRING", "description": "Programming language (default: python)"},
                "project_name": {"type": "STRING", "description": "Optional project folder name"},
                "timeout":      {"type": "INTEGER", "description": "Run timeout in seconds (default: 30)"},
            },
            "required": ["description"]
        }
    },
    {
        "name": "computer_control",
        "description": (
            "Direct computer control for the current visible app/window: type, click, hotkeys, scroll, "
            "move mouse, screenshots, find elements on screen, and click visible elements by description. "
            "This is the ONLY tool for scrolling and directional page movement (scroll up/down/left/right) — "
            "use action='scroll' with direction and amount. "
            "Use this for current Chrome page elements, buttons, fields, menus, tabs, and any user request "
            "that says click/type/select/scroll on what is visible."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "type | smart_type | click | double_click | right_click | hotkey | press | scroll | move | copy | paste | screenshot | wait | clear_field | focus_window | screen_find | screen_click | random_data | user_data"},
                "text":        {"type": "STRING", "description": "Text to type or paste"},
                "x":           {"type": "INTEGER", "description": "X coordinate"},
                "y":           {"type": "INTEGER", "description": "Y coordinate"},
                "keys":        {"type": "STRING", "description": "Key combination e.g. 'ctrl+c'. On macOS prefer 'command+c', 'command+l', 'command+t', etc."},
                "key":         {"type": "STRING", "description": "Single key e.g. 'enter'"},
                "direction":   {"type": "STRING", "description": "up | down | left | right"},
                "amount":      {"type": "INTEGER", "description": "Scroll steps, 1-12 (default 3 = gentle, ~6 = half a screen, ~10-12 = a full page). Do NOT send large numbers like 100 or 800."},
                "seconds":     {"type": "NUMBER",  "description": "Seconds to wait"},
                "title":       {"type": "STRING",  "description": "Window title for focus_window"},
                "description": {"type": "STRING",  "description": "Element description for screen_find/screen_click"},
                "type":        {"type": "STRING",  "description": "Data type for random_data"},
                "field":       {"type": "STRING",  "description": "Field for user_data: name|email|city"},
                "clear_first": {"type": "BOOLEAN", "description": "Clear field before typing (default: true)"},
                "path":        {"type": "STRING",  "description": "Save path for screenshot"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "game_updater",
        "description": (
            "THE ONLY tool for ANY Steam or Epic Games request. "
            "Use for: installing, downloading, updating games, listing installed games, "
            "checking download status, scheduling updates. "
            "ALWAYS call directly for any Steam/Epic/game request. "
            "NEVER use browser_control or web_search for Steam/Epic."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":    {"type": "STRING",  "description": "update | install | list | download_status | schedule | cancel_schedule | schedule_status (default: update)"},
                "platform":  {"type": "STRING",  "description": "steam | epic | both (default: both)"},
                "game_name": {"type": "STRING",  "description": "Game name (partial match supported)"},
                "app_id":    {"type": "STRING",  "description": "Steam AppID for install (optional)"},
                "hour":      {"type": "INTEGER", "description": "Hour for scheduled update 0-23 (default: 3)"},
                "minute":    {"type": "INTEGER", "description": "Minute for scheduled update 0-59 (default: 0)"},
                "shutdown_when_done": {"type": "BOOLEAN", "description": "Shut down PC when download finishes"},
            },
            "required": []
        }
    },
    {
        "name": "cgm_reader",
        "description": (
            "Reads the user's local CGM/glucose monitor directly over HTTP and analyzes the current glucose value, "
            "trend, delta, timestamp, endpoint type, historical patterns, time in range, highs, lows, and variability. "
            "Use this for any request about the user's glucose, blood sugar, bloedsuiker, glucosewaarde, CGM, "
            "sensor, Juggluco, Libre, Nightscout, xDrip, or glucose patterns. Prefer this over screenshots or browser vision."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "current for the latest value, analyze for historical pattern analysis. Default: current"
                },
                "url": {
                    "type": "STRING",
                    "description": "CGM base URL. Omit to auto-select the first reachable default (Tailscale, LAN, mDNS)."
                },
                "hours": {
                    "type": "NUMBER",
                    "description": "History window in hours for action=analyze. Examples: 6, 12, 24, 48. Default: 24"
                },
                "count": {
                    "type": "INTEGER",
                    "description": "Maximum number of CGM readings to request for analysis. Default is derived from hours"
                },
                "timeout": {
                    "type": "NUMBER",
                    "description": "HTTP timeout in seconds. Default: 5"
                },
            },
            "required": []
        }
    },
    {
        "name": "flight_finder",
        "description": "Searches Google Flights and speaks the best options.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "origin":      {"type": "STRING",  "description": "Departure city or airport code"},
                "destination": {"type": "STRING",  "description": "Arrival city or airport code"},
                "date":        {"type": "STRING",  "description": "Departure date (any format)"},
                "return_date": {"type": "STRING",  "description": "Return date for round trips"},
                "passengers":  {"type": "INTEGER", "description": "Number of passengers (default: 1)"},
                "cabin":       {"type": "STRING",  "description": "economy | premium | business | first"},
                "save":        {"type": "BOOLEAN", "description": "Save results to Notepad"},
            },
            "required": ["origin", "destination", "date"]
        }
    },
    {
        "name": "shutdown_jarvis",
        "description": (
            "Shuts down the assistant completely. "
            "Call this when the user expresses intent to end the conversation, "
            "close the assistant, say goodbye, or stop Jarvis. "
            "The user can say this in ANY language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
    "name": "file_processor",
    "description": (
        "Processes any file that the user has uploaded or dropped onto the interface. "
        "Use this when the user refers to an uploaded file and wants an action on it. "
        "Supports: images (describe/ocr/resize/compress/convert), "
        "PDFs (summarize/extract_text/to_word), "
        "Word docs & text files (summarize/fix/reformat/translate), "
        "CSV/Excel (analyze/stats/filter/sort/convert), "
        "JSON/XML (validate/format/analyze), "
        "code files (explain/review/fix/optimize/run/document/test), "
        "audio (transcribe/trim/convert/info), "
        "video (trim/extract_audio/extract_frame/compress/transcribe/info), "
        "archives (list/extract), "
        "presentations (summarize/extract_text). "
        "ALWAYS call this tool when a file has been uploaded and the user gives a command about it. "
        "If the user's command is ambiguous, pick the most logical action for that file type."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "file_path": {
                "type": "STRING",
                "description": "Full path to the uploaded file. Leave empty to use the currently uploaded file."
            },
            "action": {
                "type": "STRING",
                "description": (
                    "What to do with the file. Examples by type:\n"
                    "image: describe | ocr | resize | compress | convert | info\n"
                    "pdf: summarize | extract_text | to_word | info\n"
                    "docx/txt: summarize | fix | reformat | translate_hint | word_count | to_bullet\n"
                    "csv/excel: analyze | stats | filter | sort | convert | info\n"
                    "json: validate | format | analyze | to_csv\n"
                    "code: explain | review | fix | optimize | run | document | test\n"
                    "audio: transcribe | trim | convert | info\n"
                    "video: trim | extract_audio | extract_frame | compress | transcribe | info | convert\n"
                    "archive: list | extract\n"
                    "pptx: summarize | extract_text | analyze"
                )
            },
            "instruction": {
                "type": "STRING",
                "description": "Free-form instruction if action doesn't cover it. E.g. 'translate this to Turkish', 'find all email addresses'"
            },
            "format": {
                "type": "STRING",
                "description": "Target format for conversion. E.g. 'mp3', 'pdf', 'csv', 'png'"
            },
            "width":     {"type": "INTEGER", "description": "Target width for image resize"},
            "height":    {"type": "INTEGER", "description": "Target height for image resize"},
            "scale":     {"type": "NUMBER",  "description": "Scale factor for image resize (e.g. 0.5)"},
            "quality":   {"type": "INTEGER", "description": "Quality 1-100 for image/video compress"},
            "start":     {"type": "STRING",  "description": "Start time for trim: seconds or HH:MM:SS"},
            "end":       {"type": "STRING",  "description": "End time for trim: seconds or HH:MM:SS"},
            "timestamp": {"type": "STRING",  "description": "Timestamp for video frame extraction HH:MM:SS"},
            "column":    {"type": "STRING",  "description": "Column name for CSV filter/sort"},
            "value":     {"type": "STRING",  "description": "Filter value for CSV filter"},
            "condition": {"type": "STRING",  "description": "Filter condition: equals|contains|gt|lt"},
            "ascending": {"type": "BOOLEAN", "description": "Sort order for CSV sort (default: true)"},
            "save":      {"type": "BOOLEAN", "description": "Save result to file (default: true)"},
            "destination": {"type": "STRING", "description": "Output folder for archive extract"},
        },
        "required": []
    }
},
    {
        "name": "save_memory",
        "description": (
            "Save an important personal fact about the user to long-term memory. "
            "Call this silently whenever the user reveals something worth remembering: "
            "name, age, city, job, preferences, hobbies, relationships, projects, or future plans. "
            "Do NOT call for: weather, reminders, searches, or one-time commands. "
            "Do NOT announce that you are saving — just call it silently. "
            "Values must be in English regardless of the conversation language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": (
                        "identity — name, age, birthday, city, job, language, nationality | "
                        "preferences — favorite food/color/music/film/game/sport, hobbies | "
                        "projects — active projects, goals, things being built | "
                        "relationships — friends, family, partner, colleagues | "
                        "wishes — future plans, things to buy, travel dreams | "
                        "notes — habits, schedule, anything else worth remembering"
                    )
                },
                "key":   {"type": "STRING", "description": "Short snake_case key (e.g. name, favorite_food, sister_name)"},
                "value": {"type": "STRING", "description": "Concise value in English (e.g. Fatih, pizza, older sister)"},
            },
            "required": ["category", "key", "value"]
        }
    },
]

# --- Plugin system ---


class JarvisLive:

    def __init__(self, ui: JarvisUI):
        self.ui             = ui
        self.session        = None
        self.audio_in_queue = None
        self.out_queue      = None
        self._loop          = None
        self._is_speaking   = False
        self._speaking_lock = threading.Lock()
        self._phone_active  = False   # True while phone mic is streaming; pauses PC mic
        self.ui.on_text_command  = self._on_text_command
        self.ui.on_remote_clicked = self._make_remote_key
        self._turn_done_event: asyncio.Event | None = None
        self._dashboard     = None
        self.mcp            = MCPManager(MCP_CONFIG_PATH, LOG)
        self._memory_session_id = start_session()
        import_existing_youtube_transcripts(self._memory_session_id)
        self._last_youtube_url: str | None = None
        self._last_youtube_transcript_path: str | None = None
        self._last_youtube_transcript_text: str | None = None
        self._youtube_excerpt_cache: dict[tuple[int, str], str] = {}
        self._registered_artifact_paths: set[str] = set()

    def _make_remote_key(self):
        """Called from Qt main thread when user presses Remote Control."""
        if self._dashboard is None:
            self.ui.write_log(
                "SYS: Dashboard unavailable. "
                "Run: pip install fastapi \"uvicorn[standard]\" cryptography"
            )
            return None
        key    = self._dashboard.new_key()
        url    = self._dashboard.get_url()
        manual = self._dashboard.get_manual_url()
        return url, key, f"{url}/auto-login?key={key}", manual

    def _on_text_command(self, text: str):
        if not self._loop:
            return
        asyncio.run_coroutine_threadsafe(
            self._handle_text_command(text, source="UI"),
            self._loop
        )

    def set_speaking(self, value: bool):
        with self._speaking_lock:
            self._is_speaking = value
        if value:
            self.ui.set_state("SPEAKING")
        elif not self.ui.muted:
            self.ui.set_state("LISTENING")

    def speak(self, text: str):
        if not self._loop or not self.session:
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} — {short}")
        self.speak(f"Sir, {tool_name} encountered an error. {short}")

    def _build_config(self) -> types.LiveConnectConfig:
        from datetime import datetime

        memory     = load_memory()
        mem_str    = format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        now      = datetime.now()
        time_str = now.strftime("%A, %B %d, %Y — %I:%M %p")
        time_ctx = (
            f"[CURRENT DATE & TIME]\n"
            f"Right now it is: {time_str}\n"
            f"Use this to calculate exact times for reminders.\n\n"
        )

        parts = [time_ctx]
        if mem_str:
            parts.append(mem_str)
        recent_mem = self._recent_persistent_context()
        if recent_mem:
            parts.append(recent_mem)
        parts.append(sys_prompt)
        live_youtube_ctx = self._youtube_transcript_context_for_live()
        if live_youtube_ctx:
            parts.append(live_youtube_ctx)

        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction="\n".join(parts),
            tools=[{"function_declarations": TOOL_DECLARATIONS + self.mcp.declarations}],
            session_resumption=types.SessionResumptionConfig(),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name="Charon"
                    )
                )
            ),
        )

    def _text_chat_provider(self) -> str:
        try:
            cfg = json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
        raw = str(
            cfg.get("text_chat_provider")
            or cfg.get("chat_provider")
            or cfg.get("llm_provider")
            or "gemini"
        ).strip().lower()
        if raw in {"ollama", "ollama_cloud", "local_ollama", "local"}:
            return "ollama"
        return "gemini"

    async def _handle_text_command(self, text: str, source: str = "UI") -> None:
        if self._text_chat_provider() == "ollama":
            await self._handle_ollama_text_command(text, source=source)
            return
        await self._handle_gemini_text_command(text, source=source)

    async def _handle_gemini_text_command(self, text: str, source: str = "UI") -> None:
        text = (text or "").strip()
        if not text:
            return
        self._remember_youtube_url(text)
        LOG.info(f"🗣️  You ({source}/Gemini): {text}")
        self._log_memory_message("user", text)
        if source != "UI":
            self.ui.write_log(f"You: {text}")
        try:
            if await self._handle_memory_command(text):
                return
        except Exception as e:
            LOG.error(f"❌ Memory command failed: {e}\n{traceback.format_exc()}")
            self.ui.write_log(f"ERR: Memory command — {str(e)[:160]}")
            return
        if not self.session:
            LOG.warning(f"{source} command dropped (no Gemini Live session): {text}")
            self.ui.write_log("ERR: Gemini chat unavailable; no live session.")
            return
        await self.session.send_client_content(
            turns={"parts": [{"text": text}]},
            turn_complete=True,
        )
        self.ui.write_log(f"[{source}]: {text}")

    def _text_system_prompt(self) -> str:
        memory     = load_memory()
        mem_str    = format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        now      = datetime.now()
        time_str = now.strftime("%A, %B %d, %Y — %I:%M %p")
        parts = [
            "[CURRENT DATE & TIME]",
            f"Right now it is: {time_str}",
            "Use this to calculate exact times for reminders.",
            "",
        ]
        if mem_str:
            parts.extend([mem_str, ""])
        recent_mem = self._recent_persistent_context()
        if recent_mem:
            parts.extend([recent_mem, ""])
        parts.extend([
            sys_prompt,
            "",
            "[TEXT CHAT MODE]",
            "Reply with concise text. Use tools when they are needed to complete the user's request.",
        ])
        return "\n".join(parts)

    def _ollama_schema(self, schema: dict | None) -> dict:
        if not isinstance(schema, dict):
            return {"type": "object", "properties": {}}
        out = {}
        for key, value in schema.items():
            if key == "type" and isinstance(value, str):
                out[key] = value.lower()
            elif key == "properties" and isinstance(value, dict):
                out[key] = {k: self._ollama_schema(v) for k, v in value.items()}
            elif key == "items":
                out[key] = self._ollama_schema(value)
            elif key in {"description", "enum", "required"}:
                out[key] = value
        if "type" not in out:
            out["type"] = "object"
        if out["type"] == "object" and "properties" not in out:
            out["properties"] = {}
        return out

    def _ollama_tools(self) -> list[dict]:
        tools = []
        for decl in TOOL_DECLARATIONS + self.mcp.declarations:
            tools.append({
                "type": "function",
                "function": {
                    "name": decl["name"],
                    "description": decl.get("description", ""),
                    "parameters": self._ollama_schema(decl.get("parameters")),
                },
            })
        return tools

    def _extract_youtube_url(self, value: str) -> str | None:
        match = _YOUTUBE_URL_RE.search(value or "")
        return match.group(0).rstrip(".,;)") if match else None

    async def _broadcast_jarvis_text(self, text: str) -> None:
        if self._dashboard:
            await self._dashboard.broadcast({
                "type": "log", "speaker": "jarvis",
                "text": text,
                "ts": datetime.now().isoformat(),
            })

    def _remember_youtube_url(self, text: str) -> None:
        url = self._extract_youtube_url(text)
        if url:
            self._last_youtube_url = url

    def _log_memory_message(self, role: str, content: str) -> None:
        add_message(self._memory_session_id, role, content)

    def _remember_latest_youtube_artifact(self) -> bool:
        artifact = latest_artifact("youtube_transcript")
        if not artifact:
            return False
        content = artifact.get("content")
        if content:
            self._last_youtube_transcript_text = str(content)
            self._last_youtube_transcript_path = artifact.get("path")
            self._youtube_excerpt_cache = {}
            if artifact.get("url"):
                self._last_youtube_url = artifact["url"]
            return True
        path = artifact.get("path")
        if not path:
            return False
        self._remember_youtube_transcript_from_result(f"Transcript saved: {path}")
        if artifact.get("url"):
            self._last_youtube_url = artifact["url"]
        return bool(self._last_youtube_transcript_text)

    def _normalize_tool_args(self, name: str, args: dict) -> dict:
        if name != "youtube_video" or not isinstance(args, dict):
            return args

        normalized = dict(args)
        for key in ("url", "query", "text"):
            url = self._extract_youtube_url(str(normalized.get(key) or ""))
            if url:
                normalized["url"] = url
                self._last_youtube_url = url
                return normalized

        action = str(normalized.get("action") or "").strip().lower()
        if action in {"summarize", "transcribe", "get_info", "play"} and not self._last_youtube_url:
            self._remember_latest_youtube_artifact()
        if action in {"summarize", "transcribe", "get_info", "play"} and self._last_youtube_url:
            normalized["url"] = self._last_youtube_url
        return normalized

    def _is_youtube_transcribe_request(self, text: str) -> bool:
        lowered = (text or "").lower()
        return any(
            token in lowered
            for token in ("transcribe", "transcrib", "transcript", "transcrip", "transkrib")
        )

    def _is_current_youtube_request(self, text: str) -> bool:
        lowered = (text or "").lower()
        has_target = any(
            token in lowered
            for token in (
                "youtube", "you tube", "video", "deze", "die", "huidige",
                "open staat", "openstaande", "open heb", "browser",
            )
        )
        has_action = self._is_youtube_transcribe_request(lowered) or any(
            token in lowered
            for token in ("analyse", "analyze", "samenvat", "vat samen", "samen", "waar gaat")
        )
        return has_target and has_action

    def _youtube_action_from_text(self, text: str) -> str:
        return "transcribe" if self._is_youtube_transcribe_request(text) else "summarize"

    def _is_youtube_context_request(self, text: str) -> bool:
        lowered = (text or "").lower()
        if any(
            token in lowered
            for token in (
                "video", "youtube", "transcript", "transcrip", "transcribe",
                "samenvat", "vat samen", "analyse", "analyze", "waar gaat",
                "wat zegt", "wat staat", "hierin", "daarin", "die url",
            )
        ):
            return True
        if self._last_youtube_transcript_text and any(
            token in lowered
            for token in (
                "einde", "laatste", "afgesloten", "afsluiting", "slot",
                "laatst", "daar", "dat", "het", "hij", "zij",
            )
        ):
            return True
        return False

    def _remember_youtube_transcript_from_result(self, result: str) -> None:
        match = re.search(r"Transcript saved:\s*(.+)", result or "")
        if not match:
            return
        path = match.group(1).strip()
        try:
            raw_text = Path(path).read_text(encoding="utf-8")
        except Exception as e:
            LOG.warning(f"Could not read saved YouTube transcript {path}: {e}")
            return

        url_match = re.search(r"^URL\s*:\s*(\S+)", raw_text, re.MULTILINE)
        if url_match:
            self._last_youtube_url = url_match.group(1).strip()

        text = raw_text
        marker = "-" * 50
        if marker in text:
            text = text.split(marker, 2)[-1].strip()
        self._last_youtube_transcript_path = path
        self._last_youtube_transcript_text = text
        self._youtube_excerpt_cache = {}

        if path not in self._registered_artifact_paths:
            add_artifact(
                getattr(self, "_memory_session_id", None),
                kind="youtube_transcript",
                title=None,
                url=self._last_youtube_url,
                path=path,
                summary=text[:1200],
                content=text,
            )
            self._registered_artifact_paths.add(path)

    def _remember_generic_tool_artifacts(self, name: str, args: dict, result: str) -> None:
        text = str(result or "")
        try:
            if name == "browser_control":
                url = args.get("url")
                if not url:
                    match = re.search(r"https?://[^\s)>\]\"']+", text)
                    url = match.group(0).rstrip(".,;)") if match else None
                if url:
                    add_artifact(
                        self._memory_session_id,
                        kind="browser_page",
                        title=str(args.get("query") or args.get("action") or "Browser page"),
                        url=str(url),
                        summary=text[:1200],
                    )

            for key in ("file_path", "path", "destination"):
                value = args.get(key)
                if value:
                    add_artifact(
                        self._memory_session_id,
                        kind="file",
                        title=Path(str(value)).name,
                        path=str(value),
                        summary=f"{name} {args.get('action') or ''} {text[:900]}".strip(),
                    )

            for raw_path in re.findall(r"(?:(?:/Users|/tmp|/private/tmp)/[^\s,;]+)", text):
                path = raw_path.rstrip(".,;)")
                add_artifact(
                    self._memory_session_id,
                    kind="file",
                    title=Path(path).name,
                    path=path,
                    summary=f"{name} result",
                )
        except Exception as e:
            LOG.warning(f"Could not register generic tool artifact for {name}: {e}")

    def _youtube_transcript_context_for_live(self) -> str:
        transcript = self._last_youtube_transcript_text or ""
        if not transcript:
            return ""
        excerpt = transcript[:20000]
        suffix = "\n\n[Transcript continues in saved file.]" if len(transcript) > len(excerpt) else ""
        return (
            "\n[LAST YOUTUBE TRANSCRIPT CONTEXT]\n"
            f"URL: {self._last_youtube_url or 'unknown'}\n"
            f"Transcript file reference: {self._last_youtube_transcript_path or 'unknown'}\n"
            "The transcript text below is loaded from Jarvis persistent memory, not from filesystem access. "
            "Do not call filesystem/MCP tools to read the transcript file unless the user explicitly asks to open the file itself. "
            "The user may ask follow-up voice questions about this video. "
            "Answer from this transcript context and do not claim the URL or transcript is missing.\n\n"
            f"{excerpt}{suffix}\n"
            "[END LAST YOUTUBE TRANSCRIPT CONTEXT]\n"
        )

    async def _send_youtube_context_to_live(self) -> None:
        if not self.session:
            return
        ctx = self._youtube_transcript_context_for_live()
        if not ctx:
            return
        try:
            await self.session.send_client_content(
                turns={"parts": [{"text": ctx}]},
                turn_complete=False,
            )
            LOG.info("Sent latest YouTube transcript context to Gemini Live session.")
        except Exception as e:
            LOG.warning(f"Could not send YouTube transcript context to Gemini Live: {e}")

    def _youtube_transcript_context(self, query: str) -> str:
        if not self._last_youtube_transcript_text and self._is_youtube_context_request(query):
            self._remember_latest_youtube_artifact()
        transcript = self._last_youtube_transcript_text or ""
        if not transcript or not self._is_youtube_context_request(query):
            return ""

        max_chars = 30000
        cache_key = (hash(transcript), (query or "").lower()[:240])
        cache = getattr(self, "_youtube_excerpt_cache", {})
        excerpt = cache.get(cache_key)
        if excerpt is None:
            if len(transcript) <= max_chars:
                excerpt = transcript
            else:
                query_words = {
                    w.lower()
                    for w in re.findall(r"[A-Za-zÀ-ÿ0-9]{4,}", query or "")
                    if w.lower() not in {"youtube", "video", "transcript", "transcribe"}
                }
                chunk_size = 3500
                selected: list[str] = []
                if query_words:
                    best: list[tuple[int, int, str]] = []
                    for idx, start in enumerate(range(0, len(transcript), chunk_size)):
                        chunk = transcript[start:start + chunk_size]
                        low = chunk.lower()
                        score = sum(low.count(word) for word in query_words)
                        if score > 0:
                            best.append((score, idx, chunk))
                            best = sorted(best, reverse=True)[:6]
                    selected = [chunk for _, _, chunk in best]
                if not selected:
                    selected = [
                        transcript[i:i + chunk_size]
                        for i in range(0, min(len(transcript), chunk_size * 6), chunk_size)
                    ]
                excerpt = "\n\n[...]\n\n".join(selected)[:max_chars]
            cache[cache_key] = excerpt
            self._youtube_excerpt_cache = cache

        path = self._last_youtube_transcript_path or "unknown"
        url = self._last_youtube_url or "unknown"
        return (
            "\n\n[LAST YOUTUBE TRANSCRIPT CONTEXT]\n"
            f"URL: {url}\n"
            f"Transcript file reference: {path}\n"
            "The transcript text below is loaded from Jarvis persistent memory, not from filesystem access. "
            "Do not call filesystem/MCP tools to read the transcript file unless the user explicitly asks to open the file itself. "
            "Use this transcript context to answer follow-up questions about the video. "
            "If the excerpt is insufficient, say what extra part is needed.\n\n"
            f"{excerpt}\n"
            "[END LAST YOUTUBE TRANSCRIPT CONTEXT]\n"
        )

    def _persistent_memory_context(self, query: str) -> str:
        rows = search_memory_sources(query, limit=5)
        if not rows:
            return ""
        lines = ["\n[RELEVANT PERSISTENT MEMORY]"]
        for row in rows:
            source = f"{row.get('source_type')}#{row.get('source_id')}"
            snippet = str(row.get("snippet") or "").replace("\n", " ")
            created = row.get("created_at") or "unknown time"
            details = ""
            if row.get("source_type") == "message":
                details = f"{row.get('role') or 'message'}"
            elif row.get("source_type") == "tool_call":
                details = f"tool={row.get('name') or 'unknown'}"
            elif row.get("source_type") == "artifact":
                label = row.get("title") or row.get("url") or row.get("path") or row.get("kind")
                details = f"{row.get('kind') or 'artifact'}"
                if label:
                    details += f" label={label}"
                if row.get("url"):
                    details += f" url={row.get('url')}"
                if row.get("path"):
                    details += f" path={row.get('path')}"
            lines.append(f"- {source} {created} {details}: {snippet}")
        lines.append(
            "Use these only as sourced prior context. If relevance is weak, ask a clarifying question."
        )
        lines.append("[END RELEVANT PERSISTENT MEMORY]\n")
        return "\n".join(lines)

    def _format_memory_hits(self, query: str, limit: int = 6) -> str:
        rows = search_memory_sources(query, limit=limit)
        if not rows:
            return f"Ik vind geen opgeslagen geheugen over: {query}"

        lines = [f"Ik vond dit in het lokale geheugen over: {query}"]
        for idx, row in enumerate(rows, 1):
            source_type = row.get("source_type")
            source_id = row.get("source_id")
            created = row.get("created_at") or "onbekende tijd"
            snippet = " ".join(str(row.get("snippet") or "").split())
            if len(snippet) > 260:
                snippet = snippet[:257].rstrip() + "..."

            if source_type == "message":
                label = f"message#{source_id}, {row.get('role')}, {created}"
            elif source_type == "tool_call":
                label = f"tool_call#{source_id}, {row.get('name')}, {created}"
            elif source_type == "artifact":
                label = f"artifact#{source_id}, {row.get('kind')}, {created}"
            else:
                label = f"{source_type}#{source_id}, {created}"

            lines.append(f"{idx}. {label}: {snippet}")
            if row.get("url"):
                lines.append(f"   URL: {row.get('url')}")
            if row.get("path"):
                lines.append(f"   Bestand: {row.get('path')}")
        return "\n".join(lines)

    def _parse_memory_source_ref(self, text: str) -> tuple[str, int] | None:
        match = re.search(r"\b(message|bericht|tool_call|tool-call|tool|artifact|artefact)#?\s*(\d+)\b", text or "", re.IGNORECASE)
        if not match:
            return None
        raw_type = match.group(1).lower()
        source_id = int(match.group(2))
        if raw_type == "bericht":
            source_type = "message"
        elif raw_type in {"tool-call", "tool"}:
            source_type = "tool_call"
        elif raw_type == "artefact":
            source_type = "artifact"
        else:
            source_type = raw_type
        return source_type, source_id

    def _source_detail_text(self, source_type: str, source_id: int) -> str:
        row = get_source(source_type, source_id)
        if not row:
            return f"Ik vind geen bron {source_type}#{source_id} in het geheugen."

        lines = [f"Bron {source_type}#{source_id}"]
        created = row.get("created_at")
        if created:
            lines.append(f"Datum: {created}")
        if source_type == "message":
            lines.append(f"Rol: {row.get('role')}")
            content = str(row.get("content") or "")
            lines.append(f"Tekst: {content[:1200]}")
        elif source_type == "tool_call":
            lines.append(f"Tool: {row.get('name')}")
            if row.get("args_json"):
                lines.append(f"Args: {row.get('args_json')}")
            result = str(row.get("result_text") or "")
            if result:
                lines.append(f"Resultaat: {result[:1200]}")
        elif source_type == "artifact":
            lines.append(f"Soort: {row.get('kind')}")
            if row.get("title"):
                lines.append(f"Titel: {row.get('title')}")
            if row.get("url"):
                lines.append(f"URL: {row.get('url')}")
            if row.get("path"):
                lines.append(f"Bestand: {row.get('path')}")
            summary = str(row.get("summary") or "")
            if summary:
                lines.append(f"Samenvatting: {summary[:1200]}")
            content = str(row.get("content") or "")
            if content and content != summary:
                lines.append(f"Content: {content[:1200]}")
        return "\n".join(lines)

    def _format_source_list(self, source_type: str | None = None, kind: str | None = None, limit: int = 10) -> str:
        rows = list_sources(source_type=source_type, kind=kind, limit=limit)
        if not rows:
            label = kind or source_type or "bronnen"
            return f"Ik vind geen opgeslagen {label}."

        lines = ["Laatste opgeslagen bronnen:"]
        for row in rows:
            st = row.get("source_type")
            sid = row.get("source_id")
            created = row.get("created_at") or "onbekende tijd"
            if st == "message":
                content = " ".join(str(row.get("content") or "").split())[:180]
                label = f"message#{sid} {row.get('role')} {created}: {content}"
            elif st == "tool_call":
                result = " ".join(str(row.get("result_text") or "").split())[:160]
                label = f"tool_call#{sid} {row.get('name')} {created}: {result}"
            else:
                title = row.get("title") or row.get("url") or row.get("path") or row.get("kind")
                label = f"artifact#{sid} {row.get('kind')} {created}: {title}"
            lines.append(f"- {label}")
        return "\n".join(lines)

    def _memory_list_request_from_text(self, text: str) -> tuple[str | None, str | None, int] | None:
        low = (text or "").lower()
        if not any(trigger in low for trigger in ("toon laatste", "laatste bronnen", "toon alle", "list memory", "show recent memory")):
            return None

        limit_match = re.search(r"\b(\d{1,2})\b", low)
        limit = int(limit_match.group(1)) if limit_match else 10
        if "bericht" in low or "message" in low:
            return "message", None, limit
        if "tool" in low:
            return "tool_call", None, limit
        if "user_note" in low or "user notes" in low or "notities" in low:
            return "artifact", "user_note", limit
        if "youtube" in low or "transcript" in low:
            return "artifact", "youtube_transcript", limit
        if "artefact" in low or "artifact" in low or "bestand" in low or "bron" in low:
            return "artifact", None, limit
        return None, None, limit

    def _memory_source_request_from_text(self, text: str) -> tuple[str, int] | None:
        low = (text or "").lower()
        if not any(trigger in low for trigger in ("toon bron", "laat bron", "show source", "show memory source")):
            return None
        return self._parse_memory_source_ref(text)

    def _memory_delete_request_from_text(self, text: str) -> tuple[str, int] | None:
        low = (text or "").lower()
        if not any(trigger in low for trigger in ("vergeet", "verwijder", "delete memory", "forget")):
            return None
        return self._parse_memory_source_ref(text)

    def _memory_forget_preview_query_from_text(self, text: str) -> str | None:
        cleaned = (text or "").strip()
        low = cleaned.lower()
        triggers = [
            "vergeet alles over",
            "verwijder alles over",
            "delete memory about",
            "forget everything about",
            "forget about",
        ]
        for trigger in triggers:
            if trigger in low and not self._parse_memory_source_ref(cleaned):
                idx = low.index(trigger) + len(trigger)
                query = cleaned[idx:].strip(" ?.:;,-")
                return query or None
        return None

    def _format_forget_preview(self, query: str, limit: int = 8) -> str:
        rows = search_memory_sources(query, limit=limit)
        if not rows:
            return f"Ik vind geen geheugenbronnen om te verwijderen over: {query}"

        lines = [
            f"Ik verwijder niets automatisch voor: {query}",
            "Dit zijn mogelijke bronnen. Verwijder exact met bijvoorbeeld: vergeet artifact#7",
        ]
        for row in rows:
            source_type = row.get("source_type")
            source_id = row.get("source_id")
            created = row.get("created_at") or "onbekende tijd"
            snippet = " ".join(str(row.get("snippet") or "").split())
            if len(snippet) > 220:
                snippet = snippet[:217].rstrip() + "..."
            if source_type == "message":
                label = f"message#{source_id} {row.get('role')} {created}"
            elif source_type == "tool_call":
                label = f"tool_call#{source_id} {row.get('name')} {created}"
            else:
                label = f"artifact#{source_id} {row.get('kind')} {created}"
            lines.append(f"- {label}: {snippet}")
        return "\n".join(lines)

    async def _answer_memory_source_request(self, source_type: str, source_id: int, speak_response: bool = False) -> None:
        answer = self._source_detail_text(source_type, source_id)
        LOG.info(f"🤖 Jarvis (Memory): {answer}")
        self._log_memory_message("assistant", answer)
        self.ui.write_log(f"Jarvis: {answer}")
        if speak_response:
            self.speak(answer)
        await self._broadcast_jarvis_text(answer)

    async def _answer_memory_list_request(
        self,
        source_type: str | None,
        kind: str | None,
        limit: int,
        speak_response: bool = False,
    ) -> None:
        answer = self._format_source_list(source_type=source_type, kind=kind, limit=limit)
        LOG.info(f"🤖 Jarvis (Memory): {answer}")
        self._log_memory_message("assistant", answer)
        self.ui.write_log(f"Jarvis: {answer}")
        if speak_response:
            self.speak(answer)
        await self._broadcast_jarvis_text(answer)

    async def _answer_memory_delete_request(self, source_type: str, source_id: int, speak_response: bool = False) -> None:
        if delete_source(source_type, source_id):
            answer = f"Verwijderd uit geheugen: {source_type}#{source_id}."
        else:
            answer = f"Ik kon {source_type}#{source_id} niet vinden of niet verwijderen."
        LOG.info(f"🤖 Jarvis (Memory): {answer}")
        self._log_memory_message("assistant", answer)
        self.ui.write_log(f"Jarvis: {answer}")
        if speak_response:
            self.speak(answer)
        await self._broadcast_jarvis_text(answer)

    async def _answer_memory_forget_preview(self, query: str, speak_response: bool = False) -> None:
        answer = self._format_forget_preview(query)
        LOG.info(f"🤖 Jarvis (Memory): {answer}")
        self._log_memory_message("assistant", answer)
        self.ui.write_log(f"Jarvis: {answer}")
        if speak_response:
            self.speak(answer)
        await self._broadcast_jarvis_text(answer)

    def _memory_query_from_text(self, text: str) -> str | None:
        cleaned = (text or "").strip()
        low = cleaned.lower()
        triggers = [
            "wat weet je nog over",
            "wat herinner je je over",
            "wat herinner jij je over",
            "zoek in je geheugen naar",
            "zoek geheugen naar",
            "toon geheugen over",
            "show memory about",
            "what do you remember about",
            "what did i say about",
        ]
        for trigger in triggers:
            if trigger in low:
                idx = low.index(trigger) + len(trigger)
                query = cleaned[idx:].strip(" ?.:;,-")
                return query or "recente context"
        if low in {"toon bronnen", "laat bronnen zien", "show memory sources", "toon geheugen"}:
            return "recente context"
        return None

    def _explicit_memory_note_from_text(self, text: str) -> str | None:
        cleaned = (text or "").strip()
        low = cleaned.lower()
        triggers = [
            "onthoud dat",
            "herinner dat",
            "sla op dat",
            "remember that",
            "save this memory",
        ]
        for trigger in triggers:
            if low.startswith(trigger):
                note = cleaned[len(trigger):].strip(" .,:;-")
                return note or None
        return None

    async def _remember_explicit_note(self, note: str, speak_response: bool = False) -> None:
        artifact_id = add_artifact(
            self._memory_session_id,
            kind="user_note",
            title="Explicit user memory",
            summary=note,
        )
        if artifact_id:
            answer = f"Opgeslagen in geheugen als user_note#{artifact_id}."
        else:
            answer = "Ik kon dit niet opslaan in het geheugen."
        LOG.info(f"🤖 Jarvis (Memory): {answer}")
        self._log_memory_message("assistant", answer)
        self.ui.write_log(f"Jarvis: {answer}")
        if speak_response:
            self.speak(answer)
        await self._broadcast_jarvis_text(answer)

    async def _answer_memory_query(self, query: str, speak_response: bool = False) -> None:
        if query == "recente context":
            answer = recent_context(limit=12, max_chars=3500) or "Er staat nog geen recente context in het geheugen."
        else:
            answer = self._format_memory_hits(query)
        LOG.info(f"🤖 Jarvis (Memory): {answer}")
        self._log_memory_message("assistant", answer)
        self.ui.write_log(f"Jarvis: {answer}")
        if speak_response:
            self.speak(answer)
        await self._broadcast_jarvis_text(answer)

    async def _handle_memory_command(self, text: str, speak_response: bool = False) -> bool:
        explicit_note = self._explicit_memory_note_from_text(text)
        if explicit_note:
            await self._remember_explicit_note(explicit_note, speak_response=speak_response)
            return True

        source_request = self._memory_source_request_from_text(text)
        if source_request:
            await self._answer_memory_source_request(*source_request, speak_response=speak_response)
            return True

        list_request = self._memory_list_request_from_text(text)
        if list_request:
            await self._answer_memory_list_request(*list_request, speak_response=speak_response)
            return True

        forget_preview = self._memory_forget_preview_query_from_text(text)
        if forget_preview:
            await self._answer_memory_forget_preview(forget_preview, speak_response=speak_response)
            return True

        delete_request = self._memory_delete_request_from_text(text)
        if delete_request:
            await self._answer_memory_delete_request(*delete_request, speak_response=speak_response)
            return True

        memory_query = self._memory_query_from_text(text)
        if memory_query:
            await self._answer_memory_query(memory_query, speak_response=speak_response)
            return True

        return False

    def _recent_persistent_context(self) -> str:
        ctx = recent_context(limit=10, max_chars=2500)
        if not ctx:
            return ""
        return (
            ctx
            + "\nUse this only for continuity and source-grounded recall. "
            "Fresh user instructions override old memory.\n"
        )

    async def _run_direct_youtube_transcribe(self, url: str) -> str:
        fc = SimpleNamespace(
            id="direct_youtube_transcribe",
            name="youtube_video",
            args={"action": "transcribe", "url": url, "save": True},
        )
        fr = await self._execute_tool(fc)
        response = getattr(fr, "response", None) or {}
        result = str(response.get("result", str(response))).strip()
        self._remember_youtube_transcript_from_result(result)
        await self._send_youtube_context_to_live()
        return result

    async def _run_current_youtube_action(self, action: str) -> str:
        fc = SimpleNamespace(
            id=f"direct_current_youtube_{action}",
            name="youtube_video",
            args={"action": action, "save": True},
        )
        fr = await self._execute_tool(fc)
        response = getattr(fr, "response", None) or {}
        result = str(response.get("result", str(response))).strip()
        if action == "transcribe":
            self._remember_youtube_transcript_from_result(result)
            await self._send_youtube_context_to_live()
        return result

    async def _handle_voice_youtube_shortcut(self, text: str) -> bool:
        if not self._is_current_youtube_request(text):
            return False
        action = self._youtube_action_from_text(text)
        try:
            result = await self._run_current_youtube_action(action)
            if action == "transcribe":
                spoken = (
                    "Ik heb de openstaande YouTube-video getranscribeerd, sir. "
                    "De volledige transcriptie is opgeslagen en ik kan er nu vragen over beantwoorden."
                )
            else:
                spoken = result[:1800]
            LOG.info(f"🤖 Jarvis shortcut: {spoken}")
            self.ui.write_log(f"Jarvis: {spoken}")
            self.speak(spoken)
        except Exception as e:
            LOG.error(f"❌ Current YouTube shortcut failed: {e}\n{traceback.format_exc()}")
            self.speak(f"Het verwerken van de openstaande YouTube-video is mislukt, sir: {e}")
        return True

    async def _handle_ollama_text_command(self, text: str, source: str = "UI") -> None:
        text = (text or "").strip()
        if not text:
            return
        self._remember_youtube_url(text)

        LOG.info(f"🗣️  You ({source}/Ollama): {text}")
        self._log_memory_message("user", text)
        if source != "UI":
            self.ui.write_log(f"You: {text}")
        if self._dashboard and source != "UI":
            await self._dashboard.broadcast({
                "type": "log", "speaker": "user",
                "text": text,
                "ts": datetime.now().isoformat(),
            })

        self.ui.set_state("THINKING")
        try:
            if await self._handle_memory_command(text):
                return
        except Exception as e:
            LOG.error(f"❌ Memory command failed: {e}\n{traceback.format_exc()}")
            self.ui.write_log(f"ERR: Memory command — {str(e)[:160]}")
            return

        if self._is_current_youtube_request(text) and not self._extract_youtube_url(text):
            try:
                action = self._youtube_action_from_text(text)
                answer = await self._run_current_youtube_action(action)
                LOG.info(f"🤖 Jarvis (Ollama): {answer}")
                self._log_memory_message("assistant", answer)
                self.ui.write_log(f"Jarvis: {answer}")
                if self._dashboard:
                    await self._dashboard.broadcast({
                        "type": "log", "speaker": "jarvis",
                        "text": answer,
                        "ts": datetime.now().isoformat(),
                    })
            except Exception as e:
                LOG.error(f"❌ Current YouTube text shortcut failed: {e}\n{traceback.format_exc()}")
                self.ui.write_log(f"ERR: YouTube current video — {str(e)[:160]}")
            finally:
                if not self.ui.muted:
                    self.ui.set_state("LISTENING")
            return

        if self._is_youtube_transcribe_request(text) and self._last_youtube_url:
            try:
                answer = await self._run_direct_youtube_transcribe(self._last_youtube_url)
                LOG.info(f"🤖 Jarvis (Ollama): {answer}")
                self._log_memory_message("assistant", answer)
                self.ui.write_log(f"Jarvis: {answer}")
                if self._dashboard:
                    await self._dashboard.broadcast({
                        "type": "log", "speaker": "jarvis",
                        "text": answer,
                        "ts": datetime.now().isoformat(),
                    })
            except Exception as e:
                LOG.error(f"❌ Direct YouTube transcribe failed: {e}\n{traceback.format_exc()}")
                self.ui.write_log(f"ERR: YouTube transcribe — {str(e)[:160]}")
            finally:
                if not self.ui.muted:
                    self.ui.set_state("LISTENING")
            return

        messages = [
            {
                "role": "system",
                "content": (
                    self._text_system_prompt()
                    + self._youtube_transcript_context(text)
                    + self._persistent_memory_context(text)
                ),
            },
            {"role": "user", "content": text},
        ]
        tools = self._ollama_tools()

        try:
            answer = ""
            for _ in range(6):
                result = await asyncio.to_thread(call_llm, messages, tools, 240)
                answer = result.get("content") or ""
                tool_calls = result.get("tool_calls") or []
                if not tool_calls:
                    break

                messages.append({
                    "role": "assistant",
                    "content": answer,
                    "tool_calls": tool_calls,
                })
                for tc in tool_calls:
                    fn = tc.get("function", {})
                    name = fn.get("name", "")
                    args = fn.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except json.JSONDecodeError:
                            args = {}
                    args = self._normalize_tool_args(name, args)
                    fc = SimpleNamespace(
                        id=tc.get("id", name),
                        name=name,
                        args=args,
                    )
                    fr = await self._execute_tool(fc)
                    response = getattr(fr, "response", None) or {}
                    tool_result = response.get("result", str(response))
                    if name == "youtube_video" and str(args.get("action") or "").lower() == "transcribe":
                        self._remember_youtube_transcript_from_result(str(tool_result))
                        await self._send_youtube_context_to_live()
                    if name == "youtube_video" and str(args.get("action") or "").lower() in {"summarize", "transcribe"}:
                        answer = str(tool_result).strip()
                        tool_calls = []
                        break
                    messages.append({
                        "role": "tool",
                        "content": str(tool_result),
                        "tool_name": name,
                    })
                if answer and not tool_calls:
                    break

            answer = (answer or "").strip()
            if not answer:
                answer = "Sir, I completed the request."

            LOG.info(f"🤖 Jarvis (Ollama): {answer}")
            self._log_memory_message("assistant", answer)
            self.ui.write_log(f"Jarvis: {answer}")
            if self._dashboard:
                await self._dashboard.broadcast({
                    "type": "log", "speaker": "jarvis",
                    "text": answer,
                    "ts": datetime.now().isoformat(),
                })
        except Exception as e:
            LOG.error(f"❌ Ollama text chat failed: {e}\n{traceback.format_exc()}")
            self.ui.write_log(f"ERR: Ollama chat — {str(e)[:160]}")
        finally:
            if not self.ui.muted:
                self.ui.set_state("LISTENING")

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        name = fc.name
        args = dict(fc.args or {})
        args = self._normalize_tool_args(name, args)

        LOG.info(f"🔧 {name}  {args}")
        self.ui.write_log(f"TOOL: {name} {args}")
        self.ui.set_state("THINKING")

        # MCP tools (prefixed mcp__<server>__<tool>) are routed to their server.
        if self.mcp.owns(name):
            try:
                result = await self.mcp.call(name, args)
            except Exception as e:
                result = f"MCP tool '{name}' failed: {e}"
                LOG.error(f"❌ {name} failed: {e}\n{traceback.format_exc()}")
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            add_tool_call(self._memory_session_id, name, args, str(result))
            LOG.info(f"📤 {name} → {str(result)[:80]}")
            return types.FunctionResponse(
                id=fc.id, name=name, response={"result": result}
            )

        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            if key and value:
                update_memory({category: {key: {"value": value}}})
                LOG.info(f"💾 save_memory: {category}/{key} = {value}")
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": "ok", "silent": True}
            )

        loop   = asyncio.get_event_loop()
        result = "Done."

        try:
            if name == "open_app":
                r = await loop.run_in_executor(None, lambda: open_app(parameters=args, response=None, player=self.ui))
                result = r or f"Opened {args.get('app_name')}."

            elif name == "weather_report":
                r = await loop.run_in_executor(None, lambda: weather_action(parameters=args, player=self.ui))
                result = r or "Weather delivered."

            elif name == "browser_control":
                r = await loop.run_in_executor(None, lambda: browser_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "file_controller":
                r = await loop.run_in_executor(None, lambda: file_controller(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "send_message":
                r = await loop.run_in_executor(None, lambda: send_message(parameters=args, response=None, player=self.ui, session_memory=None))
                result = r or f"Message sent to {args.get('receiver')}."

            elif name == "reminder":
                r = await loop.run_in_executor(None, lambda: reminder(parameters=args, response=None, player=self.ui))
                result = r or "Reminder set."

            elif name == "youtube_video":
                r = await loop.run_in_executor(None, lambda: youtube_video(parameters=args, response=None, player=self.ui))
                result = r or "Done."

            elif name == "screen_process":
                threading.Thread(
                    target=screen_process,
                    kwargs={"parameters": args, "response": None,
                            "player": self.ui, "session_memory": None},
                    daemon=True
                ).start()
                result = "Vision module activated. Stay completely silent — vision module will speak directly."

            elif name == "computer_settings":
                r = await loop.run_in_executor(None, lambda: computer_settings(parameters=args, response=None, player=self.ui))
                result = r or "Done."

            elif name == "desktop_control":
                r = await loop.run_in_executor(None, lambda: desktop_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "code_helper":
                r = await loop.run_in_executor(None, lambda: code_helper(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "dev_agent":
                r = await loop.run_in_executor(None, lambda: dev_agent(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "web_search":
                r = await loop.run_in_executor(None, lambda: web_search_action(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "cgm_reader":
                r = await loop.run_in_executor(None, lambda: cgm_reader(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "file_processor":
                if not args.get("file_path") and self.ui.current_file:
                    args["file_path"] = self.ui.current_file
                r = await loop.run_in_executor(
                    None,
                    lambda: file_processor(parameters=args, player=self.ui, speak=self.speak)
                )
                result = r or "Done."

            elif name == "computer_control":
                r = await loop.run_in_executor(None, lambda: computer_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "game_updater":
                r = await loop.run_in_executor(None, lambda: game_updater(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "flight_finder":
                r = await loop.run_in_executor(None, lambda: flight_finder(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "shutdown_jarvis":
                self.ui.write_log("SYS: Shutdown requested.")
                self.speak("Goodbye, sir.")
                def _shutdown():
                    import time, os
                    time.sleep(1)
                    os._exit(0)
                threading.Thread(target=_shutdown, daemon=True).start()

            else:
                result = f"Unknown tool: {name}"

        except Exception as e:
            result = f"Tool '{name}' failed: {e}"
            LOG.error(f"❌ {name} failed: {e}\n{traceback.format_exc()}")
            self.speak_error(name, e)

        if not self.ui.muted:
            self.ui.set_state("LISTENING")

        add_tool_call(self._memory_session_id, name, args, str(result))
        if name == "youtube_video" and str(args.get("action") or "").lower() == "transcribe":
            artifact = parse_youtube_transcript_result(str(result))
            if artifact:
                transcript_content = None
                if artifact.get("path"):
                    try:
                        raw_text = Path(str(artifact.get("path"))).read_text(encoding="utf-8")
                        marker = "-" * 50
                        transcript_content = raw_text.split(marker, 2)[-1].strip() if marker in raw_text else raw_text
                    except Exception as e:
                        LOG.warning(f"Could not read transcript for DB content: {e}")
                add_artifact(
                    self._memory_session_id,
                    kind="youtube_transcript",
                    title=artifact.get("title"),
                    url=artifact.get("url") or args.get("url") or self._last_youtube_url,
                    path=artifact.get("path"),
                    summary=(transcript_content or str(result))[:1200],
                    content=transcript_content,
                )
        elif name in {"browser_control", "file_controller", "file_processor", "screen_process", "code_helper", "dev_agent"}:
            self._remember_generic_tool_artifacts(name, args, str(result))

        LOG.info(f"📤 {name} → {str(result)[:80]}")
        return types.FunctionResponse(
            id=fc.id, name=name,
            response={"result": result}
        )

    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            await self.session.send_realtime_input(media=msg)

    async def _listen_audio(self):
        print("[JARVIS] 🎤 Mic started")
        loop = asyncio.get_event_loop()

        def callback(indata, frames, time_info, status):
            with self._speaking_lock:
                jarvis_speaking = self._is_speaking
            if not jarvis_speaking and not self.ui.muted and not self._phone_active:
                data = indata.tobytes()
                loop.call_soon_threadsafe(
                    self.out_queue.put_nowait,
                    {"data": data, "mime_type": "audio/pcm"}
                )

        # A transient Core Audio glitch (PortAudio -9986, e.g. Bluetooth/output
        # device switching) used to crash the whole TaskGroup and force a full
        # reconnect — including reloading every MCP server. Instead, retry the
        # mic stream in place with backoff so the live session survives.
        backoff = 0.5
        while True:
            try:
                with sd.InputStream(
                    samplerate=SEND_SAMPLE_RATE,
                    channels=CHANNELS,
                    dtype="int16",
                    blocksize=CHUNK_SIZE,
                    callback=callback,
                ):
                    print("[JARVIS] 🎤 Mic stream open")
                    backoff = 0.5  # recovered — reset backoff
                    while True:
                        await asyncio.sleep(0.1)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                LOG.error(f"❌ Mic stream error: {e} — retrying in {backoff:.1f}s")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 5.0)

    async def _receive_audio(self):
        print("[JARVIS] 👂 Recv started")
        out_buf, in_buf = [], []

        try:
            while True:
                async for response in self.session.receive():

                    if response.data:
                        if self._turn_done_event and self._turn_done_event.is_set():
                            self._turn_done_event.clear()
                        self.audio_in_queue.put_nowait(response.data)

                    if response.server_content:
                        sc = response.server_content

                        if sc.output_transcription and sc.output_transcription.text:
                            txt = _clean_transcript(sc.output_transcription.text)
                            if txt:
                                out_buf.append(txt)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = _clean_transcript(sc.input_transcription.text)
                            if txt:
                                in_buf.append(txt)

                        if sc.turn_complete:
                            if self._turn_done_event:
                                self._turn_done_event.set()

                            full_in = " ".join(in_buf).strip()
                            if full_in:
                                LOG.info(f"🗣️  You: {full_in}")
                                self._log_memory_message("user", full_in)
                                self.ui.write_log(f"You: {full_in}")
                                if self._dashboard:
                                    asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "user",
                                        "text": full_in,
                                        "ts": datetime.now().isoformat(),
                                    }))
                                try:
                                    handled_memory = await self._handle_memory_command(full_in, speak_response=True)
                                except Exception as e:
                                    handled_memory = False
                                    LOG.error(f"❌ Voice memory command failed: {e}\n{traceback.format_exc()}")
                                    self.ui.write_log(f"ERR: Voice memory — {str(e)[:160]}")
                                if handled_memory:
                                    in_buf = []
                                    out_buf = []
                                    continue
                                if self._is_current_youtube_request(full_in):
                                    asyncio.create_task(self._handle_voice_youtube_shortcut(full_in))
                            in_buf = []

                            full_out = " ".join(out_buf).strip()
                            if full_out:
                                LOG.info(f"🤖 Jarvis: {full_out}")
                                self._log_memory_message("assistant", full_out)
                                self.ui.write_log(f"Jarvis: {full_out}")
                                if self._dashboard:
                                    asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "jarvis",
                                        "text": full_out,
                                        "ts": datetime.now().isoformat(),
                                    }))
                            out_buf = []

                    if response.tool_call:
                        fn_responses = []
                        for fc in response.tool_call.function_calls:
                            LOG.info(f"📞 {fc.name}")
                            fr = await self._execute_tool(fc)
                            fn_responses.append(fr)
                        await self.session.send_tool_response(
                            function_responses=fn_responses
                        )
        except Exception as e:
            if _is_live_deadline_error(e):
                LOG.warning("Live session deadline expired; reconnecting.")
                raise LiveSessionExpired(str(e)) from None
            LOG.error(f"❌ Session error: {e}\n{traceback.format_exc()}")
            raise

    async def _play_audio(self):
        print("[JARVIS] 🔊 Play started")

        stream = sd.RawOutputStream(
            samplerate=RECEIVE_SAMPLE_RATE,
            channels=CHANNELS,
            dtype="int16",
            blocksize=CHUNK_SIZE,
        )
        stream.start()

        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        self.audio_in_queue.get(),
                        timeout=0.1
                    )
                except asyncio.TimeoutError:
                    if (
                        self._turn_done_event
                        and self._turn_done_event.is_set()
                        and self.audio_in_queue.empty()
                    ):
                        self.set_speaking(False)
                        self._turn_done_event.clear()
                    continue
                self.set_speaking(True)
                await asyncio.to_thread(stream.write, chunk)
        except Exception as e:
            LOG.error(f"❌ Play: {e}")
            raise
        finally:
            self.set_speaking(False)
            stream.stop()
            stream.close()

    async def _relay_phone_audio(self) -> None:
        """Forward phone mic PCM chunks from dashboard queue into the Gemini Live session."""
        q = self._dashboard._phone_audio_queue
        while True:
            try:
                chunk = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                # No audio for 1 s → phone mic inactive, give PC mic back
                self._phone_active = False
                continue
            self._phone_active = True   # phone is streaming — silence PC mic
            with self._speaking_lock:
                speaking = self._is_speaking
            if not speaking and not self.ui.muted:
                try:
                    self.out_queue.put_nowait(chunk)
                except asyncio.QueueFull:
                    pass

    def _on_phone_connected(self) -> None:
        self.ui.write_log("SYS: Phone connected via Remote Dashboard.")
        self.ui.notify_phone_connected()

    # ── dashboard command relay ─────────────────────────────────────────────

    async def _process_dashboard_commands(self) -> None:
        while True:
            try:
                text = await asyncio.wait_for(
                    self._dashboard._command_queue.get(), timeout=0.5
                )
                if not text:
                    continue
                if self._text_chat_provider() == "ollama":
                    await self._handle_ollama_text_command(text, source="Web")
                else:
                    # Wait up to 8s for Gemini Live session to become ready after a wake.
                    for _ in range(80):
                        if self.session:
                            break
                        await asyncio.sleep(0.1)
                    if self.session:
                        await self._handle_gemini_text_command(text, source="Web")
                    else:
                        LOG.warning(f"Dashboard dropped command (no session): {text}")
            except asyncio.TimeoutError:
                pass
            except Exception as e:
                LOG.error(f"Dashboard command error: {e}")
                await asyncio.sleep(0.5)

    # ── main loop ───────────────────────────────────────────────────────────

    async def run(self):
        self._loop = asyncio.get_event_loop()

        client = genai.Client(
            api_key=_get_api_key(),
            http_options={"api_version": "v1beta"}
        )

        # Start MCP servers once; tools persist across Live reconnects.
        try:
            await self.mcp.start()
        except Exception as e:
            LOG.error(f"❌ MCP startup failed: {e}")

        # Start dashboard (optional — needs: pip install fastapi "uvicorn[standard]" cryptography)
        try:
            from dashboard.server import DashboardServer
            self._dashboard = DashboardServer()
            self._dashboard.set_connect_callback(self._on_phone_connected)
            asyncio.create_task(self._dashboard.serve())
            # Runs for the whole lifetime, not just inside an active session
            asyncio.create_task(self._process_dashboard_commands())
        except Exception as e:
            LOG.warning(f"Dashboard disabled: {e}")
            self._dashboard = None

        while True:
            try:
                LOG.info("Connecting...")
                self.ui.set_state("THINKING")
                config = self._build_config()

                async with (
                    client.aio.live.connect(model=LIVE_MODEL, config=config) as session,
                    asyncio.TaskGroup() as tg,
                ):
                    self.session          = session
                    self.audio_in_queue   = asyncio.Queue()
                    self.out_queue        = asyncio.Queue(maxsize=200)
                    self._turn_done_event = asyncio.Event()

                    LOG.info("✅ Connected — JARVIS online.")
                    self.ui.set_state("LISTENING")
                    self.ui.write_log("SYS: JARVIS online.")

                    if self._dashboard:
                        await self._dashboard.broadcast({"type": "status", "state": "active"})

                    tg.create_task(self._send_realtime())
                    tg.create_task(self._listen_audio())
                    tg.create_task(self._receive_audio())
                    tg.create_task(self._play_audio())
                    if self._dashboard:
                        tg.create_task(self._relay_phone_audio())

            except* LiveSessionExpired as eg:
                first = eg.exceptions[0] if eg.exceptions else "deadline expired"
                LOG.warning(f"Session expired, reconnecting: {first}")
            except* Exception as eg:
                LOG.error(f"❌ Connection/session error: {eg}\n"
                          f"{''.join(traceback.format_exception(eg))}")
            finally:
                self.session = None

            self.set_speaking(False)
            self.ui.set_state("SLEEPING")

            if self._dashboard:
                await self._dashboard.broadcast({"type": "status", "state": "sleeping"})

            LOG.info("Reconnecting in 3s...")
            await asyncio.sleep(3)

def main():
    ui = JarvisUI("face.png")

    def runner():
        ui.wait_for_api_key()
        jarvis = JarvisLive(ui)
        try:
            asyncio.run(jarvis.run())
        except KeyboardInterrupt:
            print("\n🔴 Shutting down...")

    threading.Thread(target=runner, daemon=True).start()
    ui.root.mainloop()

if __name__ == "__main__":
    main()
