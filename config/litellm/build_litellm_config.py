"""GitOps LiteLLM configuration merger (base Cloud + machine overlay).

Usage::

    python config/litellm/build_litellm_config.py --profile rog_flow
    python config/litellm/build_litellm_config.py --profile epyc

Merges ``litellm_cloud_common.yaml`` with ``overlay_<profile>.yaml`` into
``config/litellm/.generated_config.yaml`` (gitignored, mounted by Docker
LiteLLM on port 4000) and enforces the DRH IA Matrix invariants:

- All 7 mandatory role aliases are present:
  ``role-router``, ``role-fast``, ``role-rag``, ``role-coder``,
  ``role-planner``, ``role-architect``, ``role-vision``.
- On ``rog_flow`` (strict <= 6 GB VRAM), no local model exceeds 6 GB VRAM
  and Nemotron 30B is strictly forbidden.
"""

from __future__ import annotations

import argparse
import copy
import fnmatch
import os
from pathlib import Path
from typing import Any

import yaml

CONFIG_DIR = Path(__file__).resolve().parent
BASE_CONFIG_PATH = CONFIG_DIR / "litellm_cloud_common.yaml"
DEFAULT_OUTPUT_PATH = CONFIG_DIR / ".generated_config.yaml"
PROFILE_ENV_VAR = "DSH_MACHINE_PROFILE"
DEFAULT_PROFILE = "rog_flow"
SUPPORTED_PROFILES: tuple[str, ...] = ("rog_flow", "epyc")

REQUIRED_ROLE_ALIASES: tuple[str, ...] = (
    "role-router",
    "role-fast",
    "role-rag",
    "role-coder",
    "role-planner",
    "role-architect",
    "role-vision",
)

REQUIRED_AUX_ALIASES: tuple[str, ...] = (
    "role-aux-nano",
    "role-aux-mid",
    "role-aux-compression",
    "role-review",
)

SUPPORTED_TIERS: tuple[str, ...] = ("local_pur", "moyen", "high", "max")


def _load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Expected YAML mapping in {path}")
    return data


