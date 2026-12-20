"""Ollama AI service for local Persian responses."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger("herby.ollama")

# Models that accept Ollama's ``think`` flag.  Thinking is disabled by default
# (``OLLAMA_THINK=false``) because Persian chat replies are much faster without
# the long reasoning trace.
_THINKING_MODEL_HINTS = ("qwen3", "qwq", "deepseek-r1", "gpt-oss", "magistral")


def model_supports_thinking(model: str) -> bool:
    name = (model or "").strip().lower()
    return any(hint in name for hint in _THINKING_MODEL_HINTS)


class OllamaService:
    def __init__(self) -> None:
        self.enabled = bool(settings.OLLAMA_ENABLED and settings.OLLAMA_BASE_URL)
        self.base_url = settings.OLLAMA_BASE_URL.rstrip("/")
        self.model = settings.OLLAMA_MODEL
        self._client: Optional[httpx.AsyncClient] = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            # Local CPU models can be slow on the first token.
            self._client = httpx.AsyncClient(timeout=180.0)
        return self._client

    async def is_enabled(self) -> bool:
        return self.enabled

    async def list_models(self) -> List[str]:
        if not self.enabled:
            return []
        client = await self._get_client()
        try:
            resp = await client.get(f"{self.base_url}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            return [m.get("name", "") for m in data.get("models", [])]
        except Exception as exc:
            logger.warning("Ollama list models error: %s", exc)
            return []

    async def is_model_available(self) -> bool:
        models = await self.list_models()
        wanted = self.model.strip()
        for name in models:
            if name == wanted or name.split(":")[0] == wanted.split(":")[0]:
                return True
        return False

    async def health(self) -> Dict[str, Any]:
        models = await self.list_models()
        return {
            "enabled": self.enabled,
            "base_url": self.base_url,
            "model": self.model,
            "reachable": bool(models),
            "models": models,
            "available": any(
                name == self.model or name.split(":")[0] == self.model.split(":")[0]
                for name in models
            ),
        }

    def build_chat_payload(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: int = 450,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "num_ctx": settings.OLLAMA_NUM_CTX,
            },
        }
        if model_supports_thinking(self.model):
            payload["think"] = bool(settings.OLLAMA_THINK)
        return payload

    async def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: int = 450,
    ) -> str:
        if not self.enabled:
            return (
                "هوش مصنوعی Ollama فعال نیست. در فایل .env مقدار "
                "OLLAMA_ENABLED=true را قرار بده و سرور را دوباره اجرا کن."
            )

        client = await self._get_client()
        try:
            resp = await client.post(
                f"{self.base_url}/api/chat",
                json=self.build_chat_payload(messages, temperature, max_tokens),
            )
            if resp.status_code == 404:
                return (
                    f"مدل «{self.model}» در Ollama نصب نیست. با دستور "
                    f"`ollama pull {self.model}` نصبش کن یا در .env مدل موجود "
                    "را قرار بده."
                )
            resp.raise_for_status()
            data = resp.json()
            return (
                data.get("message", {}).get("content")
                or "پاسخی از مدل دریافت نشد."
            ).strip()
        except httpx.ConnectError:
            logger.warning("Ollama is not reachable at %s", self.base_url)
            return (
                "به Ollama وصل نشدم. مطمئن شو Ollama اجراست "
                f"({self.base_url}) و مدل «{self.model}» نصب است."
            )
        except Exception as exc:
            logger.error("Ollama error: %s", exc)
            return f"متأسفانه در ارتباط با مدل Ollama مشکلی پیش آمد: {exc}"

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None
