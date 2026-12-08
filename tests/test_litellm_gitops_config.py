"""Unit tests for LiteLLM GitOps config (DRH IA Matrix 06/12/2026) and role-* routing."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

from config.litellm.build_litellm_config import (
    CONFIG_DIR,
    REQUIRED_ROLE_ALIASES,
    _validate_merged,
    build_config,
    write_generated_config,
)
import dsh_harness
import model_router
import orchestrator
import router as legacy_router
from agents.coder_agent import CoderAgent
from agents.skill_creator_agent import SkillCreatorAgent
from agents.summary_agent import SummaryAgent
from agents.teacher_student_agent import TeacherStudentMetric

REPO_ROOT = Path(__file__).resolve().parent.parent


def _models_by_name(config: dict) -> dict[str, dict]:
    return {entry["model_name"]: entry for entry in config["model_list"]}


@pytest.mark.parametrize("profile", ["rog_flow", "epyc"])
def test_build_config_contains_all_seven_mandatory_role_aliases(profile: str):
    merged = build_config(profile)
    by_name = _models_by_name(merged)

    for alias in REQUIRED_ROLE_ALIASES:
        assert alias in by_name, f"Missing required alias {alias} for profile {profile}"

    settings = merged["litellm_settings"]
    assert "langfuse" in settings.get("success_callback", [])
    assert "langfuse" in settings.get("failure_callback", [])
    assert merged["general_settings"]["master_key"] == "os.environ/LITELLM_MASTER_KEY"


def test_rog_flow_enforces_6gb_vram_and_forbids_nemotron_30b():
    merged = build_config("rog_flow")
    by_name = _models_by_name(merged)

    # Local light entries must strictly obey <= 6 GB VRAM
    for name in ("role-router", "role-fast", "role-coder-local", "role-embed", "role-rerank"):
        assert name in by_name
        info = by_name[name]["model_info"]
        assert info["tier"] == "local_light"
        assert float(info["max_vram_gb"]) <= 6.0

    # Cloud-inherited high/max roles stay on OpenRouter
    for cloud_role in ("role-planner", "role-architect", "role-vision", "role-coder"):
        params = by_name[cloud_role]["litellm_params"]
        assert params["api_base"] == "https://openrouter.ai/api/v1"
        assert params["api_key"] == "os.environ/OPENROUTER_API_KEY"

    # Nemotron 30B must never be selected locally on ROG Flow
    for entry in merged["model_list"]:
        model_ref = str(entry["litellm_params"].get("model", "")).lower()
        assert "nemotron" not in model_ref


def test_rog_flow_validator_rejects_vram_overflow_and_nemotron_30b():
    merged = build_config("rog_flow")

    bad_vram = {
        **merged,
        "model_list": [
            *merged["model_list"],
            {
                "model_name": "role-extra-heavy",
                "litellm_params": {"model": "ollama/heavy:30b"},
                "model_info": {"tier": "local_light", "max_vram_gb": 12},
            },
        ],
    }
    with pytest.raises(ValueError, match="VRAM budget exceeded"):
        _validate_merged("rog_flow", bad_vram, {"vram_budget_gb": 6})

    bad_nemotron = {
        **merged,
        "model_list": [
            *merged["model_list"],
            {
                "model_name": "role-bad-rag",
                "litellm_params": {"model": "ollama/nemotron-3.5-lightning:30b"},
                "model_info": {"tier": "local_light", "max_vram_gb": 6},
            },
        ],
    }
    with pytest.raises(ValueError, match="Forbidden model pattern"):
        _validate_merged(
            "rog_flow",
            bad_nemotron,
            {
                "vram_budget_gb": 6,
                "forbidden_local_patterns": ["*nemotron-3.5-lightning*"],
            },
        )


def test_epyc_zero_swap_and_cloud_architect_vision():
    merged = build_config("epyc")
    by_name = _models_by_name(merged)

    resident_model = by_name["role-planner"]["litellm_params"]["model"]
    assert resident_model == "os.environ/LITELLM_EPYC_PLANNER_LOCAL_MODEL"
    assert by_name["role-router"]["litellm_params"]["model"] == resident_model
    assert by_name["role-fast"]["litellm_params"]["model"] == resident_model
    assert by_name["role-router"]["model_info"].get("zero_swap") is True
    assert by_name["role-fast"]["model_info"].get("zero_swap") is True

    assert "role-coder-ui" in by_name
    assert "role-fast-tile" in by_name
    assert by_name["role-embed"]["model_info"].get("gpu_slot") == 0
    assert by_name["role-rerank"]["model_info"].get("gpu_slot") == 0
    assert by_name["role-rag"]["litellm_params"]["model"] == "os.environ/LITELLM_EPYC_RAG_LOCAL_MODEL"

    # Architect and vision inherit Base Cloud Commune (OpenRouter)
    for cloud_role in ("role-architect", "role-vision"):
        assert by_name[cloud_role]["litellm_params"]["api_base"] == "https://openrouter.ai/api/v1"


@pytest.mark.parametrize("profile", ["rog_flow", "epyc"])
def test_write_generated_config_produces_valid_yaml(tmp_path: Path, profile: str):
    out = write_generated_config(profile, output_path=tmp_path / f"litellm_{profile}.yaml")
    assert out.exists()
    content = out.read_text(encoding="utf-8")
    assert f"profile={profile}" in content
    parsed = yaml.safe_load(content)
    assert set(REQUIRED_ROLE_ALIASES).issubset(_models_by_name(parsed).keys())


def test_env_example_declares_all_litellm_env_vars_and_drops_legacy_models():
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    declared_vars = set(re.findall(r"^([A-Z0-9_]+)=", env_example, flags=re.MULTILINE))

    referenced_vars: set[str] = set()
    for yaml_name in ("litellm_cloud_common.yaml", "overlay_rog_flow.yaml", "overlay_epyc.yaml"):
        raw = (CONFIG_DIR / yaml_name).read_text(encoding="utf-8")
        referenced_vars.update(re.findall(r"os\.environ/([A-Z0-9_]+)", raw))

    missing = sorted(referenced_vars - declared_vars)
    assert not missing, f"Variables referenced in LiteLLM YAML missing from .env.example: {missing}"

    assert "BASE_MODEL=qwen3.5:9b" not in env_example
    assert "EXPERT_MODEL=qwen3.6:27b" not in env_example
    assert "APD_SIREN=" not in env_example


def test_docker_compose_declares_litellm_proxy_on_port_4000():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "litellm" in compose["services"]
    litellm_svc = compose["services"]["litellm"]
    assert "4000:4000" in litellm_svc["ports"]
    assert any(".generated_config.yaml" in str(vol) for vol in litellm_svc["volumes"])


def test_opencode_and_routing_modules_use_litellm_role_aliases_offline():
    assert model_router.resolve_litellm_base_url({}) == "http://localhost:4000/v1"
    assert model_router.resolve_litellm_alias("role-coder") == "role-coder"
    assert model_router.resolve_litellm_alias(model_router.ModelRole.CODING) == "role-coder"
    assert len(model_router.LITELLM_ROLE_ALIASES) == 7

    opencode = json.loads((REPO_ROOT / "opencode.json").read_text(encoding="utf-8"))
    assert opencode["model"] == "litellm/role-coder"
    assert opencode["provider"]["litellm"]["options"]["baseURL"] == "http://localhost:4000/v1"
    for alias in REQUIRED_ROLE_ALIASES:
        assert alias in opencode["provider"]["litellm"]["models"]

    assert dsh_harness.HERMES_ROLE == "role-router"
    assert dsh_harness.DSH_PLANNER_ROLE == "role-planner"
    assert dsh_harness.CODER_ROLE == "role-coder"
    assert dsh_harness.ARCHITECT_ROLE == "role-architect"
    assert dsh_harness.LITELLM_API_BASE == "http://localhost:4000/v1"

    hermes_out = orchestrator.node_hermes_loop1({"task": "test code", "invoke_live_llm": False})
    assert "role-router" in hermes_out["loop1_hermes_plan"]
    assert orchestrator.call_openrouter_or_local is orchestrator.call_litellm

    assert legacy_router.MODELS_REGISTRY["executor_fast"] == "role-fast"
    assert legacy_router.MODELS_REGISTRY["reasoning_expert"] == "role-planner"
    assert legacy_router.MODELS_REGISTRY["supervisor_cloud"] == "role-architect"

    coder = CoderAgent()
    assert coder.junior_model == "role-coder"
    assert coder.senior_model == "role-architect"
    assert coder.api_url == "http://localhost:4000/v1/chat/completions"

    summary = SummaryAgent()
    assert summary.model_name == "role-fast"
    assert summary.api_url == "http://localhost:4000/v1/chat/completions"

    metric = TeacherStudentMetric(workflow="test", task="check")
    assert metric.base_model == "role-fast"

    skill_creator = SkillCreatorAgent(skills_repo=None)
    assert skill_creator.creator_role == "role-architect"
    assert skill_creator.model_name == "role-architect"
    assert skill_creator.embed_model == "role-embed"
    assert skill_creator.chat_url == "http://localhost:4000/v1/chat/completions"
    assert skill_creator.embed_url == "http://localhost:4000/v1/embeddings"
