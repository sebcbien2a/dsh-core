"""Extracteur de catalogues web fournisseurs (Paintcar & Spectral) pour DSH-Core.

Architecture modulaire et réutilisable (compatible avec un futur pipeline Crawl4AI) :
- Source A : Paintcar (https://paint-car.com/fr/boutique/ via API WooCommerce FR + pages produits)
  -> Photos dans ``04_photos_plv_branding/photos_produits/Paintcar/``
  -> Fiches techniques PDF dans ``03_catalogues_ft_fds/Paintcar/``
  -> Manifeste ``01_tarifs_fournisseurs/Paintcar/paintcar_web_catalog.json``
- Source B : Spectral (https://novol.com/spectral/fr/catalogues-et-brochures/ & https://digital.novol.info/spectral/fr/)
  -> Planches HD complètes (100 % des pages) dans ``04_photos_plv_branding/photos_produits/Spectral/<catalogue>/``
  -> Catalogues / brochures PDF originaux ou compilés dans ``03_catalogues_ft_fds/Spectral/``
  -> Manifeste ``01_tarifs_fournisseurs/Novol_Spectral/spectral_web_catalog.json``

Usage::

    python scripts/scrape_supplier_catalogs.py --source all
    python scripts/scrape_supplier_catalogs.py --source paintcar --limit 10
    python scripts/scrape_supplier_catalogs.py --source spectral
"""

from __future__ import annotations

import argparse
import html as html_lib
import io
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
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

load_dotenv()

DEFAULT_COMMERCIAL_DIR = Path(
    os.getenv("APD_COMMERCIAL_DIR", r"A:\obsidian\dsh-vault\08-ressources\commercial")
)
PAINTCAR_SHOP_URL = "https://paint-car.com/fr/boutique/"
PAINTCAR_API_URL = "https://paint-car.com/fr/wp-json/wc/store/v1/products"
SPECTRAL_BROCHURES_URL = "https://novol.com/spectral/fr/catalogues-et-brochures/"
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


def detect_antibot_challenge(status_code: int, body_text: str) -> Optional[str]:
    """Detect Cloudflare / CAPTCHA / anti-bot challenge responses without attempting bypass."""
    low = (body_text or "").lower()
    if (
        "challenges.cloudflare.com" in low
        or "_cf_chl_opt" in low
        or "/cdn-cgi/challenge-platform" in low
        or ("<title>just a moment...</title>" in low and status_code in (403, 429, 503))
    ):
        return f"Cloudflare Managed Challenge (HTTP {status_code})"
    if "verify you are human" in low or "g-recaptcha" in low or "hcaptcha" in low or "cf-turnstile" in low:
        return f"Protection anti-bot / CAPTCHA (HTTP {status_code})"
    return None


def _clean_doc_stem(title: str, fallback: str = "Spectral_Document") -> str:
    norm = unicodedata.normalize("NFKD", str(title or "").strip())
    ascii_only = "".join(ch for ch in norm if not unicodedata.combining(ch))
    words = re.findall(r"[A-Za-z0-9]+", ascii_only)
    if not words:
        return fallback
    cleaned = "_".join(w if w.isupper() else w.capitalize() for w in words)[:72].strip("_")
    return cleaned or fallback


