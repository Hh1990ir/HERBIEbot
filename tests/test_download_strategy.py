"""Offline tests for the download send-strategy feature.

Two modes (the requested choice):

* ``all_first`` — every post/part is downloaded first, then uploaded one by one;
* ``stream`` — each post is queued for upload the moment its own download
  finishes (no waiting for the other posts to finish downloading).

Split (multi-part) posts always behave like ``all_first`` (every part must
exist before the post enters the send chain).  The dashboard can change the
default (``/api/private/downloader/settings``) and the chat form asks the user
at the end of the download form.  No network, bridge, Ollama or download call.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all mappers
from app.main import app
from app.models.base import Base


# ---------------------------------------------------------------------------
# Helpers (mirrors of tests/test_private_chat.py, kept local so this file is
# self-contained)
# ---------------------------------------------------------------------------


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'pv_test.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


def _login(client: TestClient) -> None:
    resp = client.post(
        "/dashboard/login", data={"secret": "test-secret"}, follow_redirects=False
    )
    assert resp.status_code == 303


def _isolate_bridge(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_RESULTS_DIR", str(tmp_path / "outbox_results"))
    monkeypatch.setenv("EITAA_BRIDGE_PV_FILE", str(tmp_path / "pv_config.json"))
    monkeypatch.setenv("HERBY_SENT_LOG", str(tmp_path / "sent.jsonl"))
    monkeypatch.setenv("EITAA_BRIDGE_LOG_FILE", str(tmp_path / "bridge.log"))
    monkeypatch.setenv("PV_DOWNLOAD_DIR", str(tmp_path / "pv_downloads"))


def _write_pv_state(tmp_path: Path) -> None:
    (tmp_path / "state.json").write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "status": "running",
                "mode": "headless",
                "self": {"id": "9001", "name": "مدیر آزمایشی", "username": "tester"},
                "pv_enabled": True,
                "dialogs": [],
                "groups": {},
                "errors": [],
            }
        ),
        encoding="utf-8",
    )


def _probe_stub():
    async def _probe(_url, **_kwargs):
        return {
            "ok": True,
            "kind": "playlist",
            "title": "کانال تست",
            "extractor": "Youtube",
            "entries": [
                {"index": 1, "id": "aaa", "url": "https://youtu.be/aaa", "title": "پست یک", "duration": 120, "is_short": False},
                {"index": 2, "id": "bbb", "url": "https://youtu.be/bbb", "title": "پست دو", "duration": 60, "is_short": True},
            ],
        }

    return _probe


# ---------------------------------------------------------------------------
# Strategy helpers
# ---------------------------------------------------------------------------


def test_normalize_default_and_roundtrip(tmp_path, monkeypatch):
    from app.bot.services import pv_downloader as pvd

    assert pvd.normalize_send_strategy("all_first") == "all_first"
    assert pvd.normalize_send_strategy("STREAM") == "stream"
    assert pvd.normalize_send_strategy("۲") == "stream"
    assert pvd.normalize_send_strategy("۱") == "all_first"
    assert pvd.normalize_send_strategy("همه یک‌جا") == "all_first"
    assert pvd.normalize_send_strategy("???") is None
    assert pvd.normalize_send_strategy("") is None

    # The env value is the fallback when no dashboard file exists.
    monkeypatch.setattr(pvd.settings, "PV_DOWNLOAD_SEND_STRATEGY", "all_first")
    path = tmp_path / "settings.json"
    monkeypatch.setattr(pvd, "send_strategy_settings_path", lambda: path)
    assert pvd.send_strategy_default() == "all_first"

    result = pvd.set_send_strategy_default("stream")
    assert result["ok"] is True and result["send_strategy"] == "stream"
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8"))["send_strategy"] == "stream"
    assert pvd.send_strategy_default() == "stream"

    # An invalid value is refused and the stored default never changes.
    bad = pvd.set_send_strategy_default("nope")
    assert bad["ok"] is False
    assert pvd.send_strategy_default() == "stream"

    # A corrupt file falls back to the env value honestly.
    path.write_text("{oops", encoding="utf-8")
    monkeypatch.setattr(pvd.settings, "PV_DOWNLOAD_SEND_STRATEGY", "all_first")
    assert pvd.send_strategy_default() == "all_first"


def test_request_send_strategy_prefers_request_entry(monkeypatch):
    from app.bot.services import pv_downloader as pvd

    monkeypatch.setattr(pvd, "send_strategy_default", lambda: "all_first")

    class _Req:
        entries = {"send_strategy": "stream"}

    assert pvd.request_send_strategy(_Req()) == "stream"

    class _ReqDefault:
        entries = {}

    assert pvd.request_send_strategy(_ReqDefault()) == "all_first"

    class _ReqNone:
        entries = None

    assert pvd.request_send_strategy(_ReqNone()) == "all_first"


def test_preset_and_profile_carry_strategy():
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_presets

    cleaned = pv_presets.clean_settings({"send_strategy": "stream", "quality": "720"})
    assert cleaned.get("send_strategy") == "stream"
    assert cleaned.get("quality") == "720"

    class _Req:
        entries = {}
        quality = None
        caption_lang = None

    req = _Req()
    pv._apply_download_profile(req, {"send_strategy": "stream"}, plan_max_height=1080)
    assert req.entries.get("send_strategy") == "stream"


# ---------------------------------------------------------------------------
# Chat form: the strategy question is the final step
# ---------------------------------------------------------------------------


def test_pv_form_asks_strategy_before_start(tmp_path, monkeypatch, db_factory):
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    monkeypatch.setattr(pv_downloader, "probe", _probe_stub())
    monkeypatch.setattr(pv_downloader.settings, "PV_DOWNLOAD_SEND_STRATEGY", "all_first")

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            user = f"74{uuid.uuid4().int % 100000:05d}"
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            contact.subscription_plan = "gold"
            await db.commit()

            await pv._start_download_request(
                db, contact, "https://youtu.be/chan", await pv.get_settings_row(db)
            )
            await db.commit()
            req = await pv._active_download_request(db, contact)
            assert req is not None and req.status == "awaiting_kind"

            await pv._handle_download_menu(db, contact, req, "3")  # any kind
            await pv._handle_download_menu(db, contact, req, "2")  # newest 2
            await pv._handle_download_menu(db, contact, req, "همه")  # select all
            reply, intent = await pv._handle_download_menu(db, contact, req, "1")  # quality
            assert intent == "download_language_menu"
            await pv._handle_download_menu(db, contact, req, "رد کردن")  # no caption
            await pv._handle_download_menu(db, contact, req, "نه")  # no header
            await pv._handle_download_menu(db, contact, req, "نه")  # this PV
            reply, intent = await pv._handle_download_menu(db, contact, req, "بدون تگ")
            assert intent == "download_send_strategy_menu"
            assert req.status == "awaiting_send_strategy"
            assert "روش ارسال" in reply and "فوری" in reply

            # «قبلی» goes back to the tag step.
            reply, intent = await pv._handle_download_menu(db, contact, req, "قبلی")
            assert intent == "download_tag_menu" and req.status == "awaiting_tag"

            # Back to the strategy step; an invalid answer is refused.
            await pv._handle_download_menu(db, contact, req, "بدون تگ")
            assert req.status == "awaiting_send_strategy"
            reply, intent = await pv._handle_download_menu(db, contact, req, "xyz")
            assert intent == "download_send_strategy_invalid"

            # «فوری» selects the streaming strategy and starts the download.
            reply, intent = await pv._handle_download_menu(db, contact, req, "فوری")
            assert intent == "download_started"
            assert req.status == "downloading"
            assert (req.entries or {}).get("send_strategy") == "stream"
            await db.commit()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Worker: stream queues each post mid-download; all_first waits for everything
# ---------------------------------------------------------------------------


def _worker_scenario(tmp_path, monkeypatch, strategy, observe_at):
    """Create a 2-item request and run one queue pass; report observations."""

    from sqlalchemy import select as _select

    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import pv_downloader
    from app.core.database import AsyncSessionLocal
    from app.models.private_chat import PrivateChatContact, PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    observations: dict = {}

    async def fake_download(entry, *, quality, caption_lang=None, request_id="", max_height=None, token=None):
        root = Path(pv_downloader.download_root()) / request_id
        root.mkdir(parents=True, exist_ok=True)
        out = root / ((entry.get("id") or "x") + ".mp4")
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42x")
        if str(entry.get("id")) == observe_at:
            observations["file_items_at_observe"] = [
                o for o in bridge_service.read_outbox_items() if o.get("kind") == "file"
            ]
        return {
            "ok": True, "path": str(out), "file_name": out.name, "mime": "video/mp4",
            "size": out.stat().st_size, "title": entry.get("title"),
            "duration": 30.0, "is_short": True, "subtitle_text": "",
        }

    async def fake_caption(engine, **kwargs):
        return "کپشن تست"

    monkeypatch.setattr(pv_downloader, "download_item", fake_download)
    monkeypatch.setattr(pv_downloader, "generate_caption", fake_caption)

    contact_id = str(uuid.uuid4())
    tag = "strat-" + uuid.uuid4().hex[:6]

    async def scenario():
        async with AsyncSessionLocal() as db:
            db.add(PrivateChatContact(id=contact_id, user_id=tag, peer_id="1"))
            await db.flush()
            req = PvDownloadRequest(
                contact_id=contact_id, user_id=tag, peer_id="1", status="downloading",
                quality="best",
                entries={"tag": "", "header": False, "send_strategy": strategy},
            )
            db.add(req)
            await db.flush()
            for pos in (1, 2):
                db.add(
                    PvDownloadItem(
                        request_id=req.id, contact_id=contact_id, user_id=tag,
                        peer_id="1", position=pos, source_url=f"https://youtu.be/p{pos}",
                        source_id=f"p{pos}", title=f"پست {pos}", is_short=True,
                        status="pending",
                    )
                )
            await db.commit()
            stats = await pv_downloader.process_download_queue(db, engine=None)
            await db.commit()
            items = (
                await db.execute(
                    _select(PvDownloadItem)
                    .where(PvDownloadItem.request_id == req.id)
                    .order_by(PvDownloadItem.position.asc())
                )
            ).scalars().all()
            for it in items:
                await db.refresh(it)
            return stats, list(items)

    stats, items = asyncio.run(scenario())
    return observations, stats, items


def test_stream_strategy_queues_post_mid_download(tmp_path, monkeypatch):
    """«فوری»: post 1 is already queued for upload while post 2 downloads."""

    observations, stats, items = _worker_scenario(
        tmp_path, monkeypatch, "stream", observe_at="p2"
    )
    # While post 2 was downloading, post 1 was ALREADY in the bridge outbox.
    assert len(observations.get("file_items_at_observe") or []) == 1
    assert items[0].status == "queued" and items[0].outbox_item_id
    assert items[1].status == "downloaded" and not items[1].outbox_item_id
    assert stats["queued"] == 1


def test_all_first_strategy_waits_for_every_download(tmp_path, monkeypatch):
    """«همه یک‌جا»: nothing is queued until every post finished downloading."""

    observations, stats, items = _worker_scenario(
        tmp_path, monkeypatch, "all_first", observe_at="p2"
    )
    # While post 2 was downloading, the outbox was still empty.
    assert len(observations.get("file_items_at_observe") or []) == 0
    assert items[0].status == "queued" and items[0].outbox_item_id
    assert items[1].status == "downloaded" and not items[1].outbox_item_id
    assert stats["queued"] == 1


# ---------------------------------------------------------------------------
# Dashboard API
# ---------------------------------------------------------------------------


def test_downloader_settings_api_roundtrip(tmp_path, monkeypatch):
    from app.bot.services import pv_downloader

    monkeypatch.setattr(
        pv_downloader, "send_strategy_settings_path", lambda: tmp_path / "settings.json"
    )
    monkeypatch.setattr(pv_downloader.settings, "PV_DOWNLOAD_SEND_STRATEGY", "all_first")

    with TestClient(app) as client:
        _login(client)
        listed = client.get("/api/private/downloader/settings")
        assert listed.status_code == 200
        body = listed.json()
        assert body["ok"] is True
        assert body["send_strategy"] == "all_first"
        assert {o["key"] for o in body["options"]} == {"all_first", "stream"}

        saved = client.post(
            "/api/private/downloader/settings", json={"send_strategy": "stream"}
        )
        assert saved.status_code == 200
        assert saved.json()["send_strategy"] == "stream"
        assert client.get("/api/private/downloader/settings").json()["send_strategy"] == "stream"

        bad = client.post(
            "/api/private/downloader/settings", json={"send_strategy": "junk"}
        )
        assert bad.status_code == 400
        # The refused write did not change the stored default.
        assert client.get("/api/private/downloader/settings").json()["send_strategy"] == "stream"