import json
import urllib.request
from typing import Optional

from model_router import (
    LiteLLMRole,
    resolve_litellm_api_key,
    resolve_litellm_base_url,
)


class SummaryAgent:
    def __init__(
        self,
        model_name: str = LiteLLMRole.FAST.value,
        api_base: Optional[str] = None,
    ):
        self.model_name = model_name
        self.api_base = (api_base or resolve_litellm_base_url()).rstrip("/")
        self.api_url = f"{self.api_base}/chat/completions"

    def summarize(self, text_content: str) -> str:
        print(f"[SummaryAgent ({self.model_name})] Compression contextuelle en cours...")

        prompt = (
            "Tu es un agent ultra-léger de résumé et de compression contextuelle.\n"
            "Extrait les faits clés, les montants, les dates et les entités importantes "
            "sous forme de puces concises :\n\n"
            f"{text_content}"
        )

        payload = {
            "model": self.model_name,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
        }

        headers = {"Content-Type": "application/json"}
        api_key = resolve_litellm_api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        req = urllib.request.Request(
            self.api_url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
        )

        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                res = json.loads(response.read().decode("utf-8"))
                return res["choices"][0]["message"]["content"].strip()
        except Exception as e:
            return f"Erreur LiteLLM : {e}"
