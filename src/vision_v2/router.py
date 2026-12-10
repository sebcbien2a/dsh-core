"""Routeur Vision v2 hybride configurable (--mode cloud_fast | cloud_quality | local | hybrid)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional

import httpx

from src.vision_v2.cloud_backend import (
    CLOUD_FAST_ALIAS,
    CLOUD_QUALITY_ALIAS,
    extract_cloud_vision,
)
from src.vision_v2.local_backend import extract_local
from src.vision_v2.preflight import inspect_document
from src.vision_v2.schemas import (
    LocalCapabilities,
    TokenCostReport,
    VisionMode,
    VisionResult,
)
from src.vision_v2.validators import (
    parse_deterministic_french_document,
    validate_extracted_document,
)


class VisionV2Router:
    """Routeur Vision v2 hors-sol avec pré-vol PyMuPDF, Cloud Fast/Quality et escalade auto."""

    def __init__(
        self,
        *,
        confidence_threshold: float = 0.80,
        fast_alias: str = CLOUD_FAST_ALIAS,
        quality_alias: str = CLOUD_QUALITY_ALIAS,
        litellm_base: Optional[str] = None,
        api_key: Optional[str] = None,
        ollama_base: Optional[str] = None,
        http_client: Optional[httpx.Client] = None,
        local_capabilities: Optional[LocalCapabilities] = None,
    ) -> None:
        self.confidence_threshold = float(confidence_threshold)
        self.fast_alias = fast_alias
        self.quality_alias = quality_alias
        self.litellm_base = litellm_base
        self.api_key = api_key
        self.ollama_base = ollama_base
        self.http_client = http_client
        self.local_capabilities = local_capabilities

    def process(
        self,
        file_path: str | Path,
        *,
        mode: VisionMode | str = VisionMode.HYBRID,
        max_pages: int = 2,
        dpi: int = 150,
    ) -> VisionResult:
        t0 = time.perf_counter()
        resolved_mode = VisionMode(mode) if isinstance(mode, str) else mode
        preflight = inspect_document(file_path)

        if resolved_mode == VisionMode.LOCAL:
            doc, cost, caps, meta = extract_local(
                file_path,
                preflight,
                capabilities=self.local_capabilities,
                ollama_base=self.ollama_base,
            )
            val = validate_extracted_document(doc, confidence_threshold=self.confidence_threshold)
            return VisionResult(
                mode_requested=resolved_mode,
                route_used="local",
                preflight=preflight,
                document=doc,
                validation=val,
                cost=cost,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                local_capabilities=caps,
                raw_metadata=meta,
            )

        if resolved_mode == VisionMode.CLOUD_FAST:
            doc, cost, meta = extract_cloud_vision(
                file_path,
                preflight,
                model_alias=self.fast_alias,
                litellm_base=self.litellm_base,
                api_key=self.api_key,
                max_pages=max_pages,
                dpi=dpi,
                http_client=self.http_client,
            )
            val = validate_extracted_document(doc, confidence_threshold=self.confidence_threshold)
            return VisionResult(
                mode_requested=resolved_mode,
                route_used="cloud_fast",
                preflight=preflight,
                document=doc,
                validation=val,
                cost=cost,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                raw_metadata=meta,
            )

        if resolved_mode == VisionMode.CLOUD_QUALITY:
            doc, cost, meta = extract_cloud_vision(
                file_path,
                preflight,
                model_alias=self.quality_alias,
                litellm_base=self.litellm_base,
                api_key=self.api_key,
                max_pages=max_pages,
                dpi=dpi,
                http_client=self.http_client,
            )
            val = validate_extracted_document(doc, confidence_threshold=self.confidence_threshold)
            return VisionResult(
                mode_requested=resolved_mode,
                route_used="cloud_quality",
                preflight=preflight,
                document=doc,
                validation=val,
                cost=cost,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                raw_metadata=meta,
            )

        # --- HYBRID MODE (défaut recommandé sur ROG Flow) ---
        # Stage 1: PyMuPDF deterministic fastpath when clean native text layer passes all checks
        if preflight.has_clean_text_layer:
            det_doc = parse_deterministic_french_document(preflight.extracted_text)
            det_val = validate_extracted_document(
                det_doc, confidence_threshold=self.confidence_threshold
            )
            if not det_val.needs_escalation:
                return VisionResult(
                    mode_requested=resolved_mode,
                    route_used="pymupdf_deterministic",
                    preflight=preflight,
                    document=det_doc,
                    validation=det_val,
                    cost=TokenCostReport(
                        model_alias="pymupdf_deterministic",
                        provider_model="pymupdf",
                        prompt_tokens=0,
                        completion_tokens=0,
                        estimated_cost_usd=0.0,
                    ),
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                    raw_metadata={"stage": "fastpath_native_text"},
                )

        # Stage 2: Fast utility vision via LiteLLM (Qwen4-35B-A3B ~0.06 $/M)
        fast_doc, fast_cost, fast_meta = extract_cloud_vision(
            file_path,
            preflight,
            model_alias=self.fast_alias,
            litellm_base=self.litellm_base,
            api_key=self.api_key,
            max_pages=max_pages,
            dpi=dpi,
            http_client=self.http_client,
        )
        fast_val = validate_extracted_document(
            fast_doc, confidence_threshold=self.confidence_threshold
        )
        if not fast_val.needs_escalation:
            return VisionResult(
                mode_requested=resolved_mode,
                route_used="cloud_fast",
                preflight=preflight,
                document=fast_doc,
                validation=fast_val,
                cost=fast_cost,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                raw_metadata=fast_meta,
            )

        # Stage 3: Auto-escalation to MiMo-V2.6-Pro (role-vision) when confidence/math fails
        qual_doc, qual_cost, qual_meta = extract_cloud_vision(
            file_path,
            preflight,
            model_alias=self.quality_alias,
            litellm_base=self.litellm_base,
            api_key=self.api_key,
            max_pages=max_pages,
            dpi=dpi,
            http_client=self.http_client,
        )
        qual_val = validate_extracted_document(
            qual_doc, confidence_threshold=self.confidence_threshold
        )
        total_cost = TokenCostReport(
            model_alias=f"{self.fast_alias}->{self.quality_alias}",
            provider_model=qual_cost.provider_model,
            prompt_tokens=fast_cost.prompt_tokens + qual_cost.prompt_tokens,
            completion_tokens=fast_cost.completion_tokens + qual_cost.completion_tokens,
            estimated_cost_usd=round(
                fast_cost.estimated_cost_usd + qual_cost.estimated_cost_usd, 6
            ),
        )
        return VisionResult(
            mode_requested=resolved_mode,
            route_used="cloud_quality",
            escalated_from="cloud_fast",
            escalation_reasons=list(fast_val.reasons),
            preflight=preflight,
            document=qual_doc,
            validation=qual_val,
            cost=total_cost,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            raw_metadata={"fast_meta": fast_meta, "quality_meta": qual_meta},
        )


def process_document(
    file_path: str | Path,
    *,
    mode: VisionMode | str = VisionMode.HYBRID,
    confidence_threshold: float = 0.80,
) -> VisionResult:
    """Convenience single-call entrypoint for Vision v2."""
    return VisionV2Router(confidence_threshold=confidence_threshold).process(
        file_path, mode=mode
    )
