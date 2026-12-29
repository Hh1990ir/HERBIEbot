"""Tests for Herby's self-protection guard (admins cannot harm the bot by chat).

With ``self_protect`` on (the default), a command that would kick / ban / mute /
demote Herby's own account is refused honestly.  The guard does not (and cannot)
stop a real Eitaa admin from removing the account at the platform level.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.bot.handlers.natural import parse_natural
from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services import herby_commands
from app.bot.services.herby_commands import handle_text_command
from app.models.base import Base
from app.models.group import Group, GroupConfig


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'selfprotect.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


@pytest.fixture(autouse=True)
def fake_bridge_identity(monkeypatch):
    monkeypatch.setattr(
        bridge_service,
        "read_bridge_state",
        lambda: {"self": {"id": "79920367", "username": "herby_acct", "name": "HERBY"}},
    )


async def _make_group(db: AsyncSession, ai_config=None) -> Group:
    group = Group(
        id=str(uuid.uuid4()),
        telegram_id=f"-100{uuid.uuid4().int % 10**9}",
        title="گروه تست محافظت",
        type="supergroup",
        bot_is_admin=True,
    )
    db.add(group)
    await db.flush()
    db.add(
        GroupConfig(
            group_id=group.id,
            locks={"_group_profile": "open"},
            feature_settings={},
            ai_config=ai_config if ai_config is not None else {"enabled": True},
        )
    )
    await db.commit()
    return group


def test_self_protect_identifiers():
    assert herby_commands._looks_like_herby("هربی") is True
    assert herby_commands._looks_like_herby("@herby_acct") is True
    assert herby_commands._looks_like_herby("79920367") is True
    assert herby_commands._looks_like_herby("@someone_else") is False


def test_self_protect_blocks_self_harm_commands(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(db)
            for text, intent in [
                ("اخراج هربی", "kick_user"),
                ("سکوت هربی", "mute_user"),
                ("بن هربی", "ban_user"),
            ]:
                result = await handle_text_command(
                    db, group, text, None, context={"is_admin": True}, actor={"user_id": "a1"}
                )
                assert result.intent == intent, text
                assert result.applied is False
                assert result.detail.get("self_protect") is True
                assert "محافظت" in result.reply

    asyncio.run(_run())


def test_self_protect_respects_toggle_off(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(db, ai_config={"enabled": True, "self_protect": False})
            result = await handle_text_command(
                db, group, "اخراج هربی", None, context={"is_admin": True}, actor={"user_id": "a1"}
            )
            assert result.intent == "kick_user"
            assert not result.detail.get("self_protect")

    asyncio.run(_run())


def test_self_protect_allows_other_targets(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(db)
            result = await handle_text_command(
                db,
                group,
                "اخراج @someone_else",
                None,
                context={"is_admin": True},
                actor={"user_id": "a1"},
            )
            assert result.intent == "kick_user"
            assert not result.detail.get("self_protect")

    asyncio.run(_run())


def test_self_protect_blocks_reply_to_bot_without_named_target(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(db)
            result = await handle_text_command(
                db,
                group,
                "اخراج",
                None,
                context={"is_admin": True, "reply_to_is_bot": True},
                actor={"user_id": "a1"},
            )
            assert result.intent == "kick_user"
            assert result.detail.get("self_protect") is True

    asyncio.run(_run())
