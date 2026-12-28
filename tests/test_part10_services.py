"""Offline service-level tests for Part 10 scheduler/security/calendar/welcome.

No network, no live Eitaa session, no live provider calls.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.bot.services import calendar_service
from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services import memory as memory_service
from app.bot.services import scheduler as scheduler_service
from app.bot.services import security as security_service
from app.bot.services import welcome as welcome_service
from app.core.operations import record_operation
from app.models.base import Base
from app.models.features import ActivityLog, ErrorLog, GroupMemory, ScheduledAction
from app.models.group import Group, GroupConfig
from app.models.member import Member
from app.models.message import MessageStat
from app.models.moderation import ModerationLog, Restriction
from app.models.part10 import CleanupReport, ServiceCache


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'part10_services.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


async def _make_group(db: AsyncSession, locks=None, feature_settings=None):
    group = Group(
        id=str(uuid.uuid4()),
        telegram_id=f"-100{uuid.uuid4().int % 10**9}",
        title="گروه سرویس پارت ۱۰",
        type="supergroup",
        bot_is_admin=True,
    )
    db.add(group)
    await db.flush()
    config = GroupConfig(
        group_id=group.id,
        locks=dict(locks or {"_group_profile": "open"}),
        welcome={},
        feature_settings=dict(feature_settings or {}),
    )
    db.add(config)
    await db.commit()
    return group, config


def test_scheduler_locks_restrictions_and_retention(db_factory, tmp_path, monkeypatch):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db)
            now = datetime(2026, 12, 26, 20, 0, tzinfo=timezone.utc)

            # Due daily lock_all -> locks persisted + sync_locks queued (not delivered).
            lock_row = await scheduler_service.schedule_action(
                db,
                group.id,
                "lock_all",
                run_at=now - timedelta(minutes=5),
                timezone_name="Asia/Tehran",
                recurrence="daily",
                created_by="tester",
            )
            await db.commit()
            stats = await scheduler_service.process_due_actions(db, now=now)
            await db.commit()
            assert stats["claimed"] == 1
            assert stats["success"] == 1
            assert stats["scheduled_next"] == 1
            await db.refresh(config)
            from app.bot.services.locks import group_profile_from_locks, LOCK_KEYS

            assert group_profile_from_locks(config.locks) == "locked"
            await db.refresh(lock_row)
            assert lock_row.status == "pending"
            next_run = lock_row.run_at
            if next_run.tzinfo is None:
                next_run = next_run.replace(tzinfo=timezone.utc)
            assert next_run > now
            assert lock_row.recurrence == "daily"
            outbox = [
                item for item in bridge_service.read_outbox_items()
                if item.get("group_id") == group.id
            ]
            assert outbox
            locked_action = outbox[0]["action"]
            assert locked_action["action"] == "sync_locks"
            assert locked_action["locks"]["_group_profile"] == "locked"
            assert locked_action.get("keys")
            for item in outbox:
                bridge_service.remove_outbox_item(item)

            # Due unlock_all restores open profile (4 open permissions, 36 lock keys).
            unlock_row = await scheduler_service.schedule_action(
                db,
                group.id,
                "unlock_all",
                run_at=now - timedelta(minutes=1),
                timezone_name="Asia/Tehran",
                recurrence="once",
            )
            await db.commit()
            stats2 = await scheduler_service.process_due_actions(db, now=now)
            await db.commit()
            assert stats2["success"] == 1
            await db.refresh(config)
            assert group_profile_from_locks(config.locks) == "open"
            assert set(LOCK_KEYS).issubset(set(config.locks.keys()))
            await db.refresh(unlock_row)
            assert unlock_row.status == "done"
            for item in bridge_service.read_outbox_items():
                if item.get("group_id") == group.id:
                    bridge_service.remove_outbox_item(item)

            # Expired mute/restriction is lifted while the member row is reset.
            member = Member(
                group_id=group.id,
                user_id="7001",
                first_name="علی",
                is_restricted=True,
                restriction_until=now - timedelta(minutes=1),
            )
            db.add(member)
            db.add(
                Restriction(
                    group_id=group.id,
                    user_id="7001",
                    restriction_type="mute",
                    until_date=now - timedelta(minutes=1),
                    created_by="admin-1",
                )
            )
            await db.commit()
            lifted = await scheduler_service.lift_expired_restrictions(
                db, group_id=group.id, now=now, commit=True
            )
            assert lifted == 1
            await db.refresh(member)
            assert member.is_restricted is False
            assert member.restriction_until is None
            restriction = (
                await db.execute(select(Restriction).where(Restriction.group_id == group.id))
            ).scalar_one()
            assert restriction.lifted_at is not None

            # Retention removes old rows but keeps recent rows.
            old_time = now - timedelta(days=400)
            db.add(
                ActivityLog(
                    group_id=group.id,
                    action="old.op",
                    source="test",
                    feature="test",
                    status="success",
                    created_at=old_time,
                )
            )
            db.add(
                ActivityLog(
                    group_id=group.id,
                    action="new.op",
                    source="test",
                    feature="test",
                    status="success",
                    created_at=now,
                )
            )
            db.add(
                ErrorLog(
                    source="test",
                    message="old error",
                    created_at=old_time,
                )
            )
            db.add(
                ServiceCache(
                    namespace="test",
                    cache_key="old",
                    provider="test",
                    payload={},
                    created_at=old_time,
                    expires_at=old_time,
                )
            )
            await db.commit()
            removed = await scheduler_service.cleanup_retention(db, now=now)
            await db.commit()
            assert removed["activity_logs"] >= 1
            assert removed["error_logs"] >= 1
            assert removed["service_cache"] >= 1
            remaining_actions = list(
                (await db.execute(
                    select(ActivityLog).where(ActivityLog.group_id == group.id)
                )).scalars().all()
            )
            assert any(row.action == "new.op" for row in remaining_actions)
            assert all(row.action != "old.op" for row in remaining_actions)

    asyncio.run(_run())


def test_security_cleanup_confirm_memory_rejection_and_filters(db_factory):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db)
            now = datetime.now(timezone.utc)
            db.add(
                MessageStat(
                    group_id=group.id,
                    user_id="5001",
                    message_id=501,
                    message_type="text",
                    is_spam=True,
                    date=now,
                )
            )
            await db.commit()

            preview = await security_service.cleanup_messages(
                db, group, category="ads", confirm=False, commit=True
            )
            assert preview.status == "awaiting_confirmation"
            assert preview.detail["candidate_count"] == 1

            executed = await security_service.cleanup_messages(
                db, group, category="ads", confirm=True, actor_user_id="admin-1", commit=True
            )
            assert executed.status == "pending_bridge"
            assert executed.detail["queued_not_delivered"] is True
            outbox = [
                item for item in bridge_service.read_outbox_items()
                if item.get("group_id") == group.id
            ]
            assert outbox
            queued_action = outbox[0]["action"]
            assert queued_action["action"] == "delete_message"
            assert queued_action["message_ids"] == [501]
            for item in outbox:
                bridge_service.remove_outbox_item(item)
            log = (
                await db.execute(
                    select(ModerationLog).where(
                        ModerationLog.group_id == group.id,
                        ModerationLog.action == "cleanup",
                    )
                )
            ).scalars().first()
            assert log is not None and log.status == "pending"
            reports = (
                await db.execute(
                    select(CleanupReport).where(CleanupReport.group_id == group.id)
                )
            ).scalars().all()
            assert len(reports) >= 2
            stat = (
                await db.execute(select(MessageStat).where(MessageStat.message_id == 501))
            ).scalar_one()
            assert stat.is_deleted is True

            # Memory: sensitive data rejected; normal memory stored, listed, cleared.
            with pytest.raises(memory_service.MemoryError):
                await memory_service.add_memory(
                    db, group, content="رمز عبور من 12345678", commit=True
                )
            row = await memory_service.add_memory(
                db, group, content="سارا به قهوه علاقه دارد", user_id="42",
                category="preference", commit=True,
            )
            assert isinstance(row, GroupMemory)
            rows = await memory_service.list_memories(db, group.id)
            assert any(item.id == row.id for item in rows)
            cleared = await memory_service.clear_memories(
                db, group.id, include_shared=True, commit=True
            )
            assert cleared >= 1

            # Security settings default OFF and can be toggled persistently.
            settings = await security_service.update_security_settings(
                db, group, config,
                {"anti_spam_enabled": True, "flood_enabled": True, "mute_minutes": 45},
                commit=True,
            )
            assert settings["anti_spam_enabled"] is True
            assert settings["mute_minutes"] == 45
            await db.refresh(config)
            assert (config.feature_settings or {})["security"]["flood_enabled"] is True

    asyncio.run(_run())


def test_welcome_lowercase_tags_calendar_and_occasions():
    from types import SimpleNamespace

    ctx = welcome_service.build_welcome_context(
        SimpleNamespace(title="گروه نمونه", telegram_id=-1001),
        name="علی رضایی",
        username="ali",
        user_id="12345",
        member_count=12,
        join_date=datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc),
        leave_date=datetime(2026, 12, 26, 8, 0, tzinfo=timezone.utc),
        now=datetime(2026, 12, 26, 9, 30, tzinfo=timezone.utc),
    )
    template = (
        "سلام {name} ({username}) شناسه {user_id} در {group_name} — "
        "ورود: {join_date} — خروج: {leave_date}"
    )
    rendered = welcome_service.render_welcome(template, ctx)
    assert "علی" in rendered or "علی رضایی" in rendered
    assert "ali" in rendered.lower()
    assert "12345" in rendered
    assert "گروه نمونه" in rendered
    assert "{" not in rendered
    # Uppercase compatibility preserved.
    rendered_upper = welcome_service.render_welcome(
        "{FIRST_NAME} / {USERID} / {GROUP_NAME} / {JOIN_DATE}", ctx
    )
    assert ("علی" in rendered_upper) and "12345" in rendered_upper
    assert "{" not in rendered_upper

    assert welcome_service.welcome_send_mode(None) in {"reply", "normal"}
    assert welcome_service.goodbye_send_mode(None) in {"reply", "normal"}

    # Calendar conversions (Jalali <-> Gregorian, Hijri estimate, leap/boundary).
    assert calendar_service.gregorian_to_jalali(2024, 3, 20) == (1403, 1, 1)
    assert calendar_service.jalali_to_gregorian(1403, 1, 1) == (2024, 3, 20)
    assert calendar_service.gregorian_to_jalali(2025, 3, 21) == (1404, 1, 1)
    assert calendar_service.is_jalali_leap(1403) is True
    assert calendar_service.is_jalali_leap(1404) is False
    hy, hm, hd = calendar_service.gregorian_to_hijri(2024, 3, 20)
    assert 1440 <= hy <= 1447 and 1 <= hm <= 12 and 1 <= hd <= 30
    today = calendar_service.get_today_info("Asia/Tehran")
    assert today["jalali"]["text"]
    assert today["gregorian"]["text"]
    assert today["hijri"]["estimated"] is True
    assert isinstance(today["occasions"], list)
    assert len(calendar_service.occasions_on(date(2026, 3, 21))) >= 0
    upcoming = calendar_service.upcoming_occasions("Asia/Tehran", limit=3)
    assert isinstance(upcoming, list)


def test_operation_sanitizer_scrubs_secrets_in_logs(db_factory):
    async def _run():
        async with db_factory() as db:
            group, _config = await _make_group(db)
            detail = {
                "api_key": "super-secret-value",
                "nested": {"password": "hunter2", "safe": "ok"},
                "text": "Authorization: Bearer abcdefghijklmnop",
            }
            await record_operation(
                db,
                action="test.secret",
                group_id=group.id,
                source="test",
                feature="security",
                operation="test",
                status="success",
                detail=detail,
            )
            await db.commit()
            row = (
                await db.execute(
                    select(ActivityLog).where(ActivityLog.action == "test.secret")
                )
            ).scalar_one()
            blob = str(row.detail)
            assert "super-secret-value" not in blob
            assert "hunter2" not in blob
            assert "abcdefghijklmnop" not in blob

    asyncio.run(_run())
