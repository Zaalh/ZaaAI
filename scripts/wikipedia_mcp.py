#!/usr/bin/env python3
"""
Small Wikipedia MCP server for Jarvis.

This server fetches facts directly from Wikipedia APIs. It does not call an LLM;
Jarvis can use the returned search results, summaries, or article extracts as
tool output.
"""
from __future__ import annotations

import json
import logging
import re
import warnings
from typing import Any
from urllib.parse import quote

import requests
from mcp.server.fastmcp import FastMCP


warnings.filterwarnings(
    "ignore",
    message=r"Field 'lifespan' has an incomplete definition.*",
)
logging.getLogger("mcp.server.lowlevel.server").setLevel(logging.WARNING)


APP_NAME = "ZaaAI-Jarvis-Wikipedia-MCP/1.0"
DEFAULT_LANGUAGE = "nl"
MAX_LIMIT = 10
MAX_ARTICLE_CHARS = 50000

mcp = FastMCP("wikipedia")


def _language(language: str | None) -> str:
    lang = (language or DEFAULT_LANGUAGE).strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,20}", lang):
        raise ValueError("language must be a Wikipedia language code, e.g. 'nl' or 'en'")
    return lang


def _get_json(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    response = requests.get(
        url,
        params=params,
        timeout=15,
        headers={
            "Accept": "application/json",
            "User-Agent": APP_NAME,
        },
    )
    response.raise_for_status()
    return response.json()


def _as_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
def search(query: str, language: str = DEFAULT_LANGUAGE, limit: int = 5) -> str:
    """Search Wikipedia pages by query and return matching page titles/snippets."""
    query = query.strip()
    if not query:
        raise ValueError("query is required")

    lang = _language(language)
    capped_limit = max(1, min(int(limit), MAX_LIMIT))
    data = _get_json(
        f"https://{lang}.wikipedia.org/w/api.php",
        {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": capped_limit,
            "utf8": 1,
            "format": "json",
        },
    )

    results = []
    for item in data.get("query", {}).get("search", []):
        title = item.get("title", "")
        results.append(
            {
                "title": title,
                "pageid": item.get("pageid"),
                "snippet": re.sub(r"<[^>]+>", "", item.get("snippet", "")),
                "url": f"https://{lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}",
            }
        )

    return _as_json({"language": lang, "query": query, "results": results})


@mcp.tool()
def summary(title: str, language: str = DEFAULT_LANGUAGE) -> str:
    """Get a concise Wikipedia summary for a page title."""
    title = title.strip()
    if not title:
        raise ValueError("title is required")

    lang = _language(language)
    data = _get_json(
        f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title, safe='')}"
    )

    return _as_json(
        {
            "language": lang,
            "title": data.get("title"),
            "description": data.get("description"),
            "extract": data.get("extract"),
            "url": data.get("content_urls", {}).get("desktop", {}).get("page"),
            "thumbnail": (data.get("thumbnail") or {}).get("source"),
        }
    )


@mcp.tool()
def article(title: str, language: str = DEFAULT_LANGUAGE, max_chars: int = 12000) -> str:
    """Get plain-text article content for a Wikipedia page title."""
    title = title.strip()
    if not title:
        raise ValueError("title is required")

    lang = _language(language)
    capped_chars = max(1000, min(int(max_chars), MAX_ARTICLE_CHARS))
    data = _get_json(
        f"https://{lang}.wikipedia.org/w/api.php",
        {
            "action": "query",
            "prop": "extracts|info",
            "explaintext": 1,
            "exsectionformat": "plain",
            "redirects": 1,
            "titles": title,
            "inprop": "url",
            "format": "json",
            "formatversion": 2,
        },
    )

    pages = data.get("query", {}).get("pages", [])
    if not pages:
        raise ValueError(f"No Wikipedia page found for '{title}'")

    page = pages[0]
    if page.get("missing"):
        raise ValueError(f"No Wikipedia page found for '{title}'")

    extract = page.get("extract") or ""
    truncated = len(extract) > capped_chars
    if truncated:
        extract = extract[:capped_chars].rstrip() + "\n\n[truncated]"

    return _as_json(
        {
            "language": lang,
            "title": page.get("title"),
            "pageid": page.get("pageid"),
            "url": page.get("fullurl"),
            "truncated": truncated,
            "extract": extract,
        }
    )


if __name__ == "__main__":
    mcp.run("stdio")
