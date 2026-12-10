"""Unit tests for Pipeline 1 — Mémoriel (Obsidian dsh-vault -> Qdrant 1024d + Neo4j + LiteLLM role-embed)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from config.litellm.build_litellm_config import (
    _sanitize_runtime_config,
    build_config,
    write_generated_config,
)
import mcp_memory_4d
import memory_manager
from scripts.run_memory_sync import extract_note_graph_metadata
from services.obsidian_vault_service import (
    DEFAULT_RAG_EXCLUDED_PATHS,
    is_rag_excluded,
    iter_vault_rag_files,
    rag_sync,
)


class _InMemoryVectorClient:
    def __init__(self) -> None:
        self.upserted: dict[str, dict[str, object]] = {}
        self.deleted: list[tuple[str, list[str]]] = []

    def upsert(self, collection: str, points) -> int:
        bucket = self.upserted.setdefault(collection, {})
        for pt in points:
            bucket[pt.id] = pt
        return len(points)

    def delete(self, collection: str, ids) -> int:
        bucket = self.upserted.setdefault(collection, {})
        for cid in ids:
            bucket.pop(cid, None)
        self.deleted.append((collection, list(ids)))
        return len(ids)


class _FakeQdrantClient:
    def __init__(self, collections: dict[str, tuple[int, int]]) -> None:
        # name -> (dims, points_count)
        self._cols = dict(collections)
        self.deleted: list[str] = []
        self.created: list[tuple[str, int]] = []

    def get_collections(self):
        return SimpleNamespace(
            collections=[SimpleNamespace(name=n) for n in self._cols]
        )

    def get_collection(self, name: str):
        dims, pts = self._cols[name]
        return SimpleNamespace(
            points_count=pts,
            config=SimpleNamespace(
                params=SimpleNamespace(vectors=SimpleNamespace(size=dims))
            ),
        )

    def delete_collection(self, collection_name: str):
        self.deleted.append(collection_name)
        self._cols.pop(collection_name, None)

    def create_collection(self, collection_name: str, vectors_config):
        dims = int(vectors_config.size)
        self.created.append((collection_name, dims))
        self._cols[collection_name] = (dims, 0)


def test_rag_exclusions_block_confidential_commercial_dirs_and_binaries(tmp_path: Path):
    vault = tmp_path / "dsh-vault"
    files = {
        "03-rag/litellm_v1_7.md": "# LiteLLM v1.7\nArchitecture MoA.",
        "06-journal/ETAT_APD_COMPTA.md": "# Etat APD-Compta\nSAS_APD et SAS_RPD.",
        "00_BRAIN_MASTER/00_TOPOLOGIE.md.gdoc": '{"doc_id": "abc"}',
        "07-compta/SAS_APD/table.xlsx": "binary-placeholder",
        "08-ressources/commercial/03_catalogues_ft_fds/Catalogue.pdf": "%PDF-1.4",
        "08-ressources/commercial/06_tableaux_commissions/secret.md": "# Commissions confidentiel",
        "08-ressources/commercial/07_tableaux_encours_clients_black/black.md": "# Encours black",
        "08-ressources/commercial/08_rib_clients_fournisseurs/rib.md": "# RIB",
        "08-ressources/clients/RIB/iban_client.md": "# IBAN client confidentiel",
        "07-compta/Mes_RIB_Banques/compte.md": "# RIB banque",
        "_system/schema.md": "# Internal system",
    }
    for rel, content in files.items():
        p = vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    assert is_rag_excluded("08-ressources/commercial/06_tableaux_commissions/secret.md")
    assert is_rag_excluded("08-ressources/commercial/07_tableaux_encours_clients_black/black.md")
    assert is_rag_excluded("08-ressources/clients/RIB/iban_client.md")
    assert is_rag_excluded("07-compta/Mes_RIB_Banques/compte.md")
    assert not is_rag_excluded("06-journal/ETAT_APD_COMPTA.md")

    eligible = [rel for rel, _ in iter_vault_rag_files(vault, include_vault_root=True)]
    assert eligible == ["03-rag/litellm_v1_7.md", "06-journal/ETAT_APD_COMPTA.md"]

    client = _InMemoryVectorClient()
    rep1 = rag_sync(vault, client=client, include_vault_root=True, embedder=lambda t: [0.1] * 8)
    assert rep1.files_scanned == 2
    assert rep1.files_synced == 2
    assert rep1.chunks_upserted >= 2

    # Idempotent second pass skips unchanged notes
    rep2 = rag_sync(vault, client=client, include_vault_root=True, embedder=lambda t: [0.1] * 8)
    assert rep2.files_synced == 0
    assert rep2.files_skipped == 2


def test_ensure_qdrant_collection_dims_aligns_empty_and_protects_non_empty():
    fake = _FakeQdrantClient({"mem0": (768, 0), "important": (768, 42)})

    # Creates missing obsidian_rag at 1024d
    r1 = memory_manager.ensure_qdrant_collection_dims(fake, "obsidian_rag", 1024)
    assert r1["action"] == "created"
    assert r1["dims"] == 1024

    # Aligns empty 768d collection safely
    r2 = memory_manager.ensure_qdrant_collection_dims(fake, "mem0", 1024)
    assert r2["action"] == "aligned_768_to_1024"
    assert "mem0" in fake.deleted

    # Refuses to drop non-empty mismatched collection
    with pytest.raises(RuntimeError, match="42 points"):
        memory_manager.ensure_qdrant_collection_dims(fake, "important", 1024)
    assert "important" not in fake.deleted


def test_extract_note_graph_metadata_extracts_entities_tags_and_wikilinks():
    note = (
        "---\n"
        "title: Architecture DSH-Core & LiteLLM v1.7\n"
        "tags: [dsh-core, litellm]\n"
        "---\n\n"
        "# Architecture DSH-Core\n"
        "Passerelle LiteLLM avec role-embed BGE-M3 vers Qdrant et Neo4j. Voir [[06-journal/ETAT_APD_COMPTA]].\n"
        "Séparation stricte avec apd-compta (SAS_APD, SAS_RPD) #infra\n"
    )
    meta = extract_note_graph_metadata("03-rag/dsh_arch.md", note)
    assert meta["title"] == "Architecture DSH-Core & LiteLLM v1.7"
    assert meta["folder"] == "03-rag"
    assert "06-journal/ETAT_APD_COMPTA" in meta["wikilinks"]
    assert "infra" in meta["tags"]
    for ent in ("dsh-core", "apd-compta", "LiteLLM", "BGE-M3", "Qdrant", "Neo4j", "SAS_APD", "SAS_RPD"):
        assert ent in meta["entities"]


def test_memory_modules_and_litellm_role_embed_alignment(tmp_path: Path):
    assert memory_manager.EMBED_VECTOR_DIMS == 1024
    assert memory_manager.config_mem0["embedder"]["config"]["model"] == "role-embed"
    assert memory_manager.config_mem0["vector_store"]["config"]["embedding_model_dims"] == 1024
    assert "dsh-vault" in str(mcp_memory_4d.OBSIDIAN_VAULT_PATH).lower()
    assert "08-ressources/commercial/06_tableaux_commissions" in DEFAULT_RAG_EXCLUDED_PATHS
    assert "08-ressources/commercial/07_tableaux_encours_clients_black" in DEFAULT_RAG_EXCLUDED_PATHS

    for profile in ("rog_flow", "epyc"):
        merged = build_config(profile)
        by_name = {m["model_name"]: m for m in merged["model_list"]}
        assert "role-embed" in by_name
        assert "role-embed-cloud" in by_name
        assert by_name["role-embed"]["model_info"]["dimensions"] == 1024
        assert by_name["role-embed-cloud"]["model_info"]["dimensions"] == 1024
        fallbacks = merged["litellm_settings"]["fallbacks"]
        assert any("role-embed" in fb and "role-embed-cloud" in fb["role-embed"] for fb in fallbacks)

        # Runtime YAML sanitization preserves dsh_tier and strips invalid LiteLLM tier values
        out_path = write_generated_config(profile, output_path=tmp_path / f"{profile}.yaml")
        runtime_yaml = yaml.safe_load(out_path.read_text(encoding="utf-8"))
        for entry in runtime_yaml["model_list"]:
            info = entry.get("model_info") or {}
            assert "tier" not in info or info["tier"] in ("free", "paid")
