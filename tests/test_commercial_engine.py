"""Unit tests for the unified Obsidian commercial indexer & APD client proposal generator."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import openpyxl
from PIL import Image

from scripts.commercial_indexer import INDEX_FILENAME, index_commercial_resources
from scripts.generate_client_proposal import generate_client_proposal


def _make_synthetic_png(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (120, 120), color=color)
    img.save(path, format="PNG")
    return path


def _build_synthetic_commercial_tree(root: Path) -> Path:
    # Full folder tree matching A:\obsidian\dsh-vault\08-ressources\commercial
    for rel in (
        "01_tarifs_fournisseurs/Paintcar",
        "01_tarifs_fournisseurs/Novol",
        "02_tarif_client_maitre",
        "03_catalogues_ft_fds",
        "04_photos_plv_branding/logos_APD",
        "04_photos_plv_branding/photos_produits",
        "04_photos_plv_branding/plv_modeles",
        "05_propositions_clients/_templates",
    ):
        (root / rel).mkdir(parents=True, exist_ok=True)

    # 1. Supplier Excel tariff (Paintcar)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Référence", "Désignation", "Conditionnement", "Prix Public HT", "Remise %"])
    ws.append(["PC-100", "Vernis HS Ultra Brillant", "Bidon 5L", 85.00, 20])
    ws.append(["PC-200", "Durcisseur Rapide HS", "Bidon 2,5L", "42,50 €", "10 %"])
    wb.save(root / "01_tarifs_fournisseurs/Paintcar/tarif_paintcar_2026.xlsx")

    # 2. Supplier CSV tariff (Novol)
    (root / "01_tarifs_fournisseurs/Novol/tarif_novol.csv").write_text(
        "Ref;Designation;Conditionnement;Prix HT;Remise\n"
        "NV-300;Mastic Fibre Verre;Pot 1.8kg;24,00;15\n",
        encoding="utf-8",
    )

    # 3. Client master tariff overriding PC-100 net price
    wb_m = openpyxl.Workbook()
    ws_m = wb_m.active
    ws_m.append(["Code", "Marque", "Libellé", "Cond", "Prix HT", "Remise %", "Prix Net HT"])
    ws_m.append(["PC-100", "Paintcar", "Vernis HS Ultra Brillant (Tarif Maître)", "Bidon 5L", 85.00, 25, 63.75])
    wb_m.save(root / "02_tarif_client_maitre/tarif_maitre_apd.xlsx")

    # 4. Synthetic logo + product photos + FT/FDS docs
    _make_synthetic_png(root / "04_photos_plv_branding/logos_APD/logo_apd.png", (15, 42, 74))
    _make_synthetic_png(root / "04_photos_plv_branding/photos_produits/PC-100.png", (0, 136, 184))
    _make_synthetic_png(root / "04_photos_plv_branding/photos_produits/novol_NV-300_packshot.png", (200, 60, 40))

    (root / "03_catalogues_ft_fds/FT_PC-100_Vernis.pdf").write_bytes(b"%PDF-1.4\n%synthetic FT\n")
    (root / "03_catalogues_ft_fds/FDS_PC-100_Vernis.pdf").write_bytes(b"%PDF-1.4\n%synthetic FDS\n")
    (root / "03_catalogues_ft_fds/FT_NV-300.pdf").write_bytes(b"%PDF-1.4\n%synthetic FT Novol\n")
    return root


def test_commercial_indexer_scans_excel_csv_photos_and_ft(tmp_path: Path):
    root = _build_synthetic_commercial_tree(tmp_path / "commercial")
    index = index_commercial_resources(root)

    index_file = root / INDEX_FILENAME
    assert index_file.exists()
    persisted = json.loads(index_file.read_text(encoding="utf-8"))
    assert persisted["stats"]["total_products"] == 3
    assert persisted["stats"]["with_photo"] == 2
    assert persisted["stats"]["with_ft"] == 2
    assert persisted["stats"]["with_fds"] == 1
    assert persisted["stats"]["logos_found"] == 1

    by_ref = {p["reference"]: p for p in persisted["products"]}
    # Client master tariff takes precedence over supplier tariff for PC-100
    pc100 = by_ref["PC-100"]
    assert pc100["source_tier"] == "tarif_client_maitre"
    assert pc100["prix_ht"] == 85.0
    assert pc100["remise_pct"] == 25.0
    assert pc100["prix_net_ht"] == 63.75
    assert pc100["photo_path"] == "04_photos_plv_branding/photos_produits/PC-100.png"
    assert pc100["ft_path"] == "03_catalogues_ft_fds/FT_PC-100_Vernis.pdf"
    assert pc100["fds_path"] == "03_catalogues_ft_fds/FDS_PC-100_Vernis.pdf"

    # French decimal comma + percent parsed cleanly
    pc200 = by_ref["PC-200"]
    assert pc200["marque"] == "Paintcar"
    assert pc200["prix_ht"] == 42.5
    assert pc200["remise_pct"] == 10.0
    assert pc200["prix_net_ht"] == 38.25

    # CSV Novol product + matched photo & FT
    nv300 = by_ref["NV-300"]
    assert nv300["marque"] == "Novol"
    assert nv300["prix_net_ht"] == 20.4
    assert nv300["photo_path"] == "04_photos_plv_branding/photos_produits/novol_NV-300_packshot.png"
    assert nv300["ft_path"] == "03_catalogues_ft_fds/FT_NV-300.pdf"


def test_generate_client_proposal_produces_branded_html_and_valid_pdf(tmp_path: Path):
    root = _build_synthetic_commercial_tree(tmp_path / "commercial")
    result = generate_client_proposal(
        client_name="Carrosserie Martin SAS",
        client_contact="Jean Martin",
        commercial_root=root,
        references=["PC-100", "NV-300"],
        quantities={"PC-100": 4, "NV-300": 2},
        proposal_title="Offre Tarifaire Carrosserie",
        issue_date=datetime(2026, 12, 9),
    )

    assert result["products_count"] == 2
    # 4 * 63.75 + 2 * 20.40 = 255.00 + 40.80 = 295.80
    assert result["total_ht"] == 295.8
    assert result["logo_used"].endswith("logo_apd.png")

    html_path = Path(result["html_path"])
    pdf_path = Path(result["pdf_path"])
    assert html_path.exists()
    assert pdf_path.exists()
    assert html_path.parent == root / "05_propositions_clients"

    html_text = html_path.read_text(encoding="utf-8")
    assert "SAS ASSISTANCE PEINTURES DIFFUSION" in html_text
    assert "FR11810908392" in html_text
    assert "Carrosserie Martin SAS" in html_text
    assert "PC-100" in html_text
    assert "NV-300" in html_text
    assert "data:image/" in html_text  # Embedded logo & product thumbnails
    assert "Conditions Commerciales" in html_text

    pdf_bytes = pdf_path.read_bytes()
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 1500
