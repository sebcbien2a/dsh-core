"""Indexeur commercial unifié DSH-Core / Assistance Peintures Diffusion.

Scanne le dossier unifié Obsidian ``APD_COMMERCIAL_DIR`` (par défaut
``A:\\obsidian\\dsh-vault\\08-ressources\\commercial``) et maintient
``00_INDEX_COMMERCIAL.json`` contenant :
- produits extraits des tarifs ``.xlsx``, ``.xlsm``, ``.xls``, ``.xlsb``, ``.csv``,
- catalogues & fiches PDF rangés dans ``01_tarifs_fournisseurs\\``, ``03_catalogues_ft_fds\\``
  et ``04_photos_plv_branding\\``,
- chemins photos produits & logos APD,
- exclusion stricte de ``06_tableaux_commissions`` et ``07_tableaux_encours_clients_black``.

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
SPREADSHEET_EXTENSIONS = {".xlsx", ".xlsm", ".xls", ".xlsb", ".csv"}

# Strict business confidentiality exclusions (NEVER indexed in commercial catalog)
EXCLUDED_DIR_NAMES = {
    "06_tableaux_commissions",
    "07_tableaux_encours_clients_black",
    "08_rib_clients_fournisseurs",
}

# Canonical brand normalization
_BRAND_NORMALIZATION: tuple[tuple[str, str], ...] = (
    ("paintcar", "Paintcar"),
    ("indumix", "Indumix"),
    ("qrefinish", "Qrefinish"),
    ("q-refinish", "Qrefinish"),
    ("q refinish", "Qrefinish"),
    ("starchem", "Starchem"),
    ("novol", "Novol / Spectral"),
    ("spectral", "Novol / Spectral"),
    ("gerko", "Gerko"),
    ("sagola", "Sagola"),
    ("bosch", "Bosch"),
    ("bosh", "Bosch"),
    ("sia", "Sia"),
    ("siro", "Siro"),
    ("teklumin", "Teklumin"),
    ("interpaint", "Teklumin"),
    ("porphis", "Porphis"),
    ("finixa", "Finixa"),
)

# Column synonym detection (accent-folded lowercase)
_COL_ALIASES: dict[str, tuple[str, ...]] = {
    "reference": (
        "reference",
        "references",
        "ref",
        "ref.",
        "code",
        "code article",
        "code produit",
        "product code",
        "part-no.",
        "part-no",
        "part no",
        "sku",
        "article",
        "art",
        "n article",
    ),
    "marque": ("marque", "fournisseur", "brand", "fabricant", "gamme"),
    "designation": (
        "designation",
        "designations",
        "libelle",
        "produit",
        "product description",
        "omschrijving / description",
        "description",
        "intitule",
        "nom",
        "name",
        "nom produit",
    ),
    "conditionnement": (
        "conditionnement",
        "cond",
        "cdt",
        "unite",
        "unites / carton",
        "unit size",
        "pack size",
        "format",
        "colisage",
        "contenance",
        "pieces",
    ),
    "prix_ht": (
        "prix ht",
        "prix public ht",
        "prix public",
        "prix de vente",
        "prix unite",
        "tarif ht",
        "tarif",
        "pu ht",
        "prix unitaire ht",
        "prix unitaire",
        "prix",
        "price",
        "rpp 2025",
        "rpp 2026",
        "rpp",
        "pv ht",
    ),
    "remise_pct": ("remise", "remise %", "remise pct", "tx remise", "taux remise", "discount"),
    "prix_net_ht": (
        "prix net ht",
        "prix net",
        "prix de net",
        "net ht",
        "pu net ht",
        "tarif net",
        "netto",
    ),
}


def _fold(text: Any) -> str:
    raw = str(text or "").replace("\n", " ").replace("\r", " ").strip().lower()
    normalized = unicodedata.normalize("NFKD", raw)
    no_accents = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", no_accents).strip()


def _norm_token(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _fold(text))


def normalize_brand(raw: str, fallback: str = "Autres") -> str:
    folded = _fold(raw)
    if not folded:
        return fallback
    for needle, canonical in _BRAND_NORMALIZATION:
        if needle in folded:
            return canonical
    return raw.strip() or fallback


def is_excluded_path(path: Path, commercial_root: Path) -> bool:
    """Return True if path resides inside a strictly excluded confidential directory."""
    try:
        rel_parts = path.relative_to(commercial_root).parts
    except ValueError:
        rel_parts = path.parts
    for part in rel_parts:
        if _fold(part) in EXCLUDED_DIR_NAMES:
            return True
    return False


def _parse_number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    cleaned = str(value).strip()
    if not cleaned:
        return None
    cleaned = cleaned.replace("\u00a0", "").replace(" ", "").replace("€", "").replace("%", "")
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


def _clean_ref(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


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


def _iter_workbook_sheets(file_path: Path) -> Iterable[tuple[str, list[list[Any]]]]:
    """Yield ``(sheet_name, rows)`` for .csv, .xlsx, .xlsm, .xls, and .xlsb."""
    ext = file_path.suffix.lower()
    if ext == ".csv":
        text = file_path.read_text(encoding="utf-8-sig", errors="replace")
        sample = text[:2048]
        delimiter = ";" if sample.count(";") >= sample.count(",") else ","
        reader = csv.reader(text.splitlines(), delimiter=delimiter)
        yield (file_path.stem, [list(r) for r in reader])
        return

    if ext in {".xlsx", ".xlsm"}:
        import openpyxl

        wb = openpyxl.load_workbook(file_path, data_only=True, read_only=True)
        try:
            for ws in wb.worksheets:
                yield (ws.title, [list(r) for r in ws.iter_rows(values_only=True)])
        finally:
            wb.close()
        return

    if ext == ".xls":
        try:
            import xlrd
        except ImportError as exc:
            raise RuntimeError("Module 'xlrd' requis pour lire les fichiers .xls") from exc

        wb = xlrd.open_workbook(str(file_path))
        for sheet_name in wb.sheet_names():
            sh = wb.sheet_by_name(sheet_name)
            rows = [sh.row_values(r) for r in range(sh.nrows)]
            yield (sheet_name, rows)
        return

    if ext == ".xlsb":
        try:
            from pyxlsb import open_workbook as open_xlsb
        except ImportError as exc:
            raise RuntimeError("Module 'pyxlsb' requis pour lire les fichiers .xlsb") from exc

        with open_xlsb(str(file_path)) as wb:
            for sheet_name in wb.sheets:
                with wb.get_sheet(sheet_name) as sh:
                    rows = [[cell.v for cell in row] for row in sh.rows()]
                yield (sheet_name, rows)
        return


def _extract_from_sheet_rows(
    rows: list[list[Any]],
    *,
    sheet_name: str,
    rel_source: str,
    default_brand: str,
    source_tier: str,
) -> list[dict[str, Any]]:
    # Only infer brand from sheet_name when sheet_name matches a known brand
    # (for multi-brand workbooks like "Tarifs paintcar indumix novol...").
    # Generic sheet names ("Sheet", "Sheet1", "Feuil1", "Bodywork") keep default_brand.
    matched_sheet_brand = normalize_brand(sheet_name, fallback="")
    folded_sheet = _fold(sheet_name)
    is_known_brand_sheet = any(needle in folded_sheet for needle, _ in _BRAND_NORMALIZATION)
    if is_known_brand_sheet:
        sheet_brand = matched_sheet_brand
    elif default_brand and default_brand != "Autres":
        sheet_brand = default_brand
    elif folded_sheet not in {"sheet", "sheet1", "sheet2", "feuil1", "feuil2", "infos produits"}:
        sheet_brand = sheet_name.strip() or "Autres"
    else:
        sheet_brand = "Autres"

    header_idx: Optional[int] = None
    col_map: dict[str, int] = {}

    for idx, row in enumerate(rows[:30]):
        candidate = _match_header_map(row)
        if "reference" in candidate and (
            "designation" in candidate or "prix_ht" in candidate or "prix_net_ht" in candidate
        ):
            header_idx = idx
            col_map = candidate
            break

    products: list[dict[str, Any]] = []

    if header_idx is not None:
        for row in rows[header_idx + 1 :]:
            if not row or all(cell is None or str(cell).strip() == "" for cell in row):
                continue

            def _get(key: str) -> Any:
                col = col_map.get(key)
                if col is None or col >= len(row):
                    return None
                return row[col]

            ref = _clean_ref(_get("reference"))
            if not ref or len(ref) > 45 or _fold(ref) in {"ref", "code", "part-no.", "product code", "article"}:
                continue
            if _fold(ref).startswith("prix ") or _fold(ref).startswith("tarif"):
                continue

            raw_brand = str(_get("marque") or "").strip()
            marque = normalize_brand(raw_brand, fallback=sheet_brand) if raw_brand else sheet_brand
            designation = str(_get("designation") or "").strip()
            conditionnement = str(_get("conditionnement") or "").strip()

            prix_ht = _parse_number(_get("prix_ht"))
            # Handle merged price headers (e.g. Starchem 'PRICE' at col 13, values at col 14/15)
            if prix_ht is None and "prix_ht" in col_map:
                pcol = col_map["prix_ht"]
                for offset in (1, 2):
                    if pcol + offset < len(row):
                        cand = _parse_number(row[pcol + offset])
                        if cand is not None and cand > 0:
                            prix_ht = cand
                            break

            remise_pct = _parse_number(_get("remise_pct"))
            prix_net_ht = _parse_number(_get("prix_net_ht"))

            if remise_pct is not None and 0.0 < remise_pct < 1.0:
                remise_pct = round(remise_pct * 100.0, 2)

            if prix_net_ht is None and prix_ht is not None:
                if remise_pct is not None:
                    prix_net_ht = round(prix_ht * (1.0 - remise_pct / 100.0), 4)
                else:
                    prix_net_ht = round(prix_ht, 4)
            elif prix_ht is None and prix_net_ht is not None:
                prix_ht = round(prix_net_ht, 4)

            if not designation and prix_ht is None and prix_net_ht is None:
                continue

            products.append(
                {
                    "reference": ref,
                    "marque": marque,
                    "designation": designation,
                    "conditionnement": conditionnement,
                    "prix_ht": round(prix_ht, 2) if prix_ht is not None else None,
                    "remise_pct": round(remise_pct, 2) if remise_pct is not None else 0.0,
                    "prix_net_ht": round(prix_net_ht, 2) if prix_net_ht is not None else None,
                    "source_tarif": f"{rel_source} [{sheet_name}]",
                    "source_tier": source_tier,
                    "photo_path": None,
                    "ft_path": None,
                    "fds_path": None,
                }
            )
        return products

    # Fallback heuristic for headerless sheets (e.g. PAINTCAR JANVIER 2026: col0=code, col1=name, col5=cond, col8=price)
    for row in rows:
        if len(row) < 3:
            continue
        ref = _clean_ref(row[0])
        desig = str(row[1] or "").strip() if len(row) > 1 else ""
        if not ref or not desig or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._/-]{2,24}$", ref):
            continue
        if _fold(ref) in {"ref", "code", "article", "carton", "pallet"}:
            continue

        # Find unit/packaging text & rightmost positive price
        cond = ""
        price_val: Optional[float] = None
        for cell in row[2:]:
            if isinstance(cell, str) and re.search(r"\b(kg|g|l|ml|mm|m|pcs|u)\b", cell.lower()):
                if not cond:
                    cond = cell.strip()
        for cell in reversed(row[2:]):
            num = _parse_number(cell)
            if num is not None and 0.01 <= num <= 50000.0:
                price_val = num
                break
        if price_val is None:
            continue

        products.append(
            {
                "reference": ref,
                "marque": sheet_brand,
                "designation": desig,
                "conditionnement": cond,
                "prix_ht": round(price_val, 2),
                "remise_pct": 0.0,
                "prix_net_ht": round(price_val, 2),
                "source_tarif": f"{rel_source} [{sheet_name}]",
                "source_tier": source_tier,
                "photo_path": None,
                "ft_path": None,
                "fds_path": None,
            }
        )
    return products


def _collect_asset_index(
    base_dirs: list[Path],
    extensions: set[str],
    commercial_root: Path,
) -> list[tuple[str, str, Path]]:
    assets: list[tuple[str, str, Path]] = []
    for base_dir in base_dirs:
        if not base_dir.exists():
            continue
        for path in sorted(base_dir.rglob("*")):
            if is_excluded_path(path, commercial_root):
                continue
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


def _distinctive_name_tokens(text: str) -> set[str]:
    stop = {
        "de", "du", "la", "le", "les", "et", "en", "pour", "avec", "sans", "sur",
        "spectral", "novol", "paintcar", "vernis", "mastic", "masilla", "primaire",
        "appret", "durcisseur", "diluant", "hs", "uhs", "vhs", "2k", "1k", "kit",
        "aerosol", "spray", "base", "blanc", "gris", "noir", "beige", "white", "grey",
        "black", "fast", "slow", "standard", "pro", "plus", "extra", "light", "soft",
    }
    tokens = set(re.findall(r"[a-z0-9]{3,}", _fold(text)))
    return {t for t in tokens if t not in stop}


def _load_web_catalog_manifests(
    commercial_root: Path,
    files_read: list[str],
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, list[tuple[set[str], str, dict[str, Any]]]]]:
    """Load all ``*_web_catalog.json`` manifests for ref and name-based photo/FT enrichment."""
    by_ref: dict[tuple[str, str], dict[str, Any]] = {}
    by_brand_name: dict[str, list[tuple[set[str], str, dict[str, Any]]]] = {}

    suppliers_dir = commercial_root / "01_tarifs_fournisseurs"
    if not suppliers_dir.exists():
        return by_ref, by_brand_name

    for mf_path in sorted(suppliers_dir.rglob("*_web_catalog.json")):
        if is_excluded_path(mf_path, commercial_root):
            continue
        try:
            data = json.loads(mf_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        rel = str(mf_path.relative_to(commercial_root)).replace("\\", "/")
        files_read.append(rel)

        manifest_brand = normalize_brand(str(data.get("brand") or mf_path.parent.name))
        for item in data.get("products") or []:
            if not isinstance(item, dict):
                continue
            item_brand = normalize_brand(str(item.get("brand") or manifest_brand))
            norm_b = _norm_token(item_brand)

            refs: list[str] = []
            if item.get("reference"):
                refs.append(str(item["reference"]))
            for r in item.get("references") or []:
                if r:
                    refs.append(str(r))
            for r in refs:
                nr = _norm_token(r)
                if nr:
                    by_ref[(norm_b, nr)] = item

            name = str(item.get("name") or "")
            slug = str(item.get("slug") or "")
            toks = _distinctive_name_tokens(f"{name} {slug.replace('-', ' ')}")
            if toks:
                by_brand_name.setdefault(norm_b, []).append((toks, _fold(name), item))

    return by_ref, by_brand_name


def _match_web_catalog_entry(
    prod: dict[str, Any],
    by_ref: dict[tuple[str, str], dict[str, Any]],
    by_brand_name: dict[str, list[tuple[set[str], str, dict[str, Any]]]],
) -> Optional[dict[str, Any]]:
    norm_b = _norm_token(prod.get("marque") or "")
    norm_r = _norm_token(prod.get("reference") or "")
    if (norm_b, norm_r) in by_ref:
        return by_ref[(norm_b, norm_r)]

    candidates = by_brand_name.get(norm_b) or []
    if not candidates:
        return None

    desig_folded = _fold(prod.get("designation") or "")
    desig_toks = _distinctive_name_tokens(f"{prod.get('designation', '')} {prod.get('reference', '')}")
    if not desig_toks:
        return None

    best_score = 0.0
    best_item: Optional[dict[str, Any]] = None
    for web_toks, web_name_folded, item in candidates:
        # Exact full product name containment (strongest name match)
        if web_name_folded and len(web_name_folded) >= 5 and web_name_folded in desig_folded:
            score = 1.0 + len(web_name_folded) / 100.0
        else:
            inter = desig_toks & web_toks
            if not inter:
                continue
            # Require at least one numeric model code OR >= 2 distinctive tokens OR single unique >= 6-char word
            has_num = any(any(ch.isdigit() for ch in t) for t in inter)
            has_long_unique = any(len(t) >= 6 for t in inter)
            if not (has_num or len(inter) >= 2 or (has_long_unique and len(web_toks) <= 2)):
                continue
            score = len(inter) / max(len(web_toks), 1)
            if has_num:
                score += 0.35
        if score > best_score:
            best_score = score
            best_item = item

    return best_item if best_score >= 0.65 else None


def _inspect_pdf_catalogue(pdf_path: Path, commercial_root: Path) -> dict[str, Any]:
    rel = str(pdf_path.relative_to(commercial_root)).replace("\\", "/")
    parts = pdf_path.relative_to(commercial_root).parts
    folder_brand = parts[1] if len(parts) >= 3 else pdf_path.stem
    marque = normalize_brand(folder_brand, fallback=normalize_brand(pdf_path.stem, fallback="Autres"))
    pages: Optional[int] = None
    try:
        try:
            import pymupdf as fitz  # type: ignore[import-untyped]
        except ImportError:
            import fitz

        with fitz.open(pdf_path) as doc:
            pages = len(doc)
    except Exception:
        pages = None

    folded = _fold(pdf_path.name)
    kind = "fds" if "fds" in folded else ("ft" if re.search(r"\bft\b|f\.t\.", folded) else "catalogue_tarif_pdf")
    return {
        "marque": marque,
        "filename": pdf_path.name,
        "path": rel,
        "pages": pages,
        "size_bytes": pdf_path.stat().st_size,
        "kind": kind,
    }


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
    branding_dir = root / "04_photos_plv_branding"
    photos_dir = branding_dir / "photos_produits"
    logos_dir = branding_dir / "logos_APD"

    photo_assets = _collect_asset_index([photos_dir, branding_dir], IMAGE_EXTENSIONS, root)
    doc_assets = _collect_asset_index([docs_dir, suppliers_dir, branding_dir], DOC_EXTENSIONS, root)
    logos = [
        str(p.relative_to(root)).replace("\\", "/")
        for _, _, p in _collect_asset_index([logos_dir], IMAGE_EXTENSIONS, root)
    ]

    merged: dict[tuple[str, str], dict[str, Any]] = {}
    files_read: list[str] = []
    files_ignored: list[str] = []
    files_errors: list[dict[str, str]] = []
    catalogues_pdf: list[dict[str, Any]] = []

    # Audit excluded directories explicitly so the report proves zero ingestion
    for excl_name in sorted(EXCLUDED_DIR_NAMES):
        excl_dir = root / excl_name
        if excl_dir.exists():
            for p in sorted(excl_dir.rglob("*")):
                if p.is_file():
                    files_ignored.append(
                        f"{str(p.relative_to(root)).replace(chr(92), '/')} (exclu: {excl_name})"
                    )

    def _scan_tariff_dir(base_dir: Path, source_tier: str) -> None:
        if not base_dir.exists():
            return
        for file_path in sorted(base_dir.rglob("*")):
            if not file_path.is_file() or is_excluded_path(file_path, root):
                continue
            rel = str(file_path.relative_to(root)).replace("\\", "/")
            if file_path.name.startswith("~$"):
                files_ignored.append(f"{rel} (fichier temporaire Office)")
                continue
            if "propo a faire" in _fold(file_path.name) or "liste de produits" in _fold(file_path.name):
                files_ignored.append(f"{rel} (liste proposition client — hors tarif)")
                continue

            ext = file_path.suffix.lower()
            if file_path.name.endswith("_web_catalog.json"):
                continue
            if ext == ".pdf":
                catalogues_pdf.append(_inspect_pdf_catalogue(file_path, root))
                files_read.append(rel)
                continue

            if ext not in SPREADSHEET_EXTENSIONS:
                files_ignored.append(f"{rel} (extension {ext or 'sans'} non tabulaire)")
                continue

            rel_parts = file_path.relative_to(base_dir).parts
            raw_default = rel_parts[0] if len(rel_parts) >= 2 else file_path.stem
            default_brand = normalize_brand(raw_default, fallback="Autres")

            try:
                file_prod_count = 0
                for sheet_name, rows in _iter_workbook_sheets(file_path):
                    extracted = _extract_from_sheet_rows(
                        rows,
                        sheet_name=sheet_name,
                        rel_source=rel,
                        default_brand=default_brand,
                        source_tier=source_tier,
                    )
                    for prod in extracted:
                        key = (_norm_token(prod["marque"]), _norm_token(prod["reference"]))
                        merged[key] = prod
                        file_prod_count += 1
                files_read.append(rel)
                if file_prod_count == 0:
                    files_ignored.append(f"{rel} (0 ligne tarifaire détectée)")
            except Exception as exc:
                files_errors.append({"file": rel, "error": str(exc)})

    # 1. Supplier tariffs + PDFs
    _scan_tariff_dir(suppliers_dir, "fournisseur")
    # 2. Client master tariffs (overrides supplier entries on identical (marque, ref))
    _scan_tariff_dir(master_dir, "tarif_client_maitre")

    # 3. Also index PDFs in 03_catalogues_ft_fds and 04_photos_plv_branding
    for extra_dir in (docs_dir, branding_dir):
        if not extra_dir.exists():
            continue
        for pdf_path in sorted(extra_dir.rglob("*.pdf")):
            if not is_excluded_path(pdf_path, root):
                catalogues_pdf.append(_inspect_pdf_catalogue(pdf_path, root))
                files_read.append(str(pdf_path.relative_to(root)).replace("\\", "/"))

    # 4. Load *_web_catalog.json manifests (Paintcar, Spectral, etc.)
    web_by_ref, web_by_brand_name = _load_web_catalog_manifests(root, files_read)

    products = sorted(
        merged.values(),
        key=lambda p: (_fold(p["marque"]), _fold(p["reference"])),
    )

    with_photo = 0
    with_ft = 0
    with_fds = 0
    by_brand: dict[str, int] = {}
    by_brand_detail: dict[str, dict[str, int]] = {}

    for prod in products:
        brand = prod["marque"]
        by_brand[brand] = by_brand.get(brand, 0) + 1
        bdet = by_brand_detail.setdefault(brand, {"products": 0, "with_photo": 0, "with_ft": 0})
        bdet["products"] += 1

        # First enrich from web catalog manifests (exact ref or strong name match)
        web_match = _match_web_catalog_entry(prod, web_by_ref, web_by_brand_name)
        if web_match is not None:
            if web_match.get("photo_path") and (root / web_match["photo_path"]).exists():
                prod["photo_path"] = web_match["photo_path"]
            if web_match.get("ft_path") and (root / web_match["ft_path"]).exists():
                prod["ft_path"] = web_match["ft_path"]
            if web_match.get("source_url"):
                prod["web_url"] = web_match["source_url"]

        if not prod.get("photo_path"):
            photo = _find_best_asset(prod["reference"], brand, photo_assets)
            if photo is not None:
                prod["photo_path"] = str(photo.relative_to(root)).replace("\\", "/")

        if prod.get("photo_path"):
            with_photo += 1
            bdet["with_photo"] += 1

        if not prod.get("ft_path"):
            ft = _find_best_asset(
                prod["reference"],
                brand,
                doc_assets,
                prefer_keyword="ft",
                avoid_keyword="fds",
            )
            if ft is not None:
                prod["ft_path"] = str(ft.relative_to(root)).replace("\\", "/")

        if prod.get("ft_path"):
            with_ft += 1
            bdet["with_ft"] += 1

        fds = _find_best_asset(
            prod["reference"],
            brand,
            doc_assets,
            prefer_keyword="fds",
        )
        if fds is not None and "fds" in _fold(fds.name):
            prod["fds_path"] = str(fds.relative_to(root)).replace("\\", "/")
            with_fds += 1

    payload = {
        "schema_version": "1.2",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "commercial_root": str(root),
        "excluded_directories": sorted(EXCLUDED_DIR_NAMES),
        "stats": {
            "total_products": len(products),
            "by_brand": dict(sorted(by_brand.items(), key=lambda kv: (-kv[1], kv[0]))),
            "by_brand_detail": dict(
                sorted(by_brand_detail.items(), key=lambda kv: (-kv[1]["products"], kv[0]))
            ),
            "with_photo": with_photo,
            "with_ft": with_ft,
            "with_fds": with_fds,
            "catalogues_pdf_count": len(catalogues_pdf),
            "logos_found": len(logos),
            "files_read_count": len(files_read),
            "files_ignored_count": len(files_ignored),
            "files_errors_count": len(files_errors),
        },
        "files_read": files_read,
        "files_ignored": files_ignored,
        "files_errors": files_errors,
        "logos": logos,
        "catalogues_pdf": catalogues_pdf,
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
        f"({stats['total_products']} produits, {stats['catalogues_pdf_count']} PDF, "
        f"{stats['with_photo']} photos, {stats['with_ft']} FT, "
        f"{stats['files_ignored_count']} ignorés, {stats['files_errors_count']} erreurs)"
    )
    print("Répartition par marque :", json.dumps(stats["by_brand"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
