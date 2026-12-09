"""Offline unit tests for supplier catalog parsers (Paintcar & Spectral) and web manifest indexing."""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from scripts.commercial_indexer import index_commercial_resources
from scripts.scrape_supplier_catalogs import (
    extract_paintcar_ft_pdfs,
    extract_paintcar_references,
    extract_spectral_products,
    parse_paintcar_store_product,
    parse_spectral_bookmarks,
    parse_spectral_search_pages,
)


def test_paintcar_store_product_parser_extracts_refs_photo_and_ft_pdf():
    sample_item = {
        "id": 5291,
        "name": "EFFICUT",
        "slug": "efficut",
        "sku": "",
        "permalink": "https://paint-car.com/fr/productos/abrasifs/efficut/",
        "categories": [{"name": "Abrasifs"}],
        "short_description": "<p>Disques Abrasifs Céramiques</p>",
        "description": (
            "<p>Abrasif céramique haute performance.</p>"
            "<p><strong>Cod. 3308330</strong> - P40<br>"
            "<strong>Cod. 3308331</strong> - P60</p>"
        ),
        "images": [
            {"src": "https://paint-car.com/wp-content/uploads/ENVASE_EFFICUT_FRONTAL.jpg"}
        ],
    }
    sample_html = """
    <html><body>
      <a href="https://paint-car.com/wp-content/uploads/PaintCar_Catalogo_2025_IB_baja-1.pdf">Catalogue</a>
      <a href="https://paint-car.com/wp-content/uploads/FT/PAINTCAR/FT_EFFICUT_ES.pdf">FT ES</a>
      <a href="https://paint-car.com/wp-content/uploads/FT/PAINTCAR/FT_EFFICUT_FR.pdf">FT FR</a>
    </body></html>
    """

    parsed = parse_paintcar_store_product(sample_item, product_page_html=sample_html)
    assert parsed["brand"] == "Paintcar"
    assert parsed["name"] == "EFFICUT"
    assert parsed["category"] == "Abrasifs"
    assert parsed["references"] == ["3308330", "3308331"]
    assert parsed["reference"] == "3308330"
    assert parsed["photo_url"].endswith("ENVASE_EFFICUT_FRONTAL.jpg")
    # Generic site-wide catalog excluded; French FT prioritized first
    assert parsed["ft_url"].endswith("FT_EFFICUT_FR.pdf")
    assert all("PaintCar_Catalogo_2025" not in u for u in parsed["ft_urls"])


def test_extract_paintcar_references_and_ft_pdfs_edge_cases():
    refs = extract_paintcar_references("Mastic réf. 3301001 et code 3301025", sku="PC-SKU")
    assert refs[0] == "PC-SKU"
    assert "3301001" in refs
    assert "3301025" in refs

    pdfs = extract_paintcar_ft_pdfs(
        '<a href="/wp-content/uploads/FT/FT_TEST_FR.pdf">FT</a>',
        page_url="https://paint-car.com/fr/productos/test/",
    )
    assert pdfs == ["https://paint-car.com/wp-content/uploads/FT/FT_TEST_FR.pdf"]


def test_spectral_flipbuilder_parsers_extract_chapters_products_and_article_codes():
    bm_js = (
        'var ols=[{caption:"VERNIS",page:"2",url:"",level:"1",children:[]},'
        '{caption:"PRIMAIRES",page:"3",url:"",level:"1",children:[]}];'
    )
    sc_js = (
        'var textForPages = ['
        '"DISCOVER SPECTRAL",'
        '"VERNIS SPECTRAL KLAR 565 VHS VERNIS INCOLORE ACRYLIQUE - prêt au polissage après 15 min. '
        'Pour plus d’informations concernant l’utilisation veuillez consulter la Fiche Technique.",'
        '"PRIMAIRES SPECTRAL UNDER 335 PRIMAIRE ACRYLIQUE MULTIFONCTION - excellente isolation.",'
        '"TABLEAU DES QUANTITÉS VERNIS ARTICLE NO 91403 1,0 l 6 KLAR 565-00 91074 5,0 l 4 '
        'PRIMAIRES 90888 1,0 l UNDER 335"'
        '];'
    )

    bookmarks = parse_spectral_bookmarks(bm_js)
    assert len(bookmarks) == 2
    pages = parse_spectral_search_pages(sc_js)
    assert len(pages) == 4

    products = extract_spectral_products(
        pages, bookmarks, base_url="https://digital.novol.info/spectral/fr/"
    )
    by_name = {p["name"]: p for p in products}
    assert "SPECTRAL KLAR 565 VHS" in by_name
    assert "SPECTRAL UNDER 335" in by_name

    klar = by_name["SPECTRAL KLAR 565 VHS"]
    assert klar["category"] == "VERNIS"
    assert klar["page"] == 2
    assert klar["photo_url"] == "https://digital.novol.info/spectral/fr/files/mobile/2.jpg"
    assert "prêt au polissage" in klar["short_description"]

    under = by_name["SPECTRAL UNDER 335"]
    assert under["category"] == "PRIMAIRES"
    assert "90888" in under["references"]


