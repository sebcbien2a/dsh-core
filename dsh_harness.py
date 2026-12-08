"""dsh_harness.py — Harnais Triple Agent en Double Boucle (LiteLLM GitOps role-*)."""

import os
from pathlib import Path
from dotenv import load_dotenv
from model_router import (
    LiteLLMRole,
    resolve_litellm_alias,
    resolve_litellm_base_url,
)
from orchestrator import dsh_graph

load_dotenv()

LITELLM_API_BASE = resolve_litellm_base_url()
HERMES_ROLE = resolve_litellm_alias(LiteLLMRole.ROUTER)
DSH_PLANNER_ROLE = resolve_litellm_alias(LiteLLMRole.PLANNER)
CODER_ROLE = resolve_litellm_alias(LiteLLMRole.CODER)
ARCHITECT_ROLE = resolve_litellm_alias(LiteLLMRole.ARCHITECT)
OPENCODE_RUNNER = os.getenv(
    "OPENCODE_RUNNER", f"opencode run --model litellm/{CODER_ROLE}"
)
OBSIDIAN_VAULT = Path(os.getenv("OBSIDIAN_VAULT_ROOT", r"A:\obsidian"))


def executer_double_boucle(prompt: str) -> dict:
    """Exécute un cycle complet dans le graphe Triple Agent (Hermes -> DSH -> OpenCode)."""
    state = dsh_graph.invoke({"task": prompt})
    return state


# Alias de compatibilité ascendante
def executer_boucle_rouge(prompt: str, image_path: str = None) -> dict:
    return executer_double_boucle(prompt)


if __name__ == "__main__":
    res = executer_double_boucle("Vérifier le pipeline de rapprochement LCR dans apd-compta code")
    print("Statut :", res.get("status"))
    print("Résultat :", res.get("result"))
