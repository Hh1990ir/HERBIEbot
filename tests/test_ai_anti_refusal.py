"""Anti-refusal / search-first behaviour (2026-12-29).

Herby must not dead-end users with «نمی‌توانم/نمی‌دانم/نشد»; she should search,
analyse and answer.  These tests cover the shared style helpers, their presence
in every system prompt and the PV one-shot "go search" retry.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.bot.services.ai.context import build_agent_system_prompt
from app.bot.services.ai.style import (
    ANTI_REFUSAL_PROMPT,
    looks_like_knowledge_refusal,
)
from app.bot.services import private_chat as pv


def test_refusal_detector_flags_dead_ends():
    for text in (
        "متأسفانه نمی‌توانم کمک کنم.",
        "نمی دانم",
        "نمیدونم این چیه",
        "اطلاعی ندارم",
        "قادر نیستم",
        "نشد",
        "امکان ندارد",
        "I cannot do that",
        "I don't know",
    ):
        assert looks_like_knowledge_refusal(text) is True, text


def test_refusal_detector_ignores_real_answers_and_permissions():
    for text in (
        "این کارها فقط در گروه و توسط مدیران انجام می‌شود.",
        "فیلم بعدی مارول در سال ۲۰۲۶ اکران می‌شود و منبع آن ... است.",
        "شما اجازهٔ مدیریت ندارید؛ اما می‌توانم آمار گروه را برایتان بیاورم.",
        "",
        None,
    ):
        assert looks_like_knowledge_refusal(text) is False, text


def test_anti_refusal_prompt_in_group_and_pv_system_prompts():
    group = SimpleNamespace(title="گروه آزمایشی", telegram_id="-100", type="group")
    system = build_agent_system_prompt(group, None)
    assert ANTI_REFUSAL_PROMPT in system
    assert "نمی‌توانم" in system

    contact = SimpleNamespace(
        first_name="کاربر", last_name=None, username=None, user_id="555", peer_id="555"
    )
    pv_system = pv._pv_system_prompt(contact)
    assert ANTI_REFUSAL_PROMPT in pv_system


class _Resp:
    def __init__(self, text, tool_calls=None):
        self.text = text
        self.tool_calls = tool_calls or []
        self.provider = "ollama"
        self.model = "gemma4"


class _SeqEngine:
    enabled = True
    has_providers = True

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    async def chat_with_tools(self, messages, tools, temperature=0.1, max_tokens=800):
        self.calls += 1
        self.last_messages = messages
        return self._responses.pop(0)

    async def chat(self, messages, **kwargs):  # pragma: no cover - not used here
        return "plain"


def _contact():
    return SimpleNamespace(
        first_name="کاربر", last_name=None, username=None, user_id="555", peer_id="555"
    )


def test_pv_retries_on_dead_end_reply(monkeypatch):
    engine = _SeqEngine([_Resp("متأسفانه نمی‌توانم این را بگویم."), _Resp("پاسخ تحلیل‌شده و کامل: ...")])

    async def scenario():
        return await pv._ai_chat_reply(None, engine, _contact(), [], "یک سؤال سخت")

    reply, detail = asyncio.run(scenario())
    assert engine.calls == 2
    assert reply == "پاسخ تحلیل‌شده و کامل: ..."
    assert detail["ai"] is True


def test_pv_retry_runs_web_search_and_analyses(monkeypatch):
    async def fake_execute(db, group, config, name, args, allow_management=True):
        assert name == "web_search"
        return {"ok": True, "message": "نتیجه جستجو", "detail": {"provider": "ddg"}, "actions": []}

    monkeypatch.setattr(pv, "execute_tool", fake_execute)

    call = {"id": "c1", "name": "web_search", "arguments": {"query": "آخرین فیلم مارول"}}
    engine = _SeqEngine(
        [
            _Resp("نمی‌دانم"),  # first pass: dead-end
            _Resp("", tool_calls=[call]),  # retry: model decides to search
            _Resp("فیلم جدید مارول در ۲۰۲۶ اکران می‌شود. (منبع: ...)"),  # after tool
        ]
    )

    async def scenario():
        return await pv._ai_chat_reply(None, engine, _contact(), [], "آخرین فیلم مارول کیه؟")

    reply, detail = asyncio.run(scenario())
    assert engine.calls == 3
    assert "مارول" in reply
    assert not looks_like_knowledge_refusal(reply)
    assert any(item["name"] == "web_search" for item in detail["tool_calls"])


def test_pv_keeps_real_answer_without_retry():
    engine = _SeqEngine([_Resp("یک پاسخ روشن و مفید.")])

    async def scenario():
        return await pv._ai_chat_reply(None, engine, _contact(), [], "سلام")

    reply, _ = asyncio.run(scenario())
    assert engine.calls == 1
    assert reply == "یک پاسخ روشن و مفید."
