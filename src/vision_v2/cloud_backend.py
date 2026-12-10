"""Backend Cloud Vision v2 via LiteLLM (:4000) : Qwen4-35B-A3B (cloud_fast) & MiMo-V2.6-Pro (cloud_quality)."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

import httpx
from dotenv import load_dotenv

from src.vision_v2.preflight import render_pages_to_base64_jpegs
from src.vision_v2.schemas import ExtractedDocument, PreflightReport, TokenCostReport

load_dotenv()

DEFAULT_LITELLM_BASE = os.getenv("LITELLM_API_BASE", "http://localhost:4000/v1").rstrip("/")
CLOUD_FAST_ALIAS = os.getenv("VISION_V2_FAST_ALIAS", "role-vision-fast")
CLOUD_QUALITY_ALIAS = os.getenv("VISION_V2_QUALITY_ALIAS", "role-vision")

# Tarifs OpenRouter réels ($ USD par million de tokens, relevés 2026-12-10)
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "role-vision-fast": (0.024, 0.144),  # qwen/qwen4-35b-a3b (~0,06 $/M blended)
    "role-fast-cloud": (0.024, 0.144),
    "role-vision": (0.435, 0.870),       # xiaomi/mimo-v2.6-pro (~0,43 $/M input)
}

SYSTEM_EXTRACTION_PROMPT = """Tu es le moteur d'extraction documentaire Vision v2 de DSH-Core.
Analyse l'image (et le texte PyMuPDF éventuel) et retourne UNIQUEMENT un objet JSON valide (sans texte hors JSON) respectant exactement ce schéma :
{
  "document_kind": "invoice | receipt | remittance | catalog | technical_sheet | other",
  "supplier_name": "string ou null",
  "customer_name": "string ou null",
  "document_number": "string ou null",
  "document_date": "YYYY-MM-DD ou DD/MM/YYYY ou null",
  "currency": "EUR",
  "total_ht": number ou null,
  "total_tva": number ou null,
  "total_ttc": number ou null,
  "summary": "résumé factuel concis en français (2 phrases max)",
  "key_specs": ["spécification clé 1", "spécification clé 2"],
  "lines": [
    {
      "reference": "string",
      "description": "string",
      "quantity": number ou null,
      "unit_price_ht": number ou null,
      "total_ht": number ou null
    }
  ],
  "confidence": 0.0 à 1.0,
  "visual_quality_notes": "signaler ici si flou, illisible ou tronqué, sinon chaîne vide"
}
Règles strictes :
- N'invente AUCUN montant ni référence : mets null si absent.
- Pour une facture, vérifie soigneusement que total_ht + total_tva == total_ttc.
- Pour une page catalogue / fiche technique, remplis supplier_name, summary, key_specs (produits, ratios, temps de séchage, contenances) et lines si des références apparaissent."""


def estimate_cost_usd(alias: str, prompt_tokens: int, completion_tokens: int) -> float:
    p_rate, c_rate = MODEL_PRICING_PER_1M.get(alias, (0.10, 0.30))
    cost = (prompt_tokens * p_rate + completion_tokens * c_rate) / 1_000_000.0
    return round(cost, 6)


def _strip_json_fences(raw_content: str) -> str:
    txt = str(raw_content or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", txt, flags=re.S)
    if m:
        return m.group(1).strip()
    first_brace = txt.find("{")
    last_brace = txt.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        return txt[first_brace : last_brace + 1]
    return txt


def extract_cloud_vision(
    file_path: str | Path,
    preflight: PreflightReport,
    *,
    model_alias: str = CLOUD_FAST_ALIAS,
    litellm_base: Optional[str] = None,
    api_key: Optional[str] = None,
    max_pages: int = 2,
    dpi: int = 150,
    timeout: float = 60.0,
    http_client: Optional[httpx.Client] = None,
) -> tuple[ExtractedDocument, TokenCostReport, dict[str, Any]]:
    """Call LiteLLM multimodal vision alias (Qwen4-35B-A3B or MiMo-V2.6-Pro) and parse JSON."""
    t0 = time.perf_counter()
    base = (litellm_base or os.getenv("LITELLM_API_BASE", DEFAULT_LITELLM_BASE)).rstrip("/")
    key = api_key or os.getenv("LITELLM_MASTER_KEY") or os.getenv("OPENROUTER_API_KEY") or "sk-dsh-litellm-local"

    user_parts: list[dict[str, Any]] = []
    if preflight.has_clean_text_layer and preflight.extracted_text:
        user_parts.append(
            {
                "type": "text",
                "text": (
                    f"Pré-extraction texte PyMuPDF ({preflight.page_count} page(s)) :\n"
                    f"{preflight.extracted_text[:8000]}\n\n"
                    "Extrais le JSON structuré exact."
                ),
            }
        )
    else:
        user_parts.append(
            {
                "type": "text",
                "text": (
                    f"Document visuel/scanné ({preflight.file_type}, {preflight.page_count} page(s)). "
                    "Lis attentivement l'image et extrais le JSON structuré exact."
                ),
            }
        )
        image_uris = render_pages_to_base64_jpegs(file_path, max_pages=max_pages, dpi=dpi)
        for uri in image_uris:
            user_parts.append({"type": "image_url", "image_url": {"url": uri}})

    payload: dict[str, Any] = {
        "model": model_alias,
        "temperature": 0.0,
        "max_tokens": 1800,
        "messages": [
            {"role": "system", "content": SYSTEM_EXTRACTION_PROMPT},
            {"role": "user", "content": user_parts},
        ],
    }

    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    if http_client is not None:
        resp = http_client.post(f"{base}/chat/completions", json=payload, headers=headers, timeout=timeout)
    else:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(f"{base}/chat/completions", json=payload, headers=headers)
    resp.raise_for_status()
    data = resp.json()

    content = ""
    choices = data.get("choices") or []
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        content = str(msg.get("content") or "")

    json_str = _strip_json_fences(content)
    parsed_dict = json.loads(json_str)
    doc = ExtractedDocument.model_validate(parsed_dict)

    usage = data.get("usage") or {}
    prompt_toks = int(usage.get("prompt_tokens") or 0)
    comp_toks = int(usage.get("completion_tokens") or 0)
    provider_model = str(data.get("model") or model_alias)
    cost = TokenCostReport(
        model_alias=model_alias,
        provider_model=provider_model,
        prompt_tokens=prompt_toks,
        completion_tokens=comp_toks,
        estimated_cost_usd=estimate_cost_usd(model_alias, prompt_toks, comp_toks),
    )
    meta = {
        "cloud_elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "images_sent": sum(1 for p in user_parts if p.get("type") == "image_url"),
    }
    return doc, cost, meta
