"""Tests for full-group permission profiles, rename/rules commands and the AI agent."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all mappers
from app.bot.handlers.natural import parse_natural
from app.bot.services.ai import CompletionResult
from app.bot.services.herby_agent import load_history, run_agent, save_history
from app.bot.services.herby_commands import handle_text_command
from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services.locks import (
    GROUP_MEMBER_RIGHTS,
    GROUP_OPEN_BANNED_RIGHTS,
    GROUP_PROFILE_KEY,
    LOCK_KEYS,
    apply_group_lock_state,
    group_permission_flags,
    group_profile_from_locks,
    open_member_rights,
)
from app.models.base import Base
from app.models.group import Group, GroupConfig
from app.models.rules import GroupRule
from sqlalchemy import select


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'agent_test.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


async def _make_group(db: AsyncSession, title: str = "Marvel Group") -> tuple[Group, GroupConfig]:
    group = Group(
        id=str(uuid.uuid4()),
        telegram_id=f"-100{uuid.uuid4().int % 10**9}",
        title=title,
        type="supergroup",
        bot_is_admin=True,
    )
    db.add(group)
    await db.flush()
    config = GroupConfig(
        group_id=group.id,
        locks={},
        welcome={},
        ai_config={"enabled": True, "memory_notes": []},
    )
    db.add(config)
    await db.commit()
    return group, config


class FakeToolGateway:
    has_providers = True

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.last_provider = None
        self.last_model = None

    async def chat_with_tools(self, messages, tools, **kwargs):
        self.calls.append(
            {
                "messages": [dict(m) for m in messages],
                "tools": [t["function"]["name"] for t in tools],
            }
        )
        item = self.responses.pop(0)
        self.last_provider = item.provider or "fake"
        self.last_model = item.model or "fake-model"
        return item

    async def chat(self, messages, **kwargs):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": []})
        self.last_provider = None
        return "پاسخ آزمایشی"


class PlainGateway:
    """Compatible with the old ``.chat``-only test double (no tool calling)."""

    has_providers = False

    def __init__(self):
        self.messages = None

    async def chat(self, messages, **kwargs):
        self.messages = messages
        return "هوش مصنوعی محلی Ollama فعال نیست. OLLAMA_ENABLED و OLLAMA_MODEL را در .env بررسی کن."


# ---------------------------------------------------------------------------
# Permission profiles
# ---------------------------------------------------------------------------


def test_group_permission_profiles_locked_and_open():
    baseline = {
        "change_info": True,
        "embed_links": True,
        "view_participants": True,
        "invite_users": True,
        "send_media": True,
        "send_messages": True,
    }
    locked = group_permission_flags("locked", baseline)
    assert all(locked.get(flag) is True for flag in GROUP_MEMBER_RIGHTS)
    assert locked.get("change_info") is True
    assert open_member_rights(locked) == []

    opened = group_permission_flags("open", baseline)
    # Exactly 4 member permissions stay open.
    assert open_member_rights(opened) == [
        "send_messages",
        "send_forwarded_messages",
        "send_media",
        "send_stickers",
    ]
    assert set(opened).intersection(GROUP_OPEN_BANNED_RIGHTS) == set(GROUP_OPEN_BANNED_RIGHTS)
    # Non-member baseline rights (e.g. change_info) must be preserved.
    assert opened.get("change_info") is True

    with pytest.raises(ValueError):
        group_permission_flags("unknown", baseline)


def test_apply_group_lock_state_sets_and_clears_profile():
    full_locked = apply_group_lock_state({}, list(LOCK_KEYS), True, full=True)
    assert group_profile_from_locks(full_locked) == "locked"
    assert all(full_locked[key] is True for key in LOCK_KEYS)

    full_open = apply_group_lock_state(full_locked, list(LOCK_KEYS), False, full=True)
    assert group_profile_from_locks(full_open) == "open"
    assert not any(full_open.get(key) for key in LOCK_KEYS)

    granular = apply_group_lock_state(full_open, ["links"], True, full=False)
    assert group_profile_from_locks(granular) is None
    assert granular["links"] is True


# ---------------------------------------------------------------------------
# Strict command parser: rename / rules / lock
# ---------------------------------------------------------------------------


def test_rename_and_strict_commands_parsing():
    p = parse_natural("هربی، اسم گروه رو به Havadaran Manchester United تغییر بده")
    assert p.intent == "rename_group"
    assert p.text_arg == "Havadaran Manchester United"

    p = parse_natural("Esme group ro az Marvel Group taghir bede be Havadaran Manchester United")
    assert p.intent == "rename_group"
    assert p.text_arg == "Havadaran Manchester United"

    p = parse_natural("اسم گروه رو از Marvel Group تغییر بده به Havadaran Manchester United")
    assert p.intent == "rename_group"
    assert p.text_arg == "Havadaran Manchester United"

    p = parse_natural("Herbi, esme channel ya group ro avaz kon")
    assert p.intent == "rename_group"
    assert p.text_arg is None

    # A request to write rules must reach the AI agent, not the show-rules command.
    assert parse_natural("هربی، برای من قوانین گروه رو بنویس").intent == "unknown"
    assert parse_natural("برای من قوانین گروه رو بنویس").intent == "unknown"
    assert parse_natural("قوانین گروه را بگو").intent == "show_rules"

    # Strict lock commands + Ammar strictness stay intact.
    for text, expected in [
        ("Ghofl Group", "lock_all"),
        ("قفل گروه", "lock_all"),
        ("Group ro ghofl kon", "lock_all"),
        ("گروه رو قفل کن", "lock_all"),
        ("Group Baz", "unlock_all"),
        ("باز گروه", "unlock_all"),
        ("Amar", "group_stats"),
    ]:
        assert parse_natural(text).intent == expected, text
    assert parse_natural("Amar Bazi Manchester United").intent == "unknown"


# ---------------------------------------------------------------------------
# Command engine: lock/open profile + rename + rules safety net
# ---------------------------------------------------------------------------


def test_lock_open_profile_and_rename_through_command_engine(db_factory):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db, title="Marvel Group")
            gateway = FakeToolGateway([])

            locked = await handle_text_command(
                db, group, "Ghofl Group", gateway, context={"is_admin": True}
            )
            assert locked.intent == "lock_all"
            assert locked.applied is True
            assert locked.actions[0]["action"] == "sync_locks"
            assert locked.actions[0]["profile"] == "locked"
            assert all(locked.actions[0]["locks"].get(key) for key in LOCK_KEYS)

            await db.refresh(config)
            assert config.locks.get(GROUP_PROFILE_KEY) == "locked"

            opened = await handle_text_command(
                db, group, "Group Baz", gateway, context={"is_admin": True}
            )
            assert opened.intent == "unlock_all"
            assert opened.actions[0]["profile"] == "open"
            assert not any(opened.actions[0]["locks"].get(key) for key in LOCK_KEYS)

            await db.refresh(config)
            assert config.locks.get(GROUP_PROFILE_KEY) == "open"

            ask = await handle_text_command(
                db,
                group,
                "اسم گروه رو عوض کن",
                gateway,
                context={"is_admin": True},
            )
            assert ask.intent == "rename_group"
            assert ask.applied is False
            assert ask.actions == []

            renamed = await handle_text_command(
                db,
                group,
                "Esme group ro az Marvel Group taghir bede be Havadaran Manchester United",
                gateway,
                context={"is_admin": True},
            )
            assert renamed.intent == "rename_group"
            assert renamed.applied is True
            assert renamed.actions == [
                {"action": "edit_title", "title": "Havadaran Manchester United"}
            ]
            await db.refresh(group)
            assert group.title == "Havadaran Manchester United"

    asyncio.run(_run())


def test_rules_template_fallback_when_ai_unavailable(db_factory):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db, title="Marvel Group")
            gateway = PlainGateway()
            result = await handle_text_command(
                db,
                group,
                "برای من قوانین گروه رو بنویس",
                gateway,
                context={"is_admin": True},
            )
            assert result.intent == "chat"
            assert result.applied is True
            assert all(a.get("action") != "edit_about" for a in result.actions)
            assert all(a.get("action") != "pin_message" for a in result.actions)
            assert "قوانین" in result.reply
            await db.refresh(config)
            rules = (config.welcome or {}).get("rules") or ""
            assert "احترام" in rules
            saved_rule = (
                await db.execute(select(GroupRule).where(GroupRule.group_id == group.id))
            ).scalar_one()
            assert saved_rule.content == rules
            queued = [
                item
                for item in bridge_service.read_outbox_items()
                if item.get("group_id") == str(group.id) and item.get("kind") == "send"
            ]
            assert queued and queued[0]["text"] == rules
            for item in queued:
                bridge_service.remove_outbox_item(item)

            # Non-admins must not get the template fallback.
            group2, config2 = await _make_group(db, title="Second Group")
            denied = await handle_text_command(
                db,
                group2,
                "برای من قوانین گروه رو بنویس",
                PlainGateway(),
                context={"is_admin": False},
            )
            assert denied.applied is False
            assert denied.actions == []
            await db.refresh(config2)
            assert not (config2.welcome or {}).get("rules")
            denied_rule = (
                await db.execute(select(GroupRule).where(GroupRule.group_id == group2.id))
            ).scalar_one_or_none()
            assert denied_rule is None

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Agentic planner: tools + admin gating + persistent memory
# ---------------------------------------------------------------------------


def test_agent_executes_rename_and_rules_tools_with_memory(db_factory):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db, title="Marvel Group")
            rename_gateway = FakeToolGateway(
                [
                    CompletionResult(
                        text=None,
                        tool_calls=[
                            {
                                "id": "call_1",
                                "name": "rename_group",
                                "arguments": {"new_title": "Havadaran Manchester United"},
                            }
                        ],
                        provider="fake",
                        model="fake-model",
                    ),
                    CompletionResult(
                        text="نام گروه به «Havadaran Manchester United» تغییر کرد ✅",
                        provider="fake",
                        model="fake-model",
                    ),
                ]
            )
            result = await run_agent(
                db,
                group,
                config,
                rename_gateway,
                "اسم این گروه رو عوض کن و بذار Havadaran Manchester United",
                history=[],
                context={"is_admin": True},
            )
            assert result.applied is True
            assert result.actions == [
                {"action": "edit_title", "title": "Havadaran Manchester United"}
            ]
            await db.refresh(group)
            assert group.title == "Havadaran Manchester United"
            # Second model round must include the assistant tool call + tool result.
            second_round = rename_gateway.calls[1]["messages"]
            assert any(m.get("role") == "tool" and m.get("name") == "rename_group" for m in second_round)
            assert any(m.get("role") == "assistant" and m.get("tool_calls") for m in second_round)

            rules_text = "۱. احترام متقابل\n۲. ممنوعیت تبلیغات\n۳. پرهیز از اسپم"
            rules_gateway = FakeToolGateway(
                [
                    CompletionResult(
                        text=None,
                        tool_calls=[
                            {
                                "id": "call_2",
                                "name": "write_group_rules",
                                "arguments": {"rules": rules_text, "apply_to_about": True},
                            }
                        ],
                        provider="fake",
                        model="fake-model",
                    ),
                    CompletionResult(
                        text="قوانین گروه نوشته و ذخیره شد ✅",
                        provider="fake",
                        model="fake-model",
                    ),
                ]
            )
            rules_result = await run_agent(
                db,
                group,
                config,
                rules_gateway,
                "برای من قوانین گروه رو بنویس",
                history=[],
                context={"is_admin": True},
            )
            assert rules_result.applied is True
            assert all(a.get("action") != "edit_about" for a in rules_result.actions)
            assert all(a.get("action") != "pin_message" for a in rules_result.actions)
            await db.refresh(config)
            assert (config.welcome or {}).get("rules") == rules_text
            saved_rule = (
                await db.execute(select(GroupRule).where(GroupRule.group_id == group.id))
            ).scalar_one()
            assert saved_rule.content == rules_text
            assert saved_rule.status == "pending"
            queued_rules = [
                item
                for item in bridge_service.read_outbox_items()
                if item.get("group_id") == str(group.id) and item.get("kind") == "send"
            ]
            assert queued_rules and queued_rules[0]["text"] == rules_text
            for item in queued_rules:
                bridge_service.remove_outbox_item(item)

            # Persistent memory round-trip.
            await save_history(db, group.id, "u1", "سلام هربی", "سلام! چطور کمکت کنم؟")
            history = await load_history(db, group.id, "u1")
            assert history == [
                {"role": "user", "content": "سلام هربی"},
                {"role": "assistant", "content": "سلام! چطور کمکت کنم؟"},
            ]
            assert await load_history(db, group.id, "someone-else") == []

    asyncio.run(_run())


def test_agent_blocks_management_tools_for_non_admins(db_factory):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db, title="Marvel Group")
            gateway = FakeToolGateway(
                [
                    CompletionResult(
                        text=None,
                        tool_calls=[
                            {
                                "id": "call_1",
                                "name": "rename_group",
                                "arguments": {"new_title": "Hacked"},
                            }
                        ],
                        provider="fake",
                        model="fake-model",
                    ),
                    CompletionResult(
                        text="⛔️ فقط مدیران گروه اجازه اجرای این درخواست را دارند.",
                        provider="fake",
                        model="fake-model",
                    ),
                ]
            )
            result = await run_agent(
                db,
                group,
                config,
                gateway,
                "اسم گروه رو به Hacked تغییر بده",
                history=[],
                context={"is_admin": False},
            )
            assert result.applied is False
            assert result.actions == []
            await db.refresh(group)
            assert group.title == "Marvel Group"
            tool_message = [
                m for m in gateway.calls[1]["messages"] if m.get("role") == "tool"
            ][-1]
            assert "permission_denied" in tool_message["content"]

    asyncio.run(_run())
