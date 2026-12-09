"""Extracteur de catalogues web fournisseurs (Paintcar & Spectral) pour DSH-Core.

Architecture modulaire et réutilisable (compatible avec un futur pipeline Crawl4AI) :
- Source A : Paintcar (https://paint-car.com/fr/boutique/ via API WooCommerce FR + pages produits)
  -> Photos dans ``04_photos_plv_branding/photos_produits/Paintcar/``
  -> Fiches techniques PDF dans ``03_catalogues_ft_fds/Paintcar/``
  -> Manifeste ``01_tarifs_fournisseurs/Paintcar/paintcar_web_catalog.json``
- Source B : Spectral (https://digital.novol.info/spectral/fr/ — FlipBuilder HTML5)
  -> Visuels HD dans ``04_photos_plv_branding/photos_produits/Spectral/``
  -> Fiches techniques éventuelles dans ``03_catalogues_ft_fds/Spectral/``
  -> Manifeste ``01_tarifs_fournisseurs/Novol_Spectral/spectral_web_catalog.json``

Usage::

    python scripts/scrape_supplier_catalogs.py --source all
    python scripts/scrape_supplier_catalogs.py --source paintcar --limit 10
    python scripts/scrape_supplier_catalogs.py --source spectral
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

load_dotenv()

DEFAULT_COMMERCIAL_DIR = Path(
    os.getenv("APD_COMMERCIAL_DIR", r"A:\obsidian\dsh-vault\08-ressources\commercial")
)
PAINTCAR_SHOP_URL = "https://paint-car.com/fr/boutique/"
PAINTCAR_API_URL = "https://paint-car.com/fr/wp-json/wc/store/v1/products"
SPECTRAL_BASE_URL = "https://digital.novol.info/spectral/fr/"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (compatible; DSH-Core-CatalogBot/1.0; +https://github.com/sebcbien2a/dsh-core)"
)


def _slugify(text: str, max_len: int = 64) -> str:
    norm = unicodedata.normalize("NFKD", str(text or "").strip().lower())
    ascii_only = "".join(ch for ch in norm if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9]+", "-", ascii_only).strip("-")
    return (cleaned[:max_len].strip("-")) or "produit"


def _strip_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    text = soup.get_text(" ", strip=True)
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def _safe_filename_from_url(url: str, fallback_stem: str, default_ext: str) -> str:
    parsed = urlparse(url)
    base = Path(parsed.path).name
    if base and "." in base:
        stem = _slugify(Path(base).stem, max_len=72)
        ext = Path(base).suffix.lower()
        if re.match(r"^\.[a-z0-9]{2,5}$", ext):
            return f"{stem}{ext}"
    return f"{_slugify(fallback_stem, max_len=72)}{default_ext}"


# =============================================================================
# PARSEURS PURS HORS-LIGNE (TESTABLES SANS RÉSEAU)
# =============================================================================

def extract_paintcar_references(text: str, sku: str = "") -> list[str]:
    """Extract Paintcar article codes (e.g. 'Cod. 3308330', 6-8 digit numeric refs, SKU)."""
    refs: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        v = val.strip()
        if v and v not in seen:
            seen.add(v)
            refs.append(v)

    if sku:
        _add(sku)
    # Explicit "Cod. 3308330" / "Ref. 3301001" patterns (word boundary + must contain a digit)
    for m in re.finditer(
        r"\b(?:cod\.?|ref\.?|art\.?)\s*[:#]?\s*([A-Z0-9]*\d[A-Z0-9._/-]{2,18})",
        text,
        re.I,
    ):
        _add(m.group(1))
    # Standalone 7-digit Paintcar numeric codes (330xxxx, 331xxxx, etc.)
    for m in re.finditer(r"\b(33\d{5}|34\d{5}|35\d{5}|45\d{5})\b", text):
        _add(m.group(1))
    return refs


def extract_paintcar_ft_pdfs(page_html: str, page_url: str = PAINTCAR_SHOP_URL) -> list[str]:
    """Extract product-specific FT PDF URLs from a Paintcar product page HTML."""
    candidates: list[str] = []
    seen: set[str] = set()

    soup = BeautifulSoup(page_html or "", "html.parser")
    hrefs = [a.get("href", "") for a in soup.find_all("a", href=True)]
    hrefs.extend(re.findall(r"https?://[^\s\"'<>]+\.pdf", page_html or "", re.I))

    for raw in hrefs:
        if not raw or ".pdf" not in raw.lower():
            continue
        full = urljoin(page_url, raw.strip())
        low = full.lower()
        # Exclude site-wide generic brochures so each product keeps its own FT
        if "paintcar_catalogo" in low or "catalogo_20" in low:
            continue
        if full not in seen:
            seen.add(full)
            candidates.append(full)

    # Prefer French FT first when multiple language PDFs exist
    candidates.sort(
        key=lambda u: (
            0 if ("_fr" in u.lower() or "/fr/" in u.lower() or "fr.pdf" in u.lower()) else 1,
            0 if ("/ft/" in u.lower() or "ft_" in u.lower() or "f.t" in u.lower()) else 1,
            u,
        )
    )
    return candidates


def parse_paintcar_store_product(
    item: dict[str, Any],
    *,
    product_page_html: str = "",
) -> dict[str, Any]:
    """Parse one WooCommerce Store API product payload + optional product page HTML."""
    name = html_lib.unescape(str(item.get("name") or "")).strip()
    slug = str(item.get("slug") or _slugify(name))
    permalink = str(item.get("permalink") or "")
    sku = str(item.get("sku") or "").strip()

    categories = [
        html_lib.unescape(str(c.get("name") or "")).strip()
        for c in (item.get("categories") or [])
        if isinstance(c, dict) and c.get("name")
    ]
    short_desc = _strip_html(str(item.get("short_description") or ""))
    full_desc = _strip_html(str(item.get("description") or ""))
    combined_text = f"{name}\n{short_desc}\n{full_desc}"
    references = extract_paintcar_references(combined_text, sku=sku)

    images = [
        str(im.get("src") or "").strip()
        for im in (item.get("images") or [])
        if isinstance(im, dict) and im.get("src")
    ]
    photo_url = images[0] if images else None
    ft_urls = extract_paintcar_ft_pdfs(product_page_html, page_url=permalink or PAINTCAR_SHOP_URL)

    return {
        "brand": "Paintcar",
        "source_id": item.get("id"),
        "name": name,
        "slug": slug,
        "reference": references[0] if references else "",
        "references": references,
        "category": categories[0] if categories else "Non classé",
        "categories": categories,
        "short_description": short_desc or (full_desc[:240] if full_desc else ""),
        "photo_url": photo_url,
        "photo_path": None,
        "ft_url": ft_urls[0] if ft_urls else None,
        "ft_urls": ft_urls,
        "ft_path": None,
        "source_url": permalink,
    }


def parse_spectral_bookmarks(js_text: str) -> list[dict[str, Any]]:
    """Parse FlipBuilder ``mobile/javascript/bookmark_config.js`` into flat chapter list."""
    chapters: list[dict[str, Any]] = []
    for m in re.finditer(r'caption\s*:\s*"([^"]+)"\s*,\s*page\s*:\s*"(\d+)"', js_text or ""):
        chapters.append({"caption": m.group(1).strip(), "page": int(m.group(2))})
    chapters.sort(key=lambda c: c["page"])
    return chapters


def parse_spectral_search_pages(js_text: str) -> list[str]:
    """Parse FlipBuilder ``mobile/javascript/search_config.js`` (var textForPages = [...])."""
    m = re.search(r"var\s+textForPages\s*=\s*(\[.*\])\s*;?", js_text or "", re.S)
    if not m:
        return []
    raw_pages = json.loads(m.group(1))
    return [str(p or "") for p in raw_pages]


def _chapter_for_page(page_num: int, bookmarks: list[dict[str, Any]]) -> str:
    current = "Catalogue Spectral"
    for bm in bookmarks:
        if bm["page"] <= page_num:
            current = bm["caption"]
        else:
            break
    return current


def _extract_spectral_quantity_codes(pages: list[str]) -> dict[str, list[str]]:
    """Parse 'TABLEAU DES QUANTITÉS' pages (article numbers 5-digit like 91276 -> product key)."""
    code_map: dict[str, list[str]] = {}
    # Match lines/segments like "91276 1,0 l 6 KLAR 505-00" or "KLAR 505-00 ... 91045"
    full_table = "\n".join(
        re.sub(r"\s+", " ", p)
        for p in pages
        if "TABLEAU DES QUANTIT" in p.upper() or "ARTICLE NO" in p.upper()
    )
    if not full_table:
        return code_map

    # Identify product family tokens (KLAR 505-00, UNDER 335, H 6115, SOLV 855, EXTRA 725, etc.)
    token_re = re.compile(
        r"\b((?:KLAR|UNDER|BASE|WAVE|PLAST|SOFT|FIBER|EXTRA|SOLV|ADD|CLEAN|STRIP|AL|UNI|FINISH|MULTI)\s+[A-Z0-9-]{2,14}|H\s*\d{4})\b"
    )
    matches = list(token_re.finditer(full_table))
    for idx, match in enumerate(matches):
        prod_key = re.sub(r"\s+", " ", match.group(1)).strip().upper()
        # Look in window around the product token (before and until next product)
        start = max(0, match.start() - 45)
        end = matches[idx + 1].start() if idx + 1 < len(matches) else min(len(full_table), match.end() + 90)
        window = full_table[start:end]
        codes = re.findall(r"\b(\d{5})\b", window)
        if codes:
            bucket = code_map.setdefault(prod_key, [])
            for code in codes:
                if code not in bucket:
                    bucket.append(code)
    return code_map


def extract_spectral_products(
    pages: list[str],
    bookmarks: list[dict[str, Any]],
    *,
    base_url: str = SPECTRAL_BASE_URL,
) -> list[dict[str, Any]]:
    """Extract Spectral products, French technical descriptions, codes & HD page URLs."""
    code_map = _extract_spectral_quantity_codes(pages)
    products: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    # Match headings like "SPECTRAL KLAR 565 VHS", "SPECTRAL UNDER 335", "SPECTRAL SOFT LIGHT"
    heading_re = re.compile(
        r"\b(SPECTRAL\s+(?:KLAR|UNDER|BASE|WAVE|PLAST|SOFT|FIBER|EXTRA|SOLV|CLEAN|AL|UNI|MULTI|FINISH|H\s*\d{4})[A-Z0-9 .+/-]{0,28})"
    )

    for page_idx, raw_page in enumerate(pages):
        page_num = page_idx + 1
        clean_text = re.sub(r"\s+", " ", raw_page).strip()
        if not clean_text or "TABLEAU DES QUANTIT" in clean_text.upper():
            continue
        category = _chapter_for_page(page_num, bookmarks)
        matches = list(heading_re.finditer(clean_text))
        if not matches:
            continue

        for m_idx, match in enumerate(matches):
            raw_title = match.group(1).strip()
            # Stop title before French descriptive words (VERNIS, PRIMAIRE, MASTIC, DILUANT, DURCISSEUR...)
            title = re.split(
                r"\b(?:VERNIS|PRIMAIRE|MASTIC|DILUANT|DURCISSEUR|ADDITIF|DÉGRAISSANT|DEGRAISSANT|SYSTÈME|BASE\s+HYDRO|POUR\s+PLUS)\b",
                raw_title,
                maxsplit=1,
            )[0].strip(" -–:,.")
            if len(title) < 10:
                continue
            title_key = title.upper()
            if title_key in seen_names:
                continue
            seen_names.add(title_key)

            seg_start = match.end()
            seg_end = matches[m_idx + 1].start() if m_idx + 1 < len(matches) else len(clean_text)
            desc = clean_text[seg_start:seg_end].strip()
            desc = re.sub(
                r"Pour plus d’informations concernant l’utilisation.*?(?:Fiche Technique\.|$)",
                "",
                desc,
                flags=re.I,
            ).strip()
            short_desc = desc[:320].strip()

            # Match 5-digit article codes from TABLEAU DES QUANTITÉS
            short_key = title_key.replace("SPECTRAL ", "").strip()
            matched_refs: list[str] = []
            for k, codes in code_map.items():
                if k in short_key or short_key.startswith(k):
                    for c in codes:
                        if c not in matched_refs:
                            matched_refs.append(c)

            photo_url = urljoin(base_url, f"files/mobile/{page_num}.jpg")
            products.append(
                {
                    "brand": "Novol / Spectral",
                    "name": title,
                    "slug": _slugify(title),
                    "reference": matched_refs[0] if matched_refs else "",
                    "references": matched_refs,
                    "category": category,
                    "page": page_num,
                    "short_description": short_desc,
                    "photo_url": photo_url,
                    "photo_path": None,
                    "ft_url": None,
                    "ft_path": None,
                    "source_url": f"{base_url}#p={page_num}",
                }
            )
    return products


# =============================================================================
# EXÉCUTEURS RÉSEAU POLIS (HTTPX + GESTION D'ERREURS SANS CRASH)
# =============================================================================

def _download_binary(
    client: httpx.Client,
    url: str,
    dest_path: Path,
    *,
    delay_s: float = 0.15,
) -> bool:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_path.exists() and dest_path.stat().st_size > 256:
        return True
    try:
        if delay_s > 0:
            time.sleep(delay_s)
        resp = client.get(url)
        resp.raise_for_status()
        if len(resp.content) < 128:
            return False
        tmp = dest_path.with_suffix(dest_path.suffix + ".tmp")
        tmp.write_bytes(resp.content)
        os.replace(tmp, dest_path)
        return True
    except Exception:
        return False


def scrape_paintcar(
    commercial_root: Path = DEFAULT_COMMERCIAL_DIR,
    *,
    delay_s: float = 0.12,
    limit: Optional[int] = None,
) -> dict[str, Any]:
    """Scrape Paintcar French WooCommerce shop (products, photos, FT PDFs, manifest)."""
    root = Path(commercial_root)
    photos_dir = root / "04_photos_plv_branding" / "photos_produits" / "Paintcar"
    ft_dir = root / "03_catalogues_ft_fds" / "Paintcar"
    manifest_path = root / "01_tarifs_fournisseurs" / "Paintcar" / "paintcar_web_catalog.json"

    photos_dir.mkdir(parents=True, exist_ok=True)
    ft_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    errors: list[dict[str, str]] = []
    raw_items: list[dict[str, Any]] = []

    with httpx.Client(
        headers={"User-Agent": DEFAULT_USER_AGENT},
        timeout=25.0,
        follow_redirects=True,
    ) as client:
        page = 1
        while True:
            try:
                resp = client.get(f"{PAINTCAR_API_URL}?per_page=100&page={page}")
                resp.raise_for_status()
                batch = resp.json()
                if not isinstance(batch, list) or not batch:
                    break
                raw_items.extend(batch)
                total_pages = int(resp.headers.get("X-WP-TotalPages", "1"))
                if page >= total_pages or (limit is not None and len(raw_items) >= limit):
                    break
                page += 1
                if delay_s > 0:
                    time.sleep(delay_s)
            except Exception as exc:
                errors.append({"stage": f"api_page_{page}", "error": str(exc)})
                break

        if limit is not None:
            raw_items = raw_items[:limit]

        products: list[dict[str, Any]] = []
        photos_ok = 0
        fts_ok = 0

        for item in raw_items:
            permalink = str(item.get("permalink") or "")
            page_html = ""
            if permalink:
                try:
                    if delay_s > 0:
                        time.sleep(delay_s)
                    pr = client.get(permalink)
                    if pr.status_code == 200:
                        page_html = pr.text
                except Exception as exc:
                    errors.append({"stage": permalink, "error": str(exc)})

            prod = parse_paintcar_store_product(item, product_page_html=page_html)

            # Download product photo
            if prod["photo_url"]:
                stem = prod["reference"] or prod["slug"]
                ext = Path(urlparse(prod["photo_url"]).path).suffix.lower()
                if not re.match(r"^\.(png|jpe?g|webp)$", ext):
                    ext = ".jpg"
                photo_file = photos_dir / f"{_slugify(stem, 60)}{ext}"
                if _download_binary(client, prod["photo_url"], photo_file, delay_s=delay_s / 2):
                    prod["photo_path"] = str(photo_file.relative_to(root)).replace("\\", "/")
                    photos_ok += 1

            # Download product FT PDF (primary FR FT)
            if prod["ft_url"]:
                ft_fname = _safe_filename_from_url(
                    prod["ft_url"],
                    f"FT_{prod['reference'] or prod['slug']}",
                    ".pdf",
                )
                ft_file = ft_dir / ft_fname
                if _download_binary(client, prod["ft_url"], ft_file, delay_s=delay_s / 2):
                    prod["ft_path"] = str(ft_file.relative_to(root)).replace("\\", "/")
                    fts_ok += 1

            products.append(prod)

    manifest = {
        "schema_version": "1.0",
        "scraper": "scrape_supplier_catalogs.py (crawl4ai-compatible)",
        "brand": "Paintcar",
        "source_url": PAINTCAR_SHOP_URL,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "stats": {
            "total_products": len(products),
            "photos_downloaded": photos_ok,
            "fts_downloaded": fts_ok,
            "errors_count": len(errors),
        },
        "errors": errors,
        "products": products,
    }
    tmp = manifest_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, manifest_path)
    return manifest


def scrape_spectral(
    commercial_root: Path = DEFAULT_COMMERCIAL_DIR,
    *,
    delay_s: float = 0.12,
    limit: Optional[int] = None,
) -> dict[str, Any]:
    """Scrape Spectral FlipBuilder digital catalog (products, descriptions, codes, HD page visuals)."""
    root = Path(commercial_root)
    photos_dir = root / "04_photos_plv_branding" / "photos_produits" / "Spectral"
    ft_dir = root / "03_catalogues_ft_fds" / "Spectral"
    manifest_path = root / "01_tarifs_fournisseurs" / "Novol_Spectral" / "spectral_web_catalog.json"

    photos_dir.mkdir(parents=True, exist_ok=True)
    ft_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    errors: list[dict[str, str]] = []
    limitations: list[str] = [
        "Le catalogue digital.novol.info/spectral/fr/ est un flipbook FlipBuilder HTML5 (48 pages) : les visuels HD extraits sont des planches pleine page (files/mobile/<page>.jpg), sans packshots individuels détourés par produit.",
        "Aucune fiche technique PDF individuelle n'est hébergée dans ce flipbook (le texte renvoie vers la Fiche Technique externe sur spectralpaints.fr / novol.com).",
    ]

    with httpx.Client(
        headers={"User-Agent": DEFAULT_USER_AGENT},
        timeout=25.0,
        follow_redirects=True,
    ) as client:
        try:
            bm_js = client.get(urljoin(SPECTRAL_BASE_URL, "mobile/javascript/bookmark_config.js")).text
            sc_js = client.get(urljoin(SPECTRAL_BASE_URL, "mobile/javascript/search_config.js")).text
            cfg_js = client.get(urljoin(SPECTRAL_BASE_URL, "mobile/javascript/config.js")).text
        except Exception as exc:
            errors.append({"stage": "spectral_js_fetch", "error": str(exc)})
            bm_js, sc_js, cfg_js = "", "", ""

        bookmarks = parse_spectral_bookmarks(bm_js)
        pages = parse_spectral_search_pages(sc_js)
        products = extract_spectral_products(pages, bookmarks, base_url=SPECTRAL_BASE_URL)
        if limit is not None:
            products = products[:limit]

        # Download any PDF links embedded in config.js if present
        embedded_pdfs = sorted(set(re.findall(r"https?://[^\s\"'<>]+\.pdf", cfg_js, re.I)))
        fts_ok = 0
        for pdf_url in embedded_pdfs:
            pdf_file = ft_dir / _safe_filename_from_url(pdf_url, "spectral_doc", ".pdf")
            if _download_binary(client, pdf_url, pdf_file, delay_s=delay_s):
                fts_ok += 1

        # Download HD page visuals once per distinct product page
        downloaded_pages: dict[int, str] = {}
        photos_ok = 0
        for prod in products:
            pnum = int(prod.get("page") or 0)
            if pnum <= 0 or not prod.get("photo_url"):
                continue
            if pnum in downloaded_pages:
                prod["photo_path"] = downloaded_pages[pnum]
                continue
            img_file = photos_dir / f"spectral_p{pnum:02d}_{_slugify(prod['category'], 32)}.jpg"
            if _download_binary(client, prod["photo_url"], img_file, delay_s=delay_s):
                rel = str(img_file.relative_to(root)).replace("\\", "/")
                downloaded_pages[pnum] = rel
                prod["photo_path"] = rel
                photos_ok += 1

    manifest = {
        "schema_version": "1.0",
        "scraper": "scrape_supplier_catalogs.py (crawl4ai-compatible)",
        "brand": "Novol / Spectral",
        "source_url": SPECTRAL_BASE_URL,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "stats": {
            "total_pages": len(pages),
            "total_products": len(products),
            "unique_hd_pages_downloaded": photos_ok,
            "fts_downloaded": fts_ok,
            "errors_count": len(errors),
        },
        "notes_limitations": limitations,
        "errors": errors,
        "products": products,
    }
    tmp = manifest_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, manifest_path)
    return manifest


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        choices=("all", "paintcar", "spectral"),
        default="all",
        help="Source fournisseur à extraire (défaut: all).",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_COMMERCIAL_DIR,
        help="Dossier commercial unifié APD_COMMERCIAL_DIR.",
    )
    parser.add_argument("--delay", type=float, default=0.12, help="Délai poli entre requêtes (s).")
    parser.add_argument("--limit", type=int, default=None, help="Limite optionnelle de produits (debug).")
    args = parser.parse_args(argv)

    results: dict[str, Any] = {}
    if args.source in ("all", "paintcar"):
        res_p = scrape_paintcar(args.root, delay_s=args.delay, limit=args.limit)
        results["paintcar"] = res_p["stats"]
        print("Paintcar :", json.dumps(res_p["stats"], ensure_ascii=False))
    if args.source in ("all", "spectral"):
        res_s = scrape_spectral(args.root, delay_s=args.delay, limit=args.limit)
        results["spectral"] = res_s["stats"]
        print("Spectral :", json.dumps(res_s["stats"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
