"""DSH Tuile Switcher — Interface web locale légère (port 8095).

Usage::

    python scripts/tuile_switcher_app.py
    # puis ouvrir http://localhost:8095
"""

from __future__ import annotations

import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

# Allow direct execution from A:\dsh-core or scripts/
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from config.litellm.build_litellm_config import DEFAULT_OUTPUT_PATH
from services.tuile_switcher_service import (
    ACTIVE_TILE_STATE_PATH,
    COMPOSITIONS_PATH,
    DEFAULT_DRH_JOURNAL_PATH,
    DEFAULT_HERMES_CONFIG_PATH,
    append_drh_trial_note,
    apply_tile,
    dry_run_hermes_config,
    generate_hermes_auxiliary_config,
    load_active_tile_state,
    load_compositions_registry,
    resolve_tile_view,
)


class TileSelectionRequest(BaseModel):
    machine: str = "rog_flow"
    composition_id: str = "comp_1_site_code"
    tier: str = "high"
    phase2_comfyui: bool = False
    challenger_overrides: Dict[str, str] = Field(default_factory=dict)


class DrhNoteRequest(BaseModel):
    machine: str = "rog_flow"
    composition_id: str = "comp_7_banc_essai_drh"
    tier: str = "high"
    role: str = "role-coder"
    model_tested: str = "GLM-5.3"
    score: int = Field(ge=1, le=5, default=4)
    verdict: str = "Prolonger Essai"
    notes: str = ""


def _probe_litellm_liveliness(timeout: float = 1.5) -> dict[str, Any]:
    url = "http://localhost:4000/health/liveliness"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return {"alive": resp.status == 200, "status_code": resp.status, "url": url}
    except Exception:
        return {"alive": False, "status_code": None, "url": url}


