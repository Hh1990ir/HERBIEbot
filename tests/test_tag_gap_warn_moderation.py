"""Tests for the PV tag-gap question, warning-ceiling auto-removal and the
platform ban/restriction list sync.  No live Eitaa/bridge call is made."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services import moderation_sync, pv_downloader
from app.bot.services.herby_commands import handle_text_command
from app.models.base import Base
from app.models.group import Group, GroupConfig
from app.models.member import Member
from app.models.moderation import Ban, Restriction


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'warn.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


async def _make_group(db: AsyncSession, *, security=None) -> Group:
    group = Group(
        id=str(uuid.uuid4()),
        telegram_id=f"-100{uuid.uuid4().int % 10**9}",
        title="گروه تست اخطار",
        type="supergroup",
        bot_is_admin=True,
    )
    db.add(group)
    await db.flush()
    db.add(
        GroupConfig(
            group_id=group.id,
            locks={"_group_profile": "open"},
            feature_settings={"security": security or {"warn_limit": 1, "warn_action": "ban"}},
        )
    )
    await db.commit()
    return group


# --- tag gap ----------------------------------------------------------------


def test_tag_gap_resolution_and_caption():
    from app.bot.services import private_chat as pv

    assert pv._resolve_blank_lines("۰") == 0
    assert pv._resolve_blank_lines("۲") == 2
    assert pv._resolve_blank_lines("بدون") == 0
    assert pv._resolve_blank_lines("دو خط") == 2
    assert pv._resolve_blank_lines("۹") is None
    assert pv._resolve_blank_lines("salam") is None

    # gap = blank lines + 1; the tag always sits under the caption.
    assert pv_downloader.compose_caption("cap", "tag", gap=1) == "cap\ntag"
    assert pv_downloader.compose_caption("cap", "tag", gap=2) == "cap\n\ntag"
    assert pv_downloader.compose_caption("cap", "tag", gap=4) == "cap\n\n\n\ntag"


# --- warning ceiling auto-removal ------------------------------------------


def test_warn_limit_reached_auto_bans(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(db, security={"warn_limit": 1, "warn_action": "ban"})
            result = await handle_text_command(
                db, group, "اخطار @spammer", None,
                context={"is_admin": True}, actor={"user_id": "a1"},
            )
            assert result.intent == "warn_user"
            assert any(a.get("action") == "ban_user" for a in (result.actions or []))
            bans = (await db.execute(select(Ban).where(Ban.group_id == group.id))).scalars().all()
            assert bans and bans[0].user_id == "@spammer"

    asyncio.run(_run())


def test_warn_limit_reached_auto_kicks(db_factory):
    async def _run():
        async with db_factory() as db:
            group = await _make_group(db, security={"warn_limit": 1, "warn_action": "kick"})
            result = await handle_text_command(
                db, group, "اخطار @noisy", None,
                context={"is_admin": True}, actor={"user_id": "a1"},
            )
            assert any(a.get("action") == "kick_user" for a in (result.actions or []))
            bans = (await db.execute(select(Ban).where(Ban.group_id == group.id))).scalars().all()
            assert not bans

    asyncio.run(_run())


# --- platform ban/restriction sync -----------------------------------------


def test_moderation_sync_adds_and_lifts(db_factory, monkeypatch):
    group_id = str(uuid.uuid4())

    async def _run():
        async with db_factory() as db:
            group = Group(
                id=group_id, telegram_id="-100999", title="g", type="supergroup", bot_is_admin=True
            )
            db.add(group)
            db.add(GroupConfig(group_id=group_id, feature_settings={}))
            await db.commit()

            gstate = {
                "self_is_admin": True,
                "moderation_lists": {
                    "ok": True,
                    "banned": [{"id": "111", "username": "bad"}],
                    "restricted": [{"id": "222", "username": "loud"}],
                },
            }
            stats = await moderation_sync.sync_group_moderation_lists(db, group_id, gstate)
            await db.commit()
            assert stats["added_bans"] == 1
            assert stats["added_restrictions"] == 1

            bans = (await db.execute(select(Ban).where(Ban.group_id == group_id))).scalars().all()
            assert [b.user_id for b in bans] == ["111"]
            res = (await db.execute(select(Restriction).where(Restriction.group_id == group_id))).scalars().all()
            assert [r.user_id for r in res] == ["222"]
            member = (
                await db.execute(select(Member).where(Member.group_id == group_id, Member.user_id == "111"))
            ).scalars().first()
            assert member.status == "banned"

            # Platform list now empty -> the sync-add ban is lifted.
            gstate["moderation_lists"] = {"ok": True, "banned": [], "restricted": []}
            stats2 = await moderation_sync.sync_group_moderation_lists(db, group_id, gstate)
            await db.commit()
            assert stats2["lifted_bans"] == 1
            assert stats2["lifted_restrictions"] == 1
            bans2 = (await db.execute(select(Ban).where(Ban.group_id == group_id))).scalars().all()
            assert bans2[0].unbanned_at is not None

            # A failed read never clears the list.
            gstate["moderation_lists"] = {"ok": False, "banned": [], "restricted": []}
            await moderation_sync.sync_group_moderation_lists(db, group_id, gstate)
            assert (await db.execute(select(Ban).where(Ban.unbanned_at.is_(None)))).scalars().all() == []

    asyncio.run(_run())


def test_moderation_sync_reads_bridge_state(db_factory, monkeypatch):
    group_id = str(uuid.uuid4())
    monkeypatch.setattr(
        bridge_service,
        "read_bridge_state",
        lambda: {
            "groups": {
                group_id: {
                    "self_is_admin": True,
                    "moderation_lists": {"ok": True, "banned": [{"id": "333"}], "restricted": []},
                    "admins": {
                        "ok": True,
                        "ids": ["777"],
                        "roles": {"777": "creator"},
                    },
                }
            }
        },
    )

    async def _run():
        async with db_factory() as db:
            db.add(Group(id=group_id, telegram_id="-100777", title="g", type="supergroup", bot_is_admin=True))
            db.add(GroupConfig(group_id=group_id, feature_settings={}))
            await db.commit()
            totals = await moderation_sync.sync_bridge_moderation_lists(db)
            assert totals["groups"] == 1
            assert totals["added_bans"] == 1
            # The admin list is synced from the same bridge state too.
            assert totals["added_admins"] == 1

    asyncio.run(_run())


def test_moderation_sync_admins_full_match(db_factory, monkeypatch):
    """Herby's admin list is matched to the platform's (full match).

    Platform admins are confirmed/promoted (creator -> OWNER, admin -> ADMIN) and
    a Herby admin who is no longer an admin on the platform is demoted.  An
    empty/failed read never wipes the list.
    """
    group_id = str(uuid.uuid4())

    async def _run():
        async with db_factory() as db:
            db.add(Group(id=group_id, telegram_id="-100888", title="g", type="supergroup", bot_is_admin=True))
            db.add(GroupConfig(group_id=group_id, feature_settings={}))
            db.add(Member(group_id=group_id, user_id="stale_admin", herby_role="ADMIN"))
            db.add(Member(group_id=group_id, user_id="keep_admin", herby_role="ADMIN"))
            await db.commit()

            gstate = {
                "self_is_admin": True,
                "admins": {
                    "ok": True,
                    "ids": ["keep_admin", "new_admin", "creator_id"],
                    "roles": {
                        "keep_admin": "admin",
                        "new_admin": "admin",
                        "creator_id": "creator",
                    },
                },
            }
            stats = await moderation_sync.sync_group_admins(db, group_id, gstate)
            await db.commit()
            assert stats["added_admins"] == 2  # new_admin + creator
            assert stats["demoted_admins"] == 1  # stale_admin

            members = {
                m.user_id: m
                for m in (
                    await db.execute(select(Member).where(Member.group_id == group_id))
                ).scalars().all()
            }
            assert members["keep_admin"].herby_role == "ADMIN"
            assert members["new_admin"].herby_role == "ADMIN"
            assert members["creator_id"].herby_role == "OWNER"
            assert members["stale_admin"].herby_role == "REGULAR_MEMBER"
            assert members["stale_admin"].is_telegram_admin is False

            # An empty/failed read never wipes the admin list.
            gstate["admins"] = {"ok": False, "ids": [], "roles": {}}
            stats2 = await moderation_sync.sync_group_admins(db, group_id, gstate)
            await db.commit()
            assert stats2["added_admins"] == 0 and stats2["demoted_admins"] == 0
            members2 = {
                m.user_id: m
                for m in (
                    await db.execute(select(Member).where(Member.group_id == group_id))
                ).scalars().all()
            }
            assert members2["keep_admin"].herby_role == "ADMIN"

    asyncio.run(_run())
