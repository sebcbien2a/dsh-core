import hashlib
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from mcp.server.mcpserver import MCPServer

OBSIDIAN_ROOT = Path(os.getenv("OBSIDIAN_VAULT_ROOT", r"A:\obsidian"))
DSH_ROOT = Path(r"A:\dsh-core")
APD_ROOT = Path(r"A:\apd-compta")

mcp = MCPServer("dsh-memory-4d")

@mcp.tool()
def list_approved_obsidian_rules() -> str:
    """Liste les regles metier approuvees dans Obsidian (SSOT) avec leur empreinte SHA-256."""
    rules_dirs = [
        OBSIDIAN_ROOT / "04_Domaines" / "Compta_Gestion_LCR",
        DSH_ROOT / "knowledge" / "rules" / "accounting",
    ]
    seen = set()
    results = []
    for rdir in rules_dirs:
        if not rdir.exists():
            continue
        for md_file in sorted(rdir.glob("RULE_*.md")):
            if md_file.name in seen:
                continue
            seen.add(md_file.name)
            sha256 = hashlib.sha256(md_file.read_bytes()).hexdigest()
            results.append({"file": md_file.name, "path": str(md_file), "sha256": sha256})
    return json.dumps(results, indent=2, ensure_ascii=False)

@mcp.tool()
def lookup_code_map(symbol_or_file: str, domain: str = "all") -> str:
    """Trouve les numeros de lignes exacts d'un fichier, d'une classe ou d'une fonction dans les Code_Maps."""
    code_maps_dir = OBSIDIAN_ROOT / "08_AgentOS" / "Code_Maps"
    targets = []
    if domain in ("all", "dsh", "infra"):
        targets.append(code_maps_dir / "CODE_MAP_DSH_CORE_INFRA.md")
    if domain in ("all", "apd", "compta"):
        targets.append(code_maps_dir / "CODE_MAP_APD_COMPTA.md")

    matches = []
    q = symbol_or_file.lower()
    for cmap in targets:
        if not cmap.exists():
            continue
        current_header = ""
        for line in cmap.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("## "):
                current_header = line
            if q in line.lower():
                matches.append(f"[{cmap.name}] {current_header} -> {line}")
    return "\n".join(matches[:30]) if matches else f"Aucun symbole trouve pour '{symbol_or_file}'."

@mcp.tool()
def recall_4d_context(query: str) -> str:
    """Interroge simultanement les regles Obsidian, les Code_Maps, Qdrant (6333) et Neo4j (7687)."""
    report = {
        "query": query,
        "code_map_hits": lookup_code_map(query).splitlines()[:10],
        "obsidian_rules": json.loads(list_approved_obsidian_rules()),
        "qdrant_collections": [],
        "neo4j_status": "offline",
    }
    try:
        from qdrant_client import QdrantClient
        qc = QdrantClient(url=os.getenv("QDRANT_URL", "http://localhost:6333"), timeout=3)
        report["qdrant_collections"] = sorted([c.name for c in qc.get_collections().collections])
    except Exception as e:
        report["qdrant_error"] = str(e)

    try:
        from services.persistence_manager import Neo4jGraphStore
        store = Neo4jGraphStore.from_env()
        if store.verify_connectivity():
            report["neo4j_status"] = "connected_v1.0.2"
        store.close()
    except Exception as e:
        report["neo4j_error"] = str(e)

    return json.dumps(report, indent=2, ensure_ascii=False)

@mcp.tool()
def create_opencode_ticket(ticket_id: str, target_repo: str, target_file: str, target_lines: str, instructions: str) -> str:
    """Cree un ticket atomique DAG dans A:\obsidian\08_AgentOS\Tickets_DAG pour OpenCode."""
    tickets_dir = OBSIDIAN_ROOT / "08_AgentOS" / "Tickets_DAG"
    tickets_dir.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(c for c in ticket_id if c.isalnum() or c in ("-", "_"))
    ticket_path = tickets_dir / f"{safe_id}.md"
    content = (
        f"---\n"
        f'ticket_id: "{safe_id}"\n'
        f'status: "todo"\n'
        f'created_at: "{datetime.now().isoformat()}"\n'
        f'target_repo: "{target_repo}"\n'
        f'target_file: "{target_file}"\n'
        f'target_lines: "{target_lines}"\n'
        f"---\n\n"
        f"# Ticket {safe_id} — {target_file} ({target_lines})\n\n"
        f"## Instructions Chirurgicales\n{instructions}\n"
    )
    ticket_path.write_text(content, encoding="utf-8")
    return f"Ticket cree : {ticket_path}"

if __name__ == "__main__":
    if "--selftest" in sys.argv:
        print(recall_4d_context("persistence_manager"))
    else:
        mcp.run(transport="stdio")
