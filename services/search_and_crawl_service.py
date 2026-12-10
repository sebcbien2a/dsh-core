"""Service unifié Recherche Web & Scraping propre (Pipeline 2 : SearXNG + Crawl4AI).

Remplace l'ancien proxy ``mcp_scrape.py`` par une architecture propre :
- Recherche web gratuite sans clé API via SearXNG JSON (``SEARXNG_URL``, défaut :8088)
- Extraction Markdown propre (JS/Playwright inclus) via Crawl4AI (``CRAWL4AI_URL``, défaut :11235)
- Nettoyage anti-bruit & plafonnement de taille (préserve la fenêtre de contexte des agents)
- Garde-fou SSRF strict bloquant toute IP locale, privée, link-local, loopback ou métadonnées cloud.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import time
from typing import Any, Optional
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

load_dotenv()

DEFAULT_SEARXNG_URL = os.getenv("SEARXNG_URL", "http://localhost:8088").rstrip("/")
DEFAULT_CRAWL4AI_URL = os.getenv("CRAWL4AI_URL", "http://localhost:11235").rstrip("/")
DEFAULT_DOCKGE_URL = os.getenv("DOCKGE_URL", "http://localhost:5001").rstrip("/")
DEFAULT_MAX_CHARS = 12_000

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "host.docker.internal",
        "gateway.docker.internal",
        "metadata.google.internal",
        "metadata",
        "ip6-localhost",
        "ip6-loopback",
    }
)
_BLOCKED_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".arpa")

_NOISE_LINE_PATTERNS = (
    re.compile(r"^\s*(?:accepter\s+tous?\s+les\s+cookies?|accept\s+all\s+cookies?|gérer\s+les\s+cookies?|manage\s+cookies?)\s*$", re.I),
    re.compile(r"^\s*(?:skip\s+to\s+(?:main\s+)?content|aller\s+au\s+contenu(?:\s+principal)?)\s*$", re.I),
    re.compile(r"^\s*(?:privacy\s+policy|politique\s+de\s+confidentialit[ée]|mentions\s+l[ée]gales|cookies?)\s*$", re.I),
)


class SSRFBlockedError(ValueError):
    """Raised when a URL targets a private, loopback, link-local, or disallowed endpoint."""


def _is_ip_public(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True strictly if the IP address is globally routable (not private/loopback/CGNAT)."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if not ip_obj.is_global:
        return False
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return False
    # Explicitly block CGNAT 100.64.0.0/10
    if isinstance(ip_obj, ipaddress.IPv4Address):
        if ip_obj in ipaddress.IPv4Network("100.64.0.0/10"):
            return False
    return True


def validate_public_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate that ``url`` is an external HTTP(S) URL with zero SSRF exposure.

    Blocks non-HTTP(S) schemes, credentials in URL, localhost/internal hostnames,
    literal private/loopback/link-local/metadata IPs, and DNS resolutions pointing
    to non-public IP addresses.
    """
    raw = str(url or "").strip()
    if not raw:
        raise SSRFBlockedError("URL vide refusée.")

    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        raise SSRFBlockedError(f"Schéma interdit ({parsed.scheme!r}) : seuls http et https sont autorisés.")
    if parsed.username or parsed.password:
        raise SSRFBlockedError("Identifiants intégrés dans l'URL interdits (garde-fou SSRF).")

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise SSRFBlockedError("Nom d'hôte manquant dans l'URL.")
    if hostname in _BLOCKED_HOSTNAMES or any(hostname.endswith(sfx) for sfx in _BLOCKED_SUFFIXES):
        raise SSRFBlockedError(f"Hôte interne/local bloqué par garde-fou SSRF : {hostname}")

    # Direct IP literal check
    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if not _is_ip_public(ip_literal):
            raise SSRFBlockedError(f"Adresse IP non publique bloquée par garde-fou SSRF : {hostname}")
        return raw

    # DNS resolution check to prevent internal hostnames / DNS rebinding
    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        try:
            addrinfos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise SSRFBlockedError(f"Résolution DNS impossible pour {hostname} : {exc}") from exc
        resolved_ips = {info[4][0] for info in addrinfos if info and info[4]}
        if not resolved_ips:
            raise SSRFBlockedError(f"Aucune adresse IP résolue pour {hostname}.")
        for ip_str in resolved_ips:
            ip_obj = ipaddress.ip_address(ip_str.split("%")[0])
            if not _is_ip_public(ip_obj):
                raise SSRFBlockedError(
                    f"Hôte '{hostname}' résolu vers une IP privée/locale ({ip_str}) — bloqué par garde-fou SSRF."
                )

    return raw


def detect_antibot_text(text: str) -> Optional[str]:
    """Detect Cloudflare/CAPTCHA challenge pages cleanly without attempting any bypass."""
    low = (text or "").lower()
    if (
        "challenges.cloudflare.com" in low
        or "just a moment..." in low
        or "verify you are human" in low
        or "cf-turnstile" in low
        or "enable javascript and cookies to continue" in low
    ):
        return "Protection anti-bot / Cloudflare détectée (non contournée)"
    return None


