# memory_manager.py - Gestionnaire unifie V2 (mem0, LlamaIndex, LiteLLM role-embed & Competences)
import json
import os
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

from model_router import LiteLLMRole, resolve_litellm_api_key, resolve_litellm_base_url

load_dotenv()

# ==========================================
# 1. CONFIGURATION LAZY (SANS APPEL RESEAU A L'IMPORT)
# ==========================================
OBSIDIAN_VAULT_PATH = Path(os.getenv("OBSIDIAN_VAULT_PATH", r"A:\obsidian\dsh-vault"))
_OLLAMA_BASE = os.getenv("OLLAMA_API_BASE", "http://localhost:11434")
_QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
_QDRANT_HOST = os.getenv("QDRANT_HOST", "localhost")
_QDRANT_PORT = int(os.getenv("QDRANT_PORT", "6333"))
_RAG_MODEL_ALIAS = os.getenv("LITELLM_RAG_ROLE", LiteLLMRole.RAG.value)
_EMBED_MODEL_ALIAS = os.getenv("LITELLM_EMBED_ROLE", "role-embed")
EMBED_VECTOR_DIMS = int(os.getenv("LITELLM_EMBED_DIMS", "1024"))
DEFAULT_OBSIDIAN_COLLECTION = os.getenv("OBSIDIAN_RAG_COLLECTION", "obsidian_rag")

config_mem0 = {
    "llm": {
        "provider": "openai",
        "config": {
            "model": _RAG_MODEL_ALIAS,
            "openai_base_url": resolve_litellm_base_url(),
            "api_key": resolve_litellm_api_key() or "sk-dsh-litellm-local",
        },
    },
    "embedder": {
        "provider": "openai",
        "config": {
            "model": _EMBED_MODEL_ALIAS,
            "openai_base_url": resolve_litellm_base_url(),
            "api_key": resolve_litellm_api_key() or "sk-dsh-litellm-local",
            "embedding_dims": EMBED_VECTOR_DIMS,
        },
    },
    "vector_store": {
        "provider": "qdrant",
        "config": {
            "host": _QDRANT_HOST,
            "port": _QDRANT_PORT,
            "embedding_model_dims": EMBED_VECTOR_DIMS,
        },
    },
}

client_qdrant: Any = None
vector_store: Any = None
storage_context: Any = None
memoire_m0: Any = None
_llamaindex_initialized = False
_mem0_initialized = False


def embed_texts_litellm(
    texts: list[str],
    *,
    model: str = _EMBED_MODEL_ALIAS,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
    batch_size: int = 32,
    timeout: float = 60.0,
) -> list[list[float]]:
    """Compute batched embedding vectors via LiteLLM ``role-embed`` (BGE-M3 1024d)."""
    if not texts:
        return []
    import httpx

    base = (api_base or resolve_litellm_base_url()).rstrip("/")
    key = api_key or resolve_litellm_api_key() or "sk-dsh-litellm-local"
    vectors: list[list[float]] = []
    with httpx.Client(timeout=timeout) as client:
        for start in range(0, len(texts), max(1, int(batch_size))):
            batch = list(texts[start : start + batch_size])
            resp = client.post(
                f"{base}/embeddings",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": model, "input": batch},
            )
            resp.raise_for_status()
            items = sorted(resp.json()["data"], key=lambda d: int(d.get("index", 0)))
            vectors.extend([float(x) for x in it["embedding"]] for it in items)
    return vectors


def embed_text_litellm(
    text: str,
    *,
    model: str = _EMBED_MODEL_ALIAS,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
    timeout: float = 30.0,
) -> list[float]:
    """Compute a single embedding vector via LiteLLM ``role-embed`` (BGE-M3 1024d)."""
    return embed_texts_litellm(
        [text],
        model=model,
        api_base=api_base,
        api_key=api_key,
        batch_size=1,
        timeout=timeout,
    )[0]


