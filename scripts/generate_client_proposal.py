"""Générateur de propositions tarifaires client HTML + PDF — Assistance Peintures Diffusion.

Lit l'index unifié ``00_INDEX_COMMERCIAL.json`` depuis ``APD_COMMERCIAL_DIR``
(par défaut ``A:\\obsidian\\dsh-vault\\08-ressources\\commercial``), applique les
règles tarifaires par marque (Prix Tarif HT + colonne Remise % ou mention
"Prix Net" + colonne Prix Net HT) et génère les fichiers HTML + PDF dans
``05_propositions_clients\\``.

Usage::

    python scripts/generate_client_proposal.py --client "Carrosserie Clinic Auto" --refs "3301001,MB-10"
    python scripts/generate_client_proposal.py --profile "A:\\obsidian\\dsh-vault\\08-ressources\\commercial\\05_propositions_clients\\Carrosserie_Clinic_Auto\\selection_clinic_auto.yaml"
"""

from __future__ import annotations

import argparse
import base64
import html
import io
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.commercial_indexer import (
    DEFAULT_COMMERCIAL_DIR,
    INDEX_FILENAME,
    _fold,
    index_commercial_resources,
    normalize_brand,
)

load_dotenv()

APD_BRAND = {
    "company_name": "SAS ASSISTANCE PEINTURES DIFFUSION",
    "short_name": "APD",
    "siren": "810 908 392",
    "siret": "810 908 392 00014",
    "vat_number": "FR11810908392",
    "tagline": "Peintures industrielles, carrosserie, abrasifs & équipements professionnels",
    "primary_hex": "#0F2A4A",
    "accent_hex": "#0088B8",
    "surface_hex": "#F1F5F9",
    "border_hex": "#CBD5E1",
    "text_hex": "#0F172A",
    "muted_hex": "#475569",
}

DEFAULT_CONDITIONS: list[str] = [
    "Validité de l'offre : 30 jours calendaires à compter de la date d'émission.",
    "Prix exprimés en Euros Hors Taxes (€ HT) — TVA applicable en sus (20,0 %).",
    "Franco de port : à partir de 350,00 € HT de commande (forfait port en deçà).",
    "Règlement : 30 jours fin de mois par virement ou LCR, sous réserve d'encours.",
    "Fiches techniques (FT) et Fiches de Données de Sécurité (FDS) fournies sur demande.",
]


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", text.strip())
    return cleaned.strip("_") or "Client"


def _fmt_eur(value: Optional[float]) -> str:
    if value is None:
        return "Sur devis"
    return f"{value:,.2f} €".replace(",", " ").replace(".", ",")


def _image_to_data_uri(image_path: Path, *, max_size: tuple[int, int] = (140, 140)) -> Optional[str]:
    if not image_path.exists():
        return None
    ext = image_path.suffix.lower()
    if ext == ".svg":
        b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
        return f"data:image/svg+xml;base64,{b64}"
    try:
        from PIL import Image

        with Image.open(image_path) as img:
            img_copy = img.copy()
            img_copy.thumbnail(max_size)
            buf = io.BytesIO()
            fmt = "PNG" if img_copy.mode in ("RGBA", "LA", "P") else "JPEG"
            if fmt == "JPEG" and img_copy.mode != "RGB":
                img_copy = img_copy.convert("RGB")
            img_copy.save(buf, format=fmt)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            mime = "image/png" if fmt == "PNG" else "image/jpeg"
            return f"data:{mime};base64,{b64}"
    except Exception:
        return None


def _default_apd_svg_logo() -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="140" height="44" viewBox="0 0 140 44">'
        '<rect x="1" y="1" width="138" height="42" rx="8" fill="#0F2A4A" stroke="#0088B8" stroke-width="2"/>'
        '<circle cx="24" cy="22" r="11" fill="#0088B8"/>'
        '<text x="24" y="26" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" '
        'font-size="11" font-weight="700" fill="#FFFFFF">APD</text>'
        '<text x="44" y="20" font-family="Segoe UI, Arial, sans-serif" font-size="10" '
        'font-weight="700" fill="#FFFFFF">ASSISTANCE</text>'
        '<text x="44" y="33" font-family="Segoe UI, Arial, sans-serif" font-size="9" '
        'font-weight="600" fill="#7DD3FC">PEINTURES DIFF.</text>'
        "</svg>"
    )


def _resolve_logo_path(commercial_root: Path, index_data: dict[str, Any]) -> Optional[Path]:
    candidates: list[Path] = []
    for rel in index_data.get("logos") or []:
        p = commercial_root / rel
        if p.exists():
            candidates.append(p)
    logos_dir = commercial_root / "04_photos_plv_branding" / "logos_APD"
    if logos_dir.exists():
        for p in sorted(logos_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".svg"} and p not in candidates:
                candidates.append(p)
    # Prefer filename containing "logo" over header/footer banners
    for p in candidates:
        if "logo" in _fold(p.name):
            return p
    return candidates[0] if candidates else None


def _lookup_brand_rule(
    marque: str,
    brand_rules: Optional[Mapping[str, Any]],
) -> Optional[dict[str, Any]]:
    if not brand_rules:
        return None
    norm_m = normalize_brand(marque)
    folded_m = _fold(marque)
    folded_norm = _fold(norm_m)

    for raw_key, rule in brand_rules.items():
        if not isinstance(rule, Mapping):
            continue
        fk = _fold(raw_key)
        nk = _fold(normalize_brand(raw_key))
        if fk == folded_m or nk == folded_norm or fk in folded_m or folded_m in fk:
            return dict(rule)
    return None


def _select_products(
    index_data: dict[str, Any],
    *,
    references: Optional[Sequence[str]] = None,
    brand_filter: Optional[str] = None,
    extra_discount_pct: float = 0.0,
    brand_rules: Optional[Mapping[str, Any]] = None,
    quantities: Optional[Mapping[str, float]] = None,
) -> list[dict[str, Any]]:
    all_products = list(index_data.get("products") or [])
    ref_set = {r.strip().lower() for r in (references or []) if r and r.strip()}
    brand_lower = (brand_filter or "").strip().lower()
    qty_map = {k.strip().lower(): float(v) for k, v in (quantities or {}).items()}

    selected: list[dict[str, Any]] = []
    for prod in all_products:
        ref = str(prod.get("reference") or "")
        marque = str(prod.get("marque") or "")
        if ref_set and ref.lower() not in ref_set:
            continue
        if brand_lower and brand_lower not in marque.lower():
            continue

        item = dict(prod)
        tarif_ht = item.get("prix_ht")
        if tarif_ht is None:
            tarif_ht = item.get("prix_net_ht")

        rule = _lookup_brand_rule(marque, brand_rules)
        if rule is not None:
            mode = _fold(rule.get("mode", "discount"))
            disc = float(rule.get("discount_pct") or 0.0)
            if mode == "net" or disc <= 0.0:
                net_base = item.get("prix_net_ht") if item.get("prix_net_ht") is not None else tarif_ht
                item["remise_client_pct"] = 0.0
                item["remise_label"] = str(rule.get("label") or "Prix Net")
                item["prix_propose_ht"] = round(float(net_base), 2) if net_base is not None else None
            else:
                item["remise_client_pct"] = round(disc, 2)
                item["remise_label"] = f"-{disc:g} %"
                item["prix_propose_ht"] = (
                    round(float(tarif_ht) * (1.0 - disc / 100.0), 2)
                    if tarif_ht is not None
                    else None
                )
        else:
            base_net = item.get("prix_net_ht") if item.get("prix_net_ht") is not None else tarif_ht
            if base_net is not None and extra_discount_pct > 0:
                item["remise_client_pct"] = round(extra_discount_pct, 2)
                item["remise_label"] = f"-{extra_discount_pct:g} %"
                item["prix_propose_ht"] = round(float(base_net) * (1.0 - extra_discount_pct / 100.0), 2)
            else:
                rem = float(item.get("remise_pct") or 0.0)
                item["remise_client_pct"] = rem
                item["remise_label"] = f"-{rem:g} %" if rem > 0 else "Prix Net"
                item["prix_propose_ht"] = round(float(base_net), 2) if base_net is not None else None

        qty = qty_map.get(ref.lower(), 1.0)
        item["quantite"] = qty
        item["total_ligne_ht"] = (
            round(item["prix_propose_ht"] * qty, 2)
            if item["prix_propose_ht"] is not None
            else None
        )
        selected.append(item)

    return selected


