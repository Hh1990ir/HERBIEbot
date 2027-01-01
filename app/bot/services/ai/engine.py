"""Single local AI engine for Herby (Ollama native API).

Herby has exactly one AI backend: the locally installed Ollama server running
the configured model (default ``gemma4:e4b-it-qat``).  The engine speaks
Ollama's native ``/api/chat`` and ``/api/tags`` endpoints, supports native tool
calling and sends an explicit ``think`` flag for thinking-capable models.

Thinking is **off by default** (``OLLAMA_THINK=false``) because Gemma 4 has
thinking enabled by default on the server and the extra reasoning trace makes
Persian chat replies much slower.  No cloud LLM provider chain exists.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger("herby.ai")

# Ollama models that accept the boolean ``think`` flag.  Gemma 4 supports
# thinking (levels false/true, server default true); other listed models are
# kept for compatibility when a user points OLLAMA_MODEL at them.
_THINKING_MODEL_HINTS = (
    "gemma4",
    "qwen3",
    "qwq",
    "deepseek-r1",
    "gpt-oss",
    "magistral",
)


def model_supports_thinking(model: str) -> bool:
    name = (model or "").strip().lower()
    return any(hint in name for hint in _THINKING_MODEL_HINTS)


class AIUnavailable(RuntimeError):
    """Raised when the local Ollama engine cannot produce a completion."""


@dataclass
class CompletionResult:
    text: Optional[str]
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    raw_message: Dict[str, Any] = field(default_factory=dict)
    provider: str = "ollama"
    model: str = ""
    reasoning: Optional[str] = None


def _content_text(content: Any) -> Optional[str]:
    if content is None:
        return None
    if isinstance(content, str):
        text = content.strip()
        return text or None
    if isinstance(content, list):
        chunks: List[str] = []
        for part in content:
            if isinstance(part, dict):
                piece = part.get("text") or part.get("content") or ""
            else:
                piece = str(part)
            if piece:
                chunks.append(str(piece))
        text = "\n".join(chunks).strip()
        return text or None
    text = str(content).strip()
    return text or None


def _parse_arguments(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.S).strip()
    try:
        value = json.loads(text)
    except Exception:
        match = re.search(r"\{.*\}", text, flags=re.S)
        if not match:
            return {}
        try:
            value = json.loads(match.group(0))
        except Exception:
            return {}
    return value if isinstance(value, dict) else {}


def _normalize_tool_calls(raw_calls: Any) -> List[Dict[str, Any]]:
    calls: List[Dict[str, Any]] = []
    for index, call in enumerate(raw_calls or []):
        if not isinstance(call, dict):
            continue
        fn = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = str(fn.get("name") or call.get("name") or "").strip()
        if not name:
            continue
        args = _parse_arguments(fn.get("arguments", call.get("arguments")))
        calls.append(
            {
                "id": str(call.get("id") or f"call_{index + 1}"),
                "name": name,
                "arguments": args,
            }
        )
    return calls


def _model_matches(wanted: str, installed: str) -> bool:
    wanted = (wanted or "").strip()
    installed = (installed or "").strip()
    if not wanted or not installed:
        return False
    if installed == wanted:
        return True
    # ``OLLAMA_MODEL=gemma4`` can resolve to a tagged install; an explicit tag
    # (``gemma4:e4b-it-qat``) must match the installed tag exactly.
    if ":" not in wanted and installed.split(":")[0] == wanted:
        return True
    return False


class OllamaEngine:
    """Local Ollama chat + tool-calling client used by every Herby surface."""

    provider = "ollama"

    def __init__(self) -> None:
        self.enabled = bool(
            settings.AI_ENABLED
            and settings.OLLAMA_ENABLED
            and str(settings.OLLAMA_BASE_URL or "").strip()
        )
        self.base_url = str(settings.OLLAMA_BASE_URL or "").strip().rstrip("/")
        self.model = str(settings.OLLAMA_MODEL or "gemma4:e4b-it-qat").strip()
        self._client: Optional[httpx.AsyncClient] = None
        self.last_provider: Optional[str] = None
        self.last_model: Optional[str] = None
        # Set when the most recent :meth:`chat` call could not reach the model
        # (timeout/unreachable/HTTP error/invalid payload).  User-facing surfaces
        # check this to mask the technical message instead of sending it.
        self.last_chat_failed: bool = False

    @property
    def has_providers(self) -> bool:
        return bool(self.enabled)

    def provider_names(self) -> List[str]:
        return [f"ollama:{self.model}"] if self.model else []

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            # Local CPU models can be slow on the first token.
            self._client = httpx.AsyncClient(timeout=180.0)
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # Model catalogue / health
    # ------------------------------------------------------------------

    def _disabled_message(self) -> str:
        return (
            "هوش مصنوعی محلی Ollama فعال نیست. در فایل .env مقدار "
            "OLLAMA_ENABLED=true و OLLAMA_MODEL را بررسی کن و سرور را "
            "دوباره اجرا کن."
        )

    async def list_models(self) -> List[str]:
        if not self.enabled:
            return []
        client = await self._get_client()
        try:
            resp = await client.get(f"{self.base_url}/api/tags", timeout=6.0)
            resp.raise_for_status()
            data = resp.json()
            return [
                str(item.get("name") or "")
                for item in (data.get("models") or [])
                if isinstance(item, dict) and item.get("name")
            ]
        except Exception as exc:
            logger.warning("Ollama list models error: %s", exc)
            return []

    async def is_model_available(self) -> bool:
        models = await self.list_models()
        return any(_model_matches(self.model, name) for name in models)

    async def health(self) -> Dict[str, Any]:
        models = await self.list_models()
        return {
            "enabled": self.enabled,
            "available": any(_model_matches(self.model, name) for name in models),
            "reachable": bool(models),
            "model": self.model,
            "base_url": self.base_url,
            "models": models,
            "provider": self.provider,
            "architecture": "local-ollama",
            "thinking": bool(settings.OLLAMA_THINK),
        }

    # ------------------------------------------------------------------
    # Request building
    # ------------------------------------------------------------------

    def build_chat_payload(
        self,
        messages: List[Dict[str, Any]],
        temperature: float = 0.3,
        max_tokens: int = 450,
        *,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": int(max_tokens),
                "num_ctx": settings.OLLAMA_NUM_CTX,
            },
        }
        if tools:
            payload["tools"] = tools
        if model_supports_thinking(self.model):
            # Always explicit: Gemma 4 enables thinking on the server by
            # default; OLLAMA_THINK=false keeps Persian chat fast.
            payload["think"] = bool(settings.OLLAMA_THINK)
        return payload

    async def _post_chat(
        self, payload: Dict[str, Any], *, timeout: float = 180.0
    ) -> Dict[str, Any]:
        client = await self._get_client()
        url = f"{self.base_url}/api/chat"
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "herby/1.0",
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_transport: Optional[Exception] = None
        for attempt in range(2):
            try:
                resp = await client.post(
                    url, content=body, headers=headers, timeout=timeout
                )
            except httpx.TimeoutException:
                raise AIUnavailable(
                    "پاسخ مدل محلی Ollama بیش از حد طول کشید. کمی بعد دوباره تلاش کن."
                )
            except httpx.TransportError as exc:
                last_transport = exc
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
                logger.warning("Ollama is not reachable at %s", self.base_url)
                raise AIUnavailable(
                    "به Ollama وصل نشدم. مطمئن شو Ollama اجراست "
                    f"({self.base_url}) و مدل «{self.model}» نصب است."
                ) from exc
            status = int(getattr(resp, "status_code", 0) or 0)
            if status in (429, 500, 502, 503, 504) and attempt == 0:
                await asyncio.sleep(0.5)
                continue
            if status == 404:
                raise AIUnavailable(
                    f"مدل «{self.model}» در Ollama نصب نیست. با دستور "
                    f"`ollama pull {self.model}` نصبش کن یا در .env مدل "
                    "موجود را قرار بده."
                )
            if status >= 400:
                snippet = str(getattr(resp, "text", "") or "")[:240].replace(
                    "\n", " "
                )
                logger.warning(
                    "Ollama HTTP error status=%s snippet=%s", status, snippet
                )
                raise AIUnavailable(
                    "مدل محلی Ollama درخواست را نپذیرفت ("
                    f"HTTP {status}). جزئیات در لاگ سرور ثبت شد."
                )
            try:
                data = resp.json()
            except Exception as exc:
                logger.warning("Ollama invalid JSON: %s", exc)
                raise AIUnavailable(
                    "پاسخ مدل محلی Ollama نامعتبر بود. کمی بعد دوباره تلاش کن."
                ) from exc
            if not isinstance(data, dict):
                raise AIUnavailable(
                    "پاسخ مدل محلی Ollama نامعتبر بود. کمی بعد دوباره تلاش کن."
                )
            return data
        if last_transport is not None:
            raise AIUnavailable(
                "به Ollama وصل نشدم. مطمئن شو Ollama اجراست "
                f"({self.base_url}) و مدل «{self.model}» نصب است."
            )
        raise AIUnavailable(
            "مدل محلی Ollama در حال حاضر پاسخ نداد. کمی بعد دوباره تلاش کن."
        )

    # ------------------------------------------------------------------
    # Public chat APIs
    # ------------------------------------------------------------------

    async def complete(
        self,
        messages: List[Dict[str, Any]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Strict completion used by PV vision/caption jobs.

        Unlike :meth:`chat` (which converts failures into a Persian text
        message for chat surfaces), this raises :class:`AIUnavailable` so the
        caller can honestly mark a video job as failed instead of treating an
        error string as an analysis result.  Vision models receive frames via
        the standard Ollama ``images`` array on the user message.
        """

        if not self.enabled:
            raise AIUnavailable(self._disabled_message())
        payload = self.build_chat_payload(
            messages,
            temperature=temperature,
            max_tokens=int(max_tokens or settings.AI_MAX_TOKENS or 800),
        )
        data = await self._post_chat(payload)
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        self.last_provider = self.provider
        self.last_model = self.model
        text = _content_text(message.get("content"))
        if not text:
            raise AIUnavailable("پاسخ متنی از مدل محلی دریافت نشد.")
        return text

    async def chat(
        self,
        messages: List[Dict[str, Any]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = None,
    ) -> str:
        self.last_provider = None
        self.last_model = None
        self.last_chat_failed = False
        if not self.enabled:
            return self._disabled_message()
        payload = self.build_chat_payload(
            messages,
            temperature=temperature,
            max_tokens=int(max_tokens or settings.AI_MAX_TOKENS or 800),
        )
        try:
            data = await self._post_chat(payload)
        except AIUnavailable as exc:
            # Keep the actionable message for logs/diagnostics, but flag the
            # failure so user-facing surfaces never send it to a member.
            logger.warning("Ollama chat unavailable: %s", exc)
            self.last_chat_failed = True
            return str(exc)
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("Ollama error: %s", exc)
            self.last_chat_failed = True
            return "متأسفانه در ارتباط با مدل محلی Ollama مشکلی پیش آمد."
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        self.last_provider = self.provider
        self.last_model = self.model
        text = _content_text(message.get("content"))
        if not text:
            # An empty completion is still a (silent) failure: flag it so the
            # caller can avoid sending a blank/technical reply.
            self.last_chat_failed = True
            return "پاسخی از مدل دریافت نشد."
        return text

    async def chat_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        temperature: float = 0.1,
        max_tokens: Optional[int] = None,
        tool_choice: Any = "auto",  # noqa: ARG002 - Ollama auto-calls tools
    ) -> CompletionResult:
        self.last_provider = None
        self.last_model = None
        if not self.enabled:
            raise AIUnavailable(self._disabled_message())
        payload = self.build_chat_payload(
            messages,
            temperature=temperature,
            max_tokens=int(
                max_tokens
                or getattr(settings, "AI_AGENT_MAX_TOKENS", 0)
                or settings.AI_MAX_TOKENS
                or 800
            ),
            tools=tools,
        )
        try:
            data = await self._post_chat(payload)
        except AIUnavailable:
            raise
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("Ollama tool chat error: %s", exc)
            raise AIUnavailable(
                "متأسفانه در ارتباط با مدل محلی Ollama مشکلی پیش آمد."
            ) from exc
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        text = _content_text(message.get("content"))
        calls = _normalize_tool_calls(message.get("tool_calls"))
        self.last_provider = self.provider
        self.last_model = self.model
        logger.info(
            "AI response provider=ollama model=%s tools=%d chars=%d",
            self.model,
            len(calls),
            len(text or ""),
        )
        return CompletionResult(
            text=text,
            tool_calls=calls,
            raw_message=message,
            provider=self.provider,
            model=self.model,
            reasoning=str(message.get("thinking") or "") or None,
        )