def parse_spectral_brochures_page(
    page_html: str,
    base_url: str = SPECTRAL_BROCHURES_URL,
) -> list[dict[str, str]]:
    """Extract all direct PDF and FlipBuilder catalog/brochure entries from Novol Spectral page."""
    soup = BeautifulSoup(page_html or "", "html.parser")
    docs: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    for a in soup.find_all("a", href=True):
        raw_href = str(a.get("href") or "").strip()
        if not raw_href or raw_href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        full_url = urljoin(base_url, raw_href)
        parsed = urlparse(full_url)
        if parsed.scheme not in ("http", "https"):
            continue
        low_url = full_url.lower()
        path_low = parsed.path.lower()

        is_pdf = path_low.endswith(".pdf") or ".pdf?" in low_url
        is_flipbook = "digital.novol.info" in parsed.netloc.lower()
        if not (is_pdf or is_flipbook):
            continue

        # Normalize flipbook trailing slash for deduplication
        norm_url = full_url.split("#")[0]
        if is_flipbook and not norm_url.endswith("/") and not Path(parsed.path).suffix:
            norm_url += "/"
        if norm_url in seen_urls:
            continue
        seen_urls.add(norm_url)

        # Infer descriptive title from link text, image alt, or surrounding card heading
        title = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
        generic_labels = {
            "", "télécharger", "telecharger", "download", "voir", "ouvrir", "pdf",
            "voir en ligne", "consulter", "lire", "en savoir plus", "open", "view",
        }
        if title.lower() in generic_labels:
            img = a.find("img", alt=True)
            if img and str(img.get("alt") or "").strip():
                title = str(img.get("alt")).strip()
        if title.lower() in generic_labels:
            parent = a.parent
            for _ in range(3):
                if parent is None:
                    break
                heading = parent.find(["h1", "h2", "h3", "h4", "h5", "strong"])
                if heading:
                    htxt = re.sub(r"\s+", " ", heading.get_text(" ", strip=True)).strip()
                    if htxt and htxt.lower() not in generic_labels:
                        title = htxt
                        break
                parent = parent.parent
        if title.lower() in generic_labels:
            title = Path(parsed.path.rstrip("/")).stem or "Brochure Spectral"

        # Canonical naming for main Spectral FR flipbook
        is_main_spectral = (
            is_flipbook
            and norm_url.rstrip("/").lower() == SPECTRAL_BASE_URL.rstrip("/").lower()
        )
        if is_main_spectral:
            pdf_filename = "Catalogue_Spectral_FR.pdf"
            subfolder = "catalogue_spectral_fr"
            if title.lower() in ("fr", "spectral", "brochure spectral"):
                title = "Catalogue Spectral FR"
        else:
            stem = _clean_doc_stem(title, fallback=_clean_doc_stem(Path(parsed.path).stem, "Spectral_Doc"))
            if not stem.lower().startswith(("spectral", "catalogue", "brochure", "novol")):
                stem = f"Spectral_{stem}"
            pdf_filename = f"{stem}.pdf"
            subfolder = _slugify(stem, max_len=48)

        docs.append(
            {
                "title": title,
                "url": norm_url,
                "source_type": "pdf" if is_pdf else "flipbook",
                "pdf_filename": pdf_filename,
                "subfolder": subfolder,
            }
        )
    return docs


def parse_flipbuilder_config(js_text: str, *, fallback_pages: int = 0) -> dict[str, Any]:
    """Parse FlipBuilder ``mobile/javascript/config.js`` metadata."""
    text = js_text or ""
    m_total = re.search(r"bookConfig\.totalPageCount\s*=\s*(\d+)", text)
    total_pages = int(m_total.group(1)) if m_total else int(fallback_pages or 0)

    m_large = re.search(r'bookConfig\.largePath\s*=\s*["\']([^"\']+)["\']', text)
    m_normal = re.search(r'bookConfig\.normalPath\s*=\s*["\']([^"\']+)["\']', text)
    image_path = (m_large.group(1) if m_large else (m_normal.group(1) if m_normal else "files/mobile/")).strip()
    if not image_path.endswith("/"):
        image_path += "/"

    m_title = re.search(r'bookConfig\.bookTitle\s*=\s*["\']([^"\']+)["\']', text)
    title = m_title.group(1).strip() if m_title else ""

    return {
        "total_pages": total_pages,
        "image_path": image_path,
        "book_title": title,
    }


def _pdf_page_count(pdf_path: Path) -> Optional[int]:
    try:
        try:
            import pymupdf as fitz  # type: ignore[import-untyped]
        except ImportError:
            import fitz

        with fitz.open(pdf_path) as doc:
            return len(doc)
    except Exception:
        return None