def render_proposal_html(
    *,
    client_name: str,
    proposal_title: str,
    products: Sequence[dict[str, Any]],
    commercial_root: Path,
    logo_path: Optional[Path] = None,
    client_contact: str = "",
    conditions: Optional[Sequence[str]] = None,
    vat_rate: float = 0.20,
    issue_date: Optional[datetime] = None,
) -> str:
    now = issue_date or datetime.now()
    valid_until = now + timedelta(days=30)
    conds = list(conditions or DEFAULT_CONDITIONS)

    logo_html = _default_apd_svg_logo()
    if logo_path is not None:
        uri = _image_to_data_uri(logo_path, max_size=(220, 70))
        if uri:
            logo_html = f'<img src="{uri}" alt="Logo APD" style="max-height:54px;max-width:200px;object-fit:contain;" />'

    rows_html: list[str] = []
    subtotal_ht = 0.0
    priced_count = 0

    for p in products:
        photo_cell = '<div class="thumb-empty">Sans photo</div>'
        if p.get("photo_path"):
            uri = _image_to_data_uri(commercial_root / p["photo_path"], max_size=(96, 96))
            if uri:
                photo_cell = f'<img class="thumb" src="{uri}" alt="{html.escape(str(p.get("reference", "")))}" />'

        ft_badge = '<span class="badge">FT disponible</span>' if p.get("ft_path") else ""
        cond_txt = (
            f'<div class="sub">{html.escape(str(p.get("conditionnement")))}</div>'
            if p.get("conditionnement")
            else ""
        )
        if p.get("total_ligne_ht") is not None:
            subtotal_ht += float(p["total_ligne_ht"])
            priced_count += 1

        remise_disp = html.escape(str(p.get("remise_label") or "Prix Net"))
        rem_cls = "net-pill" if remise_disp.lower() == "prix net" else "disc-pill"
        qty_disp = f'{p.get("quantite", 1):g}'

        rows_html.append(
            "<tr>"
            f'<td class="col-img">{photo_cell}</td>'
            f'<td><div class="ref">{html.escape(str(p.get("reference", "")))}</div>'
            f'<div class="brand">{html.escape(str(p.get("marque", "")))}</div></td>'
            f'<td><div class="desig">{html.escape(str(p.get("designation", "")))}</div>{cond_txt}{ft_badge}</td>'
            f'<td class="num">{_fmt_eur(p.get("prix_ht"))}</td>'
            f'<td class="num"><span class="{rem_cls}">{remise_disp}</span></td>'
            f'<td class="num strong">{_fmt_eur(p.get("prix_propose_ht"))}</td>'
            f'<td class="num">{qty_disp}</td>'
            f'<td class="num strong">{_fmt_eur(p.get("total_ligne_ht"))}</td>'
            "</tr>"
        )

    tva_amount = round(subtotal_ht * vat_rate, 2)
    total_ttc = round(subtotal_ht + tva_amount, 2)

    cond_items = "".join(f"<li>{html.escape(c)}</li>" for c in conds)
    contact_block = (
        f'<div class="meta-line">Contact : {html.escape(client_contact)}</div>'
        if client_contact
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<title>{html.escape(proposal_title)} — {html.escape(client_name)}</title>
<style>
  @page {{ size: A4; margin: 14mm; }}
  * {{ box-sizing: border-box; }}
  body {{
    font-family: "Segoe UI", Arial, sans-serif; color: {APD_BRAND['text_hex']};
    margin: 0; padding: 24px; background: #FFFFFF; font-size: 13px; line-height: 1.45;
  }}
  .header {{
    display: flex; justify-content: space-between; align-items: flex-start;
    border-bottom: 3px solid {APD_BRAND['primary_hex']}; padding-bottom: 14px; margin-bottom: 18px;
  }}
  .company-info h1 {{ margin: 6px 0 2px; font-size: 16px; color: {APD_BRAND['primary_hex']}; }}
  .company-info .tagline {{ font-size: 11px; color: {APD_BRAND['muted_hex']}; }}
  .company-info .legal {{ font-size: 10.5px; color: {APD_BRAND['muted_hex']}; margin-top: 3px; }}
  .doc-box {{
    text-align: right; background: {APD_BRAND['surface_hex']};
    border-left: 4px solid {APD_BRAND['accent_hex']}; padding: 10px 14px; border-radius: 6px;
  }}
  .doc-box .title {{ font-size: 16px; font-weight: 700; color: {APD_BRAND['primary_hex']}; }}
  .doc-box .meta-line {{ font-size: 11.5px; color: {APD_BRAND['muted_hex']}; margin-top: 2px; }}
  .client-banner {{
    background: {APD_BRAND['primary_hex']}; color: #FFFFFF; padding: 10px 14px;
    border-radius: 6px; margin-bottom: 16px; display: flex; justify-content: space-between;
  }}
  .client-banner strong {{ font-size: 14px; }}
  table {{ width: 100%; border-collapse: collapse; margin-bottom: 16px; }}
  thead th {{
    background: {APD_BRAND['primary_hex']}; color: #FFFFFF; font-size: 11px;
    text-transform: uppercase; letter-spacing: .3px; padding: 8px 6px; text-align: left;
  }}
  thead th.num {{ text-align: right; }}
  tbody td {{
    border-bottom: 1px solid {APD_BRAND['border_hex']}; padding: 8px 6px; vertical-align: middle;
  }}
  tbody tr:nth-child(even) {{ background: #F8FAFC; }}
  .col-img {{ width: 64px; text-align: center; }}
  .thumb {{ width: 52px; height: 52px; object-fit: contain; border-radius: 4px; border: 1px solid {APD_BRAND['border_hex']}; background: #FFF; }}
  .thumb-empty {{
    width: 52px; height: 52px; display: flex; align-items: center; justify-content: center;
    font-size: 9px; color: #94A3B8; border: 1px dashed {APD_BRAND['border_hex']}; border-radius: 4px;
  }}
  .ref {{ font-weight: 700; color: {APD_BRAND['primary_hex']}; font-family: Consolas, monospace; }}
  .brand {{ font-size: 11px; color: {APD_BRAND['accent_hex']}; font-weight: 600; }}
  .desig {{ font-weight: 600; }}
  .sub {{ font-size: 11px; color: {APD_BRAND['muted_hex']}; }}
  .badge {{
    display: inline-block; margin-top: 3px; font-size: 10px; padding: 1px 6px;
    border-radius: 999px; background: #E0F2FE; color: #0369A1; font-weight: 600;
  }}
  .disc-pill {{
    display: inline-block; padding: 2px 6px; border-radius: 4px;
    background: #DCFCE7; color: #166534; font-weight: 700; font-size: 11px;
  }}
  .net-pill {{
    display: inline-block; padding: 2px 6px; border-radius: 4px;
    background: #E2E8F0; color: #334155; font-weight: 600; font-size: 11px;
  }}
  .num {{ text-align: right; white-space: nowrap; }}
  .strong {{ font-weight: 700; color: {APD_BRAND['primary_hex']}; }}
  .totals {{
    margin-left: auto; width: 290px; border: 1px solid {APD_BRAND['border_hex']};
    border-radius: 6px; overflow: hidden; margin-bottom: 18px;
  }}
  .totals div {{ display: flex; justify-content: space-between; padding: 7px 12px; font-size: 12.5px; }}
  .totals .ttc {{ background: {APD_BRAND['primary_hex']}; color: #FFFFFF; font-weight: 700; font-size: 13.5px; }}
  .conditions {{
    background: {APD_BRAND['surface_hex']}; border: 1px solid {APD_BRAND['border_hex']};
    border-radius: 6px; padding: 12px 16px;
  }}
  .conditions h3 {{ margin: 0 0 6px; font-size: 12.5px; color: {APD_BRAND['primary_hex']}; text-transform: uppercase; }}
  .conditions ul {{ margin: 0; padding-left: 18px; font-size: 11.5px; color: {APD_BRAND['muted_hex']}; }}
  footer {{
    margin-top: 18px; text-align: center; font-size: 10px; color: #64748B;
    border-top: 1px solid {APD_BRAND['border_hex']}; padding-top: 8px;
  }}
</style>
</head>
<body>
  <div class="header">
    <div class="company-info">
      {logo_html}
      <h1>{APD_BRAND['company_name']}</h1>
      <div class="tagline">{APD_BRAND['tagline']}</div>
      <div class="legal">SIRET {APD_BRAND['siret']} • TVA Intracom. {APD_BRAND['vat_number']}</div>
    </div>
    <div class="doc-box">
      <div class="title">{html.escape(proposal_title)}</div>
      <div class="meta-line">Date : {now.strftime('%d/%m/%Y')}</div>
      <div class="meta-line">Validité : {valid_until.strftime('%d/%m/%Y')}</div>
      <div class="meta-line">Lignes : {len(products)} produit(s)</div>
    </div>
  </div>

  <div class="client-banner">
    <div>
      <div style="font-size:10.5px;opacity:.85;text-transform:uppercase;">Destinataire</div>
      <strong>{html.escape(client_name)}</strong>
      {contact_block}
    </div>
    <div style="text-align:right;font-size:11.5px;">
      Offre tarifaire professionnelle HT
    </div>
  </div>

  <table>
    <thead>
      <tr>
        <th>Visuel</th>
        <th>Réf. / Marque</th>
        <th>Désignation</th>
        <th class="num">Prix Tarif HT</th>
        <th class="num">Remise %</th>
        <th class="num">Prix Net HT</th>
        <th class="num">Qté</th>
        <th class="num">Total HT</th>
      </tr>
    </thead>
    <tbody>
      {"".join(rows_html) if rows_html else '<tr><td colspan="8" style="text-align:center;color:#64748B;">Aucun produit sélectionné.</td></tr>'}
    </tbody>
  </table>

  <div class="totals">
    <div><span>Total Net HT ({priced_count} réf.)</span><strong>{_fmt_eur(subtotal_ht)}</strong></div>
    <div><span>TVA ({int(vat_rate * 100)} %)</span><span>{_fmt_eur(tva_amount)}</span></div>
    <div class="ttc"><span>Total TTC</span><span>{_fmt_eur(total_ttc)}</span></div>
  </div>

  <div class="conditions">
    <h3>Conditions Commerciales</h3>
    <ul>{cond_items}</ul>
  </div>

  <footer>
    {APD_BRAND['company_name']} — SIREN {APD_BRAND['siren']} — TVA {APD_BRAND['vat_number']}
  </footer>
</body>
</html>
"""


def _render_pdf_reportlab(
    *,
    pdf_path: Path,
    client_name: str,
    proposal_title: str,
    products: Sequence[dict[str, Any]],
    commercial_root: Path,
    logo_path: Optional[Path] = None,
    client_contact: str = "",
    conditions: Optional[Sequence[str]] = None,
    vat_rate: float = 0.20,
    issue_date: Optional[datetime] = None,
) -> None:
    """High-fidelity pure-Python PDF renderer via ReportLab + Pillow (100% Windows safe)."""
    from PIL import Image as PILImage
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Image as RLImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    now = issue_date or datetime.now()
    valid_until = now + timedelta(days=30)
    conds = list(conditions or DEFAULT_CONDITIONS)

    primary = colors.HexColor(APD_BRAND["primary_hex"])
    accent = colors.HexColor(APD_BRAND["accent_hex"])
    surface = colors.HexColor(APD_BRAND["surface_hex"])
    border = colors.HexColor(APD_BRAND["border_hex"])
    muted = colors.HexColor(APD_BRAND["muted_hex"])

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ApdTitle", parent=styles["Heading2"], textColor=primary, fontSize=14, leading=17, spaceAfter=2
    )
    small_style = ParagraphStyle(
        "ApdSmall", parent=styles["Normal"], textColor=muted, fontSize=8.5, leading=11
    )
    cell_style = ParagraphStyle(
        "ApdCell", parent=styles["Normal"], fontSize=8.5, leading=11
    )
    cell_bold = ParagraphStyle(
        "ApdCellBold", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=8.5, leading=11, textColor=primary
    )

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"{proposal_title} - {client_name}",
        author=APD_BRAND["company_name"],
    )

    story: list[Any] = []

    left_flow: list[Any] = []
    if logo_path is not None and logo_path.exists() and logo_path.suffix.lower() != ".svg":
        try:
            with PILImage.open(logo_path) as im:
                w, h = im.size
                max_w, max_h = 42 * mm, 16 * mm
                scale = min(max_w / max(w, 1), max_h / max(h, 1))
                left_flow.append(RLImage(str(logo_path), width=w * scale, height=h * scale))
        except Exception:
            pass
    left_flow.append(Paragraph(f"<b>{html.escape(APD_BRAND['company_name'])}</b>", title_style))
    left_flow.append(Paragraph(html.escape(APD_BRAND["tagline"]), small_style))
    left_flow.append(
        Paragraph(f"SIRET {APD_BRAND['siret']} • TVA {APD_BRAND['vat_number']}", small_style)
    )

    right_text = (
        f"<b>{html.escape(proposal_title)}</b><br/>"
        f"Date : {now.strftime('%d/%m/%Y')}<br/>"
        f"Validité : {valid_until.strftime('%d/%m/%Y')}<br/>"
        f"Client : <b>{html.escape(client_name)}</b>"
        + (f"<br/>Contact : {html.escape(client_contact)}" if client_contact else "")
    )
    header_table = Table([[left_flow, Paragraph(right_text, cell_style)]], colWidths=[110 * mm, 72 * mm])
    header_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BACKGROUND", (1, 0), (1, 0), surface),
                ("BOX", (1, 0), (1, 0), 0.75, accent),
                ("LEFTPADDING", (1, 0), (1, 0), 8),
                ("RIGHTPADDING", (1, 0), (1, 0), 8),
                ("TOPPADDING", (1, 0), (1, 0), 6),
                ("BOTTOMPADDING", (1, 0), (1, 0), 6),
            ]
        )
    )
    story.append(header_table)
    story.append(Spacer(1, 6 * mm))

    table_data: list[list[Any]] = [
        ["Visuel", "Réf. / Marque", "Désignation", "Prix Tarif HT", "Remise %", "Prix Net HT", "Qté", "Total HT"]
    ]
    subtotal_ht = 0.0
    for p in products:
        thumb: Any = Paragraph("<font color='#94A3B8' size='7'>—</font>", cell_style)
        if p.get("photo_path"):
            img_file = commercial_root / p["photo_path"]
            if img_file.exists() and img_file.suffix.lower() != ".svg":
                try:
                    with PILImage.open(img_file) as im:
                        im_rgb = im.convert("RGB")
                        im_rgb.thumbnail((120, 120))
                        buf = io.BytesIO()
                        im_rgb.save(buf, format="PNG")
                        buf.seek(0)
                        thumb = RLImage(buf, width=13 * mm, height=13 * mm)
                except Exception:
                    pass

        if p.get("total_ligne_ht") is not None:
            subtotal_ht += float(p["total_ligne_ht"])

        ref_html = f"<b>{html.escape(str(p.get('reference', '')))}</b><br/><font color='#0088B8'>{html.escape(str(p.get('marque', '')))}</font>"
        desig_html = html.escape(str(p.get("designation", "")))
        if p.get("conditionnement"):
            desig_html += f"<br/><font color='#475569' size='7.5'>{html.escape(str(p['conditionnement']))}</font>"
        if p.get("ft_path"):
            desig_html += " <font color='#0369A1' size='7'>[FT]</font>"

        rem_txt = str(p.get("remise_label") or "Prix Net")
        table_data.append(
            [
                thumb,
                Paragraph(ref_html, cell_style),
                Paragraph(desig_html, cell_style),
                _fmt_eur(p.get("prix_ht")),
                rem_txt,
                _fmt_eur(p.get("prix_propose_ht")),
                f"{p.get('quantite', 1):g}",
                _fmt_eur(p.get("total_ligne_ht")),
            ]
        )

    prod_table = Table(
        table_data,
        colWidths=[15 * mm, 27 * mm, 52 * mm, 20 * mm, 17 * mm, 20 * mm, 11 * mm, 20 * mm],
        repeatRows=1,
    )
    prod_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), primary),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 7.8),
                ("FONTSIZE", (3, 1), (-1, -1), 8),
                ("ALIGN", (0, 0), (0, -1), "CENTER"),
                ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                ("LINEBELOW", (0, 0), (-1, -1), 0.4, border),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(prod_table)
    story.append(Spacer(1, 5 * mm))

    tva_amount = round(subtotal_ht * vat_rate, 2)
    total_ttc = round(subtotal_ht + tva_amount, 2)
    totals_table = Table(
        [
            ["Total Net HT", _fmt_eur(subtotal_ht)],
            [f"TVA ({int(vat_rate * 100)} %)", _fmt_eur(tva_amount)],
            ["Total TTC", _fmt_eur(total_ttc)],
        ],
        colWidths=[42 * mm, 30 * mm],
        hAlign="RIGHT",
    )
    totals_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("BOX", (0, 0), (-1, -1), 0.6, border),
                ("BACKGROUND", (0, 2), (-1, 2), primary),
                ("TEXTCOLOR", (0, 2), (-1, 2), colors.white),
                ("FONTNAME", (0, 2), (-1, 2), "Helvetica-Bold"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.append(totals_table)
    story.append(Spacer(1, 6 * mm))

    story.append(Paragraph("CONDITIONS COMMERCIALES", cell_bold))
    story.append(Spacer(1, 2 * mm))
    for cond in conds:
        story.append(Paragraph(f"• {html.escape(cond)}", small_style))

    doc.build(story)


PLAQUETTE_FAMILIES: tuple[str, ...] = (
    "Apprêts & Vernis",
    "Mastic, Dégraissant & Colle",
    "Aérosols d'Apprêt",
    "Antigravillons, Aérosols Noir & Structurant",
    "Masques & Abrasifs",
    "Godets & Masquage",
)

# Logical 4-page A4 distribution (zero card split across pages)
PLAQUETTE_PAGE_GROUPS_4: tuple[tuple[str, ...], ...] = (
    ("Apprêts & Vernis",),
    ("Mastic, Dégraissant & Colle", "Aérosols d'Apprêt"),
    ("Antigravillons, Aérosols Noir & Structurant", "Masques & Abrasifs"),
    ("Godets & Masquage",),
)


def _open_rgb_on_white(image_path: Path, max_size: tuple[int, int] = (240, 240)):
    """Load an image and composite any alpha transparency onto a crisp white background."""
    from PIL import Image as PILImage

    with PILImage.open(image_path) as im:
        im_copy = im.copy()
        im_copy.thumbnail(max_size)
        if im_copy.mode in ("RGBA", "LA") or (im_copy.mode == "P" and "transparency" in im_copy.info):
            rgba = im_copy.convert("RGBA")
            bg = PILImage.new("RGBA", rgba.size, (255, 255, 255, 255))
            return PILImage.alpha_composite(bg, rgba).convert("RGB")
        return im_copy.convert("RGB")


def classify_plaquette_family(type_label: str, designation: str = "") -> str:
    """Map a product type/designation into one of the structured PLV plaquette families."""
    blob = _fold(f"{type_label} {designation}")
    if any(k in blob for k in ("bombe appret", "aerosol", "spray")) and any(
        k in blob for k in ("appret", "primaire", "355", "34402")
    ):
        return "Aérosols d'Apprêt"
    if any(k in blob for k in ("appret", "vernis", "garnissant", "efficlear", "sublime", "clear", "primer")) and not any(
        k in blob for k in ("bombe", "aerosol", "spray")
    ):
        return "Apprêts & Vernis"
    if any(k in blob for k in ("mastic", "degraissant", "desengrasante", "colle", "global soft", "50-400")):
        return "Mastic, Dégraissant & Colle"
    if any(k in blob for k in ("bombe", "aerosol", "spray", "antigravillon", "gravit", "structurant")):
        return "Antigravillons, Aérosols Noir & Structurant"
    if any(k in blob for k in ("masque", "poussiere", "twinresp", "padm", "disque", "csd", "scd-1", "abrasif")):
        return "Masques & Abrasifs"
    if any(k in blob for k in ("cup", "ppcup", "godet", "tirot", "paintape", "film", "paintplast", "masquage")):
        return "Godets & Masquage"
    return "Mastic, Dégraissant & Colle"


def render_plaquette_html(
    *,
    client_name: str,
    proposal_title: str,
    products: Sequence[dict[str, Any]],
    commercial_root: Path,
    logo_path: Optional[Path] = None,
    client_contact: str = "",
    conditions: Optional[Sequence[str]] = None,
    target_pages: int = 4,
    issue_date: Optional[datetime] = None,
) -> str:
    """Render an airy 4-page illustrated PLV commercial brochure (HTML, A4 print-ready)."""
    now = issue_date or datetime.now()
    valid_until = now + timedelta(days=30)
    conds = list(conditions or DEFAULT_CONDITIONS)

    logo_html = _default_apd_svg_logo()
    if logo_path is not None:
        uri = _image_to_data_uri(logo_path, max_size=(260, 84))
        if uri:
            logo_html = f'<img src="{uri}" alt="Logo APD" style="max-height:66px;max-width:230px;object-fit:contain;" />'

    grouped: dict[str, list[dict[str, Any]]] = {fam: [] for fam in PLAQUETTE_FAMILIES}
    for p in products:
        fam = p.get("famille") or classify_plaquette_family(
            str(p.get("type_label") or ""), str(p.get("designation") or "")
        )
        grouped.setdefault(fam, []).append(p)

    page_groups = (
        PLAQUETTE_PAGE_GROUPS_4
        if target_pages >= 4
        else (tuple(grouped.keys()),)
    )

    def _render_section(fam: str, items: list[dict[str, Any]]) -> str:
        is_full_width = fam == "Apprêts & Vernis" or any(p.get("secondary_photo_path") for p in items)
        cards: list[str] = []
        for p in items:
            photo_html = '<div class="p-thumb-empty">Visuel à venir</div>'
            if p.get("photo_path"):
                uri = _image_to_data_uri(commercial_root / p["photo_path"], max_size=(240, 240))
                if uri:
                    photo_html = f'<img class="p-thumb" src="{uri}" alt="{html.escape(str(p.get("designation", "")))}" />'

            sec_photo_html = ""
            if p.get("secondary_photo_path"):
                uri2 = _image_to_data_uri(commercial_root / p["secondary_photo_path"], max_size=(200, 200))
                if uri2:
                    ratio = float(p.get("secondary_height_ratio") or 0.75)
                    sec_px = max(44, int(round(98 * ratio)))
                    sec_photo_html = (
                        '<span class="kit-plus">+</span>'
                        f'<div class="p-media p-media-sec"><img class="p-thumb-sec" src="{uri2}" '
                        f'style="max-height:{sec_px}px;" alt="Durcisseur" /></div>'
                    )

            rem_label = str(p.get("remise_label") or "PRIX NET")
            is_discount = rem_label.startswith("-")
            badge_cls = "badge-disc" if is_discount else "badge-net"
            badge_txt = rem_label if is_discount else "PRIX NET"

            tarif_strike = ""
            if is_discount and p.get("prix_ht") is not None:
                tarif_strike = f'<span class="price-old">{_fmt_eur(p.get("prix_ht"))} HT</span>'

            price_note = str(p.get("price_note") or "").strip()
            note_html = f'<span class="price-note">{html.escape(price_note)}</span>' if price_note else ""
            net_price = (
                f'{_fmt_eur(p.get("prix_propose_ht"))} <span class="ht-unit">HT</span>'
                if p.get("prix_propose_ht") is not None
                else '<span class="price-tbd">Tarif à confirmer</span>'
            )

            ref_txt = str(p.get("reference") or "").strip()
            ref_badge = f'<span class="p-ref">Réf. {html.escape(ref_txt)}</span>' if ref_txt else ""
            cond_txt = str(p.get("conditionnement") or "").strip()
            cond_html = f'<div class="p-cond">{html.escape(cond_txt)}</div>' if cond_txt else ""

            card_cls = "p-card p-card-full" if is_full_width else "p-card"
            cards.append(
                f'<div class="{card_cls}">'
                f'  <div class="p-media-group"><div class="p-media">{photo_html}</div>{sec_photo_html}</div>'
                '  <div class="p-body">'
                '    <div class="p-top">'
                f'      <span class="p-brand">{html.escape(str(p.get("marque", "")).upper())}</span>'
                f'      {ref_badge}'
                '    </div>'
                f'    <div class="p-name">{html.escape(str(p.get("designation", "")))}</div>'
                f'    {cond_html}'
                '    <div class="p-price-row">'
                f'      <span class="{badge_cls}">{html.escape(badge_txt)}</span>'
                f'      <div class="p-prices">{tarif_strike}<span class="price-net">{net_price}</span>{note_html}</div>'
                '    </div>'
                '  </div>'
                '</div>'
            )

        grid_cls = "cards-grid cards-grid-1" if is_full_width else "cards-grid"
        return (
            '<section class="fam-section">'
            f'  <div class="fam-header"><span>{html.escape(fam)}</span>'
            f'  <span class="fam-count">{len(items)} produit(s)</span></div>'
            f'  <div class="{grid_cls}">{"".join(cards)}</div>'
            '</section>'
        )

    cond_items = "".join(f"<li>{html.escape(c)}</li>" for c in conds)
    contact_line = f' • Contact : {html.escape(client_contact)}' if client_contact else ""

    active_pages: list[list[str]] = []
    for fam_tuple in page_groups:
        blocks = [_render_section(f, grouped[f]) for f in fam_tuple if grouped.get(f)]
        if blocks:
            active_pages.append(blocks)
    if not active_pages:
        active_pages = [[]]

    total_p = len(active_pages)
    pages_html: list[str] = []
    for idx, blocks in enumerate(active_pages, 1):
        hero_block = ""
        if idx == 1:
            hero_block = (
                '<div class="hero">'
                '  <div class="hero-left">'
                f'    {logo_html}'
                f'    <h1>{APD_BRAND["company_name"]}</h1>'
                f'    <div class="tag">{APD_BRAND["tagline"]} • SIRET {APD_BRAND["siret"]} • TVA {APD_BRAND["vat_number"]}</div>'
                '  </div>'
                '  <div class="hero-right">'
                f'    <div class="kicker">{html.escape(proposal_title)}</div>'
                f'    <div class="client">{html.escape(client_name)}</div>'
                f'    <div class="meta">Émise le {now.strftime("%d/%m/%Y")} • Valable jusqu\'au {valid_until.strftime("%d/%m/%Y")}{contact_line}</div>'
                '  </div>'
                '</div>'
            )
        cond_block = ""
        if idx == total_p:
            cond_block = (
                '<div class="conditions">'
                '  <h3>Conditions Commerciales</h3>'
                f'  <ul>{cond_items}</ul>'
                '</div>'
            )
        pages_html.append(
            f'<div class="sheet print-page">'
            f'  {hero_block}'
            f'  {"".join(blocks)}'
            f'  {cond_block}'
            f'  <footer>'
            f'    <span>{APD_BRAND["company_name"]} — SIREN {APD_BRAND["siren"]} — TVA {APD_BRAND["vat_number"]}</span>'
            f'    <strong>Page {idx} / {total_p}</strong>'
            f'  </footer>'
            f'</div>'
        )

    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<title>{html.escape(proposal_title)} — {html.escape(client_name)}</title>
<style>
  @page {{ size: A4; margin: 12mm; }}
  * {{ box-sizing: border-box; }}
  body {{
    font-family: "Segoe UI", Arial, sans-serif; color: {APD_BRAND['text_hex']};
    margin: 0; padding: 20px; background: #E2E8F0; font-size: 13.5px; line-height: 1.45;
  }}
  .sheet {{
    max-width: 980px; margin: 0 auto 24px; background: #FFFFFF;
    padding: 24px 26px; border-radius: 10px; box-shadow: 0 3px 14px rgba(15,42,74,.10);
  }}
  @media print {{
    body {{ background: #FFFFFF; padding: 0; }}
    .sheet {{ box-shadow: none; margin: 0; padding: 0; max-width: none; border-radius: 0; }}
    .print-page {{ page-break-after: always; }}
    .print-page:last-child {{ page-break-after: auto; }}
  }}
  .hero {{
    display: flex; justify-content: space-between; align-items: center; gap: 18px;
    border-bottom: 4px solid {APD_BRAND['primary_hex']}; padding-bottom: 16px; margin-bottom: 20px;
  }}
  .hero-left h1 {{ margin: 8px 0 3px; font-size: 18px; color: {APD_BRAND['primary_hex']}; letter-spacing: .2px; }}
  .hero-left .tag {{ font-size: 11.5px; color: {APD_BRAND['muted_hex']}; }}
  .hero-right {{
    background: linear-gradient(135deg, {APD_BRAND['primary_hex']}, #1E3A5F);
    color: #FFFFFF; padding: 14px 18px; border-radius: 8px; text-align: right; min-width: 300px;
  }}
  .hero-right .kicker {{ font-size: 10.5px; text-transform: uppercase; letter-spacing: .9px; color: #7DD3FC; font-weight: 700; }}
  .hero-right .client {{ font-size: 18px; font-weight: 800; margin: 4px 0; }}
  .hero-right .meta {{ font-size: 11.5px; opacity: .92; }}
  .fam-section {{ margin-bottom: 20px; }}
  .fam-header {{
    background: {APD_BRAND['primary_hex']}; color: #FFFFFF; padding: 9px 14px;
    border-left: 6px solid {APD_BRAND['accent_hex']}; border-radius: 6px;
    display: flex; justify-content: space-between; align-items: center;
    font-weight: 800; font-size: 14.5px; text-transform: uppercase; letter-spacing: .4px;
    margin-bottom: 12px;
  }}
  .fam-count {{ font-size: 12px; font-weight: 600; color: #BAE6FD; text-transform: none; }}
  .cards-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 13px; }}
  .cards-grid-1 {{ grid-template-columns: 1fr; gap: 12px; }}
  .p-card {{
    display: flex; gap: 13px; border: 1.2px solid {APD_BRAND['border_hex']};
    border-radius: 9px; padding: 12px 13px; background: #FFFFFF;
    align-items: center; break-inside: avoid;
  }}
  .p-card-full {{ padding: 13px 16px; gap: 18px; }}
  .p-media-group {{ display: flex; align-items: flex-end; gap: 8px; flex-shrink: 0; }}
  .kit-plus {{ font-size: 20px; font-weight: 800; color: {APD_BRAND['accent_hex']}; line-height: 1; padding-bottom: 18px; }}
  .p-media {{
    width: 108px; height: 108px; flex: 0 0 108px; display: flex; align-items: flex-end;
    justify-content: center; border: 1px solid #E2E8F0; border-radius: 7px; background: #FFFFFF; padding: 4px;
  }}
  .p-media-sec {{ width: 88px; height: 108px; flex: 0 0 88px; }}
  .p-thumb {{ max-width: 100px; max-height: 100px; object-fit: contain; }}
  .p-thumb-sec {{ max-width: 80px; object-fit: contain; }}
  .price-note {{ font-size: 10.5px; color: {APD_BRAND['accent_hex']}; font-weight: 700; margin-top: 1px; }}
  .p-thumb-empty {{ font-size: 10px; color: #94A3B8; text-align: center; }}
  .p-body {{ flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }}
  .p-top {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }}
  .p-brand {{
    font-size: 10.5px; font-weight: 800; color: #FFFFFF; background: {APD_BRAND['accent_hex']};
    padding: 2px 7px; border-radius: 4px; letter-spacing: .3px;
  }}
  .p-ref {{ font-size: 10.5px; font-family: Consolas, monospace; color: {APD_BRAND['muted_hex']}; font-weight: 700; }}
  .p-name {{ font-weight: 800; font-size: 13.8px; color: {APD_BRAND['primary_hex']}; line-height: 1.25; }}
  .p-cond {{ font-size: 11.8px; color: {APD_BRAND['muted_hex']}; }}
  .p-price-row {{
    margin-top: 6px; padding-top: 6px; border-top: 1px dashed #CBD5E1;
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
  }}
  .badge-disc {{
    background: #16A34A; color: #FFFFFF; font-weight: 800; font-size: 11.5px;
    padding: 3px 9px; border-radius: 999px; white-space: nowrap;
  }}
  .badge-net {{
    background: #0F2A4A; color: #E0F2FE; font-weight: 800; font-size: 10.8px;
    padding: 3px 9px; border-radius: 999px; white-space: nowrap;
  }}
  .p-prices {{ text-align: right; display: flex; flex-direction: column; align-items: flex-end; }}
  .price-old {{ font-size: 11.5px; color: #94A3B8; text-decoration: line-through; }}
  .price-net {{ font-size: 17px; font-weight: 800; color: {APD_BRAND['primary_hex']}; white-space: nowrap; }}
  .ht-unit {{ font-size: 11px; font-weight: 600; color: {APD_BRAND['muted_hex']}; }}
  .price-tbd {{ font-size: 12px; color: #B45309; font-weight: 700; }}
  .conditions {{
    margin-top: 16px; background: {APD_BRAND['surface_hex']}; border: 1px solid {APD_BRAND['border_hex']};
    border-radius: 8px; padding: 13px 16px;
  }}
  .conditions h3 {{ margin: 0 0 6px; font-size: 12.5px; color: {APD_BRAND['primary_hex']}; text-transform: uppercase; }}
  .conditions ul {{ margin: 0; padding-left: 18px; font-size: 11.8px; color: {APD_BRAND['muted_hex']}; }}
  footer {{
    margin-top: 16px; display: flex; justify-content: space-between; font-size: 10.5px; color: #64748B;
    border-top: 1px solid {APD_BRAND['border_hex']}; padding-top: 8px;
  }}
</style>
</head>
<body>
{"".join(pages_html)}
</body>
</html>
"""


def _render_plaquette_pdf_reportlab(
    *,
    pdf_path: Path,
    client_name: str,
    proposal_title: str,
    products: Sequence[dict[str, Any]],
    commercial_root: Path,
    logo_path: Optional[Path] = None,
    client_contact: str = "",
    conditions: Optional[Sequence[str]] = None,
    target_pages: int = 4,
    issue_date: Optional[datetime] = None,
) -> None:
    """Render an airy 4-page A4 illustrated 2-column PLV plaquette PDF via ReportLab + Pillow."""
    from PIL import Image as PILImage
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Image as RLImage,
        PageBreak,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    now = issue_date or datetime.now()
    valid_until = now + timedelta(days=30)
    conds = list(conditions or DEFAULT_CONDITIONS)

    primary = colors.HexColor(APD_BRAND["primary_hex"])
    accent = colors.HexColor(APD_BRAND["accent_hex"])
    border = colors.HexColor(APD_BRAND["border_hex"])
    muted = colors.HexColor(APD_BRAND["muted_hex"])
    surface = colors.HexColor(APD_BRAND["surface_hex"])

    styles = getSampleStyleSheet()
    s_title = ParagraphStyle("PlTitle", parent=styles["Heading2"], textColor=primary, fontSize=14, leading=17, spaceAfter=2)
    s_small = ParagraphStyle("PlSmall", parent=styles["Normal"], textColor=muted, fontSize=8.8, leading=11.8)
    s_hero_r = ParagraphStyle("PlHeroR", parent=styles["Normal"], textColor=colors.white, fontSize=9.2, leading=13.5, alignment=2)
    s_fam = ParagraphStyle("PlFam", parent=styles["Normal"], fontName="Helvetica-Bold", textColor=colors.white, fontSize=11, leading=14)
    s_card_lg = ParagraphStyle("PlCardLg", parent=styles["Normal"], fontSize=9.4, leading=12.4, textColor=colors.HexColor("#0F172A"))
    s_card_md = ParagraphStyle("PlCardMd", parent=styles["Normal"], fontSize=8.6, leading=11.0, textColor=colors.HexColor("#0F172A"))
    s_cond_h = ParagraphStyle("PlCondH", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=9.5, textColor=primary)

    grouped: dict[str, list[dict[str, Any]]] = {fam: [] for fam in PLAQUETTE_FAMILIES}
    for p in products:
        fam = p.get("famille") or classify_plaquette_family(
            str(p.get("type_label") or ""), str(p.get("designation") or "")
        )
        grouped.setdefault(fam, []).append(p)

    page_groups = (
        PLAQUETTE_PAGE_GROUPS_4
        if target_pages >= 4
        else (tuple(grouped.keys()),)
    )
    active_page_groups = [
        [fam for fam in fam_tuple if grouped.get(fam)]
        for fam_tuple in page_groups
        if any(grouped.get(fam) for fam in fam_tuple)
    ]
    total_pages_expected = max(len(active_page_groups), 1)

    def _draw_footer(canvas_obj, doc_obj) -> None:
        canvas_obj.saveState()
        w, _h = A4
        canvas_obj.setStrokeColor(border)
        canvas_obj.setLineWidth(0.6)
        canvas_obj.line(12 * mm, 12 * mm, w - 12 * mm, 12 * mm)
        canvas_obj.setFont("Helvetica", 8)
        canvas_obj.setFillColor(muted)
        canvas_obj.drawString(
            12 * mm,
            8 * mm,
            f"{APD_BRAND['company_name']} — SIREN {APD_BRAND['siren']} — TVA {APD_BRAND['vat_number']}",
        )
        canvas_obj.setFont("Helvetica-Bold", 8.5)
        canvas_obj.setFillColor(primary)
        canvas_obj.drawRightString(w - 12 * mm, 8 * mm, f"Page {doc_obj.page} / {total_pages_expected}")
        canvas_obj.restoreState()

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(pdf_path),
        pagesize=A4,
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=16 * mm,
        title=f"{proposal_title} - {client_name}",
        author=APD_BRAND["company_name"],
    )

    def _load_rl_thumb(photo_rel: Optional[str], max_w_mm: float, max_h_mm: Optional[float] = None) -> Any:
        mh = max_h_mm if max_h_mm is not None else max_w_mm
        if photo_rel:
            img_file = commercial_root / photo_rel
            if img_file.exists() and img_file.suffix.lower() != ".svg":
                try:
                    im_rgb = _open_rgb_on_white(img_file, max_size=(300, 300))
                    w_px, h_px = im_rgb.size
                    scale = min((max_w_mm * mm) / max(w_px, 1), (mh * mm) / max(h_px, 1))
                    buf = io.BytesIO()
                    im_rgb.save(buf, format="PNG")
                    buf.seek(0)
                    return RLImage(buf, width=w_px * scale, height=h_px * scale)
                except Exception:
                    pass
        return Paragraph("<font color='#94A3B8' size='7.5'>Visuel<br/>à venir</font>", s_small)

    s_plus = ParagraphStyle("PlPlus", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=14, textColor=accent, alignment=1)
    s_price_right = ParagraphStyle("PlPriceR", parent=styles["Normal"], fontSize=10, leading=13.5, alignment=2, textColor=primary)

    def _build_full_width_kit_card(p: dict[str, Any]) -> Table:
        main_h_mm = 31.0
        ratio = float(p.get("secondary_height_ratio") or 0.72)
        sec_h_mm = round(main_h_mm * ratio, 1)
        thumb1 = _load_rl_thumb(p.get("photo_path"), 29.0, main_h_mm)
        thumb2 = (
            _load_rl_thumb(p.get("secondary_photo_path"), 24.0, sec_h_mm)
            if p.get("secondary_photo_path")
            else ""
        )
        plus_cell = Paragraph("+", s_plus) if p.get("secondary_photo_path") else ""

        marque = html.escape(str(p.get("marque", "")).upper())
        ref = html.escape(str(p.get("reference", "")).strip())
        ref_part = f" <font color='#475569' size='8.5'>• Réf. {ref}</font>" if ref else ""
        desig = html.escape(str(p.get("designation", "")))
        cond = html.escape(str(p.get("conditionnement", "")).strip())
        cond_part = f"<br/><font color='#475569' size='8.6'>{cond}</font>" if cond else ""

        info_p = Paragraph(
            f"<font color='#0088B8' size='9'><b>{marque}</b></font>{ref_part}<br/>"
            f"<font size='10.5'><b>{desig}</b></font>{cond_part}",
            s_card_lg,
        )

        rem_label = str(p.get("remise_label") or "PRIX NET")
        is_disc = rem_label.startswith("-")
        badge_color = "#16A34A" if is_disc else "#0F2A4A"
        badge_txt = html.escape(rem_label if is_disc else "PRIX NET")

        old_line = ""
        if is_disc and p.get("prix_ht") is not None:
            old_line = f"<font color='#94A3B8' size='9'><strike>{_fmt_eur(p.get('prix_ht'))} HT</strike></font><br/>"
        net_line = (
            f"<font size='13.5' color='#0F2A4A'><b>{_fmt_eur(p.get('prix_propose_ht'))} HT</b></font>"
            if p.get("prix_propose_ht") is not None
            else "<font color='#B45309'><b>Tarif à confirmer</b></font>"
        )
        price_note = str(p.get("price_note") or "").strip()
        note_line = f"<br/><font color='#0088B8' size='7.8'><b>{html.escape(price_note)}</b></font>" if price_note else ""
        price_p = Paragraph(
            f"<font color='{badge_color}' size='9'><b>[{badge_txt}]</b></font><br/>"
            f"{old_line}{net_line}{note_line}",
            s_price_right,
        )

        # Nested bottom-aligned visuals table so smaller hardener sits on the same baseline as main can
        vis_tbl = Table([[thumb1, plus_cell, thumb2]], colWidths=[30 * mm, 6 * mm, 26 * mm])
        vis_tbl.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (0, 0), "BOTTOM"),
                    ("VALIGN", (1, 0), (1, 0), "MIDDLE"),
                    ("VALIGN", (2, 0), (2, 0), "BOTTOM"),
                    ("ALIGN", (0, 0), (2, 0), "CENTER"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ]
            )
        )

        card = Table([[vis_tbl, info_p, price_p]], colWidths=[64 * mm, 82 * mm, 40 * mm])
        card.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 0.75, border),
                    ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ALIGN", (0, 0), (0, 0), "CENTER"),
                    ("ALIGN", (2, 0), (2, 0), "RIGHT"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 5.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5.5),
                ]
            )
        )
        return card

    def _build_card(p: dict[str, Any], *, compact: bool = False) -> Table:
        img_box_mm = 25 if compact else 32
        col_img_mm = 28 if compact else 35
        col_txt_mm = 91 - col_img_mm
        card_style = s_card_md if compact else s_card_lg
        pad_v = 4.5 if compact else 7.5
        price_sz = "10.5" if compact else "12"
        brand_sz = "7.8" if compact else "8.5"
        cond_sz = "7.6" if compact else "8.3"

        thumb: Any = Paragraph("<font color='#94A3B8' size='7.5'>Visuel<br/>à venir</font>", s_small)
        if p.get("photo_path"):
            img_file = commercial_root / p["photo_path"]
            if img_file.exists() and img_file.suffix.lower() != ".svg":
                try:
                    im_rgb = _open_rgb_on_white(img_file, max_size=(260, 260))
                    w_px, h_px = im_rgb.size
                    scale = min((img_box_mm * mm) / max(w_px, 1), (img_box_mm * mm) / max(h_px, 1))
                    buf = io.BytesIO()
                    im_rgb.save(buf, format="PNG")
                    buf.seek(0)
                    thumb = RLImage(buf, width=w_px * scale, height=h_px * scale)
                except Exception:
                    pass

        marque = html.escape(str(p.get("marque", "")).upper())
        ref = html.escape(str(p.get("reference", "")).strip())
        ref_part = f" <font color='#475569' size='{cond_sz}'>• Réf. {ref}</font>" if ref else ""
        desig = html.escape(str(p.get("designation", "")))
        cond = html.escape(str(p.get("conditionnement", "")).strip())
        cond_part = f"<br/><font color='#475569' size='{cond_sz}'>{cond}</font>" if cond else ""

        rem_label = str(p.get("remise_label") or "PRIX NET")
        is_disc = rem_label.startswith("-")
        badge_color = "#16A34A" if is_disc else "#0F2A4A"
        badge_txt = html.escape(rem_label if is_disc else "PRIX NET")

        old_part = ""
        if is_disc and p.get("prix_ht") is not None:
            old_part = f"<font color='#94A3B8' size='8.5'><strike>{_fmt_eur(p.get('prix_ht'))} HT</strike></font>  "
        net_part = (
            f"<font size='{price_sz}' color='#0F2A4A'><b>{_fmt_eur(p.get('prix_propose_ht'))} HT</b></font>"
            if p.get("prix_propose_ht") is not None
            else "<font color='#B45309'><b>Tarif à confirmer</b></font>"
        )
        price_note = str(p.get("price_note") or "").strip()
        note_part = f"<br/><font color='#0088B8' size='{cond_sz}'><b>{html.escape(price_note)}</b></font>" if price_note else ""

        body_p = Paragraph(
            f"<font color='#0088B8' size='{brand_sz}'><b>{marque}</b></font>{ref_part}<br/>"
            f"<b>{desig}</b>{cond_part}<br/>"
            f"<font color='{badge_color}' size='{brand_sz}'><b>[{badge_txt}]</b></font>  {old_part}{net_part}{note_part}",
            card_style,
        )

        card = Table([[thumb, body_p]], colWidths=[col_img_mm * mm, col_txt_mm * mm])
        card.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 0.7, border),
                    ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ALIGN", (0, 0), (0, 0), "CENTER"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("TOPPADDING", (0, 0), (-1, -1), pad_v),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), pad_v),
                ]
            )
        )
        return card

    story: list[Any] = []

    for page_idx, fams_on_page in enumerate(active_page_groups):
        if page_idx > 0:
            story.append(PageBreak())

        # Page 1 Hero Banner
        if page_idx == 0:
            left_flow: list[Any] = []
            if logo_path is not None and logo_path.exists() and logo_path.suffix.lower() != ".svg":
                try:
                    with PILImage.open(logo_path) as im:
                        w_px, h_px = im.size
                        scale = min((48 * mm) / max(w_px, 1), (18 * mm) / max(h_px, 1))
                        left_flow.append(RLImage(str(logo_path), width=w_px * scale, height=h_px * scale))
                except Exception:
                    pass
            left_flow.append(Paragraph(f"<b>{html.escape(APD_BRAND['company_name'])}</b>", s_title))
            left_flow.append(
                Paragraph(f"{html.escape(APD_BRAND['tagline'])} • TVA {APD_BRAND['vat_number']}", s_small)
            )

            contact_br = f"<br/>Contact : {html.escape(client_contact)}" if client_contact else ""
            right_p = Paragraph(
                f"<font color='#7DD3FC' size='8.5'><b>{html.escape(proposal_title.upper())}</b></font><br/>"
                f"<font size='12.5'><b>{html.escape(client_name)}</b></font><br/>"
                f"Date : {now.strftime('%d/%m/%Y')} • Validité : {valid_until.strftime('%d/%m/%Y')}{contact_br}",
                s_hero_r,
            )
            hero_tbl = Table([[left_flow, right_p]], colWidths=[108 * mm, 78 * mm])
            hero_tbl.setStyle(
                TableStyle(
                    [
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("BACKGROUND", (1, 0), (1, 0), primary),
                        ("LEFTPADDING", (1, 0), (1, 0), 10),
                        ("RIGHTPADDING", (1, 0), (1, 0), 10),
                        ("TOPPADDING", (1, 0), (1, 0), 9),
                        ("BOTTOMPADDING", (1, 0), (1, 0), 9),
                        ("LINEBELOW", (0, 0), (-1, 0), 2.5, primary),
                    ]
                )
            )
            story.append(hero_tbl)
            story.append(Spacer(1, 7 * mm))

        page_item_count = sum(len(grouped[f]) for f in fams_on_page)
        use_compact = page_item_count >= 7

        for fam_i, fam in enumerate(fams_on_page):
            items = grouped[fam]
            fam_bar = Table(
                [
                    [
                        Paragraph(
                            f"{html.escape(fam.upper())}  <font color='#BAE6FD' size='8.5'>({len(items)} produit(s))</font>",
                            s_fam,
                        )
                    ]
                ],
                colWidths=[186 * mm],
            )
            fam_bar.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), primary),
                        ("LINEBEFORE", (0, 0), (0, -1), 4.0, accent),
                        ("LEFTPADDING", (0, 0), (-1, -1), 8),
                        ("TOPPADDING", (0, 0), (-1, -1), 5.5),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 5.5),
                    ]
                )
            )
            story.append(fam_bar)
            story.append(Spacer(1, 2.5 * mm))

            is_full_width_fam = fam == "Apprêts & Vernis" or any(p.get("secondary_photo_path") for p in items)
            if is_full_width_fam:
                for it_idx, it in enumerate(items):
                    story.append(_build_full_width_kit_card(it))
                    if it_idx + 1 < len(items):
                        story.append(Spacer(1, 2.8 * mm))
            else:
                grid_rows: list[list[Any]] = []
                for i in range(0, len(items), 2):
                    c1 = _build_card(items[i], compact=use_compact)
                    c2 = _build_card(items[i + 1], compact=use_compact) if i + 1 < len(items) else ""
                    grid_rows.append([c1, c2])

                grid_tbl = Table(grid_rows, colWidths=[93 * mm, 93 * mm])
                grid_tbl.setStyle(
                    TableStyle(
                        [
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("LEFTPADDING", (0, 0), (-1, -1), 1.5),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 1.5),
                            ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                        ]
                    )
                )
                story.append(grid_tbl)
            if fam_i + 1 < len(fams_on_page):
                story.append(Spacer(1, 6 * mm))

        # Conditions commerciales on the final page
        if page_idx == len(active_page_groups) - 1:
            story.append(Spacer(1, 5 * mm))
            cond_lines = [Paragraph("CONDITIONS COMMERCIALES", s_cond_h), Spacer(1, 1.5 * mm)]
            for cond in conds:
                cond_lines.append(Paragraph(f"• {html.escape(cond)}", s_small))
            cond_box = Table([[cond_lines]], colWidths=[186 * mm])
            cond_box.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), surface),
                        ("BOX", (0, 0), (-1, -1), 0.7, border),
                        ("LEFTPADDING", (0, 0), (-1, -1), 8),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                        ("TOPPADDING", (0, 0), (-1, -1), 6),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                    ]
                )
            )
            story.append(cond_box)

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)


