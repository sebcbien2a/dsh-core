import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer

load_dotenv()

OBSIDIAN_VAULT_PATH = Path(os.getenv("OBSIDIAN_VAULT_PATH", r"A:\obsidian\dsh-vault"))
# Alias rétrocompatible aligné sur la racine unique dsh-vault
OBSIDIAN_ROOT = OBSIDIAN_VAULT_PATH
DSH_ROOT = Path(__file__).resolve().parent
APD_ROOT = Path(os.getenv("APD_COMPTA_ROOT", r"A:\apd-compta"))
DEFAULT_RAG_COLLECTION = os.getenv("OBSIDIAN_RAG_COLLECTION", "obsidian_rag")

mcp = MCPServer("dsh-memory-4d")


@mcp.tool()
def list_approved_obsidian_rules() -> str:
    """Liste les règles métier approuvées dans Obsidian (A:\\obsidian\\dsh-vault) et knowledge/rules avec leur SHA-256."""
    rules_dirs = [
        OBSIDIAN_VAULT_PATH / "05-memoire",
        OBSIDIAN_VAULT_PATH / "03-rag",
        OBSIDIAN_VAULT_PATH / "07-compta",
        DSH_ROOT / "knowledge" / "rules",
    ]
    seen: set[str] = set()
    results: list[dict[str, str]] = []
    for rdir in rules_dirs:
        if not rdir.exists():
            continue
        for md_file in sorted(rdir.rglob("RULE_*.md")):
            if md_file.name in seen:
                continue
            seen.add(md_file.name)
            sha256 = hashlib.sha256(md_file.read_bytes()).hexdigest()
            results.append({"file": md_file.name, "path": str(md_file), "sha256": sha256})
    return json.dumps(results, indent=2, ensure_ascii=False)


@mcp.tool()
def lookup_code_map(symbol_or_file: str, domain: str = "all") -> str:
    """Recherche un symbole ou fichier dans les notes d'architecture et Code_Maps de dsh-vault."""
    search_dirs = [
        OBSIDIAN_VAULT_PATH / "03-rag",
        OBSIDIAN_VAULT_PATH / "02-projets",
        OBSIDIAN_VAULT_PATH / "06-journal",
    ]
    targets: list[Path] = []
    for sdir in search_dirs:
        if not sdir.exists():
            continue
        for md in sorted(sdir.rglob("*.md")):
            name_low = md.name.lower()
            if domain in ("dsh", "infra") and "apd_compta" in name_low:
                continue
            if domain in ("apd", "compta") and "dsh_infra" in name_low:
                continue
            targets.append(md)

    matches: list[str] = []
    q = symbol_or_file.lower()
    for cmap in targets:
        current_header = ""
        for line in cmap.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("#"):
                current_header = line
            if q in line.lower():
                rel = cmap.relative_to(OBSIDIAN_VAULT_PATH).as_posix()
                matches.append(f"[{rel}] {current_header} -> {line.strip()}")
    return "\n".join(matches[:30]) if matches else f"Aucun symbole trouvé pour '{symbol_or_file}'."


@mcp.tool()
def recall_4d_context(query: str, top_k: int = 5) -> str:
    """Interroge simultanément Obsidian (dsh-vault), Qdrant (role-embed BGE-M3) et Neo4j (graphe)."""
    report: dict[str, object] = {
        "query": query,
        "vault_root": str(OBSIDIAN_VAULT_PATH),
        "code_map_hits": lookup_code_map(query).splitlines()[:10],
        "obsidian_rules": json.loads(list_approved_obsidian_rules()),
        "qdrant_collections": [],
        "semantic_hits": [],
        "neo4j_status": "offline",
        "graph_hits": [],
    }
    try:
        from qdrant_client import QdrantClient
        from memory_manager import embed_text_litellm

        qc = QdrantClient(url=os.getenv("QDRANT_URL", "http://localhost:6333"), timeout=5)
        cols = sorted([c.name for c in qc.get_collections().collections])
        report["qdrant_collections"] = cols
        if DEFAULT_RAG_COLLECTION in cols:
            query_vec = embed_text_litellm(query)
            response = qc.query_points(
                collection_name=DEFAULT_RAG_COLLECTION,
                query=query_vec,
                limit=max(1, int(top_k)),
                with_payload=True,
            )
            hits = []
            for pt in getattr(response, "points", []) or []:
                payload = dict(pt.payload or {})
                hits.append(
                    {
                        "score": round(float(pt.score), 4),
                        "source": payload.get("source", ""),
                        "heading": payload.get("heading", ""),
                        "excerpt": str(payload.get("text", ""))[:260].replace("\n", " ").strip(),
                    }
                )
            report["semantic_hits"] = hits
    except Exception as e:
        report["qdrant_error"] = str(e)

    try:
        from neo4j import GraphDatabase

        uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
        user = os.getenv("NEO4J_USER", "neo4j")
        pwd = os.getenv("NEO4J_PASSWORD", "dshcore2026")
        db = os.getenv("NEO4J_DATABASE", "neo4j")
        driver = GraphDatabase.driver(uri, auth=(user, pwd))
        try:
            driver.verify_connectivity()
            report["neo4j_status"] = "connected"
            tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_.-]{3,}", query)][:8]
            with driver.session(database=db) as session:
                rows = session.run(
                    """
                    MATCH (n:VaultNote)
                    OPTIONAL MATCH (n)-[:MENTIONS]->(e:VaultEntity)
                    OPTIONAL MATCH (n)-[:IN_FOLDER]->(f:VaultFolder)
                    WITH n, f, collect(DISTINCT e.name) AS entities
                    WHERE any(t IN $tokens WHERE
                        toLower(coalesce(n.title, '')) CONTAINS t OR
                        toLower(coalesce(n.path, '')) CONTAINS t OR
                        toLower(coalesce(n.excerpt, '')) CONTAINS t OR
                        any(ent IN entities WHERE toLower(ent) CONTAINS t)
                    )
                    RETURN n.path AS path, n.title AS title, f.name AS folder,
                           entities[0..10] AS entities, n.excerpt AS excerpt
                    LIMIT $limit
                    """,
                    tokens=tokens or [query.lower()],
                    limit=max(1, int(top_k)),
                ).data()
                report["graph_hits"] = rows
        finally:
            driver.close()
    except Exception as e:
        report["neo4j_error"] = str(e)

    return json.dumps(report, indent=2, ensure_ascii=False)


@mcp.tool()
def create_opencode_ticket(
    ticket_id: str,
    target_repo: str,
    target_file: str,
    target_lines: str,
    instructions: str,
) -> str:
    """Crée un ticket atomique DAG dans A:\\obsidian\\dsh-vault\\02-projets\\tickets_dag pour OpenCode."""
    tickets_dir = OBSIDIAN_VAULT_PATH / "02-projets" / "tickets_dag"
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
    return f"Ticket créé : {ticket_path}"


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        print(recall_4d_context("dsh-core LiteLLM"))
    else:
        mcp.run(transport="stdio")
