"""Serveur MCP unifié DSH-Core : Recherche Web (SearXNG) & Extraction Markdown (Crawl4AI).

Remplace l'ancien serveur ``mcp_scrape.py``.
Exposé via ``mcp_config.json`` sous le nom ``dsh-search-crawl`` pour Hermes / DSH / IDE.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.search_and_crawl_service import (
    DEFAULT_MAX_CHARS,
    SSRFBlockedError,
    crawl_url_markdown,
    search_and_crawl as _search_and_crawl,
    search_web_searxng,
)

mcp = MCPServer("dsh-search-crawl")


@mcp.tool()
def web_search(query: str, max_results: int = 5, language: str = "fr") -> str:
    """Recherche web gratuite via SearXNG JSON (sans clé API)."""
    try:
        res = search_web_searxng(query, max_results=max_results, language=language)
        return json.dumps(res, indent=2, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"error": str(exc), "query": query}, ensure_ascii=False)


@mcp.tool()
def crawl_markdown(url: str, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Extrait le contenu d'une URL publique en Markdown propre via Crawl4AI (avec garde-fou SSRF)."""
    try:
        res = crawl_url_markdown(url, max_chars=max_chars)
        return json.dumps(res, indent=2, ensure_ascii=False)
    except SSRFBlockedError as exc:
        return json.dumps({"status": "ssrf_blocked", "url": url, "error": str(exc)}, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"status": "error", "url": url, "error": str(exc)}, ensure_ascii=False)


@mcp.tool()
def search_and_crawl(
    query: str,
    max_results: int = 5,
    crawl_top: int = 2,
    language: str = "fr",
    max_chars_per_page: int = 8000,
) -> str:
    """Pipeline unifié : recherche SearXNG JSON puis crawl Markdown propre Crawl4AI des premiers résultats."""
    try:
        res = _search_and_crawl(
            query,
            max_results=max_results,
            crawl_top=crawl_top,
            language=language,
            max_chars_per_page=max_chars_per_page,
        )
        return json.dumps(res, indent=2, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"status": "error", "query": query, "error": str(exc)}, ensure_ascii=False)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        from services.search_and_crawl_service import check_pipeline2_health

        print(json.dumps(check_pipeline2_health(), indent=2, ensure_ascii=False))
    else:
        mcp.run(transport="stdio")
