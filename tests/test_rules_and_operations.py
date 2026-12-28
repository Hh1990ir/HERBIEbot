"""Phase 1 tests: canonical rules workflow and Eitaa operation reconciliation."""

from __future__ import annotations

import asyncio
import re
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services import rules as rules_service
from app.bot.services.herby_commands import handle_text_command
from app.core.operations import (
    reconcile_outbox_results,
    record_operation,
    sanitize_detail,
    scrub_text,
)
from app.models.base import Base
from app.models.features import ActivityLog, ErrorLog
from app.models.group import Group, GroupConfig
from app.models.rules import GroupRuleVersion


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'rules_test.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


async def _make_group(db: AsyncSession, title: str = "Rules Group"):
    group = Group(
        id=str(uuid.uuid4()),
        telegram_id=f"-100{uuid.uuid4().int % 10**9}",
        title=title,
        type="supergroup",
        bot_is_admin=True,
    )
    db.add(group)
    await db.flush()
    config = GroupConfig(group_id=group.id, locks={}, welcome={}, ai_config={})
    db.add(config)
    await db.commit()
    return group, config


def _cleanup_outbox(group_id: str) -> None:
    for item in bridge_service.read_outbox_items():
        if item.get("group_id") == group_id:
            bridge_service.remove_outbox_item(item)


def test_splitter_preserves_content_and_marks_parts():
    content = "\n".join(
        f"بند {index}: " + ("متن آزمایشی قوانین گروه " * 12) for index in range(1, 14)
    )
    parts = rules_service.split_rules_text(content, limit=500)
    assert len(parts) > 1
    for i, part in enumerate(parts, start=1):
        assert part.startswith(f"({i}/{len(parts)})\n")
        assert len(part) <= 500
    rebuilt = "".join(part.split("\n", 1)[1] for part in parts)
    assert re.sub(r"\s+", "", rebuilt) == re.sub(r"\s+", "", content)


def test_rules_save_send_and_reconcile_success(db_factory, tmp_path):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db)
            long_text = "\n".join(
                f"بند {n}: " + ("رعایت احترام و قوانین گروه الزامی است. " * 8)
                for n in range(1, 12)
            )
            saved = await rules_service.save_rule(
                db, group, long_text, actor="admin-1", config=config, commit=True
            )
            assert saved["ok"] is True
            assert saved["rule"]["version"] == 1
            expected_text = "\n".join(line.rstrip() for line in long_text.strip().split("\n"))
            assert saved["rule"]["content"] == expected_text
            assert (config.welcome or {}).get("rules") == expected_text
            assert "locks" not in saved and "about" not in saved

            sent = await rules_service.send_rules(
                db, group, actor="admin-1", resend=False, config=config, commit=True
            )
            parts = len(sent["parts"])
            assert parts >= 2
            assert sent["queued"] == parts
            assert sent["failed"] == 0
            assert sent["delivery_verified"] is False
            rule = await rules_service.get_rule_row(db, group.id)
            assert rule.status == "pending"
            assert rule.message_id is None

            logs = (
                await db.execute(
                    select(ActivityLog)
                    .where(ActivityLog.group_id == group.id, ActivityLog.action == "rules.send")
                    .order_by(ActivityLog.created_at.asc())
                )
            ).scalars().all()
            assert len(logs) == parts
            assert all(log.status == "pending" for log in logs)
            assert all(log.correlation_id for log in logs)

            outbox_ids = [item["outbox_id"] for item in sent["parts"]]
            for item in bridge_service.read_outbox_items():
                if item.get("group_id") == group.id:
                    bridge_service.remove_outbox_item(item)

            for index, outbox_id in enumerate(outbox_ids, start=101):
                assert bridge_service.write_outbox_result(
                    {
                        "id": outbox_id,
                        "kind": "send",
                        "group_id": str(group.id),
                        "ok": True,
                        "mid": index,
                    }
                )

            stats = await reconcile_outbox_results(db, commit=True)
            assert stats["success"] == parts
            await db.refresh(rule)
            assert rule.status == "sent"
            assert rule.message_id in {str(i) for i in range(101, 101 + parts)}
            assert rule.sent_at is not None
            logs = (
                await db.execute(
                    select(ActivityLog).where(
                        ActivityLog.group_id == group.id, ActivityLog.action == "rules.send"
                    )
                )
            ).scalars().all()
            assert all(log.status == "success" for log in logs)
            detail = saved["rule"]
            assert detail["source"] == "table"

            versions = (
                await db.execute(
                    select(GroupRuleVersion).where(GroupRuleVersion.group_id == group.id)
                )
            ).scalars().all()
            delivered = [v for v in versions if v.change == "delivered"]
            assert len(delivered) == parts
            # Re-running reconciliation must not duplicate history.
            await reconcile_outbox_results(db, commit=True)
            versions_after = (
                await db.execute(
                    select(GroupRuleVersion).where(GroupRuleVersion.group_id == group.id)
                )
            ).scalars().all()
            assert len(versions_after) == len(versions)

            for item in bridge_service.read_outbox_items():
                if item.get("group_id") == group.id:
                    bridge_service.remove_outbox_item(item)

    asyncio.run(_run())


