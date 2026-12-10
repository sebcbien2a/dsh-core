"""Offline unit tests for Pipeline 3 — Vision v2 hybride (src/vision_v2)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from config.litellm.build_litellm_config import build_config
from src.vision_v2.benchmark import create_synthetic_invoice_fixtures
from src.vision_v2.preflight import inspect_document, render_pages_to_base64_jpegs
from src.vision_v2.router import VisionV2Router
from src.vision_v2.schemas import (
    ExtractedDocument,
    LocalCapabilities,
    VisionMode,
)
from src.vision_v2.validators import (
    parse_deterministic_french_document,
    validate_extracted_document,
)


def _mock_litellm_response(model_name: str, doc_payload: dict, prompt_t: int = 800, comp_t: int = 200) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": model_name,
            "choices": [{"message": {"content": f"```json\n{json.dumps(doc_payload)}\n```"}}],
            "usage": {"prompt_tokens": prompt_t, "completion_tokens": comp_t},
        },
    )


def test_preflight_distinguishes_text_pdf_scan_pdf_and_image(tmp_path: Path):
    text_pdf, scan_pdf = create_synthetic_invoice_fixtures(tmp_path)
    img_path = tmp_path / "sample.jpg"
    Image.new("RGB", (600, 400), (245, 245, 245)).save(img_path)

    pf_text = inspect_document(text_pdf)
    assert pf_text.file_type == "pdf"
    assert pf_text.has_clean_text_layer is True
    assert pf_text.total_text_chars >= 200

    pf_scan = inspect_document(scan_pdf)
    assert pf_scan.file_type == "pdf"
    assert pf_scan.has_clean_text_layer is False
    assert pf_scan.total_text_chars == 0

    pf_img = inspect_document(img_path)
    assert pf_img.file_type == "image"
    assert pf_img.has_clean_text_layer is False

    uris = render_pages_to_base64_jpegs(scan_pdf, max_pages=1, dpi=100)
    assert len(uris) == 1
    assert uris[0].startswith("data:image/jpeg;base64,")


def test_deterministic_parser_and_arithmetic_validator(tmp_path: Path):
    text_pdf, _ = create_synthetic_invoice_fixtures(tmp_path)
    pf = inspect_document(text_pdf)

    doc = parse_deterministic_french_document(pf.extracted_text)
    assert doc.document_kind == "invoice"
    assert doc.document_number == "FAC-2026-0842"
    assert doc.total_ht == 1240.0
    assert doc.total_tva == 248.0
    assert doc.total_ttc == 1488.0
    assert len(doc.lines) == 3

    val = validate_extracted_document(doc, confidence_threshold=0.80)
    assert val.arithmetic_checked is True
    assert val.arithmetic_consistent is True
    assert val.needs_escalation is False

    # Broken HT + TVA != TTC must trigger escalation
    bad_doc = ExtractedDocument(
        document_kind="invoice",
        supplier_name="PAINTCAR",
        total_ht=1240.0,
        total_tva=248.0,
        total_ttc=1550.0,
        confidence=0.95,
    )
    bad_val = validate_extracted_document(bad_doc)
    assert bad_val.arithmetic_consistent is False
    assert bad_val.needs_escalation is True
    assert any("Incohérence totaux" in r for r in bad_val.reasons)


def test_hybrid_router_fastpath_skips_cloud_on_clean_text_pdf(tmp_path: Path):
    text_pdf, _ = create_synthetic_invoice_fixtures(tmp_path)
    calls: list[str] = []

    def _fail_if_called(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        raise AssertionError("Cloud ne doit pas être appelé pour un PDF texte propre valide")

    with httpx.Client(transport=httpx.MockTransport(_fail_if_called)) as client:
        router = VisionV2Router(litellm_base="http://litellm.test/v1", http_client=client)
        res = router.process(text_pdf, mode=VisionMode.HYBRID)

    assert calls == []
    assert res.route_used == "pymupdf_deterministic"
    assert res.cost.estimated_cost_usd == 0.0
    assert res.document.total_ttc == 1488.0
    assert res.validation.arithmetic_consistent is True


def test_hybrid_router_uses_cloud_fast_then_auto_escalates_to_mimo_on_math_mismatch(tmp_path: Path):
    _, scan_pdf = create_synthetic_invoice_fixtures(tmp_path)
    models_called: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        model = body["model"]
        models_called.append(model)
        if model == "role-vision-fast":
            # Low confidence + math mismatch -> must trigger auto-escalation to role-vision
            return _mock_litellm_response(
                "qwen/qwen4-35b-a3b",
                {
                    "document_kind": "invoice",
                    "supplier_name": "PAINTCAR",
                    "total_ht": 1240.0,
                    "total_tva": 248.0,
                    "total_ttc": 1599.0,
                    "summary": "Scan partiellement lisible",
                    "confidence": 0.62,
                    "visual_quality_notes": "légèrement flou",
                },
                prompt_t=1000,
                comp_t=250,
            )
        if model == "role-vision":
            return _mock_litellm_response(
                "xiaomi/mimo-v2.6-pro",
                {
                    "document_kind": "invoice",
                    "supplier_name": "PAINTCAR DISTRIBUTIONS SAS",
                    "document_number": "FAC-2026-0842",
                    "total_ht": 1240.0,
                    "total_tva": 248.0,
                    "total_ttc": 1488.0,
                    "summary": "Facture Paintcar 3 lignes de vernis et dégraissant.",
                    "confidence": 0.96,
                    "visual_quality_notes": "",
                },
                prompt_t=1200,
                comp_t=300,
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        router = VisionV2Router(litellm_base="http://litellm.test/v1", http_client=client)
        res = router.process(scan_pdf, mode=VisionMode.HYBRID)

    assert models_called == ["role-vision-fast", "role-vision"]
    assert res.route_used == "cloud_quality"
    assert res.escalated_from == "cloud_fast"
    assert len(res.escalation_reasons) >= 2
    assert res.document.total_ttc == 1488.0
    assert res.validation.arithmetic_consistent is True
    assert res.cost.prompt_tokens == 2200
    assert res.cost.estimated_cost_usd > 0


def test_hybrid_router_stays_on_cloud_fast_when_scan_is_clean(tmp_path: Path):
    _, scan_pdf = create_synthetic_invoice_fixtures(tmp_path)
    models_called: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        models_called.append(body["model"])
        return _mock_litellm_response(
            "qwen/qwen4-35b-a3b",
            {
                "document_kind": "invoice",
                "supplier_name": "PAINTCAR DISTRIBUTIONS SAS",
                "document_number": "FAC-2026-0842",
                "total_ht": 1240.0,
                "total_tva": 248.0,
                "total_ttc": 1488.0,
                "summary": "Facture Paintcar claire et complète.",
                "confidence": 0.94,
                "visual_quality_notes": "",
            },
        )

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        router = VisionV2Router(litellm_base="http://litellm.test/v1", http_client=client)
        res = router.process(scan_pdf, mode=VisionMode.HYBRID)

    assert models_called == ["role-vision-fast"]
    assert res.route_used == "cloud_fast"
    assert res.escalated_from is None
    assert res.validation.arithmetic_consistent is True


def test_local_mode_never_crashes_without_optional_heavy_engines(tmp_path: Path):
    text_pdf, scan_pdf = create_synthetic_invoice_fixtures(tmp_path)
    caps = LocalCapabilities(
        pymupdf=True,
        docling=False,
        paddleocr_vl=False,
        ollama_reachable=False,
        nuextract3_available=False,
    )
    router = VisionV2Router(local_capabilities=caps)

    res_text = router.process(text_pdf, mode=VisionMode.LOCAL)
    assert res_text.route_used == "local"
    assert res_text.document.total_ttc == 1488.0
    assert res_text.cost.estimated_cost_usd == 0.0

    res_scan = router.process(scan_pdf, mode=VisionMode.LOCAL)
    assert res_scan.route_used == "local"
    assert res_scan.document.confidence == 0.0
    assert res_scan.validation.needs_escalation is True


def test_litellm_gitops_declares_role_vision_fast_with_fallback():
    for profile in ("rog_flow", "epyc"):
        merged = build_config(profile)
        names = {m["model_name"] for m in merged["model_list"]}
        assert "role-vision-fast" in names
        assert "role-vision" in names
        fbs = merged["litellm_settings"]["fallbacks"]
        assert any("role-vision-fast" in fb and "role-vision" in fb["role-vision-fast"] for fb in fbs)
