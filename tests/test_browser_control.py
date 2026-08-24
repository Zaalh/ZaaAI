import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import actions.browser_control as browser_module


def test_macos_chrome_go_to_uses_current_window_by_default(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    opener = Mock(return_value="Opened in current Chrome window: https://x.com")
    monkeypatch.setattr(browser_module, "_chrome_current_window_url", opener)

    result = browser_module.browser_control({"action": "go_to", "url": "https://x.com"})

    assert result == "Opened in current Chrome window: https://x.com"
    opener.assert_called_once_with("https://x.com", new_tab=False)


def test_macos_explicit_chrome_go_to_uses_current_window(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    opener = Mock(return_value="ok")
    monkeypatch.setattr(browser_module, "_chrome_current_window_url", opener)

    result = browser_module.browser_control({
        "action": "go_to", "url": "https://x.com", "browser": "chrome",
    })

    assert result == "ok"
    opener.assert_called_once_with("https://x.com", new_tab=False)


def test_macos_search_and_new_tab_use_current_window(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    opener = Mock(return_value="ok")
    monkeypatch.setattr(browser_module, "_chrome_current_window_url", opener)

    browser_module.browser_control({"action": "search", "query": "Twitter X"})
    browser_module.browser_control({"action": "new_tab", "url": "https://x.com"})

    assert opener.call_args_list[0].args == ("https://www.google.com/search?q=Twitter+X",)
    assert opener.call_args_list[0].kwargs == {"new_tab": False}
    assert opener.call_args_list[1].args == ("https://x.com",)
    assert opener.call_args_list[1].kwargs == {"new_tab": True}


def test_followup_smart_click_stays_in_visible_chrome(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    monkeypatch.setattr(browser_module, "_chrome_current_window_dom_click", Mock(return_value=None))
    visible_action = Mock(return_value="Clicked 'Akkoord' at (100, 200)")
    monkeypatch.setattr(browser_module, "_chrome_visible_action", visible_action)

    result = browser_module.browser_control({
        "action": "smart_click", "description": "Akkoord",
    })

    assert result == "Clicked 'Akkoord' at (100, 200)"
    visible_action.assert_called_once_with({
        "action": "smart_click", "description": "Akkoord",
    })


def test_visible_chrome_click_prefers_exact_dom_over_screen_guess(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    dom_click = Mock(return_value="Clicked web element exactly: 'akkoord'")
    monkeypatch.setattr(browser_module, "_chrome_current_window_dom_click", dom_click)

    result = browser_module.browser_control({
        "action": "smart_click", "description": "Akkoord",
    })

    assert result == "Clicked web element exactly: 'akkoord'"
    dom_click.assert_called_once_with("Akkoord")


def test_dom_click_reports_disabled_chrome_setting_without_misclick(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    blocked = Mock(return_value=SimpleNamespace(
        returncode=1,
        stdout="",
        stderr="Het uitvoeren van JavaScript via AppleScript staat uit.",
    ))
    monkeypatch.setattr(browser_module.subprocess, "run", blocked)

    result = browser_module._chrome_current_window_dom_click("Akkoord")

    assert "JavaScript vanuit Apple Events toestaan" in result


def test_dom_not_found_does_not_fall_back_to_screen_guess(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    completed = SimpleNamespace(returncode=0, stdout="JARVIS_NOT_FOUND\n", stderr="")
    monkeypatch.setattr(browser_module.subprocess, "run", Mock(return_value=completed))

    result = browser_module.browser_control({
        "action": "smart_click", "description": "Akkoord",
    })

    assert "no click performed" in result


def test_visible_chrome_inspect_page_uses_dom(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    inspect = Mock(return_value="Page: NU\nVisible interactive elements:\n1. button text='Akkoord'")
    monkeypatch.setattr(browser_module, "_chrome_current_window_dom_inspect", inspect)

    result = browser_module.browser_control({"action": "inspect_page", "limit": 40})

    assert "Akkoord" in result
    inspect.assert_called_once_with(40)


def test_switch_tab_uses_visible_chrome_tabs(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    switch = Mock(return_value="Switched current Chrome tab: NU (https://nu.nl)")
    monkeypatch.setattr(browser_module, "_chrome_current_window_switch_tab", switch)

    result = browser_module.browser_control({"action": "switch_tab", "match": "nu.nl"})

    assert result.startswith("Switched current Chrome tab")
    switch.assert_called_once_with(None, "nu.nl")


def test_list_tabs_uses_visible_chrome_tabs(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    list_tabs = Mock(return_value="Open Chrome tabs:\n[window 1, tab 1] NU")
    monkeypatch.setattr(browser_module, "_chrome_current_window_list_tabs", list_tabs)

    result = browser_module.browser_control({"action": "list_tabs"})

    assert "NU" in result
    list_tabs.assert_called_once_with()


def test_switch_alias_with_match_uses_visible_chrome_tabs(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    switch = Mock(return_value="Switched")
    monkeypatch.setattr(browser_module, "_chrome_current_window_switch_tab", switch)

    result = browser_module.browser_control({"action": "switch", "match": "nu.nl"})

    assert result == "Switched"
    switch.assert_called_once_with(None, "nu.nl")


def test_model_generated_current_window_false_does_not_open_second_chrome(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    opener = Mock(return_value="visible chrome")
    monkeypatch.setattr(browser_module, "_chrome_current_window_url", opener)

    result = browser_module.browser_control({
        "action": "go_to",
        "url": "https://x.com",
        "browser": "chrome",
        "current_window": False,
    })

    assert result == "visible chrome"
    opener.assert_called_once_with("https://x.com", new_tab=False)


def test_explicit_jarvis_chrome_keeps_playwright_route(monkeypatch):
    monkeypatch.setattr(browser_module, "_OS", "Darwin")
    session = Mock()
    session.go_to.return_value = object()
    session.run.return_value = "playwright"
    registry_get = Mock(return_value=session)
    monkeypatch.setattr(browser_module._registry, "get", registry_get)

    result = browser_module.browser_control({
        "action": "go_to", "url": "https://x.com", "browser": "jarvis_chrome",
    })

    assert result == "playwright"
    registry_get.assert_called_once_with("jarvis_chrome")


def test_get_page_relaunches_disconnected_context(monkeypatch):
    session = browser_module._BrowserSession("chrome")
    disconnected_browser = Mock()
    disconnected_browser.is_connected.return_value = False
    stale_context = Mock()
    stale_context.browser = disconnected_browser
    session._context = stale_context
    session._page = Mock()

    fresh_page = Mock()
    fresh_page.is_closed.return_value = False
    fresh_context = Mock()

    async def launch():
        if not session._context_is_live():
            session._discard_closed_context()
        session._context = fresh_context
        session._page = fresh_page

    monkeypatch.setattr(session, "_launch", launch)

    assert asyncio.run(session._get_page()) is fresh_page
    assert session._context is fresh_context


def test_get_page_recovers_when_new_page_reports_closed_context(monkeypatch):
    session = browser_module._BrowserSession("chrome")
    closed_page = Mock()
    closed_page.is_closed.return_value = True
    stale_context = Mock()
    stale_context.new_page = AsyncMock(side_effect=Exception(
        "BrowserContext.new_page: Target page, context or browser has been closed"
    ))
    session._context = stale_context
    session._page = closed_page

    fresh_page = Mock()
    fresh_context = Mock()
    fresh_context.new_page = AsyncMock(return_value=fresh_page)
    launches = 0

    async def launch():
        nonlocal launches
        launches += 1
        if session._context is None:
            session._context = fresh_context

    monkeypatch.setattr(session, "_launch", launch)
    monkeypatch.setattr(browser_module.asyncio, "sleep", AsyncMock())

    assert asyncio.run(session._get_page()) is fresh_page
    assert launches == 2
    fresh_context.new_page.assert_awaited_once()
