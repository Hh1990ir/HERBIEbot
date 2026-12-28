"""Tests for dashboard-managed curse words and «پاک‌سازی کلمه» cleanup."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.bot.handlers.natural import parse_natural
from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services import security as security_service
from app.bot.services.herby_commands import handle_text_command
from app.main import app
from app.models.base import Base
from app.models.group import Group, GroupConfig
from app.models.message import MessageStat
from app.models.wordfilter import WordFilter


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'curse.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


async def _make_group(db: AsyncSession) -> Group:
    group = Group(
        id=str(uuid.uuid4()),
        telegram_id=f"-100{uuid.uuid4().int % 10**9}",
        title="گروه تست کلمات زشت",
        type="supergroup",
        bot_is_admin=True,
    )
    db.add(group)
    await db.flush()
    db.add(GroupConfig(group_id=group.id, locks={"_group_profile": "open"}, welcome={}, feature_settings={}))
    await db.commit()
    return group


def _clear_outbox():
    for item in bridge_service.read_outbox_items():
        bridge_service.remove_outbox_item(item)


def test_cleanup_curse_word_parsing_variants():
    for text in [
        "پاک‌سازی کلمه",
        "پاکسازی کلمه",
        "پاک‌سازی کلمات",
        "پاک کردن کلمه",
        "پاک‌سازی کلمه کن",
        "پاک‌سازی کلمات زشت",
        "حذف فحش‌ها",
        "پاکسازی واژه‌ها",
    ]:
        assert parse_natural(text).intent == "cleanup_curse_words", text
    assert parse_natural("پاک‌سازی تبلیغات تایید").intent == "cleanup_messages"


def test_curse_word_crud_automatic_enforcement_and_cleanup(db_factory):
    async def _run():
        _clear_outbox()
        async with db_factory() as db:
            group = await _make_group(db)

            # Dashboard path creates filters with category=insult and action=delete.
            flt = await security_service.create_filter(
                db,
                group,
                "کلمه‌زشت",
                action="delete",
                pattern_type="word",
                category=security_service.CURSE_FILTER_CATEGORY,
                case_insensitive=True,
                persian_normalized=True,
                enabled=True,
                commit=True,
            )
            assert flt.category == "insult" and flt.action == "delete"
            listed = await security_service.list_filters(db, group.id)
            assert [f.id for f in listed] == [flt.id]

            # Automatic inbound matching returns the delete action.
            hit = await security_service.match_filters(
                db, group.id, "این پیام شامل کلمه‌زشت است"
            )
            assert hit is not None and hit["action"] == "delete"
            assert hit["category"] == "insult"

            # Store bounded inbound messages (as group_chat does for every message).
            now = security_service._now()
            for mid, body in [
                (901, "پیام بد شامل کلمه‌زشت"),
                (902, "پیام سالم"),
                (903, "کلمه‌زشت دوباره"),
            ]:
                db.add(
                    MessageStat(
                        group_id=group.id,
                        user_id="7001",
                        message_id=mid,
                        message_type="text",
                        date=now,
                    )
                )
                await security_service.record_inbound_message(
                    db,
                    group.id,
                    message_id=mid,
                    text=body,
                    user_id="7001",
                    occurred_at=now,
                )
            await db.commit()
            assert len(await security_service.list_inbound_messages(db, group.id)) == 3

            # The group command handler queues one full-history cleanup action
            # through the bridge and reports honest pending counts.
            result = await handle_text_command(
                db, group, "پاک‌سازی کلمه", None, context={"is_admin": True}, actor={"user_id": "admin-1"}
            )
            assert result.intent == "cleanup_curse_words"
            assert result.applied is True
            detail = result.detail
            assert detail["status"] == "pending_bridge"
            assert detail["full_history"] is True
            assert detail["filters_count"] == 1
            assert detail["words_count"] == 1
            assert detail["queued_not_delivered"] is True
            assert "کل تاریخچه" in result.reply
            assert "صف پل ایتا" in result.reply

            outbox = [i for i in bridge_service.read_outbox_items() if i.get("group_id") == group.id]
            assert len(outbox) == 1
            action = outbox[0]["action"]
            assert action["action"] == "cleanup_curse_words"
            assert action["words"] == ["کلمه‌زشت"]
            assert action["filters"][0]["pattern"] == "کلمه‌زشت"
            assert action["filters"][0]["pattern_type"] == "word"
            assert len(action["filters"]) == 1

            # In bridge mode the action is executed synchronously by the bridge
            # and no duplicate outbox item is queued.
            for item in outbox:
                bridge_service.remove_outbox_item(item)
            bridge_result = await handle_text_command(
                db,
                group,
                "پاک‌سازی کلمه",
                None,
                context={"is_admin": True, "bridge": True},
                actor={"user_id": "admin-1"},
            )
            assert bridge_result.intent == "cleanup_curse_words"
            assert bridge_result.applied is True
            assert bridge_result.reply == ""
            assert bridge_result.detail["status"] == "bridge_action"
            assert bridge_result.detail["full_history"] is True
            assert bridge_result.actions[0]["action"] == "cleanup_curse_words"
            assert bridge_result.actions[0]["words"] == ["کلمه‌زشت"]
            assert not [i for i in bridge_service.read_outbox_items() if i.get("group_id") == group.id]
            _clear_outbox()

    asyncio.run(_run())


def test_curse_cleanup_admin_gate_and_empty_list(db_factory):
    async def _run():
        _clear_outbox()
        async with db_factory() as db:
            group = await _make_group(db)
            denied = await handle_text_command(
                db, group, "پاک‌سازی کلمه", None, context={"is_admin": False}
            )
            assert denied.intent == "cleanup_curse_words"
            assert denied.applied is False
            assert denied.detail.get("error") == "permission_denied"

            empty = await handle_text_command(
                db, group, "پاک‌سازی کلمه", None, context={"is_admin": True}, actor={"user_id": "admin-1"}
            )
            assert empty.intent == "cleanup_curse_words"
            assert empty.detail.get("status") == "no_filters"
            assert empty.applied is False
            assert not [i for i in bridge_service.read_outbox_items() if i.get("group_id") == group.id]
    asyncio.run(_run())


def test_dashboard_curse_word_api_crud():
    _clear_outbox()
    chat_id = f"@herby_curse_{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        login = client.post("/dashboard/login", data={"secret": "test-secret"}, follow_redirects=False)
        assert login.status_code == 303
        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه تست کلمات زشت", "bot_is_admin": True},
        )
        assert created.status_code == 200, created.text
        group_id = created.json()["id"]

        resp = client.post(
            f"/api/groups/{group_id}/curse-words",
            json={"words": ["کلمه زشت", "کلمه زشت", "فحش رکیک\nعبارت مستهجن"]},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["count"] == 3
        assert len(data["skipped"]) == 1
        words = {w["pattern"]: w for w in data["words"]}
        assert set(words) == {"کلمه زشت", "فحش رکیک", "عبارت مستهجن"}
        assert all(w["action"] == "delete" and w["category"] == "insult" for w in words.values())

        listed = client.get(f"/api/groups/{group_id}/curse-words")
        assert listed.status_code == 200
        assert listed.json()["count"] == 3

        # Generic filters endpoint persists category and action too.
        add_filter = client.post(
            f"/api/groups/{group_id}/filters",
            json={"pattern": "تبلیغ", "pattern_type": "word", "action": "delete", "category": "ads"},
        )
        assert add_filter.status_code == 200, add_filter.text
        assert add_filter.json()["category"] == "ads"

        # Security overview must serialize existing filters (regression is_enabled bug).
        security = client.get(f"/api/groups/{group_id}/security")
        assert security.status_code == 200, security.text

        cleanup = client.post(f"/api/groups/{group_id}/curse-words/cleanup", json={})
        assert cleanup.status_code == 200, cleanup.text
        cleanup_data = cleanup.json()
        assert cleanup_data["report"]["status"] == "pending_bridge"
        assert cleanup_data["report"]["detail"]["full_history"] is True
        assert cleanup_data["report"]["detail"]["filters_count"] == 3
        assert cleanup_data["note"]

        word_id = words["فحش رکیک"]["id"]
        deleted = client.delete(f"/api/groups/{group_id}/curse-words/{word_id}")
        assert deleted.status_code == 200
        assert client.get(f"/api/groups/{group_id}/curse-words").json()["count"] == 2

        # Ensure non-insult filter is not removable through curse-word endpoint.
        non_insult = add_filter.json()["id"]
        wrong = client.delete(f"/api/groups/{group_id}/curse-words/{non_insult}")
        assert wrong.status_code == 400

    _clear_outbox()


def test_purge_exact_amount_parsing_handler_and_security_action(db_factory):
    assert parse_natural("پاک‌سازی 150").intent == "purge_messages"
    assert parse_natural("پاک‌سازی 150").amount == 150
    assert parse_natural("پاک‌سازی ۱۲۰۰ پیام").amount == 1200
    assert parse_natural("حذف 250").amount == 250

    async def _run():
        _clear_outbox()
        async with db_factory() as db:
            group = await _make_group(db)

            bridge_res = await handle_text_command(
                db,
                group,
                "پاک‌سازی 150",
                None,
                context={"is_admin": True, "bridge": True},
                actor={"user_id": "admin-1"},
            )
            assert bridge_res.intent == "purge_messages"
            assert bridge_res.applied is True
            assert bridge_res.reply == ""
            assert bridge_res.actions == [{"action": "purge_messages", "amount": 150}]
            assert bridge_res.detail["status"] == "bridge_action"
            assert not [i for i in bridge_service.read_outbox_items() if i.get("group_id") == group.id]

            normal = await handle_text_command(
                db,
                group,
                "پاک‌سازی 250",
                None,
                context={"is_admin": True},
                actor={"user_id": "admin-1"},
            )
            assert normal.actions == [{"action": "purge_messages", "amount": 250}]
            assert "۲۵۰" in normal.reply

            # Security cleanup no longer clamps the requested exact amount to 100.
            report = await security_service.cleanup_messages(
                db,
                group,
                category="all",
                amount=250,
                confirm=True,
                actor_user_id="admin-1",
                commit=True,
            )
            assert report.status == "pending_bridge"
            outbox = [i for i in bridge_service.read_outbox_items() if i.get("group_id") == group.id]
            assert outbox
            assert outbox[-1]["action"] == {"action": "purge_messages", "amount": 250}
            _clear_outbox()

    asyncio.run(_run())


def test_bridge_script_full_history_actions():
    from pathlib import Path

    source = Path("scripts/eitaa_bridge.py").read_text(encoding="utf-8")
    assert "bridge.allHistoryMids" in source
    assert "name === 'cleanup_curse_words'" in source
    assert "bridge.matchCurseText" in source
    assert "deleted_count" in source
    assert "scanned" in source
    assert "Math.min(100, Number(a.amount" not in source
    assert "Math.min(100, amount + 15)" not in source