def test_rules_failure_reconciliation_and_secret_scrubbing(db_factory):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db)
            await rules_service.save_rule(
                db, group, "قوانین کوتاه گروه", actor="admin", config=config, commit=True
            )
            sent = await rules_service.send_rules(
                db, group, actor="admin", config=config, commit=True
            )
            assert sent["queued"] == 1
            outbox_id = sent["parts"][0]["outbox_id"]
            for item in bridge_service.read_outbox_items():
                if item.get("group_id") == group.id:
                    bridge_service.remove_outbox_item(item)
            bridge_service.write_outbox_result(
                {
                    "id": outbox_id,
                    "kind": "send",
                    "group_id": str(group.id),
                    "ok": False,
                    "error": "ارسال ناموفق token=SUPERSECRET123 password=hunter2",
                }
            )
            stats = await reconcile_outbox_results(db, commit=True)
            assert stats["failed"] == 1
            rule = await rules_service.get_rule_row(db, group.id)
            await db.refresh(rule)
            assert rule.status == "failed"
            error_rows = (
                await db.execute(select(ErrorLog).where(ErrorLog.group_id == group.id))
            ).scalars().all()
            assert error_rows
            serialized = " ".join(
                [error_rows[-1].message, str(error_rows[-1].context)]
            )
            assert "SUPERSECRET123" not in serialized
            assert "hunter2" not in serialized
            logs = (
                await db.execute(
                    select(ActivityLog).where(
                        ActivityLog.group_id == group.id, ActivityLog.action == "rules.send"
                    )
                )
            ).scalars().all()
            assert all(log.status == "failed" for log in logs)
            versions = (
                await db.execute(
                    select(GroupRuleVersion).where(GroupRuleVersion.group_id == group.id)
                )
            ).scalars().all()
            assert any(v.change == "delivery_failed" for v in versions)

    asyncio.run(_run())


def test_rule_reference_validation_and_history(db_factory):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db)
            await rules_service.save_rule(
                db, group, "قوانین آزمایشی", actor="admin", config=config, commit=True
            )
            bad = await rules_service.register_rule_reference(
                db, group, message_id="bad id!", source="test"
            )
            assert bad["ok"] is False
            bad_link = await rules_service.register_rule_reference(
                db, group, message_link="javascript:alert(1)"
            )
            assert bad_link["ok"] is False
            ok = await rules_service.register_rule_reference(
                db,
                group,
                message_id="12345",
                message_link="https://eitaa.com/group/12345",
                actor="admin",
                commit=True,
            )
            assert ok["ok"] is True
            assert ok["rule"]["message_id"] == "12345"
            assert ok["rule"]["message_link"] == "https://eitaa.com/group/12345"
            history = await rules_service.rule_history(db, group.id, limit=20)
            assert history and history[0]["change"] == "reference"
            assert any(row["change"] == "save" for row in history)

    asyncio.run(_run())


def test_legacy_rule_backfill_and_command_flow(db_factory, monkeypatch):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db)
            config.welcome = {"rules": "قوانین قدیمی ذخیره‌شده"}
            await db.commit()
            snapshot = await rules_service.get_rule(db, group, config)
            assert snapshot["source"] == "legacy_welcome"
            assert snapshot["content"] == "قوانین قدیمی ذخیره‌شده"
            sent = await rules_service.send_rules(
                db, group, actor="admin", config=config, commit=True
            )
            assert sent["queued"] == 1
            rule = await rules_service.get_rule_row(db, group.id)
            assert rule is not None and rule.content == "قوانین قدیمی ذخیره‌شده"
            history = await rules_service.rule_history(db, group.id, limit=10)
            assert any(row["change"] == "backfill" for row in history)
            _cleanup_outbox(group.id)

            denied = await handle_text_command(
                db,
                group,
                "تنظیم قوانین : متن جدید",
                None,
                context={"is_admin": False},
            )
            assert denied.intent == "set_rules"
            assert denied.applied is False
            assert denied.detail.get("error") == "permission_denied"
            assert denied.actions == []
            assert "edit_about" not in str(denied.detail)

            allowed = await handle_text_command(
                db,
                group,
                "تنظیم قوانین : قانون تازه برای گروه",
                None,
                context={"is_admin": True},
                actor={"user_id": "u-admin"},
            )
            assert allowed.intent == "set_rules"
            assert allowed.applied is True
            assert allowed.actions == []
            assert allowed.detail.get("bio_modified") is False
            assert allowed.detail.get("auto_pinned") is False
            assert allowed.detail.get("delivery_verified") is False
            assert allowed.detail.get("queued") >= 1
            queued = [
                item for item in bridge_service.read_outbox_items()
                if item.get("group_id") == group.id
            ]
            assert queued and queued[0]["text"].startswith("قانون تازه برای گروه")
            _cleanup_outbox(group.id)

            shown = await handle_text_command(db, group, "قوانین گروه را بگو", None)
            assert "قانون تازه برای گروه" in shown.reply

    asyncio.run(_run())


def test_operation_helpers_scrub_sensitive_data(db_factory):
    async def _run():
        async with db_factory() as db:
            group, _ = await _make_group(db)
            assert "SECRET" not in scrub_text("api_key=SECRET value")
            cleaned = sanitize_detail(
                {
                    "password": "p",
                    "text": "private message body",
                    "nested": {"authorization": "Bearer abc.def", "count": 2},
                    "safe": "ok",
                }
            )
            assert "password" not in cleaned
            assert "text" not in cleaned
            assert "authorization" not in cleaned["nested"]
            assert cleaned["nested"]["count"] == 2
            assert cleaned["safe"] == "ok"
            row = await record_operation(
                db,
                action="test.op",
                group_id=group.id,
                feature="system",
                status="pending",
                detail={"token": "abc", "text": "body", "ok": True},
            )
            await db.commit()
            await db.refresh(row)
            assert row.platform == "eitaa"
            assert "token" not in row.detail and "text" not in row.detail
            assert row.detail.get("ok") is True

    asyncio.run(_run())