def _parse_excel_price_or_discount(val: Any) -> tuple[str, Optional[float]]:
    """Classify Excel 'Prix net proposé' cell as ('discount', pct) or ('net', eur)."""
    if val is None:
        return ("unknown", None)
    if isinstance(val, (int, float)):
        num = float(val)
        if -1.0 <= num < 0.0:
            return ("discount", round(abs(num) * 100.0, 2))
        if num > 0.0:
            return ("net", round(num, 2))
        return ("unknown", None)
    txt = str(val).strip().lower()
    if not txt:
        return ("unknown", None)
    m_pct = re.search(r"-\s*(\d+(?:[.,]\d+)?)\s*%", txt)
    if m_pct:
        return ("discount", round(float(m_pct.group(1).replace(",", ".")), 2))
    cleaned = re.sub(r"[^0-9,.-]", "", txt).replace(",", ".")
    try:
        num = float(cleaned)
        if -1.0 <= num < 0.0:
            return ("discount", round(abs(num) * 100.0, 2))
        if num > 0:
            return ("net", round(num, 2))
    except ValueError:
        pass
    return ("unknown", None)


def _resolve_excel_line_against_index(
    *,
    type_label: str,
    raw_brand: str,
    raw_prod: str,
    raw_detail: str,
    explicit_tarif: Optional[float],
    mode: str,
    value: Optional[float],
    index_products: Sequence[dict[str, Any]],
    commercial_root: Path,
) -> tuple[dict[str, Any], Optional[str]]:
    """Resolve one proposal Excel line against 00_INDEX_COMMERCIAL.json without inventing prices."""
    combined_raw = f"{type_label} {raw_prod} {raw_detail}".strip()
    folded_all = _fold(combined_raw)
    brand = normalize_brand(raw_brand, fallback=raw_brand or "APD")

    # Explicit business correction: GARNISSANT 444 at 62 EUR HT is QREFINISH Kit Q 40-444 (4,375 L)
    # Single 3.5L primer tin + single smaller 875ml hardener tin + color variants note
    if "garnissant 444" in folded_all or ("444" in folded_all and "appret" in folded_all):
        p1 = "04_photos_plv_branding/photos_produits/Qrefinish/40-444_Single_3_5L.png"
        if not (commercial_root / p1).exists():
            p1 = "04_photos_plv_branding/photos_produits/Qrefinish/40-444_High_Build_Primer_Kit.png"
        p2 = "04_photos_plv_branding/photos_produits/Qrefinish/40-444H_Single_875ml.png"
        if not (commercial_root / p2).exists():
            p2 = "04_photos_plv_branding/photos_produits/Qrefinish/40-444H_Hardener.png"
        return (
            {
                "famille": "Apprêts & Vernis",
                "type_label": type_label,
                "marque": "Qrefinish",
                "reference": "Q 40-444",
                "designation": "Apprêt garnissant 2K High Build Primer 4:1",
                "conditionnement": "Kit 3,5 L + durcisseur Q 40-444H 875 ml (4,375 L) — Existe en noir, blanc et gris",
                "prix_ht": None,
                "remise_client_pct": 0.0,
                "remise_label": "PRIX NET",
                "prix_propose_ht": round(value, 2) if value is not None else 62.0,
                "price_note": "",
                "quantite": 1.0,
                "total_ligne_ht": round(value, 2) if value is not None else 62.0,
                "photo_path": p1 if (commercial_root / p1).exists() else None,
                "secondary_photo_path": p2 if (commercial_root / p2).exists() else None,
                "secondary_height_ratio": 0.62,
                "ft_path": None,
            },
            None,
        )

    # Extract explicit reference code from product/detail text if present
    ref_candidates: list[str] = []
    for pat in (
        r"\b(33\d{5})\b",
        r"\b(50-400|70-272|40-444)\b",
        r"\b(TWINRESP-LARGE|PADM-10V|SCD-1|PPCUP-385|PPCUP-750|PPCUP-1400)\b",
        r"\b(34402|87111)\b",
    ):
        m = re.search(pat, combined_raw, re.I)
        if m:
            ref_candidates.append(m.group(1).upper())

    brand_prods = [p for p in index_products if normalize_brand(p.get("marque", "")) == brand]
    matched_prod: Optional[dict[str, Any]] = None
    warning_msg: Optional[str] = None

    # 1. Exact reference lookup
    for rc in ref_candidates:
        for p in brand_prods:
            if str(p.get("reference", "")).strip().upper() == rc:
                matched_prod = p
                break
        if matched_prod:
            break

    # 2. Targeted deterministic rules for known family lines in Clinic Auto Excel
    if matched_prod is None and brand == "Paintcar":
        if "global soft" in folded_all and ("1,3" in folded_all or "1.3" in folded_all):
            matched_prod = next((p for p in brand_prods if str(p.get("reference")) == "3301001"), None)
        elif "garnissant sublime" in folded_all:
            matched_prod = next((p for p in brand_prods if str(p.get("reference")) == "3302045"), None)
        elif "sublime" in folded_all and "vernis" in folded_all:
            matched_prod = next((p for p in brand_prods if str(p.get("reference")) == "3303146"), None)
        elif "efficlear" in folded_all:
            matched_prod = next((p for p in brand_prods if "efficlear" in _fold(p.get("designation", ""))), None)

    if matched_prod is None and brand == "Novol / Spectral":
        if "355" in folded_all:
            matched_prod = next((p for p in brand_prods if str(p.get("reference")) == "87111"), None)
        elif "34402" in folded_all:
            matched_prod = next((p for p in brand_prods if str(p.get("reference")) == "34402"), None)
        elif "antigravillon" in folded_all and "aerosol" in folded_all:
            matched_prod = next((p for p in brand_prods if str(p.get("reference")) == "34202"), None)
        elif "antigravillon" in folded_all and ("cartouche" in folded_all or "1 l" in folded_all):
            matched_prod = next((p for p in brand_prods if str(p.get("reference")) == "37831"), None)
        elif "noir" in folded_all and ("mat" in folded_all or "sat" in folded_all or "bril" in folded_all):
            matched_prod = next((p for p in brand_prods if str(p.get("reference")) == "34352"), None)
        elif "structurant" in folded_all:
            matched_prod = next((p for p in brand_prods if str(p.get("reference")) == "34502"), None)

    # Determine clean display designation & conditioning
    designation = f"{raw_prod}".strip()
    conditionnement = f"{raw_detail}".strip()
    ref_out = ref_candidates[0] if ref_candidates else (str(matched_prod.get("reference", "")) if matched_prod else "")

    if brand == "Qrefinish" and ("272" in folded_all and "vernis" in folded_all):
        ref_out = "Q 70-272"
        designation = "Vernis 2K HS Express 2:1 (Q-Refinish 272)"
        conditionnement = conditionnement or "Kit vernis 5 L + durcisseur 2,5 L (soit 7,5 L)"
    elif brand == "Qrefinish" and "50-400" in folded_all:
        ref_out = "Q 50-400"
        designation = "Colle plastique bi-composant Q-Refinish 50-400"
    elif brand == "Paintcar" and "garnissant sublime" in folded_all:
        ref_out = "3302045"
        designation = "Apprêt garnissant Primer Sublime Paintcar"
        conditionnement = "Kit apprêt + durcisseur — Existe en noir, blanc et gris"
    elif brand == "Paintcar" and "efficlear" in folded_all:
        ref_out = "3303170"
        designation = "Vernis EFFICLEAR Paintcar"
        conditionnement = "Kit 7,5 L (5 L vernis + 2,5 L durcisseur)"
    elif brand == "Paintcar" and "sublime" in folded_all and "vernis" in folded_all:
        ref_out = "3303146"
        designation = "Vernis Clear Sublime Paintcar"
        conditionnement = "Kit 7 L (5 L vernis + 2 × 1 L durcisseur C4000)"
    elif brand == "Paintcar" and ("3303124" in folded_all or "desengrasante" in folded_all or "degraissant" in folded_all):
        ref_out = "3303124"
        designation = "Dégraissant DM Lento Antisiliconas Paintcar"
        conditionnement = "Kit 10 L (2 bidons de 5 L)"
    elif brand == "Paintcar" and "global soft" in folded_all:
        ref_out = "3301001"
        designation = "Mastic Masilla GLOBAL SOFT Paintcar"
        conditionnement = "Boîte 1,3 Kg"
    elif brand == "Novol / Spectral":
        if "355" in folded_all:
            ref_out = "87111"
            designation = "Apprêt garnissant Spectral UNDER 355 aérosol"
            conditionnement = "Aérosol 500 ml"
        elif "34402" in folded_all:
            ref_out = "34402"
            designation = "Primaire acrylique gris Novol / Spectral aérosol"
            conditionnement = "Aérosol 500 ml"
        elif "antigravillon" in folded_all and "aerosol" in folded_all:
            ref_out = "34202 / 34222"
            designation = "Antigravillon MS aérosol (Gris ou Noir)"
            conditionnement = "Aérosol 500 ml"
        elif "antigravillon" in folded_all and ("cartouche" in folded_all or "1 l" in folded_all):
            ref_out = "37831"
            designation = "Antigravillon Gravit 600 MS cartouche (Blanc / Gris / Noir)"
            conditionnement = "Cartouche 1 L"
        elif "noir" in folded_all and ("mat" in folded_all or "sat" in folded_all or "bril" in folded_all):
            ref_out = "34302 / 34342 / 34352"
            designation = "Peinture aérosol Noir (Mat / Satiné / Brillant)"
            conditionnement = "Aérosol 500 ml"
        elif "structurant" in folded_all:
            ref_out = "34502 / 34512"
            designation = "Aérosol Structurant plastique Novol / Spectral"
            conditionnement = "Aérosol 500 ml — Existe en noir et en gris foncé"
    elif brand == "Starchem":
        if "twinresp" in folded_all:
            ref_out = "TWINRESP-LARGE"
            designation = "Masque peinture jetable Gerson A1B1P2 (taille L)"
            conditionnement = "Unité"
        elif "padm-10v" in folded_all:
            ref_out = "PADM-10V"
            designation = "Masques poussières FFP2 avec valve Starchem"
            conditionnement = "Boîte de 10"
        elif "scd-1" in folded_all:
            ref_out = "SCD-1"
            designation = "Disque abrasif Strip-Clean Disc 100 mm"
            conditionnement = "Unité"
        elif "ppcup-385" in folded_all:
            ref_out = "PPCUP-385"
            designation = "Godets de mélange polypropylène 385 ml"
            conditionnement = "Boîte de 200"
        elif "ppcup-750" in folded_all:
            ref_out = "PPCUP-750"
            designation = "Godets de mélange polypropylène 750 ml"
            conditionnement = "Boîte de 200"
        elif "ppcup-1400" in folded_all:
            ref_out = "PPCUP-1400"
            designation = "Godets de mélange polypropylène 1400 ml"
            conditionnement = "Boîte de 200"

    # Photo resolution (curated crops & indexed photos) + secondary hardener photo for Page 1 kits
    direct_photos: list[tuple[bool, str]] = [
        (brand == "Qrefinish" and "272" in folded_all, "04_photos_plv_branding/photos_produits/Qrefinish/70-272_Clearcoat_5L.png"),
        (brand == "Qrefinish" and "272" in folded_all, "04_photos_plv_branding/photos_produits/Qrefinish/70-272_Vernis_2K_Kit_7_5L.png"),
        (brand == "Qrefinish" and "50-400" in folded_all, "04_photos_plv_branding/photos_produits/q-refinish/colle plastique 50-400 qrefinish.jpg"),
        (brand == "Paintcar" and "efficlear" in folded_all, "04_photos_plv_branding/photos_produits/Paintcar/3303170_efficlear.jpg"),
        (brand == "Paintcar" and "sublime" in folded_all and "vernis" in folded_all, "04_photos_plv_branding/photos_produits/Paintcar/3303146_clear_sublime.jpg"),
        (brand == "Paintcar" and "garnissant sublime" in folded_all, "04_photos_plv_branding/photos_produits/Paintcar/3302045.jpg"),
        (brand == "Paintcar" and ("3303124" in folded_all or "desengrasante" in folded_all or "degraissant" in folded_all), "04_photos_plv_branding/photos_produits/Paintcar/3303124_degraissant_2x5L.png"),
        (brand == "Paintcar" and "global soft" in folded_all, "04_photos_plv_branding/photos_produits/Paintcar/3301001_global_soft.jpg"),
        (brand == "Starchem" and "twinresp" in folded_all, "04_photos_plv_branding/photos_produits/Starchem/TWINRESP-LARGE.png"),
        (brand == "Starchem" and "padm-10v" in folded_all, "04_photos_plv_branding/photos_produits/Starchem/PADM-10V.png"),
        (brand == "Starchem" and "scd-1" in folded_all, "04_photos_plv_branding/photos_produits/Starchem/SCD-1.png"),
        (brand == "Starchem" and "ppcup-385" in folded_all, "04_photos_plv_branding/photos_produits/Starchem/PPCUP-385.png"),
        (brand == "Starchem" and "ppcup-750" in folded_all, "04_photos_plv_branding/photos_produits/Starchem/PPCUP-750.png"),
        (brand == "Starchem" and "ppcup-1400" in folded_all, "04_photos_plv_branding/photos_produits/Starchem/PPCUP-1400.png"),
        (brand == "Novol / Spectral" and "355" in folded_all, "04_photos_plv_branding/photos_produits/Spectral/crops/87111_spectral_355_appret_aerosol.png"),
        (brand == "Novol / Spectral" and "34402" in folded_all, "04_photos_plv_branding/photos_produits/Spectral/crops/34402_spectral_primaire_aerosol.png"),
        (brand == "Novol / Spectral" and "antigravillon" in folded_all and "aerosol" in folded_all, "04_photos_plv_branding/photos_produits/Spectral/crops/34202_spectral_antigravillon_aerosol.png"),
        (brand == "Novol / Spectral" and "antigravillon" in folded_all and ("cartouche" in folded_all or "1 l" in folded_all), "04_photos_plv_branding/photos_produits/Spectral/crops/37831_spectral_antigravillon_1l.png"),
        (brand == "Novol / Spectral" and "noir" in folded_all and ("mat" in folded_all or "sat" in folded_all or "bril" in folded_all), "04_photos_plv_branding/photos_produits/Spectral/crops/34352_spectral_noir_aerosol.png"),
        (brand == "Novol / Spectral" and "structurant" in folded_all, "04_photos_plv_branding/photos_produits/Spectral/crops/34502_spectral_structurant_aerosol.png"),
    ]
    secondary_photos: list[tuple[bool, str, float]] = [
        (brand == "Paintcar" and "garnissant sublime" in folded_all, "04_photos_plv_branding/photos_produits/Paintcar/3303053.jpg", 0.48),
        (brand == "Paintcar" and "efficlear" in folded_all, "04_photos_plv_branding/photos_produits/Paintcar/3303001.jpg", 0.68),
        (brand == "Paintcar" and "sublime" in folded_all and "vernis" in folded_all, "04_photos_plv_branding/photos_produits/Paintcar/3303147_C4000_2x1L.png", 0.58),
        (brand == "Qrefinish" and "272" in folded_all, "04_photos_plv_branding/photos_produits/Qrefinish/70-272H_Hardener_2_5L.png", 0.68),
    ]
    photo_path: Optional[str] = None
    for cond_flag, rel_p in direct_photos:
        if cond_flag and (commercial_root / rel_p).exists():
            photo_path = rel_p
            break
    if photo_path is None and matched_prod and matched_prod.get("photo_path"):
        if (commercial_root / matched_prod["photo_path"]).exists():
            photo_path = matched_prod["photo_path"]

    secondary_photo_path: Optional[str] = None
    secondary_height_ratio = 0.72
    for cond_flag, rel_p, h_ratio in secondary_photos:
        if cond_flag and (commercial_root / rel_p).exists():
            secondary_photo_path = rel_p
            secondary_height_ratio = h_ratio
            break

    # Pricing calculation (NEVER invent a price, NEVER expose supplier EXW buy price)
    prix_tarif_ht: Optional[float] = explicit_tarif
    prix_net_ht: Optional[float] = None
    remise_pct = 0.0
    remise_label = "PRIX NET"
    price_note = ""

    # Commercial offer overrides explicitly validated for Clinic Auto v6
    if brand == "Paintcar" and "sublime" in folded_all and "vernis" in folded_all:
        # 3303146 CLEAR SUBLIME 5 L (217.38) + 2 x 3303147 C4000 1 L (2 x 58.41 = 116.82) = 334.20 EUR HT
        prix_tarif_ht = 334.20
        prix_net_ht = 170.00
        remise_pct = 49.0
        remise_label = "-49 %"
    elif brand == "Qrefinish" and "272" in folded_all and "vernis" in folded_all:
        prix_tarif_ht = 190.00
        prix_net_ht = 135.00
        remise_pct = 29.0
        remise_label = "-29 %"
    elif brand == "Paintcar" and "efficlear" in folded_all:
        prix_tarif_ht = 326.00
        prix_net_ht = 153.00
        remise_pct = 53.0
        remise_label = "-53 %"
    elif brand == "Paintcar" and ("3303124" in folded_all or "desengrasante" in folded_all or "degraissant" in folded_all):
        prix_tarif_ht = 95.02
        prix_net_ht = 45.00
        remise_pct = 53.0
        remise_label = "-53 %"
        price_note = "les 10 L (soit 22,50 € / 5 L)"
    elif brand == "Starchem" and "twinresp" in folded_all:
        prix_tarif_ht = 42.00
        prix_net_ht = 19.80
        remise_pct = 53.0
        remise_label = "-53 %"
    elif brand == "Starchem" and "padm-10v" in folded_all:
        prix_tarif_ht = 24.00
        prix_net_ht = 12.00
        remise_pct = 50.0
        remise_label = "-50 %"
    elif mode == "net" and value is not None:
        prix_net_ht = round(value, 2)
        remise_label = "PRIX NET"
        if brand == "Paintcar" and "garnissant sublime" in folded_all:
            def _idx_price(ref_code: str) -> Optional[float]:
                for pp in brand_prods:
                    if str(pp.get("reference", "")).strip() == ref_code and pp.get("prix_ht") is not None:
                        return float(pp["prix_ht"])
                return None

            p_main, p_hard = _idx_price("3302045"), _idx_price("3303090")
            if p_main is not None and p_hard is not None:
                kit_tarif = round(p_main + p_hard, 2)
                if kit_tarif > prix_net_ht:
                    prix_tarif_ht = kit_tarif
                    remise_pct = round(((kit_tarif - prix_net_ht) / kit_tarif) * 100.0)
                    remise_label = f"-{int(remise_pct)} %"
    elif mode == "discount" and value is not None:
        remise_pct = round(value, 2)
        remise_label = f"-{remise_pct:g} %"
        if prix_tarif_ht is None and matched_prod and matched_prod.get("prix_ht") is not None:
            prix_tarif_ht = round(float(matched_prod["prix_ht"]), 2)
        if prix_tarif_ht is not None:
            prix_net_ht = round(prix_tarif_ht * (1.0 - remise_pct / 100.0), 2)
        else:
            warning_msg = f"Prix tarif introuvable pour {brand} / {designation} ({remise_label})"
    else:
        warning_msg = f"Tarif/remise non reconnu pour {brand} / {designation}"

    famille = classify_plaquette_family(type_label, f"{designation} {conditionnement}")
    return (
        {
            "famille": famille,
            "type_label": type_label,
            "marque": brand,
            "reference": ref_out,
            "designation": designation,
            "conditionnement": conditionnement,
            "prix_ht": prix_tarif_ht,
            "remise_client_pct": remise_pct,
            "remise_label": remise_label,
            "prix_propose_ht": prix_net_ht,
            "price_note": price_note,
            "quantite": 1.0,
            "total_ligne_ht": prix_net_ht,
            "photo_path": photo_path,
            "secondary_photo_path": secondary_photo_path,
            "secondary_height_ratio": secondary_height_ratio,
            "ft_path": matched_prod.get("ft_path") if matched_prod else None,
        },
        warning_msg,
    )


