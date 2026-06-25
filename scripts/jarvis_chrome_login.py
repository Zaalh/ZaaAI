#!/usr/bin/env python3
"""
One-time login for Jarvis's dedicated Chrome profile.

Opens the Jarvis Chrome profile *via Playwright* (the same launch mode Jarvis
uses) so that whatever you log into stays decryptable and persists. Log into
Google / X / etc., then simply close the Chrome window — your sessions are saved.

Usage:  python3 scripts/jarvis_chrome_login.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions.browser_control import _jarvis_chrome_profile_dir, _resolve_browser
from playwright.async_api import async_playwright

START_PAGES = [
    "https://accounts.google.com",
]


async def main() -> None:
    profile = _jarvis_chrome_profile_dir()
    spec = _resolve_browser("chrome")
    args = [
        "--start-maximized",
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
        "--restore-last-session",
    ]
    async with async_playwright() as p:
        kwargs = dict(headless=False, no_viewport=True, args=args)
        if spec and spec.get("exe"):
            kwargs["executable_path"] = spec["exe"]
        elif spec and spec.get("channel"):
            kwargs["channel"] = spec["channel"]

        ctx = await p.chromium.launch_persistent_context(profile, **kwargs)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(START_PAGES[0])
        print("=" * 60)
        print("Jarvis Chrome is open. Log in to Google / X / any sites you want.")
        print("When done, just CLOSE the Chrome window — sessions are saved.")
        print("=" * 60)

        # Wait until the user closes the window (all pages gone / context closed).
        closed = asyncio.Event()
        ctx.on("close", lambda: closed.set())
        try:
            while not closed.is_set():
                if not ctx.pages:
                    break
                await asyncio.sleep(1)
        finally:
            try:
                await ctx.close()
            except Exception:
                pass
    print("Saved. Jarvis will reuse these logins.")


if __name__ == "__main__":
    asyncio.run(main())
