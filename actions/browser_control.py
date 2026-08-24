
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional
from urllib.parse import quote_plus

from playwright.async_api import (
    async_playwright,
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeout,
)
_OS = platform.system()   # "Windows" | "Darwin" | "Linux"
JARVIS_CHROME_PROFILE = Path.home() / ".jarvis_chrome_profile"


def _get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = _get_base_dir()

def _normalize_url(url: str) -> str:
    """
    Bare words like "instagram" → "https://instagram.com"
    Domains like "instagram.com" → "https://instagram.com"
    Full URLs pass through unchanged.
    """
    url = url.strip()
    if not url:
        return "about:blank"
    if "://" in url:
        return url
    # No dot at all → assume .com  (e.g. "instagram" → "instagram.com")
    if "." not in url:
        url = url + ".com"
    return "https://" + url


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _explicit_false(value) -> bool:
    if isinstance(value, bool):
        return not value
    if value is None:
        return False
    return str(value).strip().lower() in {"0", "false", "no", "n", "off"}


def _applescript_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _chrome_current_window_url(url: str, new_tab: bool = False) -> str:
    """
    Open a URL in the user's frontmost Google Chrome window on macOS.
    This intentionally uses Chrome itself instead of the Playwright-controlled session.
    """
    if _OS != "Darwin":
        return "Current-window Chrome control is only available on macOS."

    url = _normalize_url(url)
    url_lit = _applescript_string(url)

    if new_tab:
        script = f'''
tell application "Google Chrome"
    activate
    if (count of windows) = 0 then
        make new window
    end if
    tell front window to make new tab with properties {{URL:{url_lit}}}
end tell
'''
    else:
        script = f'''
tell application "Google Chrome"
    activate
    if (count of windows) = 0 then
        make new window
    end if
    set URL of active tab of front window to {url_lit}
end tell
'''

    try:
        subprocess.run(["osascript", "-e", script], check=True, capture_output=True, text=True, timeout=10)
        return f"Opened in current Chrome window: {url}"
    except Exception as e:
        return f"Could not open in current Chrome window: {e}"


def _chrome_current_window_get_url() -> str:
    if _OS != "Darwin":
        return "Current-window Chrome control is only available on macOS."
    script = '''
tell application "Google Chrome"
    if (count of windows) = 0 then return ""
    return URL of active tab of front window
end tell
'''
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return result.stdout.strip()
    except Exception as e:
        return f"Could not get current Chrome URL: {e}"


def _chrome_current_window_list_tabs() -> str:
    """List tabs from all of the user's normal Chrome windows."""
    if _OS != "Darwin":
        return "Current-window Chrome control is only available on macOS."
    script = '''
tell application "Google Chrome"
    if (count of windows) = 0 then return "No open Chrome windows."
    set rows to {}
    repeat with wi from 1 to count of windows
        set w to window wi
        repeat with ti from 1 to count of tabs of w
            set t to tab ti of w
            set marker to ""
            if wi is 1 and ti is (active tab index of w) then set marker to " ◀ active"
            set end of rows to "[window " & wi & ", tab " & ti & "] " & (title of t) & " — " & (URL of t) & marker
        end repeat
    end repeat
    set AppleScript's text item delimiters to linefeed
    set output to rows as text
    set AppleScript's text item delimiters to ""
    return output
end tell
'''
    try:
        result = subprocess.run(
            ["osascript", "-e", script], check=True, capture_output=True, text=True, timeout=10,
        )
        output = result.stdout.strip()
        return "Open Chrome tabs:\n" + output if output else "No open Chrome tabs."
    except Exception as exc:
        return f"Could not list current Chrome tabs: {exc}"


def _chrome_current_window_switch_tab(index=None, match: str | None = None) -> str:
    """Activate a normal Chrome tab by URL/title match or 0-based index."""
    if _OS != "Darwin":
        return "Current-window Chrome control is only available on macOS."
    match_value = str(match or "").strip()
    index_value = "" if index is None else str(index).strip()
    script = '''
on run argv
    set needle to item 1 of argv
    set requestedIndex to item 2 of argv
    tell application "Google Chrome"
        if (count of windows) = 0 then return "JARVIS_NOT_FOUND"
        if needle is not "" then
            ignoring case
                -- In the front window prefer the nearest previous matching tab.
                -- This matches natural requests such as "the other/previous NU tab"
                -- and deliberately excludes the currently active tab.
                set w to front window
                set tabCount to count of tabs of w
                set activeIndex to active tab index of w
                if tabCount > 1 then
                    repeat with offsetValue from 1 to (tabCount - 1)
                        set ti to activeIndex - offsetValue
                        if ti < 1 then set ti to ti + tabCount
                        set t to tab ti of w
                        if (URL of t contains needle) or (title of t contains needle) then
                            set active tab index of w to ti
                            activate
                            return "JARVIS_SWITCHED:" & (title of t) & "|" & (URL of t)
                        end if
                    end repeat
                end if
                -- Then search other Chrome windows.
                if (count of windows) > 1 then
                    repeat with wi from 2 to count of windows
                        set w to window wi
                        repeat with ti from 1 to count of tabs of w
                            set t to tab ti of w
                            if (URL of t contains needle) or (title of t contains needle) then
                                set active tab index of w to ti
                                set index of w to 1
                                activate
                                return "JARVIS_SWITCHED:" & (title of t) & "|" & (URL of t)
                            end if
                        end repeat
                    end repeat
                end if
                -- If only the active tab matches, report that explicitly.
                set activeItem to active tab of front window
                if (URL of activeItem contains needle) or (title of activeItem contains needle) then
                    return "JARVIS_ALREADY_ACTIVE:" & (title of activeItem) & "|" & (URL of activeItem)
                end if
            end ignoring
        else if requestedIndex is not "" then
            set w to front window
            set tabCount to count of tabs of w
            set zeroIndex to requestedIndex as integer
            if zeroIndex < 0 then set zeroIndex to tabCount + zeroIndex
            set ti to zeroIndex + 1
            if ti >= 1 and ti <= tabCount then
                set active tab index of w to ti
                set t to tab ti of w
                activate
                return "JARVIS_SWITCHED:" & (title of t) & "|" & (URL of t)
            end if
        end if
        return "JARVIS_NOT_FOUND"
    end tell
end run
'''
    try:
        result = subprocess.run(
            ["osascript", "-e", script, match_value, index_value],
            check=True, capture_output=True, text=True, timeout=10,
        )
        output = result.stdout.strip()
        if output.startswith("JARVIS_SWITCHED:"):
            title_url = output.split(":", 1)[1]
            title, _, url = title_url.partition("|")
            return f"Switched current Chrome tab: {title} ({url})"
        if output.startswith("JARVIS_ALREADY_ACTIVE:"):
            title_url = output.split(":", 1)[1]
            title, _, url = title_url.partition("|")
            return f"Chrome tab is already active: {title} ({url})"
        return f"No current Chrome tab matched (index={index}, match={match})."
    except Exception as exc:
        return f"Could not switch current Chrome tab: {exc}"


def _chrome_current_window_close_tab() -> str:
    if _OS != "Darwin":
        return "Current-window Chrome control is only available on macOS."
    script = '''
tell application "Google Chrome"
    if (count of windows) = 0 then return "No open Chrome tab to close."
    close active tab of front window
    activate
    return "Current Chrome tab closed."
end tell
'''
    try:
        result = subprocess.run(
            ["osascript", "-e", script], check=True, capture_output=True, text=True, timeout=10,
        )
        return result.stdout.strip()
    except Exception as exc:
        return f"Could not close current Chrome tab: {exc}"


def _chrome_current_window_known_click(description: str) -> str | None:
    """
    Route common site navigation targets that are icon-only or unreliable for
    screenshot matching in the user's normal Chrome window.
    """
    desc = (description or "").strip().lower()
    if not desc:
        return None

    current_url = _chrome_current_window_get_url()
    current_url_l = current_url.lower()
    x_hosts = ("https://x.com/", "https://twitter.com/")
    on_x = any(current_url_l.startswith(host) for host in x_hosts)
    if on_x:
        x_sections: dict[str, tuple[str, ...]] = {
            "https://x.com/notifications": (
                "notificaties", "notificatie", "meldingen", "melding",
                "notifications", "notification",
            ),
            "https://x.com/messages": (
                "berichten", "bericht", "dm", "directe berichten",
                "messages", "message", "direct messages",
            ),
            "https://x.com/home": ("home", "startpagina", "tijdlijn", "timeline"),
            "https://x.com/explore": ("verkennen", "ontdekken", "explore", "search", "zoeken"),
            "https://x.com/i/bookmarks": (
                "bladwijzers", "opgeslagen", "bookmarks", "saved",
            ),
        }
        for target, names in x_sections.items():
            if desc in names:
                return _chrome_current_window_url(target)

    return None