def ensure_qdrant_collection_dims(
    qc: Any,
    collection_name: str,
    expected_dims: int = EMBED_VECTOR_DIMS,
) -> dict[str, Any]:
    """Ensure a Qdrant collection exists with ``expected_dims`` (zero data loss guard).

    - Creates the collection if missing.
    - Recreates it ONLY if its dimension differs AND ``points_count == 0``.
    - Raises ``RuntimeError`` instead of ever dropping a non-empty collection.
    """
    from qdrant_client.models import Distance, VectorParams

    existing_names = {c.name for c in qc.get_collections().collections}
    if collection_name not in existing_names:
        qc.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(size=expected_dims, distance=Distance.COSINE),
        )
        return {"collection": collection_name, "action": "created", "dims": expected_dims, "points": 0}

    info = qc.get_collection(collection_name)
    points = int(getattr(info, "points_count", 0) or 0)
    vectors_cfg = info.config.params.vectors
    current_dims: Optional[int] = None
    if hasattr(vectors_cfg, "size"):
        current_dims = int(vectors_cfg.size)
    elif isinstance(vectors_cfg, dict):
        first = next(iter(vectors_cfg.values()), None)
        if first is not None and hasattr(first, "size"):
            current_dims = int(first.size)
        elif isinstance(first, dict) and "size" in first:
            current_dims = int(first["size"])

    if current_dims == expected_dims:
        return {"collection": collection_name, "action": "ok", "dims": current_dims, "points": points}

    if points > 0:
        raise RuntimeError(
            f"Collection Qdrant '{collection_name}' contient {points} points en dimension {current_dims} "
            f"(attendu {expected_dims}) : migration manuelle requise pour éviter toute perte de données."
        )

    qc.delete_collection(collection_name=collection_name)
    qc.create_collection(
        collection_name=collection_name,
        vectors_config=VectorParams(size=expected_dims, distance=Distance.COSINE),
    )
    return {
        "collection": collection_name,
        "action": f"aligned_{current_dims}_to_{expected_dims}",
        "dims": expected_dims,
        "points": 0,
    }


def _ensure_llamaindex() -> bool:
    global client_qdrant, vector_store, storage_context, _llamaindex_initialized
    if _llamaindex_initialized:
        return vector_store is not None
    _llamaindex_initialized = True
    try:
        import qdrant_client
        from llama_index.core import Settings, StorageContext
        from llama_index.vector_stores.qdrant import QdrantVectorStore

        try:
            from llama_index.embeddings.openai import OpenAIEmbedding
            from llama_index.llms.openai_like import OpenAILike

            litellm_base = resolve_litellm_base_url()
            litellm_key = resolve_litellm_api_key() or "sk-dsh-litellm-local"
            Settings.llm = OpenAILike(
                model=_RAG_MODEL_ALIAS,
                api_base=litellm_base,
                api_key=litellm_key,
                is_chat_model=True,
                timeout=120.0,
            )
            Settings.embed_model = OpenAIEmbedding(
                model_name=_EMBED_MODEL_ALIAS,
                api_base=litellm_base,
                api_key=litellm_key,
                dimensions=EMBED_VECTOR_DIMS,
            )
        except Exception:
            from llama_index.embeddings.ollama import OllamaEmbedding
            from llama_index.llms.ollama import Ollama

            Settings.llm = Ollama(
                model=_RAG_MODEL_ALIAS,
                base_url=_OLLAMA_BASE,
                request_timeout=120.0,
            )
            Settings.embed_model = OllamaEmbedding(
                model_name=_EMBED_MODEL_ALIAS,
                base_url=_OLLAMA_BASE,
                request_timeout=120.0,
            )

        client_qdrant = qdrant_client.QdrantClient(url=_QDRANT_URL)
        ensure_qdrant_collection_dims(client_qdrant, "document_bus", EMBED_VECTOR_DIMS)
        vector_store = QdrantVectorStore(client=client_qdrant, collection_name="document_bus")
        storage_context = StorageContext.from_defaults(vector_store=vector_store)
        return True
    except Exception as e:
        print(f" Avertissement initialisation LlamaIndex/Qdrant : {e}")
        return False


def _ensure_mem0() -> Any:
    global memoire_m0, _mem0_initialized
    if _mem0_initialized:
        return memoire_m0
    _mem0_initialized = True
    try:
        from mem0 import Memory

        memoire_m0 = Memory.from_config(config_dict=config_mem0)
    except Exception as e:
        print(f" Avertissement initialisation mem0 : {e}")
        memoire_m0 = None
    return memoire_m0


def indexer_document(texte: str, metadata: Optional[dict] = None) -> bool:
    """Indexe un fragment ou un document technique dans la collection document_bus."""
    if not _ensure_llamaindex():
        return False
    try:
        from llama_index.core import Document, VectorStoreIndex

        doc = Document(text=texte, metadata=metadata or {})
        VectorStoreIndex.from_documents([doc], storage_context=storage_context)
        print(" Document indexe avec succes dans document_bus.")
        return True
    except Exception as e:
        print(f" Erreur d'indexation LlamaIndex : {e}")
        return False


