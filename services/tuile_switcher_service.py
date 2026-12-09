"""Backend engine for DSH Tuile Switcher & Hermes Auxiliary Generator.

Reads ``config/litellm/compositions.yaml`` dynamically (zero hardcoded business
compositions), enforces ROG Flow & EPYC VRAM guardrails, generates the
``auxiliary:`` YAML block for ``~/.hermes/config.yaml`` (including the 3 hidden
non-Desktop-UI slots: ``background_review``, ``goal_judge``, ``monitor``),
applies tiles via ``build_litellm_config.py``, and appends DRH trial notes to
``A:\\obsidian\\dsh-vault\\06-journal\\TESTS_MODELES_DRH.md``.
"""

from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from config.litellm.build_litellm_config import (
    CONFIG_DIR,
    DEFAULT_OUTPUT_PATH,
    build_config,
    write_generated_config,
)

COMPOSITIONS_PATH = CONFIG_DIR / "compositions.yaml"
ACTIVE_TILE_STATE_PATH = CONFIG_DIR / ".active_tile.json"
DEFAULT_HERMES_CONFIG_PATH = Path.home() / ".hermes" / "config.yaml"
DEFAULT_DRH_JOURNAL_PATH = Path(r"A:\obsidian\dsh-vault\06-journal\TESTS_MODELES_DRH.md")


@dataclass(frozen=True)
class VramValidationResult:
    ok: bool
    machine: str
    phase: str
    estimated_vram_gb: float
    budget_gb: float
    violations: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "machine": self.machine,
            "phase": self.phase,
            "estimated_vram_gb": self.estimated_vram_gb,
            "budget_gb": self.budget_gb,
            "violations": list(self.violations),
            "warnings": list(self.warnings),
        }


def load_compositions_registry(path: Path = COMPOSITIONS_PATH) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "compositions" not in data:
        raise ValueError(f"Invalid compositions registry in {path}")
    return data


def _find_composition(registry: dict[str, Any], composition_id: str) -> dict[str, Any]:
    for comp in registry.get("compositions") or []:
        if comp.get("id") == composition_id:
            return comp
    raise ValueError(f"Unknown composition id: {composition_id!r}")


