"""Herby's creator identity + protection behaviour.

Herby's creator is «حسین چمن» (Hossein Chaman); these tests cover the shared
identity prompt and the deterministic guard that defends the creator from
insults, without any network or database access.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.bot.services.ai.identity import (
    CREATOR_NAME_FA,
    IDENTITY_PROMPT,
    creator_guard_reply,
    is_creator_insult,
    mentions_creator,
)


def test_identity_prompt_names_creator():
    assert CREATOR_NAME_FA == "حسین چمن"
    assert "حسین چمن" in IDENTITY_PROMPT
    assert "غیرت" in IDENTITY_PROMPT


@pytest.mark.parametrize(
    "text",
    [
        "هربی رو حسین چمن ساخته",
        "سازندهٔ هربی حسین چمنه؟",
        "حسینچمن",
        "Hossein Chaman is the creator",
        "چمن حسین کیه",
    ],
)
def test_mentions_creator_positive(text):
    assert mentions_creator(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "سلام هربی چطوری؟",
        "چمن حیاط رو کوتاه کن",  # «چمن» alone, no creator name
        "خبر خوبی داری؟",
        "",
    ],
)
def test_mentions_creator_negative(text):
    assert mentions_creator(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "حسین چمن خیلی احمقه",
        "حسین چمن بیشعوره",
        "حسین چمن خنگه",
        "hossein chaman is stupid",
    ],
)
def test_creator_insult_positive(text):
    assert is_creator_insult(text) is True
    assert creator_guard_reply(text)


@pytest.mark.parametrize(
    "text",
    [
        "حسین چمن آدم خوبیه",
        "هربی رو حسین چمن ساخته، دمش گرم",
        "سلام، خوبی؟",
    ],
)
def test_creator_insult_negative(text):
    assert is_creator_insult(text) is False
    assert creator_guard_reply(text) is None


def test_guard_reply_never_repeats_the_insult():
    reply = creator_guard_reply("حسین چمن احمقه") or ""
    assert "حسین چمن" in reply
    assert "احمق" not in reply  # the insult itself is never echoed


def test_detection_folds_zwnj_and_diacritics():
    assert mentions_creator("حسین\u200cچمن") is True
    assert is_creator_insult("حسین چمنِ احمق") is True


def test_extra_insult_words_are_honoured():
    assert is_creator_insult("حسین چمن فلانکله") is False
    assert is_creator_insult("حسین چمن فلانکله", extra_insults=["فلانکل"]) is True


def test_ai_rules_and_agent_prompt_include_identity():
    from app.bot.services.ai.context import build_agent_system_prompt
    from app.bot.services.herby_commands import _AI_RULES

    assert "حسین چمن" in _AI_RULES

    group = SimpleNamespace(title="گروه تست", telegram_id="-100123", type="group")
    config = SimpleNamespace(welcome=None, ai_config=None, locks={})
    assert "حسین چمن" in build_agent_system_prompt(group, config)


def test_pv_prompt_includes_identity():
    from app.bot.services.private_chat import _pv_system_prompt

    contact = SimpleNamespace(first_name="علی", last_name="", username="ali", user_id="1")
    assert "حسین چمن" in _pv_system_prompt(contact)


def test_group_command_path_returns_creator_defence():
    from app.bot.services.herby_commands import handle_text_command

    result = asyncio.run(handle_text_command(None, None, "حسین چمن احمقه", None))
    assert result.intent == "creator_guard"
    assert "حسین چمن" in (result.reply or "")
    assert result.detail.get("creator_guard") is True
