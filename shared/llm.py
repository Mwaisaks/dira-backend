"""Swappable LLM completion interface (PLAN.md §1: "Gemini API or Gemma via
Ollama, behind a swappable interface"). Default/current provider: DeepSeek's
OpenAI-compatible chat completions API. Add another provider function and
repoint `complete` to swap without touching call sites in pipeline/stages/.
"""
import os
import time

import requests


def complete_deepseek(system: str, user: str, *, temperature: float = 0.0) -> str:
    api_key = os.environ["DEEPSEEK_API_KEY"]
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            resp = requests.post(
                "https://api.deepseek.com/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": "deepseek-chat",
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "temperature": temperature,
                    "response_format": {"type": "json_object"},
                },
                timeout=180,
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]
        except requests.RequestException as e:
            last_error = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"DeepSeek completion failed after retries: {last_error}")


def complete(system: str, user: str, **kwargs) -> str:
    return complete_deepseek(system, user, **kwargs)