def validate_vram_guardrails(
    registry: dict[str, Any],
    *,
    machine: str,
    composition_id: str,
    tier: str,
    phase2_comfyui: bool = False,
    challenger_overrides: Optional[Mapping[str, str]] = None,
) -> VramValidationResult:
    """Enforce ROG Flow (<=6 Go) and EPYC (Phase 1 Code vs Phase 2 ComfyUI, zero-swap)."""
    machines = registry.get("machines") or {}
    if machine not in machines:
        raise ValueError(f"Unknown machine {machine!r}")
    tiers = registry.get("tiers") or {}
    if tier not in tiers:
        raise ValueError(f"Unknown tier {tier!r}")

    comp = _find_composition(registry, composition_id)
    guardrails = registry.get("vram_guardrails") or {}
    m_spec = machines[machine]
    budget_gb = float(m_spec["vram_budget_gb"])
    overrides = dict(challenger_overrides or {})

    violations: list[str] = []
    warnings: list[str] = []

    # Determine effective phase and base VRAM estimate
    effective_phase = str(comp.get("epyc_phase", "phase1_code_48gb"))
    if machine == "rog_flow":
        effective_phase = "rog_flow_6gb_cap"
    elif phase2_comfyui and comp.get("supports_phase2_comfyui_option"):
        effective_phase = "phase2_comfyui_48gb"

    est_map = (comp.get("estimated_vram_gb") or {}).get(machine) or {}
    estimated_vram = float(est_map.get(tier, 4.0 if machine == "rog_flow" else 44.0))

    if effective_phase == "phase2_comfyui_48gb" and machine == "epyc":
        estimated_vram = float(comp.get("phase2_epyc_vram_gb", 48.0))
        warnings.append(
            "Phase 2 ComfyUI (48 Go VRAM) exclusive : décharger DeepSeek-1017-Maya (Phase 1 Code) avant lancement ; slots auxiliaires basculés sur Cloud."
        )

    if phase2_comfyui and machine == "rog_flow":
        violations.append(
            "ROG Flow ne supporte pas l'option Phase 2 ComfyUI 48 Go en local (budget strict <= 6 Go VRAM). Utilisez la Station EPYC ou le mode Cloud."
        )

    # Check challenger overrides against VRAM & forbidden patterns
    bench_matrix = {}
    for c in registry.get("compositions") or []:
        if c.get("drh_bench_matrix"):
            bench_matrix = c["drh_bench_matrix"]
            break

    deepseek_active_on_epyc = (
        machine == "epyc"
        and bool(comp.get("uses_deepseek_resident_on_epyc"))
        and effective_phase != "phase2_comfyui_48gb"
    )

    extra_local_vram = 0.0
    for role, slug in overrides.items():
        slug_lower = str(slug).lower()
        is_local = slug_lower.startswith(("ollama/", "openai/deepseek-1017", "openai/glm-5.3"))

        # Lookup known VRAM for slug in bench matrix
        slug_vram = 0.0
        role_bench = bench_matrix.get(role) or {}
        for item in [role_bench.get("titulaire"), *(role_bench.get("challengers") or [])]:
            if isinstance(item, dict) and str(item.get("slug", "")).lower() == slug_lower:
                slug_vram = float(item.get("vram_gb", 0.0))
                break

        if machine == "rog_flow":
            forbidden = (guardrails.get("rog_flow") or {}).get("forbidden_local_patterns") or []
            for pat in forbidden:
                if fnmatch.fnmatch(slug_lower, pat.lower()):
                    violations.append(
                        f"Garde-fou ROG Flow : modèle interdit {slug!r} sur {role} (motif {pat!r})."
                    )
            if is_local and slug_vram > budget_gb:
                violations.append(
                    f"Garde-fou ROG Flow : {slug!r} ({slug_vram:.1f} Go) dépasse le plafond strict de {budget_gb:.0f} Go VRAM."
                )
            if role == "role-aux-nano" and is_local and slug_vram > 4.0:
                violations.append(
                    f"Garde-fou ROG Flow : role-aux-nano ({slug_vram:.1f} Go) dépasse la limite de 4 Go."
                )
            if is_local:
                extra_local_vram = max(extra_local_vram, slug_vram)

        if machine == "epyc":
            if effective_phase == "phase2_comfyui_48gb" and "deepseek-1017-maya" in slug_lower:
                violations.append(
                    "Garde-fou EPYC : impossible d'activer DeepSeek-1017-Maya (Phase 1 Code 44 Go) simultanément avec Phase 2 ComfyUI (48 Go)."
                )
            if deepseek_active_on_epyc and is_local and "qwen4" in slug_lower and "35b" in slug_lower:
                violations.append(
                    f"Garde-fou EPYC zéro-swap : impossible de charger Qwen4-35B-A3B en local ({role}={slug}) simultanément avec DeepSeek-1017-Maya (44 Go VRAM)."
                )

    if machine == "rog_flow" and max(estimated_vram, extra_local_vram) > budget_gb:
        estimated_vram = max(estimated_vram, extra_local_vram)
        violations.append(
            f"Budget VRAM ROG Flow dépassé : {estimated_vram:.1f} Go > {budget_gb:.0f} Go."
        )
    elif machine == "rog_flow" and extra_local_vram > estimated_vram:
        estimated_vram = extra_local_vram

    if machine == "epyc" and estimated_vram > budget_gb:
        violations.append(
            f"Budget VRAM EPYC dépassé : {estimated_vram:.1f} Go > {budget_gb:.0f} Go."
        )

    return VramValidationResult(
        ok=len(violations) == 0,
        machine=machine,
        phase=effective_phase,
        estimated_vram_gb=round(estimated_vram, 1),
        budget_gb=budget_gb,
        violations=tuple(violations),
        warnings=tuple(warnings),
    )


