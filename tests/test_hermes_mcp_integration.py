"""Offline unit tests for Hermes MCP wiring (Pipelines 1+2+3) and Hermes GitOps config sync."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

import mcp_dsh_core
import mcp_vision_v2
from scripts.sync_hermes_config import (
    REQUIRED_HERMES_AUX_SLOTS,
    REQUIRED_LITELLM_MODELS,
    TEMPLATE_PATH,
    deploy_hermes_config,
    merge_hermes_config,
    validate_hermes_template,
)
from src.vision_v2.benchmark import create_synthetic_invoice_fixtures

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_mcp_vision_v2_and_unified_dsh_core_tools_offline(tmp_path: Path):
    text_pdf, _ = create_synthetic_invoice_fixtures(tmp_path)

    # All 8 unified tools declared across Pipelines 1, 2, 3
    for name in (
        "recall_4d_context",
        "search_and_crawl",
        "crawl_markdown",
        "analyze_document_vision_v2",
        "vision_v2_capabilities",
    ):
        assert name in mcp_dsh_core.UNIFIED_TOOL_NAMES

    # Direct MCP Vision v2 call on clean text PDF takes zero-cost deterministic fastpath
    raw_res = mcp_dsh_core.analyze_document_vision_v2(str(text_pdf), mode="hybrid")
    parsed = json.loads(raw_res)
    assert parsed["route_used"] == "pymupdf_deterministic"
    assert parsed["document"]["total_ht"] == 1240.0
    assert parsed["document"]["total_ttc"] == 1488.0
    assert parsed["validation"]["arithmetic_consistent"] is True
    assert parsed["cost"]["estimated_cost_usd"] == 0.0

    # Missing file returns clean structured JSON error instead of crashing MCP server
    err_res = json.loads(mcp_vision_v2.analyze_document_vision_v2(str(tmp_path / "missing.pdf")))
    assert err_res["status"] == "error"

    # SSRF guard remains enforced via unified MCP server
    ssrf_res = json.loads(mcp_dsh_core.crawl_markdown("http://127.0.0.1:4000/v1/models"))
    assert ssrf_res["status"] == "ssrf_blocked"


def test_hermes_template_schema_and_zero_secrets():
    tpl = yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8"))
    errors = validate_hermes_template(tpl)
    assert errors == []

    for slot in REQUIRED_HERMES_AUX_SLOTS:
        assert slot in tpl["auxiliary"]
    for alias in REQUIRED_LITELLM_MODELS:
        assert alias in tpl["providers"]["litellm"]["models"]
    assert tpl["providers"]["litellm"]["base_url"] == "http://localhost:4000/v1"
    assert "dsh-core" in tpl["mcp_servers"]

    # Validator rejects hardcoded API keys
    bad_tpl = {"auxiliary": tpl["auxiliary"], "providers": {"litellm": {"api_key": "sk-or-v1-leak"}}}
    bad_errs = validate_hermes_template(bad_tpl)
    assert any("Secret API" in e for e in bad_errs)


def test_sync_hermes_config_merges_nondestructively_and_backs_up(tmp_path: Path):
    hermes_home = tmp_path / "hermes"
    hermes_home.mkdir()
    existing_cfg = {
        "_config_version": 51,
        "model": {"default": "custom/model", "provider": "openrouter"},
        "providers": {"ollama": {"base_url": "http://localhost:11434/v1"}},
        "auxiliary": {"skills_hub": {"provider": "openrouter", "model": "xiaomi/mimo-v2.6-pro"}},
        "mcp_servers": {"other_tool": {"command": "echo", "args": ["ok"]}},
    }
    (hermes_home / "config.yaml").write_text(
        yaml.safe_dump(existing_cfg, sort_keys=False), encoding="utf-8"
    )
    (hermes_home / ".env").write_text("OPENROUTER_API_KEY=dummy-existing\n", encoding="utf-8")

    src_env = tmp_path / "dsh.env"
    src_env.write_text("LITELLM_MASTER_KEY=test-local-key-123\n", encoding="utf-8")

    res = deploy_hermes_config(
        hermes_home=hermes_home,
        source_env_path=src_env,
        dry_run=False,
    )
    assert res["backup_path"] is not None
    assert Path(res["backup_path"]).exists()
    assert res["env_litellm_key_status"] == "added"
    assert "litellm" in res["providers_registered"]
    assert "ollama" in res["providers_registered"]
    assert "dsh-core" in res["mcp_servers_registered"]
    assert "other_tool" in res["mcp_servers_registered"]

    final_cfg = yaml.safe_load((hermes_home / "config.yaml").read_text(encoding="utf-8"))
    assert final_cfg["_config_version"] == 51
    assert final_cfg["model"]["default"] == "custom/model"
    assert "skills_hub" in final_cfg["auxiliary"]
    assert "background_review" in final_cfg["auxiliary"]
    assert "goal_judge" in final_cfg["auxiliary"]
    assert "monitor" in final_cfg["auxiliary"]

    env_txt = (hermes_home / ".env").read_text(encoding="utf-8")
    assert "OPENROUTER_API_KEY=dummy-existing" in env_txt
    assert "LITELLM_MASTER_KEY=test-local-key-123" in env_txt


def test_mcp_config_json_exposes_unified_and_vision_servers_without_bom():
    raw_bytes = (REPO_ROOT / "mcp_config.json").read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf"), "mcp_config.json ne doit pas contenir de BOM UTF-8"
    cfg = json.loads(raw_bytes.decode("utf-8"))
    servers = cfg["mcpServers"]
    assert "dsh-core" in servers
    assert "dsh-memory-4d" in servers
    assert "dsh-search-crawl" in servers
    assert "dsh-vision-v2" in servers
