"""Offline tests for group-chat games and AI image generation (silver/gold).

No network, no live Eitaa session, no live provider calls: image generation is
mocked so nothing leaves the process.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all mappers
from app.bot.handlers.natural import parse_natural
from app.bot.services import games as games_service
from app.bot.services import media as media_service
from app.bot.services import subscriptions as subs
from app.bot.services.herby_commands import handle_text_command
from app.models.base import Base
from app.models.group import Group, GroupConfig


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'games_img_test.db'}")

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
        title="Game Group",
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
        raise AssertionError("chat should not be called")


# ---------------------------------------------------------------------------
# Games
# ---------------------------------------------------------------------------


def test_games_recognise_and_ignore():
    assert "🎲" in games_service.play("تاس")
    assert "🪙" in games_service.play("شیر یا خط")
    assert "✊" in games_service.play("سنگ کاغذ قیچی")
    assert "🧩" in games_service.play("معما")
    assert "🔢" in games_service.play("عدد تصادفی بین 1 و 100")
    assert "🎯" in games_service.play("قرعه‌کشی بین علی، رضا، سارا")
    # A bare "بازی" shows the menu.
    assert "بازی‌های هربی" in games_service.play("بازی")
    # Ordinary chat is not a game.
    assert games_service.play("سلام خوبی؟") is None
    assert games_service.play("امروز هوا چطوره") is None


def test_group_plan_features_have_games_and_image():
    for code in ("silver", "gold"):
        feats = subs.group_features(code)
        assert feats.get("games") is True, code
        assert feats.get("image_gen") is True, code
    for code in ("bronze",):
        feats = subs.group_features(code)
        assert feats.get("games") is False, code
        assert feats.get("image_gen") is False, code


def test_games_dispatch_respects_plan(db_factory):
    async def _run():
        async with db_factory() as db:
            gateway = FakeGateway()

            gold, _ = await _make_group(db, plan="gold")
            res = await handle_text_command(db, gold, "تاس", gateway)
            assert res.intent == "fun_game"
            assert "🎲" in res.reply

            bronze, _ = await _make_group(db, plan="bronze")
            locked = await handle_text_command(db, bronze, "تاس", gateway)
            assert locked.intent == "fun_game_locked"
            assert "نقره‌ای و طلایی" in locked.reply

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Image generation
# ---------------------------------------------------------------------------


def test_image_parser_variants():
    p = parse_natural("عکس بساز: یک گربه فضانورد")
    assert p.intent == "fun_image"
    assert "گربه" in (p.text_arg or "")

    p = parse_natural("یه عکس از یک گربه فضانورد بساز")
    assert p.intent == "fun_image"
    assert "گربه" in (p.text_arg or "")

    p = parse_natural("draw an image of a cat")
    assert p.intent == "fun_image"
    assert "cat" in (p.text_arg or "").casefold()

    # An image request with no prompt still routes to the image handler.
    p = parse_natural("عکس بساز")
    assert p.intent == "fun_image"


def test_image_dispatch_respects_plan_and_generates(db_factory, monkeypatch):
    calls = {"n": 0}

    async def fake_generate(db, group, config, prompt, **kwargs):
        calls["n"] += 1
        return {
            "ok": True,
            "caption": f"🎨 تصویر برای «{prompt}» ساخته شد.",
            "action": {"action": "send_photo", "image_b64": "AAA", "mime": "image/png"},
            "detail": {"provider": "test"},
            "generation_id": "gen-1",
        }

    monkeypatch.setattr(media_service, "generate_image", fake_generate)

    async def _run():
        async with db_factory() as db:
            gateway = FakeGateway()

            bronze, _ = await _make_group(db, plan="bronze")
            locked = await handle_text_command(
                db, bronze, "عکس بساز: یک گربه", gateway
            )
            assert locked.intent == "fun_image"
            assert locked.detail.get("locked") == "image_gen"
            assert locked.actions == []
            assert calls["n"] == 0

            gold, _ = await _make_group(db, plan="gold")
            result = await handle_text_command(
                db, gold, "عکس بساز: یک گربه", gateway
            )
            assert result.intent == "fun_image"
            assert result.applied is True
            assert result.actions and result.actions[0]["action"] == "send_photo"
            assert calls["n"] == 1

    asyncio.run(_run())


def test_group_image_reply_uses_quoted_text(db_factory, monkeypatch):
    """Replying to a post with «عکس بساز» uses that post's text as the prompt."""

    seen = {}

    async def fake_generate(db, group, config, prompt, **kwargs):
        seen["prompt"] = prompt
        seen["from_reply"] = kwargs.get("from_reply")
        return {
            "ok": True,
            "caption": "🎨 ساخته شد",
            "action": {
                "action": "send_photo",
                "image_b64": "AAA",
                "mime": "image/png",
                "caption_from_reply": True,
            },
            "detail": {"provider": "test"},
            "generation_id": "gen-reply",
        }

    monkeypatch.setattr(media_service, "generate_image", fake_generate)

    async def _run():
        async with db_factory() as db:
            gateway = FakeGateway()
            gold, _ = await _make_group(db, plan="gold")
            result = await handle_text_command(
                db,
                gold,
                "عکس بساز",
                gateway,
                context={"reply_to_text": "یک گربه فضانورد روی ماه"},
            )
            assert result.intent == "fun_image"
            assert result.applied is True
            assert seen["prompt"] == "یک گربه فضانورد روی ماه"
            assert seen["from_reply"] is True
            assert result.actions and result.actions[0]["action"] == "send_photo"

    asyncio.run(_run())


def test_group_image_reply_without_prompt_asks_for_description(db_factory):
    """«عکس بساز» with no quoted text and no description shows the usage hint."""

    async def _run():
        async with db_factory() as db:
            gateway = FakeGateway()
            gold, _ = await _make_group(db, plan="gold")
            result = await handle_text_command(db, gold, "عکس بساز", gateway)
            assert result.intent == "fun_image"
            assert result.actions == []
            assert "چه تصویری" in result.reply

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Dashboard media settings (image generation control)
# ---------------------------------------------------------------------------


def test_media_feature_section_is_registered():
    from app.bot.services.feature_settings import DEFAULTS, all_feature_settings

    assert "media" in DEFAULTS
    media_defaults = DEFAULTS["media"]
    for key in ("image_enabled", "caption_show_prompt", "dedication_enabled"):
        assert key in media_defaults

    class _Cfg:
        feature_settings = {}

    feats = all_feature_settings(_Cfg())
    assert "media" in feats
    assert feats["media"]["caption_show_prompt"] is True
    assert feats["media"]["dedication_enabled"] is True


def test_media_settings_update_roundtrip(db_factory):
    from app.bot.services import media as media_service

    async def _run():
        async with db_factory() as db:
            gold, config = await _make_group(db, plan="gold")
            result = await media_service.update_media_settings(
                db,
                gold,
                config,
                {
                    "image_enabled": False,
                    "caption_show_prompt": False,
                    "dedication_enabled": "false",
                    "daily_image_limit": 4,
                    "max_prompt_chars": 900,
                    "not_a_real_key": 1,
                },
                commit=True,
            )
            assert result["image_enabled"] is False
            assert result["caption_show_prompt"] is False
            assert result["dedication_enabled"] is False
            assert result["daily_image_limit"] == 4
            assert result["max_prompt_chars"] == 900
            assert "not_a_real_key" not in result

    asyncio.run(_run())


