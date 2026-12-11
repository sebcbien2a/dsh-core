"""Déploiement & validation GitOps de la configuration Hermes Agent pour DSH-Core.

Fusionne proprement (sans écraser les réglages existants) dans le ``config.yaml``
local de Hermes (``%LOCALAPPDATA%\\hermes\\config.yaml`` sous Windows ou
``~/.hermes/config.yaml`` sous Linux/WSL) :
- ``providers.litellm`` (passerelle locale http://localhost:4000/v1 + tous les alias role-*)
- ``auxiliary`` (les 15 slots auxiliaires DRH v1.7 vers LiteLLM :4000)
- ``mcp_servers.dsh-core`` (serveur MCP unifié exposant les 3 pipelines DSH-Core)

Synchronise également ``LITELLM_MASTER_KEY`` depuis ``A:\\dsh-core\\.env`` vers le
``.env`` de Hermes si absente (zéro secret affiché, zéro secret en dur dans Git).

Usage::

    python scripts/sync_hermes_config.py --apply
    python scripts/sync_hermes_config.py --dry-run
    python scripts/sync_hermes_config.py --validate-only
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = REPO_ROOT / "config" / "litellm" / "hermes_auxiliary_template.yaml"
DSH_ENV_PATH = REPO_ROOT / ".env"

REQUIRED_HERMES_AUX_SLOTS: tuple[str, ...] = (
    "title_generation",
    "approval",
    "profile_describer",
    "group_router",
    "monitor",
    "voice_chat",
    "compression",
    "background_review",
    "curator",
    "goal_judge",
    "triage_specifier",
    "kanban_decomposer",
    "mcp",
    "review",
    "vision",
)

REQUIRED_LITELLM_MODELS: tuple[str, ...] = (
    "role-architect",
    "role-planner",
    "role-coder",
    "role-vision",
    "role-vision-fast",
    "role-fast",
    "role-router",
    "role-rag",
    "role-embed",
)


def detect_hermes_home(explicit: Optional[Path] = None) -> Path:
    """Resolve active Hermes home directory across Windows (%LOCALAPPDATA%\\hermes) and Linux/WSL (~/.hermes)."""
    if explicit is not None:
        return Path(explicit)
    env_home = os.getenv("HERMES_HOME")
    if env_home:
        return Path(env_home)
    local_app = os.getenv("LOCALAPPDATA")
    if local_app:
        win_candidate = Path(local_app) / "hermes"
        if (win_candidate / "config.yaml").exists() or win_candidate.exists():
            return win_candidate
    return Path.home() / ".hermes"


def validate_hermes_template(template_data: dict[str, Any]) -> list[str]:
    """Validate GitOps Hermes template schema (LiteLLM provider, 15 aux slots, MCP dsh-core, zero secrets)."""
    errors: list[str] = []
    raw_dump = yaml.safe_dump(template_data, sort_keys=False, allow_unicode=True)
    if "sk-or-v1-" in raw_dump or "sk-lf-" in raw_dump:
        errors.append("Secret API détecté en dur dans le template Hermes !")

    aux = template_data.get("auxiliary")
    if not isinstance(aux, dict):
        errors.append("Bloc 'auxiliary' manquant.")
    else:
        for slot in REQUIRED_HERMES_AUX_SLOTS:
            if slot not in aux:
                errors.append(f"Slot auxiliaire Hermes manquant : auxiliary.{slot}")
            else:
                base_url = str(aux[slot].get("base_url") or "")
                if "localhost:4000" not in base_url and "127.0.0.1:4000" not in base_url:
                    errors.append(f"auxiliary.{slot}.base_url ne pointe pas vers LiteLLM :4000")

    providers = template_data.get("providers") or {}
    litellm_prov = providers.get("litellm") if isinstance(providers, dict) else None
    if not isinstance(litellm_prov, dict):
        errors.append("Fournisseur 'providers.litellm' manquant.")
    else:
        if "localhost:4000" not in str(litellm_prov.get("base_url") or ""):
            errors.append("providers.litellm.base_url doit pointer vers http://localhost:4000/v1")
        models = litellm_prov.get("models") or {}
        for alias in REQUIRED_LITELLM_MODELS:
            if alias not in models:
                errors.append(f"Alias LiteLLM manquant dans providers.litellm.models : {alias}")

    mcp_servers = template_data.get("mcp_servers") or {}
    dsh_mcp = mcp_servers.get("dsh-core") if isinstance(mcp_servers, dict) else None
    if not isinstance(dsh_mcp, dict):
        errors.append("Serveur MCP 'mcp_servers.dsh-core' manquant.")
    else:
        args = dsh_mcp.get("args") or []
        if not any("mcp_dsh_core.py" in str(a) for a in args):
            errors.append("mcp_servers.dsh-core doit lancer mcp_dsh_core.py")

    return errors


def merge_hermes_config(
    existing_cfg: dict[str, Any],
    template_cfg: dict[str, Any],
) -> dict[str, Any]:
    """Non-destructively merge DSH-Core LiteLLM provider, auxiliary slots, and MCP server into Hermes config."""
    merged = copy.deepcopy(existing_cfg) if isinstance(existing_cfg, dict) else {}

    # 1. Merge providers.litellm (preserve ollama / custom providers)
    providers = dict(merged.get("providers") or {})
    tpl_providers = template_cfg.get("providers") or {}
    if isinstance(tpl_providers, dict) and "litellm" in tpl_providers:
        providers["litellm"] = copy.deepcopy(tpl_providers["litellm"])
    merged["providers"] = providers

    # 2. Merge auxiliary slots (preserve any user-only slots like skills_hub if present)
    aux = dict(merged.get("auxiliary") or {})
    tpl_aux = template_cfg.get("auxiliary") or {}
    if isinstance(tpl_aux, dict):
        for slot, slot_cfg in tpl_aux.items():
            aux[slot] = copy.deepcopy(slot_cfg)
    merged["auxiliary"] = aux

    # 3. Merge mcp_servers.dsh-core (preserve any other user MCP servers)
    mcp_servers = dict(merged.get("mcp_servers") or {})
    tpl_mcp = template_cfg.get("mcp_servers") or {}
    if isinstance(tpl_mcp, dict):
        for srv_name, srv_cfg in tpl_mcp.items():
            mcp_servers[srv_name] = copy.deepcopy(srv_cfg)
    merged["mcp_servers"] = mcp_servers

    return merged


def _read_env_value(env_path: Path, key: str) -> Optional[str]:
    if not env_path.exists():
        return None
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        if k.strip() == key:
            return v.strip().strip('"').strip("'")
    return None


def sync_litellm_key_to_hermes_env(
    hermes_env_path: Path,
    source_env_path: Path = DSH_ENV_PATH,
    *,
    dry_run: bool = False,
) -> str:
    """Copy LITELLM_MASTER_KEY into Hermes .env if missing (never logs secret value)."""
    existing = _read_env_value(hermes_env_path, "LITELLM_MASTER_KEY")
    if existing:
        return "already_present"
    src_val = _read_env_value(source_env_path, "LITELLM_MASTER_KEY")
    if not src_val:
        return "missing_in_source_env"
    if dry_run:
        return "would_add"
    hermes_env_path.parent.mkdir(parents=True, exist_ok=True)
    current = hermes_env_path.read_text(encoding="utf-8", errors="replace") if hermes_env_path.exists() else ""
    sep = "\n" if current and not current.endswith("\n") else ""
    hermes_env_path.write_text(f"{current}{sep}LITELLM_MASTER_KEY={src_val}\n", encoding="utf-8")
    return "added"


def deploy_hermes_config(
    *,
    hermes_home: Optional[Path] = None,
    template_path: Path = TEMPLATE_PATH,
    source_env_path: Path = DSH_ENV_PATH,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Validate template, back up existing Hermes config.yaml, and apply non-destructive merge."""
    tpl = yaml.safe_load(template_path.read_text(encoding="utf-8")) or {}
    val_errors = validate_hermes_template(tpl)
    if val_errors:
        raise ValueError(f"Template Hermes invalide : {val_errors}")

    home = detect_hermes_home(hermes_home)
    cfg_path = home / "config.yaml"
    env_path = home / ".env"

    existing: dict[str, Any] = {}
    backup_path: Optional[Path] = None
    if cfg_path.exists():
        existing = yaml.safe_load(cfg_path.read_text(encoding="utf-8", errors="replace")) or {}
        if not dry_run:
            stamp = datetime.now().strftime("%Y-%m-%d")
            backup_path = cfg_path.with_name(f"config.yaml.bak_{stamp}")
            if not backup_path.exists():
                shutil.copy2(cfg_path, backup_path)

    merged = merge_hermes_config(existing, tpl)
    merged_errors = validate_hermes_template(merged)
    if merged_errors:
        raise ValueError(f"Config Hermes fusionnée invalide : {merged_errors}")

    env_status = sync_litellm_key_to_hermes_env(env_path, source_env_path, dry_run=dry_run)

    if not dry_run:
        home.mkdir(parents=True, exist_ok=True)
        tmp = cfg_path.with_suffix(".yaml.tmp")
        tmp.write_text(yaml.safe_dump(merged, sort_keys=False, allow_unicode=True), encoding="utf-8")
        os.replace(tmp, cfg_path)

    return {
        "hermes_home": str(home),
        "config_path": str(cfg_path),
        "backup_path": str(backup_path) if backup_path else None,
        "dry_run": dry_run,
        "env_litellm_key_status": env_status,
        "providers_registered": sorted((merged.get("providers") or {}).keys()),
        "auxiliary_slots_count": len(merged.get("auxiliary") or {}),
        "mcp_servers_registered": sorted((merged.get("mcp_servers") or {}).keys()),
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes-home", type=Path, default=None, help="Chemin explicite HERMES_HOME.")
    parser.add_argument("--apply", action="store_true", help="Applique la fusion avec sauvegarde datée.")
    parser.add_argument("--dry-run", action="store_true", help="Simule sans écrire sur disque.")
    parser.add_argument("--validate-only", action="store_true", help="Valide uniquement le template GitOps.")
    args = parser.parse_args(argv)

    if args.validate_only:
        tpl = yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8")) or {}
        errs = validate_hermes_template(tpl)
        print(json.dumps({"valid": not errs, "errors": errs}, indent=2, ensure_ascii=False))
        return 0 if not errs else 1

    dry = args.dry_run or not args.apply
    res = deploy_hermes_config(hermes_home=args.hermes_home, dry_run=dry)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