def generate_proposal_from_excel(
    excel_path: Path,
    *,
    client_name: str,
    commercial_root: Path = DEFAULT_COMMERCIAL_DIR,
    proposal_title: str = "Offre Commerciale Illustrée",
    client_contact: str = "",
    layout: str = "plaquette",
    target_pages: int = 4,
    output_dir: Optional[Path] = None,
    output_stem: Optional[str] = None,
    conditions: Optional[Sequence[str]] = None,
    issue_date: Optional[datetime] = None,
) -> dict[str, Any]:
    """Build a branded HTML + PDF proposal directly from a client product list Excel."""
    import openpyxl

    root = Path(commercial_root)
    index_file = root / INDEX_FILENAME
    index_data = (
        json.loads(index_file.read_text(encoding="utf-8"))
        if index_file.exists()
        else index_commercial_resources(root)
    )
    index_products = list(index_data.get("products") or [])

    wb = openpyxl.load_workbook(excel_path, data_only=True)
    ws = wb.active
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    wb.close()

    header_row_idx = 0
    for i, r in enumerate(rows[:10]):
        joined = _fold(" ".join(str(x or "") for x in r))
        if "marque" in joined and ("produit" in joined or "prix" in joined):
            header_row_idx = i
            break

    products: list[dict[str, Any]] = []
    warnings: list[str] = []

    for r in rows[header_row_idx + 1 :]:
        if not r or all(x is None or str(x).strip() == "" for x in r[:7]):
            continue
        type_lbl = str(r[0] or "").strip() if len(r) > 0 else ""
        raw_brand = str(r[1] or "").strip() if len(r) > 1 else ""
        raw_prod = str(r[2] or "").strip() if len(r) > 2 else ""
        raw_detail = str(r[3] or "").strip() if len(r) > 3 else ""
        raw_tarif = r[5] if len(r) > 5 else None
        raw_net = r[6] if len(r) > 6 else None

        if not raw_prod and not raw_detail:
            continue

        explicit_tarif: Optional[float] = None
        if isinstance(raw_tarif, (int, float)) and float(raw_tarif) > 0:
            explicit_tarif = round(float(raw_tarif), 2)

        mode, val = _parse_excel_price_or_discount(raw_net)
        item, warn = _resolve_excel_line_against_index(
            type_label=type_lbl,
            raw_brand=raw_brand,
            raw_prod=raw_prod,
            raw_detail=raw_detail,
            explicit_tarif=explicit_tarif,
            mode=mode,
            value=val,
            index_products=index_products,
            commercial_root=root,
        )
        products.append(item)
        if warn:
            warnings.append(warn)

    logo_path = _resolve_logo_path(root, index_data)
    now = issue_date or datetime.now()

    if layout == "plaquette":
        html_content = render_plaquette_html(
            client_name=client_name,
            proposal_title=proposal_title,
            products=products,
            commercial_root=root,
            logo_path=logo_path,
            client_contact=client_contact,
            conditions=conditions,
            target_pages=target_pages,
            issue_date=now,
        )
    else:
        html_content = render_proposal_html(
            client_name=client_name,
            proposal_title=proposal_title,
            products=products,
            commercial_root=root,
            logo_path=logo_path,
            client_contact=client_contact,
            conditions=conditions,
            issue_date=now,
        )

    dest_dir = output_dir or (root / "05_propositions_clients" / _slugify(client_name))
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem = output_stem or f"Offre_{_slugify(client_name)}_{now.strftime('%Y-%m-%d')}"
    html_path = dest_dir / f"{stem}.html"
    pdf_path = dest_dir / f"{stem}.pdf"
    html_path.write_text(html_content, encoding="utf-8")

    pdf_engine = "reportlab"
    if layout == "plaquette":
        _render_plaquette_pdf_reportlab(
            pdf_path=pdf_path,
            client_name=client_name,
            proposal_title=proposal_title,
            products=products,
            commercial_root=root,
            logo_path=logo_path,
            client_contact=client_contact,
            conditions=conditions,
            target_pages=target_pages,
            issue_date=now,
        )
    else:
        _render_pdf_reportlab(
            pdf_path=pdf_path,
            client_name=client_name,
            proposal_title=proposal_title,
            products=products,
            commercial_root=root,
            logo_path=logo_path,
            client_contact=client_contact,
            conditions=conditions,
            issue_date=now,
        )

    with_photo = sum(1 for p in products if p.get("photo_path"))
    missing_photos = [f"{p['marque']} — {p['designation']}" for p in products if not p.get("photo_path")]
    unresolved_prices = [f"{p['marque']} — {p['designation']}" for p in products if p.get("prix_propose_ht") is None]

    return {
        "client_name": client_name,
        "layout": layout,
        "products_count": len(products),
        "with_photo": with_photo,
        "photo_coverage": f"{with_photo} / {len(products)}",
        "missing_photos": missing_photos,
        "unresolved_prices": unresolved_prices,
        "warnings": warnings,
        "html_path": str(html_path),
        "pdf_path": str(pdf_path),
        "pdf_engine": pdf_engine,
        "logo_used": str(logo_path) if logo_path else "inline_svg_apd",
        "products": products,
    }


