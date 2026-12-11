"""Serveur MCP dédié DSH-Core : Pipeline 3 — Vision v2 hybride (src/vision_v2).

Expose ``analyze_document_vision_v2`` (mode ``hybrid`` par défaut :
PyMuPDF fastpath -> Qwen4-35B-A3B -> escalade auto MiMo-V2.6-Pro via LiteLLM :4000)
et ``vision_v2_capabilities`` (détection moteurs locaux sans bloquer les 8 Go VRAM).
Strictement hors-sol : ne modifie jamais ``A:\\apd-compta\\``.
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

from src.vision_v2.local_backend import detect_local_capabilities
from src.vision_v2.router import VisionV2Router
from src.vision_v2.schemas import VisionMode

mcp = MCPServer("dsh-vision-v2")


@mcp.tool()
def analyze_document_vision_v2(
    file_path: str,
    mode: str = "hybrid",
    max_pages: int = 2,
    dpi: int = 150,
    confidence_threshold: float = 0.80,
) -> str:
    """Analyse un PDF ou une image via le pipeline Vision v2 hybride (PyMuPDF -> Qwen4-35B-A3B -> MiMo-V2.6-Pro)."""
    try:
        resolved_mode = VisionMode(mode)
        router = VisionV2Router(confidence_threshold=confidence_threshold)
        result = router.process(
            file_path,
            mode=resolved_mode,
            max_pages=max(1, int(max_pages)),
            dpi=max(72, int(dpi)),
        )
        return json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False)
    except Exception as exc:
        return json.dumps(
            {
                "status": "error",
                "file_path": file_path,
                "mode": mode,
                "error": str(exc),
            },
            indent=2,
            ensure_ascii=False,
        )


@mcp.tool()
def vision_v2_capabilities() -> str:
    """Liste les moteurs locaux Vision v2 disponibles (PyMuPDF, Docling, PaddleOCR-VL, Ollama/NuExtract3)."""
    try:
        caps = detect_local_capabilities(check_ollama=True)
        return json.dumps(caps.model_dump(mode="json"), indent=2, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        print(vision_v2_capabilities())
    else:
        mcp.run(transport="stdio")
