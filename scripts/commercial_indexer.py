"""Indexeur commercial unifié DSH-Core / Assistance Peintures Diffusion.

Scanne le dossier unifié Obsidian ``APD_COMMERCIAL_DIR`` (par défaut
``A:\\obsidian\\dsh-vault\\08-ressources\\commercial``) et maintient
``00_INDEX_COMMERCIAL.json`` contenant :
- référence, marque, désignation, conditionnement,
- prix public HT, remise %, prix net HT (depuis Excel/CSV),
- chemin photo produit (`04_photos_plv_branding/photos_produits`),
- chemin fiche technique / FDS (`03_catalogues_ft_fds`).

Usage::

    python scripts/commercial_indexer.py
    python scripts/commercial_indexer.py --root "A:\\obsidian\\dsh-vault\\08-ressources\\commercial"
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

from dotenv import load_dotenv

load_dotenv()

DEFAULT_COMMERCIAL_DIR = Path(
    os.getenv("APD_COMMERCIAL_DIR", r"A:\obsidian\dsh-vault\08-ressources\commercial")
)
INDEX_FILENAME = "00_INDEX_COMMERCIAL.json"

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".svg"}
DOC_EXTENSIONS = {".pdf", ".md", ".txt", ".docx"}
SPREADSHEET_EXTENSIONS = {".xlsx", ".xlsm", ".csv"}

# Column synonym detection (accent-folded lowercase)
_COL_ALIASES: dict[str, tuple[str, ...]] = {
    "reference": (
        "reference",
        "ref",
        "ref.",
        "code",
        "code article",
        "code produit",
        "sku",
        "article",
        "art",
        "n article",
    ),
    "marque": ("marque", "fournisseur", "brand", "fabricant", "gamme"),
    "designation": (
        "designation",
        "libelle",
        "produit",
        "description",
        "intitule",
        "nom",
        "nom produit",
    ),
    "conditionnement": ("conditionnement", "cond", "unite", "format", "colisage", "contenance"),
    "prix_ht": (
        "prix ht",
        "prix public ht",
        "prix public",
        "tarif ht",
        "tarif",
        "pu ht",
        "prix unitaire ht",
        "prix unitaire",
        "prix",
    ),
    "remise_pct": ("remise", "remise %", "remise pct", "tx remise", "taux remise", "discount"),
    "prix_net_ht": ("prix net ht", "prix net", "net ht", "pu net ht", "tarif net"),
}


def _fold(text: Any) -> str:
    raw = str(text or "").strip().lower()
    normalized = unicodedata.normalize("NFKD", raw)
    no_accents = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", no_accents).strip()


def _norm_token(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _fold(text))


def _parse_number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    cleaned = str(value).strip()
    if not cleaned:
        return None
    cleaned = cleaned.replace("\u00a0", "").replace(" ", "").replace("€", "").replace("%", "")
    # Handle European thousands/decimal format (e.g. "1.250,50" -> "1250.50")
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _match_header_map(row_values: list[Any]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx, cell in enumerate(row_values):
        folded = _fold(cell)
        if not folded:
            continue
        for canonical, aliases in _COL_ALIASES.items():
            if canonical in mapping:
                continue
            if folded in aliases:
                mapping[canonical] = idx
    return mapping


def _iter_spreadsheet_rows(file_path: Path) -> Iterable[list[Any]]:
    ext = file_path.suffix.lower()
    if ext == ".csv":
        text = file_path.read_text(encoding="utf-8-sig", errors="replace")
        sample = text[:2048]
        delimiter = ";" if sample.count(";") >= sample.count(",") else ","
        reader = csv.reader(text.splitlines(), delimiter=delimiter)
        for row in reader:
            yield list(row)
        return

    import openpyxl

    wb = openpyxl.load_workbook(file_path, data_only=True, read_only=True)
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                yield list(row)
    finally:
        wb.close()


def _extract_products_from_file(
    file_path: Path,
    *,
    default_brand: str,
    source_tier: str,
    commercial_root: Path,
) -> list[dict[str, Any]]:
    rows = list(_iter_spreadsheet_rows(file_path))
    header_idx: Optional[int] = None
    col_map: dict[str, int] = {}

    for idx, row in enumerate(rows[:25]):
        candidate = _match_header_map(row)
        if "reference" in candidate and (
            "designation" in candidate or "prix_ht" in candidate or "prix_net_ht" in candidate
        ):
            header_idx = idx
            col_map = candidate
            break

    if header_idx is None:
        return []

    rel_source = str(file_path.relative_to(commercial_root)).replace("\\", "/")
    products: list[dict[str, Any]] = []

    for row in rows[header_idx + 1 :]:
        if not row or all(cell is None or str(cell).strip() == "" for cell in row):
            continue

        def _get(key: str) -> Any:
            col = col_map.get(key)
            if col is None or col >= len(row):
                return None
            return row[col]

        ref = str(_get("reference") or "").strip()
        if not ref:
            continue

        marque = str(_get("marque") or default_brand).strip() or "Autres"
        designation = str(_get("designation") or "").strip()
        conditionnement = str(_get("conditionnement") or "").strip()

        prix_ht = _parse_number(_get("prix_ht"))
        remise_pct = _parse_number(_get("remise_pct"))
        prix_net_ht = _parse_number(_get("prix_net_ht"))

        # Normalize percentage stored as 0.15 in Excel -> 15.0
        if remise_pct is not None and 0.0 < remise_pct < 1.0:
            remise_pct = round(remise_pct * 100.0, 2)

        if prix_net_ht is None and prix_ht is not None:
            if remise_pct is not None:
                prix_net_ht = round(prix_ht * (1.0 - remise_pct / 100.0), 4)
            else:
                prix_net_ht = round(prix_ht, 4)
        elif prix_ht is None and prix_net_ht is not None:
            prix_ht = round(prix_net_ht, 4)

        products.append(
            {
                "reference": ref,
                "marque": marque,
                "designation": designation,
                "conditionnement": conditionnement,
                "prix_ht": round(prix_ht, 2) if prix_ht is not None else None,
                "remise_pct": round(remise_pct, 2) if remise_pct is not None else 0.0,
                "prix_net_ht": round(prix_net_ht, 2) if prix_net_ht is not None else None,
                "source_tarif": rel_source,
                "source_tier": source_tier,
                "photo_path": None,
                "ft_path": None,
                "fds_path": None,
            }
        )
    return products


def _collect_asset_index(base_dir: Path, extensions: set[str]) -> list[tuple[str, str, Path]]:
    assets: list[tuple[str, str, Path]] = []
    if not base_dir.exists():
        return assets
    for path in sorted(base_dir.rglob("*")):
        if path.is_file() and path.suffix.lower() in extensions:
            assets.append((_norm_token(path.stem), _fold(path.name), path))
    return assets


def _find_best_asset(
    reference: str,
    marque: str,
    assets: list[tuple[str, str, Path]],
    *,
    prefer_keyword: Optional[str] = None,
    avoid_keyword: Optional[str] = None,
) -> Optional[Path]:
    ref_tok = _norm_token(reference)
    if not ref_tok:
        return None
    brand_tok = _norm_token(marque)

    best_score = -1
    best_path: Optional[Path] = None

    for stem_tok, folded_name, path in assets:
        if avoid_keyword and avoid_keyword in folded_name:
            continue
        score = 0
        if stem_tok == ref_tok:
            score = 100
        elif ref_tok in stem_tok and len(ref_tok) >= 3:
            score = 70
            if brand_tok and brand_tok in stem_tok:
                score += 15
        else:
            continue

        if prefer_keyword and prefer_keyword in folded_name:
            score += 10
        if score > best_score:
            best_score = score
            best_path = path

    return best_path


def index_commercial_resources(
    commercial_root: Path = DEFAULT_COMMERCIAL_DIR,
    *,
    output_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Scan commercial folder tree and write ``00_INDEX_COMMERCIAL.json``."""
    root = Path(commercial_root)
    if not root.exists():
        raise FileNotFoundError(f"Dossier commercial introuvable : {root}")

    suppliers_dir = root / "01_tarifs_fournisseurs"
    master_dir = root / "02_tarif_client_maitre"
    docs_dir = root / "03_catalogues_ft_fds"
    photos_dir = root / "04_photos_plv_branding" / "photos_produits"
    logos_dir = root / "04_photos_plv_branding" / "logos_APD"

    photo_assets = _collect_asset_index(photos_dir, IMAGE_EXTENSIONS)
    doc_assets = _collect_asset_index(docs_dir, DOC_EXTENSIONS)
    logos = [
        str(p.relative_to(root)).replace("\\", "/")
        for _, _, p in _collect_asset_index(logos_dir, IMAGE_EXTENSIONS)
    ]

    merged: dict[tuple[str, str], dict[str, Any]] = {}

    # 1. Supplier tariffs (01_tarifs_fournisseurs/<Marque>/*)
    if suppliers_dir.exists():
        for file_path in sorted(suppliers_dir.rglob("*")):
            if not file_path.is_file() or file_path.suffix.lower() not in SPREADSHEET_EXTENSIONS:
                continue
            if file_path.name.startswith("~$"):
                continue
            rel_parts = file_path.relative_to(suppliers_dir).parts
            default_brand = rel_parts[0] if len(rel_parts) >= 2 else "Autres"
            for prod in _extract_products_from_file(
                file_path,
                default_brand=default_brand,
                source_tier="fournisseur",
                commercial_root=root,
            ):
                key = (_norm_token(prod["marque"]), _norm_token(prod["reference"]))
                merged[key] = prod

    # 2. Client master tariff overrides supplier tariffs when same (marque, ref)
    if master_dir.exists():
        for file_path in sorted(master_dir.rglob("*")):
            if not file_path.is_file() or file_path.suffix.lower() not in SPREADSHEET_EXTENSIONS:
                continue
            if file_path.name.startswith("~$"):
                continue
            for prod in _extract_products_from_file(
                file_path,
                default_brand="APD",
                source_tier="tarif_client_maitre",
                commercial_root=root,
            ):
                key = (_norm_token(prod["marque"]), _norm_token(prod["reference"]))
                merged[key] = prod

    products = sorted(
        merged.values(),
        key=lambda p: (_fold(p["marque"]), _fold(p["reference"])),
    )

    with_photo = 0
    with_ft = 0
    with_fds = 0
    for prod in products:
        photo = _find_best_asset(prod["reference"], prod["marque"], photo_assets)
        if photo is not None:
            prod["photo_path"] = str(photo.relative_to(root)).replace("\\", "/")
            with_photo += 1

        ft = _find_best_asset(
            prod["reference"],
            prod["marque"],
            doc_assets,
            prefer_keyword="ft",
            avoid_keyword="fds",
        )
        if ft is not None:
            prod["ft_path"] = str(ft.relative_to(root)).replace("\\", "/")
            with_ft += 1

        fds = _find_best_asset(
            prod["reference"],
            prod["marque"],
            doc_assets,
            prefer_keyword="fds",
        )
        if fds is not None and "fds" in _fold(fds.name):
            prod["fds_path"] = str(fds.relative_to(root)).replace("\\", "/")
            with_fds += 1

    payload = {
        "schema_version": "1.0",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "commercial_root": str(root),
        "stats": {
            "total_products": len(products),
            "with_photo": with_photo,
            "with_ft": with_ft,
            "with_fds": with_fds,
            "logos_found": len(logos),
        },
        "logos": logos,
        "products": products,
    }

    target = output_path or (root / INDEX_FILENAME)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_path, target)
    return payload


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_COMMERCIAL_DIR,
        help="Dossier commercial unifié (défaut: APD_COMMERCIAL_DIR).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Chemin du fichier JSON d'index (défaut: <root>/00_INDEX_COMMERCIAL.json).",
    )
    args = parser.parse_args(argv)
    index = index_commercial_resources(args.root, output_path=args.output)
    stats = index["stats"]
    print(
        f"Index commercial généré : {args.output or (args.root / INDEX_FILENAME)} "
        f"({stats['total_products']} produits, {stats['with_photo']} photos, {stats['with_ft']} FT)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