def interroger_documents(question: str) -> str:
    """Interroge le bus documentaire via RAG avec l'alias LiteLLM role-rag."""
    if not _ensure_llamaindex():
        return "Erreur lors de la recherche documentaire : Qdrant/LlamaIndex indisponible."
    try:
        from llama_index.core import Settings, VectorStoreIndex

        index = VectorStoreIndex.from_vector_store(vector_store, embed_model=Settings.embed_model)
        query_engine = index.as_query_engine(llm=Settings.llm)
        reponse = query_engine.query(question)
        return str(reponse)
    except Exception as e:
        return f"Erreur lors de la recherche documentaire : {e}"


# ==========================================
# 2. MEMOIRE EPISODIQUE (MEM0)
# ==========================================
def ajouter_souvenir(utilisateur: str, texte: str):
    """Grave une nouvelle information contextuelle dans la memoire episodique."""
    m0 = _ensure_mem0()
    if not m0:
        print("Moteur mem0 non disponible.")
        return
    print(f" Memorisation pour {utilisateur} : '{texte}'")
    m0.add(texte, user_id=utilisateur)


def recuperer_contexte(utilisateur: str, question: str) -> str:
    """Fouille les souvenirs episodiques lies a la demande."""
    m0 = _ensure_mem0()
    if not m0:
        return "Moteur de memoire vectorielle non disponible."

    resultats = m0.search(question, filters={"user_id": utilisateur})

    if isinstance(resultats, dict) and "results" in resultats:
        items = resultats["results"]
    elif isinstance(resultats, list):
        items = resultats
    else:
        items = [resultats]

    if not items:
        return "Aucun souvenir pertinent trouve dans la memoire."

    contexte = "Souvenirs recuperes :\n"
    for res in items:
        if isinstance(res, dict):
            texte_memoire = res.get("memory", res.get("text", str(res)))
        else:
            texte_memoire = str(res)
        contexte += f"- {texte_memoire}\n"
    return contexte


# ==========================================
# 3. BIBLIOTHEQUE DE COMPETENCES (SKILLS)
# ==========================================
SKILLS_DIR = Path(__file__).resolve().parent / "skills"
REGISTRY_FILE = SKILLS_DIR / "registry.json"


def init_skills():
    """Cree le dossier skills et le fichier de registre s'ils n'existent pas."""
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    if not REGISTRY_FILE.exists():
        with open(REGISTRY_FILE, "w", encoding="utf-8") as f:
            json.dump({}, f, indent=2, ensure_ascii=False)


def register_skill(name: str, description: str, triggers: list[str], code: str) -> dict:
    """Enregistre un script autonome et l'indexe dans le catalogue."""
    init_skills()
    clean_name = name.lower().replace(" ", "_").replace("-", "_")
    script_path = SKILLS_DIR / f"{clean_name}.py"

    with open(script_path, "w", encoding="utf-8") as f:
        f.write(code)

    with open(REGISTRY_FILE, "r", encoding="utf-8") as f:
        registry = json.load(f)

    registry[clean_name] = {
        "name": clean_name,
        "description": description,
        "triggers": triggers,
        "script_path": str(script_path),
    }

    with open(REGISTRY_FILE, "w", encoding="utf-8") as f:
        json.dump(registry, f, indent=2, ensure_ascii=False)

    if memoire_m0:
        ajouter_souvenir(
            "system",
            f"Competence Python '{clean_name}' disponible : {description}. Mots-cles: {', '.join(triggers)}",
        )

    return {"status": "success", "skill": clean_name, "path": str(script_path)}


def find_skill(query: str) -> Optional[dict]:
    """Recherche si une competence existante correspond aux declencheurs."""
    init_skills()
    with open(REGISTRY_FILE, "r", encoding="utf-8") as f:
        registry = json.load(f)

    query_clean = query.lower()
    for _name, skill in registry.items():
        for trigger in skill.get("triggers", []):
            if trigger.lower() in query_clean:
                return skill
    return None


def list_all_skills() -> dict:
    """Renvoie la liste des competences enregistrees."""
    init_skills()
    with open(REGISTRY_FILE, "r", encoding="utf-8") as f:
        return json.load(f)