def _chrome_current_window_dom_click(description: str) -> str | None:
    """Click a visible web control by text in Chrome's active tab.

    Returns None only when no matching element exists. When Chrome blocks
    JavaScript from Apple Events, return an actionable message rather than
    falling through to vision and clicking an unreliable guessed coordinate.
    """
    if _OS != "Darwin" or not (description or "").strip():
        return None

    query_json = json.dumps(description.strip(), ensure_ascii=False)
    javascript = f"""
(() => {{
  const requested = {query_json};
  const norm = value => (value || '').toString().normalize('NFD')
    .replace(/[\\u0300-\\u036f]/g, '').replace(/\\s+/g, ' ').trim().toLowerCase();
  const q = norm(requested);
  const cookieIntent = /(akkoord|cookie|accept|accepteer|toestaan|allow|agree)/.test(q);
  const aliases = cookieIntent ? [
    q, 'akkoord', 'alles accepteren', 'accepteer alles', 'cookies accepteren',
    'accept all', 'accept cookies', 'agree', 'i agree', 'toestaan'
  ].map(norm) : [q];
  const roots = [];
  const visit = root => {{
    if (!root || roots.includes(root)) return;
    roots.push(root);
    for (const el of root.querySelectorAll ? root.querySelectorAll('*') : []) {{
      if (el.shadowRoot) visit(el.shadowRoot);
      if (el.tagName === 'IFRAME') {{
        try {{ visit(el.contentDocument); }} catch (_) {{}}
      }}
    }}
  }};
  visit(document);
  const selector = 'button,[role="button"],input[type="button"],input[type="submit"],a';
  const candidates = [];
  for (const root of roots) {{
    for (const el of root.querySelectorAll(selector)) {{
      const rect = el.getBoundingClientRect();
      const style = getComputedStyle(el);
      if (rect.width < 2 || rect.height < 2 || style.display === 'none' ||
          style.visibility === 'hidden' || Number(style.opacity) === 0) continue;
      const label = norm(el.innerText || el.value || el.getAttribute('aria-label') ||
        el.getAttribute('title') || el.textContent);
      if (!label) continue;
      const exact = aliases.indexOf(label);
      const partial = aliases.findIndex(a => a && (label.includes(a) || a.includes(label)));
      if (exact >= 0 || partial >= 0) candidates.push({{el, label, score: exact >= 0 ? exact : 100 + partial}});
    }}
  }}
  candidates.sort((a, b) => a.score - b.score);
  if (!candidates.length) return 'JARVIS_NOT_FOUND';
  const hit = candidates[0];
  hit.el.scrollIntoView({{block: 'center', inline: 'center'}});
  hit.el.click();
  return 'JARVIS_CLICKED:' + hit.label;
}})()
"""
    script = (
        'tell application "Google Chrome" to execute active tab of front window '
        f'javascript {_applescript_string(javascript)}'
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except Exception as exc:
        return f"Chrome DOM click failed safely: {exc}"

    output = (result.stdout or "").strip()
    error = (result.stderr or "").strip()
    if result.returncode != 0:
        error_l = error.lower()
        if "javascript" in error_l and (
            "apple events" in error_l or "apple events" in error_l or "staat uit" in error_l
        ):
            return (
                "Exact Chrome clicking is disabled. In Chrome enable: "
                "View/Weergave → Developer/Ontwikkelaar → "
                "Allow JavaScript from Apple Events/JavaScript vanuit Apple Events toestaan."
            )
        return f"Chrome DOM click failed safely: {error or 'unknown AppleScript error'}"
    if output.startswith("JARVIS_CLICKED:"):
        return f"Clicked web element exactly: '{output.split(':', 1)[1]}'"
    if output == "JARVIS_NOT_FOUND":
        return f"Exact visible web element not found: '{description}' (no click performed)."
    return f"Chrome DOM click returned an unexpected result (no click performed): {output[:120]}"


def _chrome_current_window_dom_inspect(limit: int = 80) -> str:
    """List visible interactive elements in the active normal Chrome tab."""
    if _OS != "Darwin":
        return "Current-window Chrome inspection is only available on macOS."
    limit = max(1, min(int(limit or 80), 200))
    javascript = f"""
(() => {{
  const visible = el => {{
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && s.display !== 'none' &&
      s.visibility !== 'hidden' && Number(s.opacity) !== 0 &&
      r.bottom >= 0 && r.right >= 0 && r.top <= innerHeight && r.left <= innerWidth;
  }};
  const roots = [];
  const visit = root => {{
    if (!root || roots.includes(root)) return;
    roots.push(root);
    for (const el of root.querySelectorAll ? root.querySelectorAll('*') : []) {{
      if (el.shadowRoot) visit(el.shadowRoot);
      if (el.tagName === 'IFRAME') {{ try {{ visit(el.contentDocument); }} catch (_) {{}} }}
    }}
  }};
  visit(document);
  const selector = 'a[href],button,input,textarea,select,[role="button"],[role="link"],[role="tab"],[role="menuitem"]';
  const items = [];
  for (const root of roots) {{
    for (const el of root.querySelectorAll(selector)) {{
      if (items.length >= {limit} || !visible(el)) continue;
      const r = el.getBoundingClientRect();
      const text = (el.innerText || el.value || el.getAttribute('aria-label') ||
        el.getAttribute('title') || el.getAttribute('placeholder') || '').replace(/\\s+/g, ' ').trim();
      if (!text) continue;
      items.push({{tag: el.tagName.toLowerCase(), role: el.getAttribute('role') || '',
        text: text.slice(0, 160), href: el.href || '',
        x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)}});
    }}
  }}
  return JSON.stringify({{title: document.title, url: location.href, items}});
}})()
"""
    script = (
        'tell application "Google Chrome" to execute active tab of front window '
        f'javascript {_applescript_string(javascript)}'
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script], capture_output=True, text=True, timeout=10,
        )
    except Exception as exc:
        return f"Could not inspect visible Chrome page: {exc}"
    if result.returncode != 0:
        error = (result.stderr or "").strip()
        if "javascript" in error.lower() and ("apple events" in error.lower() or "staat uit" in error.lower()):
            return (
                "Exact Chrome inspection is disabled. Enable Chrome → View/Weergave → "
                "Developer/Ontwikkelaar → Allow JavaScript from Apple Events."
            )
        return f"Could not inspect visible Chrome page: {error or 'unknown AppleScript error'}"
    try:
        data = json.loads((result.stdout or "").strip())
    except Exception as exc:
        return f"Could not parse visible Chrome page inspection: {exc}"
    lines = [f"Page: {data.get('title') or '(untitled)'}", f"URL: {data.get('url') or ''}",
             "Visible interactive elements:"]
    for index, item in enumerate(data.get("items") or [], 1):
        href = f" href={item.get('href')}" if item.get("href") else ""
        role = item.get("role") or item.get("tag") or "element"
        lines.append(
            f"{index}. {role} text={item.get('text')!r}{href} "
            f"center=({item.get('x')},{item.get('y')})"
        )
    return "\n".join(lines)[:12_000]


def _focus_chrome() -> None:
    if _OS == "Darwin":
        subprocess.run(
            ["osascript", "-e", 'tell application "Google Chrome" to activate'],
            capture_output=True,
            timeout=5,
        )