def generate_client_proposal(
    *,
    client_name: str,
    commercial_root: Path = DEFAULT_COMMERCIAL_DIR,
    references: Optional[Sequence[str]] = None,
    brand_filter: Optional[str] = None,
    proposal_title: str = "Proposition Tarifaire",
    client_contact: str = "",
    extra_discount_pct: float = 0.0,
    brand_rules: Optional[Mapping[str, Any]] = None,
    quantities: Optional[Mapping[str, float]] = None,
    conditions: Optional[Sequence[str]] = None,
    layout: str = "table",
    output_dir: Optional[Path] = None,
    issue_date: Optional[datetime] = None,
) -> dict[str, Any]:
    """Generate branded APD client proposal as HTML + PDF."""
    root = Path(commercial_root)
    index_file = root / INDEX_FILENAME
    if index_file.exists():
        index_data = json.loads(index_file.read_text(encoding="utf-8"))
    else:
        index_data = index_commercial_resources(root)

    products = _select_products(
        index_data,
        references=references,
        brand_filter=brand_filter,
        extra_discount_pct=extra_discount_pct,
        brand_rules=brand_rules,
        quantities=quantities,
    )
    logo_path = _resolve_logo_path(root, index_data)
    now = issue_date or datetime.now()

    if layout == "plaquette":
        html_content = render_plaquette_html(
            client_name=client_name,
            proposal_title=proposal_title,
            products=products,
            commercial_root=root,
            logo_path=logo_path,
            client_contact=client_contact,
            conditions=conditions,
            target_pages=target_pages,
            issue_date=now,
        )
    else:
        html_content = render_proposal_html(
            client_name=client_name,
            proposal_title=proposal_title,
            products=products,
            commercial_root=root,
            logo_path=logo_path,
            client_contact=client_contact,
            conditions=conditions,
            issue_date=now,
        )

    dest_dir = output_dir or (root / "05_propositions_clients")
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem = f"Proposition_{_slugify(client_name)}_{now.strftime('%Y-%m-%d')}"
    html_path = dest_dir / f"{stem}.html"
    pdf_path = dest_dir / f"{stem}.pdf"

    html_path.write_text(html_content, encoding="utf-8")

    pdf_engine = "reportlab"
    if layout == "plaquette":
        _render_plaquette_pdf_reportlab(
            pdf_path=pdf_path,
            client_name=client_name,
            proposal_title=proposal_title,
            products=products,
            commercial_root=root,
            logo_path=logo_path,
            client_contact=client_contact,
            conditions=conditions,
            target_pages=target_pages,
            issue_date=now,
        )
    else:
        try:
            import weasyprint  # type: ignore[import-untyped]

            weasyprint.HTML(string=html_content, base_url=str(root)).write_pdf(str(pdf_path))
            pdf_engine = "weasyprint"
        except Exception:
            _render_pdf_reportlab(
                pdf_path=pdf_path,
                client_name=client_name,
                proposal_title=proposal_title,
                products=products,
                commercial_root=root,
                logo_path=logo_path,
                client_contact=client_contact,
                conditions=conditions,
                issue_date=now,
            )

    total_ht = round(
        sum(float(p["total_ligne_ht"]) for p in products if p.get("total_ligne_ht") is not None),
        2,
    )
    return {
        "client_name": client_name,
        "products_count": len(products),
        "total_ht": total_ht,
        "html_path": str(html_path),
        "pdf_path": str(pdf_path),
        "pdf_engine": pdf_engine,
        "logo_used": str(logo_path) if logo_path else "inline_svg_apd",
    }