def clean_markdown(raw_markdown: str, *, max_chars: int = DEFAULT_MAX_CHARS) -> tuple[str, bool]:
    """Strip common web noise (data URIs, cookie banners, empty nav) and enforce context cap."""
    text = str(raw_markdown or "")
    # Remove invisible control/zero-width chars and inline base64 data images
    text = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text)
    text = re.sub(r"!\[[^\]]*\]\(data:image/[^)]+\)", "", text)
    text = re.sub(r"data:image/[a-zA-Z0-9+.-]+;base64,[A-Za-z0-9+/=]{40,}", "[image-base64-omise]", text)

    cleaned_lines: list[str] = []
    prev_blank = False
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            if not prev_blank and cleaned_lines:
                cleaned_lines.append("")
                prev_blank = True
            continue
        if any(pat.match(stripped) for pat in _NOISE_LINE_PATTERNS):
            continue
        # Drop pure decorative separator lines of excessive length
        if re.fullmatch(r"[-_*=]{12,}", stripped):
            continue
        cleaned_lines.append(line)
        prev_blank = False

    result = "\n".join(cleaned_lines).strip()
    result = re.sub(r"\n{3,}", "\n\n", result)

    limit = max(200, int(max_chars))
    if len(result) > limit:
        cut = result[:limit].rsplit("\n", 1)[0].strip() or result[:limit]
        result = f"{cut}\n\n[... contenu tronqué à {limit} caractères pour préserver le contexte ...]"
        return result, True
    return result, False


def search_web_searxng(
    query: str,
    *,
    max_results: int = 5,
    language: str = "fr",
    categories: str = "general",
    searxng_url: Optional[str] = None,
    timeout: float = 20.0,
    http_client: Optional[httpx.Client] = None,
) -> dict[str, Any]:
    """Query local SearXNG JSON API and return sanitized public web search results."""
    q = str(query or "").strip()
    if not q:
        raise ValueError("La requête de recherche ne peut pas être vide.")

    base = (searxng_url or os.getenv("SEARXNG_URL", DEFAULT_SEARXNG_URL)).rstrip("/")
    params = {
        "q": q,
        "format": "json",
        "language": language,
        "categories": categories,
    }
    t0 = time.perf_counter()
    if http_client is not None:
        resp = http_client.get(f"{base}/search", params=params, timeout=timeout)
    else:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.get(f"{base}/search", params=params)
    resp.raise_for_status()
    payload = resp.json()
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for item in payload.get("results") or []:
        url = str(item.get("url") or "").strip()
        if not url or url in seen_urls:
            continue
        try:
            validate_public_url(url, resolve_dns=False)
        except SSRFBlockedError:
            continue
        seen_urls.add(url)
        results.append(
            {
                "title": str(item.get("title") or "").strip(),
                "url": url,
                "snippet": re.sub(r"\s+", " ", str(item.get("content") or "")).strip()[:400],
                "engine": str(item.get("engine") or ""),
                "score": round(float(item.get("score") or 0.0), 4),
            }
        )
        if len(results) >= max(1, int(max_results)):
            break

    return {
        "query": q,
        "searxng_url": base,
        "results_count": len(results),
        "elapsed_ms": elapsed_ms,
        "results": results,
    }


def _extract_markdown_from_crawl4ai_payload(data: dict[str, Any]) -> tuple[str, str]:
    """Extract (title, markdown) from Crawl4AI REST API response formats."""
    results = data.get("results")
    item: dict[str, Any] = {}
    if isinstance(results, list) and results:
        first = results[0]
        if isinstance(first, dict):
            item = first
    elif isinstance(data.get("result"), dict):
        item = data["result"]
    elif isinstance(data, dict):
        item = data

    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    title = str(meta.get("title") or item.get("title") or "").strip()

    md_field = item.get("markdown")
    markdown = ""
    if isinstance(md_field, dict):
        markdown = str(
            md_field.get("fit_markdown")
            or md_field.get("markdown_with_citations")
            or md_field.get("raw_markdown")
            or ""
        )
    elif isinstance(md_field, str):
        markdown = md_field
    if not markdown:
        markdown = str(item.get("fit_markdown") or item.get("raw_markdown") or item.get("cleaned_html") or "")
    return title, markdown


def _crawl4ai_headers(api_token: Optional[str] = None) -> dict[str, str]:
    token = api_token if api_token is not None else os.getenv("CRAWL4AI_API_TOKEN", "")
    token = str(token or "").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}


