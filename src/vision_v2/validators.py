"""Parseur déterministe léger & validateur arithmétique / confiance pour Vision v2."""

from __future__ import annotations

import re
from typing import Optional

from src.vision_v2.schemas import (
    DocumentKind,
    ExtractedDocument,
    ExtractedLine,
    ValidationReport,
)


def _parse_fr_amount(raw: str) -> Optional[float]:
    cleaned = (
        str(raw or "")
        .replace("\u00a0", "")
        .replace(" ", "")
        .replace("€", "")
        .replace("EUR", "")
        .strip()
    )
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    try:
        return round(float(cleaned), 2)
    except ValueError:
        return None


def parse_deterministic_french_document(text: str) -> ExtractedDocument:
    """Fast zero-cost regex extractor for clean native-text French invoices / sheets."""
    raw = str(text or "")
    low = raw.lower()

    if any(k in low for k in ("facture", "invoice", "net à payer", "total ttc")):
        kind = DocumentKind.INVOICE.value
    elif any(k in low for k in ("bordereau", "remise lcr", "lettre de change")):
        kind = DocumentKind.REMITTANCE.value
    elif any(k in low for k in ("fiche technique", "viscosité", "séchage", "dilution")):
        kind = DocumentKind.TECHNICAL_SHEET.value
    elif any(k in low for k in ("catalogue", "vernis", "apprêt", "primaire")):
        kind = DocumentKind.CATALOG.value
    else:
        kind = DocumentKind.OTHER.value

    m_num = re.search(
        r"(?:facture|invoice|n°|no\.?|ref\.?)\s*[:#]?\s*([A-Z]{1,6}[-/]?\d{4}[-/]?\d{2,6}|\d{5,10})",
        raw,
        re.I,
    )
    doc_num = m_num.group(1).strip() if m_num else None

    m_date = re.search(r"\b(\d{2}[/-]\d{2}[/-]\d{4}|\d{4}-\d{2}-\d{2})\b", raw)
    doc_date = m_date.group(1) if m_date else None

    m_sup = re.search(r"(?:fournisseur|émetteur|emetteur|vendeur)\s*[:\-]\s*(.+)", raw, re.I)
    supplier = m_sup.group(1).strip()[:120] if m_sup else None
    if not supplier:
        first_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if first_lines and not first_lines[0].lower().startswith("facture"):
            supplier = first_lines[0][:120]

    m_cust = re.search(r"(?:client|destinataire|facturé\s+à|facture\s+a)\s*[:\-]\s*(.+)", raw, re.I)
    customer = m_cust.group(1).strip()[:120] if m_cust else None

    def _find_amount(pattern: str) -> Optional[float]:
        matches = list(re.finditer(pattern, raw, re.I | re.M))
        if not matches:
            return None
        return _parse_fr_amount(matches[-1].group(1))

    total_ht = _find_amount(r"(?:^|\b)total[ \t]+(?:net[ \t]+)?ht[ \t]*[:\-][ \t]*([\d \t.,]+)(?:[ \t]*(?:€|EUR))?")
    total_tva = _find_amount(
        r"(?:^|\b)(?:total[ \t]+)?tva(?:[ \t]*\([ \t]*\d+(?:[.,]\d+)?[ \t]*%[ \t]*\)|[ \t]+\d+(?:[.,]\d+)?[ \t]*%)?[ \t]*[:\-][ \t]*([\d \t.,]+)(?:[ \t]*(?:€|EUR))?"
    )
    total_ttc = _find_amount(
        r"(?:^|\b)(?:total[ \t]+ttc|net[ \t]+[àa][ \t]+payer(?:[ \t]+ttc)?)[ \t]*[:\-][ \t]*([\d \t.,]+)(?:[ \t]*(?:€|EUR))?"
    )

    # Extract simple tabular lines "REF | DESC | QTY | PU | TOTAL"
    lines: list[ExtractedLine] = []
    for m_line in re.finditer(
        r"^[ \t]*([A-Z0-9][A-Z0-9._-]{2,18})[ \t]*\|[ \t]*(.+?)[ \t]*\|[ \t]*(\d+(?:[.,]\d+)?)[ \t]*\|[ \t]*([\d \t.,]+)(?:[ \t]*(?:€|EUR))?[ \t]*\|[ \t]*([\d \t.,]+)(?:[ \t]*(?:€|EUR))?[ \t]*$",
        raw,
        re.M | re.I,
    ):
        lines.append(
            ExtractedLine(
                reference=m_line.group(1).strip(),
                description=m_line.group(2).strip(),
                quantity=_parse_fr_amount(m_line.group(3)),
                unit_price_ht=_parse_fr_amount(m_line.group(4)),
                total_ht=_parse_fr_amount(m_line.group(5)),
            )
        )

    # Compute honest confidence score
    signals = 0
    if doc_num:
        signals += 1
    if doc_date:
        signals += 1
    if supplier:
        signals += 1
    if total_ht is not None:
        signals += 1
    if total_tva is not None:
        signals += 1
    if total_ttc is not None:
        signals += 1

    if kind == DocumentKind.INVOICE.value:
        confidence = round(min(0.95, 0.25 + signals * 0.12), 2)
    else:
        confidence = 0.72 if len(raw) >= 150 else 0.35

    summary_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()][:4]
    return ExtractedDocument(
        document_kind=kind,
        supplier_name=supplier,
        customer_name=customer,
        document_number=doc_num,
        document_date=doc_date,
        currency="EUR",
        total_ht=total_ht,
        total_tva=total_tva,
        total_ttc=total_ttc,
        summary=" | ".join(summary_lines)[:260],
        lines=lines,
        confidence=confidence,
    )


