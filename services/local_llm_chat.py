from typing import Any
from haystack.components.generators.chat import OpenAIChatGenerator
from haystack.dataclasses import ChatMessage
from haystack.utils import Secret
from config import AGENTS_DIR, DEFAULT_MODEL_KEY, load_appconfig


def query_local_model(prompt: str) -> str:
    appconfig = load_appconfig()["active_llm_api"]
    api_base_url = appconfig["api_base_url"]
    model = DEFAULT_MODEL_KEY
    api_key = "mlx"
    
    generator = OpenAIChatGenerator(
        api_base_url=api_base_url,
        api_key=api_key,
        model=model,
    )

    result = generator.run(messages=[ChatMessage.from_user(prompt)])
    return result["replies"][0].text or ""