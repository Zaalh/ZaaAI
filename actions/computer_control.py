#computer_control.py
import io
import json
import platform
import re
import string
import subprocess
import sys
import time
import random
from pathlib import Path

try:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE    = 0.05
    _PYAUTOGUI = True
except ImportError:
    _PYAUTOGUI = False

try:
    import pyperclip
    _PYPERCLIP = True
except ImportError:
    _PYPERCLIP = False

def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


_BASE         = _base_dir()
_CONFIG_PATH  = _BASE / "config" / "api_keys.json"
_MEMORY_PATH  = _BASE / "memory" / "long_term.json"

def _load_config() -> dict:
    try:
        return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _platform_os() -> str:
    return {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(
        platform.system(), "linux"
    )

def _get_os() -> str:
    return _load_config().get("os_system", _platform_os()).lower()


def _get_api_key() -> str:
    return _load_config().get("gemini_api_key", "")


def _applescript_string(value: str) -> str:
    """Return *value* as a safe, quoted AppleScript string literal.

    Escapes backslashes and double-quotes so a crafted value (e.g. a window
    title coming from the LLM) cannot break out of the string and inject
    AppleScript such as `do shell script`.
    """
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _powershell_single_quote(value: str) -> str:
    """Return *value* escaped for a PowerShell single-quoted string literal.

    Single-quoted PS strings treat everything literally except `'`, which is
    escaped by doubling it — so `$`, backticks and `"` carry no special meaning
    and cannot be used for command injection.
    """
    return str(value).replace("'", "''")

_SAFE_SCREENSHOT_ROOTS = (
    Path.home(),
)

def _safe_screenshot_path(requested: str | None) -> Path:
    # Jarvis workspace: outputs/screenshots/ (not the Desktop). Ensure it exists
    # so every fallback return below is writable.
    shots_dir = Path(__file__).resolve().parent.parent / "outputs" / "screenshots"
    try:
        shots_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    fallback = shots_dir / "jarvis_screenshot.png"
    if not requested:
        return fallback
    try:
        p = Path(requested).expanduser().resolve()
        for root in _SAFE_SCREENSHOT_ROOTS:
            if p.is_relative_to(root.resolve()):
                p.parent.mkdir(parents=True, exist_ok=True)
                return p
    except Exception:
        pass
    return fallback

def _require_pyautogui():
    if not _PYAUTOGUI:
        raise RuntimeError("PyAutoGUI not installed. Run: pip install pyautogui")

_FIRST_NAMES = [
    "Alex", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Drew", "Quinn",
    "Avery", "Blake", "Cameron", "Dakota", "Emerson", "Finley", "Harper",
]
_LAST_NAMES = [
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller",
    "Davis", "Wilson", "Moore", "Taylor", "Anderson", "Thomas", "Jackson",
]
_DOMAINS = ["gmail.com", "yahoo.com", "outlook.com", "proton.me", "mail.com"]


def _random_data(data_type: str) -> str:
    dt = data_type.lower().strip()

    if dt == "first_name":
        return random.choice(_FIRST_NAMES)

    if dt == "last_name":
        return random.choice(_LAST_NAMES)

    if dt == "name":
        return f"{random.choice(_FIRST_NAMES)} {random.choice(_LAST_NAMES)}"

    if dt == "email":
        first = random.choice(_FIRST_NAMES).lower()
        last  = random.choice(_LAST_NAMES).lower()
        num   = random.randint(10, 999)
        return f"{first}.{last}{num}@{random.choice(_DOMAINS)}"

    if dt == "username":
        return f"{random.choice(_FIRST_NAMES).lower()}{random.randint(100, 9999)}"

    if dt == "password":
        chars = string.ascii_letters + string.digits + "!@#$%"
        raw   = (
            random.choice(string.ascii_uppercase)
            + random.choice(string.digits)
            + random.choice("!@#$%")
            + "".join(random.choices(chars, k=9))
        )
        return "".join(random.sample(raw, len(raw)))

    if dt == "phone":
        return f"+1{random.randint(200,999)}{random.randint(1_000_000, 9_999_999)}"

    if dt == "birthday":
        y = random.randint(1980, 2000)
        m = random.randint(1, 12)
        d = random.randint(1, 28)
        return f"{m:02d}/{d:02d}/{y}"

    if dt == "address":
        num    = random.randint(100, 9999)
        street = random.choice(["Main St", "Oak Ave", "Park Blvd", "Elm St", "Cedar Ln"])
        return f"{num} {street}"

    if dt == "zip_code":
        return str(random.randint(10000, 99999))

    if dt == "city":
        return random.choice(["New York", "Los Angeles", "Chicago", "Houston", "Phoenix"])

    return f"random_{data_type}_{random.randint(1000, 9999)}"

def _user_profile() -> dict:
    """Read identity fields from long-term memory."""
    try:
        if _MEMORY_PATH.exists():
            data     = json.loads(_MEMORY_PATH.read_text(encoding="utf-8"))
            identity = data.get("identity", {})
            return {k: v.get("value", "") for k, v in identity.items()}
    except Exception:
        pass
    return {}

def _type(text: str, interval: float = 0.03) -> str:
    _require_pyautogui()
    time.sleep(0.3)
    pyautogui.typewrite(text, interval=interval)
    return f"Typed: {text[:60]}{'…' if len(text) > 60 else ''}"


def _smart_type(text: str, clear_first: bool = True) -> str:
    _require_pyautogui()
    if clear_first:
        _clear_field()
        time.sleep(0.1)

    if len(text) > 20 and _PYPERCLIP:
        pyperclip.copy(text)
        time.sleep(0.1)
        paste_key = "command" if _get_os() == "mac" else "ctrl"
        pyautogui.hotkey(paste_key, "v")
        return f"Smart-typed (clipboard): {text[:60]}{'…' if len(text) > 60 else ''}"

    pyautogui.typewrite(text, interval=0.04)
    return f"Smart-typed: {text[:60]}{'…' if len(text) > 60 else ''}"


def _click(x=None, y=None, button: str = "left", clicks: int = 1) -> str:
    _require_pyautogui()
    if x is not None and y is not None:
        pyautogui.click(x, y, button=button, clicks=clicks)
        return f"{'Double-c' if clicks == 2 else 'C'}licked ({x}, {y}) [{button}]"
    pyautogui.click(button=button, clicks=clicks)
    return f"Clicked at current position [{button}]"


def _hotkey(*keys) -> str:
    _require_pyautogui()
    keys = _normalize_hotkey_keys(keys)
    if len(keys) < 2:
        return (
            f"Refused unsafe hotkey: {'+'.join(keys) or '(empty)'}. "
            "Use action='press' for a single key."
        )
    pyautogui.hotkey(*keys)
    return f"Hotkey: {'+'.join(keys)}"
def _press(key: str) -> str:
    _require_pyautogui()
    pyautogui.press(key)
    return f"Pressed: {key}"


def _normalize_hotkey_keys(keys) -> list[str]:
    normalized = [str(k).strip().lower() for k in keys if str(k).strip()]
    if _get_os() != "mac":
        return normalized

    # Users and models often say ctrl+c/ctrl+l out of habit. On macOS these
    # app shortcuts are normally Command-based.
    if normalized and normalized[0] in {"ctrl", "control", "cmd", "command"}:
        normalized[0] = "command"

    aliases = {
        "option": "alt",
        "return": "enter",
        "esc": "escape",
        "plus": "equal",
        "+": "equal",
    }
    return [aliases.get(k, k) for k in normalized]


# Scroll tuning. The model's `amount` is unreliable (it sends anything from 3
# to 800), so we treat it as a rough number of "steps" and clamp it. Each step
# is one small wheel movement applied in a loop — pyautogui scrolls far more
# reliably with small repeated values than with one large value, especially on
# macOS. Tune _MAC_STEP / _MAX_STEPS here if scrolling feels too short/long.
_MAX_STEPS = 12     # hard cap: even "amount=800" can never fly off the page
_MAC_STEP  = 3      # wheel units per step on macOS (line-based, tiny)
_WIN_STEP  = 1      # wheel units per step elsewhere


def _scroll(direction: str = "down", amount: int = 3) -> str:
    _require_pyautogui()
    is_mac   = _get_os() == "mac"
    vertical = direction in ("up", "down")

    steps = max(1, min(int(amount or 3), _MAX_STEPS))   # clamp 1.._MAX_STEPS
    unit  = (_MAC_STEP if is_mac else _WIN_STEP)
    sign  = 1 if direction in ("up", "right") else -1
    click = sign * unit

    for _ in range(steps):
        if vertical:
            pyautogui.scroll(click)
        elif is_mac:
            # pyautogui.hscroll is unreliable on macOS (wrong axis / no-op), so
            # emulate horizontal scroll by holding Shift while scrolling.
            pyautogui.keyDown("shift")
            try:
                pyautogui.scroll(click)
            finally:
                pyautogui.keyUp("shift")
        else:
            pyautogui.hscroll(click)

    return f"Scrolled {direction} ({steps} steps × {unit})"


def _move(x: int, y: int, duration: float = 0.3) -> str:
    _require_pyautogui()
    pyautogui.moveTo(x, y, duration=duration)
    return f"Mouse → ({x}, {y})"


def _drag(x1: int, y1: int, x2: int, y2: int, duration: float = 0.5) -> str:
    _require_pyautogui()
    pyautogui.moveTo(x1, y1, duration=0.2)
    pyautogui.dragTo(x2, y2, duration=duration, button="left")
    return f"Dragged ({x1},{y1}) → ({x2},{y2})"


def _clipboard_get() -> str:
    if _PYPERCLIP:
        # pyperclip.paste() returns None when the clipboard holds non-text data
        # (e.g. an image) — coerce to a string so callers never get None.
        return pyperclip.paste() or "(clipboard is empty or contains non-text data)"
    _hotkey("ctrl", "c")
    time.sleep(0.2)
    return "(copied — pyperclip unavailable for read)"


def _clipboard_paste(text: str) -> str:
    if _PYPERCLIP:
        pyperclip.copy(text)
        time.sleep(0.1)
        _require_pyautogui()
        paste_key = "command" if _get_os() == "mac" else "ctrl"
        pyautogui.hotkey(paste_key, "v")
        return f"Pasted: {text[:60]}{'…' if len(text) > 60 else ''}"
    return "pyperclip not available"


def _screenshot(save_path: str | None = None) -> str:
    _require_pyautogui()
    path = _safe_screenshot_path(save_path)
    img  = pyautogui.screenshot()
    img.save(str(path))
    return f"Screenshot saved: {path}"


def _clear_field() -> str:
    _require_pyautogui()
    select_key = "command" if _get_os() == "mac" else "ctrl"
    pyautogui.hotkey(select_key, "a")
    time.sleep(0.1)
    pyautogui.press("delete")
    return "Field cleared"

def _focus_window(title: str) -> str:
    os_name = _get_os()

    if os_name == "windows":
        try:
            script = (
                "(New-Object -ComObject WScript.Shell)"
                f".AppActivate('{_powershell_single_quote(title)}')"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except Exception as e:
            return f"focus_window (Windows) failed: {e}"

    if os_name == "mac":
        script = (
            f'tell application "System Events" to '
            f'set frontmost of (first process whose name contains '
            f'{_applescript_string(title)}) to true'
        )
        try:
            subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except Exception as e:
            return f"focus_window (macOS) failed: {e}"

    if os_name == "linux":
        try:
            result = subprocess.run(
                ["wmctrl", "-a", title],
                capture_output=True, timeout=5,
            )
            if result.returncode == 0:
                time.sleep(0.3)
                return f"Focused window: {title}"
        except FileNotFoundError:
            pass
        try:
            result = subprocess.run(
                ["xdotool", "search", "--name", title, "windowactivate"],
                capture_output=True, timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except FileNotFoundError:
            return "focus_window (Linux) requires wmctrl or xdotool"
        except Exception as e:
            return f"focus_window (Linux) failed: {e}"

    return f"focus_window: unknown OS '{os_name}'"

# screen_click tries AppleScript Accessibility first (free, pixel-perfect) and
# falls back to Gemini vision for web/visual elements that the AX tree can't see
# (e.g. content inside Chrome). Vision only fires when AX finds nothing, so the
# Gemini quota is spent sparingly. Set to False to disable vision entirely.
_USE_VISION_FALLBACK = True

_AX_STRIP = {
    "the", "a", "an", "de", "het", "een", "op", "click", "klik", "press", "druk",
    "button", "knop", "icon", "icoon", "link", "tab", "menu", "item", "option",
    "optie", "the button", "blue", "red", "green", "blauwe", "rode", "groene",
}


def _ax_target(description: str) -> str:
    """Reduce a natural-language description to the core label to match in AX.

    e.g. "the blue Save button" -> "save", "klik op Verzenden knop" -> "verzenden".
    """
    words = re.findall(r"[\w']+", description.lower())
    core  = [w for w in words if w not in _AX_STRIP]
    return " ".join(core).strip() or description.strip()


def _ax_click(description: str) -> str | None:
    """Click a native UI element by name via the macOS Accessibility API.

    Free, instant and pixel-perfect — no vision/LLM call. Searches the frontmost
    app's window for a button/menu/checkbox/etc. whose name, title or description
    contains the target text, and clicks the first match. Returns the clicked
    label on success, or None when nothing matched / AX isn't available (e.g. web
    content inside Chrome), so the caller can fall back to vision.
    """
    if _get_os() != "mac":
        return None
    target = _ax_target(description)
    if not target:
        return None
    # Match on the most significant single word so "apple logo" still matches a
    # menu named "Apple". Falls back to the whole cleaned phrase.
    words = [w for w in target.split() if len(w) >= 3]
    primary = max(words, key=len) if words else target

    # Depth-limited search (max 4 levels, stop at first match) instead of
    # `entire contents`, which recurses without bound and hangs on complex apps.
    script = '''
    on run argv
      set q to item 1 of argv
      tell application "System Events"
        set frontApp to first application process whose frontmost is true
        -- 1. Menu bar items (Apple, File, View, app menus) — common voice targets.
        try
          repeat with mbi in (menu bar items of menu bar 1 of frontApp)
            try
              set nm to (name of mbi as text)
              ignoring case
                if nm contains q then
                  click mbi
                  return "OK:menu " & nm
                end if
              end ignoring
            end try
          end repeat
        end try
        -- 2. Controls in the front window, depth-limited.
        try
          set w to front window of frontApp
        on error
          return "NOTFOUND"
        end try
        set hit to my findIn(w, q, 0)
      end tell
      if hit is not missing value then
        tell application "System Events" to click hit
        return "OK:win"
      end if
      return "NOTFOUND"
    end run

    on findIn(el, q, d)
      if d > 4 then return missing value
      tell application "System Events"
        set kids to {}
        try
          set kids to UI elements of el
        end try
        repeat with c in kids
          try
            set hay to ""
            try
              set hay to (name of c as text) & " "
            end try
            try
              set hay to hay & (title of c as text) & " "
            end try
            try
              set hay to hay & (description of c as text)
            end try
            ignoring case
              if hay contains q then return c
            end ignoring
          end try
          set sub to my findIn(c, q, d + 1)
          if sub is not missing value then return sub
        end repeat
      end tell
      return missing value
    end findIn
    '''
    try:
        res = subprocess.run(
            ["osascript", "-e", script, primary],
            capture_output=True, text=True, timeout=5,
        )
        out = (res.stdout or "").strip()
        if out.startswith("OK:"):
            return out[3:].strip()[:60] or target
    except Exception as e:
        print(f"[ComputerControl] ⚠️ ax_click failed: {e}")
    return None


# Ollama Cloud vision model used as the quota-proof fallback. gemma3 is
# multimodal and reachable through the same Ollama subscription as the text
# model, so it keeps working after the Gemini free-tier daily cap (20/day) is
# spent. (gemini-3-flash-preview would be more accurate but needs a higher
# Ollama plan — returns 403 on the standard tier.)
_OLLAMA_VISION_MODEL = "gemma3:27b"

# Sentinel the model returns when the element isn't on screen.
_NOT_FOUND = "NOT_FOUND"


def _vision_prompt(description: str) -> str:
    """Shared prompt asking for NORMALISED 0-1000 coordinates.

    0-1000 is Gemini's native spatial convention and is independent of image
    size / Retina scaling, so the same prompt maps cleanly onto the logical
    screen for any backend.
    """
    return (
        f"Look at this screenshot and locate the UI element: '{description}'. "
        f"Return ONLY the center point as two integers 'x,y', each normalised "
        f"from 0 to 1000, where 0,0 is the top-left corner and 1000,1000 is the "
        f"bottom-right corner of the image. "
        f"If the element is not visible, reply exactly: {_NOT_FOUND}"
    )


def _parse_norm_coords(text: str, w: int, h: int) -> tuple[int, int] | None:
    """Map a model's 'x,y' (0-1000 normalised) reply onto logical click pixels.

    Returns None for an explicit NOT_FOUND, raises for an unreadable reply so a
    silent mis-click can never happen.
    """
    text = (text or "").strip()
    if _NOT_FOUND in text.upper():
        return None
    match = re.search(r"(\d+)\s*,\s*(\d+)", text)
    if match:
        nx, ny = int(match.group(1)), int(match.group(2))
        x = round(min(max(nx, 0), 1000) / 1000 * w)
        y = round(min(max(ny, 0), 1000) / 1000 * h)
        return x, y
    raise RuntimeError(f"Vision returned an unreadable location: {text[:80]!r}")


def _vision_gemini(image_bytes: bytes, prompt: str, w: int, h: int) -> tuple[int, int] | None:
    """Locate via Gemini 2.5-flash — pixel-perfect, but free tier caps at 20/day."""
    api_key = _get_api_key()
    if not api_key:
        raise RuntimeError("No Gemini API key configured.")
    from google import genai
    from google.genai import types as gtypes

    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=[
            gtypes.Part.from_bytes(data=image_bytes, mime_type="image/png"),
            prompt,
        ],
    )
    return _parse_norm_coords(response.text or "", w, h)


def _vision_ollama(image_bytes: bytes, prompt: str, w: int, h: int) -> tuple[int, int] | None:
    """Locate via Ollama Cloud (gemma3) — no Gemini quota; slightly less precise."""
    import base64
    import requests
    from core.llm_client import _llm_headers, get_llm_settings

    url, _ = get_llm_settings()
    b64    = base64.b64encode(image_bytes).decode()
    payload = {
        "model":    _OLLAMA_VISION_MODEL,
        "messages": [{"role": "user", "content": prompt, "images": [b64]}],
        "stream":   False,
    }
    resp = requests.post(f"{url}/api/chat", json=payload, headers=_llm_headers(), timeout=90)
    resp.raise_for_status()
    text = (resp.json().get("message", {}) or {}).get("content", "")
    return _parse_norm_coords(text, w, h)


def _screen_find(description: str) -> tuple[int, int] | None:
    """Locate a UI element on screen using vision.

    Tries Gemini 2.5-flash first (most accurate); on any error — typically the
    free-tier 20/day quota (HTTP 429) or no API key — falls back to Ollama
    Cloud's gemma3 so vision keeps working. Returns (x, y) in logical click
    space, None when the element genuinely isn't visible, and raises RuntimeError
    only when *both* backends fail, so a failed click is never silent.
    """
    _require_pyautogui()
    w, h = pyautogui.size()         # logical points — where pyautogui clicks
    img  = pyautogui.screenshot()   # physical pixels — 2× larger on Retina

    # Send the screenshot at FULL physical resolution: small menu-bar icons and
    # toolbar buttons are only a few logical pixels wide, so downscaling used to
    # blur them and the model would miss by ~100px. The 0-1000 normalised
    # coordinates are resolution-independent, so full-res only helps accuracy.
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    image_bytes = buf.getvalue()
    prompt = _vision_prompt(description)

    try:
        return _vision_gemini(image_bytes, prompt, w, h)
    except Exception as gemini_err:
        print(f"[ComputerControl] ⚠️ Gemini vision failed ({gemini_err}); trying Ollama Cloud…")
        try:
            return _vision_ollama(image_bytes, prompt, w, h)
        except Exception as ollama_err:
            raise RuntimeError(
                f"Vision failed on both backends — Gemini: {gemini_err}; "
                f"Ollama: {ollama_err}"
            )

def computer_control(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """
    Dispatch table for all computer control actions.

    parameters keys (all optional unless noted):
      action        : (required) one of the actions listed below
      text          : text to type or paste
      x, y          : screen coordinates
      button        : 'left' | 'right' (default: left)
      keys          : hotkey string, e.g. 'ctrl+c'
      key           : single key name, e.g. 'enter'
      direction     : 'up' | 'down' | 'left' | 'right'
      amount        : scroll amount (default: 3)
      seconds       : wait duration
      title         : window title fragment for focus_window
      description   : natural-language element description for screen_find/click
      type          : data type for random_data
      field         : memory field name for user_data
      clear_first   : bool, clear field before typing (default: true)
      path          : save path for screenshot (must be inside home dir)

    Actions:
      type          — type text at cursor
      smart_type    — clear field + type (clipboard-backed)
      click         — left click
      double_click  — double left click
      right_click   — right click
      move          — move mouse
      drag          — click-drag between two points
      hotkey        — key combination
      press         — single key
      scroll        — scroll the wheel
      copy          — read clipboard
      paste         — write + paste clipboard
      screenshot    — capture screen (safe path only)
      wait          — sleep N seconds
      clear_field   — select-all + delete
      focus_window  — bring window to foreground
      screen_find   — AI element finder (returns x,y)
      screen_click  — AI element finder + click
      random_data   — generate fake form data
      user_data     — pull real data from memory
    """
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    if not action:
        return "No action specified for computer_control."

    if player:
        player.write_log(f"[Computer] {action}")

    print(f"[ComputerControl] ▶ {action}  {params}")

    try:

        if action == "type":
            return _type(params.get("text", ""))

        if action == "smart_type":
            return _smart_type(
                params.get("text", ""),
                clear_first=params.get("clear_first", True),
            )

        if action in ("click", "left_click"):
            return _click(params.get("x"), params.get("y"), "left", 1)

        if action == "double_click":
            return _click(params.get("x"), params.get("y"), "left", 2)

        if action == "right_click":
            return _click(params.get("x"), params.get("y"), "right", 1)

        if action == "move":
            return _move(int(params.get("x", 0)), int(params.get("y", 0)))

        if action == "drag":
            return _drag(
                int(params.get("x1", 0)), int(params.get("y1", 0)),
                int(params.get("x2", 0)), int(params.get("y2", 0)),
            )

        if action == "hotkey":
            raw  = params.get("keys", "")
            keys = [k.strip() for k in raw.split("+")] if isinstance(raw, str) else raw
            return _hotkey(*keys)

        if action == "press":
            return _press(params.get("key", "enter"))

        if action == "scroll":
            return _scroll(
                direction=params.get("direction", "down"),
                amount=int(params.get("amount", 3)),
            )

        if action == "copy":
            return _clipboard_get()

        if action == "paste":
            return _clipboard_paste(params.get("text", ""))

        if action == "screenshot":
            return _screenshot(params.get("path"))

        if action == "screen_find":
            coords = _screen_find(params.get("description", ""))
            return f"{coords[0]},{coords[1]}" if coords else "NOT_FOUND"

        if action == "screen_click":
            desc = params.get("description", "")
            # Always try AppleScript Accessibility first — free, instant, no API.
            label = _ax_click(desc)
            if label:
                return f"Clicked '{desc}' via accessibility ({label})"
            # Vision is disabled by default (the Gemini quota is too limited);
            # flip _USE_VISION_FALLBACK to re-enable it for web/visual elements.
            if _USE_VISION_FALLBACK:
                coords = _screen_find(desc)
                if coords:
                    time.sleep(0.2)
                    _click(x=coords[0], y=coords[1])
                    return f"Clicked '{desc}' at {coords}"
            return (
                f"Could not find '{desc}' via accessibility. It may be web-page "
                f"content — use browser_control to click it instead."
            )

        if action == "wait":
            secs = float(params.get("seconds", 1.0))
            secs = min(secs, 30.0)
            time.sleep(secs)
            return f"Waited {secs}s"

        if action == "clear_field":
            return _clear_field()

        if action == "focus_window":
            return _focus_window(params.get("title", ""))

        if action == "random_data":
            dt     = params.get("type", "name")
            result = _random_data(dt)
            print(f"[ComputerControl] 🎲 random {dt} → {result}")
            return result

        if action == "user_data":
            field   = params.get("field", "name")
            profile = _user_profile()
            value   = profile.get(field, "")
            if not value:
                value = _random_data(field)
                print(f"[ComputerControl] ⚠️ No '{field}' in memory, using random: {value}")
            return value

        return f"Unknown action: '{action}'"

    except Exception as e:
        print(f"[ComputerControl] ❌ {action}: {e}")
        return f"computer_control '{action}' failed: {e}"
