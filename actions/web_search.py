#web_search.py
import json
import os
import sys
from pathlib import Path
from urllib.parse import urljoin

def _get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR        = _get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"


def _load_config() -> dict:
    try:
        with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _get_api_key() -> str:
    return _load_config()["gemini_api_key"]


def _config_value(name: str, env_name: str, default: str = "") -> str:
    value = os.environ.get(env_name)
    if value is None:
        value = _load_config().get(name, default)
    return str(value or "").strip()


def _search_backend() -> str:
    backend = _config_value("web_search_backend", "WEB_SEARCH_BACKEND", "searxng").lower()
    return backend if backend in {"auto", "searxng", "gemini", "ddg"} else "searxng"


def _searxng_url(required: bool = False) -> str:
    default = "http://127.0.0.1:8080" if required else ""
    return _config_value("searxng_url", "SEARXNG_URL", default).rstrip("/")


def _gemini_search(query: str) -> str:
    from google import genai

    client   = genai.Client(api_key=_get_api_key())
    response = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=query,
        config={"tools": [{"google_search": {}}]},
    )

    text = ""
    for part in response.candidates[0].content.parts:
        if hasattr(part, "text") and part.text:
            text += part.text

    text = text.strip()
    if not text:
        raise ValueError("Gemini returned an empty response.")
    return text


def _ddg_search(query: str, max_results: int = 6) -> list[dict]:
    try:
        from ddgs import DDGS
    except ImportError:
        from duckduckgo_search import DDGS

    results = []
    with DDGS() as ddgs:
        for r in ddgs.text(query, max_results=max_results):
            results.append({
                "title":   r.get("title",  ""),
                "snippet": r.get("body",   ""),
                "url":     r.get("href",   ""),
            })
    return results


def _searxng_search(query: str, max_results: int = 6) -> list[dict]:
    import requests

    base_url = _searxng_url(required=True)
    endpoint = urljoin(f"{base_url}/", "search")
    response = requests.get(
        endpoint,
        params={
            "q": query,
            "format": "json",
            "language": "all",
        },
        headers={"Accept": "application/json"},
        timeout=12,
    )
    response.raise_for_status()
    data = response.json()

    results = []
    for r in data.get("results", [])[:max_results]:
        results.append({
            "title":   r.get("title", ""),
            "snippet": r.get("content", ""),
            "url":     r.get("url", ""),
        })
    return results


def _format_results(query: str, results: list[dict], source: str) -> str:
    if not results:
        return f"No results found for: {query}"

    lines = [f"Search results for: {query} ({source})\n"]
    for i, r in enumerate(results, 1):
        if r.get("title"):   lines.append(f"{i}. {r['title']}")
        if r.get("snippet"): lines.append(f"   {r['snippet']}")
        if r.get("url"):     lines.append(f"   {r['url']}")
        lines.append("")
    return "\n".join(lines).strip()

def _compare(items: list[str], aspect: str) -> str:
    query = (
        f"Compare {', '.join(items)} in terms of {aspect}. "
        "Give specific facts and data."
    )
    backend = _search_backend()
    if backend not in {"searxng", "ddg"}:
        try:
            return _gemini_search(query)
        except Exception as e:
            print(f"[WebSearch] ⚠️ Gemini compare failed: {e} — falling back to search results")

    search_func = _searxng_search
    source_name = "SearXNG"
    if backend == "ddg":
        search_func = _ddg_search
        source_name = "DDG"
    all_results: dict[str, list] = {}
    for item in items:
        try:
            all_results[item] = search_func(f"{item} {aspect}", max_results=3)
        except Exception as e:
            if backend == "searxng":
                print(f"[WebSearch] ⚠️ SearXNG compare failed ({e}) — trying DDG for {item}")
                try:
                    all_results[item] = _ddg_search(f"{item} {aspect}", max_results=3)
                    source_name = "SearXNG/DDG"
                    continue
                except Exception:
                    pass
            all_results[item] = []

    lines = [f"Comparison — {aspect.upper()} ({source_name})", "─" * 40]
    for item in items:
        lines.append(f"\n▸ {item}")
        for r in all_results.get(item, [])[:2]:
            if r.get("snippet"):
                lines.append(f"  • {r['snippet']}")
    return "\n".join(lines)

def web_search(
    parameters:     dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    query  = params.get("query", "").strip()
    mode   = params.get("mode",  "search").lower().strip()
    items  = params.get("items", [])
    aspect = params.get("aspect", "general").strip() or "general"

    if not query and not items:
        return "Please provide a search query, sir."

    if items and mode != "compare":
        mode = "compare"

    if player:
        player.write_log(f"[Search] {query or ', '.join(items)}")

    print(f"[WebSearch] 🔍 Query: {query!r}  Mode: {mode}")

    try:
        if mode == "compare" and items:
            print(f"[WebSearch] 📊 Comparing: {items}")
            result = _compare(items, aspect)
            print("[WebSearch] ✅ Compare done.")
            return result

        backend = _search_backend()
        searxng_configured = bool(_searxng_url())

        if backend in {"searxng", "auto"} and (backend == "searxng" or searxng_configured):
            try:
                print("[WebSearch] 🌐 Trying SearXNG...")
                results = _searxng_search(query)
                result = _format_results(query, results, "SearXNG")
                print(f"[WebSearch] ✅ SearXNG: {len(results)} result(s).")
                return result
            except Exception as e:
                if backend == "searxng":
                    print(f"[WebSearch] ⚠️ SearXNG failed ({e}) — trying DDG...")
                    results = _ddg_search(query)
                    result = _format_results(query, results, "DDG")
                    print(f"[WebSearch] ✅ DDG: {len(results)} result(s).")
                    return result
                print(f"[WebSearch] ⚠️ SearXNG failed ({e}) — trying Gemini...")

        if backend in {"gemini", "auto"}:
            try:
                print("[WebSearch] 🌐 Trying Gemini...")
                result = _gemini_search(query)
                print("[WebSearch] ✅ Gemini OK.")
                return result
            except Exception as e:
                print(f"[WebSearch] ⚠️ Gemini failed ({e}) — trying DDG...")

        results = _ddg_search(query)
        result  = _format_results(query, results, "DDG")
        print(f"[WebSearch] ✅ DDG: {len(results)} result(s).")
        return result

    except Exception as e:
        print(f"[WebSearch] ❌ All backends failed: {e}")
        return f"Search failed, sir: {e}"