def crawl_url_markdown(
    url: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    crawl4ai_url: Optional[str] = None,
    api_token: Optional[str] = None,
    timeout: float = 45.0,
    resolve_dns: bool = True,
    http_client: Optional[httpx.Client] = None,
) -> dict[str, Any]:
    """Crawl a validated public URL via Crawl4AI and return clean bounded Markdown."""
    safe_url = validate_public_url(url, resolve_dns=resolve_dns)
    base = (crawl4ai_url or os.getenv("CRAWL4AI_URL", DEFAULT_CRAWL4AI_URL)).rstrip("/")
    headers = _crawl4ai_headers(api_token)
    body = {
        "urls": [safe_url],
        "priority": 10,
    }
    t0 = time.perf_counter()

    def _exec(client: httpx.Client) -> dict[str, Any]:
        resp = client.post(f"{base}/crawl", json=body, headers=headers, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        # Handle async task_id pattern if Crawl4AI queues the job
        task_id = data.get("task_id") if isinstance(data, dict) and not data.get("results") else None
        if task_id:
            deadline = time.perf_counter() + timeout
            while time.perf_counter() < deadline:
                poll = client.get(f"{base}/task/{task_id}", headers=headers, timeout=15.0)
                poll.raise_for_status()
                pdata = poll.json()
                status = str(pdata.get("status") or "").lower()
                if status in ("completed", "done", "success"):
                    return pdata
                if status in ("failed", "error"):
                    raise RuntimeError(f"Crawl4AI task failed: {pdata}")
                time.sleep(0.6)
            raise TimeoutError(f"Crawl4AI task {task_id} timed out")
        return data

    if http_client is not None:
        raw_payload = _exec(http_client)
    else:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            raw_payload = _exec(client)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    title, raw_md = _extract_markdown_from_crawl4ai_payload(raw_payload)
    blocked = detect_antibot_text(f"{title}\n{raw_md[:1200]}")
    cleaned_md, truncated = clean_markdown(raw_md, max_chars=max_chars)

    return {
        "url": safe_url,
        "title": title,
        "status": "blocked_antibot" if blocked else "ok",
        "blocked_reason": blocked,
        "chars": len(cleaned_md),
        "truncated": truncated,
        "elapsed_ms": elapsed_ms,
        "markdown": cleaned_md,
    }


def search_and_crawl(
    query: str,
    *,
    max_results: int = 5,
    crawl_top: int = 2,
    language: str = "fr",
    max_chars_per_page: int = 8_000,
    searxng_url: Optional[str] = None,
    crawl4ai_url: Optional[str] = None,
    resolve_dns: bool = True,
    http_client: Optional[httpx.Client] = None,
) -> dict[str, Any]:
    """End-to-end Pipeline 2: SearXNG web search + Crawl4AI Markdown extraction."""
    t0 = time.perf_counter()
    search_res = search_web_searxng(
        query,
        max_results=max_results,
        language=language,
        searxng_url=searxng_url,
        http_client=http_client,
    )

    crawled: list[dict[str, Any]] = []
    for hit in search_res["results"][: max(0, int(crawl_top))]:
        url = hit["url"]
        try:
            page = crawl_url_markdown(
                url,
                max_chars=max_chars_per_page,
                crawl4ai_url=crawl4ai_url,
                resolve_dns=resolve_dns,
                http_client=http_client,
            )
            crawled.append(page)
        except Exception as exc:
            crawled.append(
                {
                    "url": url,
                    "title": hit.get("title", ""),
                    "status": "error",
                    "error": str(exc),
                    "chars": 0,
                    "truncated": False,
                    "elapsed_ms": 0.0,
                    "markdown": "",
                }
            )

    total_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "query": search_res["query"],
        "searxng_ms": search_res["elapsed_ms"],
        "total_elapsed_ms": total_ms,
        "results_count": search_res["results_count"],
        "results": search_res["results"],
        "crawled_pages": crawled,
    }


def check_pipeline2_health(
    *,
    searxng_url: Optional[str] = None,
    crawl4ai_url: Optional[str] = None,
    dockge_url: Optional[str] = None,
) -> dict[str, Any]:
    """Check live availability of SearXNG JSON, Crawl4AI health, and Dockge UI."""
    sx = (searxng_url or os.getenv("SEARXNG_URL", DEFAULT_SEARXNG_URL)).rstrip("/")
    c4 = (crawl4ai_url or os.getenv("CRAWL4AI_URL", DEFAULT_CRAWL4AI_URL)).rstrip("/")
    dk = (dockge_url or os.getenv("DOCKGE_URL", DEFAULT_DOCKGE_URL)).rstrip("/")

    report: dict[str, Any] = {}
    with httpx.Client(timeout=10.0, follow_redirects=True) as client:
        try:
            r = client.get(f"{sx}/search", params={"q": "test", "format": "json"})
            ok = r.status_code == 200 and isinstance(r.json().get("results"), list)
            report["searxng"] = {"url": sx, "status_code": r.status_code, "json_ok": ok}
        except Exception as exc:
            report["searxng"] = {"url": sx, "error": str(exc), "json_ok": False}

        try:
            r = client.get(f"{c4}/health", headers=_crawl4ai_headers())
            report["crawl4ai"] = {
                "url": c4,
                "status_code": r.status_code,
                "ok": r.status_code == 200,
                "body": r.text[:120],
            }
        except Exception as exc:
            report["crawl4ai"] = {"url": c4, "error": str(exc), "ok": False}

        try:
            r = client.get(dk)
            report["dockge"] = {
                "url": dk,
                "status_code": r.status_code,
                "ok": r.status_code == 200,
            }
        except Exception as exc:
            report["dockge"] = {"url": dk, "error": str(exc), "ok": False}

    return report
