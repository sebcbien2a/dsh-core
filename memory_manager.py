# memory_manager.py - Gestionnaire unifie V2 (mem0, LlamaIndex & Competences)
import json
import os
from pathlib import Path
from typing import Any, Optional

from model_router import LiteLLMRole, resolve_litellm_base_url

# ==========================================
# 1. CONFIGURATION LAZY (SANS APPEL RESEAU A L'IMPORT)
# ==========================================
_OLLAMA_BASE = os.getenv("OLLAMA_API_BASE", "http://localhost:11434")
_QDRANT_URL = os.getenv("QDRANT_URL", "http://localhost:6333")
_RAG_MODEL_ALIAS = os.getenv("LITELLM_RAG_ROLE", LiteLLMRole.RAG.value)
_EMBED_MODEL_ALIAS = os.getenv("LITELLM_EMBED_ROLE", "role-embed")

config_mem0 = {
    "llm": {
        "provider": "openai",
        "config": {
            "model": _RAG_MODEL_ALIAS,
            "openai_base_url": resolve_litellm_base_url(),
        },
    },
    "embedder": {
        "provider": "openai",
        "config": {
            "model": _EMBED_MODEL_ALIAS,
            "openai_base_url": resolve_litellm_base_url(),
        },
    },
    "vector_store": {
        "provider": "qdrant",
        "config": {
            "host": "localhost",
            "port": 6333,
            "embedding_model_dims": 768,
        },
    },
}

client_qdrant: Any = None
vector_store: Any = None
storage_context: Any = None
memoire_m0: Any = None
_llamaindex_initialized = False
_mem0_initialized = False


def _ensure_llamaindex() -> bool:
    global client_qdrant, vector_store, storage_context, _llamaindex_initialized
    if _llamaindex_initialized:
        return vector_store is not None
    _llamaindex_initialized = True
    try:
        import qdrant_client
        from llama_index.core import Settings, StorageContext
        from llama_index.embeddings.ollama import OllamaEmbedding
        from llama_index.llms.ollama import Ollama
        from llama_index.vector_stores.qdrant import QdrantVectorStore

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
