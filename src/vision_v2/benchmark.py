"""Benchmark comparatif Vision v2 hors-sol (cloud_fast vs cloud_quality vs local vs hybrid).

Génère des factures de test synthétiques (PDF texte propre + PDF scanné image-only) dans un dossier
temporaire et peut inclure une image catalogue réelle en lecture seule (zéro modification de prod).

Usage::

    python -m src.vision_v2.benchmark
    python -m src.vision_v2.benchmark --extra-image "A:\\obsidian\\...\\page_034.jpg"
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.vision_v2.router import VisionV2Router
from src.vision_v2.schemas import VisionMode


def create_synthetic_invoice_fixtures(work_dir: Path) -> tuple[Path, Path]:
    """Create (native_text_pdf, scanned_image_only_pdf) synthetic French B2B invoice fixtures."""
    try:
        import pymupdf as fitz  # type: ignore[import-untyped]
    except ImportError:
        import fitz

    work_dir.mkdir(parents=True, exist_ok=True)
    text_pdf = work_dir / "facture_test_texte.pdf"
    scan_pdf = work_dir / "facture_test_scan.pdf"

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    lines = [
        ("PAINTCAR DISTRIBUTIONS SAS", 18, 50),
        ("Fournisseur : PAINTCAR DISTRIBUTIONS SAS — SIREN 810908392", 10, 74),
        ("FACTURE N° FAC-2026-0842", 15, 110),
        ("Date : 10/12/2026", 11, 132),
        ("Client : CARROSSERIE CLINIC AUTO (CHOLLET)", 11, 152),
        ("--------------------------------------------------------------------------", 10, 178),
        ("REF | DESIGNATION | QTE | PU HT | TOTAL HT", 10, 198),
        ("3303170 | Vernis EFFICLEAR 5 L + Durcisseur 2,5 L | 4 | 153,00 EUR | 612,00 EUR", 10, 222),
        ("3303146 | Vernis CLEAR SUBLIME Kit 7 L | 2 | 170,00 EUR | 340,00 EUR", 10, 244),
        ("3303124 | Dégraissant Lento Antisiliconas Kit 10 L | 6 | 48,00 EUR | 288,00 EUR", 10, 266),
        ("--------------------------------------------------------------------------", 10, 294),
        ("Total HT : 1 240,00 EUR", 12, 326),
        ("TVA (20%) : 248,00 EUR", 12, 348),
        ("Total TTC : 1 488,00 EUR", 13, 372),
        ("Conditions : Règlement par LCR à 30 jours fin de mois.", 10, 412),
    ]
    for txt, size, y in lines:
        page.insert_text((48, y), txt, fontsize=size, fontname="helv")
    doc.save(str(text_pdf))

    # Rasterize page into a pure image-only PDF (0 selectable text characters)
    pix = page.get_pixmap(dpi=160, alpha=False)
    doc.close()

    scan_doc = fitz.open()
    spage = scan_doc.new_page(width=595, height=842)
    spage.insert_image(fitz.Rect(0, 0, 595, 842), stream=pix.tobytes("jpeg", jpg_quality=75))
    scan_doc.save(str(scan_pdf))
    scan_doc.close()
    return text_pdf, scan_pdf


def run_benchmark(extra_image: Optional[Path] = None) -> list[dict[str, Any]]:
    router = VisionV2Router()
    rows: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="vision_v2_bench_") as tmp_dir:
        text_pdf, scan_pdf = create_synthetic_invoice_fixtures(Path(tmp_dir))
        docs: list[tuple[str, Path]] = [
            ("1. PDF texte propre (facture)", text_pdf),
            ("2. PDF scanné image-only (facture)", scan_pdf),
        ]
        if extra_image and Path(extra_image).exists():
            docs.append((f"3. Image réelle ({Path(extra_image).name})", Path(extra_image)))

        modes = (
            VisionMode.LOCAL,
            VisionMode.CLOUD_FAST,
            VisionMode.CLOUD_QUALITY,
            VisionMode.HYBRID,
        )
        for label, doc_path in docs:
            for mode in modes:
                try:
                    res = router.process(doc_path, mode=mode, max_pages=1, dpi=150)
                    rows.append(
                        {
                            "document": label,
                            "mode": mode.value,
                            "route_used": res.route_used,
                            "escalated": res.escalated_from is not None,
                            "elapsed_ms": res.elapsed_ms,
                            "quality_score": res.validation.quality_score,
                            "confidence": res.document.confidence,
                            "arithmetic_ok": res.validation.arithmetic_consistent,
                            "total_ht": res.document.total_ht,
                            "total_ttc": res.document.total_ttc,
                            "lines_count": len(res.document.lines),
                            "key_specs_count": len(res.document.key_specs),
                            "prompt_tokens": res.cost.prompt_tokens,
                            "completion_tokens": res.cost.completion_tokens,
                            "cost_usd": res.cost.estimated_cost_usd,
                            "summary": res.document.summary[:120],
                        }
                    )
                except Exception as exc:
                    rows.append(
                        {
                            "document": label,
                            "mode": mode.value,
                            "route_used": "error",
                            "error": str(exc),
                        }
                    )
    return rows


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--extra-image",
        type=Path,
        default=None,
        help="Image/catalogue réel en lecture seule à inclure dans le benchmark.",
    )
    args = parser.parse_args(argv)
    rows = run_benchmark(extra_image=args.extra_image)
    print(json.dumps(rows, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
