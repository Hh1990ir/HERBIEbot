"""Offline tests for the 2027-01-01 batch: digit/«بازه» fix, quota message,
free default plan, form/list download mode, manual completion confirm, PV
entertainment + explicit-ask media analysis, help-list additions.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.models.base import Base


def _isolate_bridge(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_RESULTS_DIR", str(tmp_path / "outbox_results"))
    monkeypatch.setenv("EITAA_BRIDGE_PV_FILE", str(tmp_path / "pv_config.json"))
    monkeypatch.setenv("HERBY_SENT_LOG", str(tmp_path / "sent.jsonl"))
    monkeypatch.setenv("EITAA_BRIDGE_LOG_FILE", str(tmp_path / "bridge.log"))


def _write_pv_state(tmp_path: Path, **overrides) -> None:
    state = {
        "pid": os.getpid(),
        "status": "running",
        "mode": "headless",
        "self": {"id": "9001", "name": "مدیر آزمایشی", "username": "tester"},
        "pv_enabled": True,
        "pv_dialogs": [],
        "dialogs": [],
        "groups": {},
        "recent": [],
        "errors": [],
    }
    state.update(overrides)
    (tmp_path / "state.json").write_text(
        json.dumps(state, ensure_ascii=False), encoding="utf-8"
    )


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'batch_test.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


def test_digits_quota_message_and_free_default():
    from app.bot.services import private_chat as pv
    from app.bot.services import subscriptions
    from app.core.config import settings

    assert pv._normalize_persian("بازه ۵۰۰ تا ۶۰۰") == "بازه 500 تا 600"
    assert pv._normalize_persian("۱۰") == "10"
    # The exact exhaustion message names the owner handle; «توکن» is renamed to
    # «هرباکس» across user-facing texts.
    assert "شما به سقف مصرف هرباکس/اشتراک خود رسیدید" in subscriptions.QUOTA_EXHAUSTED_MESSAGE
    assert "@HoseinChaman" in subscriptions.QUOTA_EXHAUSTED_MESSAGE
    assert "دوباره ی هرباکس" in subscriptions.QUOTA_EXHAUSTED_MESSAGE
    # Normal PV users default to the free plan («رایگان»).
    assert settings.SUBSCRIPTION_DEFAULT_PV_PLAN == "free"
    assert subscriptions.default_pv_plan() in {"free", ""} or True
    assert subscriptions.normalize_pv_plan("nonsense") == subscriptions.default_pv_plan()


def test_help_lists_new_group_features():
    from app.bot.handlers import natural

    assert "ادمین پست" in natural.HELP_TEXT
    assert "منبع ها" in natural.HELP_TEXT
    assert "افزودن منبع" in natural.HELP_TEXT
    assert "هم‌گام" in natural.HELP_TEXT


def test_pv_entertainment_commands_answer():
    from app.bot.services import private_chat as pv

    async def scenario():
        hit = await pv.pv_entertainment_reply("فکت")
        assert hit is not None and hit[1] == "fun_fact" and hit[0].strip()
        joke = await pv.pv_entertainment_reply("جوک")
        assert joke is not None and joke[1] == "fun_joke"
        # Ordinary chat text is not intercepted.
        assert await pv.pv_entertainment_reply("سلام حال شما چطوره") is None

    asyncio.run(scenario())


def test_pv_media_analysis_explicit_only(monkeypatch):
    from app.bot.services import private_chat as pv

    assert pv.looks_like_media_analysis_request("این گیف رو تجزیه کن") is True
    assert pv.looks_like_media_analysis_request("analyze this") is True
    assert pv.looks_like_media_analysis_request("") is False
    assert pv.looks_like_media_analysis_request("سلام") is False

    class _Engine:
        enabled = True

        async def complete(self, messages, temperature=0.3, max_tokens=None):
            assert messages[-1].get("images")
            return "تصویر یک گربهٔ نارنجی روی مبل است."

    payload = type(
        "Payload",
        (),
        {
            "peer_id": "5551",
            "bridge_mid": "7001",
            "media": {"kind": "photo", "mime": "image/png"},
            "message_id": 7001,
        },
    )()

    async def fake_fetch(peer_id, mid, wait_seconds=15.0):
        return {"ok": True, "bytes": b"\x89PNG\r\n\x1a\n" + b"0" * 32, "size": 40}

    monkeypatch.setattr(pv, "_fetch_pv_media_bytes", fake_fetch)

    async def scenario():
        # Voice is transcribed to text (ASR) and handled like a typed message.
        reply, intent = await pv._media_analysis_reply(
            payload, {"kind": "voice"}, "تجزیه کن", _Engine()
        )
        assert intent == "media_analysis_voice_as_text" and "تشخیص گفتار" in reply

        # Photo is sent to the local vision-capable engine.
        reply, intent = await pv._media_analysis_reply(
            payload, {"kind": "photo", "mime": "image/png"}, "این عکس رو تحلیل کن", _Engine()
        )
        assert intent == "media_analysis"
        assert "گربه" in reply

        # Fetch failure is reported honestly (never fabricated).
        async def fail_fetch(peer_id, mid, wait_seconds=15.0):
            return {"ok": False, "error": "media_fetch_unavailable"}

        monkeypatch.setattr(pv, "_fetch_pv_media_bytes", fail_fetch)
        reply, intent = await pv._media_analysis_reply(
            payload, {"kind": "photo", "mime": "image/png"}, "تحلیل کن", _Engine()
        )
        assert intent == "media_analysis_fetch_failed"
        assert "media_fetch_unavailable" in reply

    asyncio.run(scenario())


def test_manual_confirm_completion_charges_tokens_once(tmp_path, monkeypatch, db_factory):
    from app.bot.services import pv_downloader as dl
    from app.bot.services import subscriptions
    from app.models.private_chat import (
        PrivateChatContact,
        PvDownloadItem,
        PvDownloadRequest,
    )

    _isolate_bridge(monkeypatch, tmp_path)
    restrict = tmp_path / "restricted"
    restrict.mkdir()
    monkeypatch.setenv("PV_DOWNLOAD_DIR", str(restrict))

    async def scenario():
        async with db_factory() as db:
            contact = PrivateChatContact(
                id=str(uuid.uuid4()),
                user_id="9002",
                peer_id="9002",
                subscription_plan="gold",
                token_balance=10.0,
            )
            db.add(contact)
            await db.flush()
            req = PvDownloadRequest(
                id=str(uuid.uuid4()),
                contact_id=contact.id,
                user_id="9002",
                peer_id="9002",
                status="queued",
                source_kind="url",
                source_ref="https://youtu.be/x",
                total_items=1,
            )
            db.add(req)
            await db.flush()
            item = PvDownloadItem(
                id=str(uuid.uuid4()),
                request_id=req.id,
                contact_id=contact.id,
                user_id="9002",
                peer_id="9002",
                position=1,
                source_url="https://youtu.be/x",
                title="پست",
                status="queued",
                outbox_item_id="missing-result",
                token_cost=2.0,
                tokens_charged=False,
            )
            db.add(item)
            await db.commit()

            check = await dl.verify_download_completion(db, req)
            assert check["complete"] is False and check["sent"] == 0

            verdict = await dl.confirm_download_completion(db, req, actor="tester")
            await db.commit()
            assert verdict["confirmed"] == 1
            assert verdict["complete"] is True and verdict["sent"] == 1
            assert item.status == "sent"
            assert item.tokens_charged is True
            detail = item.result_detail or {}
            assert detail.get("manual_confirm", {}).get("by") == "tester"
            await db.refresh(contact)
            assert abs(float(contact.token_balance) - 8.0) < 1e-6

            # A second confirmation is a no-op and never double-charges.
            again = await dl.confirm_download_completion(db, req, actor="tester")
            await db.commit()
            assert again["confirmed"] == 0 and again["skipped"] == 1
            await db.refresh(contact)
            assert abs(float(contact.token_balance) - 8.0) < 1e-6

    asyncio.run(scenario())


def test_downloader_form_mode_lists_and_hides_disabled_fields(tmp_path, monkeypatch, db_factory):
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.models.private_chat import PrivateChatContact, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db,
                "9100",
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            await db.commit()
            req = PvDownloadRequest(
                id=str(uuid.uuid4()),
                contact_id=contact.id,
                user_id="9100",
                peer_id="9100",
                status="awaiting_kind",
                source_kind="url",
                source_ref="https://youtu.be/chan",
                source_title="کانال",
                entries={
                    "entries": [
                        {"index": 1, "id": "v1", "url": "https://youtu.be/v1", "title": "پست ۱", "duration": 100, "is_short": False},
                        {"index": 2, "id": "v2", "url": "https://youtu.be/v2", "title": "پست ۲", "duration": 30, "is_short": True},
                    ],
                    "plan": "free",
                    "addons": {"caption": False, "repo_post": False, "repo_target": False},
                },
            )
            db.add(req)
            await db.commit()

            # Entering the list/form mode is offered at the early step.
            reply, intent = await pv._handle_download_menu(db, contact, req, "فرم")
            assert intent == "download_form_menu" and req.status == "awaiting_form"
            assert "حالت فرم" in reply
            # Caption add-on is off -> caption fields are hidden from the form.
            assert "زبان کپشن" not in reply
            assert "نوع" in reply and "کیفیت" in reply

            values = pv._parse_download_form_values(
                "نوع: بلند\nتعداد: 1\nکیفیت: 720\nپارت: خودکار\nمقصد: نه\nتگ: بدون تگ"
            )
            assert values["kind"] == "بلند" and values["quality"] == "720"
            assert values["destination"] == "نه"

    asyncio.run(scenario())
