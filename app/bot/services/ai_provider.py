"""Unified AI provider gateway with tool-calling support.

Priority is configurable via ``AI_PROVIDER_ORDER`` (default:
``nvidia,opencode,openai,ollama``).  NVIDIA NIM is the primary cloud provider
(``qwen/qwen4-35b-a3b`` with Nemotron fallback), OpenCode and any
OpenAI-compatible endpoint are supported next, and local Ollama stays as the
final offline fallback.  Every provider/model is tried in order; transient
transport errors are retried once before falling through.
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
from app.bot.services.ollama_service import model_supports_thinking

logger = logging.getLogger("herby.ai")


class AIUnavailable(RuntimeError):
    """Raised when no configured provider returned a usable response."""


@dataclass
class ProviderEndpoint:
    name: str
    kind: str  # "openai" or "ollama"
    base_url: str
    api_key: str
    models: List[str]
    timeout: float = 45.0


@dataclass
class CompletionResult:
    text: Optional[str]
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    raw_message: Dict[str, Any] = field(default_factory=dict)
    provider: str = ""
    model: str = ""
    reasoning: Optional[str] = None


def _split_models(*values: Any) -> List[str]:
    models: List[str] = []
    for value in values:
        if isinstance(value, (list, tuple)):
            parts = value
        else:
            parts = re.split(r"\s*,\s*|\s+", str(value or ""))
        for part in parts:
            item = str(part or "").strip()
            if item and item not in models:
                models.append(item)
    return models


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


class AIGateway:
    """Provider-agnostic chat + tool-calling client used by Herby."""

    def __init__(self) -> None:
        self.providers: List[ProviderEndpoint] = []
        if settings.AI_ENABLED:
            self.providers = self._build_providers()
        self._client: Optional[httpx.AsyncClient] = None
        self.last_provider: Optional[str] = None
        self.last_model: Optional[str] = None
        primary = self.providers[0] if self.providers else None
        if primary is not None:
            self.enabled = True
            self.model = primary.models[0] if primary.models else settings.OLLAMA_MODEL
            self.base_url = primary.base_url
        else:
            self.enabled = False
            self.model = settings.OLLAMA_MODEL
            self.base_url = settings.OLLAMA_BASE_URL

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------

    def _build_providers(self) -> List[ProviderEndpoint]:
        candidates: Dict[str, ProviderEndpoint] = {}

        nvidia_models = _split_models(
            settings.NVIDIA_MODEL, settings.NVIDIA_FALLBACK_MODELS
        )
        if settings.NVIDIA_ENABLED and settings.NVIDIA_API_KEY and nvidia_models:
            candidates["nvidia"] = ProviderEndpoint(
                name="nvidia",
                kind="openai",
                base_url=settings.NVIDIA_BASE_URL.rstrip("/"),
                api_key=settings.NVIDIA_API_KEY.strip(),
                models=nvidia_models,
                timeout=float(settings.NVIDIA_TIMEOUT_SECONDS or 45.0),
            )

        opencode_models = _split_models(
            settings.OPENCODE_MODEL, settings.OPENCODE_FALLBACK_MODELS
        )
        if settings.OPENCODE_ENABLED and settings.OPENCODE_API_KEY and opencode_models:
            candidates["opencode"] = ProviderEndpoint(
                name="opencode",
                kind="openai",
                base_url=settings.OPENCODE_BASE_URL.rstrip("/"),
                api_key=settings.OPENCODE_API_KEY.strip(),
                models=opencode_models,
                timeout=float(settings.OPENCODE_TIMEOUT_SECONDS or 45.0),
            )

        openai_models = _split_models(
            settings.OPENAI_MODEL, settings.OPENAI_FALLBACK_MODELS
        )
        if settings.OPENAI_API_KEY and openai_models:
            candidates["openai"] = ProviderEndpoint(
                name="openai",
                kind="openai",
                base_url=settings.OPENAI_BASE_URL.rstrip("/"),
                api_key=settings.OPENAI_API_KEY.strip(),
                models=openai_models,
                timeout=float(settings.OPENAI_TIMEOUT_SECONDS or 45.0),
            )

        if settings.OLLAMA_ENABLED and settings.OLLAMA_BASE_URL:
            candidates["ollama"] = ProviderEndpoint(
                name="ollama",
                kind="ollama",
                base_url=settings.OLLAMA_BASE_URL.rstrip("/"),
                api_key="",
                models=[settings.OLLAMA_MODEL],
                timeout=180.0,
            )

        order = [
            part.strip().lower()
            for part in str(settings.AI_PROVIDER_ORDER or "").split(",")
            if part.strip()
        ]
        ordered: List[ProviderEndpoint] = []
        seen: set[str] = set()
        for name in order:
            endpoint = candidates.get(name)
            if endpoint is not None and name not in seen:
                ordered.append(endpoint)
                seen.add(name)
        for name, endpoint in candidates.items():
            if name not in seen:
                ordered.append(endpoint)
                seen.add(name)
        return ordered

    @property
    def has_providers(self) -> bool:
        return bool(self.providers)

    def provider_names(self) -> List[str]:
        return [f"{item.name}:{model}" for item in self.providers for model in item.models]

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient()
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # Low-level HTTP
    # ------------------------------------------------------------------

    async def _post_json(
        self,
        endpoint: ProviderEndpoint,
        path: str,
        payload: Dict[str, Any],
        *,
        # Tool planning + generation may legitimately take longer than chat.
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        client = await self._get_client()
        url = f"{endpoint.base_url}{path}"
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "opencode/1.0" if endpoint.name == "opencode" else "herby/1.0",
        }
        if endpoint.api_key:
            headers["Authorization"] = f"Bearer {endpoint.api_key}"
        request_timeout = float(timeout or endpoint.timeout or 45.0)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_error: Optional[Exception] = None
        for attempt in range(2):
            try:
                resp = await client.post(
                    url, content=body, headers=headers, timeout=request_timeout
                )
                if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                    last_error = httpx.HTTPStatusError(
                        f"HTTP {resp.status_code}", request=resp.request, response=resp
                    )
                    await asyncio.sleep(0.6)
                    continue
                if resp.status_code >= 400:
                    snippet = resp.text[:240].replace("\n", " ")
                    raise httpx.HTTPStatusError(
                        f"HTTP {resp.status_code}: {snippet}",
                        request=resp.request,
                        response=resp,
                    )
                data = resp.json()
                if not isinstance(data, dict):
                    raise ValueError("پاسخ نامعتبر از سرویس هوش مصنوعی")
                return data
            except httpx.TimeoutException:
                # A provider that already timed out once is skipped quickly so
                # the next fallback model/provider can answer within the
                # bridge's HTTP timeout budget.
                raise
            except httpx.TransportError as exc:
                last_error = exc
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
                raise
        if last_error:
            raise last_error
        raise AIUnavailable("ارتباط با سرویس هوش مصنوعی برقرار نشد.")

    async def _openai_completion(
        self,
        endpoint: ProviderEndpoint,
        model: str,
        messages: List[Dict[str, Any]],
        *,
        temperature: float,
        max_tokens: int,
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Any = None,
    ) -> CompletionResult:
        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice if tool_choice is not None else "auto"
        data = await self._post_json(endpoint, "/chat/completions", payload)
        choices = data.get("choices") if isinstance(data.get("choices"), list) else []
        message = (
            choices[0].get("message")
            if choices and isinstance(choices[0], dict)
            else {}
        )
        if not isinstance(message, dict):
            message = {}
        text = _content_text(message.get("content"))
        reasoning = message.get("reasoning_content") or message.get("reasoning")
        calls = _normalize_tool_calls(message.get("tool_calls"))
        return CompletionResult(
            text=text,
            tool_calls=calls,
            raw_message=message,
            provider=endpoint.name,
            model=model,
            reasoning=str(reasoning) if reasoning else None,
        )

    async def _ollama_chat(
        self,
        endpoint: ProviderEndpoint,
        model: str,
        messages: List[Dict[str, Any]],
        *,
        temperature: float,
        max_tokens: int,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> CompletionResult:
        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "num_ctx": settings.OLLAMA_NUM_CTX,
            },
        }
        if tools:
            payload["tools"] = tools
        if model_supports_thinking(model):
            payload["think"] = bool(settings.OLLAMA_THINK)
        data = await self._post_json(endpoint, "/api/chat", payload)
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        text = _content_text(message.get("content"))
        calls = _normalize_tool_calls(message.get("tool_calls"))
        return CompletionResult(
            text=text,
            tool_calls=calls,
            raw_message=message,
            provider=endpoint.name,
            model=model,
            reasoning=str(message.get("thinking") or "") or None,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def _disabled_message(self) -> str:
        return (
            "هوش مصنوعی فعال نیست. کلید NVIDIA NIM یا OpenCode را در فایل .env "
            "قرار بده (NVIDIA_API_KEY / OPENCODE_API_KEY) یا Ollama را با "
            "OLLAMA_ENABLED=true روشن کن و سرور را دوباره اجرا کن."
        )

    async def _try_providers(
        self,
        messages: List[Dict[str, Any]],
        *,
        temperature: float,
        max_tokens: int,
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Any = None,
    ) -> CompletionResult:
        errors: List[str] = []
        for endpoint in self.providers:
            for model in endpoint.models:
                try:
                    if endpoint.kind == "ollama":
                        result = await self._ollama_chat(
                            endpoint,
                            model,
                            messages,
                            temperature=temperature,
                            max_tokens=max_tokens,
                            tools=tools,
                        )
                    else:
                        result = await self._openai_completion(
                            endpoint,
                            model,
                            messages,
                            temperature=temperature,
                            max_tokens=max_tokens,
                            tools=tools,
                            tool_choice=tool_choice,
                        )
                    if result.tool_calls or (result.text and result.text.strip()):
                        self.last_provider = endpoint.name
                        self.last_model = model
                        logger.info(
                            "AI response provider=%s model=%s tools=%d chars=%d",
                            endpoint.name,
                            model,
                            len(result.tool_calls),
                            len(result.text or ""),
                        )
                        return result
                    errors.append(f"{endpoint.name}/{model}: empty response")
                    logger.warning(
                        "AI empty response provider=%s model=%s", endpoint.name, model
                    )
                except Exception as exc:
                    errors.append(f"{endpoint.name}/{model}: {exc}")
                    logger.warning(
                        "AI provider failed provider=%s model=%s error=%s",
                        endpoint.name,
                        model,
                        exc,
                    )
        raise AIUnavailable("; ".join(errors[-3:]) or "no provider available")

    async def chat(
        self,
        messages: List[Dict[str, Any]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = None,
    ) -> str:
        self.last_provider = None
        self.last_model = None
        if not self.providers:
            return self._disabled_message()
        try:
            result = await self._try_providers(
                messages,
                temperature=temperature,
                max_tokens=int(max_tokens or settings.AI_MAX_TOKENS),
            )
            return (result.text or "").strip()
        except AIUnavailable as exc:
            logger.error("AI chat unavailable: %s", exc)
            return (
                "متأسفانه در حال حاضر سرویس هوش مصنوعی پاسخ نداد. "
                "لطفاً چند لحظه بعد دوباره تلاش کن."
            )

    async def chat_with_tools(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        temperature: float = 0.1,
        max_tokens: Optional[int] = None,
        tool_choice: Any = "auto",
    ) -> CompletionResult:
        self.last_provider = None
        self.last_model = None
        if not self.providers:
            raise AIUnavailable("no provider configured")
        return await self._try_providers(
            messages,
            temperature=temperature,
            max_tokens=int(
                max_tokens
                or getattr(settings, "AI_AGENT_MAX_TOKENS", 0)
                or settings.AI_MAX_TOKENS
            ),
            tools=tools,
            tool_choice=tool_choice,
        )

    async def health(self) -> Dict[str, Any]:
        """Status report compatible with the dashboard's AI status card."""

        if not self.providers:
            return {
                "enabled": False,
                "available": False,
                "reachable": False,
                "model": self.model,
                "base_url": self.base_url,
                "models": [],
                "providers": [],
            }
        client = await self._get_client()
        provider_rows: List[Dict[str, Any]] = []
        all_models: List[str] = []
        available = False
        reachable = False
        for endpoint in self.providers:
            row: Dict[str, Any] = {
                "name": endpoint.name,
                "base_url": endpoint.base_url,
                "configured_models": list(endpoint.models),
                "reachable": False,
                "available": any(model in endpoint.models for model in endpoint.models),
                "models": [],
            }
            try:
                if endpoint.kind == "ollama":
                    resp = await client.get(
                        f"{endpoint.base_url}/api/tags", timeout=6.0
                    )
                    resp.raise_for_status()
                    names = [
                        m.get("name", "")
                        for m in (resp.json().get("models") or [])
                        if isinstance(m, dict)
                    ]
                else:
                    headers = {
                        "User-Agent": "opencode/1.0" if endpoint.name == "opencode" else "herby/1.0",
                    }
                    if endpoint.api_key:
                        headers["Authorization"] = f"Bearer {endpoint.api_key}"
                    resp = await client.get(
                        f"{endpoint.base_url}/models", headers=headers, timeout=6.0
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    rows = data.get("data") if isinstance(data, dict) else data
                    names = [
                        str(m.get("id") or "")
                        for m in (rows or [])
                        if isinstance(m, dict) and m.get("id")
                    ]
                row["reachable"] = True
                row["models"] = names
                all_models.extend(n for n in names if n not in all_models)
                reachable = True
                wanted = endpoint.models
                row["available"] = (not names) or any(m in names for m in wanted)
                if row["available"]:
                    available = True
            except Exception as exc:
                row["error"] = str(exc)[:160]
            provider_rows.append(row)
        return {
            "enabled": True,
            "available": available,
            "reachable": reachable,
            "model": self.model,
            "base_url": self.base_url,
            "models": all_models[:80],
            "providers": provider_rows,
        }
