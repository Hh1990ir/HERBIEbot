"""In-chat «محرک» trigger management + filter/cleanup word management.

Offline only: no Ollama/bridge/network call.  Both features are parsed directly
from the message text and handled before the AI fallback, so ``ollama=None`` is
safe.  The cleanup-word commands operate on the same ``word_filters`` list as the
dashboard curse-words feature and «پاک‌سازی کلمه» (category ``insult`` / delete).
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.bot.services import security as security_service
from app.bot.services import triggers as triggers_service
from app.bot.services.herby_commands import handle_text_command
from app.models.base import Base
from app.models.group import Group, GroupConfig
from app.models.wordfilter import WordFilter


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'trgw.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


async def _make_group(db: AsyncSession, feature_settings=None) -> Group:
    group = Group(
        id=str(uuid.uuid4()),
        telegram_id=f"-100{uuid.uuid4().int % 10**9}",
        title="گروه تست",
        type="supergroup",
        bot_is_admin=True,
    )
    db.add(group)
    await db.flush()
    db.add(
        GroupConfig(
            group_id=group.id,
            locks={"_group_profile": "open"},
            feature_settings=feature_settings or {},
            ai_config={"enabled": True},
        )
    )
    await db.commit()
    return group


# --- Trigger command parser ------------------------------------------------


def test_parse_trigger_command_variants():
    assert triggers_service.parse_trigger_command("محرک‌ها") == {"op": "list"}
    assert triggers_service.parse_trigger_command("لیست محرک‌ها") == {"op": "list"}
    assert triggers_service.parse_trigger_command("محرک ادپست = سلام @HoseinChaman") == {
        "op": "add",
        "word": "ادپست",
        "text": "سلام @HoseinChaman",
        "action": "reply",
    }
    assert triggers_service.parse_trigger_command("محرک اضافه کن: ادپست = سلام") == {
        "op": "add",
        "word": "ادپست",
        "text": "سلام",
        "action": "reply",
    }
    assert triggers_service.parse_trigger_command("حذف محرک ادپست") == {
        "op": "remove",
        "word": "ادپست",
    }
    assert triggers_service.parse_trigger_command("حذف همه محرک‌ها") == {"op": "clear"}
    assert triggers_service.parse_trigger_command("پاکسازی محرک‌ها") == {"op": "clear"}


def test_parse_trigger_command_non_matches():
    # Ordinary chat / unrelated filter commands are never treated as triggers.
    assert triggers_service.parse_trigger_command("سلام چطوری") is None
    assert triggers_service.parse_trigger_command("محرک") is None  # bare, ambiguous
    assert triggers_service.parse_trigger_command("لیست فیلتر") is None
    assert triggers_service.parse_trigger_command("") is None


# --- Cleanup-word command parser -------------------------------------------


def test_parse_cleanup_word_command_variants():
    assert security_service.parse_cleanup_word_command("کلمات فیلتر") == {"op": "list"}
    assert security_service.parse_cleanup_word_command("لیست کلمات فیلتر") == {"op": "list"}
    assert security_service.parse_cleanup_word_command("لیست کلمات پاکسازی") == {"op": "list"}
    assert security_service.parse_cleanup_word_command("کلمه فیلتر تبلیغات") == {
        "op": "add",
        "word": "تبلیغات",
    }
    assert security_service.parse_cleanup_word_command("اضافه کردن کلمه فیلتر لینک") == {
        "op": "add",
        "word": "لینک",
    }
    assert security_service.parse_cleanup_word_command("حذف کلمه فیلتر تبلیغات") == {
        "op": "remove",
        "word": "تبلیغات",
    }


def test_parse_cleanup_word_command_no_collision():
    # Existing general-filter phrases must NOT be captured by the cleanup parser.
    assert security_service.parse_cleanup_word_command("لیست فیلتر") is None
    assert security_service.parse_cleanup_word_command("پاکسازی فیلترها") is None
    assert security_service.parse_cleanup_word_command("فیلتر کردن تبلیغات") is None
    assert security_service.parse_cleanup_word_command("سلام") is None
    # A sentence that merely contains «کلمه»/«فیلتر» is not a command.
    assert security_service.parse_cleanup_word_command("این کلمه رو فیلتر کن") is None


# --- Wiring: triggers through handle_text_command --------------------------


def test_admin_adds_lists_and_removes_trigger(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(db)
            # Admin adds a trigger.
            res = await handle_text_command(
                db, group, "محرک ادپست = سلام @HoseinChaman", None,
                context={"is_admin": True}, actor={"user_id": "a1"},
            )
            assert res.intent == "trigger_manage" and res.applied is True
            # It persists in feature_settings["triggers"].
            conf = (
                await db.execute(select(GroupConfig).where(GroupConfig.group_id == group.id))
            ).scalar_one()
            items = conf.feature_settings["triggers"]["items"]
            assert any(i["word"] == "ادپست" for i in items)
            # Admin lists triggers.
            res2 = await handle_text_command(
                db, group, "لیست محرک‌ها", None,
                context={"is_admin": True}, actor={"user_id": "a1"},
            )
            assert res2.intent == "trigger_manage" and "ادپست" in res2.reply
            # Admin removes it.
            res3 = await handle_text_command(
                db, group, "حذف محرک ادپست", None,
                context={"is_admin": True}, actor={"user_id": "a1"},
            )
            assert res3.applied is True
            await db.refresh(conf)
            assert not any(i["word"] == "ادپست" for i in conf.feature_settings["triggers"]["items"])

    asyncio.run(_run())


def test_non_admin_cannot_manage_trigger(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(db)
            res = await handle_text_command(
                db, group, "محرک ادپست = هک", None,
                context={"is_admin": False}, actor={"user_id": "a2"},
            )
            assert res.intent == "trigger_manage" and res.applied is False
            conf = (
                await db.execute(select(GroupConfig).where(GroupConfig.group_id == group.id))
            ).scalar_one()
            assert not conf.feature_settings.get("triggers", {}).get("items")

    asyncio.run(_run())


def test_trigger_management_not_intercepted_by_existing_trigger(db_factory):
    # An existing trigger word must not swallow an admin's management command that
    # happens to contain that word (management is parsed before trigger matching).
    async def _run():
        async with db_factory() as db:
            group = await _make_group(
                db,
                feature_settings={
                    "triggers": {
                        "enabled": True,
                        "items": [{"word": "سلام", "action": "reply", "text": "علیک", "enabled": True}],
                    }
                },
            )
            res = await handle_text_command(
                db, group, "محرک ادپست = سلام", None,
                context={"is_admin": True}, actor={"user_id": "a1"},
            )
            # Treated as trigger management (add), NOT as firing the «سلام» trigger.
            assert res.intent == "trigger_manage" and res.applied is True

    asyncio.run(_run())


# --- Wiring: cleanup words through handle_text_command ---------------------


def test_admin_adds_lists_and_removes_cleanup_word(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(db)
            # Admin adds a cleanup word.
            res = await handle_text_command(
                db, group, "کلمه فیلتر تبلیغات", None,
                context={"is_admin": True}, actor={"user_id": "a1"},
            )
            assert res.intent == "cleanup_word_manage" and res.applied is True
            # It lands in the curse/cleanup list (category insult / action delete),
            # so «پاک‌سازی کلمه» and auto-filtering pick it up.
            rows = (
                await db.execute(select(WordFilter).where(WordFilter.group_id == group.id))
            ).scalars().all()
            assert len(rows) == 1
            assert rows[0].pattern == "تبلیغات"
            assert rows[0].action == "delete"
            assert security_service.normalize_category(rows[0].category) == security_service.CURSE_FILTER_CATEGORY
            # It is returned by get_curse_filters (enabled delete/insult).
            curse = await security_service.get_curse_filters(db, group.id)
            assert any(f.pattern == "تبلیغات" for f in curse)
            # Admin lists cleanup words.
            res2 = await handle_text_command(
                db, group, "لیست کلمات فیلتر", None,
                context={"is_admin": True}, actor={"user_id": "a1"},
            )
            assert res2.intent == "cleanup_word_manage" and "تبلیغات" in res2.reply
            # Duplicate is reported, not added twice.
            res3 = await handle_text_command(
                db, group, "کلمه فیلتر تبلیغات", None,
                context={"is_admin": True}, actor={"user_id": "a1"},
            )
            assert res3.applied is False
            rows2 = (
                await db.execute(select(WordFilter).where(WordFilter.group_id == group.id))
            ).scalars().all()
            assert len(rows2) == 1
            # Admin removes it.
            res4 = await handle_text_command(
                db, group, "حذف کلمه فیلتر تبلیغات", None,
                context={"is_admin": True}, actor={"user_id": "a1"},
            )
            assert res4.applied is True
            rows3 = (
                await db.execute(select(WordFilter).where(WordFilter.group_id == group.id))
            ).scalars().all()
            assert len(rows3) == 0

    asyncio.run(_run())


def test_non_admin_cannot_manage_cleanup_word(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(db)
            res = await handle_text_command(
                db, group, "کلمه فیلتر هرز", None,
                context={"is_admin": False}, actor={"user_id": "a2"},
            )
            assert res.intent == "cleanup_word_manage" and res.applied is False
            rows = (
                await db.execute(select(WordFilter).where(WordFilter.group_id == group.id))
            ).scalars().all()
            assert len(rows) == 0

    asyncio.run(_run())