def compile_images_to_pdf(
    image_paths: list[Path],
    output_pdf: Path,
    *,
    max_width: int = 1400,
    jpeg_quality: int = 78,
) -> dict[str, Any]:
    """Compile ordered page images into a crisp, email-friendly optimized-JPEG PDF."""
    if not image_paths:
        raise ValueError("Aucune image fournie pour la compilation PDF.")
    try:
        import pymupdf as fitz  # type: ignore[import-untyped]
    except ImportError:
        import fitz

    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    compiled_pages = 0
    try:
        for img_path in image_paths:
            with Image.open(img_path) as im:
                rgb = im.convert("RGB")
                w, h = rgb.size
                if max_width > 0 and w > max_width:
                    new_h = max(1, int(round(h * (max_width / float(w)))))
                    rgb = rgb.resize((max_width, new_h), Image.Resampling.LANCZOS)
                    w, h = rgb.size
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
                jpeg_bytes = buf.getvalue()

            # Map width to standard A4 width (595.28 pt) while keeping exact image aspect ratio
            page_w_pt = 595.28
            page_h_pt = round(page_w_pt * (h / float(w)), 2)
            page = doc.new_page(width=page_w_pt, height=page_h_pt)
            page.insert_image(fitz.Rect(0, 0, page_w_pt, page_h_pt), stream=jpeg_bytes)
            compiled_pages += 1

        tmp_pdf = output_pdf.with_suffix(".pdf.tmp")
        doc.save(str(tmp_pdf), deflate=True, garbage=3)
    finally:
        doc.close()

    os.replace(tmp_pdf, output_pdf)
    size_bytes = output_pdf.stat().st_size
    return {
        "pages": compiled_pages,
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / (1024.0 * 1024.0), 2),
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


def _scrape_flipbook_document(
    client: httpx.Client,
    *,
    doc_entry: dict[str, str],
    root: Path,
    photos_root: Path,
    pdf_dir: Path,
    delay_s: float = 0.12,
    max_pages: Optional[int] = None,
    max_pdf_width: int = 1400,
    pdf_jpeg_quality: int = 78,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, str]]]:
    """Download 100% of a FlipBuilder flipbook's HD pages and compile them into an ordered PDF."""
    base_url = doc_entry["url"]
    if not base_url.endswith("/"):
        base_url += "/"
    subfolder = doc_entry.get("subfolder") or _slugify(doc_entry["title"], max_len=48)
    pdf_filename = doc_entry.get("pdf_filename") or f"{_clean_doc_stem(doc_entry['title'])}.pdf"

    pages_dir = photos_root / subfolder
    pages_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = pdf_dir / pdf_filename

    doc_errors: list[dict[str, str]] = []
    bm_js = sc_js = cfg_js = ""
    try:
        r_cfg = client.get(urljoin(base_url, "mobile/javascript/config.js"))
        challenge = detect_antibot_challenge(r_cfg.status_code, r_cfg.text)
        if challenge:
            return (
                {
                    "title": doc_entry["title"],
                    "url": base_url,
                    "source_type": "flipbook",
                    "pages_count": 0,
                    "pages_downloaded": 0,
                    "pdf_path": None,
                    "pages_dir": str(pages_dir.relative_to(root)).replace("\\", "/"),
                    "size_mb": 0.0,
                    "status": f"blocked: {challenge}",
                },
                [],
                [{"stage": base_url, "error": challenge}],
            )
        if r_cfg.status_code == 200:
            cfg_js = r_cfg.text
        r_bm = client.get(urljoin(base_url, "mobile/javascript/bookmark_config.js"))
        if r_bm.status_code == 200:
            bm_js = r_bm.text
        r_sc = client.get(urljoin(base_url, "mobile/javascript/search_config.js"))
        if r_sc.status_code == 200:
            sc_js = r_sc.text
    except Exception as exc:
        doc_errors.append({"stage": base_url, "error": str(exc)})
        return (
            {
                "title": doc_entry["title"],
                "url": base_url,
                "source_type": "flipbook",
                "pages_count": 0,
                "pages_downloaded": 0,
                "pdf_path": None,
                "pages_dir": str(pages_dir.relative_to(root)).replace("\\", "/"),
                "size_mb": 0.0,
                "status": f"error: {exc}",
            },
            [],
            doc_errors,
        )

    bookmarks = parse_spectral_bookmarks(bm_js)
    search_pages = parse_spectral_search_pages(sc_js)
    cfg = parse_flipbuilder_config(cfg_js, fallback_pages=len(search_pages))
    total_pages = cfg["total_pages"] or len(search_pages)
    img_prefix = cfg["image_path"]
    target_pages = min(total_pages, max_pages) if max_pages is not None else total_pages

    downloaded_files: list[Path] = []
    page_rel_map: dict[int, str] = {}
    missing_pages: list[int] = []

    for pnum in range(1, target_pages + 1):
        img_file = pages_dir / f"page_{pnum:03d}.jpg"
        page_url = urljoin(base_url, f"{img_prefix}{pnum}.jpg")
        ok = _download_binary(client, page_url, img_file, delay_s=delay_s)
        if not ok and img_prefix != "files/mobile/":
            ok = _download_binary(client, urljoin(base_url, f"files/mobile/{pnum}.jpg"), img_file, delay_s=delay_s)
        if ok:
            downloaded_files.append(img_file)
            page_rel_map[pnum] = str(img_file.relative_to(root)).replace("\\", "/")
        else:
            missing_pages.append(pnum)
            doc_errors.append({"stage": page_url, "error": f"Échec téléchargement page {pnum}"})

    pdf_rel: Optional[str] = None
    size_mb = 0.0
    compiled_pages = 0
    if downloaded_files:
        compile_info = compile_images_to_pdf(
            downloaded_files,
            pdf_path,
            max_width=max_pdf_width,
            jpeg_quality=pdf_jpeg_quality,
        )
        pdf_rel = str(pdf_path.relative_to(root)).replace("\\", "/")
        size_mb = compile_info["size_mb"]
        compiled_pages = compile_info["pages"]

    products = extract_spectral_products(search_pages, bookmarks, base_url=base_url)
    for prod in products:
        pnum = int(prod.get("page") or 0)
        if pnum in page_rel_map:
            prod["photo_path"] = page_rel_map[pnum]
        if pdf_rel:
            prod["catalog_pdf_path"] = pdf_rel

    status = "ok" if (total_pages > 0 and not missing_pages) else f"partial ({len(downloaded_files)}/{target_pages})"
    doc_record = {
        "title": doc_entry["title"] or cfg["book_title"] or "Catalogue Spectral FR",
        "url": base_url,
        "source_type": "flipbook",
        "pages_count": compiled_pages,
        "expected_pages": total_pages,
        "pages_downloaded": len(downloaded_files),
        "missing_pages": missing_pages,
        "pdf_path": pdf_rel,
        "pages_dir": str(pages_dir.relative_to(root)).replace("\\", "/"),
        "size_mb": size_mb,
        "status": status,
    }
    return doc_record, products, doc_errors


