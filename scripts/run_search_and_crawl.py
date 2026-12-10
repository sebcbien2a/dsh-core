"""CLI de test rapide pour le Pipeline 2 : SearXNG + Crawl4AI + Dockge.

Usage::

    python scripts/run_search_and_crawl.py --health
    python scripts/run_search_and_crawl.py --search "Paintcar Efficlear vernis"
    python scripts/run_search_and_crawl.py --crawl "https://paint-car.com/fr/boutique/"
    python scripts/run_search_and_crawl.py --query "Paintcar Efficlear" --crawl-top 1
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.search_and_crawl_service import (
    DEFAULT_MAX_CHARS,
    check_pipeline2_health,
    crawl_url_markdown,
    search_and_crawl,
    search_web_searxng,
)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--health", action="store_true", help="Vérifie SearXNG, Crawl4AI et Dockge.")
    parser.add_argument("--search", type=str, default=None, help="Recherche seule via SearXNG JSON.")
    parser.add_argument("--crawl", type=str, default=None, help="Crawl Markdown seul via Crawl4AI.")
    parser.add_argument("--query", type=str, default=None, help="Pipeline E2E : SearXNG + Crawl4AI.")
    parser.add_argument("--max-results", type=int, default=5, help="Nombre de résultats SearXNG.")
    parser.add_argument("--crawl-top", type=int, default=1, help="Nombre de résultats à crawler en E2E.")
    parser.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="Plafond caractères Markdown.")
    args = parser.parse_args(argv)

    if args.health:
        print(json.dumps(check_pipeline2_health(), indent=2, ensure_ascii=False))
        return 0
    if args.search:
        print(json.dumps(search_web_searxng(args.search, max_results=args.max_results), indent=2, ensure_ascii=False))
        return 0
    if args.crawl:
        print(json.dumps(crawl_url_markdown(args.crawl, max_chars=args.max_chars), indent=2, ensure_ascii=False))
        return 0
    if args.query:
        res = search_and_crawl(
            args.query,
            max_results=args.max_results,
            crawl_top=args.crawl_top,
            max_chars_per_page=args.max_chars,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
