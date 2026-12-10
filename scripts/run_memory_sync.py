"""Synchronisation mémorielle complète DSH-Core : Obsidian (dsh-vault) -> Qdrant (BGE-M3 1024d) + Neo4j.

Usage::

    python scripts/run_memory_sync.py
    python scripts/run_memory_sync.py --vault "A:\\obsidian\\dsh-vault"
    python scripts/run_memory_sync.py --query "Architecture dsh-core LiteLLM v1.7"
    python scripts/run_memory_sync.py --align-only
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

load_dotenv()

from memory_manager import (
    DEFAULT_OBSIDIAN_COLLECTION,
    EMBED_VECTOR_DIMS,
    OBSIDIAN_VAULT_PATH,
    embed_text_litellm,
    embed_texts_litellm,
    ensure_qdrant_collection_dims,
)
from schemas.obsidian_vault_schema import VectorPoint
from services.obsidian_vault_service import (
    DEFAULT_RAG_EXCLUDED_PATHS,
    hash_file,
    iter_vault_rag_files,
    parse_note,
    rag_sync,
)

# Collections Qdrant du socle à aligner sur la dimension role-embed (BGE-M3 = 1024d)
# uniquement si elles sont vides (points_count == 0 -> zéro perte de données).
MANAGED_QDRANT_COLLECTIONS: tuple[str, ...] = (
    DEFAULT_OBSIDIAN_COLLECTION,
    "mem0",
    "document_bus",
    "agent_skills",
    "invoices",
    "research_cache",
    "teacher_student_metrics",
)

# Entités canoniques extraites pour le graphe Neo4j (:VaultNote)-[:MENTIONS]->(:VaultEntity)
CANONICAL_GRAPH_ENTITIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("dsh-core", ("dsh-core", "dsh_core", "dsh infra", "dsh-infra")),
    ("apd-compta", ("apd-compta", "apd_compta", "cockpit comptable", "lancer_cockpit_apd")),
    ("LiteLLM", ("litellm", "role-architect", "role-planner", "role-coder", "role-embed", "role-aux-compression")),
    ("Matrice DRH v1.7", ("v1.7", "drh", "scaledown/summarize", "claude-haiku-5.5")),
    ("Qdrant", ("qdrant", "obsidian_rag", "6333")),
    ("Neo4j", ("neo4j", "7687", "vaultnote")),
    ("Mem0", ("mem0", "memoire episodique")),
    ("Obsidian", ("obsidian", "dsh-vault", "03-rag")),
    ("Hermes", ("hermes", "auxiliary.", "role-aux-nano", "role-aux-mid")),
    ("BGE-M3", ("bge-m3", "baai/bge-m3", "1024")),
    ("ROG Flow", ("rog flow", "rog_flow", "rtx 4070", "6 go vram")),
    ("EPYC", ("epyc", "48 go vram", "deepseek-1017-maya")),
    ("MiMo-V2.6-Pro", ("mimo-v2.6-pro", "mimo")),
    ("Kimi K3.1 Pro", ("kimi k3.1", "kimi-k3.1")),
    ("DeepSeek 1017", ("deepseek 1017", "deepseek-v4.1-flash-1017")),
    ("Hy4", ("hy4", "tencent/hy4")),
    ("SAS_APD", ("sas_apd", "sas assistance peintures diffusion", "810908392")),
    ("SAS_RPD", ("sas_rpd", "sas resines et peintures diffusion")),
    ("HOLDING_APD", ("holding_apd", "holding apd")),
    ("SCI_APD", ("sci_apd", "sci apd")),
    ("OneDrive", ("onedrive", "apd_compta_partage")),
    ("LCR", ("lcr", "remise", "lettrage", "bordereau")),
)


class QdrantRagStore:
    """Adaptateur VectorStoreClient concret branché sur Qdrant (dsh-qdrant :6333)."""

    def __init__(
        self,
        url: Optional[str] = None,
        *,
        expected_dims: int = EMBED_VECTOR_DIMS,
        client: Any = None,
    ) -> None:
        self.url = url or os.getenv("QDRANT_URL", "http://localhost:6333")
        self.expected_dims = int(expected_dims)
        if client is not None:
            self.client = client
        else:
            from qdrant_client import QdrantClient

            self.client = QdrantClient(url=self.url, timeout=15)

    def ensure_collection(self, collection: str) -> dict[str, Any]:
        return ensure_qdrant_collection_dims(
            self.client, collection, expected_dims=self.expected_dims
        )

    def upsert(self, collection: str, points: Sequence[VectorPoint]) -> int:
        if not points:
            return 0
        from qdrant_client.models import PointStruct

        self.ensure_collection(collection)
        structs = [
            PointStruct(id=pt.id, vector=list(pt.vector), payload=dict(pt.payload))
            for pt in points
        ]
        self.client.upsert(collection_name=collection, points=structs, wait=True)
        return len(structs)

    def delete(self, collection: str, ids: Sequence[str]) -> int:
        if not ids:
            return 0
        from qdrant_client.models import PointIdsList

        existing = {c.name for c in self.client.get_collections().collections}
        if collection not in existing:
            return 0
        self.client.delete(
            collection_name=collection,
            points_selector=PointIdsList(points=list(ids)),
            wait=True,
        )
        return len(ids)


def align_empty_qdrant_collections(
    qc: Any,
    *,
    collections: Sequence[str] = MANAGED_QDRANT_COLLECTIONS,
    expected_dims: int = EMBED_VECTOR_DIMS,
) -> list[dict[str, Any]]:
    """Align Qdrant collections to ``expected_dims`` (only when empty; never drops data)."""
    results: list[dict[str, Any]] = []
    for cname in collections:
        try:
            res = ensure_qdrant_collection_dims(qc, cname, expected_dims=expected_dims)
            results.append(res)
        except RuntimeError as exc:
            results.append(
                {
                    "collection": cname,
                    "action": "skipped_non_empty",
                    "warning": str(exc),
                }
            )
    return results


def extract_note_graph_metadata(rel_posix: str, text: str) -> dict[str, Any]:
    """Extract title, folder, tags, wikilinks, canonical entities and clean excerpt from a Markdown note."""
    parsed = parse_note(text)
    frontmatter: dict[str, Any] = {}
    body = text
    if parsed is not None:
        frontmatter, body = parsed

    title = str(frontmatter.get("title") or "").strip()
    if not title:
        m_h1 = re.search(r"^#\s+(.+)$", body, flags=re.MULTILINE)
        title = m_h1.group(1).strip() if m_h1 else Path(rel_posix).stem

    parts = rel_posix.replace("\\", "/").split("/")
    folder = parts[0] if len(parts) > 1 else "root"

    # Wikilinks [[target]] or [[target|label]]
    wikilinks: list[str] = []
    for raw_wl in list(frontmatter.get("wikilinks") or []) + re.findall(r"\[\[([^\]|]+)", body):
        clean_wl = str(raw_wl).strip()
        if clean_wl and clean_wl not in wikilinks:
            wikilinks.append(clean_wl)

    # Tags (frontmatter + inline #tag, excluding hex colors and headings)
    tags: list[str] = []
    raw_fm_tags = frontmatter.get("tags") or []
    if isinstance(raw_fm_tags, str):
        raw_fm_tags = [raw_fm_tags]
    for t in raw_fm_tags:
        clean_t = str(t).strip().lstrip("#").lower()
        if clean_t and clean_t not in tags:
            tags.append(clean_t)
    for m_tag in re.finditer(r"(?<![A-Za-z0-9_/])#([A-Za-z][A-Za-z0-9_-]{2,32})\b", body):
        clean_t = m_tag.group(1).lower()
        if clean_t not in tags:
            tags.append(clean_t)

    # Canonical domain entities
    blob = f"{rel_posix}\n{title}\n{body}".lower()
    entities: list[str] = []
    for canonical, needles in CANONICAL_GRAPH_ENTITIES:
        if any(needle in blob for needle in needles):
            entities.append(canonical)

    plain = re.sub(r"```.*?```", " ", body, flags=re.S)
    plain = re.sub(r"[#*_`>\[\]|]", " ", plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    excerpt = plain[:320]

    return {
        "path": rel_posix,
        "title": title,
        "folder": folder,
        "wikilinks": wikilinks[:40],
        "tags": tags[:20],
        "entities": entities,
        "excerpt": excerpt,
    }


def sync_vault_to_neo4j(
    vault_root: Path = OBSIDIAN_VAULT_PATH,
    *,
    include_vault_root: bool = True,
    excluded_paths: tuple[str, ...] = DEFAULT_RAG_EXCLUDED_PATHS,
    driver: Any = None,
    database: Optional[str] = None,
) -> dict[str, Any]:
    """Mirror eligible Obsidian Markdown notes and their entity/folder/link graph into Neo4j."""
    targets = iter_vault_rag_files(
        Path(vault_root),
        include_vault_root=include_vault_root,
        excluded_paths=excluded_paths,
    )

    owned_driver = False
    if driver is None:
        from neo4j import GraphDatabase

        uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
        user = os.getenv("NEO4J_USER", "neo4j")
        pwd = os.getenv("NEO4J_PASSWORD", "dshcore2026")
        driver = GraphDatabase.driver(uri, auth=(user, pwd))
        owned_driver = True

    db = database or os.getenv("NEO4J_DATABASE", "neo4j")
    notes_synced = 0
    entities_linked = 0
    wikilinks_linked = 0
    active_paths: list[str] = []

    try:
        driver.verify_connectivity()
        with driver.session(database=db) as session:
            for rel_posix, path in targets:
                text = path.read_text(encoding="utf-8-sig", errors="replace")
                meta = extract_note_graph_metadata(rel_posix, text)
                sha256 = hash_file(path)
                active_paths.append(rel_posix)

                session.run(
                    """
                    MERGE (n:VaultNote {path: $path})
                    SET n.title = $title,
                        n.folder = $folder,
                        n.sha256 = $sha256,
                        n.excerpt = $excerpt,
                        n.updated_at = datetime()
                    MERGE (f:VaultFolder {name: $folder})
                    MERGE (n)-[:IN_FOLDER]->(f)
                    WITH n
                    OPTIONAL MATCH (n)-[r:MENTIONS|HAS_TAG|LINKS_TO]->()
                    DELETE r
                    """,
                    path=meta["path"],
                    title=meta["title"],
                    folder=meta["folder"],
                    sha256=sha256,
                    excerpt=meta["excerpt"],
                )

                for entity_name in meta["entities"]:
                    session.run(
                        """
                        MATCH (n:VaultNote {path: $path})
                        MERGE (e:VaultEntity {name: $entity})
                        MERGE (n)-[:MENTIONS]->(e)
                        """,
                        path=meta["path"],
                        entity=entity_name,
                    )
                    entities_linked += 1

                for tag_name in meta["tags"]:
                    session.run(
                        """
                        MATCH (n:VaultNote {path: $path})
                        MERGE (t:VaultTag {name: $tag})
                        MERGE (n)-[:HAS_TAG]->(t)
                        """,
                        path=meta["path"],
                        tag=tag_name,
                    )

                for wl in meta["wikilinks"]:
                    session.run(
                        """
                        MATCH (n:VaultNote {path: $path})
                        MERGE (w:WikiTarget {target: $target})
                        MERGE (n)-[:LINKS_TO]->(w)
                        """,
                        path=meta["path"],
                        target=wl,
                    )
                    wikilinks_linked += 1

                notes_synced += 1

            # Prune removed VaultNotes cleanly
            session.run(
                """
                MATCH (n:VaultNote)
                WHERE NOT n.path IN $active_paths
                DETACH DELETE n
                """,
                active_paths=active_paths,
            )
    finally:
        if owned_driver:
            driver.close()

    return {
        "notes_synced": notes_synced,
        "entities_linked": entities_linked,
        "wikilinks_linked": wikilinks_linked,
        "active_paths": active_paths,
    }


def run_full_memory_sync(
    vault_root: Path = OBSIDIAN_VAULT_PATH,
    *,
    collection: str = DEFAULT_OBSIDIAN_COLLECTION,
    expected_dims: int = EMBED_VECTOR_DIMS,
    embedder: Optional[Callable[[str], list[float]]] = None,
    include_vault_root: bool = True,
) -> dict[str, Any]:
    """Run complete Obsidian -> Qdrant (role-embed 1024d) + Neo4j synchronization."""
    store = QdrantRagStore(expected_dims=expected_dims)
    alignment = align_empty_qdrant_collections(
        store.client, expected_dims=expected_dims
    )
    embed_fn = embedder or embed_text_litellm
    batch_fn = None if embedder is not None else embed_texts_litellm
    rag_report = rag_sync(
        vault_root,
        client=store,
        collection=collection,
        embedder=embed_fn,
        batch_embedder=batch_fn,
        include_vault_root=include_vault_root,
    )
    neo4j_report = sync_vault_to_neo4j(
        vault_root,
        include_vault_root=include_vault_root,
    )
    col_info = store.client.get_collection(collection)
    return {
        "vault_root": str(vault_root),
        "collection": collection,
        "embed_dims": expected_dims,
        "qdrant_points_total": int(getattr(col_info, "points_count", 0) or 0),
        "qdrant_alignment": alignment,
        "rag_sync": {
            "files_scanned": rag_report.files_scanned,
            "files_synced": rag_report.files_synced,
            "files_skipped": rag_report.files_skipped,
            "files_removed": rag_report.files_removed,
            "chunks_upserted": rag_report.chunks_upserted,
            "chunks_deleted": rag_report.chunks_deleted,
            "traces": list(rag_report.traces),
        },
        "neo4j_sync": neo4j_report,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--vault",
        type=Path,
        default=OBSIDIAN_VAULT_PATH,
        help="Racine du coffre Obsidian (défaut: A:\\obsidian\\dsh-vault).",
    )
    parser.add_argument(
        "--collection",
        type=str,
        default=DEFAULT_OBSIDIAN_COLLECTION,
        help="Collection Qdrant cible (défaut: obsidian_rag).",
    )
    parser.add_argument(
        "--query",
        type=str,
        default=None,
        help="Si fourni, exécute une requête 4D (Qdrant + Neo4j + Obsidian) au lieu de la sync.",
    )
    parser.add_argument("--top-k", type=int, default=5, help="Nombre de résultats retournés par --query.")
    parser.add_argument(
        "--align-only",
        action="store_true",
        help="Aligne uniquement les collections Qdrant vides sur LITELLM_EMBED_DIMS.",
    )
    args = parser.parse_args(argv)

    if args.query:
        from mcp_memory_4d import recall_4d_context

        print(recall_4d_context(args.query, top_k=args.top_k))
        return 0

    if args.align_only:
        store = QdrantRagStore(expected_dims=EMBED_VECTOR_DIMS)
        res = align_empty_qdrant_collections(store.client, expected_dims=EMBED_VECTOR_DIMS)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    summary = run_full_memory_sync(args.vault, collection=args.collection)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