def _merge_model_lists(
    base_models: list[dict[str, Any]],
    overlay_models: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Overlay entries replace base entries sharing the same ``model_name``."""
    overlay_by_name = {
        entry["model_name"]: entry
        for entry in overlay_models
        if isinstance(entry, dict) and entry.get("model_name")
    }
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in base_models:
        name = entry.get("model_name")
        if name in overlay_by_name:
            merged.append(overlay_by_name[name])
            seen.add(name)
        else:
            merged.append(entry)
            if name:
                seen.add(name)
    for entry in overlay_models:
        name = entry.get("model_name")
        if name and name not in seen:
            merged.append(entry)
            seen.add(name)
    return merged


def _validate_merged(
    profile: str,
    merged: dict[str, Any],
    overlay_metadata: dict[str, Any],
) -> None:
    models = merged.get("model_list") or []
    names = {entry.get("model_name") for entry in models if isinstance(entry, dict)}
    missing = [
        alias
        for alias in (*REQUIRED_ROLE_ALIASES, *REQUIRED_AUX_ALIASES)
        if alias not in names
    ]
    if missing:
        raise ValueError(f"Missing required LiteLLM role aliases: {missing}")

    by_name_all = {
        entry.get("model_name"): entry for entry in models if isinstance(entry, dict)
    }
    comp_entry = by_name_all.get("role-aux-compression") or {}
    comp_info = comp_entry.get("model_info") or {}
    comp_params = comp_entry.get("litellm_params") or {}
    if "openrouter.ai" not in str(comp_params.get("api_base") or "").lower():
        raise ValueError(
            "role-aux-compression must remain Cloud-mandatory (scaledown/summarize)"
        )
    if int(comp_info.get("context_length") or 0) != 1048576:
        raise ValueError(
            "role-aux-compression must declare context_length: 1048576"
        )
    main_forbidden_fb = {"role-planner", "role-planner-cloud", "role-coder", "role-architect"}
    for fb_rule in (merged.get("litellm_settings") or {}).get("fallbacks") or []:
        if isinstance(fb_rule, dict) and "role-aux-compression" in fb_rule:
            targets = list(fb_rule["role-aux-compression"] or [])
            if "role-aux-compression-fallback" not in targets:
                raise ValueError(
                    "role-aux-compression must fallback immediately to role-aux-compression-fallback"
                )
            bad_main = main_forbidden_fb.intersection(targets)
            if bad_main:
                raise ValueError(
                    f"role-aux-compression must NEVER fallback to main models: {sorted(bad_main)}"
                )

    if profile == "rog_flow":
        max_vram = float(overlay_metadata.get("vram_budget_gb", 6))
        forbidden = tuple(overlay_metadata.get("forbidden_local_patterns") or ())
        for entry in models:
            info = entry.get("model_info") or {}
            params = entry.get("litellm_params") or {}
            vram = info.get("max_vram_gb")
            if vram is not None and float(vram) > max_vram:
                raise ValueError(
                    f"ROG Flow VRAM budget exceeded ({vram} GB > {max_vram} GB) "
                    f"for {entry.get('model_name')}"
                )
            if (
                entry.get("model_name") == "role-aux-nano"
                and info.get("tier") == "local_light"
                and vram is not None
                and float(vram) > 4.0
            ):
                raise ValueError(
                    f"ROG Flow role-aux-nano VRAM budget exceeded ({vram} GB > 4 GB)"
                )
            model_ref = str(params.get("model") or "").lower()
            label = str(info.get("matrix_label") or "").lower()
            for pat in forbidden:
                if fnmatch.fnmatch(model_ref, pat.lower()) or (
                    info.get("tier", "").startswith("local")
                    and fnmatch.fnmatch(label, pat.lower())
                ):
                    raise ValueError(
                        f"Forbidden model pattern {pat!r} on ROG Flow: "
                        f"{entry.get('model_name')}"
                    )

    if profile == "epyc":
        by_name = {
            entry.get("model_name"): entry for entry in models if isinstance(entry, dict)
        }
        planner_model = str(
            (by_name.get("role-planner") or {}).get("litellm_params", {}).get("model", "")
        ).lower()
        deepseek_resident = "epyc_planner_local" in planner_model or "deepseek-1017" in planner_model
        if deepseek_resident:
            for aux_name in ("role-aux-nano", "role-aux-mid"):
                aux_entry = by_name.get(aux_name) or {}
                aux_params = aux_entry.get("litellm_params") or {}
                aux_model = str(aux_params.get("model") or "").lower()
                aux_base = str(aux_params.get("api_base") or "").lower()
                is_local_qwen4 = (
                    ("epyc_aux_local" in aux_model or "ollama/qwen4" in aux_model)
                    and "openrouter.ai" not in aux_base
                )
                if is_local_qwen4:
                    raise ValueError(
                        f"EPYC VRAM guardrail: {aux_name} cannot run local Qwen4-35B-A3B "
                        "simultaneously with resident DeepSeek-1017-Maya (44 GB VRAM)"
                    )


def build_config(
    profile: str | None = None,
    *,
    config_dir: Path = CONFIG_DIR,
) -> dict[str, Any]:
    selected = (
        profile or os.getenv(PROFILE_ENV_VAR, DEFAULT_PROFILE)
    ).strip().lower()
    if selected not in SUPPORTED_PROFILES:
        raise ValueError(
            f"Unsupported profile {selected!r}; expected one of {SUPPORTED_PROFILES}"
        )
    base = _load_yaml(config_dir / "litellm_cloud_common.yaml")
    overlay = _load_yaml(config_dir / f"overlay_{selected}.yaml")

    merged_models = _merge_model_lists(
        list(base.get("model_list") or []),
        list(overlay.get("model_list") or []),
    )
    litellm_settings = dict(base.get("litellm_settings") or {})
    litellm_settings.update(overlay.get("litellm_settings") or {})

    general_settings = dict(base.get("general_settings") or {})
    general_settings.update(overlay.get("general_settings") or {})

    merged: dict[str, Any] = {
        "model_list": merged_models,
        "litellm_settings": litellm_settings,
        "general_settings": general_settings,
    }
    _validate_merged(selected, merged, dict(overlay.get("overlay_metadata") or {}))
    return merged


def _sanitize_runtime_config(merged: dict[str, Any]) -> dict[str, Any]:
    """Make generated YAML strictly compatible with LiteLLM Proxy ModelInfo schema.

    LiteLLM >= 1.7x restricts ``model_info.tier`` to Literal['free', 'paid'].
    Preserve our DRH matrix tier under ``dsh_tier`` so zero deployments are dropped.
    """
    runtime_cfg = copy.deepcopy(merged)
    for entry in runtime_cfg.get("model_list") or []:
        if not isinstance(entry, dict):
            continue
        info = entry.get("model_info")
        if isinstance(info, dict) and "tier" in info and info["tier"] not in ("free", "paid"):
            info["dsh_tier"] = info.pop("tier")
    return runtime_cfg


def write_generated_config(
    profile: str | None = None,
    *,
    output_path: Path = DEFAULT_OUTPUT_PATH,
    config_dir: Path = CONFIG_DIR,
) -> Path:
    selected = (
        profile or os.getenv(PROFILE_ENV_VAR, DEFAULT_PROFILE)
    ).strip().lower()
    merged = build_config(selected, config_dir=config_dir)
    runtime_cfg = _sanitize_runtime_config(merged)
    header = (
        f"# AUTO-GENERATED by build_litellm_config.py (profile={selected})\n"
        "# Do not edit manually — edit litellm_cloud_common.yaml or overlay_*.yaml.\n"
    )
    rendered = header + yaml.safe_dump(
        runtime_cfg, sort_keys=False, allow_unicode=True
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(rendered, encoding="utf-8")
    return output_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile",
        choices=SUPPORTED_PROFILES,
        default=None,
        help=f"Machine profile (default: ${PROFILE_ENV_VAR} or {DEFAULT_PROFILE}).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Destination path for merged LiteLLM config YAML.",
    )
    args = parser.parse_args(argv)
    target = write_generated_config(args.profile, output_path=args.output)
    print(f"LiteLLM config generated: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
