"""Chaîne souveraine locale Vision v2 : PyMuPDF + Docling + ancres PaddleOCR-VL-1.8 & NuExtract3.

Détecte automatiquement les moteurs installés pour ne JAMAIS saturer les 8 Go VRAM du ROG Flow
ni casser les imports de `.venv-v3` lorsque Docling / PaddleOCR-VL-1.8 ne sont pas installés.
"""

from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path
from typing import Any, Optional

import httpx

from src.vision_v2.schemas import (
    ExtractedDocument,
    LocalCapabilities,
    PreflightReport,
    TokenCostReport,
)
from src.vision_v2.validators import parse_deterministic_french_document

DEFAULT_OLLAMA_BASE = os.getenv("OLLAMA_API_BASE", "http://localhost:11434").rstrip("/")
DEFAULT_NUEXTRACT_MODEL = os.getenv("LOCAL_EXTRACTION_MODEL", "numind/nuextract3:q4_k_m")


def detect_local_capabilities(
    *,
    ollama_base: Optional[str] = None,
    check_ollama: bool = True,
) -> LocalCapabilities:
    """Inspect available local OCR / layout / extraction engines without allocating VRAM."""
    pymupdf_ok = importlib.util.find_spec("pymupdf") is not None or importlib.util.find_spec("fitz") is not None
    docling_ok = importlib.util.find_spec("docling") is not None
    paddle_ok = importlib.util.find_spec("paddleocr") is not None
    ollama_ok = False
    nuextract_ok = False
    notes: list[str] = []

    if not docling_ok:
        notes.append("docling non installé (optionnel : installer via src/vision_v2/requirements-local.txt dans un venv isolé)")
    if not paddle_ok:
        notes.append("PaddleOCR-VL-1.8 non installé (ancre prête pour venv isolé / Station EPYC)")

    if check_ollama:
        base = (ollama_base or os.getenv("OLLAMA_API_BASE", DEFAULT_OLLAMA_BASE)).rstrip("/")
        try:
            r = httpx.get(f"{base}/api/tags", timeout=0.5)
            if r.status_code == 200:
                ollama_ok = True
                models = [str(m.get("name", "")).lower() for m in r.json().get("models", [])]
                nuextract_ok = any("nuextract" in m for m in models)
                if not nuextract_ok:
                    notes.append(f"Ollama actif mais modèle '{DEFAULT_NUEXTRACT_MODEL}' absent")
        except Exception:
            notes.append("Ollama local inactif (:11434) — NuExtract3 ignoré sans blocage")

    return LocalCapabilities(
        pymupdf=pymupdf_ok,
        docling=docling_ok,
        paddleocr_vl=paddle_ok,
        ollama_reachable=ollama_ok,
        nuextract3_available=nuextract_ok,
        notes=notes,
    )


def _try_docling_markdown(file_path: Path) -> Optional[str]:
    """Optional Docling layout/table extraction when installed."""
    if importlib.util.find_spec("docling") is None:
        return None
    try:
        from docling.document_converter import DocumentConverter  # type: ignore[import-untyped]

        conv = DocumentConverter()
        res = conv.convert(str(file_path))
        return res.document.export_to_markdown()
    except Exception:
        return None


def _try_paddleocr_vl_text(file_path: Path) -> Optional[str]:
    """Clean extension hook for PaddleOCR-VL-1.8 (when installed in isolated venv / EPYC)."""
    if importlib.util.find_spec("paddleocr") is None:
        return None
    try:
        from paddleocr import PaddleOCR  # type: ignore[import-untyped]

        ocr = PaddleOCR(use_angle_cls=True, lang="fr")
        out = ocr.ocr(str(file_path))
        lines: list[str] = []
        for page in out or []:
            for entry in page or []:
                if isinstance(entry, (list, tuple)) and len(entry) >= 2 and isinstance(entry[1], (list, tuple)):
                    lines.append(str(entry[1][0]))
        return "\n".join(lines).strip() or None
    except Exception:
        return None


