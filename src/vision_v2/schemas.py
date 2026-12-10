"""Contrats Pydantic du pipeline Vision v2 hybride (hors-sol)."""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


class VisionMode(str, Enum):
    CLOUD_FAST = "cloud_fast"
    CLOUD_QUALITY = "cloud_quality"
    LOCAL = "local"
    HYBRID = "hybrid"


class DocumentKind(str, Enum):
    INVOICE = "invoice"
    RECEIPT = "receipt"
    REMITTANCE = "remittance"
    CATALOG = "catalog"
    TECHNICAL_SHEET = "technical_sheet"
    OTHER = "other"


class ExtractedLine(BaseModel):
    model_config = ConfigDict(extra="allow")

    reference: str = ""
    description: str = ""
    quantity: Optional[float] = None
    unit_price_ht: Optional[float] = None
    total_ht: Optional[float] = None


class ExtractedDocument(BaseModel):
    """Schéma structuré unifié retourné par tous les backends Vision v2."""

    model_config = ConfigDict(extra="allow")

    document_kind: str = DocumentKind.OTHER.value
    supplier_name: Optional[str] = None
    customer_name: Optional[str] = None
    document_number: Optional[str] = None
    document_date: Optional[str] = None
    currency: str = "EUR"
    total_ht: Optional[float] = None
    total_tva: Optional[float] = None
    total_ttc: Optional[float] = None
    summary: str = ""
    key_specs: list[str] = Field(default_factory=list)
    lines: list[ExtractedLine] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    visual_quality_notes: str = ""


class PreflightReport(BaseModel):
    file_path: str
    file_type: str  # "pdf" | "image"
    page_count: int
    total_text_chars: int
    avg_chars_per_page: float
    has_clean_text_layer: bool
    extracted_text: str = ""
    elapsed_ms: float = 0.0


class LocalCapabilities(BaseModel):
    pymupdf: bool = False
    docling: bool = False
    paddleocr_vl: bool = False
    ollama_reachable: bool = False
    nuextract3_available: bool = False
    notes: list[str] = Field(default_factory=list)


class ValidationReport(BaseModel):
    arithmetic_checked: bool = False
    arithmetic_consistent: Optional[bool] = None
    arithmetic_delta: Optional[float] = None
    quality_score: float = Field(default=0.0, ge=0.0, le=1.0)
    needs_escalation: bool = False
    reasons: list[str] = Field(default_factory=list)


class TokenCostReport(BaseModel):
    model_alias: str = ""
    provider_model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0


class VisionResult(BaseModel):
    mode_requested: VisionMode
    route_used: str  # "pymupdf_deterministic" | "cloud_fast" | "cloud_quality" | "local"
    escalated_from: Optional[str] = None
    escalation_reasons: list[str] = Field(default_factory=list)
    preflight: PreflightReport
    document: ExtractedDocument
    validation: ValidationReport
    cost: TokenCostReport = Field(default_factory=TokenCostReport)
    elapsed_ms: float = 0.0
    local_capabilities: Optional[LocalCapabilities] = None
    raw_metadata: dict[str, Any] = Field(default_factory=dict)
