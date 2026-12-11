"""Serveur MCP unifié DSH-Core pour Hermes Agent (Pipelines 1 + 2 + 3).

Expose nativement dans un seul processus stdio rapide :
- Pipeline 1 (Mémoriel 4D) : ``recall_4d_context``, ``list_approved_obsidian_rules``, ``lookup_code_map``
- Pipeline 2 (Recherche & Scraping) : ``web_search``, ``crawl_markdown``, ``search_and_crawl``
- Pipeline 3 (Vision v2 hybride) : ``analyze_document_vision_v2``, ``vision_v2_capabilities``
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

load_dotenv(REPO_ROOT / ".env")

import mcp_memory_4d
import mcp_search_crawl
import mcp_vision_v2

mcp = MCPServer("dsh-core")

UNIFIED_TOOL_NAMES: tuple[str, ...] = (
    "recall_4d_context",
    "list_approved_obsidian_rules",
    "lookup_code_map",
    "web_search",
    "crawl_markdown",
    "search_and_crawl",
    "analyze_document_vision_v2",
    "vision_v2_capabilities",
)


# --- Pipeline 1 : Mémoriel 4D (Obsidian dsh-vault + Qdrant 1024d + Neo4j) ---

@mcp.tool()
def recall_4d_context(query: str, top_k: int = 5) -> str:
    """Interroge simultanément Obsidian (dsh-vault, exclusions RIB/commissions/encours actives), Qdrant (BGE-M3) et Neo4j."""
    return mcp_memory_4d.recall_4d_context(query=query, top_k=top_k)


@mcp.tool()
def list_approved_obsidian_rules() -> str:
    """Liste les règles métier approuvées dans Obsidian (dsh-vault) et knowledge/rules avec leur SHA-256."""
    return mcp_memory_4d.list_approved_obsidian_rules()


@mcp.tool()
def lookup_code_map(symbol_or_file: str, domain: str = "all") -> str:
    """Recherche un symbole ou fichier dans les notes d'architecture de A:\\obsidian\\dsh-vault."""
    return mcp_memory_4d.lookup_code_map(symbol_or_file=symbol_or_file, domain=domain)


# --- Pipeline 2 : Recherche & Scraping (SearXNG :8088 + Crawl4AI :11235 + SSRF) ---

@mcp.tool()
def web_search(query: str, max_results: int = 5, language: str = "fr") -> str:
    """Recherche web gratuite via SearXNG JSON (sans clé API)."""
    return mcp_search_crawl.web_search(query=query, max_results=max_results, language=language)


@mcp.tool()
def crawl_markdown(url: str, max_chars: int = 12000) -> str:
    """Extrait le contenu d'une URL publique en Markdown propre via Crawl4AI (garde-fou SSRF strict)."""
    return mcp_search_crawl.crawl_markdown(url=url, max_chars=max_chars)


@mcp.tool()
def search_and_crawl(
    query: str,
    max_results: int = 5,
    crawl_top: int = 2,
    language: str = "fr",
    max_chars_per_page: int = 8000,
) -> str:
    """Pipeline unifié : recherche SearXNG JSON puis extraction Markdown propre Crawl4AI."""
    return mcp_search_crawl.search_and_crawl(
        query=query,
        max_results=max_results,
        crawl_top=crawl_top,
        language=language,
        max_chars_per_page=max_chars_per_page,
    )


# --- Pipeline 3 : Vision v2 hybride (PyMuPDF -> Qwen4-35B-A3B -> MiMo-V2.6-Pro) ---

@mcp.tool()
def analyze_document_vision_v2(
    file_path: str,
    mode: str = "hybrid",
    max_pages: int = 2,
    dpi: int = 150,
    confidence_threshold: float = 0.80,
) -> str:
    """Analyse un PDF ou une image via Vision v2 (défaut hybrid : PyMuPDF -> Qwen4-35B-A3B -> escalade MiMo-V2.6-Pro)."""
    return mcp_vision_v2.analyze_document_vision_v2(
        file_path=file_path,
        mode=mode,
        max_pages=max_pages,
        dpi=dpi,
        confidence_threshold=confidence_threshold,
    )


@mcp.tool()
def vision_v2_capabilities() -> str:
    """Détecte les moteurs Vision v2 locaux disponibles (PyMuPDF, Docling, PaddleOCR-VL, Ollama/NuExtract3)."""
    return mcp_vision_v2.vision_v2_capabilities()


if __name__ == "__main__":
    if "--list-tools" in sys.argv:
        print(json.dumps({"server": "dsh-core", "tools": list(UNIFIED_TOOL_NAMES)}, indent=2))
    else:
        mcp.run(transport="stdio")
