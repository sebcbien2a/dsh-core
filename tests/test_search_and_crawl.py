"""Offline unit tests for Pipeline 2 — SearXNG + Crawl4AI + Dockge + SSRF guardrail."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import httpx
import pytest
import yaml

import mcp_search_crawl
from services.search_and_crawl_service import (
    SSRFBlockedError,
    clean_markdown,
    crawl_url_markdown,
    search_and_crawl,
    search_web_searxng,
    validate_public_url,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "file:///C:/Windows/win.ini",
        "ftp://example.com/file.txt",
        "http://user:pass@example.com/",
        "http://localhost:8088/search",
        "http://127.0.0.1:4000/v1/models",
        "http://0.0.0.0:6333/collections",
        "http://10.0.0.1/admin",
        "http://172.16.0.10/secret",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.5/",
        "http://[::1]:8000/",
        "http://[::ffff:127.0.0.1]/",
        "http://host.docker.internal:11434/api/tags",
        "http://metadata.google.internal/",
        "http://nas.local/share",
    ],
)
def test_ssrf_guardrail_blocks_local_private_and_disallowed_urls(bad_url: str):
    with pytest.raises(SSRFBlockedError):
        validate_public_url(bad_url, resolve_dns=False)


def test_ssrf_guardrail_blocks_dns_rebinding_to_private_ip(monkeypatch):
    def _fake_getaddrinfo(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.42", port))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    with pytest.raises(SSRFBlockedError, match="IP privée/locale"):
        validate_public_url("https://rebind.example.com/page", resolve_dns=True)


def test_ssrf_guardrail_allows_public_https_url(monkeypatch):
    def _fake_getaddrinfo(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    assert (
        validate_public_url("https://paint-car.com/fr/boutique/", resolve_dns=True)
        == "https://paint-car.com/fr/boutique/"
    )


def test_clean_markdown_strips_noise_and_caps_context():
    raw = (
        "Accepter tous les cookies\n\n"
        "# Vernis EFFICLEAR\n\n"
        "![logo](data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAA)\n\n"
        "====================\n"
        "Vernis UHS séchage rapide.\n\n\n\n"
        "Politique de confidentialité\n"
        + ("Ligne technique importante.\n" * 60)
    )
    cleaned, truncated = clean_markdown(raw, max_chars=350)
    assert "Accepter tous les cookies" not in cleaned
    assert "data:image/png" not in cleaned
    assert "Politique de confidentialité" not in cleaned
    assert "# Vernis EFFICLEAR" in cleaned
    assert truncated is True
    assert "tronqué à 350 caractères" in cleaned


def test_search_and_crawl_e2e_with_mocked_searxng_and_crawl4ai(monkeypatch):
    def _fake_getaddrinfo(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            assert request.url.params.get("format") == "json"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Internal Leak Should Be Filtered",
                            "url": "http://127.0.0.1:6333/collections",
                            "content": "private",
                            "engine": "mock",
                            "score": 9.9,
                        },
                        {
                            "title": "EFFICLEAR — PaintCar",
                            "url": "https://paint-car.com/fr/productos/vernis/efficlear/",
                            "content": "Vernis acrylique UHS séchage rapide.",
                            "engine": "duckduckgo",
                            "score": 1.5,
                        },
                    ]
                },
            )
        if request.url.path == "/crawl":
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["urls"] == ["https://paint-car.com/fr/productos/vernis/efficlear/"]
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "metadata": {"title": "EFFICLEAR — PaintCar"},
                            "markdown": {
                                "fit_markdown": (
                                    "Accepter tous les cookies\n\n"
                                    "# EFFICLEAR\n\n"
                                    "Vernis UHS 2:1 haute brillance. Cod. 3303170."
                                )
                            },
                        }
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    with httpx.Client(transport=transport) as mock_client:
        sx = search_web_searxng(
            "Paintcar Efficlear",
            searxng_url="http://searxng.test",
            http_client=mock_client,
        )
        assert sx["results_count"] == 1
        assert sx["results"][0]["url"] == "https://paint-car.com/fr/productos/vernis/efficlear/"

        cr = crawl_url_markdown(
            "https://paint-car.com/fr/productos/vernis/efficlear/",
            crawl4ai_url="http://crawl4ai.test",
            http_client=mock_client,
        )
        assert cr["status"] == "ok"
        assert "Vernis UHS 2:1" in cr["markdown"]
        assert "Accepter tous les cookies" not in cr["markdown"]

        e2e = search_and_crawl(
            "Paintcar Efficlear",
            crawl_top=1,
            searxng_url="http://searxng.test",
            crawl4ai_url="http://crawl4ai.test",
            http_client=mock_client,
        )
        assert e2e["results_count"] == 1
        assert len(e2e["crawled_pages"]) == 1
        assert e2e["crawled_pages"][0]["status"] == "ok"
        assert "Cod. 3303170" in e2e["crawled_pages"][0]["markdown"]


def test_mcp_and_docker_compose_pipeline2_wiring():
    # Legacy mcp_scrape.py cleanly removed
    assert not (REPO_ROOT / "mcp_scrape.py").exists()
    assert (REPO_ROOT / "mcp_search_crawl.py").exists()

    # MCP server registered in mcp_config.json
    mcp_cfg = json.loads((REPO_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
    assert "dsh-search-crawl" in mcp_cfg["mcpServers"]
    assert "mcp_search_crawl.py" in mcp_cfg["mcpServers"]["dsh-search-crawl"]["args"][0]
    assert "dsh-vault" in mcp_cfg["mcpServers"]["dsh-memory-4d"]["env"]["OBSIDIAN_VAULT_PATH"]

    # MCP tool blocks SSRF gracefully without crashing
    blocked_json = json.loads(mcp_search_crawl.crawl_markdown("http://127.0.0.1:4000/v1/models"))
    assert blocked_json["status"] == "ssrf_blocked"

    # Docker Compose declares searxng, crawl4ai, dockge
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    svcs = compose["services"]
    assert "searxng" in svcs and "8088:8080" in svcs["searxng"]["ports"]
    assert "crawl4ai" in svcs and "11235:11235" in svcs["crawl4ai"]["ports"]
    assert "dockge" in svcs and "5001:5001" in svcs["dockge"]["ports"]

    # SearXNG settings.yml explicitly enables JSON format
    sx_cfg = yaml.safe_load((REPO_ROOT / "config/searxng/settings.yml").read_text(encoding="utf-8"))
    assert "json" in sx_cfg["search"]["formats"]
    assert "html" in sx_cfg["search"]["formats"]