def scrape_spectral(
    commercial_root: Path = DEFAULT_COMMERCIAL_DIR,
    *,
    delay_s: float = 0.12,
    limit: Optional[int] = None,
    brochures_url: str = SPECTRAL_BROCHURES_URL,
    brochures_html_path: Optional[Path] = None,
    extra_urls: Optional[list[str]] = None,
    max_pdf_width: int = 1400,
    pdf_jpeg_quality: int = 78,
) -> dict[str, Any]:
    """Extract Spectral brochures & 100% of FlipBuilder catalog pages compiled to PDF."""
    root = Path(commercial_root)
    photos_dir = root / "04_photos_plv_branding" / "photos_produits" / "Spectral"
    ft_dir = root / "03_catalogues_ft_fds" / "Spectral"
    manifest_path = root / "01_tarifs_fournisseurs" / "Novol_Spectral" / "spectral_web_catalog.json"

    photos_dir.mkdir(parents=True, exist_ok=True)
    ft_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    errors: list[dict[str, str]] = []
    inaccessible_links: list[dict[str, str]] = []
    discovered_docs: list[dict[str, str]] = []

    with httpx.Client(
        headers={"User-Agent": DEFAULT_USER_AGENT},
        timeout=30.0,
        follow_redirects=True,
    ) as client:
        # 1. Discover brochures from saved HTML file OR live novol.com brochures index page
        if brochures_html_path is not None:
            html_content = Path(brochures_html_path).read_text(encoding="utf-8", errors="replace")
            discovered_docs.extend(parse_spectral_brochures_page(html_content, base_url=brochures_url))
        elif brochures_url:
            try:
                resp = client.get(brochures_url)
                challenge = detect_antibot_challenge(resp.status_code, resp.text)
                if challenge:
                    inaccessible_links.append({"url": brochures_url, "reason": challenge})
                    errors.append({"stage": brochures_url, "error": challenge})
                elif resp.status_code == 200:
                    discovered_docs.extend(parse_spectral_brochures_page(resp.text, base_url=brochures_url))
                else:
                    reason = f"HTTP {resp.status_code}"
                    inaccessible_links.append({"url": brochures_url, "reason": reason})
                    errors.append({"stage": brochures_url, "error": reason})
            except Exception as exc:
                inaccessible_links.append({"url": brochures_url, "reason": str(exc)})
                errors.append({"stage": brochures_url, "error": str(exc)})

        # 2. Add any user-supplied extra brochure/flipbook URLs
        for raw_u in extra_urls or []:
            u = str(raw_u).strip()
            if not u:
                continue
            is_pdf = urlparse(u).path.lower().endswith(".pdf") or ".pdf?" in u.lower()
            stem = _clean_doc_stem(Path(urlparse(u).path.rstrip("/")).stem or "Spectral_Brochure")
            if not stem.lower().startswith(("spectral", "catalogue", "brochure", "novol")):
                stem = f"Spectral_{stem}"
            discovered_docs.append(
                {
                    "title": stem.replace("_", " "),
                    "url": u,
                    "source_type": "pdf" if is_pdf else "flipbook",
                    "pdf_filename": f"{stem}.pdf",
                    "subfolder": _slugify(stem, max_len=48),
                }
            )

        # 3. Guarantee main Spectral FR flipbook is always included
        main_norm = SPECTRAL_BASE_URL.rstrip("/").lower()
        if not any(d["url"].rstrip("/").lower() == main_norm for d in discovered_docs):
            discovered_docs.insert(
                0,
                {
                    "title": "Catalogue Spectral FR",
                    "url": SPECTRAL_BASE_URL,
                    "source_type": "flipbook",
                    "pdf_filename": "Catalogue_Spectral_FR.pdf",
                    "subfolder": "catalogue_spectral_fr",
                },
            )

        # Deduplicate queue by normalized URL
        unique_docs: list[dict[str, str]] = []
        seen_q: set[str] = set()
        for d in discovered_docs:
            key = d["url"].rstrip("/").lower()
            if key not in seen_q:
                seen_q.add(key)
                unique_docs.append(d)

        catalogs_and_brochures: list[dict[str, Any]] = []
        all_products: list[dict[str, Any]] = []
        total_pages_downloaded = 0
        pdfs_saved = 0

        for doc_entry in unique_docs:
            if doc_entry["source_type"] == "pdf":
                pdf_file = ft_dir / doc_entry["pdf_filename"]
                try:
                    if delay_s > 0:
                        time.sleep(delay_s)
                    r_pdf = client.get(doc_entry["url"])
                    challenge = detect_antibot_challenge(r_pdf.status_code, r_pdf.text[:2048])
                    if challenge or r_pdf.status_code != 200 or not r_pdf.content.startswith(b"%PDF"):
                        reason = challenge or f"HTTP {r_pdf.status_code} (contenu non-PDF)"
                        inaccessible_links.append({"url": doc_entry["url"], "reason": reason})
                        errors.append({"stage": doc_entry["url"], "error": reason})
                        catalogs_and_brochures.append(
                            {
                                "title": doc_entry["title"],
                                "url": doc_entry["url"],
                                "source_type": "pdf",
                                "pages_count": 0,
                                "pdf_path": None,
                                "size_mb": 0.0,
                                "status": f"failed: {reason}",
                            }
                        )
                        continue
                    tmp_pdf = pdf_file.with_suffix(".pdf.tmp")
                    tmp_pdf.write_bytes(r_pdf.content)
                    os.replace(tmp_pdf, pdf_file)
                    pcount = _pdf_page_count(pdf_file) or 0
                    size_mb = round(pdf_file.stat().st_size / (1024.0 * 1024.0), 2)
                    pdfs_saved += 1
                    catalogs_and_brochures.append(
                        {
                            "title": doc_entry["title"],
                            "url": doc_entry["url"],
                            "source_type": "pdf",
                            "pages_count": pcount,
                            "pdf_path": str(pdf_file.relative_to(root)).replace("\\", "/"),
                            "size_mb": size_mb,
                            "status": "ok",
                        }
                    )
                except Exception as exc:
                    inaccessible_links.append({"url": doc_entry["url"], "reason": str(exc)})
                    errors.append({"stage": doc_entry["url"], "error": str(exc)})
            else:
                doc_rec, doc_products, doc_errs = _scrape_flipbook_document(
                    client,
                    doc_entry=doc_entry,
                    root=root,
                    photos_root=photos_dir,
                    pdf_dir=ft_dir,
                    delay_s=delay_s,
                    max_pages=limit,
                    max_pdf_width=max_pdf_width,
                    pdf_jpeg_quality=pdf_jpeg_quality,
                )
                catalogs_and_brochures.append(doc_rec)
                errors.extend(doc_errs)
                total_pages_downloaded += int(doc_rec.get("pages_downloaded") or 0)
                if doc_rec.get("pdf_path"):
                    pdfs_saved += 1
                if doc_rec["url"].rstrip("/").lower() == main_norm or not all_products:
                    all_products = doc_products

    limitations: list[str] = [
        "Les flipbooks digital.novol.info sont extraits à 100 % en planches HD (04_photos_plv_branding/photos_produits/Spectral/<catalogue>/) et compilés dans l'ordre exact en PDF optimisé (03_catalogues_ft_fds/Spectral/).",
    ]
    if inaccessible_links:
        limitations.append(
            "Certains liens (ex. novol.com/spectral/fr/catalogues-et-brochures/) sont protégés par un challenge anti-bot Cloudflare (HTTP 403) non contourné automatiquement : utiliser --spectral-brochures-html <page_enregistree.html> ou --spectral-extra-url pour aspirer les brochures complémentaires."
        )

    manifest = {
        "schema_version": "2.0",
        "scraper": "scrape_supplier_catalogs.py (crawl4ai-compatible)",
        "brand": "Novol / Spectral",
        "source_url": brochures_url,
        "primary_flipbook_url": SPECTRAL_BASE_URL,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "stats": {
            "catalogs_discovered": len(unique_docs),
            "pdfs_saved": pdfs_saved,
            "total_pages_downloaded": total_pages_downloaded,
            "total_products": len(all_products),
            "inaccessible_links_count": len(inaccessible_links),
            "errors_count": len(errors),
        },
        "catalogs_and_brochures": catalogs_and_brochures,
        "inaccessible_links": inaccessible_links,
        "notes_limitations": limitations,
        "errors": errors,
        "products": all_products,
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
    parser.add_argument("--limit", type=int, default=None, help="Limite optionnelle de produits/pages (debug).")
    parser.add_argument(
        "--spectral-brochures-html",
        type=Path,
        default=None,
        help="Fichier HTML local enregistré de novol.com/spectral/fr/catalogues-et-brochures/ (si Cloudflare bloque l'accès direct).",
    )
    parser.add_argument(
        "--spectral-extra-url",
        action="append",
        default=[],
        help="URL supplémentaire de PDF ou flipbook Spectral à télécharger/compiler (répétable).",
    )
    args = parser.parse_args(argv)

    results: dict[str, Any] = {}
    if args.source in ("all", "paintcar"):
        res_p = scrape_paintcar(args.root, delay_s=args.delay, limit=args.limit)
        results["paintcar"] = res_p["stats"]
        print("Paintcar :", json.dumps(res_p["stats"], ensure_ascii=False))
    if args.source in ("all", "spectral"):
        res_s = scrape_spectral(
            args.root,
            delay_s=args.delay,
            limit=args.limit,
            brochures_html_path=args.spectral_brochures_html,
            extra_urls=args.spectral_extra_url,
        )
        results["spectral"] = res_s["stats"]
        print("Spectral :", json.dumps(res_s["stats"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
