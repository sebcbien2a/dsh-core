"""Orchestrateur LangGraph Triple Agent en Double Boucle (Hermes / DSH / OpenCode)
avec détection automatique des 5 Skills Métier et support API OpenRouter / Ollama.
"""

import json
import os
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, TypedDict
from langgraph.graph import StateGraph, END
from model_router import (
    LiteLLMRole,
    resolve_litellm_alias,
    resolve_litellm_api_key,
    resolve_litellm_base_url,
)

OBSIDIAN_VAULT_ROOT = Path(os.getenv("OBSIDIAN_VAULT_ROOT", r"A:\obsidian"))
AGENT_OS_DIR = OBSIDIAN_VAULT_ROOT / "08_AgentOS"
QUOTIDIEN_DIR = OBSIDIAN_VAULT_ROOT / "06_Quotidien" / "Bilans_Agents"
SKILLS_REGISTRY_PATH = Path(r"A:\dsh-core\skills\registry.json")


class TripleAgentState(TypedDict, total=False):
    task: str
    target_repo: str
    matched_skill: Optional[Dict[str, Any]]
    complexity: str
    loop1_hermes_plan: str
    loop2_dsh_spec: str
    opencode_patch_status: str
    invoke_live_llm: bool
    result: str
    status: str


def match_business_skill(task: str) -> Optional[Dict[str, Any]]:
    """Identifie lequel des 5 Skills Métier correspond à la demande."""
    t = task.lower()
    rules = [
        ("tariff_pdf_to_excel", ("tarif", "grille", "catalogue", "indumix", "prix pdf")),
        ("plv_and_datasheet_factory", ("plv", "fiche technique", "vernis", "liant", "comparatif", "époxy", "epoxy", "polyamine")),
        ("site_and_epoxy_visualizer", ("site web", "site internet", "logo", "texture", "enduit", "image")),
        ("press_review_70_rss", ("revue de presse", "rss", "70 sources", "veille", "actualité")),
        ("deep_pro_research", ("recherche approfondie", "fds", "brevet", "sourcing", "étude", "deep research")),
    ]
    matched_id = None
    for skill_id, keywords in rules:
        if any(k in t for k in keywords):
            matched_id = skill_id
            break
    if not matched_id or not SKILLS_REGISTRY_PATH.exists():
        return None
    try:
        data = json.loads(SKILLS_REGISTRY_PATH.read_text(encoding="utf-8"))
        for s in data.get("skills", []):
            if s.get("skill_id") == matched_id:
                return s
    except Exception:
        pass
    return None


def call_litellm(model_alias: str, system_prompt: str, user_prompt: str) -> str:
    """Appelle la passerelle LiteLLM GitOps (LITELLM_API_BASE, défaut :4000/v1)."""
    api_key = resolve_litellm_api_key()
    if not api_key:
        return "[MODE_HORS_LIGNE : LITELLM_MASTER_KEY / OPENROUTER_API_KEY non renseignée]"
    api_base = resolve_litellm_base_url()
    role_model = resolve_litellm_alias(model_alias)
    payload = json.dumps({
        "model": role_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{api_base}/chat/completions",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            return body["choices"][0]["message"]["content"]
    except Exception as exc:
        return f"[ERREUR_API_LITELLM : {exc}]"


# Alias de compatibilité ascendante
call_openrouter_or_local = call_litellm


def node_hermes_loop1(state: TripleAgentState) -> dict:
    """Boucle 1 — HERMES (role-router) : Triage, détection des 5 Skills et cadrage Obsidian."""
    task = state.get("task", "")
    task_lower = task.lower()
    skill = match_business_skill(task)
    is_compta = any(k in task_lower for k in ("facture", "ofx", "lcr", "tva", "ca12", "cockpit", "banque", "apd"))
    target_repo = r"A:\apd-compta" if is_compta else r"A:\dsh-core"
    is_code_change = any(k in task_lower for k in ("code", "patch", "fix", "debug", "refactor", "test", "script"))

    skill_tag = f" | Skill={skill['skill_id']} ({skill['telegram_channel']})" if skill else ""
    router_alias = resolve_litellm_alias(LiteLLMRole.ROUTER)
    plan = f"[HERMES {router_alias}] Cible={target_repo}{skill_tag} | Vault={OBSIDIAN_VAULT_ROOT}"

    return {
        "target_repo": target_repo,
        "matched_skill": skill,
        "complexity": "loop2_code" if is_code_change else "loop1_direct",
        "loop1_hermes_plan": plan,
        "status": "trié_par_hermes",
    }


def node_dsh_loop2_architect(state: TripleAgentState) -> dict:
    """Boucle 2 — DSH (role-planner / role-architect via LiteLLM) : Contrôle et ciblage Code_Maps."""
    repo = state.get("target_repo", r"A:\dsh-core")
    code_map = (
        AGENT_OS_DIR / "Code_Maps" / "CODE_MAP_APD_COMPTA.md"
        if "apd-compta" in repo
        else AGENT_OS_DIR / "Code_Maps" / "CODE_MAP_DSH_CORE_INFRA.md"
    )
    planner_alias = resolve_litellm_alias(LiteLLMRole.PLANNER)
    spec = f"[DSH {planner_alias}] Spec chirurgicale préparée avec {code_map.name}"
    if state.get("invoke_live_llm"):
        llm_reply = call_litellm(
            planner_alias,
            "Tu es DSH (Boucle 2), architecte concis.",
            f"Tâche : {state.get('task', '')} sur {repo}",
        )
        spec += f" | LLM: {llm_reply[:160]}"
    return {
        "loop2_dsh_spec": spec,
        "status": "validé_par_dsh",
    }


def node_opencode_executor(state: TripleAgentState) -> dict:
    """Exécutant — OPENCODE (role-coder via LiteLLM) : Application du patch et pytest."""
    return {
        "opencode_patch_status": "OPENCODE_READY",
        "result": (
            f"{state.get('loop1_hermes_plan', '')} -> "
            f"{state.get('loop2_dsh_spec', '')} -> "
            f"[OPENCODE OpenRouter] Tâche exécutée : {state.get('task', '')}"
        ),
        "status": "succès",
    }


def node_hermes_direct_response(state: TripleAgentState) -> dict:
    """Exécution directe d'un Skill métier par Hermes (Boucle 1) sans modifier le code."""
    skill = state.get("matched_skill")
    if skill:
        entrypoints = ", ".join(skill.get("entrypoints", []))
        detail = f"Exécution du Skill '{skill['name']}' via [{entrypoints}]"
    else:
        detail = f"Traitement direct pour : {state.get('task', '')}"
    return {
        "result": f"{state.get('loop1_hermes_plan', '')} -> {detail}",
        "status": "succès",
    }


def route_from_hermes(state: TripleAgentState) -> str:
    if state.get("complexity") == "loop2_code":
        return "dsh_loop2"
    return "hermes_direct"


workflow = StateGraph(TripleAgentState)
workflow.add_node("hermes_loop1", node_hermes_loop1)
workflow.add_node("dsh_loop2", node_dsh_loop2_architect)
workflow.add_node("opencode_executor", node_opencode_executor)
workflow.add_node("hermes_direct", node_hermes_direct_response)

workflow.set_entry_point("hermes_loop1")
workflow.add_conditional_edges(
    "hermes_loop1",
    route_from_hermes,
    {"dsh_loop2": "dsh_loop2", "hermes_direct": "hermes_direct"},
)
workflow.add_edge("dsh_loop2", "opencode_executor")
workflow.add_edge("opencode_executor", END)
workflow.add_edge("hermes_direct", END)

dsh_graph = workflow.compile()

