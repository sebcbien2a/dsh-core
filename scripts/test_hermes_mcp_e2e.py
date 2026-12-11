"""Test d'intégration réel bout-en-bout via le protocole MCP stdio (comme Hermes Agent).

Spawne ``mcp_dsh_core.py`` en JSON-RPC stdio, liste ses outils exposés, puis appelle
successivement les 3 pipelines :
  1) ``recall_4d_context`` (Pipeline 1 — Mémoriel 4D)
  2) ``search_and_crawl`` (Pipeline 2 — SearXNG + Crawl4AI)
  3) ``analyze_document_vision_v2`` (Pipeline 3 — Vision v2 hybride sur document test)

Usage::

    python scripts/test_hermes_mcp_e2e.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.vision_v2.benchmark import create_synthetic_invoice_fixtures


def _extract_tool_text(call_result: Any) -> str:
    parts: list[str] = []
    for item in getattr(call_result, "content", []) or []:
        txt = getattr(item, "text", None)
        if txt is not None:
            parts.append(str(txt))
    return "\n".join(parts)


async def run_e2e_mcp() -> dict[str, Any]:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(REPO_ROOT / "mcp_dsh_core.py")],
        env=dict(os.environ),
    )
    report: dict[str, Any] = {"server": "dsh-core", "tools_exposed": [], "calls": []}

    with tempfile.TemporaryDirectory(prefix="hermes_mcp_e2e_") as tmp_dir:
        _, scan_pdf = create_synthetic_invoice_fixtures(Path(tmp_dir))

        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                report["tools_exposed"] = [t.name for t in tools_resp.tools]

                # 1) Pipeline 1 — Mémoriel 4D
                t0 = time.perf_counter()
                r1 = await session.call_tool(
                    "recall_4d_context",
                    arguments={"query": "Architecture dsh-core LiteLLM v1.7 et etat DSH-Core", "top_k": 3},
                )
                dt1 = round((time.perf_counter() - t0) * 1000.0, 1)
                d1 = json.loads(_extract_tool_text(r1))
                top_hit = (d1.get("semantic_hits") or [{}])[0]
                report["calls"].append(
                    {
                        "tool": "recall_4d_context",
                        "ok": bool(d1.get("semantic_hits")) and d1.get("neo4j_status") == "connected",
                        "elapsed_ms": dt1,
                        "preview": (
                            f"Top Qdrant score={top_hit.get('score')} ({top_hit.get('source')}), "
                            f"Neo4j={d1.get('neo4j_status')} ({len(d1.get('graph_hits') or [])} notes)"
                        ),
                    }
                )

                # 2) Pipeline 2 — Recherche & Scraping
                t0 = time.perf_counter()
                r2 = await session.call_tool(
                    "search_and_crawl",
                    arguments={
                        "query": "paint-car.com Efficlear",
                        "max_results": 3,
                        "crawl_top": 1,
                        "max_chars_per_page": 1500,
                    },
                )
                dt2 = round((time.perf_counter() - t0) * 1000.0, 1)
                d2 = json.loads(_extract_tool_text(r2))
                c_page = (d2.get("crawled_pages") or [{}])[0]
                report["calls"].append(
                    {
                        "tool": "search_and_crawl",
                        "ok": d2.get("results_count", 0) > 0 and c_page.get("status") == "ok",
                        "elapsed_ms": dt2,
                        "preview": (
                            f"{d2.get('results_count')} hits SearXNG, crawl OK ({c_page.get('chars')} chars) "
                            f"sur {c_page.get('url')}"
                        ),
                    }
                )

                # 3) Pipeline 3 — Vision v2 hybride (scan image-only -> Qwen4-35B-A3B via LiteLLM)
                t0 = time.perf_counter()
                r3 = await session.call_tool(
                    "analyze_document_vision_v2",
                    arguments={"file_path": str(scan_pdf), "mode": "hybrid", "max_pages": 1},
                )
                dt3 = round((time.perf_counter() - t0) * 1000.0, 1)
                d3 = json.loads(_extract_tool_text(r3))
                doc3 = d3.get("document") or {}
                val3 = d3.get("validation") or {}
                cost3 = d3.get("cost") or {}
                report["calls"].append(
                    {
                        "tool": "analyze_document_vision_v2",
                        "ok": val3.get("arithmetic_consistent") is True and doc3.get("total_ttc") == 1488.0,
                        "elapsed_ms": dt3,
                        "preview": (
                            f"route={d3.get('route_used')}, HT={doc3.get('total_ht')} €, "
                            f"TTC={doc3.get('total_ttc')} € (arithm={val3.get('arithmetic_consistent')}), "
                            f"coût=${cost3.get('estimated_cost_usd')}"
                        ),
                    }
                )

    return report


def main() -> int:
    res = asyncio.run(run_e2e_mcp())
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if all(c["ok"] for c in res["calls"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