def create_app(
    *,
    compositions_path: Path = COMPOSITIONS_PATH,
    output_path: Path = DEFAULT_OUTPUT_PATH,
    state_path: Path = ACTIVE_TILE_STATE_PATH,
    hermes_config_path: Path = DEFAULT_HERMES_CONFIG_PATH,
    drh_journal_path: Path = DEFAULT_DRH_JOURNAL_PATH,
) -> FastAPI:
    app = FastAPI(
        title="DSH Tuile Switcher",
        description="Pilotage visuel LiteLLM GitOps + Slots Auxiliaires Hermes + Veille DRH",
        version="1.0.0",
    )

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return _HTML_UI

    @app.get("/api/registry")
    def get_registry() -> dict[str, Any]:
        reg = load_compositions_registry(compositions_path)
        return {
            "matrix_reference": reg.get("matrix_reference"),
            "litellm_proxy_url": reg.get("litellm_proxy_url"),
            "machines": reg.get("machines"),
            "tiers": reg.get("tiers"),
            "compositions": reg.get("compositions"),
            "active_tile": load_active_tile_state(state_path),
            "litellm_health": _probe_litellm_liveliness(),
        }

    @app.post("/api/preview")
    def preview_tile(req: TileSelectionRequest) -> dict[str, Any]:
        reg = load_compositions_registry(compositions_path)
        try:
            return resolve_tile_view(
                reg,
                machine=req.machine,
                composition_id=req.composition_id,
                tier=req.tier,
                phase2_comfyui=req.phase2_comfyui,
                challenger_overrides=req.challenger_overrides,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/hermes-auxiliary")
    def get_hermes_auxiliary(req: TileSelectionRequest) -> dict[str, Any]:
        reg = load_compositions_registry(compositions_path)
        try:
            return generate_hermes_auxiliary_config(
                reg,
                machine=req.machine,
                composition_id=req.composition_id,
                tier=req.tier,
                phase2_comfyui=req.phase2_comfyui,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/hermes-auxiliary/dry-run")
    def dry_run_hermes(req: TileSelectionRequest) -> dict[str, Any]:
        reg = load_compositions_registry(compositions_path)
        try:
            return dry_run_hermes_config(
                reg,
                machine=req.machine,
                composition_id=req.composition_id,
                tier=req.tier,
                phase2_comfyui=req.phase2_comfyui,
                target_path=hermes_config_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/apply")
    def apply_selected_tile(req: TileSelectionRequest) -> dict[str, Any]:
        reg = load_compositions_registry(compositions_path)
        try:
            state = apply_tile(
                reg,
                machine=req.machine,
                composition_id=req.composition_id,
                tier=req.tier,
                phase2_comfyui=req.phase2_comfyui,
                challenger_overrides=req.challenger_overrides,
                output_path=output_path,
                state_path=state_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "status": "applied",
            "state": state,
            "litellm_health": _probe_litellm_liveliness(),
            "next_hint": "Exécutez 'docker compose restart litellm' pour recharger le proxy si nécessaire.",
        }

    @app.post("/api/drh-note")
    def save_drh_note(req: DrhNoteRequest) -> dict[str, Any]:
        try:
            target = append_drh_trial_note(
                machine=req.machine,
                composition_id=req.composition_id,
                tier=req.tier,
                role=req.role,
                model_tested=req.model_tested,
                score=req.score,
                verdict=req.verdict,
                notes=req.notes,
                journal_path=drh_journal_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "saved", "journal_path": str(target)}

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "litellm": _probe_litellm_liveliness()}

    return app


_HTML_UI = r"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>DSH Tuile Switcher — LiteLLM GitOps & Hermes Auxiliary</title>
<style>
  :root {
    --bg: #0b1020;
    --panel: #121a30;
    --panel-2: #182340;
    --border: #263459;
    --text: #e6ecff;
    --muted: #93a4cc;
    --accent: #6366f1;
    --accent-2: #22d3ee;
    --ok: #22c55e;
    --warn: #f59e0b;
    --err: #ef4444;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    --sans: "Segoe UI", system-ui, -apple-system, sans-serif;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: var(--sans); background: var(--bg); color: var(--text);
    line-height: 1.45;
  }
  header {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 12px; padding: 16px 24px; background: #0f172a; border-bottom: 1px solid var(--border);
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .brand h1 { margin: 0; font-size: 1.25rem; letter-spacing: 0.2px; }
  .brand small { color: var(--muted); display: block; font-size: 0.8rem; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px;
    border-radius: 999px; font-size: 0.78rem; font-weight: 600;
    border: 1px solid var(--border); background: var(--panel-2);
  }
  .pill.ok { border-color: rgba(34,197,94,.45); color: #86efac; background: rgba(34,197,94,.12); }
  .pill.err { border-color: rgba(239,68,68,.5); color: #fca5a5; background: rgba(239,68,68,.12); }
  .pill.warn { border-color: rgba(245,158,11,.5); color: #fde68a; background: rgba(245,158,11,.12); }
  .pill.info { border-color: rgba(34,211,238,.4); color: #a5f3fc; background: rgba(34,211,238,.1); }
  main { max-width: 1380px; margin: 0 auto; padding: 20px 24px 48px; display: grid; gap: 18px; }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px;
  }
  .card h2 {
    margin: 0 0 12px; font-size: 1rem; display: flex; align-items: center;
    justify-content: space-between; gap: 10px;
  }
  .controls-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
  @media (max-width: 900px) { .controls-grid { grid-template-columns: 1fr; } }
  .seg-group { display: flex; flex-wrap: wrap; gap: 8px; }
  .seg-btn {
    cursor: pointer; border: 1px solid var(--border); background: var(--panel-2);
    color: var(--text); padding: 8px 14px; border-radius: 8px; font-weight: 600;
    font-size: 0.88rem; transition: .15s;
  }
  .seg-btn:hover { border-color: var(--accent); }
  .seg-btn.active { background: var(--accent); border-color: #818cf8; color: #fff; }
  .comp-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 10px;
  }
  .comp-card {
    cursor: pointer; text-align: left; border: 1px solid var(--border);
    background: var(--panel-2); color: var(--text); padding: 12px; border-radius: 10px;
    transition: .15s; display: flex; flex-direction: column; gap: 4px;
  }
  .comp-card:hover { border-color: var(--accent-2); }
  .comp-card.active { border-color: var(--accent-2); background: rgba(99,102,241,.22); box-shadow: 0 0 0 1px var(--accent-2) inset; }
  .comp-card.drh { border-style: dashed; }
  .comp-title { font-weight: 700; font-size: 0.9rem; }
  .comp-desc { font-size: 0.78rem; color: var(--muted); }
  .vram-bar-wrap { margin-top: 8px; }
  .vram-track { height: 12px; background: #0f172a; border-radius: 999px; overflow: hidden; border: 1px solid var(--border); }
  .vram-fill { height: 100%; background: linear-gradient(90deg, #22c55e, #22d3ee); transition: width .25s; }
  .vram-fill.warn { background: linear-gradient(90deg, #f59e0b, #fb923c); }
  .vram-fill.err { background: linear-gradient(90deg, #ef4444, #dc2626); }
  .alert {
    margin-top: 10px; padding: 10px 12px; border-radius: 8px; font-size: 0.86rem;
    border: 1px solid;
  }
  .alert.err { background: rgba(239,68,68,.12); border-color: rgba(239,68,68,.5); color: #fecaca; }
  .alert.warn { background: rgba(245,158,11,.12); border-color: rgba(245,158,11,.5); color: #fde68a; }
  .alert.ok { background: rgba(34,197,94,.12); border-color: rgba(34,197,94,.45); color: #bbf7d0; }
  table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
  th, td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }
  th { color: var(--muted); font-weight: 600; font-size: 0.78rem; text-transform: uppercase; letter-spacing: .4px; }
  code { font-family: var(--mono); font-size: 0.82rem; background: #0c1326; padding: 2px 6px; border-radius: 5px; color: #93c5fd; }
  .actions-bar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  .btn {
    cursor: pointer; border: 1px solid var(--border); background: var(--panel-2); color: var(--text);
    padding: 9px 15px; border-radius: 8px; font-weight: 600; font-size: 0.88rem; transition: .15s;
  }
  .btn:hover:not(:disabled) { border-color: var(--accent-2); }
  .btn.primary { background: var(--accent); border-color: #818cf8; color: #fff; }
  .btn.success { background: #15803d; border-color: #22c55e; color: #fff; }
  .btn:disabled { opacity: .45; cursor: not-allowed; }
  pre {
    background: #070b16; border: 1px solid var(--border); border-radius: 8px;
    padding: 12px; overflow: auto; max-height: 360px; font-family: var(--mono);
    font-size: 0.8rem; color: #cbd5e1; margin: 10px 0 0;
  }
  .chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
  .chip-muted {
    background: rgba(148,163,184,.12); border: 1px solid var(--border);
    color: var(--muted); padding: 4px 9px; border-radius: 6px; font-size: 0.78rem;
  }
  .opt-row { margin-top: 10px; display: flex; align-items: center; gap: 10px; font-size: 0.88rem; }
  .drh-form { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-top: 10px; }
  .drh-form label { display: flex; flex-direction: column; gap: 4px; font-size: 0.8rem; color: var(--muted); }
  .drh-form input, .drh-form select, .drh-form textarea {
    background: #0c1326; color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 7px 9px; font-family: var(--sans); font-size: 0.85rem;
  }
  .hidden { display: none !important; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <div>
      <h1>DSH Tuile Switcher</h1>
      <small id="matrixRef">Chargement du registre compositions.yaml…</small>
    </div>
  </div>
  <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
    <span id="litellmBadge" class="pill">LiteLLM :4000 …</span>
    <span id="activeTileBadge" class="pill info">Aucune tuile appliquée</span>
  </div>
</header>

<main>
  <section class="card">
    <div class="controls-grid">
      <div>
        <h2>1. Machine cible</h2>
        <div id="machineSelector" class="seg-group"></div>
        <div id="machineDesc" style="margin-top:8px;font-size:.82rem;color:var(--muted);"></div>
      </div>
      <div>
        <h2>2. Palier d'exécution</h2>
        <div id="tierSelector" class="seg-group"></div>
        <div id="tierDesc" style="margin-top:8px;font-size:.82rem;color:var(--muted);"></div>
      </div>
    </div>
    <div style="margin-top:16px;">
      <h2>3. Composition métier ou Banc d'Essai DRH</h2>
      <div id="compGrid" class="comp-grid"></div>
      <div id="phase2Wrap" class="opt-row hidden">
        <label style="display:flex;align-items:center;gap:8px;cursor:pointer;">
          <input type="checkbox" id="phase2Check" />
          <span id="phase2Label">Option Phase 2 ComfyUI (détourage / upscale — exclusif 48 Go EPYC)</span>
        </label>
      </div>
    </div>
  </section>

  <section class="card">
    <h2>
      <span>Garde-fou VRAM & Phase active</span>
      <span id="vramSummary" class="pill">0 / 6 Go</span>
    </h2>
    <div class="vram-bar-wrap">
      <div class="vram-track"><div id="vramFill" class="vram-fill" style="width:0%"></div></div>
    </div>
    <div id="vramAlerts"></div>
    <div class="actions-bar" style="margin-top:14px;">
      <button id="btnApply" class="btn primary">Appliquer cette tuile</button>
      <button id="btnToggleDrhForm" class="btn success">Noter cet essai DRH</button>
      <span id="applyFeedback" style="font-size:.85rem;color:var(--muted);"></span>
    </div>

    <div id="drhFormWrap" class="hidden" style="margin-top:14px;border-top:1px solid var(--border);padding-top:12px;">
      <strong style="font-size:.9rem;">Consigner dans <code>A:\obsidian\dsh-vault\06-journal\TESTS_MODELES_DRH.md</code></strong>
      <div class="drh-form">
        <label>Rôle testé
          <select id="drhRole">
            <option value="role-architect">role-architect</option>
            <option value="role-planner">role-planner</option>
            <option value="role-coder" selected>role-coder</option>
            <option value="role-vision">role-vision</option>
            <option value="role-fast">role-fast</option>
            <option value="role-rag">role-rag</option>
            <option value="role-aux-nano">role-aux-nano</option>
            <option value="role-aux-mid">role-aux-mid</option>
            <option value="role-aux-compression">role-aux-compression</option>
            <option value="role-review">role-review</option>
          </select>
        </label>
        <label>Modèle / Challenger
          <input id="drhModel" value="GLM-5.3" />
        </label>
        <label>Note (/5)
          <select id="drhScore">
            <option value="5">5 / 5 — Excellent</option>
            <option value="4" selected>4 / 5 — Très bon</option>
            <option value="3">3 / 5 — Correct</option>
            <option value="2">2 / 5 — Limite</option>
            <option value="1">1 / 5 — Rejeté</option>
          </select>
        </label>
        <label>Verdict DRH
          <select id="drhVerdict">
            <option value="Garder Titulaire">Garder Titulaire</option>
            <option value="Prolonger Essai" selected>Prolonger Essai</option>
            <option value="Promouvoir Challenger">Promouvoir Challenger</option>
            <option value="Écarter Challenger">Écarter Challenger</option>
          </select>
        </label>
      </div>
      <div style="margin-top:8px;">
        <textarea id="drhNotes" rows="2" style="width:100%;" placeholder="Latence, qualité code/JSON, coût, respect cap 32K, comportement thinking…"></textarea>
      </div>
      <div class="actions-bar" style="margin-top:8px;">
        <button id="btnSaveDrh" class="btn success">Enregistrer dans TESTS_MODELES_DRH.md</button>
        <span id="drhFeedback" style="font-size:.84rem;"></span>
      </div>
    </div>
  </section>

  <section id="drhBenchCard" class="card hidden">
    <h2>🧪 Banc d'Essai DRH — Titulaire vs Challengers par rôle</h2>
    <p style="margin:0 0 10px;font-size:.84rem;color:var(--muted);">
      Sélectionnez un challenger à tester sur un ou plusieurs rôles. Le garde-fou VRAM vérifie immédiatement la compatibilité avec la machine active.
    </p>
    <table>
      <thead><tr><th>Rôle</th><th>Titulaire</th><th>Sélection active (Titulaire / Challenger)</th></tr></thead>
      <tbody id="drhBenchBody"></tbody>
    </table>
  </section>

  <section id="comfyuiCard" class="card hidden">
    <h2>
      <span id="comfyuiTitle">Suite ComfyUI active (Phase 2 — 48 Go VRAM)</span>
      <a id="comfyuiLink" href="http://localhost:8188" target="_blank" rel="noopener" class="btn primary" style="text-decoration:none;font-size:.82rem;padding:6px 12px;">
        Ouvrir ComfyUI (http://localhost:8188)
      </a>
    </h2>
    <div id="comfyuiTools" class="chips"></div>
    <div id="comfyuiCpuRamNote" class="alert ok hidden"></div>
  </section>

  <section class="card">
    <h2>Slots principaux de la composition</h2>
    <div id="moaBanner" class="alert ok hidden" style="margin-top:0;margin-bottom:10px;"></div>
    <table>
      <thead><tr><th>Alias LiteLLM</th><th>Harnais / Usage</th><th>Modèle / Routage effectif</th><th>Backend</th></tr></thead>
      <tbody id="mainSlotsBody"></tbody>
    </table>
  </section>

  <section class="card">
    <h2>
      <span>Slots Auxiliaires Hermes (0 Mo VRAM au repos)</span>
      <span class="pill ok">0 Mo VRAM au repos</span>
    </h2>
    <p style="margin:0 0 10px;font-size:.84rem;color:var(--muted);">
      Inclut les 15 slots actifs dont les <strong>3 slots cachés hors UI Desktop</strong> (<code>background_review</code>, <code>goal_judge</code>, <code>monitor</code>).
    </p>
    <table>
      <thead><tr><th>Slot Hermes</th><th>Alias LiteLLM</th><th>Routage effectif</th><th>Fallback chain</th></tr></thead>
      <tbody id="auxSlotsBody"></tbody>
    </table>
    <div style="margin-top:12px;">
      <strong style="font-size:.82rem;color:var(--muted);">Slots sans LLM explicitement exclus :</strong>
      <div id="excludedChips" class="chips"></div>
    </div>
    <div class="actions-bar" style="margin-top:14px;">
      <button id="btnGenHermes" class="btn primary">Générer le bloc auxiliary: pour ~/.hermes/config.yaml</button>
      <button id="btnCopyHermes" class="btn hidden">Copier YAML</button>
      <button id="btnDryRunHermes" class="btn">Dry-run ~/.hermes/config.yaml</button>
      <span id="hermesFeedback" style="font-size:.84rem;color:var(--muted);"></span>
    </div>
    <pre id="hermesYamlOut" class="hidden"></pre>
  </section>
</main>

<script>
const state = {
  registry: null,
  machine: "rog_flow",
  composition_id: "comp_1_site_code",
  tier: "high",
  phase2_comfyui: false,
  challenger_overrides: {},
  lastHermesYaml: "",
};

async function api(path, body = null) {
  const opts = body ? { method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body) } : {};
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || "Erreur API");
  return data;
}

function renderSelectors() {
  const reg = state.registry;
  document.getElementById("matrixRef").textContent = `${reg.matrix_reference} • Proxy ${reg.litellm_proxy_url}`;
  const hb = document.getElementById("litellmBadge");
  if (reg.litellm_health && reg.litellm_health.alive) {
    hb.className = "pill ok"; hb.textContent = "LiteLLM :4000 HTTP 200";
  } else {
    hb.className = "pill warn"; hb.textContent = "LiteLLM :4000 hors ligne";
  }
  const ab = document.getElementById("activeTileBadge");
  if (reg.active_tile) {
    ab.textContent = `Actif : ${reg.active_tile.machine} / ${reg.active_tile.composition_id} (${reg.active_tile.tier})`;
  }

  const ms = document.getElementById("machineSelector");
  ms.innerHTML = "";
  Object.values(reg.machines).forEach(m => {
    const b = document.createElement("button");
    b.className = "seg-btn" + (state.machine === m.id ? " active" : "");
    b.textContent = m.label;
    b.onclick = () => { state.machine = m.id; if (m.id === "rog_flow") state.phase2_comfyui = false; renderAll(); };
    ms.appendChild(b);
  });
  document.getElementById("machineDesc").textContent = reg.machines[state.machine].description;

  const ts = document.getElementById("tierSelector");
  ts.innerHTML = "";
  Object.values(reg.tiers).forEach(t => {
    const b = document.createElement("button");
    b.className = "seg-btn" + (state.tier === t.id ? " active" : "");
    b.textContent = t.label;
    b.onclick = () => { state.tier = t.id; renderAll(); };
    ts.appendChild(b);
  });
  document.getElementById("tierDesc").textContent = reg.tiers[state.tier].description;

  const cg = document.getElementById("compGrid");
  cg.innerHTML = "";
  reg.compositions.forEach(c => {
    const b = document.createElement("button");
    b.className = "comp-card" + (state.composition_id === c.id ? " active" : "") + (c.category === "drh_bench" ? " drh" : "");
    b.innerHTML = `<div class="comp-title">${c.icon} ${c.number}. ${c.short_name}</div><div class="comp-desc">${c.name}</div>`;
    b.onclick = () => {
      state.composition_id = c.id;
      if (!c.supports_phase2_comfyui_option) state.phase2_comfyui = false;
      renderAll();
    };
    cg.appendChild(b);
  });

  const activeComp = reg.compositions.find(c => c.id === state.composition_id);
  const p2Wrap = document.getElementById("phase2Wrap");
  const p2Chk = document.getElementById("phase2Check");
  if (activeComp && activeComp.supports_phase2_comfyui_option) {
    p2Wrap.classList.remove("hidden");
    document.getElementById("phase2Label").textContent = activeComp.phase2_option_label || "Option Phase 2 ComfyUI";
    p2Chk.checked = state.phase2_comfyui;
  } else {
    p2Wrap.classList.add("hidden");
  }
}

async function refreshPreview() {
  const payload = {
    machine: state.machine,
    composition_id: state.composition_id,
    tier: state.tier,
    phase2_comfyui: state.phase2_comfyui,
    challenger_overrides: state.composition_id === "comp_7_banc_essai_drh" ? state.challenger_overrides : {},
  };
  const view = await api("/api/preview", payload);

  // VRAM bar & alerts
  const v = view.vram;
  const pct = Math.min(100, Math.round((v.estimated_vram_gb / v.budget_gb) * 100));
  const fill = document.getElementById("vramFill");
  fill.style.width = pct + "%";
  fill.className = "vram-fill" + (!v.ok ? " err" : pct >= 90 ? " warn" : "");
  const sum = document.getElementById("vramSummary");
  sum.className = "pill " + (!v.ok ? "err" : pct >= 90 ? "warn" : "ok");
  sum.textContent = `${v.estimated_vram_gb} / ${v.budget_gb} Go VRAM • ${v.phase}`;

  const alerts = document.getElementById("vramAlerts");
  alerts.innerHTML = "";
  v.violations.forEach(msg => { alerts.innerHTML += `<div class="alert err">⛔ ${msg}</div>`; });
  v.warnings.forEach(msg => { alerts.innerHTML += `<div class="alert warn">⚠️ ${msg}</div>`; });
  document.getElementById("btnApply").disabled = !v.ok;

  // Main slots table
  const moaBanner = document.getElementById("moaBanner");
  if (view.moa_architect_topology) {
    const m = view.moa_architect_topology;
    const refs = (m.references || []).map(r => `${r.name} (reasoning_effort: ${r.reasoning_effort})`).join(" + ");
    moaBanner.innerHTML = `🏛️ <strong>Topologie MoA ${m.version} (<code>role-architect</code>)</strong> : Agrégateur <strong>${m.aggregator}</strong> ← Références <strong>${refs}</strong> • <code>fanout: ${m.fanout}</code>`;
    moaBanner.classList.remove("hidden");
  } else {
    moaBanner.classList.add("hidden");
  }
  const mb = document.getElementById("mainSlotsBody");
  mb.innerHTML = view.main_slots.map(s => `
    <tr>
      <td><code>${s.role}</code>${s.is_challenger ? ' <span class="pill warn">Challenger</span>' : ""}${s.trial ? ' <span class="pill info">Essai</span>' : ""}</td>
      <td><strong>${s.harness}</strong><div style="font-size:.78rem;color:var(--muted);">${s.purpose}</div></td>
      <td>${s.model_display}</td>
      <td><span class="pill">${s.backend}</span></td>
    </tr>`).join("");

  // ComfyUI Phase 2 suite card (Compositions 2, 3, 6)
  const comfyCard = document.getElementById("comfyuiCard");
  if (view.comfyui_suite) {
    comfyCard.classList.remove("hidden");
    const cs = view.comfyui_suite;
    document.getElementById("comfyuiTitle").textContent =
      cs.title + (cs.active_phase2 ? " — ACTIVE" : " — disponible en Phase 2 EPYC");
    const link = document.getElementById("comfyuiLink");
    link.href = cs.url;
    link.textContent = `Ouvrir ComfyUI (${cs.url})`;
    document.getElementById("comfyuiTools").innerHTML = cs.tools.map(t =>
      `<span class="pill ${t.trial ? "info" : "ok"}">${t.name} — ${t.role}</span>`
    ).join("");
    const noteEl = document.getElementById("comfyuiCpuRamNote");
    if (cs.cpu_ram_local_pur_note) {
      noteEl.textContent = "💡 " + cs.cpu_ram_local_pur_note;
      noteEl.classList.remove("hidden");
    } else {
      noteEl.classList.add("hidden");
    }
  } else {
    comfyCard.classList.add("hidden");
  }

  // Hermes auxiliary slots
  const ab = document.getElementById("auxSlotsBody");
  ab.innerHTML = view.hermes_auxiliary.slots.map(s => `
    <tr>
      <td><code>${s.slot}</code>${s.hidden_from_desktop_ui ? ' <span class="pill warn">Caché hors UI Desktop</span>' : ""}
          <div style="font-size:.76rem;color:var(--muted);">${s.purpose}</div></td>
      <td><code>${s.alias}</code></td>
      <td>${s.effective_routing}</td>
      <td>${s.fallback_chain.map(f => `<code>${f}</code>`).join(" → ")}</td>
    </tr>`).join("");

  const ec = document.getElementById("excludedChips");
  ec.innerHTML = view.hermes_auxiliary.excluded_non_llm_slots.map(e =>
    `<span class="chip-muted" title="${e.reason}"><code>${e.slot}</code> — sans LLM</span>`
  ).join("");

  // DRH Bench card (Composition 7)
  const benchCard = document.getElementById("drhBenchCard");
  if (view.drh_bench_matrix) {
    benchCard.classList.remove("hidden");
    const tbody = document.getElementById("drhBenchBody");
    tbody.innerHTML = "";
    Object.entries(view.drh_bench_matrix).forEach(([role, info]) => {
      const tr = document.createElement("tr");
      const sel = document.createElement("select");
      sel.style.cssText = "background:#0c1326;color:var(--text);border:1px solid var(--border);border-radius:6px;padding:6px;width:100%;";
      const optT = document.createElement("option");
      optT.value = "";
      optT.textContent = `Titulaire — ${info.titulaire.label}`;
      sel.appendChild(optT);
      (info.challengers || []).forEach(ch => {
        const opt = document.createElement("option");
        opt.value = ch.slug;
        opt.textContent = `Challenger — ${ch.label} (${ch.vram_gb} Go)`;
        if (state.challenger_overrides[role] === ch.slug) opt.selected = true;
        sel.appendChild(opt);
      });
      sel.onchange = () => {
        if (sel.value) state.challenger_overrides[role] = sel.value;
        else delete state.challenger_overrides[role];
        refreshPreview();
      };
      tr.innerHTML = `<td><code>${role}</code></td><td>${info.titulaire.label}<div style="font-size:.76rem;color:var(--muted);">${info.titulaire.slug}</div></td>`;
      const tdSel = document.createElement("td");
      tdSel.appendChild(sel);
      tr.appendChild(tdSel);
      tbody.appendChild(tr);
    });
  } else {
    benchCard.classList.add("hidden");
  }
}

async function renderAll() {
  renderSelectors();
  await refreshPreview();
}

document.getElementById("phase2Check").onchange = (e) => {
  state.phase2_comfyui = e.target.checked;
  refreshPreview();
};

document.getElementById("btnApply").onclick = async () => {
  const fb = document.getElementById("applyFeedback");
  fb.textContent = "Application en cours…";
  try {
    const res = await api("/api/apply", {
      machine: state.machine,
      composition_id: state.composition_id,
      tier: state.tier,
      phase2_comfyui: state.phase2_comfyui,
      challenger_overrides: state.composition_id === "comp_7_banc_essai_drh" ? state.challenger_overrides : {},
    });
    fb.style.color = "#86efac";
    fb.textContent = `✅ Config régénérée (${res.state.phase}). ${res.next_hint}`;
    document.getElementById("activeTileBadge").textContent =
      `Actif : ${res.state.machine} / ${res.state.composition_id} (${res.state.tier})`;
  } catch (err) {
    fb.style.color = "#fca5a5";
    fb.textContent = `⛔ ${err.message}`;
  }
};

document.getElementById("btnGenHermes").onclick = async () => {
  const fb = document.getElementById("hermesFeedback");
  const out = document.getElementById("hermesYamlOut");
  try {
    const res = await api("/api/hermes-auxiliary", {
      machine: state.machine,
      composition_id: state.composition_id,
      tier: state.tier,
      phase2_comfyui: state.phase2_comfyui,
    });
    state.lastHermesYaml = res.yaml_text;
    out.textContent = res.yaml_text;
    out.classList.remove("hidden");
    document.getElementById("btnCopyHermes").classList.remove("hidden");
    fb.textContent = `${res.active_slots_count} slots générés (dont ${res.hidden_slots_included.join(", ")}).`;
  } catch (err) {
    fb.textContent = `⛔ ${err.message}`;
  }
};

document.getElementById("btnDryRunHermes").onclick = async () => {
  const fb = document.getElementById("hermesFeedback");
  const out = document.getElementById("hermesYamlOut");
  try {
    const res = await api("/api/hermes-auxiliary/dry-run", {
      machine: state.machine,
      composition_id: state.composition_id,
      tier: state.tier,
      phase2_comfyui: state.phase2_comfyui,
    });
    state.lastHermesYaml = res.yaml_preview;
    out.textContent =
      `# DRY-RUN (aucune écriture effectuée)\n` +
      `# Cible : ${res.target_path} (existe=${res.target_exists})\n` +
      `# Clés existantes : ${res.existing_top_level_keys.join(", ") || "(aucune)"}\n\n` +
      res.yaml_preview;
    out.classList.remove("hidden");
    document.getElementById("btnCopyHermes").classList.remove("hidden");
    fb.textContent = `Dry-run prêt sur ${res.target_path} (0 écriture).`;
  } catch (err) {
    fb.textContent = `⛔ ${err.message}`;
  }
};

document.getElementById("btnCopyHermes").onclick = async () => {
  if (!state.lastHermesYaml) return;
  await navigator.clipboard.writeText(state.lastHermesYaml);
  document.getElementById("hermesFeedback").textContent = "✅ Bloc auxiliary: copié dans le presse-papiers.";
};

document.getElementById("btnToggleDrhForm").onclick = () => {
  document.getElementById("drhFormWrap").classList.toggle("hidden");
};

document.getElementById("btnSaveDrh").onclick = async () => {
  const fb = document.getElementById("drhFeedback");
  try {
    const res = await api("/api/drh-note", {
      machine: state.machine,
      composition_id: state.composition_id,
      tier: state.tier,
      role: document.getElementById("drhRole").value,
      model_tested: document.getElementById("drhModel").value,
      score: Number(document.getElementById("drhScore").value),
      verdict: document.getElementById("drhVerdict").value,
      notes: document.getElementById("drhNotes").value,
    });
    fb.style.color = "#86efac";
    fb.textContent = `✅ Essai enregistré dans ${res.journal_path}`;
    document.getElementById("drhNotes").value = "";
  } catch (err) {
    fb.style.color = "#fca5a5";
    fb.textContent = `⛔ ${err.message}`;
  }
};

(async () => {
  state.registry = await api("/api/registry");
  if (state.registry.active_tile) {
    state.machine = state.registry.active_tile.machine || "rog_flow";
    state.composition_id = state.registry.active_tile.composition_id || "comp_1_site_code";
    state.tier = state.registry.active_tile.tier || "high";
  }
  await renderAll();
})();
</script>
</body>
</html>
"""

app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8095)
