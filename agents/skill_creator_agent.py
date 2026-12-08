import os
from typing import Dict, List, Optional

import requests
from langfuse import observe

from model_router import (
    LiteLLMRole,
    resolve_litellm_api_key,
    resolve_litellm_base_url,
)
from repositories.skills_repository import SkillsRepository


class SkillCreatorAgent:
    """
    Usine à compétences (Model-Agnostic via LiteLLM).
    Prend une erreur, son contexte et la solution de l'expert, génère l'embedding
    sur la connaissance produite (tâche + contenu du skill), et sauvegarde le tout.
    """

    def __init__(
        self,
        skills_repo: SkillsRepository,
        api_base: Optional[str] = None,
    ):
        self.skills_repo = skills_repo

        self.creator_role = LiteLLMRole.ARCHITECT.value
        self.model_name = os.getenv("LITELLM_ARCHITECT_ROLE", LiteLLMRole.ARCHITECT.value)
        self.embed_model = os.getenv("LITELLM_EMBED_ROLE", "role-embed")

        self.litellm_base_url = (api_base or resolve_litellm_base_url()).rstrip("/")
        self.chat_url = f"{self.litellm_base_url}/chat/completions"
        self.embed_url = f"{self.litellm_base_url}/embeddings"

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        api_key = resolve_litellm_api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def _generate_embedding(self, text: str) -> List[float]:
        """Génère l'embedding du texte pour Qdrant via LiteLLM (role-embed)."""
        try:
            resp = requests.post(
                self.embed_url,
                headers=self._headers(),
                json={"model": self.embed_model, "input": text},
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json().get("data") or []
            return data[0].get("embedding", []) if data else []
        except Exception as e:
            print(f"[SkillCreator] Erreur de vectorisation : {e}")
            return []

    @observe(name="SkillCreator_Generate")
    def create_and_store_skill(
        self,
        task: str,
        error_context: Optional[str] = None,
        expert_resolution: Optional[str] = None,
    ) -> Optional[str]:

        print(f"[SkillCreator] Synthèse d'une nouvelle compétence via le rôle [{self.creator_role}]...")

        prompt = f"""Tu es un analyste métier expert.
Un agent a échoué sur cette tâche : {task}
Erreur rencontrée : {error_context}
Solution apportée par l'expert : {expert_resolution}

Rédige une directive métier claire, concise et réutilisable (un "Skill") qui permettra à l'agent de ne plus commettre cette erreur à l'avenir.
Ne renvoie QUE la directive."""

        try:
            resp = requests.post(
                self.chat_url,
                headers=self._headers(),
                json={
                    "model": self.model_name,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.1,
                },
                timeout=300,
            )

            if resp.status_code == 200:
                skill_content = resp.json()["choices"][0]["message"]["content"].strip()
                if skill_content:
                    text_to_embed = f"{task}\n{skill_content}"
                    embedding = self._generate_embedding(text_to_embed)
                    if not embedding:
                        print("[SkillCreator] Erreur : impossible de générer l'embedding.")
                        return None

                    metadata = {
                        "error_context": error_context,
                        "expert_resolution": expert_resolution,
                        "created_by_role": self.creator_role,
                    }

                    skill_id = self.skills_repo.save_skill(
                        task_name=task,
                        skill_content=skill_content,
                        embedding=embedding,
                        metadata=metadata,
                    )
                    return skill_id
        except Exception as e:
            print(f"[SkillCreator] Erreur critique lors de la génération : {e}")

        return None