def _try_nuextract3_structure(
    raw_text: str,
    *,
    ollama_base: Optional[str] = None,
    model: str = DEFAULT_NUEXTRACT_MODEL,
) -> Optional[ExtractedDocument]:
    """Optional Stage-2 NuExtract3 structured extraction via Ollama when available."""
    if not raw_text.strip():
        return None
    base = (ollama_base or os.getenv("OLLAMA_API_BASE", DEFAULT_OLLAMA_BASE)).rstrip("/")
    template = {
        "document_kind": "invoice|catalog|technical_sheet|other",
        "supplier_name": "",
        "customer_name": "",
        "document_number": "",
        "document_date": "",
        "total_ht": None,
        "total_tva": None,
        "total_ttc": None,
        "summary": "",
        "key_specs": [],
    }
    prompt = (
        f"<|input|>\n### Template:\n{json.dumps(template, ensure_ascii=False)}\n"
        f"### Text:\n{raw_text[:6000]}\n<|output|>\n"
    )
    try:
        resp = httpx.post(
            f"{base}/api/generate",
            json={"model": model, "prompt": prompt, "stream": False, "format": "json"},
            timeout=30.0,
        )
        resp.raise_for_status()
        parsed = json.loads(resp.json().get("response", "{}"))
        if isinstance(parsed, dict) and parsed:
            parsed.setdefault("confidence", 0.78)
            return ExtractedDocument.model_validate(parsed)
    except Exception:
        return None
    return None


def extract_local(
    file_path: str | Path,
    preflight: PreflightReport,
    *,
    capabilities: Optional[LocalCapabilities] = None,
    ollama_base: Optional[str] = None,
) -> tuple[ExtractedDocument, TokenCostReport, LocalCapabilities, dict[str, Any]]:
    """Run sovereign local Vision v2 chain (PyMuPDF -> Docling -> PaddleOCR-VL hook -> NuExtract3)."""
    t0 = time.perf_counter()
    caps = capabilities or detect_local_capabilities(ollama_base=ollama_base, check_ollama=True)
    path = Path(file_path)
    engines_used: list[str] = []

    raw_text = preflight.extracted_text or ""
    if preflight.has_clean_text_layer and raw_text:
        engines_used.append("pymupdf_text")

    # 1. Try Docling for rich table/layout markdown if installed
    if caps.docling:
        docling_md = _try_docling_markdown(path)
        if docling_md:
            raw_text = docling_md
            engines_used.append("docling")

    # 2. Try PaddleOCR-VL-1.8 hook for scanned PDFs / raster images if installed
    if not raw_text.strip() and caps.paddleocr_vl:
        paddle_txt = _try_paddleocr_vl_text(path)
        if paddle_txt:
            raw_text = paddle_txt
            engines_used.append("paddleocr_vl_1_8")

    # 3. Structured extraction: NuExtract3 (if Ollama + model up) else deterministic parser
    extracted: Optional[ExtractedDocument] = None
    if raw_text.strip() and caps.nuextract3_available:
        extracted = _try_nuextract3_structure(raw_text, ollama_base=ollama_base)
        if extracted is not None:
            engines_used.append("nuextract3_ollama")

    if extracted is None:
        if raw_text.strip():
            extracted = parse_deterministic_french_document(raw_text)
            engines_used.append("deterministic_parser")
        else:
            extracted = ExtractedDocument(
                document_kind="other",
                summary="",
                confidence=0.0,
                visual_quality_notes=(
                    "Aucune couche texte native et moteurs OCR locaux lourds "
                    "(Docling / PaddleOCR-VL-1.8) non installés sur ROG Flow."
                ),
            )

    cost = TokenCostReport(
        model_alias="local",
        provider_model="+".join(engines_used) or "local_unavailable",
        prompt_tokens=0,
        completion_tokens=0,
        estimated_cost_usd=0.0,
    )
    meta = {
        "engines_used": engines_used,
        "local_elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
    return extracted, cost, caps, meta
