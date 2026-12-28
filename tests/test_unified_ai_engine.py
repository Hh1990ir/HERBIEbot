"""Offline tests for the unified local Ollama + Gemma 4 AI architecture.

No network calls: the Ollama HTTP client is replaced with a fake transport.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.bot.services.ai import (
    OllamaEngine,
    build_messages,
    model_supports_thinking,
)
from app.bot.services.ai.engine import CompletionResult, _normalize_tool_calls
from app.core.config import Settings, settings


class _FakeResponse:
    def __init__(self, status_code: int = 200, payload=None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeClient:
    def __init__(self, posts=None, tags=None):
        self.posts = list(posts or [])
        self.tags = tags
        self.post_calls = []
        self.get_calls = []

    async def post(self, url, *, content=None, headers=None, timeout=None):
        self.post_calls.append(
            {
                "url": url,
                "content": content,
                "headers": headers,
                "timeout": timeout,
            }
        )
        return self.posts.pop(0)

    async def get(self, url, *, timeout=None):
        self.get_calls.append({"url": url, "timeout": timeout})
        return self.tags

    async def aclose(self):
        pass


def _enabled_engine(client, model: str = "gemma4:e4b-it-qat") -> OllamaEngine:
    engine = OllamaEngine()
    engine.enabled = True
    engine.base_url = "http://localhost:11434"
    engine.model = model
    engine._client = client
    return engine


def test_default_settings_are_local_ollama_gemma4(monkeypatch):
    fields = Settings.model_fields
    assert fields["OLLAMA_MODEL"].default == "gemma4:e4b-it-qat"
    assert fields["OLLAMA_ENABLED"].default is True
    assert fields["OLLAMA_THINK"].default is False

    # Cloud chat LLM provider chain fields are gone for good.
    for removed in (
        "AI_PROVIDER_ORDER",
        "NVIDIA_ENABLED",
        "NVIDIA_MODEL",
        "NVIDIA_FALLBACK_MODELS",
        "NVIDIA_BASE_URL",
        "OPENCODE_ENABLED",
        "OPENCODE_API_KEY",
        "OPENCODE_BASE_URL",
        "OPENCODE_MODEL",
        "OPENCODE_FALLBACK_MODELS",
        "OPENAI_FALLBACK_MODELS",
    ):
        assert removed not in fields, removed
        assert not hasattr(settings, removed), removed


def test_thinking_hints_cover_gemma4():
    assert model_supports_thinking("gemma4:e4b-it-qat") is True
    assert model_supports_thinking("GEMMA4") is True
    assert model_supports_thinking("qwen3:4b") is True
    assert model_supports_thinking("qwen2.5:3b") is False
    assert model_supports_thinking("gemma:2b") is False


def test_gemma4_payload_explicit_think_false_by_default(monkeypatch):
    engine = OllamaEngine()
    engine.model = "gemma4:e4b-it-qat"
    messages = [{"role": "user", "content": "سلام"}]

    payload = engine.build_chat_payload(messages)
    assert payload["model"] == "gemma4:e4b-it-qat"
    assert payload["stream"] is False
    assert payload["think"] is False
    assert payload["options"] == {
        "temperature": 0.3,
        "num_predict": 450,
        "num_ctx": settings.OLLAMA_NUM_CTX,
    }

    monkeypatch.setattr(settings, "OLLAMA_THINK", True)
    payload = engine.build_chat_payload(messages, temperature=0.1, max_tokens=99)
    assert payload["think"] is True
    assert payload["options"]["temperature"] == 0.1
    assert payload["options"]["num_predict"] == 99


def test_payload_includes_tools_and_no_auth_header_sent():
    client = _FakeClient(
        posts=[
            _FakeResponse(
                200,
                {"message": {"role": "assistant", "content": "سلام!"}, "done": True},
            )
        ]
    )
    engine = _enabled_engine(client)
    tools = [{"type": "function", "function": {"name": "rename_group"}}]

    async def scenario():
        return await engine.chat_with_tools(
            [{"role": "user", "content": "سلام"}], tools, max_tokens=321
        )

    result = asyncio.run(scenario())
    assert isinstance(result, CompletionResult)
    assert result.text == "سلام!"
    assert result.provider == "ollama"
    assert result.model == "gemma4:e4b-it-qat"
    assert engine.last_provider == "ollama"
    assert engine.last_model == "gemma4:e4b-it-qat"

    call = client.post_calls[0]
    assert call["url"] == "http://localhost:11434/api/chat"
    assert "Authorization" not in call["headers"]
    body = json.loads(call["content"].decode("utf-8"))
    assert body["model"] == "gemma4:e4b-it-qat"
    assert body["think"] is False
    assert body["tools"] == tools
    assert body["options"]["num_predict"] == 321


def test_chat_with_tools_parses_native_ollama_tool_calls_and_thinking():
    raw = {
        "message": {
            "role": "assistant",
            "content": "",
            "thinking": "reasoning trace",
            "tool_calls": [
                {
                    "function": {
                        "name": "rename_group",
                        "arguments": {"new_title": "تیم جدید"},
                    }
                },
                {
                    "id": "call_2",
                    "function": {
                        "name": "lock_group",
                        "arguments": '{"confirm": true}',
                    },
                },
            ],
        }
    }
    client = _FakeClient(posts=[_FakeResponse(200, raw)])
    engine = _enabled_engine(client)

    result = asyncio.run(
        engine.chat_with_tools(
            [{"role": "user", "content": "اسم گروه رو عوض کن"}],
            [{"type": "function", "function": {"name": "rename_group"}}],
        )
    )
    assert result.text is None
    assert result.reasoning == "reasoning trace"
    assert result.tool_calls == [
        {
            "id": "call_1",
            "name": "rename_group",
            "arguments": {"new_title": "تیم جدید"},
        },
        {"id": "call_2", "name": "lock_group", "arguments": {"confirm": True}},
    ]


def test_normalize_tool_calls_handles_fenced_json_arguments():
    calls = _normalize_tool_calls(
        [
            {
                "function": {
                    "name": "write_group_rules",
                    "arguments": '```json\n{"rules": "۱. احترام"}\n```',
                }
            },
            {"function": {"name": ""}},
        ]
    )
    assert calls == [
        {
            "id": "call_1",
            "name": "write_group_rules",
            "arguments": {"rules": "۱. احترام"},
        }
    ]


def test_disabled_engine_returns_friendly_persian_message():
    settings_before = settings.OLLAMA_ENABLED
    try:
        settings.OLLAMA_ENABLED = False
        engine = OllamaEngine()
        assert engine.enabled is False
        assert engine.has_providers is False
        reply = asyncio.run(engine.chat([{"role": "user", "content": "سلام"}]))
        assert "Ollama" in reply and "OLLAMA_ENABLED" in reply
        with pytest.raises(Exception) as exc:
            asyncio.run(engine.chat_with_tools([], []))
        assert "Ollama" in str(exc.value)
        health = asyncio.run(engine.health())
        assert health["enabled"] is False
        assert health["available"] is False
        assert health["reachable"] is False
        assert health["provider"] == "ollama"
        assert health["model"] == "gemma4:e4b-it-qat"
    finally:
        settings.OLLAMA_ENABLED = settings_before


def test_chat_model_not_installed_message_mentions_pull():
    client = _FakeClient(posts=[_FakeResponse(404, {"error": "model not found"})])
    engine = _enabled_engine(client)

    reply = asyncio.run(engine.chat([{"role": "user", "content": "سلام"}]))
    assert "gemma4:e4b-it-qat" in reply
    assert "ollama pull" in reply


def test_health_reports_exact_model_match_and_architecture():
    tags = _FakeResponse(
        200,
        {
            "models": [
                {"name": "gemma4:e4b-it-qat"},
                {"name": "gemma4:latest"},
            ]
        },
    )
    client = _FakeClient(tags=tags)
    engine = _enabled_engine(client)

    health = asyncio.run(engine.health())
    assert health["enabled"] is True
    assert health["reachable"] is True
    assert health["available"] is True
    assert health["model"] == "gemma4:e4b-it-qat"
    assert health["provider"] == "ollama"
    assert health["architecture"] == "local-ollama"
    assert health["thinking"] is False
    assert health["models"] == ["gemma4:e4b-it-qat", "gemma4:latest"]
    assert client.get_calls[0]["url"] == "http://localhost:11434/api/tags"

    # A different installed tag is not mistaken for the exact configured model.
    other_client = _FakeClient(
        tags=_FakeResponse(200, {"models": [{"name": "gemma4:latest"}]})
    )
    other = _enabled_engine(other_client)
    health = asyncio.run(other.health())
    assert health["reachable"] is True
    assert health["available"] is False


def test_capabilities_ai_provider_is_ollama_only():
    from app.core.capabilities import provider_registry

    ai_entries = [row for row in provider_registry() if row["kind"] == "ai"]
    assert [row["provider"] for row in ai_entries] == ["ollama"]
    assert ai_entries[0]["model"] == settings.OLLAMA_MODEL
    assert ai_entries[0]["env"] == ["OLLAMA_BASE_URL", "OLLAMA_MODEL"]
    assert "API_KEY" not in str(ai_entries[0]["env"])


def test_shared_message_builder_orders_system_history_quote_and_user():
    messages = build_messages(
        "سیستم",
        [
            {"role": "user", "content": "قبلی"},
            {"role": "assistant", "content": "پاسخ قبلی"},
            {"role": "system", "content": "ignored"},
            {"role": "user", "content": ""},
        ],
        "سؤال جدید",
        reply_to="پیام نقل‌شده",
    )
    assert messages == [
        {"role": "system", "content": "سیستم"},
        {"role": "user", "content": "قبلی"},
        {"role": "assistant", "content": "پاسخ قبلی"},
        {"role": "assistant", "content": "پیام نقل‌شده"},
        {"role": "user", "content": "سؤال جدید"},
    ]