def validate_extracted_document(
    doc: ExtractedDocument,
    *,
    confidence_threshold: float = 0.80,
    arithmetic_tolerance: float = 0.03,
) -> ValidationReport:
    """Validate extracted JSON quality, HT/TVA/TTC arithmetic coherence, and escalation need."""
    reasons: list[str] = []
    arithmetic_checked = False
    arithmetic_consistent: Optional[bool] = None
    arithmetic_delta: Optional[float] = None

    # 1. Arithmetic consistency check (HT + TVA == TTC)
    if doc.total_ht is not None and doc.total_tva is not None and doc.total_ttc is not None:
        arithmetic_checked = True
        expected_ttc = round(float(doc.total_ht) + float(doc.total_tva), 2)
        delta = round(abs(expected_ttc - float(doc.total_ttc)), 2)
        arithmetic_delta = delta
        arithmetic_consistent = delta <= arithmetic_tolerance
        if not arithmetic_consistent:
            reasons.append(
                f"Incohérence totaux HT ({doc.total_ht}) + TVA ({doc.total_tva}) = {expected_ttc} != TTC ({doc.total_ttc}), écart {delta} EUR"
            )

    # 2. Check line totals vs total_ht if multiple lines extracted
    if doc.lines and doc.total_ht is not None:
        line_totals = [float(ln.total_ht) for ln in doc.lines if ln.total_ht is not None]
        if len(line_totals) == len(doc.lines) and line_totals:
            sum_lines = round(sum(line_totals), 2)
            if abs(sum_lines - float(doc.total_ht)) > max(arithmetic_tolerance, 0.05 * abs(float(doc.total_ht))):
                reasons.append(
                    f"Écart somme des lignes ({sum_lines}) vs total_ht ({doc.total_ht})"
                )

    # 3. Confidence check
    if doc.confidence < confidence_threshold:
        reasons.append(
            f"Confiance insuffisante ({doc.confidence:.2f} < seuil {confidence_threshold:.2f})"
        )

    # 4. Critical fields check for invoices
    if doc.document_kind == DocumentKind.INVOICE.value:
        if doc.total_ttc is None and doc.total_ht is None:
            reasons.append("Montants HT/TTC manquants sur une facture")
        if not doc.supplier_name:
            reasons.append("Nom fournisseur manquant sur une facture")

    # 5. Visual quality warning check
    vq = (doc.visual_quality_notes or "").lower()
    if any(w in vq for w in ("flou", "illisible", "blur", "illegible", "cut off", "tronqu")):
        reasons.append(f"Qualité visuelle signalée dégradée : {doc.visual_quality_notes[:120]}")

    # Compute normalized quality score [0..1]
    score = 0.0
    if doc.summary or doc.key_specs or doc.lines:
        score += 0.25
    if doc.supplier_name or doc.document_number:
        score += 0.20
    if doc.confidence >= confidence_threshold:
        score += 0.25
    else:
        score += 0.25 * max(0.0, min(1.0, doc.confidence / max(confidence_threshold, 0.01)))
    if arithmetic_checked:
        score += 0.30 if arithmetic_consistent else 0.0
    elif doc.document_kind != DocumentKind.INVOICE.value and (doc.key_specs or len(doc.summary) >= 40):
        score += 0.30
    elif doc.total_ht is not None or doc.total_ttc is not None:
        score += 0.15

    quality_score = round(min(1.0, max(0.0, score)), 3)
    return ValidationReport(
        arithmetic_checked=arithmetic_checked,
        arithmetic_consistent=arithmetic_consistent,
        arithmetic_delta=arithmetic_delta,
        quality_score=quality_score,
        needs_escalation=len(reasons) > 0,
        reasons=reasons,
    )