def test_commercial_indexer_enriches_products_from_web_catalog_manifests(tmp_path: Path):
    root = tmp_path / "commercial"
    for rel in (
        "01_tarifs_fournisseurs/Paintcar",
        "01_tarifs_fournisseurs/Novol_Spectral",
        "03_catalogues_ft_fds/Paintcar",
        "04_photos_plv_branding/photos_produits/Paintcar",
        "04_photos_plv_branding/photos_produits/Spectral",
    ):
        (root / rel).mkdir(parents=True, exist_ok=True)

    # Tariffs without matching filenames on disk
    (root / "01_tarifs_fournisseurs/Paintcar/tarif_pc.csv").write_text(
        "Ref;Designation;Prix HT\n3308330;Disques Efficut P40;25,00\n3301039;Masilla ELITIST WHITE;24,25\n",
        encoding="utf-8",
    )
    (root / "01_tarifs_fournisseurs/Novol_Spectral/tarif_sp.csv").write_text(
        "Ref;Designation;Prix HT\n91403;KLAR 565 vernis acrylique;39,90\n",
        encoding="utf-8",
    )

    # Create local photo & FT referenced by web manifests
    img_pc = root / "04_photos_plv_branding/photos_produits/Paintcar/efficut.jpg"
    Image.new("RGB", (40, 40), (10, 20, 30)).save(img_pc)
    img_el = root / "04_photos_plv_branding/photos_produits/Paintcar/elitist.jpg"
    Image.new("RGB", (40, 40), (30, 40, 50)).save(img_el)
    ft_pc = root / "03_catalogues_ft_fds/Paintcar/FT_EFFICUT_FR.pdf"
    ft_pc.write_bytes(b"%PDF-1.4\n%FT\n")
    img_sp = root / "04_photos_plv_branding/photos_produits/Spectral/spectral_p34_vernis.jpg"
    Image.new("RGB", (40, 40), (50, 60, 70)).save(img_sp)

    (root / "01_tarifs_fournisseurs/Paintcar/paintcar_web_catalog.json").write_text(
        json.dumps(
            {
                "brand": "Paintcar",
                "products": [
                    {
                        "brand": "Paintcar",
                        "name": "EFFICUT",
                        "slug": "efficut",
                        "reference": "3308330",
                        "references": ["3308330", "3308331"],
                        "photo_path": "04_photos_plv_branding/photos_produits/Paintcar/efficut.jpg",
                        "ft_path": "03_catalogues_ft_fds/Paintcar/FT_EFFICUT_FR.pdf",
                        "source_url": "https://paint-car.com/fr/productos/abrasifs/efficut/",
                    },
                    {
                        "brand": "Paintcar",
                        "name": "ELITIST WHITE",
                        "slug": "elitist-white",
                        "reference": "",
                        "references": [],
                        "photo_path": "04_photos_plv_branding/photos_produits/Paintcar/elitist.jpg",
                        "ft_path": None,
                        "source_url": "https://paint-car.com/fr/productos/mastics/elitist-white/",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    (root / "01_tarifs_fournisseurs/Novol_Spectral/spectral_web_catalog.json").write_text(
        json.dumps(
            {
                "brand": "Novol / Spectral",
                "products": [
                    {
                        "brand": "Novol / Spectral",
                        "name": "SPECTRAL KLAR 565 VHS",
                        "slug": "spectral-klar-565-vhs",
                        "reference": "91403",
                        "references": ["91403"],
                        "photo_path": "04_photos_plv_branding/photos_produits/Spectral/spectral_p34_vernis.jpg",
                        "ft_path": None,
                        "source_url": "https://digital.novol.info/spectral/fr/#p=34",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    idx = index_commercial_resources(root)
    by_ref = {p["reference"]: p for p in idx["products"]}

    # Exact ref match (Paintcar EFFICUT)
    assert by_ref["3308330"]["photo_path"] == "04_photos_plv_branding/photos_produits/Paintcar/efficut.jpg"
    assert by_ref["3308330"]["ft_path"] == "03_catalogues_ft_fds/Paintcar/FT_EFFICUT_FR.pdf"
    # Name-based match (Paintcar ELITIST WHITE without ref in web manifest)
    assert by_ref["3301039"]["photo_path"] == "04_photos_plv_branding/photos_produits/Paintcar/elitist.jpg"
    # Exact ref match (Spectral KLAR 565)
    assert by_ref["91403"]["photo_path"] == "04_photos_plv_branding/photos_produits/Spectral/spectral_p34_vernis.jpg"
    assert idx["stats"]["by_brand_detail"]["Paintcar"]["with_photo"] == 2
    assert idx["stats"]["by_brand_detail"]["Paintcar"]["with_ft"] == 1
    assert idx["stats"]["by_brand_detail"]["Novol / Spectral"]["with_photo"] == 1
