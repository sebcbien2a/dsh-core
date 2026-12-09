"""Unit tests for the unified Obsidian commercial indexer & APD client proposal generator."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import openpyxl
from PIL import Image

from scripts.commercial_indexer import INDEX_FILENAME, index_commercial_resources
from scripts.generate_client_proposal import (
    generate_client_proposal,
    generate_proposal_from_excel,
    generate_proposal_from_profile,
)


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
    assert nv300["marque"] == "Novol / Spectral"
    assert nv300["prix_net_ht"] == 20.4
    assert nv300["photo_path"] == "04_photos_plv_branding/photos_produits/novol_NV-300_packshot.png"
    assert nv300["ft_path"] == "03_catalogues_ft_fds/FT_NV-300.pdf"


def test_commercial_indexer_excludes_commissions_and_encours_black_and_indexes_pdfs(tmp_path: Path):
    root = _build_synthetic_commercial_tree(tmp_path / "commercial")

    # Add strictly excluded confidential directories with Excel files
    for excl in ("06_tableaux_commissions", "07_tableaux_encours_clients_black"):
        (root / excl).mkdir(parents=True, exist_ok=True)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Référence", "Désignation", "Prix HT"])
        ws.append([f"SECRET-{excl}", "Donnée confidentielle", 999.0])
        wb.save(root / excl / "confidentiel.xlsx")

    # Add supplier PDF catalogue inside 01_tarifs_fournisseurs/Paintcar/
    (root / "01_tarifs_fournisseurs/Paintcar/Catalogue_Paintcar_2026.pdf").write_bytes(
        b"%PDF-1.4\n%synthetic catalogue\n"
    )

    index = index_commercial_resources(root)
    refs = {p["reference"] for p in index["products"]}
    assert not any(r.startswith("SECRET-") for r in refs)
    assert any("06_tableaux_commissions" in msg for msg in index["files_ignored"])
    assert any("07_tableaux_encours_clients_black" in msg for msg in index["files_ignored"])
    assert any(
        c["path"] == "01_tarifs_fournisseurs/Paintcar/Catalogue_Paintcar_2026.pdf"
        for c in index["catalogues_pdf"]
    )


def test_generate_proposal_from_yaml_profile_with_brand_rules(tmp_path: Path):
    root = _build_synthetic_commercial_tree(tmp_path / "commercial")
    # Add a Starchem product in 01_tarifs_fournisseurs/starchem/
    (root / "01_tarifs_fournisseurs/starchem").mkdir(parents=True, exist_ok=True)
    (root / "01_tarifs_fournisseurs/starchem/tarif_starchem.csv").write_text(
        "Ref;Designation;Prix HT\nST-10;Tampons Essuyage;12,00\n",
        encoding="utf-8",
    )

    profile = root / "05_propositions_clients/Carrosserie_Clinic_Auto/selection_clinic_auto.yaml"
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text(
        "client_name: Carrosserie Clinic Auto\n"
        "proposal_title: Proposition Clinic Auto\n"
        "brand_rules:\n"
        "  Paintcar: {mode: discount, discount_pct: 50}\n"
        "  Novol / Spectral: {mode: discount, discount_pct: 30}\n"
        "  Starchem: {mode: net, discount_pct: 0, label: 'Prix Net'}\n"
        "selected_items:\n"
        "  - {reference: PC-100, quantite: 1}\n"
        "  - {reference: NV-300, quantite: 1}\n"
        "  - {reference: ST-10, quantite: 2}\n",
        encoding="utf-8",
    )

    res = generate_proposal_from_profile(
        profile, commercial_root=root, issue_date=datetime(2026, 12, 9)
    )
    assert res["products_count"] == 3
    # PC-100: 85 * 0.5 = 42.50 | NV-300: 24 * 0.7 = 16.80 | ST-10: 12 * 2 = 24.00 => 83.30
    assert res["total_ht"] == 83.3
    html_text = Path(res["html_path"]).read_text(encoding="utf-8")
    assert "-50 %" in html_text
    assert "-30 %" in html_text
    assert "Prix Net" in html_text
    assert Path(res["pdf_path"]).read_bytes().startswith(b"%PDF-")


def test_generate_proposal_from_excel_plaquette_mode(tmp_path: Path):
    root = _build_synthetic_commercial_tree(tmp_path / "commercial")
    # Add Paintcar 3301001 in supplier tariff + Q-Refinish 40-444 photo
    wb_t = openpyxl.Workbook()
    ws_t = wb_t.active
    ws_t.append(["Référence", "Désignation", "Conditionnement", "Prix HT"])
    ws_t.append(["3301001", "Masilla GLOBAL SOFT", "1,3 Kg", 20.86])
    wb_t.save(root / "01_tarifs_fournisseurs/Paintcar/tarif_global.xlsx")
    _make_synthetic_png(
        root / "04_photos_plv_branding/photos_produits/Qrefinish/40-444_High_Build_Primer_Kit.png",
        (0, 120, 200),
    )
    index_commercial_resources(root)

    # Synthetic client Excel mirroring Clinic Auto layout
    xl = root / "02_tarif_client_maitre/clinicauto_liste.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["TYPE", "MARQUE", "Produit", "Detail", None, "PRIX TARIF", "Prix net proposé"])
    ws.append(["APPRET", None, "GARNISSANT 444", "KIT appret et durcisseur", None, None, 62])
    ws.append(["MASTIC", "PAINTCAR", "GLOBAL SOFT EN 1,3 KG", None, None, None, -0.5])
    wb.save(xl)

    res = generate_proposal_from_excel(
        xl,
        client_name="Carrosserie Clinic Auto (Chollet)",
        commercial_root=root,
        layout="plaquette",
        output_stem="Offre_Test_v1",
        issue_date=datetime(2026, 12, 9),
    )
    assert res["products_count"] == 2
    assert res["unresolved_prices"] == []
    by_ref = {p["reference"]: p for p in res["products"]}
    assert by_ref["Q 40-444"]["marque"] == "Qrefinish"
    assert by_ref["Q 40-444"]["prix_propose_ht"] == 62.0
    assert by_ref["Q 40-444"]["remise_label"] == "PRIX NET"
    assert by_ref["3301001"]["prix_ht"] == 20.86
    assert by_ref["3301001"]["prix_propose_ht"] == 10.43
    assert by_ref["3301001"]["remise_label"] == "-50 %"

    html_text = Path(res["html_path"]).read_text(encoding="utf-8")
    assert "Carrosserie Clinic Auto (Chollet)" in html_text
    assert "Apprêts &amp; Vernis" in html_text
    assert "Mastic, Dégraissant &amp; Colle" in html_text
    assert "Page 1 / 2" in html_text
    assert Path(res["pdf_path"]).read_bytes().startswith(b"%PDF-")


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
