"""Tests for Herby's personality (Section 4.3) and «محرک» triggers (Section 4.4).

Offline only: no Ollama/bridge call.  The trigger/personality paths return before
the AI is ever touched, so ``ollama=None`` is safe.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.bot.services import personality as personality_service
from app.bot.services import triggers as triggers_service
from app.bot.services.herby_commands import handle_text_command
from app.models.base import Base
from app.models.group import Group, GroupConfig


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'person.db'}")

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
        title="گروه تست شخصیت",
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


# --- Personality -----------------------------------------------------------


def test_personality_prompt_from_preset():
    text = personality_service.build_personality_prompt(
        {"enabled": True, "preset": "angry"}
    )
    assert "شخصیت" in text
    assert "جدی" in text
    # Disabled -> empty prompt (neutral tone).
    assert personality_service.build_personality_prompt({"enabled": False, "preset": "angry"}) == ""


def test_personality_custom_text_included():
    text = personality_service.build_personality_prompt(
        {"enabled": True, "preset": "friendly", "custom_text": "مثل یک دوست صمیمی"}
    )
    assert "مثل یک دوست صمیمی" in text


def test_parse_personality_command_variants():
    assert personality_service.parse_personality_command("شخصیت هربی: تو شجاع و مهربانی") == {
        "custom_text": "تو شجاع و مهربانی"
    }
    assert personality_service.parse_personality_command("شخصیت هربی رو عصبانی کن") == {
        "preset": "angry"
    }
    assert personality_service.parse_personality_command("شخصیت هربی پیش‌فرض") == {
        "preset": "friendly",
        "custom_text": "",
    }
    # A bare mention is not a change.
    assert personality_service.parse_personality_command("شخصیت هربی خوبه") is None
    assert personality_service.parse_personality_command("سلام چطوری") is None


# --- Triggers --------------------------------------------------------------


def test_triggers_normalize_and_match():
    data = triggers_service.normalize_triggers(
        {
            "enabled": True,
            "items": [
                {"word": "ادپست", "action": "send", "text": "@HoseinChaman"},
                {"word": "hello", "action": "reply", "text": "hi"},
            ],
        }
    )
    assert len(data["items"]) == 2
    hit = triggers_service.match_trigger(data, "بچه‌ها ادپست کنید")
    assert hit and hit["word"] == "ادپست"
    # A Latin trigger only matches on a token boundary (not inside another word).
    assert triggers_service.match_trigger(data, "ohello world") is None
    assert triggers_service.match_trigger(data, "say hello now")["word"] == "hello"
    # A disabled trigger list never fires.
    assert triggers_service.match_trigger({"enabled": False, "items": data["items"]}, "ادپست") is None


def test_persian_normalization_matches_arabic_yeh():
    data = triggers_service.normalize_triggers(
        {"items": [{"word": "سلام", "action": "reply", "text": "علیک سلام"}]}
    )
    # «ي» (Arabic yeh) matches a «ی» trigger word.
    hit = triggers_service.match_trigger(data, "سليم و سلام")
    assert hit is not None


# --- Wiring through handle_text_command ------------------------------------


def test_trigger_fires_in_group(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(
                db,
                feature_settings={
                    "triggers": {
                        "enabled": True,
                        "items": [
                            {"word": "ادپست", "action": "send", "text": "@HoseinChaman", "enabled": True}
                        ],
                    }
                },
            )
            result = await handle_text_command(
                db, group, "ادپست", None, context={"is_admin": True}, actor={"user_id": "a1"}
            )
            assert result.intent == "trigger"
            assert result.applied is True
            assert result.reply == "@HoseinChaman"

    asyncio.run(_run())


def test_personality_command_sets_and_denies(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(db)
            # Admin: succeeds and persists.
            result = await handle_text_command(
                db,
                group,
                "شخصیت هربی: تو استاد باحال گپ هستی",
                None,
                context={"is_admin": True},
                actor={"user_id": "a1"},
            )
            assert result.intent == "set_personality" and result.applied is True
            from app.models.group import GroupConfig as _GC
            from sqlalchemy import select

            conf = (
                await db.execute(select(_GC).where(_GC.group_id == group.id))
            ).scalar_one()
            assert conf.feature_settings["personality"]["custom_text"] == "تو استاد باحال گپ هستی"
            # Non-admin: refused, nothing changes.
            result2 = await handle_text_command(
                db,
                group,
                "شخصیت هربی: هک شدی",
                None,
                context={"is_admin": False},
                actor={"user_id": "a2"},
            )
            assert result2.intent == "set_personality" and result2.applied is False
            await db.refresh(conf)
            assert conf.feature_settings["personality"]["custom_text"] == "تو استاد باحال گپ هستی"

    asyncio.run(_run())
