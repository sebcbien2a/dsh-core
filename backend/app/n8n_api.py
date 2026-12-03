"""API FastAPI Webhook socle DSH-Core (Pont n8n).

Le graphe comptable ``invoice_graph`` a été extrait vers le dépôt autonome
``A:\\apd-compta\\``. Ce module expose l'application FastAPI socle (``app``)
sans dépendance résiduelle vers ``app.graphs.invoice_graph``.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel
import uvicorn

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("DSH-Core.API")

app = FastAPI(title="DSH-Core API Webhook pour n8n")
router = APIRouter(prefix="/api/v1")

# Pipeline injectable optionnel (le graphe comptable vit désormais dans A:\apd-compta\)
invoice_pipeline: Any | None = None


def set_invoice_pipeline(pipeline: Any | None) -> None:
    """Injecte un pipeline externe (ex. tests ou connecteur apd-compta)."""
    global invoice_pipeline
    invoice_pipeline = pipeline


class InvoicePayload(BaseModel):
    filename: str
    file_path: str
    source: str = "n8n"


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "dsh-core-n8n-api"}


@router.post("/process-invoice")
async def process_invoice_webhook(payload: InvoicePayload) -> dict[str, Any]:
    """Délègue au pipeline injecté, ou retourne 501 si non configuré."""
    logger.info("Webhook reçu de n8n pour le fichier : %s", payload.filename)
    if invoice_pipeline is None:
        raise HTTPException(
            status_code=501,
            detail="Le pipeline comptable (invoice_graph) a été extrait vers A:\\apd-compta\\.",
        )

    try:
        initial_state = {
            "filename": payload.filename,
            "file_path": payload.file_path,
            "file_type": "unknown",
            "raw_text": "",
            "extracted_data": {},
            "validation_passed": False,
            "confidence_score": 0.0,
            "is_complex": False,
            "skill_file_path": "",
            "qdrant_payload": None,
            "error_message": "",
            "messages": [("user", f"Démarre le traitement pour {payload.filename}")],
        }
        config = {"configurable": {"thread_id": f"thread_{payload.filename}"}}
        final_state = invoice_pipeline.invoke(initial_state, config)
        return {
            "status": "success",
            "file_type": final_state.get("file_type"),
            "is_complex": final_state.get("is_complex"),
            "skill_created": final_state.get("skill_file_path", "") != "",
            "data": final_state.get("extracted_data"),
        }
    except Exception as exc:
        logger.error("Erreur critique dans le pipeline : %s", exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


app.include_router(router)

if __name__ == "__main__":
    logger.info("Lancement du serveur Uvicorn sur le port 8000...")
    uvicorn.run(app, host="0.0.0.0", port=8000)
