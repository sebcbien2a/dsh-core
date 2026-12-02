"""dsh_harness.py — Harnais Triple Agent en Double Boucle (Hermes / DSH 1017 / OpenCode)."""

import os
from pathlib import Path
from dotenv import load_dotenv
from orchestrator import dsh_graph

load_dotenv()

HERMES_MODELS = os.getenv("HERMES_LOOP1_MODELS", "MiMo,Hyd4")
DSH_MODEL = os.getenv("DSH_LOOP2_MODEL", "deepseek/deepseek-v4.1-flash-1017")
OPENCODE_RUNNER = os.getenv("OPENCODE_RUNNER", "opencode run --provider openrouter")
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
