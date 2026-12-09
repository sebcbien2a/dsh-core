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
    parser.add_argument("--client", default="", help="Nom du client destinataire.")
    parser.add_argument("--contact", default="", help="Contact client (optionnel).")
    parser.add_argument("--title", default="Proposition Tarifaire", help="Titre du document.")
    parser.add_argument("--refs", default="", help="Références séparées par virgule (vide = toutes).")
    parser.add_argument("--brand", default="", help="Filtre marque optionnel.")
    parser.add_argument("--discount", type=float, default=0.0, help="Remise client additionnelle (%).")
    parser.add_argument("--root", type=Path, default=DEFAULT_COMMERCIAL_DIR, help="Dossier APD_COMMERCIAL_DIR.")
    parser.add_argument("--output-dir", type=Path, default=None, help="Dossier de sortie.")
    args = parser.parse_args(argv)

    if args.profile:
        result = generate_proposal_from_profile(
            args.profile,
            commercial_root=args.root,
            output_dir=args.output_dir,
        )
    else:
        if not args.client:
            parser.error("--client est requis si --profile n'est pas fourni.")
        refs = [r.strip() for r in args.refs.split(",") if r.strip()] if args.refs else None
        result = generate_client_proposal(
            client_name=args.client,
            commercial_root=args.root,
            references=refs,
            brand_filter=args.brand or None,
            proposal_title=args.title,
            client_contact=args.contact,
            extra_discount_pct=args.discount,
            output_dir=args.output_dir,
        )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
