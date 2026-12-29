"""Offline tests for: mute duration vs numeric id, plan-aware command list, and
creator-only start/stop notices.  No live Eitaa/bridge call is made."""

from __future__ import annotations

import asyncio

from app.bot.handlers.natural import HELP_TEXT, parse_natural, plan_help_text
from app.bot.services import subscriptions


def test_mute_large_number_is_minutes_not_target():
    """«سکوت 9999999» = a very long mute, never a numeric user id."""

    parsed = parse_natural("سکوت 9999999")
    assert parsed.intent == "mute_user"
    assert parsed.duration_minutes == 9999999
    assert not parsed.target_user


def test_mute_username_with_duration():
    parsed = parse_natural("سکوت @ali 10")
    assert parsed.intent == "mute_user"
    assert parsed.target_user == "@ali"
    assert parsed.duration_minutes == 10


def test_plan_help_hides_gold_features_from_bronze():
    bronze = subscriptions.group_features("bronze")
    text = plan_help_text(bronze)
    assert "چت هوش مصنوعی" not in text
    assert "بازی و تصویر" not in text
    # Basic sections stay visible.
    assert "مجوزهای گروه" in text
    # The full help (gold) still documents them.
    assert "چت هوش مصنوعی" in HELP_TEXT


def test_plan_help_shows_ai_for_silver():
    silver = subscriptions.group_features("silver")
    text = plan_help_text(silver)
    assert "دستیار هوشمند" in text
    assert "بازی و تصویر" in text


def test_notify_creator_resolves_and_queues_to_pv(tmp_path, monkeypatch):
    from app.bot.services import eitaa_bridge as bridge_service
    from app.core.config import settings

    import app.main as main

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setattr(settings, "CREATOR_PV_USER_ID", "")
    monkeypatch.setattr(settings, "CREATOR_PV_USERNAME", "HoseinChaman")
    monkeypatch.setattr(
        bridge_service,
        "read_bridge_state",
        lambda: {"pv_dialogs": [{"user_id": "12345", "username": "HoseinChaman"}]},
    )

    asyncio.run(main.notify_creator("startup"))
    items = bridge_service.read_outbox_items()
    assert any(o.get("pv_user_id") == "12345" for o in items)
    assert not any(o.get("group_id") for o in items)
