"""Offline tests for item 2/3 (command-driven downloads), item 6 (token system),
item 7 (Instagram disabled) and item 9 (per-group command toggles).

No network, no DB migration, no live provider/bridge call.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all mappers
from app.bot.services import pv_downloader
from app.bot.services import subscriptions as subs
from app.bot.services import feature_settings
from app.bot.services.herby_commands import (
    command_group_for_intent,
    command_group_labels,
    handle_text_command,
)
from app.models.base import Base
from app.models.group import Group, GroupConfig
from app.models.private_chat import PrivateChatContact, PvDownloadItem, PvDownloadRequest


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cmds_tokens.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


async def _make_group(db: AsyncSession, plan: str = "gold") -> tuple[Group, GroupConfig]:
    group = Group(
        id=str(uuid.uuid4()),
        telegram_id=f"-100{uuid.uuid4().int % 10**9}",
        title="Cmd Group",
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
        subscription_plan=plan,
    )
    db.add(config)
    await db.commit()
    return group, config


class FakeGateway:
    has_providers = True

    async def chat(self, *args, **kwargs):  # pragma: no cover - not called here
        return {"message": {"content": "ok"}}


# ---------------------------------------------------------------------------
# Item 2/3 — command-driven download parsing
# ---------------------------------------------------------------------------


def test_download_command_parsing():
    topic = pv_downloader.parse_download_command('دانلود موضوع "داستان های ترسناک"')
    assert topic == {"command": "topic", "query": "داستان های ترسناک"}

    topic2 = pv_downloader.parse_download_command("موضوع «مستندهای فضایی» را دانلود کن")
    assert topic2 and topic2["command"] == "topic" and "فضایی" in topic2["query"]

    link = pv_downloader.parse_download_command("پست‌های https://www.youtube.com/@Kanal")
    assert link and link["command"] == "link" and "youtube.com/@Kanal" in link["url"]

    # A bare topic without the command is neither a link nor a command.
    assert pv_downloader.parse_download_command("سرودهای حماسی") is None
    # ...but it *is* a download wish, so the bot answers with the command list.
    assert pv_downloader.looks_like_download_wish("چند تا ویدیو دانلود کن") is True
    assert pv_downloader.looks_like_download_wish("سلام خوبی؟") is False


# ---------------------------------------------------------------------------
# Item 7 — Instagram disabled
# ---------------------------------------------------------------------------


def test_instagram_disabled_and_topic_unavailable():
    assert pv_downloader.instagram_enabled() is False
    options = [key for key, _ in pv_downloader.PLATFORM_OPTIONS]
    assert "instagram" not in options
    # It is still *recognised* (so the bot can refuse it honestly) and never in
    # the PV plan features.
    assert pv_downloader.is_instagram_url("https://instagram.com/reel/1") is True
    for code in ("free", "bronze", "silver", "gold"):
        assert subs.pv_features(code).get("instagram") is False


# ---------------------------------------------------------------------------
# Item 6 — token price list and cost
# ---------------------------------------------------------------------------


def test_token_price_list_and_cost():
    prices = subs.token_price_list()
    assert {row["kind"] for row in prices} == {"short", "long"}

    assert subs.download_cost("short", "best") == 2.5
    assert subs.download_cost("short", "1080") == 2.5
    assert subs.download_cost("short", "720") == 2.0
    assert subs.download_cost("short", "480") == 1.5
    assert subs.download_cost("short", "360") == 1.0
    assert subs.download_cost("short", "240") == 1.0

    # A long video is charged per part; the top tier is 2.5–3 by size/duration.
    assert subs.download_cost("long", "720") == 2.0
    assert subs.download_cost("long", "best", parts=3) == 7.5
    assert subs.download_cost("long", "1080", duration=900) == 3.0
    assert subs.download_cost("long", "1080", duration=60) == 2.5
    assert subs.download_cost("long", "1080", size=20 * 1024 * 1024) == 3.0

    assert subs.token_tier("1080") == "1080"
    assert subs.token_tier("1440") == "best"
    assert subs.token_tier("999") == "best"
    assert subs.token_tier("240") == "240"


def test_token_grant_matches_plan():
    class Free:
        subscription_plan = "free"

    class Gold:
        subscription_plan = "gold"

    assert subs.token_grant(Free()) == 5.0
    assert subs.token_grant(Gold()) == 300.0
    # An explicit balance wins; 0 really means "no tokens".
    assert subs.effective_token_balance({"subscription_plan": "gold", "token_balance": 12.5}) == 12.5
    assert subs.effective_token_balance({"subscription_plan": "gold", "token_balance": 0}) == 0.0


def test_token_deduction_only_after_send(db_factory):
    async def _run():
        async with db_factory() as db:
            contact = PrivateChatContact(
                id=str(uuid.uuid4()),
                user_id=f"9{uuid.uuid4().int % 100000:05d}",
                peer_id="1",
                subscription_plan="gold",
            )
            db.add(contact)
            await db.flush()
            request = PvDownloadRequest(
                contact_id=contact.id,
                user_id=contact.user_id,
                peer_id="1",
                status="queued",
                selected=[],
                entries={},
            )
            db.add(request)
            await db.flush()
            item = PvDownloadItem(
                request_id=request.id,
                contact_id=contact.id,
                user_id=contact.user_id,
                peer_id="1",
                position=1,
                status="sent",
                token_cost=2.5,
            )
            db.add(item)
            await db.commit()
            await db.refresh(contact)
            await db.refresh(item)

            assert subs.effective_token_balance(contact) == 300.0
            await pv_downloader._charge_item_tokens(db, item)
            await db.commit()
            await db.refresh(contact)
            assert item.tokens_charged is True
            assert abs(subs.effective_token_balance(contact) - 297.5) < 1e-6

            # Charging is idempotent: a second confirm never double-deducts.
            await pv_downloader._charge_item_tokens(db, item)
            await db.commit()
            await db.refresh(contact)
            assert abs(subs.effective_token_balance(contact) - 297.5) < 1e-6

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Item 9 — per-group command toggles (master + per-command group)
# ---------------------------------------------------------------------------


def test_command_group_map():
    assert command_group_for_intent("lock_group") == "locks"
    assert command_group_for_intent("unlock_permission") == "locks"
    assert command_group_for_intent("ban_user") == "moderation"
    assert command_group_for_intent("add_admin") == "admins"
    assert command_group_for_intent("set_rules") == "rules"
    assert command_group_for_intent("purge_messages") == "cleanup"
    assert command_group_for_intent("fun_joke") == "fun"
    assert command_group_for_intent("web_search") == "ai"
    assert command_group_for_intent("rep_plus") == "points"
    # Help and ordinary chat are never gated.
    assert command_group_for_intent("help") is None
    assert command_group_for_intent("unknown") is None
    assert set(command_group_labels()) >= {"locks", "moderation", "fun", "ai"}


def test_group_command_toggle_gate(db_factory):
    async def _run():
        async with db_factory() as db:
            gateway = FakeGateway()
            group, config = await _make_group(db, plan="gold")

            # Default: all commands open.
            ok = await handle_text_command(db, group, "قفل گروه", gateway)
            assert ok.intent.startswith("lock_") or ok.intent == "lock_group"

            # Close only the moderation group: moderation commands are refused,
            # other groups keep working.
            feature_settings.update_feature_settings(config, "commands", {"moderation": False})
            await db.commit()
            blocked = await handle_text_command(db, group, "بن @user", gateway)
            assert blocked.intent == "ban_user"
            assert blocked.applied is False
            assert blocked.detail.get("command_group_locked") == "moderation"
            assert "بسته شده" in blocked.reply
            assert blocked.actions == []

            still_ok = await handle_text_command(db, group, "قفل گروه", gateway)
            assert not still_ok.detail.get("command_group_locked")

            # Master off closes every command group at once.
            feature_settings.update_feature_settings(config, "commands", {"enabled": False})
            await db.commit()
            all_blocked = await handle_text_command(db, group, "قفل گروه", gateway)
            assert all_blocked.detail.get("command_group_locked") == "locks"
            assert all_blocked.detail.get("master") is False

            # Help always works, even with the master switch off.
            help_res = await handle_text_command(db, group, "راهنما", gateway)
            assert help_res.intent == "help"
            assert "دستورهای" in help_res.reply

    asyncio.run(_run())
