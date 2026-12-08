import os
import subprocess
from typing import Optional

import requests

from model_router import (
    LiteLLMRole,
    resolve_litellm_api_key,
    resolve_litellm_base_url,
)


class CoderAgent:
    def __init__(
        self,
        junior_model: str = LiteLLMRole.CODER.value,
        senior_model: str = LiteLLMRole.ARCHITECT.value,
        api_base: Optional[str] = None,
    ):
        self.api_base = (api_base or resolve_litellm_base_url()).rstrip("/")
        self.api_url = f"{self.api_base}/chat/completions"
        self.junior_model = junior_model
        self.senior_model = senior_model
        self.workspace_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "workspace")
        os.makedirs(self.workspace_dir, exist_ok=True)

    def _call_llm(self, prompt: str, model: str) -> str:
        headers = {"Content-Type": "application/json"}
        api_key = resolve_litellm_api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
        }
        response = requests.post(self.api_url, headers=headers, json=payload, timeout=180)
        response.raise_for_status()
        data = response.json()
        raw_code = data["choices"][0]["message"]["content"]
        return raw_code.replace("```python", "").replace("```", "").strip()

    def write_code(self, task_description, filename):
        prompt = (
            f"Tu es un développeur Python expert. Écris un script complet et fonctionnel "
            f"pour la tâche suivante : {task_description}. "
            f"Ne renvoie QUE le code pur, sans balises markdown."
        )
        try:
            clean_code = self._call_llm(prompt, self.junior_model)
            filepath = os.path.join(self.workspace_dir, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(clean_code)
            return {"status": "success", "file": filepath}
        except Exception as e:
            return {"status": "error", "details": str(e)}

    def execute_code(self, filename):
        filepath = os.path.join(self.workspace_dir, filename)
        if not os.path.exists(filepath):
            return {"status": "error", "details": f"Fichier {filename} introuvable."}
        try:
            result = subprocess.run(["python", filepath], capture_output=True, text=True, timeout=30)
            if result.returncode == 0:
                return {"status": "success", "output": result.stdout.strip()}
            return {"status": "failed", "error": result.stderr.strip()}
        except subprocess.TimeoutExpired:
            return {"status": "failed", "error": "Le script a mis trop de temps à s'exécuter (Timeout de 30s)."}
        except Exception as e:
            return {"status": "error", "details": str(e)}

    def auto_code_and_fix(self, task_description, filename, max_retries=2):
        write_res = self.write_code(task_description, filename)
        if write_res["status"] != "success":
            return write_res

        filepath = write_res["file"]

        for attempt in range(max_retries + 1):
            exec_res = self.execute_code(filename)

            if exec_res["status"] == "success":
                return {
                    "status": "success",
                    "attempts": attempt + 1,
                    "final_model_used": self.junior_model if attempt == 0 else self.senior_model,
                    "output": exec_res["output"],
                }

            if attempt < max_retries:
                error_msg = exec_res.get("error", exec_res.get("details"))
                with open(filepath, "r", encoding="utf-8") as f:
                    current_code = f.read()

                fix_prompt = (
                    f"Tâche originale: {task_description}\n\n"
                    f"Code actuel:\n{current_code}\n\n"
                    f"Erreur lors de l'exécution:\n{error_msg}\n\n"
                    f"Corrige ce code. Ne renvoie QUE le code pur, sans markdown."
                )

                try:
                    fixed_code = self._call_llm(fix_prompt, self.senior_model)
                    with open(filepath, "w", encoding="utf-8") as f:
                        f.write(fixed_code)
                except Exception as e:
                    return {"status": "error", "details": f"Erreur de l'API LiteLLM: {str(e)}"}

        return {"status": "failed", "details": "Échec après plusieurs tentatives.", "last_error": exec_res}