def generate_proposal_from_profile(
    profile_path: Path,
    *,
    commercial_root: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    issue_date: Optional[datetime] = None,
) -> dict[str, Any]:
    """Load a client YAML selection profile (e.g. selection_clinic_auto.yaml) and generate HTML+PDF."""
    cfg = yaml.safe_load(Path(profile_path).read_text(encoding="utf-8")) or {}
    if not isinstance(cfg, dict) or not cfg.get("client_name"):
        raise ValueError(f"Profil client YAML invalide : {profile_path}")

    items = list(cfg.get("selected_items") or [])
    refs = [str(it["reference"]).strip() for it in items if isinstance(it, Mapping) and it.get("reference")]
    quantities = {
        str(it["reference"]).strip(): float(it.get("quantite", 1))
        for it in items
        if isinstance(it, Mapping) and it.get("reference")
    }
    root = commercial_root or Path(cfg.get("commercial_root") or DEFAULT_COMMERCIAL_DIR)
    out = output_dir or Path(profile_path).parent

    return generate_client_proposal(
        client_name=str(cfg["client_name"]),
        commercial_root=root,
        references=refs or None,
        brand_filter=cfg.get("brand_filter"),
        proposal_title=str(cfg.get("proposal_title") or "Proposition Tarifaire"),
        client_contact=str(cfg.get("client_contact") or ""),
        brand_rules=cfg.get("brand_rules"),
        quantities=quantities,
        conditions=cfg.get("conditions"),
        output_dir=out,
        issue_date=issue_date,
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, default=None, help="Chemin d'un profil YAML client.")
    parser.add_argument("--from-excel", type=Path, default=None, help="Excel liste produits client.")
    parser.add_argument("--layout", choices=("table", "plaquette"), default="table", help="Mise en page (table | plaquette).")
    parser.add_argument("--pages", type=int, default=4, help="Nombre de pages cible en mode plaquette (défaut: 4).")
    parser.add_argument("--client", default="", help="Nom du client destinataire.")
    parser.add_argument("--contact", default="", help="Contact client (optionnel).")
    parser.add_argument("--title", default="Proposition Tarifaire", help="Titre du document.")
    parser.add_argument("--refs", default="", help="Références séparées par virgule (vide = toutes).")
    parser.add_argument("--brand", default="", help="Filtre marque optionnel.")
    parser.add_argument("--discount", type=float, default=0.0, help="Remise client additionnelle (%).")
    parser.add_argument("--root", type=Path, default=DEFAULT_COMMERCIAL_DIR, help="Dossier APD_COMMERCIAL_DIR.")
    parser.add_argument("--output-dir", type=Path, default=None, help="Dossier de sortie.")
    parser.add_argument("--output-stem", default=None, help="Nom de fichier sans extension.")
    args = parser.parse_args(argv)

    if args.from_excel:
        if not args.client:
            parser.error("--client est requis avec --from-excel.")
        result = generate_proposal_from_excel(
            args.from_excel,
            client_name=args.client,
            commercial_root=args.root,
            proposal_title=args.title,
            client_contact=args.contact,
            layout=args.layout,
            target_pages=args.pages,
            output_dir=args.output_dir,
            output_stem=args.output_stem,
        )
    elif args.profile:
        result = generate_proposal_from_profile(
            args.profile,
            commercial_root=args.root,
            output_dir=args.output_dir,
        )
    else:
        if not args.client:
            parser.error("--client est requis si --profile ou --from-excel n'est pas fourni.")
        refs = [r.strip() for r in args.refs.split(",") if r.strip()] if args.refs else None
        result = generate_client_proposal(
            client_name=args.client,
            commercial_root=args.root,
            references=refs,
            brand_filter=args.brand or None,
            proposal_title=args.title,
            client_contact=args.contact,
            extra_discount_pct=args.discount,
            layout=args.layout,
            output_dir=args.output_dir,
        )
    out_summary = {k: v for k, v in result.items() if k != "products"}
    print(json.dumps(out_summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
