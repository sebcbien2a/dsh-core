"""Interface CLI pour le bac à sable Vision v2 hybride.

Usage::

    python -m src.vision_v2.cli chemin/document.pdf --mode hybrid
    python -m src.vision_v2.cli chemin/scan.jpg --mode cloud_fast
    python -m src.vision_v2.cli --capabilities
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.vision_v2.local_backend import detect_local_capabilities
from src.vision_v2.router import VisionV2Router
from src.vision_v2.schemas import VisionMode


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path, help="Chemin du PDF ou image à analyser.")
    parser.add_argument(
        "--mode",
        choices=[m.value for m in VisionMode],
        default=VisionMode.HYBRID.value,
        help="Mode de routage Vision v2 (défaut: hybrid).",
    )
    parser.add_argument("--max-pages", type=int, default=2, help="Max pages envoyées en vision.")
    parser.add_argument("--dpi", type=int, default=150, help="Résolution DPI pour rastérisation PDF.")
    parser.add_argument(
        "--confidence-threshold",
        type=float,
        default=0.80,
        help="Seuil de confiance minimal avant escalade vers role-vision.",
    )
    parser.add_argument(
        "--capabilities",
        action="store_true",
        help="Affiche les moteurs locaux détectés (PyMuPDF, Docling, PaddleOCR-VL, Ollama/NuExtract3).",
    )
    args = parser.parse_args(argv)

    if args.capabilities:
        print(detect_local_capabilities().model_dump_json(indent=2))
        return 0
    if not args.file:
        parser.print_help()
        return 1

    router = VisionV2Router(confidence_threshold=args.confidence_threshold)
    result = router.process(
        args.file,
        mode=VisionMode(args.mode),
        max_pages=args.max_pages,
        dpi=args.dpi,
    )
    print(json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
