"""Pré-vol déterministe PyMuPDF & rastérisation JPEG base64 pour Vision v2."""

from __future__ import annotations

import base64
import io
import time
from pathlib import Path

from PIL import Image

from src.vision_v2.schemas import PreflightReport

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})


def _clean_text_ratio(text: str) -> float:
    if not text:
        return 0.0
    non_space = [ch for ch in text if not ch.isspace()]
    if not non_space:
        return 0.0
    alnum = sum(1 for ch in non_space if ch.isalnum() or ch in ".,;:/-%€$()'")
    return alnum / float(len(non_space))


def inspect_document(
    file_path: str | Path,
    *,
    min_chars: int = 120,
    min_avg_chars_per_page: float = 80.0,
) -> PreflightReport:
    """Inspect a PDF or image with PyMuPDF to determine whether it has a clean native text layer."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Document introuvable : {path}")

    t0 = time.perf_counter()
    ext = path.suffix.lower()

    if ext in IMAGE_EXTENSIONS:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return PreflightReport(
            file_path=str(path),
            file_type="image",
            page_count=1,
            total_text_chars=0,
            avg_chars_per_page=0.0,
            has_clean_text_layer=False,
            extracted_text="",
            elapsed_ms=elapsed_ms,
        )

    if ext != ".pdf":
        raise ValueError(f"Format non supporté par Vision v2 : {ext} ({path.name})")

    try:
        import pymupdf as fitz  # type: ignore[import-untyped]
    except ImportError:
        import fitz

    pages_text: list[str] = []
    with fitz.open(path) as doc:
        page_count = len(doc)
        for page in doc:
            pages_text.append((page.get_text("text") or "").strip())

    combined = "\n\n".join(t for t in pages_text if t)
    total_chars = len(combined)
    avg_chars = round(total_chars / float(max(page_count, 1)), 1)
    ratio = _clean_text_ratio(combined)
    has_clean = (
        page_count > 0
        and total_chars >= min_chars
        and avg_chars >= min_avg_chars_per_page
        and ratio >= 0.65
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return PreflightReport(
        file_path=str(path),
        file_type="pdf",
        page_count=page_count,
        total_text_chars=total_chars,
        avg_chars_per_page=avg_chars,
        has_clean_text_layer=has_clean,
        extracted_text=combined,
        elapsed_ms=elapsed_ms,
    )


def _encode_pil_to_data_uri(
    im: Image.Image,
    *,
    max_edge: int = 1600,
    jpeg_quality: int = 82,
) -> str:
    rgb = im.convert("RGB")
    w, h = rgb.size
    longest = max(w, h)
    if max_edge > 0 and longest > max_edge:
        scale = max_edge / float(longest)
        rgb = rgb.resize(
            (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
            Image.Resampling.LANCZOS,
        )
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def render_pages_to_base64_jpegs(
    file_path: str | Path,
    *,
    max_pages: int = 3,
    dpi: int = 150,
    max_edge: int = 1600,
    jpeg_quality: int = 82,
) -> list[str]:
    """Render PDF pages or load raster image as base64 JPEG data URIs for multimodal VLMs."""
    path = Path(file_path)
    ext = path.suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        with Image.open(path) as im:
            return [_encode_pil_to_data_uri(im, max_edge=max_edge, jpeg_quality=jpeg_quality)]

    try:
        import pymupdf as fitz  # type: ignore[import-untyped]
    except ImportError:
        import fitz

    data_uris: list[str] = []
    with fitz.open(path) as doc:
        limit = min(len(doc), max(1, int(max_pages)))
        for idx in range(limit):
            pix = doc[idx].get_pixmap(dpi=dpi, alpha=False)
            im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            data_uris.append(_encode_pil_to_data_uri(im, max_edge=max_edge, jpeg_quality=jpeg_quality))
    return data_uris