# Backward-compatible name for older imports; same unified engine.
OllamaService = OllamaEngine


# A calm, generic Persian reply used whenever the local model cannot be reached.
# It never mentions Ollama or any internal error (the user-facing rule: a member
# must never see a raw engine error).  The real reason stays in the server log.
AI_BUSY_REPLY = (
    "متأسفانه الان ارتباط با سرویس هوش مصنوعی برقرار نشد. 🙏\n"
    "لطفاً چند لحظه بعد دوباره تلاش کن؛ اگر مشکل تکرار شد به سازنده گزارش بده."
)


async def safe_chat(
    engine: Any,
    messages: List[Dict[str, Any]],
    **kwargs: Any,
) -> str:
    """Call ``engine.chat`` and mask any engine failure from the user.

    ``OllamaEngine.chat`` returns the technical failure message (instead of
    raising) and flags ``last_chat_failed``.  Every user-facing surface should
    go through this helper so a timeout/unreachable/HTTP error/empty completion
    is never sent to a member — they get :data:`AI_BUSY_REPLY` instead while the
    real reason stays in the log and on the engine instance.
    """

    reply = await engine.chat(messages, **kwargs)
    if getattr(engine, "last_chat_failed", False):
        logger.warning("AI chat failed; masking the engine message for the user")
        return AI_BUSY_REPLY
    return reply
