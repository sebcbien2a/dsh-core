"""Unit tests for Hermes auxiliary aliases, compositions.yaml, VRAM guardrails, and DSH Tuile Switcher UI."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from config.litellm.build_litellm_config import (
    REQUIRED_AUX_ALIASES,
    _validate_merged,
    build_config,
)
from scripts.tuile_switcher_app import create_app
from services.tuile_switcher_service import (
    append_drh_trial_note,
    apply_tile,
    dry_run_hermes_config,
    generate_hermes_auxiliary_config,
    load_compositions_registry,
    resolve_tile_view,
    validate_vram_guardrails,
)


@pytest.mark.parametrize("profile", ["rog_flow", "epyc"])
def test_litellm_includes_hermes_auxiliary_aliases(profile: str):
    merged = build_config(profile)
    by_name = {m["model_name"]: m for m in merged["model_list"]}

    for alias in REQUIRED_AUX_ALIASES:
        assert alias in by_name, f"Missing auxiliary alias {alias} in {profile}"

    if profile == "rog_flow":
        nano = by_name["role-aux-nano"]
        assert float(nano["model_info"]["max_vram_gb"]) <= 4.0
        assert nano["model_info"]["thinking"] is False
    else:
        assert by_name["role-aux-nano"]["model_info"]["zero_swap"] is True
        assert by_name["role-aux-mid"]["model_info"]["zero_swap"] is True
        assert by_name["role-review"]["model_info"]["zero_swap"] is True

    # DRH v1.7 : 5th dedicated auxiliary alias role-aux-compression
    comp = by_name["role-aux-compression"]
    assert comp["model_info"]["cloud_mandatory"] is True
    assert comp["model_info"]["context_length"] == 1048576
    assert comp["model_info"]["never_fallback_to_main"] is True
    assert "openrouter.ai" in comp["litellm_params"]["api_base"]
    assert "compression" not in (by_name["role-aux-mid"]["model_info"].get("hermes_slots") or [])
    assert "role-aux-compression-fallback" in by_name

    # DRH v1.7 : MoA topology on role-architect
    moa = by_name["role-architect"]["model_info"]["moa_topology"]
    assert moa["version"] == "v1.7"
    assert moa["aggregator"] == "MiMo-V2.6-Pro"
    assert moa["fanout"] == "user_turn"
    ref_names = {r["name"] for r in moa["references"]}
    assert ref_names == {"Hy4", "Kimi K3.1 Pro"}
    assert all(r["reasoning_effort"] == "high" for r in moa["references"])
    assert "role-architect-aggregator" in by_name


def test_epyc_validator_forbids_simultaneous_local_qwen4_with_deepseek():
    merged = build_config("epyc")
    bad_models = []
    for entry in merged["model_list"]:
        if entry["model_name"] == "role-aux-mid":
            bad_models.append(
                {
                    "model_name": "role-aux-mid",
                    "litellm_params": {
                        "model": "os.environ/LITELLM_EPYC_AUX_LOCAL_MODEL",
                        "api_base": "os.environ/OLLAMA_API_BASE",
                    },
                    "model_info": {"tier": "local_tile"},
                }
            )
        else:
            bad_models.append(entry)
    with pytest.raises(ValueError, match="EPYC VRAM guardrail"):
        _validate_merged("epyc", {**merged, "model_list": bad_models}, {})


def test_compositions_registry_structure_and_hermes_mapping():
    reg = load_compositions_registry()
    comps = reg["compositions"]
    assert len(comps) == 7
    ids = [c["id"] for c in comps]
    assert ids == [
        "comp_1_site_code",
        "comp_2_catalogue",
        "comp_3_plv",
        "comp_4_tarifs",
        "comp_5_compta_apd",
        "comp_6_media_comfyui",
        "comp_7_banc_essai_drh",
    ]
    assert comps[1]["supports_phase2_comfyui_option"] is True
    assert "drh_bench_matrix" in comps[6]

    aux = reg["hermes_auxiliary_mapping"]
    assert aux["idle_vram_mb"] == 0
    assert set(aux["hidden_from_desktop_ui"]) == {
        "background_review",
        "goal_judge",
        "monitor",
    }

    slots_by_name = {s["slot"]: s for s in aux["slots"]}
    for hidden_slot in ("background_review", "goal_judge", "monitor"):
        assert hidden_slot in slots_by_name
        assert slots_by_name[hidden_slot]["hidden_from_desktop_ui"] is True

    excluded = {e["slot"] for e in aux["excluded_non_llm_slots"]}
    assert excluded == {"web_extract", "skills_hub", "session_search"}
    assert excluded.isdisjoint(slots_by_name.keys())


def test_vram_guardrails_rog_flow_and_epyc():
    reg = load_compositions_registry()

    # Valid ROG Flow standard tile
    ok_rog = validate_vram_guardrails(
        reg, machine="rog_flow", composition_id="comp_1_site_code", tier="high"
    )
    assert ok_rog.ok is True
    assert ok_rog.estimated_vram_gb <= 6.0

    # Forbidden Phase 2 ComfyUI 48 GB on ROG Flow
    bad_p2 = validate_vram_guardrails(
        reg,
        machine="rog_flow",
        composition_id="comp_2_catalogue",
        tier="high",
        phase2_comfyui=True,
    )
    assert bad_p2.ok is False
    assert any("Phase 2 ComfyUI" in v for v in bad_p2.violations)

    # Forbidden Nemotron 30B challenger on ROG Flow
    bad_nemotron = validate_vram_guardrails(
        reg,
        machine="rog_flow",
        composition_id="comp_7_banc_essai_drh",
        tier="high",
        challenger_overrides={"role-rag": "ollama/nemotron-3.5-lightning:30b"},
    )
    assert bad_nemotron.ok is False

    # Forbidden local Qwen4-35B-A3B alongside DeepSeek-1017-Maya on EPYC
    bad_co_res = validate_vram_guardrails(
        reg,
        machine="epyc",
        composition_id="comp_7_banc_essai_drh",
        tier="high",
        challenger_overrides={"role-aux-mid": "ollama/qwen4:35b-a3b"},
    )
    assert bad_co_res.ok is False
    assert any("zéro-swap" in v for v in bad_co_res.violations)

    # Valid EPYC Phase 2 ComfyUI 48 GB on Composition 2 with warning
    ok_epyc_p2 = validate_vram_guardrails(
        reg,
        machine="epyc",
        composition_id="comp_2_catalogue",
        tier="high",
        phase2_comfyui=True,
    )
    assert ok_epyc_p2.ok is True
    assert ok_epyc_p2.phase == "phase2_comfyui_48gb"
    assert ok_epyc_p2.estimated_vram_gb == 48.0
    assert ok_epyc_p2.warnings


def test_hermes_auxiliary_generator_and_dry_run(tmp_path: Path):
    reg = load_compositions_registry()
    gen = generate_hermes_auxiliary_config(
        reg, machine="rog_flow", composition_id="comp_1_site_code", tier="high"
    )
    parsed = yaml.safe_load(gen["yaml_text"])
    aux_block = parsed["auxiliary"]

    # All 15 active slots including the 3 hidden slots
    assert len(aux_block) == 15
    assert aux_block["compression"]["model"] == "role-aux-compression"
    assert aux_block["compression"]["context_length"] == 1048576
    comp_fbs = [fb["model"] for fb in aux_block["compression"]["fallback_chain"]]
    assert comp_fbs == ["role-aux-compression-fallback"]
    for hidden in ("background_review", "goal_judge", "monitor"):
        assert hidden in aux_block
    # Excluded non-LLM slots must never appear
    for excluded in ("web_extract", "skills_hub", "session_search"):
        assert excluded not in aux_block
    # Every slot must carry a fallback_chain
    for slot_name, cfg in aux_block.items():
        assert cfg["base_url"] == "http://localhost:4000/v1"
        assert isinstance(cfg["fallback_chain"], list) and len(cfg["fallback_chain"]) >= 1

    # EPYC local_pur routes aux-mid sequentially to resident role-planner,
    # NEVER rerouting role-aux-compression to Main model!
    gen_local_pur = generate_hermes_auxiliary_config(
        reg, machine="epyc", composition_id="comp_1_site_code", tier="local_pur"
    )
    assert gen_local_pur["auxiliary"]["background_review"]["model"] == "role-planner"
    assert gen_local_pur["auxiliary"]["monitor"]["model"] == "role-planner"
    assert gen_local_pur["auxiliary"]["compression"]["model"] == "role-aux-compression"
    assert [
        fb["model"] for fb in gen_local_pur["auxiliary"]["compression"]["fallback_chain"]
    ] == ["role-aux-compression-fallback"]

    # Dry-run never writes to target path
    fake_hermes = tmp_path / "config.yaml"
    dry = dry_run_hermes_config(reg, target_path=fake_hermes)
    assert dry["dry_run"] is True
    assert dry["written"] is False
    assert not fake_hermes.exists()


def test_apply_tile_and_drh_journal_append(tmp_path: Path):
    reg = load_compositions_registry()
    out_yaml = tmp_path / ".generated_config.yaml"
    state_json = tmp_path / ".active_tile.json"

    state = apply_tile(
        reg,
        machine="rog_flow",
        composition_id="comp_7_banc_essai_drh",
        tier="high",
        challenger_overrides={"role-coder": "openrouter/deepseek/deepseek-v4.1-flash-1017"},
        output_path=out_yaml,
        state_path=state_json,
    )
    assert out_yaml.exists()
    assert state_json.exists()
    assert state["machine"] == "rog_flow"
    rendered = yaml.safe_load(out_yaml.read_text(encoding="utf-8"))
    by_name = {m["model_name"]: m for m in rendered["model_list"]}
    assert by_name["role-coder"]["litellm_params"]["model"] == "openrouter/deepseek/deepseek-v4.1-flash-1017"

    journal = tmp_path / "TESTS_MODELES_DRH.md"
    append_drh_trial_note(
        machine="rog_flow",
        composition_id="comp_7_banc_essai_drh",
        tier="high",
        role="role-coder",
        model_tested="GLM-5.3",
        score=5,
        verdict="Promouvoir Challenger",
        notes="Rapide et propre sur tests pytest.",
        journal_path=journal,
    )
    text = journal.read_text(encoding="utf-8")
    assert "# Journal des Essais Modèles DRH IA" in text
    assert "GLM-5.3" in text
    assert "**5/5**" in text
    assert "Promouvoir Challenger" in text


def test_tuile_switcher_fastapi_endpoints(tmp_path: Path):
    app = create_app(
        output_path=tmp_path / ".generated_config.yaml",
        state_path=tmp_path / ".active_tile.json",
        hermes_config_path=tmp_path / "hermes_config.yaml",
        drh_journal_path=tmp_path / "TESTS_MODELES_DRH.md",
    )
    client = TestClient(app)

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "DSH Tuile Switcher" in r_home.text
    assert "Slots Auxiliaires Hermes (0 Mo VRAM au repos)" in r_home.text
    assert "Appliquer cette tuile" in r_home.text
    assert "Noter cet essai DRH" in r_home.text

    r_reg = client.get("/api/registry")
    assert r_reg.status_code == 200
    assert len(r_reg.json()["compositions"]) == 7

    r_prev = client.post(
        "/api/preview",
        json={"machine": "epyc", "composition_id": "comp_2_catalogue", "tier": "high", "phase2_comfyui": True},
    )
    assert r_prev.status_code == 200
    prev_data = r_prev.json()
    assert prev_data["vram"]["phase"] == "phase2_comfyui_48gb"
    # Phase 2 Cloud labels must not concatenate old local 44 Go / resident labels
    planner_slot = next(s for s in prev_data["main_slots"] if s["role"] == "role-planner")
    assert "Cloud DeepSeek 1017" in planner_slot["model_display"]
    assert "44 Go" not in planner_slot["model_display"]
    assert "résident" not in planner_slot["model_display"]
    # ComfyUI suite card with 4 tools + CPU+RAM Local Pur note
    assert prev_data["comfyui_suite"] is not None
    tool_names = [t["name"] for t in prev_data["comfyui_suite"]["tools"]]
    assert tool_names == [
        "FLUX.3",
        "AlphaAnything [Essai]",
        "PixelMatte [Essai]",
        "Kandinsky Image SR 2.0 [Essai]",
    ]
    assert prev_data["comfyui_suite"]["url"] == "http://localhost:8188"
    assert "CPU+RAM" in prev_data["comfyui_suite"]["cpu_ram_local_pur_note"]

    # Composition 3 (PLV) in EPYC Local Pur + Phase 2 uses Qwen4-35B-A3B in CPU+RAM
    r_plv = client.post(
        "/api/preview",
        json={"machine": "epyc", "composition_id": "comp_3_plv", "tier": "local_pur", "phase2_comfyui": True},
    )
    assert r_plv.status_code == 200
    plv_fast = next(s for s in r_plv.json()["main_slots"] if s["role"] == "role-fast")
    assert "CPU+RAM" in plv_fast["model_display"]
    assert plv_fast["backend"] == "Local (CPU+RAM)"

    # Windows launcher .bat exists
    assert (Path(__file__).resolve().parent.parent / "Lancer_Tuile_Switcher.bat").exists()

    r_aux = client.post(
        "/api/hermes-auxiliary",
        json={"machine": "rog_flow", "composition_id": "comp_1_site_code", "tier": "high"},
    )
    assert r_aux.status_code == 200
    assert r_aux.json()["active_slots_count"] == 15

    r_dry = client.post(
        "/api/hermes-auxiliary/dry-run",
        json={"machine": "rog_flow", "composition_id": "comp_1_site_code", "tier": "high"},
    )
    assert r_dry.status_code == 200
    assert r_dry.json()["dry_run"] is True
    assert not (tmp_path / "hermes_config.yaml").exists()

    # Apply blocked on VRAM violation (422)
    r_bad = client.post(
        "/api/apply",
        json={
            "machine": "rog_flow",
            "composition_id": "comp_2_catalogue",
            "tier": "high",
            "phase2_comfyui": True,
        },
    )
    assert r_bad.status_code == 422

    # Valid apply
    r_ok = client.post(
        "/api/apply",
        json={"machine": "rog_flow", "composition_id": "comp_1_site_code", "tier": "high"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "applied"
    assert (tmp_path / ".generated_config.yaml").exists()

    # Save DRH trial note
    r_drh = client.post(
        "/api/drh-note",
        json={
            "machine": "rog_flow",
            "composition_id": "comp_7_banc_essai_drh",
            "tier": "high",
            "role": "role-aux-mid",
            "model_tested": "Qwen4-35B-A3B",
            "score": 4,
            "verdict": "Prolonger Essai",
            "notes": "Très bon sur background_review et goal_judge.",
        },
    )
    assert r_drh.status_code == 200
    assert "Qwen4-35B-A3B" in (tmp_path / "TESTS_MODELES_DRH.md").read_text(encoding="utf-8")