def resolve_tile_view(
    registry: dict[str, Any],
    *,
    machine: str = "rog_flow",
    composition_id: str = "comp_1_site_code",
    tier: str = "high",
    phase2_comfyui: bool = False,
    challenger_overrides: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """Build complete view model for UI + API (main slots, Hermes aux slots, VRAM status)."""
    comp = _find_composition(registry, composition_id)
    vram = validate_vram_guardrails(
        registry,
        machine=machine,
        composition_id=composition_id,
        tier=tier,
        phase2_comfyui=phase2_comfyui,
        challenger_overrides=challenger_overrides,
    )
    merged_litellm = build_config(machine)
    by_alias = {
        entry["model_name"]: entry
        for entry in merged_litellm.get("model_list") or []
        if isinstance(entry, dict)
    }
    overrides = dict(challenger_overrides or {})

    main_slots: list[dict[str, Any]] = []
    for slot in comp.get("main_slots") or []:
        alias = slot["role"]
        entry = by_alias.get(alias) or {}
        params = entry.get("litellm_params") or {}
        info = entry.get("model_info") or {}
        override_slug = overrides.get(alias)
        model_display = override_slug or info.get("matrix_label") or params.get("model", alias)
        is_cloud = (
            "openrouter" in str(override_slug or params.get("api_base") or "").lower()
            and not str(override_slug or "").lower().startswith("ollama/")
        )
        if tier == "local_pur" and not override_slug:
            if machine == "rog_flow":
                model_display = "Local <= 6 Go (Cloud désactivé — mode Local Pur)"
                is_cloud = False
            elif alias not in ("role-architect", "role-vision"):
                model_display = f"{info.get('matrix_label', alias)} [Local Pur]"
                is_cloud = False
        if vram.phase == "phase2_comfyui_48gb" and machine == "epyc":
            if tier == "local_pur" and composition_id in ("comp_2_catalogue", "comp_3_plv") and alias in (
                "role-fast",
                "role-planner",
                "role-router",
                "role-rag",
            ):
                model_display = "Qwen4-35B-A3B en CPU+RAM (0 Go VRAM pris à ComfyUI)"
                is_cloud = False
                backend_label = "Local (CPU+RAM)"
            elif alias in ("role-fast", "role-router"):
                model_display = "Cloud Qwen4-35B-A3B (GPU réservé Phase 2 ComfyUI 48 Go)"
                is_cloud = True
                backend_label = "Cloud (OpenRouter)"
            elif alias == "role-planner":
                model_display = "Cloud DeepSeek 1017 (GPU réservé Phase 2 ComfyUI 48 Go)"
                is_cloud = True
                backend_label = "Cloud (OpenRouter)"
            elif alias == "role-rag":
                model_display = "Cloud DeepSeek 1017 / Qwen4-35B-A3B (GPU réservé Phase 2 ComfyUI 48 Go)"
                is_cloud = True
                backend_label = "Cloud (OpenRouter)"
            else:
                backend_label = "Cloud (OpenRouter)" if is_cloud else "Local"
        else:
            backend_label = "Cloud (OpenRouter)" if is_cloud else "Local"

        main_slots.append(
            {
                "role": alias,
                "harness": slot.get("harness", ""),
                "purpose": slot.get("purpose", ""),
                "model_display": model_display,
                "backend": backend_label,
                "is_challenger": bool(override_slug),
                "trial": bool(info.get("trial", False)),
                "max_vram_gb": info.get("max_vram_gb"),
            }
        )

    aux_section = registry.get("hermes_auxiliary_mapping") or {}
    alias_policies = aux_section.get("alias_policies") or {}
    aux_slots: list[dict[str, Any]] = []
    for item in aux_section.get("slots") or []:
        alias = item["alias"]
        policy = alias_policies.get(alias) or {}
        route_text = (
            ((policy.get("routing_by_machine") or {}).get(machine) or {}).get(tier)
            or policy.get("description", "")
        )
        if vram.phase == "phase2_comfyui_48gb" and machine == "epyc" and alias in ("role-aux-nano", "role-aux-mid"):
            route_text = "Cloud Qwen4-35B-A3B (GPU réservé Phase 2 ComfyUI 48 Go — 0 Mo VRAM)"
        if overrides.get(alias):
            route_text = f"[Challenger DRH] {overrides[alias]}"
        aux_slots.append(
            {
                "slot": item["slot"],
                "alias": alias,
                "hidden_from_desktop_ui": bool(item.get("hidden_from_desktop_ui", False)),
                "purpose": item.get("purpose", ""),
                "effective_routing": route_text,
                "fallback_chain": list(policy.get("fallback_chain") or []),
                "thinking": bool(policy.get("thinking", False)),
            }
        )

    comfy_cfg = registry.get("comfyui_phase2_suite") or {}
    eligible_comfy = set(comfy_cfg.get("eligible_compositions") or ())
    cpu_ram_comps = set(comfy_cfg.get("epyc_local_pur_cpu_ram_compositions") or ())
    comfyui_suite = None
    if composition_id in eligible_comfy:
        comfyui_suite = {
            "title": comfy_cfg.get("title", "Suite ComfyUI active (Phase 2 — 48 Go VRAM)"),
            "url": comfy_cfg.get("url", "http://localhost:8188"),
            "active_phase2": machine == "epyc" and vram.phase == "phase2_comfyui_48gb",
            "tools": list(comfy_cfg.get("tools") or []),
            "cpu_ram_local_pur_note": (
                comfy_cfg.get("epyc_local_pur_cpu_ram_note")
                if composition_id in cpu_ram_comps
                else None
            ),
        }

    return {
        "machine": machine,
        "machine_label": registry["machines"][machine]["label"],
        "composition_id": composition_id,
        "composition_name": comp["name"],
        "tier": tier,
        "tier_label": registry["tiers"][tier]["label"],
        "phase2_comfyui": phase2_comfyui,
        "vram": vram.to_dict(),
        "moa_architect_topology": registry.get("moa_architect_topology"),
        "main_slots": main_slots,
        "comfyui_suite": comfyui_suite,
        "hermes_auxiliary": {
            "idle_vram_mb": aux_section.get("idle_vram_mb", 0),
            "hidden_from_desktop_ui": list(aux_section.get("hidden_from_desktop_ui") or []),
            "slots": aux_slots,
            "excluded_non_llm_slots": list(aux_section.get("excluded_non_llm_slots") or []),
        },
        "drh_bench_matrix": comp.get("drh_bench_matrix"),
    }


def generate_hermes_auxiliary_config(
    registry: dict[str, Any],
    *,
    machine: str = "rog_flow",
    composition_id: str = "comp_1_site_code",
    tier: str = "high",
    phase2_comfyui: bool = False,
) -> dict[str, Any]:
    """Generate the ``auxiliary:`` block dict & YAML for ``~/.hermes/config.yaml``."""
    vram = validate_vram_guardrails(
        registry,
        machine=machine,
        composition_id=composition_id,
        tier=tier,
        phase2_comfyui=phase2_comfyui,
    )
    proxy_url = str(registry.get("litellm_proxy_url", "http://localhost:4000/v1"))
    aux_section = registry.get("hermes_auxiliary_mapping") or {}
    alias_policies = aux_section.get("alias_policies") or {}

    auxiliary_map: dict[str, Any] = {}
    for item in aux_section.get("slots") or []:
        slot_name = item["slot"]
        alias = item["alias"]
        policy = alias_policies.get(alias) or {}
        fallbacks = list(policy.get("fallback_chain") or [])

        # In EPYC Local Pur mode, route aux-mid/aux-nano sequentially on resident role-planner.
        # NEVER reroute role-aux-compression to Main model (Cloud-mandatory scaledown -> claude-haiku-5.5).
        effective_model = alias
        if machine == "epyc" and tier == "local_pur" and alias in ("role-aux-nano", "role-aux-mid"):
            effective_model = "role-planner"
            fallbacks = ["role-aux-mid-cloud" if alias == "role-aux-mid" else "role-aux-nano-cloud"]

        entry: dict[str, Any] = {
            "provider": "openai",
            "base_url": proxy_url,
            "api_key": "${LITELLM_MASTER_KEY}",
            "model": effective_model,
            "fallback_chain": [
                {
                    "provider": "openai",
                    "base_url": proxy_url,
                    "api_key": "${LITELLM_MASTER_KEY}",
                    "model": fb,
                }
                for fb in fallbacks
            ],
        }
        if policy.get("context_length"):
            entry["context_length"] = int(policy["context_length"])
        if not policy.get("thinking", False):
            entry["extra_body"] = {"reasoning_effort": "none"}
        auxiliary_map[slot_name] = entry

    excluded_names = [e["slot"] for e in aux_section.get("excluded_non_llm_slots") or []]
    hidden_names = list(aux_section.get("hidden_from_desktop_ui") or [])

    header = (
        f"# Bloc auxiliary: généré par DSH Tuile Switcher ({machine} / {composition_id} / {tier})\n"
        f"# Phase VRAM : {vram.phase} | 0 Mo VRAM au repos\n"
        f"# Inclut les 3 slots cachés hors UI Desktop : {', '.join(hidden_names)}\n"
        f"# Exclut les 3 slots sans LLM : {', '.join(excluded_names)}\n"
    )
    yaml_text = header + yaml.safe_dump(
        {"auxiliary": auxiliary_map}, sort_keys=False, allow_unicode=True
    )
    return {
        "auxiliary": auxiliary_map,
        "yaml_text": yaml_text,
        "active_slots_count": len(auxiliary_map),
        "hidden_slots_included": hidden_names,
        "excluded_non_llm_slots": excluded_names,
    }


def dry_run_hermes_config(
    registry: dict[str, Any],
    *,
    machine: str = "rog_flow",
    composition_id: str = "comp_1_site_code",
    tier: str = "high",
    phase2_comfyui: bool = False,
    target_path: Path = DEFAULT_HERMES_CONFIG_PATH,
) -> dict[str, Any]:
    """Simulate merging ``auxiliary:`` into ``~/.hermes/config.yaml`` without writing."""
    gen = generate_hermes_auxiliary_config(
        registry,
        machine=machine,
        composition_id=composition_id,
        tier=tier,
        phase2_comfyui=phase2_comfyui,
    )
    exists = target_path.exists()
    existing_keys: list[str] = []
    if exists:
        try:
            current = yaml.safe_load(target_path.read_text(encoding="utf-8")) or {}
            if isinstance(current, dict):
                existing_keys = sorted(str(k) for k in current.keys())
        except Exception:
            existing_keys = ["<unparseable>"]
    return {
        "dry_run": True,
        "written": False,
        "target_path": str(target_path),
        "target_exists": exists,
        "existing_top_level_keys": existing_keys,
        "would_replace_key": "auxiliary",
        "active_slots_count": gen["active_slots_count"],
        "yaml_preview": gen["yaml_text"],
    }


def apply_tile(
    registry: dict[str, Any],
    *,
    machine: str,
    composition_id: str,
    tier: str,
    phase2_comfyui: bool = False,
    challenger_overrides: Optional[Mapping[str, str]] = None,
    output_path: Path = DEFAULT_OUTPUT_PATH,
    state_path: Path = ACTIVE_TILE_STATE_PATH,
) -> dict[str, Any]:
    """Validate guardrails, regenerate LiteLLM config via build_litellm_config.py, and save state."""
    vram = validate_vram_guardrails(
        registry,
        machine=machine,
        composition_id=composition_id,
        tier=tier,
        phase2_comfyui=phase2_comfyui,
        challenger_overrides=challenger_overrides,
    )
    if not vram.ok:
        raise ValueError(" ; ".join(vram.violations))

    # Build base merged config via canonical build_litellm_config
    generated_path = write_generated_config(machine, output_path=output_path)
    merged = yaml.safe_load(generated_path.read_text(encoding="utf-8"))

    # Apply optional challenger overrides cleanly without violating guardrails
    overrides = dict(challenger_overrides or {})
    if overrides:
        for entry in merged.get("model_list") or []:
            role = entry.get("model_name")
            if role in overrides and overrides[role]:
                slug = str(overrides[role]).strip()
                entry["litellm_params"]["model"] = slug
                if slug.startswith("ollama/"):
                    entry["litellm_params"]["api_base"] = "os.environ/OLLAMA_API_BASE"
                    entry["litellm_params"].pop("api_key", None)
                elif slug.startswith("openrouter/"):
                    entry["litellm_params"]["api_base"] = "https://openrouter.ai/api/v1"
                    entry["litellm_params"]["api_key"] = "os.environ/OPENROUTER_API_KEY"
                entry.setdefault("model_info", {})["drh_challenger_active"] = True

    header = (
        f"# AUTO-GENERATED by DSH Tuile Switcher via build_litellm_config.py\n"
        f"# profile={machine} | composition={composition_id} | tier={tier} | phase={vram.phase}\n"
    )
    generated_path.write_text(
        header + yaml.safe_dump(merged, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    state = {
        "applied_at": datetime.now().isoformat(timespec="seconds"),
        "machine": machine,
        "composition_id": composition_id,
        "tier": tier,
        "phase2_comfyui": phase2_comfyui,
        "phase": vram.phase,
        "estimated_vram_gb": vram.estimated_vram_gb,
        "challenger_overrides": overrides,
        "generated_config": str(generated_path),
    }
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    return state


def load_active_tile_state(state_path: Path = ACTIVE_TILE_STATE_PATH) -> Optional[dict[str, Any]]:
    if not state_path.exists():
        return None
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def append_drh_trial_note(
    *,
    machine: str,
    composition_id: str,
    tier: str,
    role: str,
    model_tested: str,
    score: int,
    verdict: str,
    notes: str,
    journal_path: Path = DEFAULT_DRH_JOURNAL_PATH,
) -> Path:
    """Append a structured DRH evaluation entry to TESTS_MODELES_DRH.md."""
    if not (1 <= int(score) <= 5):
        raise ValueError("Score must be between 1 and 5")
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    if not journal_path.exists():
        journal_path.write_text(
            "# Journal des Essais Modèles DRH IA\n\n"
            "| Date | Machine | Composition | Palier | Rôle | Modèle testé | Note | Verdict | Remarques |\n"
            "|---|---|---|---|---|---|---|---|---|\n",
            encoding="utf-8",
        )
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    clean_notes = " ".join(str(notes or "").splitlines()).replace("|", "/").strip() or "-"
    clean_verdict = str(verdict or "Prolonger Essai").replace("|", "/").strip()
    clean_model = str(model_tested or role).replace("|", "/").strip()
    row = (
        f"| {ts} | `{machine}` | `{composition_id}` | `{tier}` | `{role}` "
        f"| `{clean_model}` | **{int(score)}/5** | {clean_verdict} | {clean_notes} |\n"
    )
    with journal_path.open("a", encoding="utf-8") as fh:
        fh.write(row)
    return journal_path
