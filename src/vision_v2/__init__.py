"""DSH-Core Pipeline 3 — Vision v2 hybride (bac à sable isolé, 100 % hors-sol).

Ne modifie jamais ``A:\\apd-compta\\``.
"""

from src.vision_v2.router import VisionV2Router, process_document
from src.vision_v2.schemas import (
    ExtractedDocument,
    ExtractedLine,
    LocalCapabilities,
    PreflightReport,
    VisionMode,
    VisionResult,
)

__all__ = [
    "ExtractedDocument",
    "ExtractedLine",
    "LocalCapabilities",
    "PreflightReport",
    "VisionMode",
    "VisionResult",
    "VisionV2Router",
    "process_document",
]