def _chrome_visible_action(params: dict) -> str:
    """
    Best-effort control for the user's current visible Chrome window.
    This avoids starting a Playwright Chrome session for ordinary voice commands.
    """
    action = params.get("action", "").lower().strip()
    try:
        _focus_chrome()
        import pyautogui
        pyautogui.PAUSE = 0.05
        time_key = 0.15

        if action == "get_url":
            return _chrome_current_window_get_url()

        if action == "list_tabs":
            return _chrome_current_window_list_tabs()

        if action in {"switch_tab", "switch"}:
            return _chrome_current_window_switch_tab(
                params.get("index"),
                params.get("match") or params.get("description") or params.get("text"),
            )

        if action == "close_tab":
            return _chrome_current_window_close_tab()

        if action == "back":
            pyautogui.hotkey("command", "left")
            return "Chrome back."

        if action == "forward":
            pyautogui.hotkey("command", "right")
            return "Chrome forward."

        if action == "reload":
            pyautogui.hotkey("command", "r")
            return "Chrome reloaded."

        if action == "press":
            pyautogui.press(params.get("key", "enter"))
            return f"Pressed in Chrome: {params.get('key', 'enter')}"

        if action == "scroll":
            direction = params.get("direction", "down")
            amount = int(params.get("amount", 500))
            clicks = max(1, min(20, amount // 120 if amount > 20 else amount))
            pyautogui.scroll(clicks if direction == "up" else -clicks)
            return f"Scrolled Chrome {direction}."

        if action in {"type", "smart_type"}:
            text = params.get("text", "")
            if not text:
                return "No text provided for Chrome typing."
            if params.get("clear_first", action == "smart_type"):
                pyautogui.hotkey("command", "a")
                pyautogui.press("delete")
            try:
                import pyperclip
                pyperclip.copy(text)
                pyautogui.hotkey("command", "v")
            except Exception:
                pyautogui.typewrite(text, interval=0.03)
            return "Typed in Chrome."

        if action in {"click", "smart_click"}:
            x = params.get("x")
            y = params.get("y")
            if x is not None and y is not None:
                pyautogui.click(int(x), int(y))
                return f"Clicked Chrome at ({x}, {y})."
            description = params.get("description") or params.get("text")
            if description:
                routed = _chrome_current_window_known_click(description)
                if routed:
                    return routed
                dom_result = _chrome_current_window_dom_click(description)
                if dom_result:
                    return dom_result
                from actions.computer_control import computer_control
                return computer_control({
                    "action": "screen_click",
                    "description": description,
                })
            pyautogui.click()
            return "Clicked Chrome at current cursor."

        if action == "screenshot":
            from actions.computer_control import computer_control
            return computer_control({
                "action": "screenshot",
                "path": params.get("path"),
            })

        if action == "inspect_page":
            return _chrome_current_window_dom_inspect(params.get("limit", 80))

        return (
            "Use computer_control or computer_settings for this visible Chrome action."
        )
    except Exception as e:
        return f"Current Chrome action failed: {e}"


def _jarvis_chrome_profile_dir() -> str:
    JARVIS_CHROME_PROFILE.mkdir(parents=True, exist_ok=True)
    try:
        import json
        default = JARVIS_CHROME_PROFILE / "Default"
        default.mkdir(parents=True, exist_ok=True)
        prefs_file = default / "Preferences"
        prefs = {}
        if prefs_file.exists():
            prefs = json.loads(prefs_file.read_text(encoding="utf-8", errors="ignore") or "{}")
        # Clean start (5 = New Tab Page) rather than restoring every previous tab,
        # which otherwise piles tabs up across restarts. Logins persist via cookies
        # regardless. exit_type=Normal suppresses the "restore pages?" prompt.
        prefs.setdefault("session", {})["restore_on_startup"] = 5
        prefs.setdefault("profile", {})["exit_type"] = "Normal"
        prefs_file.write_text(json.dumps(prefs), encoding="utf-8")
    except Exception as e:
        print(f"[Browser] Could not set Jarvis profile prefs: {e}")
    return str(JARVIS_CHROME_PROFILE)


def _clear_stale_singleton_lock(profile_dir: str) -> None:
    """
    Remove a SingletonLock left behind by a Chrome that is no longer running.
    A stale lock otherwise forces a fallback to an empty (logged-out) profile.
    Only clears the lock if the PID it references is not alive.
    """
    lock = Path(profile_dir) / "SingletonLock"
    try:
        if not lock.is_symlink() and not lock.exists():
            return
        target = os.readlink(lock) if lock.is_symlink() else ""
        pid = None
        if "-" in target:
            tail = target.rsplit("-", 1)[-1]
            if tail.isdigit():
                pid = int(tail)
        alive = False
        if pid:
            try:
                os.kill(pid, 0)
                alive = True
            except ProcessLookupError:
                alive = False
            except PermissionError:
                alive = True  # process exists (owned by another user)
            except OSError:
                alive = False
        if alive:
            return  # a live Chrome holds it — do not touch
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            p = Path(profile_dir) / name
            if p.is_symlink() or p.exists():
                p.unlink(missing_ok=True)
        print(f"[Browser] Cleared stale singleton lock in {profile_dir}")
    except Exception as e:
        print(f"[Browser] Lock cleanup skipped: {e}")


def _screen_size() -> tuple[int, int]:
    """Primary screen size in pixels; falls back to 1920x1080."""
    if _OS == "Darwin":
        try:
            out = subprocess.run(
                ["osascript", "-e",
                 'tell application "Finder" to get bounds of window of desktop'],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()
            parts = [int(x.strip()) for x in out.split(",") if x.strip().lstrip("-").isdigit()]
            if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
                return parts[2], parts[3]
        except Exception:
            pass
    return 1920, 1080


def _user_agent() -> str:
    if _OS == "Windows":
        return (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
    if _OS == "Darwin":
        return (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
    return (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )


def _real_profile_dir(browser: str) -> str:
    home  = Path.home()
    local = os.environ.get("LOCALAPPDATA", "")
    roam  = os.environ.get("APPDATA", "")

    candidates: list[Path] = []

    if _OS == "Windows":
        m = {
            "chrome":   [Path(local) / "Google"          / "Chrome"          / "User Data"],
            "edge":     [Path(local) / "Microsoft"        / "Edge"            / "User Data"],
            "brave":    [Path(local) / "BraveSoftware"    / "Brave-Browser"   / "User Data"],
            "vivaldi":  [Path(local) / "Vivaldi"          / "User Data"],
            "opera":    [Path(roam)  / "Opera Software"   / "Opera Stable",
                         Path(local) / "Opera Software"   / "Opera Stable"],
            "operagx":  [Path(roam)  / "Opera Software"   / "Opera GX Stable",
                         Path(local) / "Opera Software"   / "Opera GX Stable"],
        }
        candidates = m.get(browser, [])

    elif _OS == "Darwin":
        lib = home / "Library" / "Application Support"
        m = {
            "chrome":   [lib / "Google"             / "Chrome"],
            "edge":     [lib / "Microsoft Edge"],
            "brave":    [lib / "BraveSoftware"       / "Brave-Browser"],
            "vivaldi":  [lib / "Vivaldi"],
            "opera":    [lib / "com.operasoftware.Opera"],
            "operagx":  [lib / "com.operasoftware.OperaGX"],
        }
        candidates = m.get(browser, [])

    elif _OS == "Linux":
        cfg = home / ".config"
        m = {
            "chrome":   [cfg / "google-chrome", cfg / "chromium"],
            "edge":     [cfg / "microsoft-edge"],
            "brave":    [cfg / "BraveSoftware" / "Brave-Browser"],
            "vivaldi":  [cfg / "vivaldi"],
            "opera":    [cfg / "opera"],
            "operagx":  [cfg / "opera-gx"],
        }
        candidates = m.get(browser, [])

    for p in candidates:
        if p.exists():
            print(f"[Browser] ✅ Real profile found for {browser}: {p}")
            return str(p)

    fallback = home / ".jarvis_profiles" / browser
    fallback.mkdir(parents=True, exist_ok=True)
    print(f"[Browser] ⚠️  Real profile not found for {browser}, using: {fallback}")
    return str(fallback)

def _firefox_profile_dir() -> Optional[str]:
    home = Path.home()

    if _OS == "Windows":
        base = Path(os.environ.get("APPDATA", "")) / "Mozilla" / "Firefox"
    elif _OS == "Darwin":
        base = home / "Library" / "Application Support" / "Firefox"
    else:
        base = home / ".mozilla" / "firefox"

    ini = base / "profiles.ini"
    if not ini.exists():
        return None

    current: dict[str, str] = {}
    default_path: Optional[str] = None

    for line in ini.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if line.startswith("["):
            p = current.get("Path", "")
            if p and current.get("Default") == "1":
                is_rel = current.get("IsRelative", "1") == "1"
                default_path = str(base / p) if is_rel else p
            current = {}
        elif "=" in line:
            k, _, v = line.partition("=")
            current[k.strip()] = v.strip()

    p = current.get("Path", "")
    if p and current.get("Default") == "1":
        is_rel = current.get("IsRelative", "1") == "1"
        default_path = str(base / p) if is_rel else p

    if default_path and Path(default_path).exists():
        print(f"[Browser] Firefox real profile: {default_path}")
        return default_path
    return None

def _find_opera_windows() -> Optional[str]:
    local  = os.environ.get("LOCALAPPDATA", "")
    prog   = os.environ.get("PROGRAMFILES", "")
    prog86 = os.environ.get("PROGRAMFILES(X86)", "")

    candidates = [
        Path(local)  / "Programs" / "Opera"    / "opera.exe",
        Path(local)  / "Programs" / "Opera GX" / "opera.exe",
        Path(prog)   / "Opera"    / "opera.exe",
        Path(prog86) / "Opera"    / "opera.exe",
    ]
    for p in candidates:
        if p.exists():
            print(f"[Browser] Opera found at: {p}")
            return str(p)

    try:
        import winreg
        keys = [
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\opera.exe",
            r"SOFTWARE\Clients\StartMenuInternet\OperaStable\shell\open\command",
            r"SOFTWARE\Clients\StartMenuInternet\OperaGXStable\shell\open\command",
            r"SOFTWARE\Clients\StartMenuInternet\opera\shell\open\command",
        ]
        for key_path in keys:
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    k   = winreg.OpenKey(hive, key_path)
                    val = winreg.QueryValue(k, None)
                    winreg.CloseKey(k)
                    exe = val.strip().strip('"').split('"')[0].split(" --")[0].strip()
                    if exe and Path(exe).exists():
                        print(f"[Browser] Opera found via registry: {exe}")
                        return exe
                except Exception:
                    continue
    except Exception:
        pass

    return shutil.which("opera") or None

def _find_exe_windows(prog_name: str) -> Optional[str]:
    try:
        import winreg
        paths_to_try = [
            rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{prog_name}.exe",
            rf"SOFTWARE\Clients\StartMenuInternet\{prog_name}\shell\open\command",
        ]
        for key_path in paths_to_try:
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    k   = winreg.OpenKey(hive, key_path)
                    val = winreg.QueryValue(k, None)
                    winreg.CloseKey(k)
                    exe = val.strip().strip('"').split('"')[0].split(" --")[0].strip()
                    if exe and Path(exe).exists():
                        return exe
                except Exception:
                    continue
    except Exception:
        pass
    return None

_BROWSER_SPECS: dict[str, dict] = {
    "Windows": {
        "chrome":   {"engine": "chromium", "channel": "chrome",  "bins": []},
        "jarvis_chrome": {"engine": "chromium", "channel": "chrome",  "bins": []},
        "edge":     {"engine": "chromium", "channel": "msedge",  "bins": []},
        "firefox":  {"engine": "firefox",  "channel": None,      "bins": ["firefox.exe"]},
        "opera":    {"engine": "chromium", "channel": None,      "bins": ["opera.exe"],  "special": "opera_windows"},
        "operagx":  {"engine": "chromium", "channel": None,      "bins": [],             "special": "opera_windows"},
        "brave":    {"engine": "chromium", "channel": None,      "bins": ["brave.exe"]},
        "vivaldi":  {"engine": "chromium", "channel": None,      "bins": ["vivaldi.exe"]},
        "safari":   None,
    },
    "Darwin": {
        "chrome":   {"engine": "chromium", "channel": "chrome",  "bins": []},
        "jarvis_chrome": {"engine": "chromium", "channel": "chrome",  "bins": []},
        "edge":     {"engine": "chromium", "channel": "msedge",  "bins": ["microsoft-edge"]},
        "firefox":  {"engine": "firefox",  "channel": None,      "bins": ["firefox"]},
        "opera":    {"engine": "chromium", "channel": None,      "bins": ["opera"]},
        "operagx":  {"engine": "chromium", "channel": None,      "bins": ["opera"]},
        "brave":    {"engine": "chromium", "channel": None,      "bins": ["brave browser", "brave"]},
        "vivaldi":  {"engine": "chromium", "channel": None,      "bins": ["vivaldi"]},
        "safari":   {"engine": "webkit",   "channel": None,      "bins": []},
    },
    "Linux": {
        "chrome":   {"engine": "chromium", "channel": None,
                     "bins": ["google-chrome", "google-chrome-stable", "chromium-browser", "chromium"]},
        "jarvis_chrome": {"engine": "chromium", "channel": None,
                     "bins": ["google-chrome", "google-chrome-stable", "chromium-browser", "chromium"]},
        "edge":     {"engine": "chromium", "channel": None,
                     "bins": ["microsoft-edge", "microsoft-edge-stable"]},
        "firefox":  {"engine": "firefox",  "channel": None, "bins": ["firefox"]},
        "opera":    {"engine": "chromium", "channel": None, "bins": ["opera", "opera-stable"]},
        "operagx":  {"engine": "chromium", "channel": None, "bins": ["opera", "opera-stable"]},
        "brave":    {"engine": "chromium", "channel": None, "bins": ["brave-browser", "brave"]},
        "vivaldi":  {"engine": "chromium", "channel": None, "bins": ["vivaldi-stable", "vivaldi"]},
        "safari":   None,
    },
}

_ALIASES: dict[str, str] = {
    "google chrome":   "chrome",
    "google-chrome":   "chrome",
    "jarvis":          "jarvis_chrome",
    "jarvis browser":  "jarvis_chrome",
    "jarvis chrome":   "jarvis_chrome",
    "jarvis profiel":  "jarvis_chrome",
    "jarvis profile":  "jarvis_chrome",
    "microsoft edge":  "edge",
    "ms edge":         "edge",
    "msedge":          "edge",
    "mozilla firefox": "firefox",
    "opera gx":        "operagx",
    "opera_gx":        "operagx",
}


_ORDINAL_WORDS: dict[int, tuple[str, ...]] = {
    0: ("bovenste", "eerste", "first", "top", "1e", "1ste", "1st"),
    1: ("tweede", "second", "2e", "2nd"),
    2: ("derde", "third", "3e", "3rd"),
    3: ("vierde", "fourth", "4e", "4th"),
    4: ("vijfde", "fifth", "5e", "5th"),
}


def _parse_ordinal(text: str | None) -> int | None:
    """
    Map a positional description to a 0-based index.
    "bovenste/eerste/first/top" -> 0, "tweede/second" -> 1, "laatste/last" -> -1.
    Returns None when no positional word is present.
    """
    t = (text or "").lower()
    if re.search(r"\b(laatste|last)\b", t):
        return -1
    for idx, words in _ORDINAL_WORDS.items():
        if any(re.search(rf"\b{re.escape(w)}\b", t) for w in words):
            return idx
    return None


def _browser_key(name: str | None) -> str | None:
    if not name:
        return None
    name = name.lower().strip()
    return _ALIASES.get(name, name)


def _is_chrome_name(name: str | None) -> bool:
    return _browser_key(name) == "chrome"


def _resolve_browser(name: str) -> dict | None:
    name   = _browser_key(name)
    os_map = _BROWSER_SPECS.get(_OS, {})
    spec   = os_map.get(name)
    if spec is None:
        return None

    engine  = spec["engine"]
    channel = spec.get("channel")
    bins    = spec.get("bins", [])
    exe     = None

    if spec.get("special") == "opera_windows":
        exe = _find_opera_windows()
        if not exe:
            print(f"[Browser] ⚠️  Opera executable not found on Windows.")
        return {"engine": engine, "exe": exe, "channel": channel}

    for b in bins:
        found = shutil.which(b)
        if found:
            exe = found
            break

    if not exe and _OS == "Darwin":
        app_names = {
            "chrome":  ["Google Chrome.app"],
            "edge":    ["Microsoft Edge.app"],
            "firefox": ["Firefox.app"],
            "opera":   ["Opera.app", "Opera GX.app"],
            "brave":   ["Brave Browser.app"],
            "vivaldi": ["Vivaldi.app"],
        }
        for app in app_names.get(name, []):
            app_dir = Path("/Applications") / app / "Contents" / "MacOS"
            if app_dir.exists():
                found_bins = list(app_dir.iterdir())
                if found_bins:
                    exe = str(found_bins[0])
                    break

    if not exe and _OS == "Windows" and not channel:
        exe = _find_exe_windows(name)

    return {"engine": engine, "exe": exe, "channel": channel}


def _detect_default_browser() -> str:
    try:
        if _OS == "Windows":
            import winreg
            k = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\Shell\Associations"
                r"\UrlAssociations\http\UserChoice",
            )
            prog_id = winreg.QueryValueEx(k, "ProgId")[0].lower()
            winreg.CloseKey(k)
            for kw in ("edge", "firefox", "opera", "brave", "vivaldi", "chrome"):
                if kw in prog_id:
                    return kw
        elif _OS == "Darwin":
            out = subprocess.run(
                ["defaults", "read",
                 "com.apple.LaunchServices/com.apple.launchservices.secure",
                 "LSHandlers"],
                capture_output=True, text=True, timeout=5,
            ).stdout.lower()
            for kw in ("firefox", "opera", "brave", "vivaldi", "safari", "chrome", "edge"):
                if kw in out:
                    return kw
        elif _OS == "Linux":
            out = subprocess.run(
                ["xdg-settings", "get", "default-web-browser"],
                capture_output=True, text=True, timeout=5,
            ).stdout.lower()
            for kw in ("firefox", "opera", "brave", "vivaldi", "chrome", "edge"):
                if kw in out:
                    return kw
    except Exception:
        pass
    return "chrome"


class _BrowserSession:
    """
    Bir tarayıcı örneği için tam oturum.
    Tüm tarayıcılar launch_persistent_context ile gerçek profil üzerinde açılır.
    """

    def __init__(self, browser_name: str):
        self.browser_name = browser_name
        self._spec        = _resolve_browser(browser_name)

        self._loop:    asyncio.AbstractEventLoop | None = None
        self._thread:  threading.Thread | None          = None
        self._ready    = threading.Event()

        self._pw:      Playwright     | None = None
        self._context: BrowserContext | None = None
        self._page:    Page           | None = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name=f"BrowserThread-{self.browser_name}",
        )
        self._thread.start()
        self._ready.wait(timeout=20)

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._async_init())
        self._ready.set()
        self._loop.run_forever()

    async def _async_init(self):
        self._pw = await async_playwright().start()

    def run(self, coro, timeout: int = 60) -> str:
        if not self._loop:
            raise RuntimeError(f"Session for '{self.browser_name}' not started.")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=timeout)

    def close(self):
        if self._loop:
            asyncio.run_coroutine_threadsafe(self._async_close(), self._loop).result(10)

    async def _async_close(self):
        if self._context:
            try:
                await self._context.close()
            except Exception:
                pass
        if self._pw:
            try:
                await self._pw.stop()
            except Exception:
                pass
        self._context = self._page = None

    def _context_is_live(self) -> bool:
        """Return False when Playwright still holds a closed browser context."""
        if self._context is None:
            return False
        try:
            browser = self._context.browser
            return browser is not None and browser.is_connected()
        except Exception:
            return False

    def _discard_closed_context(self) -> None:
        """Forget stale handles so the next launch creates a fresh browser."""
        self._context = None
        self._page = None

    async def _launch(self):
        """
        Tarayıcıyı gerçek kullanıcı profiliyle başlatır.
        Context zaten açıksa hiçbir şey yapmaz.
        """
        if self._context is not None:
            if self._context_is_live():
                return
            print(f"[Browser] Closed context detected for {self.browser_name}; restarting")
            self._discard_closed_context()

        async def _adopt_first_page(maximize: bool = True) -> None:
            # Reuse the page the persistent context already opened instead of
            # spawning a second blank tab, then maximize the window.
            pages = self._context.pages
            self._page = pages[0] if pages else await self._context.new_page()
            if maximize:
                try:
                    cdp = await self._context.new_cdp_session(self._page)
                    info = await cdp.send("Browser.getWindowForTarget")
                    wid = info["windowId"]
                    # A saved window size can race the maximize; reset to normal
                    # first, then maximize, so the final state always wins.
                    try:
                        await cdp.send("Browser.setWindowBounds", {
                            "windowId": wid, "bounds": {"windowState": "normal"}})
                    except Exception:
                        pass
                    await asyncio.sleep(0.2)
                    # Maximized (not native "fullscreen"): on macOS fullscreen
                    # puts the window in its own Space, so new tabs spawn as
                    # separate windows. Maximized keeps one window with proper
                    # tab behavior, filling the screen below the menu bar.
                    await cdp.send("Browser.setWindowBounds", {
                        "windowId": wid, "bounds": {"windowState": "maximized"}})
                except Exception:
                    pass
                # NOTE: no AppleScript here — with the user's own Chrome also
                # running, 'front window of "Google Chrome"' is ambiguous and may
                # target the wrong instance. CDP above targets exactly this window.
                # Diagnostic: record the actual resulting window size so we can
                # tell what the running app produces (vs an isolated test).
                try:
                    cdp2 = await self._context.new_cdp_session(self._page)
                    info2 = await cdp2.send("Browser.getWindowForTarget")
                    bounds = await cdp2.send(
                        "Browser.getWindowBounds", {"windowId": info2["windowId"]})
                    dbg = JARVIS_CHROME_PROFILE / "_jarvis_window_debug.json"
                    import json as _json
                    dbg.write_text(_json.dumps({
                        "browser": self.browser_name,
                        "screen": list(_screen_size()),
                        "bounds": bounds.get("bounds"),
                    }))
                    print(f"[Browser] window after launch: {bounds.get('bounds')}")
                except Exception:
                    pass

        self._adopt_first_page = _adopt_first_page

        if self._spec is None:
            raise RuntimeError(
                f"'{self.browser_name}' bu platformda ({_OS}) desteklenmiyor."
            )

        engine_name = self._spec["engine"]
        exe         = self._spec["exe"]
        channel     = self._spec["channel"]
        engine_obj  = getattr(self._pw, engine_name)

        if engine_name == "firefox":
            profile = _firefox_profile_dir() or str(
                Path.home() / ".jarvis_profiles" / "firefox"
            )
            kwargs: dict = {
                "headless":    False,
                "slow_mo":     0,
                "viewport":    None,
                "no_viewport": True,
            }
            if exe:
                kwargs["executable_path"] = exe
            try:
                self._context = await engine_obj.launch_persistent_context(profile, **kwargs)
            except Exception as e:
                print(f"[Browser] Firefox real profile failed ({e}), using JARVIS profile")
                jarvis = str(Path.home() / ".jarvis_profiles" / "firefox_jarvis")
                Path(jarvis).mkdir(parents=True, exist_ok=True)
                self._context = await engine_obj.launch_persistent_context(jarvis, **kwargs)

            await asyncio.sleep(0.5)  
            self._page = await self._context.new_page()
            print(f"[Browser] ✅ Firefox launched")
            return

        if engine_name == "webkit":
            safari_profile = str(Path.home() / ".jarvis_profiles" / "safari")
            Path(safari_profile).mkdir(parents=True, exist_ok=True)
            kwargs = {
                "headless":    False,
                "slow_mo":     0,
                "viewport":    None,
                "no_viewport": True,
            }
            self._context = await engine_obj.launch_persistent_context(safari_profile, **kwargs)
            await asyncio.sleep(0.5)
            self._page = await self._context.new_page()
            print(f"[Browser] ✅ Safari launched")
            return

        if self.browser_name == "jarvis_chrome":
            profile = _jarvis_chrome_profile_dir()
        else:
            profile = _real_profile_dir(self.browser_name)

        # A Chrome that didn't exit cleanly leaves a SingletonLock that would
        # otherwise force a fallback to an empty (logged-out) profile.
        _clear_stale_singleton_lock(profile)

        kwargs = {
            "headless":    False,
            "slow_mo":     0,
            "viewport":    None,
            "no_viewport": True,
            # Keep Chrome's sandbox on so it doesn't show the "--no-sandbox …
            # stability and security will suffer" warning bar.
            "chromium_sandbox": True,
            # Playwright still injects --no-sandbox/--enable-automation as default
            # args; ignoring them removes both warning bars (chromium_sandbox
            # alone does NOT drop --no-sandbox here).
            "ignore_default_args": ["--enable-automation", "--no-sandbox"],
            "args": [
                # Window sizing is finalized after launch via AppleScript "zoom"
                # (screen/Retina-scaling independent). --start-maximized is just
                # an initial hint; it is unreliable on macOS by itself.
                "--start-maximized",
                # NOTE: do NOT add --disable-blink-features=AutomationControlled;
                # Chrome flags it as an unsupported flag and shows a warning bar.
                "--no-first-run",
                "--disable-default-apps",
                "--no-default-browser-check",
                "--disable-features=Translate",
                "--disable-infobars",
                # Let YouTube start playing on navigation without a click. This is
                # a supported flag (no "unsupported flag" warning bar) and fixes
                # videos opening paused when launched by voice.
                "--autoplay-policy=no-user-gesture-required",
            ],
        }

        if exe:
            kwargs["executable_path"] = exe
        elif channel:
            kwargs["channel"] = channel

        label = (
            f"{self.browser_name}"
            + (f"/{channel}" if channel else "")
            + (f" @ {exe}" if exe else "")
        )

        try:
            self._context = await engine_obj.launch_persistent_context(profile, **kwargs)
            await asyncio.sleep(0.5)
            await self._adopt_first_page()
            print(f"[Browser] ✅ Launched [{label}] profile={profile}")
            return
        except Exception as e:
            print(f"[Browser] ⚠️  Launch failed for {label}: {e}")

        # jarvis_chrome holds the user's logins — NEVER fall back to an empty
        # profile (that silently logs the user out). Clear the lock, retry once.
        if self.browser_name == "jarvis_chrome":
            _clear_stale_singleton_lock(profile)
            try:
                self._context = await engine_obj.launch_persistent_context(profile, **kwargs)
                await asyncio.sleep(0.5)
                await self._adopt_first_page()
                print(f"[Browser] ✅ Launched [{label}] (retry) profile={profile}")
                return
            except Exception as e2:
                raise RuntimeError(
                    f"Could not launch Jarvis Chrome profile ({profile}); "
                    f"another Chrome may be using it. Error: {e2}"
                ) from e2

        jarvis_profile = str(Path.home() / ".jarvis_profiles" / self.browser_name)
        Path(jarvis_profile).mkdir(parents=True, exist_ok=True)
        print(f"[Browser] Retrying with JARVIS profile: {jarvis_profile}")

        try:
            self._context = await engine_obj.launch_persistent_context(jarvis_profile, **kwargs)
            await asyncio.sleep(0.5)
            await self._adopt_first_page()
            print(f"[Browser] ✅ Launched [{label}] with JARVIS profile")
        except Exception as e2:
            raise RuntimeError(f"Could not launch {self.browser_name}: {e2}") from e2


    async def _get_page(self) -> Page:
        await self._launch()
        # A user may close the persistent browser window while this session
        # remains cached in the registry. Recover once instead of reusing the
        # dead BrowserContext forever.
        try:
            if self._page is None or self._page.is_closed():
                self._page = await self._context.new_page()
                await asyncio.sleep(0.2)
        except Exception as exc:
            message = str(exc).lower()
            if not any(part in message for part in (
                "target page, context or browser has been closed",
                "target page, context or browser closed",
                "browser has been closed",
                "context closed",
            )):
                raise
            print(f"[Browser] Stale context while opening a page; restarting: {exc}")
            self._discard_closed_context()
            await self._launch()
            self._page = await self._context.new_page()
            await asyncio.sleep(0.2)
        return self._page

    async def go_to(self, url: str) -> str:

        url      = _normalize_url(url)
        page     = await self._get_page()
        prev_url = page.url

        async def _do_goto(p: Page) -> str:
            """Attempt navigation and return the resulting URL (may still be blank)."""
            try:
                await p.goto(url, wait_until="domcontentloaded", timeout=30_000)
                await asyncio.sleep(0.3)
            except PlaywrightTimeout:
                pass   # page may have partially loaded — check URL below
            except Exception as e:
                print(f"[Browser] goto exception (non-fatal): {e}")
            return p.url

        result_url = await _do_goto(page)

        if result_url in ("about:blank", "", None, prev_url) and prev_url in ("about:blank", "", None):
            print(f"[Browser] Still blank after goto — retrying on new tab: {url}")
            try:
                new_page   = await self._context.new_page()
                self._page = new_page
                result_url = await _do_goto(new_page)
            except Exception as e:
                print(f"[Browser] New-tab retry failed: {e}")

        if result_url and result_url not in ("about:blank", "", None):
            return f"Opened: {result_url}"
        return f"Could not open: {url}"

    async def search(self, query: str, engine: str = "google") -> str:
        _engines = {
            "google":     "https://www.google.com/search?q=",
            "bing":       "https://www.bing.com/search?q=",
            "duckduckgo": "https://duckduckgo.com/?q=",
            "yandex":     "https://yandex.com/search/?text=",
        }
        base = _engines.get(engine.lower(), _engines["google"])
        return await self.go_to(base + query.replace(" ", "+"))

    async def click(self, selector: str = None, text: str = None) -> str:
        page = await self._get_page()
        try:
            if text:
                await page.get_by_text(text, exact=False).first.click(timeout=8_000)
                return f"Clicked text: '{text}'"
            if selector:
                await page.click(selector, timeout=8_000)
                return f"Clicked selector: {selector}"
            return "No selector or text provided."
        except PlaywrightTimeout:
            return "Element not found (timeout)."
        except Exception as e:
            return f"Click error: {e}"

    async def type_text(self, selector: str = None, text: str = "",
                        clear_first: bool = True) -> str:
        page = await self._get_page()
        try:
            el = page.locator(selector).first if selector else page.locator(":focus")
            if clear_first:
                await el.clear()
            await el.type(text, delay=50)
            return "Text typed."
        except Exception as e:
            return f"Type error: {e}"

    async def scroll(self, direction: str = "down", amount: int = 500) -> str:
        page = await self._get_page()
        try:
            y = amount if direction == "down" else -amount
            await page.mouse.wheel(0, y)
            return f"Scrolled {direction}."
        except Exception as e:
            return f"Scroll error: {e}"

    async def press(self, key: str) -> str:
        page = await self._get_page()
        try:
            await page.keyboard.press(key)
            return f"Pressed: {key}"
        except Exception as e:
            return f"Key error: {e}"

    async def get_text(self) -> str:
        page = await self._get_page()
        try:
            text = await page.inner_text("body")
            return text[:4_000]
        except Exception as e:
            return f"Could not get page text: {e}"

    async def inspect_page(self, limit: int = 80) -> str:
        page = await self._get_page()
        limit = max(1, min(int(limit or 80), 200))
        try:
            data = await page.evaluate(
                """(limit) => {
                    const isVisible = (el) => {
                        const style = window.getComputedStyle(el);
                        if (
                            style.display === 'none' ||
                            style.visibility === 'hidden' ||
                            Number(style.opacity) === 0
                        ) return false;
                        const rect = el.getBoundingClientRect();
                        return rect.width > 1 && rect.height > 1 &&
                            rect.bottom >= 0 && rect.right >= 0 &&
                            rect.top <= window.innerHeight &&
                            rect.left <= window.innerWidth;
                    };
                    const textOf = (el) => (
                        el.getAttribute('aria-label') ||
                        el.getAttribute('title') ||
                        el.getAttribute('alt') ||
                        el.getAttribute('placeholder') ||
                        el.innerText ||
                        el.textContent ||
                        ''
                    ).replace(/\\s+/g, ' ').trim();
                    const selectorOf = (el) => {
                        if (el.id) return `${el.tagName.toLowerCase()}#${CSS.escape(el.id)}`;
                        const role = el.getAttribute('role');
                        const label = el.getAttribute('aria-label');
                        if (role && label) {
                            return `[role="${CSS.escape(role)}"][aria-label="${CSS.escape(label)}"]`;
                        }
                        const href = el.getAttribute('href');
                        if (href && href.startsWith('/watch')) return `a[href="${CSS.escape(href)}"]`;
                        return el.tagName.toLowerCase();
                    };
                    const selector = [
                        'a[href]',
                        'button',
                        'input',
                        'textarea',
                        'select',
                        '[role="button"]',
                        '[role="link"]',
                        '[role="menuitem"]',
                        '[role="tab"]',
                        '[role="textbox"]',
                        '[role="searchbox"]',
                        '[onclick]',
                        'summary',
                        'video'
                    ].join(',');
                    const seen = new Set();
                    const items = [];
                    for (const el of Array.from(document.querySelectorAll(selector))) {
                        if (items.length >= limit) break;
                        if (!isVisible(el)) continue;
                        const rect = el.getBoundingClientRect();
                        const key = [
                            Math.round(rect.left),
                            Math.round(rect.top),
                            Math.round(rect.width),
                            Math.round(rect.height),
                            textOf(el).slice(0, 80),
                            el.getAttribute('href') || ''
                        ].join('|');
                        if (seen.has(key)) continue;
                        seen.add(key);
                        const tag = el.tagName.toLowerCase();
                        const role = el.getAttribute('role') ||
                            (tag === 'a' ? 'link' : tag === 'button' ? 'button' : tag);
                        items.push({
                            role,
                            text: textOf(el).slice(0, 160),
                            href: el.href || el.getAttribute('href') || '',
                            selector: selectorOf(el),
                            x: Math.round(rect.left + rect.width / 2),
                            y: Math.round(rect.top + rect.height / 2),
                        });
                    }
                    return {
                        title: document.title,
                        url: location.href,
                        items,
                    };
                }""",
                limit,
            )
            lines = [
                f"Page: {data.get('title') or '(untitled)'}",
                f"URL: {data.get('url') or page.url}",
                "Visible interactive elements:",
            ]
            for i, item in enumerate(data.get("items", []), 1):
                text = item.get("text") or "(no text)"
                href = item.get("href") or ""
                href_part = f" href={href}" if href else ""
                lines.append(
                    f"{i}. {item.get('role')} text={text!r}{href_part} "
                    f"selector={item.get('selector')} center=({item.get('x')},{item.get('y')})"
                )
            return "\n".join(lines)[:12_000]
        except Exception as e:
            return f"Could not inspect page: {e}"

    async def get_url(self) -> str:
        page = await self._get_page()
        return page.url

    async def fill_form(self, fields: dict) -> str:
        page    = await self._get_page()
        results = []
        for selector, value in fields.items():
            try:
                el = page.locator(selector).first
                await el.clear()
                await el.type(str(value), delay=40)
                results.append(f"✓ {selector}")
            except Exception as e:
                results.append(f"✗ {selector}: {e}")
        return "Form filled: " + ", ".join(results)

    async def smart_click(self, description: str) -> str:
        page = await self._get_page()
        for role in ("button", "link", "searchbox", "textbox", "menuitem", "tab"):
            try:
                loc = page.get_by_role(role, name=description)
                if await loc.count() > 0:
                    await loc.first.click(timeout=5_000)
                    return f"Clicked ({role}): '{description}'"
            except Exception:
                pass
        for attempt in (
            lambda: page.get_by_text(description, exact=False).first.click(timeout=5_000),
            lambda: page.get_by_placeholder(description, exact=False).first.click(timeout=5_000),
            lambda: page.locator(
                f'[alt*="{description}" i],[title*="{description}" i],'
                f'[aria-label*="{description}" i]'
            ).first.click(timeout=5_000),
        ):
            try:
                await attempt()
                return f"Clicked: '{description}'"
            except Exception:
                pass

        # Positional fallback: "open the top/first result", "second button",
        # "first video", "last row". These name a position, not an element label.
        ordinal = _parse_ordinal(description)
        if ordinal is not None:
            desc_l = (description or "").lower()
            page_url = page.url.lower()
            selector_groups: list[tuple[str, tuple[str, ...]]] = []

            if "video" in desc_l or "youtube.com" in page_url:
                selector_groups.append(("video", (
                    "ytd-video-renderer a#video-title",
                    "ytd-rich-item-renderer a#video-title-link",
                    "ytd-grid-video-renderer a#video-title",
                    "a[href*='/watch']:has(img)",
                    "a[href*='/watch']",
                    "video",
                )))

            if any(word in desc_l for word in ("resultaat", "result", "zoekresultaat", "search")):
                selector_groups.append(("result", (
                    "[role='main'] a[href]",
                    "main a[href]",
                    "[data-testid='cellInnerDiv'] a[href]",
                    "article a[href]",
                )))

            if any(word in desc_l for word in ("knop", "button")):
                selector_groups.append(("button", (
                    "button:visible",
                    "[role='button']:visible",
                    "input[type='button']:visible",
                    "input[type='submit']:visible",
                )))

            if any(word in desc_l for word in ("link", "pagina", "page")):
                selector_groups.append(("link", (
                    "[role='main'] a[href]",
                    "main a[href]",
                    "a[href]",
                )))

            selector_groups.append(("item", (
                "tr.zA",                          # Gmail conversation rows
                "[role='main'] [role='row']",
                "[role='listitem']",
                "[role='article']",
                "[data-testid='cellInnerDiv']",
                "main article",
                "main li",
                "main a[href]",
                "article a[href]",
                "a[href]:has(img)",
                "button:visible",
                "[role='button']:visible",
                "a[href]",
            )))

            seen_selectors: set[str] = set()
            selectors: list[tuple[str, str]] = []
            for label, group in selector_groups:
                for sel in group:
                    if sel not in seen_selectors:
                        seen_selectors.add(sel)
                        selectors.append((label, sel))

            for label, sel in selectors:
                try:
                    loc = page.locator(sel)
                    n = await loc.count()
                    if n == 0:
                        continue
                    idx = ordinal if ordinal >= 0 else n + ordinal
                    if 0 <= idx < n:
                        await loc.nth(idx).click(timeout=5_000)
                        return f"Clicked {label} #{idx + 1} ({sel}): '{description}'"
                except Exception:
                    continue

        return f"Could not find element: '{description}'"

    async def smart_type(self, description: str, text: str) -> str:
        page = await self._get_page()
        candidates = [
            ("placeholder", page.get_by_placeholder(description, exact=False)),
            ("label",       page.get_by_label(description, exact=False)),
            ("role",        page.get_by_role("textbox", name=description)),
            ("searchbox",   page.get_by_role("searchbox")),
            ("combobox",    page.get_by_role("combobox", name=description)),
        ]
        for method, loc in candidates:
            try:
                el = loc.first
                if await el.count() == 0:
                    continue
                await el.clear()
                await el.type(text, delay=50)
                return f"Typed into ({method}): '{description}'"
            except Exception:
                continue
        return f"Could not find input: '{description}'"

    async def new_tab(self, url: str = "") -> str:
        page = await self._get_page()
        ctx  = page.context
        new  = await ctx.new_page()
        self._page = new
        if url:
            return await self.go_to(url)
        return "New tab opened."

    async def close_tab(self) -> str:
        page = self._page
        if page and not page.is_closed():
            ctx   = page.context
            await page.close()
            pages = ctx.pages
            self._page = pages[-1] if pages else None
            if self._page:
                try:
                    await self._page.bring_to_front()
                except Exception:
                    pass
            return "Tab closed."
        return "No active tab to close."

    async def list_tabs(self) -> str:
        page = await self._get_page()
        pages = page.context.pages
        if not pages:
            return "No open tabs."
        lines = []
        for i, p in enumerate(pages):
            try:
                title = await p.title()
            except Exception:
                title = ""
            marker = " ◀ active" if p is self._page else ""
            lines.append(f"  [{i}] {title[:45]} — {p.url}{marker}")
        return "Open tabs:\n" + "\n".join(lines)

    async def switch_tab(self, index=None, match: str = None) -> str:
        """Switch the active tab by index (0-based, negatives allowed) or by a
        URL/title substring (e.g. 'x', 'gmail')."""
        page  = await self._get_page()
        pages = page.context.pages
        if not pages:
            return "No open tabs."

        target = None
        if index is not None and str(index).lstrip("-").isdigit():
            i = int(index)
            if -len(pages) <= i < len(pages):
                target = pages[i]

        if target is None and match:
            m = str(match).lower().strip()
            for p in pages:
                try:
                    title = (await p.title()).lower()
                except Exception:
                    title = ""
                if m and (m in p.url.lower() or m in title):
                    target = p
                    break

        if target is None:
            return f"No tab matched (index={index}, match={match})."

        self._page = target
        try:
            await target.bring_to_front()
        except Exception:
            pass
        try:
            title = await target.title()
        except Exception:
            title = ""
        return f"Switched to tab: {title[:50]} ({target.url})"

    async def screenshot(self, path: str = None) -> str:
        page = await self._get_page()
        try:
            if path:
                save_path = path
            else:
                # Jarvis workspace: outputs/screenshots/ (not the Desktop)
                shots_dir = BASE_DIR / "outputs" / "screenshots"
                shots_dir.mkdir(parents=True, exist_ok=True)
                save_path = str(shots_dir / "jarvis_screenshot.png")
            await page.screenshot(path=save_path, full_page=False)
            return f"Screenshot saved: {save_path}"
        except Exception as e:
            return f"Screenshot error: {e}"

    async def back(self) -> str:
        page = await self._get_page()
        try:
            await page.go_back(timeout=10_000)
            return f"Navigated back: {page.url}"
        except Exception as e:
            return f"Back error: {e}"

    async def forward(self) -> str:
        page = await self._get_page()
        try:
            await page.go_forward(timeout=10_000)
            return f"Navigated forward: {page.url}"
        except Exception as e:
            return f"Forward error: {e}"

    async def reload(self) -> str:
        page = await self._get_page()
        try:
            await page.reload(timeout=15_000)
            return f"Page reloaded: {page.url}"
        except Exception as e:
            return f"Reload error: {e}"

    async def close_browser(self) -> str:
        await self._async_close()
        return f"{self.browser_name} closed."

class _SessionRegistry:
    """Tüm aktif tarayıcı oturumlarını yönetir."""

    def __init__(self):
        self._sessions:       dict[str, _BrowserSession] = {}
        self._active_browser: str                        = ""
        self._lock            = threading.Lock()

    def _get_or_create(self, browser_name: str) -> _BrowserSession:
        with self._lock:
            if browser_name not in self._sessions:
                sess = _BrowserSession(browser_name)
                sess.start()
                self._sessions[browser_name] = sess
                print(f"[Registry] New session: {browser_name}")
            return self._sessions[browser_name]

    def get(self, browser_name: str | None = None) -> _BrowserSession:
        if not browser_name:
            browser_name = self._active_browser or _detect_default_browser()
        browser_name = _ALIASES.get(browser_name.lower().strip(), browser_name.lower().strip())
        sess = self._get_or_create(browser_name)
        self._active_browser = browser_name
        return sess

    def switch(self, browser_name: str) -> str:
        browser_name = _ALIASES.get(browser_name.lower().strip(), browser_name.lower().strip())
        self._get_or_create(browser_name)
        self._active_browser = browser_name
        return f"Active browser → {browser_name}"

    def close_one(self, browser_name: str) -> str:
        with self._lock:
            sess = self._sessions.pop(browser_name, None)
        if sess:
            sess.close()
            if self._active_browser == browser_name:
                self._active_browser = ""
            return f"{browser_name} closed."
        return f"No active session for: {browser_name}"

    def close_all(self) -> str:
        with self._lock:
            names    = list(self._sessions.keys())
            sessions = list(self._sessions.values())
            self._sessions.clear()
            self._active_browser = ""
        for s in sessions:
            try:
                s.close()
            except Exception:
                pass
        return "All browsers closed: " + (", ".join(names) if names else "none")

    def list_sessions(self) -> str:
        with self._lock:
            if not self._sessions:
                return "No active browser sessions."
            lines = []
            for name in self._sessions:
                marker = " ◀ active" if name == self._active_browser else ""
                lines.append(f"  • {name}{marker}")
            return "Open browsers:\n" + "\n".join(lines)


_registry = _SessionRegistry()

def browser_control(
    parameters:    dict = None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params  = parameters or {}
    action  = params.get("action", "").lower().strip()
    browser = params.get("browser", "").lower().strip() or None
    browser_key = _browser_key(browser)
    current_window_value = params.get("current_window", params.get("use_current_window"))
    chrome_navigation_actions = {"go_to", "search", "new_tab"}
    chrome_visible_actions = {
        "click", "smart_click", "type", "smart_type", "scroll", "press",
        "back", "forward", "reload", "get_url", "inspect_page", "screenshot",
        "switch_tab", "list_tabs", "close_tab",
    }
    # Opening a URL is most useful in the Chrome window the user already has in
    # front of them. Follow-up clicks/typing without a browser parameter must
    # stay on that same visible window instead of silently switching to Jarvis's
    # separate Playwright profile. Callers can explicitly request
    # current_window=false when DOM-level Playwright control is required.
    # A model-generated current_window=false must never move an ordinary Chrome
    # command into a second profile/window. Only the explicit internal browser
    # name "jarvis_chrome" opts into Playwright on macOS.
    if _OS == "Darwin" and browser_key in (None, "chrome"):
        use_current_window = action in chrome_navigation_actions | chrome_visible_actions
    elif current_window_value is None:
        use_current_window = (
            _OS == "Darwin"
            and browser_key in (None, "chrome")
            and action in chrome_navigation_actions | chrome_visible_actions
        )
    else:
        use_current_window = _as_bool(current_window_value)
    # Only an explicit jarvis_chrome target uses the persistent Playwright profile.
    if (
        _OS == "Darwin"
        and not use_current_window
        and browser_key in (None, "chrome", "jarvis_chrome")
    ):
        browser = "jarvis_chrome"
        browser_key = "jarvis_chrome"
    elif _OS == "Darwin" and browser_key == "jarvis_chrome":
        # Explicit current_window + jarvis target → use the visible Chrome window.
        browser_key = "chrome"
        browser = "chrome"
    chrome_navigation = (
        _OS == "Darwin"
        and (browser_key in (None, "chrome"))
        and action in chrome_navigation_actions
    )
    chrome_action_without_browser = _OS == "Darwin" and browser_key is None
    chrome_action = _OS == "Darwin" and (browser_key == "chrome" or chrome_action_without_browser)
    result  = "Unknown action."

    if action == "switch":
        target = browser or params.get("target", "").lower().strip()
        # Safety net: index/match are tab concepts — "switch" with either means
        # switch TAB, not browser (even when a browser param is also supplied).
        if params.get("index") is not None or params.get("match"):
            requested_browser = _browser_key(params.get("browser"))
            if _OS == "Darwin" and requested_browser in (None, "chrome"):
                result = _chrome_current_window_switch_tab(
                    params.get("index"), params.get("match")
                )
            else:
                sess = _registry.get(browser)
                result = sess.run(sess.switch_tab(params.get("index"), params.get("match")))
        elif _OS == "Darwin" and _browser_key(target) in ("chrome", "jarvis_chrome"):
            result = _registry.switch("jarvis_chrome")
        else:
            result = _registry.switch(target) if target else "Please specify a browser."
        _log(player, result)
        return result

    if action == "list_browsers":
        result = _registry.list_sessions()
        _log(player, result)
        return result

    if action == "close_all":
        result = _registry.close_all()
        _log(player, result)
        return result

    if (
        use_current_window
        and chrome_navigation
    ):
        if action == "search":
            query = params.get("query", "")
            engine = params.get("engine", "google").lower()
            engines = {
                "google":     "https://www.google.com/search?q=",
                "bing":       "https://www.bing.com/search?q=",
                "duckduckgo": "https://duckduckgo.com/?q=",
                "yandex":     "https://yandex.com/search/?text=",
            }
            base = engines.get(engine, engines["google"])
            result = _chrome_current_window_url(base + quote_plus(query), new_tab=False)
        else:
            result = _chrome_current_window_url(
                params.get("url", ""),
                new_tab=(action == "new_tab"),
            )
        _log(player, result)
        return result

    if chrome_action and action in chrome_visible_actions:
        result = _chrome_visible_action(params)
        _log(player, result)
        return result

    if chrome_action and not _explicit_false(current_window_value):
        result = (
            "Chrome is configured to use the current user window. "
            "Use computer_control or computer_settings for visible-page keyboard/mouse actions."
        )
        _log(player, result)
        return result

    try:
        sess = _registry.get(browser)
    except Exception as e:
        result = f"Could not start browser session: {e}"
        _log(player, result)
        return result

    try:
        if action == "go_to":
            result = sess.run(sess.go_to(params.get("url", "")))
        elif action == "search":
            result = sess.run(sess.search(params.get("query", ""), params.get("engine", "google")))
        elif action == "click":
            result = sess.run(sess.click(params.get("selector"), params.get("text")))
        elif action == "type":
            result = sess.run(sess.type_text(
                params.get("selector"), params.get("text", ""), params.get("clear_first", True)))
        elif action == "scroll":
            result = sess.run(sess.scroll(params.get("direction", "down"), int(params.get("amount", 500))))
        elif action == "fill_form":
            result = sess.run(sess.fill_form(params.get("fields", {})))
        elif action == "smart_click":
            result = sess.run(sess.smart_click(params.get("description", "")))
        elif action == "smart_type":
            result = sess.run(sess.smart_type(params.get("description", ""), params.get("text", "")))
        elif action == "get_text":
            result = sess.run(sess.get_text())
        elif action == "inspect_page":
            result = sess.run(sess.inspect_page(int(params.get("limit", 80))))
        elif action == "get_url":
            result = sess.run(sess.get_url())
        elif action == "press":
            result = sess.run(sess.press(params.get("key", "Enter")))
        elif action == "new_tab":
            result = sess.run(sess.new_tab(params.get("url", "")))
        elif action == "close_tab":
            result = sess.run(sess.close_tab())
        elif action == "switch_tab":
            result = sess.run(sess.switch_tab(
                params.get("index"),
                params.get("match") or params.get("description") or params.get("text"),
            ))
        elif action == "list_tabs":
            result = sess.run(sess.list_tabs())
        elif action == "screenshot":
            result = sess.run(sess.screenshot(params.get("path")))
        elif action == "back":
            result = sess.run(sess.back())
        elif action == "forward":
            result = sess.run(sess.forward())
        elif action == "reload":
            result = sess.run(sess.reload())
        elif action == "close":
            target = browser or _registry._active_browser
            result = _registry.close_one(target) if target else "No browser specified."
        else:
            result = f"Unknown browser action: '{action}'"

    except concurrent.futures.TimeoutError:
        result = f"Browser action '{action}' timed out (60s)."
    except Exception as e:
        result = f"Browser error ({action}): {e}"

    _log(player, result)
    return result


def _log(player, text: str):
    short = str(text)[:80]
    print(f"[Browser] {short}")
    if player:
        player.write_log(f"[browser] {short[:60]}")
