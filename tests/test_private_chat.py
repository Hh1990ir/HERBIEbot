"""Offline tests for the Eitaa private-chat (PV / DM) feature.

No browser, bridge process, live Eitaa or live Ollama call is made: bridge
state/map/pv/outbox files are pointed at ``tmp_path`` and either written
directly or driven through a fake in-process bridge runner.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all mappers
from app.main import app
from app.models.base import Base


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _login(client: TestClient) -> None:
    resp = client.post(
        "/dashboard/login", data={"secret": "test-secret"}, follow_redirects=False
    )
    assert resp.status_code == 303


_WEBHOOK_HEADERS = {"X-Herby-Secret": "test-secret"}


def _isolate_bridge(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_RESULTS_DIR", str(tmp_path / "outbox_results"))
    monkeypatch.setenv("EITAA_BRIDGE_PV_FILE", str(tmp_path / "pv_config.json"))
    monkeypatch.setenv("HERBY_SENT_LOG", str(tmp_path / "sent.jsonl"))
    monkeypatch.setenv("EITAA_BRIDGE_LOG_FILE", str(tmp_path / "bridge.log"))


def _write_pv_state(
    tmp_path: Path, *, logged_in: bool = True, pv_dialogs=None, dialogs=None
) -> None:
    (tmp_path / "state.json").write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "status": "running",
                "mode": "headless",
                "self": (
                    {"id": "9001", "name": "مدیر آزمایشی", "username": "tester"}
                    if logged_in
                    else None
                ),
                "pv_enabled": True,
                "pv_dialogs": pv_dialogs or [],
                "dialogs": dialogs or [],
                "groups": {},
                "recent": [],
                "errors": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _load_bridge_module(tag: str):
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "eitaa_bridge.py"
    spec = importlib.util.spec_from_file_location(f"herby_bridge_{tag}", script_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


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


# ---------------------------------------------------------------------------
# Inbound webhook routing + allowlist
# ---------------------------------------------------------------------------


def test_pv_webhook_info_and_group_route_rejects_private(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    with TestClient(app) as client:
        _login(client)
        info = client.get("/api/v1/webhook/eitaa")
        assert info.status_code == 200
        body = info.json()
        assert "private_inbound" in body
        assert "private_bridge" in body

        # A private payload sent to the group endpoint is rejected honestly.
        created = client.post(
            "/api/groups",
            json={"chat_id": f"@pvgrp_{uuid.uuid4().hex[:8]}", "title": "گروه پیوی"},
        )
        assert created.status_code == 200
        group_id = created.json()["id"]
        try:
            bad = client.post(
                f"/api/v1/webhook/eitaa/{group_id}",
                json={
                    "event": "message",
                    "private_chat": True,
                    "peer_id": "777",
                    "text": "سلام",
                },
                headers=_WEBHOOK_HEADERS,
            )
            assert bad.status_code == 400
            assert "private" in bad.json()["detail"].lower()
        finally:
            client.delete(f"/api/groups/{group_id}")


def test_pv_webhook_disabled_then_open_access_replies(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    peer = "777001"
    payload = {
        "event": "message",
        "private_chat": True,
        "peer_id": peer,
        "user_id": peer,
        "bridge_mid": "5001",
        "text": "سلام هربی",
        "message_type": "text",
    }

    with TestClient(app) as client:
        _login(client)

        # PV is disabled -> ignored, no reply.
        first = client.post(
            f"/api/v1/webhook/eitaa/pv/{peer}", json=payload, headers=_WEBHOOK_HEADERS
        )
        assert first.status_code == 200, first.text
        first_data = first.json()
        assert first_data["ignored"] is True
        assert first_data["reply"] == ""
        assert first_data["detail"]["reason"] == "private_chat_disabled"

        # Enable PV (open access default) -> any sender is auto-registered.
        assert (
            client.patch("/api/private/settings", json={"enabled": True}).status_code
            == 200
        )

        cfg = json.loads((tmp_path / "pv_config.json").read_text(encoding="utf-8"))
        assert cfg["enabled"] is True
        assert cfg.get("open_access") is True

        # The open-access message is handled; AI is disabled offline -> honest fallback.
        second = client.post(
            f"/api/v1/webhook/eitaa/pv/{peer}", json=payload, headers=_WEBHOOK_HEADERS
        )
        assert second.status_code == 200, second.text
        data = second.json()
        assert data["handled"] is True
        assert data["intent"] == "chat"
        assert data["detail"]["ai"] is False
        assert "Ollama" in data["reply"]

        # The sender was auto-registered and is now polled by the bridge.
        contacts = client.get("/api/private/contacts").json()["contacts"]
        mine = [c for c in contacts if c["user_id"] == peer]
        assert mine and mine[0]["auto_discovered"] is True
        assert peer in [
            u["user_id"]
            for u in json.loads((tmp_path / "pv_config.json").read_text(encoding="utf-8"))["users"]
        ]

        # A payload where the sender does not match the peer is ignored.
        forged = client.post(
            f"/api/v1/webhook/eitaa/pv/{peer}",
            json={**payload, "user_id": "999999", "bridge_mid": "5002"},
            headers=_WEBHOOK_HEADERS,
        )
        assert forged.status_code == 200
        assert forged.json()["detail"]["reason"] == "sender_mismatch"


def test_pv_help_command_returns_guide(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    peer = "777900"
    base = {
        "event": "message",
        "private_chat": True,
        "peer_id": peer,
        "user_id": peer,
        "message_type": "text",
    }
    with TestClient(app) as client:
        _login(client)
        client.patch(
            "/api/private/settings", json={"enabled": True, "downloader_enabled": True}
        )
        # «کمک»
        fa = client.post(
            "/api/v1/webhook/eitaa/pv/" + peer,
            json={**base, "bridge_mid": "8001", "text": "کمک"},
            headers=_WEBHOOK_HEADERS,
        )
        assert fa.status_code == 200, fa.text
        fa_data = fa.json()
        assert fa_data["intent"] == "help"
        assert "دانلود" in fa_data["reply"]
        assert "راهنمای هربی" in fa_data["reply"]
        # HELP (English)
        en = client.post(
            "/api/v1/webhook/eitaa/pv/" + peer,
            json={**base, "bridge_mid": "8002", "text": "HELP"},
            headers=_WEBHOOK_HEADERS,
        )
        assert en.json()["intent"] == "help"
        # A non-exact phrase is normal chat, not help.
        chat = client.post(
            "/api/v1/webhook/eitaa/pv/" + peer,
            json={**base, "bridge_mid": "8003", "text": "کمکم کن یک متن بنویس"},
            headers=_WEBHOOK_HEADERS,
        )
        assert chat.json()["intent"] != "help"


def test_pv_allowlist_mode_rejects_stranger_and_block_works(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    stranger = f"55{uuid.uuid4().int % 100000:05d}"
    payload = {
        "event": "message",
        "private_chat": True,
        "peer_id": stranger,
        "user_id": stranger,
        "bridge_mid": "7001",
        "text": "سلام",
        "message_type": "text",
    }
    with TestClient(app) as client:
        _login(client)
        client.patch(
            "/api/private/settings", json={"enabled": True, "open_access": False}
        )
        # Allowlist mode: unknown sender is ignored.
        ignored = client.post(
            f"/api/v1/webhook/eitaa/pv/{stranger}", json=payload, headers=_WEBHOOK_HEADERS
        )
        assert ignored.json()["detail"]["reason"] == "not_allowlisted"

        # Switch to open access and add the contact, then block it.
        client.patch("/api/private/settings", json={"open_access": True})
        added = client.post("/api/private/contacts", json={"user_id": stranger})
        assert added.status_code == 200, added.text
        contact_id = added.json()["contact"]["id"]
        blocked = client.patch(
            f"/api/private/contacts/{contact_id}", json={"blocked": True}
        )
        assert blocked.status_code == 200
        assert blocked.json()["contact"]["blocked"] is True

        # Blocked senders are ignored even in open access.
        blocked_msg = client.post(
            f"/api/v1/webhook/eitaa/pv/{stranger}",
            json={**payload, "bridge_mid": "7002"},
            headers=_WEBHOOK_HEADERS,
        )
        assert blocked_msg.json()["detail"]["reason"] == "blocked"


def test_pv_webhook_requires_private_flag(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    with TestClient(app) as client:
        _login(client)
        resp = client.post(
            "/api/v1/webhook/eitaa/pv/777",
            json={"event": "message", "peer_id": "777", "user_id": "777", "text": "hi"},
            headers=_WEBHOOK_HEADERS,
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Settings + allowlist API
# ---------------------------------------------------------------------------


def test_pv_settings_contacts_crud_syncs_bridge_config(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    peer = f"888{uuid.uuid4().int % 100000:05d}"
    with TestClient(app) as client:
        _login(client)

        overview = client.get("/api/private")
        assert overview.status_code == 200, overview.text
        data = overview.json()
        assert "settings" in data
        assert "limits" in data and "bridge" in data

        # Update settings.
        patched = client.patch(
            "/api/private/settings",
            json={"enabled": True, "ai_enabled": True, "downloader_enabled": True},
        )
        assert patched.status_code == 200, patched.text
        pdata = patched.json()
        assert pdata["enabled"] is True
        assert pdata["ai_enabled"] is True

        # Add an allowlisted contact.
        added = client.post(
            "/api/private/contacts",
            json={"user_id": peer, "first_name": "مینا", "note": "تست"},
        )
        assert added.status_code == 200, added.text
        contact = added.json()["contact"]
        assert contact["user_id"] == peer
        contact_id = contact["id"]

        def _polled_ids():
            cfg = json.loads((tmp_path / "pv_config.json").read_text(encoding="utf-8"))
            return [u["user_id"] for u in cfg["users"]]

        assert peer in _polled_ids()

        # Disable it -> bridge config must drop it from the polled users.
        disabled = client.patch(
            f"/api/private/contacts/{contact_id}", json={"enabled": False}
        )
        assert disabled.status_code == 200
        assert peer not in _polled_ids()

        # Re-enable and confirm it comes back.
        enabled = client.patch(
            f"/api/private/contacts/{contact_id}", json={"enabled": True}
        )
        assert enabled.status_code == 200
        assert peer in _polled_ids()

        # Invalid id (non-numeric, not a discovered dialog) is rejected.
        bad = client.post("/api/private/contacts", json={"username": "nobody_xyz"})
        assert bad.status_code == 400

        # Delete removes it.
        removed = client.delete(f"/api/private/contacts/{contact_id}")
        assert removed.status_code == 200
        remaining = client.get("/api/private/contacts").json()["contacts"]
        assert all(c["user_id"] != peer for c in remaining)


def test_pv_dialogs_come_from_bridge_state(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(
        tmp_path,
        pv_dialogs=[
            {"user_id": "501", "title": "سارا", "username": "sara"},
            {"peer_id": "502", "title": "رضا", "username": "reza"},
        ],
    )
    with TestClient(app) as client:
        _login(client)
        resp = client.get("/api/private/dialogs")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["running"] is True
        assert data["logged_in"] is True
        ids = [d.get("user_id") or d.get("peer_id") for d in data["pv_dialogs"]]
        assert ids == ["501", "502"]


def test_pv_page_renders(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    with TestClient(app) as client:
        _login(client)
        page = client.get("/dashboard/private")
        assert page.status_code == 200, page.text
        html = page.text
        assert 'id="pvSettingsForm"' in html
        assert 'id="pvContactsWrap"' in html
        assert "INITIAL =" in html
        assert "/api/private/contacts" in html
        assert "{{" not in html


def test_pv_endpoints_require_admin(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    username = f"viewer_{uuid.uuid4().hex[:8]}"
    with TestClient(app) as admin:
        _login(admin)
        created = admin.post(
            "/api/users",
            json={
                "username": username,
                "password": "StrongPass123!",
                "role": "viewer",
                "group_ids": [],
            },
        )
        assert created.status_code == 200, created.text

    with TestClient(app) as viewer:
        login = viewer.post(
            "/dashboard/login",
            data={"username": username, "password": "StrongPass123!"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        assert viewer.get("/api/private").status_code == 403
        assert viewer.get("/api/private/contacts").status_code == 403
        assert (
            viewer.post("/api/private/contacts", json={"user_id": "1"}).status_code
            == 403
        )
        assert (
            viewer.patch("/api/private/settings", json={"enabled": True}).status_code
            == 403
        )
        page = viewer.get("/dashboard/private", follow_redirects=False)
        assert page.status_code == 403


# ---------------------------------------------------------------------------
# Bridge outbox: PV target + video kind
# ---------------------------------------------------------------------------


def test_bridge_resolves_pv_outbox_target(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    mod = _load_bridge_module("pv_target")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.group_map = {}

    group_id, binding, peer_id = runner._resolve_outbox_target(
        {"pv_user_id": "501", "peer_id": "501"}
    )
    assert group_id == "pv:501"
    assert binding is None
    assert peer_id == 501


# ---------------------------------------------------------------------------
# Bridge polling: private forwarding
# ---------------------------------------------------------------------------


def test_bridge_poll_private_forwards_and_replies(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    mod = _load_bridge_module("pv_poll")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.self_id = "229009"
    runner.pv_config = {
        "enabled": True,
        "users": [{"user_id": "501", "enabled": True, "first_name": "سارا"}],
    }
    ask_mid = 4000
    runner.cursors = {"pv:501": str(ask_mid - 100)}
    message = {
        "mid": str(ask_mid),
        "id": 101,
        "date": 1766200000,
        "from_id": "501",
        "outgoing": False,
        "text": "سلام هربی",
        "media": None,
        "reply": None,
        "action": None,
    }

    async def fake_js(expr, arg=None):
        if expr == mod.JS_POLL:
            return {"mids": [str(ask_mid)], "messages": [message], "users": {"501": {"first_name": "سارا"}}}
        return None

    posted = []

    async def fake_post(peer_id, payload):
        posted.append({"peer_id": peer_id, "payload": payload})
        return 200, {"intent": "chat", "reply": "سلام! چطور کمکت کنم؟"}, None

    sent = []

    async def fake_send(peer_id, text, *, reply_to_mid=None, timeout_ms=15000):
        sent.append({"peer_id": peer_id, "text": text, "reply_to_mid": reply_to_mid})
        return {"ok": True, "mid": "4100", "id": 111}

    runner.js = fake_js
    runner.post_private_webhook = fake_post
    runner._send_text = fake_send

    asyncio.run(runner.poll_private())

    assert len(posted) == 1
    assert posted[0]["peer_id"] == 501
    assert posted[0]["payload"]["private_chat"] is True
    assert posted[0]["payload"]["peer_id"] == "501"
    assert posted[0]["payload"]["text"] == "سلام هربی"
    assert sent == [
        {"peer_id": 501, "text": "سلام! چطور کمکت کنم؟", "reply_to_mid": 101}
    ]
    assert runner.cursors["pv:501"] == str(ask_mid)
    assert runner.state["pv"]["501"]["forwarded"] == 1
    assert runner.state["recent"][0]["group_id"] == "pv:501"


def test_bridge_poll_private_first_sight_skips_backlog(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    mod = _load_bridge_module("pv_poll_first")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.self_id = "229009"
    runner.pv_config = {
        "enabled": True,
        "users": [{"user_id": "502", "enabled": True, "first_name": "رضا"}],
    }
    runner.cursors = {}
    message = {
        "mid": "9000",
        "id": 1,
        "date": 1766200000,
        "from_id": "502",
        "outgoing": False,
        "text": "پیام قدیمی",
        "media": None,
        "reply": None,
        "action": None,
    }

    async def fake_js(expr, arg=None):
        if expr == mod.JS_POLL:
            return {"mids": ["9000"], "messages": [message], "users": {}}
        return None

    posted = []

    async def fake_post(peer_id, payload):  # pragma: no cover - must not run
        posted.append(payload)
        return 200, {"reply": ""}, None

    runner.js = fake_js
    runner.post_private_webhook = fake_post

    asyncio.run(runner.poll_private())

    # First sight binds the cursor to the newest message and does not replay it.
    assert posted == []
    assert runner.cursors["pv:502"] == "9000"
    assert runner.state["pv"]["502"]["forwarded"] == 0



# ---------------------------------------------------------------------------
# Bridge outbox: local-file (downloader) kind
# ---------------------------------------------------------------------------


def test_bridge_outbox_processes_pv_file_item(tmp_path, monkeypatch):
    from app.bot.services import eitaa_bridge as bridge_service
    from app.core.config import settings

    _isolate_bridge(monkeypatch, tmp_path)
    mod = _load_bridge_module("pv_file_outbox")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.group_map = {}

    media_root = Path(settings.PV_DOWNLOAD_DIR)
    media_root.mkdir(parents=True, exist_ok=True)
    media_file = media_root / "clip.mp4"
    media_file.write_bytes(b"\x00\x00\x00\x18ftypmp42 fake mp4 bytes")

    calls = []

    async def fake_file(peer_id, data, **kwargs):
        calls.append({"peer_id": peer_id, "size": len(data), **kwargs})
        return {"ok": True, "mid": "6500", "id": 8801, "kind": "file"}

    runner._send_file = fake_file

    item = bridge_service.enqueue_private_file(
        "501",
        "501",
        media_path=str(media_file),
        caption="کپشن فایل",
        filename="clip.mp4",
        mime="video/mp4",
        download_item_id="dl-1",
    )
    assert item["queued"] is True and item["kind"] == "file"

    asyncio.run(runner.process_outbox())

    assert bridge_service.read_outbox_items() == []
    result = bridge_service.read_outbox_result(item["id"])
    assert result["ok"] is True
    assert result["kind"] == "file"
    assert result["message_id"] == 8801
    assert calls and calls[0]["peer_id"] == 501
    assert calls[0]["filename"] == "clip.mp4"


def test_bridge_outbox_refuses_media_outside_media_dirs(tmp_path, monkeypatch):
    from app.bot.services import eitaa_bridge as bridge_service

    _isolate_bridge(monkeypatch, tmp_path)
    mod = _load_bridge_module("pv_file_refuse")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.group_map = {}

    outside = tmp_path / "evil.mp4"
    outside.write_bytes(b"nope")
    called = []

    async def fake_file(peer_id, data, **kwargs):  # pragma: no cover - must not run
        called.append(True)
        return {"ok": True}

    runner._send_file = fake_file
    item = bridge_service.enqueue_private_file(
        "501", "501", media_path=str(outside), filename="evil.mp4", mime="video/mp4"
    )
    asyncio.run(runner.process_outbox())
    result = bridge_service.read_outbox_result(item["id"])
    assert result["ok"] is False
    assert called == []


def test_bridge_outbox_processes_target_file_item(tmp_path, monkeypatch):
    from app.bot.services import eitaa_bridge as bridge_service
    from app.core.config import settings

    _isolate_bridge(monkeypatch, tmp_path)
    mod = _load_bridge_module("target_file_outbox")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.group_map = {}

    media_root = Path(settings.PV_DOWNLOAD_DIR)
    media_root.mkdir(parents=True, exist_ok=True)
    media_file = media_root / "dest.mp4"
    media_file.write_bytes(b"\x00\x00\x00\x18ftypmp42 dest bytes")

    calls = []

    async def fake_file(peer_id, data, **kwargs):
        calls.append({"peer_id": peer_id, "size": len(data), **kwargs})
        return {"ok": True, "mid": "6600", "id": 9901, "kind": "file"}

    runner._send_file = fake_file
    item = bridge_service.enqueue_target_file(
        target_peer_id=-100500,
        media_path=str(media_file),
        caption="کپشن مقصد",
        filename="dest.mp4",
        mime="video/mp4",
        download_item_id="dl-2",
    )
    assert item["queued"] is True and item["kind"] == "file"

    asyncio.run(runner.process_outbox())
    result = bridge_service.read_outbox_result(item["id"])
    assert result["ok"] is True
    assert result["group_id"] == "dest:-100500"
    assert calls and calls[0]["peer_id"] == -100500
    assert calls[0]["filename"] == "dest.mp4"


# ---------------------------------------------------------------------------
# PV downloader: intent detection, menu flow, queue, reconciliation
# ---------------------------------------------------------------------------


def test_download_intent_detection():
    from app.bot.services import pv_downloader

    assert pv_downloader.extract_url("ببین https://youtu.be/xyz") == "https://youtu.be/xyz"
    assert pv_downloader.extract_url("www.youtube.com/watch?v=abc") == "https://www.youtube.com/watch?v=abc"
    assert pv_downloader.looks_like_download_request("https://youtu.be/xyz") is True
    assert pv_downloader.looks_like_download_request("لطفاً این کانال یوتیوب را دانلود کن") is True
    assert pv_downloader.looks_like_download_request("برام چند تا پست تمرین فوتبال دانلود کن") is True
    # A plain chat message must not be treated as a download request.
    assert pv_downloader.looks_like_download_request("سلام حالت چطوره؟") is False
    assert pv_downloader.looks_like_download_request("ویدیو چیه؟") is False
    # Questions that merely mention «download/video» must stay ordinary chat
    # (these exact shapes used to start the flow and get trapped at the menu).
    assert pv_downloader.looks_like_download_request("کی دوباره می‌تونم ویدیو بگیرم؟") is False
    assert pv_downloader.looks_like_download_request("چرا دانلود ویدیو نشد") is False
    assert pv_downloader.looks_like_download_request("چطور یوتیوب دانلود کنم؟") is False
    assert pv_downloader.looks_like_download_request("میشه یه ویدیو بگیرم؟") is False


def test_download_menu_invalid_answers_auto_escape(tmp_path, monkeypatch, db_factory):
    """Three unrecognised menu answers in a row close the form by themselves."""

    from app.bot.services import private_chat as pv
    from app.models.private_chat import PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    user = f"67{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            req = PvDownloadRequest(
                contact_id=contact.id,
                user_id=contact.user_id,
                peer_id=contact.peer_id,
                status="awaiting_kind",
                source_kind="url",
                source_ref="https://youtu.be/x",
            )
            db.add(req)
            await db.commit()

            # Unrecognised answers keep the form open, now with an escape hint.
            r1, i1 = await pv._handle_download_menu(db, contact, req, "بدون عدد")
            await db.commit()
            assert i1 == "download_kind_invalid" and req.status == "awaiting_kind"
            assert "لغو" in r1

            r2, i2 = await pv._handle_download_menu(db, contact, req, "؟؟؟")
            await db.commit()
            assert i2 == "download_kind_invalid" and req.status == "awaiting_kind"

            # The third closes the form so the chat can never get stuck.
            r3, i3 = await pv._handle_download_menu(db, contact, req, "بلا")
            await db.commit()
            assert i3 == "download_flow_escaped" and req.status == "cancelled"
            assert await pv._active_download_request(db, contact) is None

    asyncio.run(scenario())


def test_download_kind_count_and_tag_helpers():
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    # Content-kind hints are read from the first message.
    assert pv._kind_hint("بخش Shorts هاش رو برام بیار") == "short"
    assert pv._kind_hint("ویدیوهای بلند کانال را بده") == "long"
    assert pv._kind_hint("هر دو رو می‌خوام") == "any"
    assert pv._kind_hint("سلام خوبی؟") is None

    # YouTube channel tabs resolve shorts vs. long correctly.
    assert pv_downloader.channel_tab_url("https://www.youtube.com/@SinshinTV", "short").endswith(
        "/@SinshinTV/shorts"
    )
    assert (
        pv_downloader.channel_tab_url("https://www.youtube.com/@SinshinTV/shorts", "long")
        == "https://www.youtube.com/@SinshinTV/videos"
    )
    # A single video link is never rewritten.
    assert pv_downloader.channel_tab_url("https://youtu.be/abc", "short") == "https://youtu.be/abc"

    # Count resolution: last-N and explicit selections.
    entries = [{"title": f"p{i}"} for i in range(1, 8)]
    assert [e["title"] for e in pv._resolve_count("5", entries)] == ["p1", "p2", "p3", "p4", "p5"]
    assert [e["title"] for e in pv._resolve_count("1,3-4", entries)] == ["p1", "p3", "p4"]
    assert len(pv._resolve_count("همه", entries)) == 7
    assert pv._resolve_count("بدون عدد", entries) == []

    # Kind filtering.
    mixed = [{"is_short": True}, {"is_short": False}, {"is_short": True}]
    assert len(pv_downloader.filter_entries_by_kind(mixed, "short")) == 2
    assert len(pv_downloader.filter_entries_by_kind(mixed, "long")) == 1
    assert len(pv_downloader.filter_entries_by_kind(mixed, "any")) == 3

    # Caption + tag composition (tag goes under the caption).
    assert pv_downloader.compose_caption("کپشن", "🔸 @Kanal #tag") == "کپشن\n\n🔸 @Kanal #tag"
    assert pv_downloader.compose_caption("", "🔸 @Kanal") == "🔸 @Kanal"
    assert pv_downloader.compose_caption("کپشن", "") == "کپشن"


def _probe_stub(url):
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


def test_pv_downloader_menu_flow_and_queue(tmp_path, monkeypatch, db_factory):
    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    monkeypatch.setattr(pv_downloader, "probe", _probe_stub("https://youtu.be/chan"))

    async def fake_download(entry, *, quality, caption_lang=None, request_id="", max_height=None, token=None):
        root = Path(pv_downloader.download_root()) / request_id
        root.mkdir(parents=True, exist_ok=True)
        out = root / ((entry.get("id") or "x") + ".mp4")
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42x")
        return {
            "ok": True,
            "path": str(out),
            "file_name": out.name,
            "mime": "video/mp4",
            "size": out.stat().st_size,
            "title": entry.get("title"),
            "duration": entry.get("duration"),
            "is_short": bool(entry.get("is_short")),
            "subtitle_text": "",
        }

    async def fake_caption(engine, **kwargs):
        return "کپشن تست"

    monkeypatch.setattr(pv_downloader, "download_item", fake_download)
    monkeypatch.setattr(pv_downloader, "generate_caption", fake_caption)

    user = f"66{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})())
            contact.subscription_plan = "gold"  # tests the full-feature flow
            await db.commit()

            # 1) URL -> content-kind menu (short/long/any)
            reply, intent = await pv._start_download_request(db, contact, "https://youtu.be/chan", await pv.get_settings_row(db))
            await db.commit()
            assert intent == "download_kind_menu"
            req = await pv._active_download_request(db, contact)
            assert req is not None and req.status == "awaiting_kind"

            # 2) choose "any" -> range menu (gold plan: choose the range first)
            reply, intent = await pv._handle_download_menu(db, contact, req, "3")
            await db.commit()
            assert intent == "download_range_menu" and req.status == "awaiting_range"

            # 2b) pick the newest-2 range -> the list of that range is shown
            reply, intent = await pv._handle_download_menu(db, contact, req, "2")
            await db.commit()
            assert intent == "download_selection_menu" and req.status == "awaiting_selection"
            assert "پست‌های بازهٔ" in reply

            # 3) select both posts of the range -> quality menu
            reply, intent = await pv._handle_download_menu(db, contact, req, "همه")
            await db.commit()
            assert intent == "download_quality_menu" and req.status == "awaiting_quality"
            assert len((req.entries or {}).get("chosen") or []) == 2

            # 4) quality
            reply, intent = await pv._handle_download_menu(db, contact, req, "3")
            await db.commit()
            assert intent == "download_language_menu" and req.quality == "720"

            # 5) caption language (optional step) -> caption length menu
            reply, intent = await pv._handle_download_menu(db, contact, req, "1")
            await db.commit()
            assert intent == "download_caption_length_menu"
            assert req.status == "awaiting_caption_length"

            # 5a) caption length (بلند) -> header menu
            reply, intent = await pv._handle_download_menu(db, contact, req, "2")
            await db.commit()
            assert intent == "download_header_menu" and req.status == "awaiting_header"
            assert (req.entries or {}).get("caption_length") == "long"

            # 5b) include the link header -> destination menu
            reply, intent = await pv._handle_download_menu(db, contact, req, "بله")
            await db.commit()
            assert intent == "download_destination_menu" and req.status == "awaiting_destination"
            assert (req.entries or {}).get("header") is True

            # 5c) deliver to this PV (no external destination) -> tag menu
            reply, intent = await pv._handle_download_menu(db, contact, req, "نه")
            await db.commit()
            assert intent == "download_tag_menu" and req.status == "awaiting_tag"

            # 6) no tag -> the send-strategy question (the new final step)
            reply, intent = await pv._handle_download_menu(db, contact, req, "بدون تگ")
            await db.commit()
            assert intent == "download_send_strategy_menu"
            assert req.status == "awaiting_send_strategy"

            # 6b) "all at once" -> downloads start
            reply, intent = await pv._handle_download_menu(db, contact, req, "1")
            await db.commit()
            assert intent == "download_started"
            assert req.status == "downloading" and req.caption_lang == "fa"
            assert (req.entries or {}).get("send_strategy") == "all_first"

            from sqlalchemy import select as _select
            from app.models.private_chat import PvDownloadItem

            items = (await db.execute(_select(PvDownloadItem).where(PvDownloadItem.request_id == req.id))).scalars().all()
            assert len(items) == 2

            # 7) process the queue: ALL posts download first, then only the
            # FIRST one is queued for upload (strictly one-by-one sending).
            stats = await pv_downloader.process_download_queue(db, engine=None)
            await db.commit()
            await db.refresh(req)
            assert stats["queued"] == 1
            assert req.status == "queued"
            for it in items:
                await db.refresh(it)
                assert it.file_path and Path(it.file_path).exists()
                assert it.caption == "کپشن تست"
            assert items[0].status == "queued" and items[0].outbox_item_id
            assert items[1].status == "downloaded" and not items[1].outbox_item_id
            file_items = [
                o for o in bridge_service.read_outbox_items() if o.get("kind") == "file"
            ]
            assert len(file_items) == 1
            assert all(o.get("media_path") for o in file_items)

            # 8) reconcile: a real bridge result for post 1 marks it sent AND
            # only then queues post 2 (the chain never queues ahead).
            first = items[0]
            bridge_service.write_outbox_result(
                {"id": first.outbox_item_id, "ok": True, "mid": "7000", "message_id": 1, "kind": "file"}
            )
            changed = await pv_downloader.reconcile_download_items(db, commit=True)
            assert changed == 1
            await db.refresh(first)
            assert first.status == "sent" and first.sent_at is not None
            await db.refresh(items[1])
            assert items[1].status == "queued" and items[1].outbox_item_id
            file_items = [
                o for o in bridge_service.read_outbox_items() if o.get("kind") == "file"
            ]
            assert len(file_items) == 2

    asyncio.run(scenario())


def test_pv_download_count_range_and_rate_limit_helpers():
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    entries = [
        {
            "index": i,
            "id": f"id{i}",
            "url": f"https://youtu.be/id{i}",
            "title": f"پست {i}",
            "duration": 60,
            "is_short": False,
        }
        for i in range(1, 51)
    ]
    # A single number selects the newest N (well above the old cap of 10).
    assert len(pv._resolve_count("30", entries)) == 30
    # "20 تا 50" selects the explicit index range 20..50 (31 posts).
    picked = pv._resolve_count("20 تا 50", entries)
    assert len(picked) == 31
    assert picked[0]["index"] == 20 and picked[-1]["index"] == 50
    assert pv._resolve_count("همه", entries) == entries

    # Rate-limit detection + retry delay.
    assert pv_downloader.is_rate_limit_error("HTTP Error 429: Too Many Requests") is True
    assert pv_downloader.is_rate_limit_error("FLOOD_WAIT_312") is True
    assert pv_downloader.is_rate_limit_error("video unavailable") is False
    assert pv_downloader.retry_delay_seconds("FLOOD_WAIT_360") == 360

    # Destination link parsing: public username vs. invite link.
    assert pv._destination_keys("https://eitaa.com/destchan")["username"] == "destchan"
    assert pv._destination_keys("https://eitaa.com/joinchat/abc123")["username"] == ""

    # A skipped/off caption must not produce any caption text.
    assert asyncio.run(
        pv_downloader.generate_caption(object(), title="x", language="off")
    ) == ""


def test_pv_single_item_selection_and_range_gating():
    from app.bot.services import private_chat as pv

    entries = [{"title": f"p{i}"} for i in range(1, 11)]

    # Single-item selection uses explicit keywords; a bare number stays "last N".
    assert [e["title"] for e in pv._resolve_count("فقط 3", entries)] == ["p3"]
    assert [e["title"] for e in pv._resolve_count("شماره ۷", entries)] == ["p7"]
    assert [e["title"] for e in pv._resolve_count("#5", entries)] == ["p5"]
    assert [e["title"] for e in pv._resolve_count("پست 10", entries)] == ["p10"]
    assert len(pv._resolve_count("3", entries)) == 3
    # Out-of-range single is rejected, never invented.
    assert pv._resolve_count("فقط 99", entries) == []

    # Input classification.
    assert pv._classify_count_input("5") == "count"
    assert pv._classify_count_input("فقط 5") == "single"
    assert pv._classify_count_input("20 تا 50") == "range"
    assert pv._classify_count_input("1,3-5") == "range"
    assert pv._classify_count_input("همه") == "all"
    assert pv._classify_count_input("بدون عدد") == "invalid"

    # Range/all selections are refused when the plan lacks posting_ranges …
    assert pv._resolve_count("20 تا 50", entries, allow_ranges=False) == []
    assert pv._resolve_count("همه", entries, allow_ranges=False) == []
    # … but a plain count and a single post still work.
    assert len(pv._resolve_count("4", entries, allow_ranges=False)) == 4
    assert [e["title"] for e in pv._resolve_count("فقط 2", entries, allow_ranges=False)] == ["p2"]

    # Range-first window resolution (the range is picked before the list).
    assert pv._resolve_window("500 تا 600", 1000) == list(range(500, 601))
    assert pv._resolve_window("3", 10) == [1, 2, 3]
    assert pv._resolve_window("همه", 10) == list(range(1, 11))
    assert pv._resolve_window("1 تا 3", 10) == [1, 2, 3]
    assert pv._resolve_window("بدون عدد", 10) is None
    assert pv._resolve_window("50 تا 60", 10) is None  # outside 1..10

    # The plan catalog enables ranges for silver/gold only.
    from app.bot.services import subscriptions as subs

    assert subs.pv_features("free").get("posting_ranges") is False
    assert subs.pv_features("bronze").get("posting_ranges") is False
    assert subs.pv_features("silver").get("posting_ranges") is True
    assert subs.pv_features("gold").get("posting_ranges") is True


def test_pv_downloader_rate_limit_retry(tmp_path, monkeypatch, db_factory):
    from sqlalchemy import select as _select

    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.models.private_chat import PvDownloadItem

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    monkeypatch.setattr(pv_downloader, "probe", _probe_stub("https://youtu.be/chan"))

    calls = {"n": 0}

    async def flaky_download(entry, *, quality, caption_lang=None, request_id="", max_height=None, token=None):
        calls["n"] += 1
        root = Path(pv_downloader.download_root()) / request_id
        root.mkdir(parents=True, exist_ok=True)
        if calls["n"] == 1:
            return {
                "ok": False,
                "error": "download_failed",
                "message": "HTTP Error 429: Too Many Requests",
            }
        out = root / ((entry.get("id") or "x") + ".mp4")
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42x")
        return {
            "ok": True,
            "path": str(out),
            "file_name": out.name,
            "mime": "video/mp4",
            "size": out.stat().st_size,
            "title": entry.get("title"),
            "duration": entry.get("duration"),
            "is_short": bool(entry.get("is_short")),
            "subtitle_text": "",
        }

    async def fake_caption(engine, **kwargs):
        return "کپشن"

    monkeypatch.setattr(pv_downloader, "download_item", flaky_download)
    monkeypatch.setattr(pv_downloader, "generate_caption", fake_caption)

    user = f"67{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            req = pv.PvDownloadRequest(
                contact_id=contact.id,
                user_id=contact.user_id,
                peer_id=contact.peer_id,
                status="downloading",
                quality="best",
                caption_lang="fa",
                entries={"header": True, "tag": ""},
            )
            db.add(req)
            await db.flush()
            db.add(
                pv.PvDownloadItem(
                    request_id=req.id,
                    contact_id=contact.id,
                    user_id=contact.user_id,
                    peer_id=contact.peer_id,
                    position=1,
                    source_url="https://youtu.be/aaa",
                    source_id="aaa",
                    title="پست یک",
                    status="pending",
                )
            )
            await db.commit()

            # First pass: the provider rate-limits -> retry scheduled, not failed.
            stats = await pv_downloader.process_download_queue(db, engine=None)
            assert stats["retrying"] == 1 and stats["failed"] == 0
            item = (
                await db.execute(_select(PvDownloadItem).where(PvDownloadItem.request_id == req.id))
            ).scalar_one()
            await db.refresh(item)
            assert item.status == "retrying"
            assert item.result_detail.get("retry_count") == 1
            assert [o for o in bridge_service.read_outbox_items() if o.get("kind") == "file"] == []

            # Force the retry window to be due -> the download is retried and queued.
            item.result_detail = {
                **item.result_detail,
                "retry_after": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
            }
            await db.commit()
            stats = await pv_downloader.process_download_queue(db, engine=None)
            assert stats["queued"] == 1
            await db.refresh(item)
            assert item.status == "queued"
            await db.refresh(req)
            assert req.status == "queued"
            file_items = [o for o in bridge_service.read_outbox_items() if o.get("kind") == "file"]
            assert len(file_items) == 1

    asyncio.run(scenario())


def test_pv_download_destination_flow(tmp_path, monkeypatch, db_factory):
    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(
        tmp_path,
        dialogs=[
            {
                "peer_id": "-100500",
                "title": "کانال مقصد",
                "username": "destchan",
                "type": "channel",
                "member_count": 10,
            }
        ],
    )
    monkeypatch.setattr(pv_downloader, "probe", _probe_stub("https://youtu.be/chan"))

    async def fake_download(entry, *, quality, caption_lang=None, request_id="", max_height=None, token=None):
        root = Path(pv_downloader.download_root()) / request_id
        root.mkdir(parents=True, exist_ok=True)
        out = root / ((entry.get("id") or "x") + ".mp4")
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42x")
        return {
            "ok": True,
            "path": str(out),
            "file_name": out.name,
            "mime": "video/mp4",
            "size": out.stat().st_size,
            "title": entry.get("title"),
            "duration": entry.get("duration"),
            "is_short": bool(entry.get("is_short")),
            "subtitle_text": "",
        }

    async def fake_caption(engine, **kwargs):
        return "کپشن"

    monkeypatch.setattr(pv_downloader, "download_item", fake_download)
    monkeypatch.setattr(pv_downloader, "generate_caption", fake_caption)

    # Destination resolution uses only the live bridge dialog list.
    resolved = pv.resolve_destination("https://eitaa.com/destchan")
    assert resolved["ok"] is True and resolved["peer_id"] == "-100500"
    assert pv.resolve_destination("https://eitaa.com/does-not-exist")["ok"] is False

    user = f"68{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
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

            _, intent = await pv._handle_download_menu(db, contact, req, "3")  # any kind
            assert intent == "download_range_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "1")  # range: newest 1
            assert intent == "download_selection_menu"
            await pv._handle_download_menu(db, contact, req, "1")  # select post 1
            await pv._handle_download_menu(db, contact, req, "1")  # best quality
            _, intent = await pv._handle_download_menu(db, contact, req, "رد کردن")
            assert intent == "download_header_menu" and req.caption_lang == "off"
            _, intent = await pv._handle_download_menu(db, contact, req, "نه")
            assert intent == "download_destination_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "بله")
            assert intent == "download_destination_link_menu"
            _, intent = await pv._handle_download_menu(
                db, contact, req, "https://eitaa.com/destchan"
            )
            assert intent == "download_tag_menu"
            assert (req.entries or {}).get("destination", {}).get("peer_id") == "-100500"
            _, intent = await pv._handle_download_menu(db, contact, req, "بدون تگ")
            assert intent == "download_send_strategy_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "1")
            assert intent == "download_started"
            await db.commit()

            stats = await pv_downloader.process_download_queue(db, engine=None)
            assert stats["queued"] == 1
            outbox = bridge_service.read_outbox_items()
            file_items = [o for o in outbox if o.get("kind") == "file"]
            assert len(file_items) == 1
            assert file_items[0].get("target_peer_id") == "-100500"
            # Header was declined -> nothing is sent to the destination as text.
            assert all(
                not o.get("target_peer_id")
                for o in outbox
                if o.get("kind") == "send"
            )

    asyncio.run(scenario())


def test_pv_downloads_api_requires_admin(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    with TestClient(app) as client:
        _login(client)
        resp = client.get("/api/private/downloads")
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert "downloader" in data and "requests" in data and "items" in data

    viewer = f"viewer_{uuid.uuid4().hex[:8]}"
    with TestClient(app) as admin:
        _login(admin)
        created = admin.post(
            "/api/users",
            json={"username": viewer, "password": "StrongPass123!", "role": "viewer", "group_ids": []},
        )
        assert created.status_code == 200
    with TestClient(app) as guest:
        guest.post(
            "/dashboard/login",
            data={"username": viewer, "password": "StrongPass123!"},
            follow_redirects=False,
        )
        assert guest.get("/api/private/downloads").status_code == 403


# ---------------------------------------------------------------------------
# Fast PV pulse/reload + keepalive
# ---------------------------------------------------------------------------


def test_bridge_pv_pulse_skips_idle_dialogs(tmp_path, monkeypatch):
    """The 1s pulse skips PV dialogs with no new activity (cheap top_message check)."""

    _isolate_bridge(monkeypatch, tmp_path)
    mod = _load_bridge_module("pv_pulse_skip")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.self_id = "229009"
    runner.pv_config = {
        "enabled": True,
        "users": [
            {"user_id": "601", "enabled": True, "first_name": "خاموش"},
            {"user_id": "602", "enabled": True, "first_name": "فعال"},
        ],
    }
    # The fast dialog reload tells us the newest message of each PV.
    runner.state["pv_dialogs"] = [
        {"user_id": "601", "top_message": "9000"},
        {"user_id": "602", "top_message": "9600"},
    ]
    runner.cursors = {"pv:601": "9000", "pv:602": "9500"}

    poll_calls: list = []

    async def fake_js(expr, arg=None):
        if expr == mod.JS_POLL:
            poll_calls.append(arg.get("peerId"))
            return {
                "mids": ["9600"],
                "messages": [
                    {
                        "mid": "9600", "id": 1, "date": 1766200000, "from_id": "602",
                        "outgoing": False, "text": "سلام", "media": None,
                        "reply": None, "action": None,
                    }
                ],
                "users": {},
            }
        return None

    posted = []

    async def fake_post(peer_id, payload):
        posted.append(peer_id)
        return 200, {"intent": "chat", "reply": "سلام!"}, None

    async def fake_send(peer_id, text, *, reply_to_mid=None, timeout_ms=15000):
        return {"ok": True, "mid": "9700", "id": 2}

    runner.js = fake_js
    runner.post_private_webhook = fake_post
    runner._send_text = fake_send

    asyncio.run(runner.poll_private())

    # Idle dialog 601 was skipped with no history fetch; only 602 was polled.
    assert poll_calls == [602]
    assert posted == [602]
    assert runner.cursors["pv:602"] == "9600"
    assert runner.cursors["pv:601"] == "9000"


def test_bridge_refresh_pv_dialogs_stores_top_message(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    mod = _load_bridge_module("pv_reload_store")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.pv_config = {"enabled": True, "users": []}

    async def fake_js(expr, arg=None):
        if expr == mod.JS_PV_DIALOGS:
            return [
                {"user_id": "701", "title": "کاربر", "top_message": 12345, "unread_count": 2},
                {"user_id": "0", "title": "بی‌اعتبار"},
                {"peer_id": "702", "title": "دوم", "topMessage": "54321"},
            ]
        return None

    runner.js = fake_js
    asyncio.run(runner.refresh_pv_dialogs(force=True))

    stored = runner.state["pv_dialogs"]
    assert [str(d.get("user_id") or d.get("peer_id")) for d in stored] == ["701", "702"]
    assert runner.state["pv_dialogs_updated_at"]
    assert mod.PV_RELOAD_INTERVAL <= 5.0


def test_bridge_fast_pulse_and_keepalive_defaults(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    mod = _load_bridge_module("pv_pulse_defaults")
    # The user asked for a 1-second pulse and reload.
    assert mod.PV_POLL_INTERVAL == 1.0
    assert mod.PV_RELOAD_INTERVAL == 1.0
    assert mod.TICK_INTERVAL <= 0.5
    # Keepalive on by default, and the session body is separately named so the
    # supervisor can relaunch/reconnect it.
    assert mod.KEEPALIVE is True
    assert hasattr(mod.BridgeRunner, "_run_session")
    assert hasattr(mod.BridgeRunner, "refresh_pv_dialogs")


def test_bridge_group_lane_runs_groups_concurrently(tmp_path, monkeypatch):
    """Multi-task: a slow reply for one group must not block another group."""

    _isolate_bridge(monkeypatch, tmp_path)
    mod = _load_bridge_module("group_multitask")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.group_map = {
        "g1": {"peer_id": "-1001", "title": "A"},
        "g2": {"peer_id": "-1002", "title": "B"},
    }

    async def no_refresh(*_a, **_k):
        return None

    order: list = []

    async def fake_poll(group_id, binding):
        order.append(("start", group_id))
        await asyncio.sleep(0.2)
        order.append(("end", group_id))

    runner.refresh_dialogs = no_refresh
    runner._heartbeat_due = lambda _gid: False
    runner.poll_group = fake_poll

    async def run_lane():
        await runner._run_group_lane()
        for task in list(runner._group_tasks.values()):
            await task

    asyncio.run(run_lane())

    starts = [g for (kind, g) in order if kind == "start"]
    ends = [g for (kind, g) in order if kind == "end"]
    assert starts == ["g1", "g2"]
    # Both groups started before either finished => they ran concurrently.
    assert order.index(("start", "g2")) < order.index(("end", "g1"))
    assert sorted(ends) == ["g1", "g2"]


def test_bridge_group_lane_does_not_stack_same_group(tmp_path, monkeypatch):
    """A second lane pass must not start a duplicate poll for a busy group."""

    _isolate_bridge(monkeypatch, tmp_path)
    mod = _load_bridge_module("group_multitask_guard")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.group_map = {"g1": {"peer_id": "-1001", "title": "A"}}

    async def no_refresh(*_a, **_k):
        return None

    started: list = []

    async def fake_poll(group_id, binding):
        started.append(group_id)
        await asyncio.sleep(0.2)

    runner.refresh_dialogs = no_refresh
    runner._heartbeat_due = lambda _gid: False
    runner.poll_group = fake_poll

    async def run_two_passes():
        await runner._run_group_lane()
        await runner._run_group_lane()  # g1 is still running here
        for task in list(runner._group_tasks.values()):
            await task

    asyncio.run(run_two_passes())

    assert started == ["g1"]
    assert mod.GROUP_CONCURRENCY >= 1
    assert hasattr(mod.BridgeRunner, "_process_group")
    assert "_group_tasks" in runner.__dict__


# ---------------------------------------------------------------------------
# Download condition (gate): manual dashboard approval
# ---------------------------------------------------------------------------


def _probe_kind_stub(entries=None):
    async def _probe(_url, *, kind="any", limit=None):
        return {
            "ok": True,
            "kind": "playlist",
            "title": "کانال تست",
            "extractor": "Youtube",
            "entries": entries
            or [
                {"index": 1, "id": "aaa", "url": "https://youtu.be/aaa", "title": "پست یک", "duration": 120, "is_short": False},
                {"index": 2, "id": "bbb", "url": "https://youtu.be/bbb", "title": "پست دو", "duration": 60, "is_short": True},
            ],
        }

    return _probe


def test_pv_download_gate_flow(tmp_path, monkeypatch):
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    monkeypatch.setattr(pv_downloader, "probe_kind", _probe_kind_stub())
    peer = f"70{uuid.uuid4().int % 100000:05d}"
    base = {
        "event": "message",
        "private_chat": True,
        "peer_id": peer,
        "user_id": peer,
        "message_type": "text",
    }
    with TestClient(app) as client:
        _login(client)
        client.patch(
            "/api/private/settings",
            json={
                "enabled": True,
                "download_gate_enabled": True,
                "download_gate_text": "عضویت در کانال @example",
            },
        )
        # A download attempt before approval shows the condition and is queued.
        first = client.post(
            "/api/v1/webhook/eitaa/pv/" + peer,
            json={**base, "bridge_mid": "9101", "text": "دانلود https://youtu.be/xyz"},
            headers=_WEBHOOK_HEADERS,
        )
        data = first.json()
        assert data["intent"] == "download_gate_pending"
        assert "کانال @example" in data["reply"]

        pending = client.get("/api/private").json()["gate_pending_contacts"]
        mine = [c for c in pending if c["user_id"] == peer]
        assert mine, pending
        assert mine[0]["download_gate_note"]
        cid = mine[0]["id"]

        # Approve from the dashboard -> the downloader unlocks for this user.
        approved = client.post(
            f"/api/private/contacts/{cid}/gate", json={"approve": True}
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["contact"]["download_approved"] is True
        assert approved.json()["contact"]["download_gate_status"] == "approved"

        # Now the same user can start the download form normally.
        second = client.post(
            "/api/v1/webhook/eitaa/pv/" + peer,
            json={**base, "bridge_mid": "9102", "text": "دانلود https://youtu.be/xyz"},
            headers=_WEBHOOK_HEADERS,
        )
        assert second.json()["intent"] in {
            "download_kind_menu",
            "download_range_menu",
            "download_count_menu",
            "download_quality_menu",
        }

        # A rejected decision relocks the downloader.
        rejected = client.post(
            f"/api/private/contacts/{cid}/gate", json={"approve": False}
        )
        assert rejected.status_code == 200
        assert rejected.json()["contact"]["download_approved"] is False


# ---------------------------------------------------------------------------
# Ready / canned messages
# ---------------------------------------------------------------------------


def test_pv_canned_messages_crud_and_send(tmp_path, monkeypatch, db_factory):
    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    user = f"71{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, canned_enabled=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            contact.subscription_plan = "gold"  # ready messages are a gold add-on
            await db.commit()

            saved = await pv.save_canned_message(
                db, title="پیام تست", text="سلام از هربی", interval_minutes=30, enabled=True, commit=True
            )
            assert saved["ok"] is True
            message_id = saved["message"]["id"]
            assert saved["message"]["next_run_at"] is not None

            # Due -> sent to every active PV contact via the bridge outbox.
            result = await pv.process_due_canned_messages(db)
            await db.commit()
            assert result["sent"] == 1
            queued = [
                o
                for o in bridge_service.read_outbox_items()
                if o.get("kind") == "send" and o.get("pv_user_id") == user
            ]
            assert queued and "سلام از هربی" in queued[0]["text"]

            rows = await pv.list_canned_messages(db)
            assert rows[0].sent_count == 1
            assert rows[0].next_run_at > rows[0].last_sent_at

            # Not yet due -> nothing sent.
            assert (await pv.process_due_canned_messages(db))["sent"] == 0

            # Disable -> deleted.
            deleted = await pv.delete_canned_message(db, message_id, commit=True)
            assert deleted["ok"] is True
            assert await pv.list_canned_messages(db) == []

    asyncio.run(scenario())


def test_canned_messages_broadcast_to_all_groups(tmp_path, monkeypatch, db_factory):
    """Ready messages are group-wide too: queued to every active group even
    when PV delivery is switched off."""

    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv
    from app.models.group import Group

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    gid = str(uuid.uuid4())

    async def scenario():
        async with db_factory() as db:
            # PV disabled: groups must still get the broadcast.
            await pv.update_settings(db, enabled=False, commit=True)
            db.add(
                Group(
                    id=gid,
                    telegram_id="-1009876543210",
                    title="گروه همگانی",
                    type="supergroup",
                    is_active=True,
                )
            )
            await db.flush()
            await pv.save_canned_message(
                db,
                title="پیام گروهی",
                text="سلام گروه",
                interval_minutes=30,
                enabled=True,
                commit=True,
            )
            result = await pv.process_due_canned_messages(db)
            await db.commit()
            assert result["sent"] == 1
            queued = [
                o
                for o in bridge_service.read_outbox_items()
                if o.get("kind") == "send" and o.get("group_id") == gid
            ]
            assert queued and "سلام گروه" in queued[0]["text"]

    asyncio.run(scenario())


def test_pv_canned_messages_api_roundtrip(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    with TestClient(app) as client:
        _login(client)
        created = client.post(
            "/api/private/canned",
            json={"title": "ساعتی", "text": "یادآوری", "interval_minutes": 60, "enabled": False},
        )
        assert created.status_code == 200, created.text
        mid = created.json()["message"]["id"]
        listed = client.get("/api/private/canned").json()
        assert listed["count"] == 1
        patched = client.patch(
            f"/api/private/canned/{mid}", json={"enabled": True, "interval_minutes": 45}
        )
        assert patched.status_code == 200
        assert patched.json()["message"]["enabled"] is True
        assert patched.json()["message"]["interval_minutes"] == 45
        removed = client.delete(f"/api/private/canned/{mid}")
        assert removed.status_code == 200
        assert client.get("/api/private/canned").json()["count"] == 0


# ---------------------------------------------------------------------------
# Feature locks + Instagram + download intro
# ---------------------------------------------------------------------------


def test_pv_nontext_reply_lock(tmp_path, monkeypatch):
    from app.bot.services import private_chat as pv

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    peer = f"72{uuid.uuid4().int % 100000:05d}"
    base = {
        "event": "message",
        "private_chat": True,
        "peer_id": peer,
        "user_id": peer,
        "message_type": "photo",
        "media": {"kind": "photo"},
    }

    async def fake_analysis(payload, media_meta, text, engine):
        return ("🔎 تحلیل عکس: یک گربه.", "media_analysis")

    monkeypatch.setattr(pv, "_media_analysis_reply", fake_analysis)
    with TestClient(app) as client:
        _login(client)
        client.patch(
            "/api/private/settings",
            json={"enabled": True, "nontext_reply_enabled": False},
        )
        locked = client.post(
            "/api/v1/webhook/eitaa/pv/" + peer,
            json={**base, "bridge_mid": "9201"},
            headers=_WEBHOOK_HEADERS,
        )
        data = locked.json()
        assert data["intent"] == "nontext_locked"
        assert data["reply"] == ""

        # Re-enable -> photos are analysed automatically.
        client.patch("/api/private/settings", json={"nontext_reply_enabled": True})
        reopened = client.post(
            "/api/v1/webhook/eitaa/pv/" + peer,
            json={**base, "bridge_mid": "9202"},
            headers=_WEBHOOK_HEADERS,
        )
        assert reopened.json()["intent"] == "media_analysis"
        assert reopened.json()["reply"]


def test_download_platform_and_intro_and_instagram(tmp_path, monkeypatch, db_factory):
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    # Platform detection (YouTube vs. Instagram vs. other vs. text hints).
    assert pv_downloader.detect_platform("https://instagram.com/p/abc") == "instagram"
    assert pv_downloader.detect_platform("https://www.youtube.com/@c") == "youtube"
    assert pv_downloader.detect_platform("https://example.com/x") == "other"
    assert pv_downloader.detect_platform("موضوع اینستاگرام") == "instagram"
    assert pv_downloader.is_instagram_url("https://instagram.com/reel/1") is True

    monkeypatch.setattr(pv_downloader, "probe_kind", _probe_kind_stub())

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, commit=True)
            contact = await pv._auto_register_contact(
                db, "72001", type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            settings_row = await pv.get_settings_row(db)

            # Instagram is disabled for now (item 7): an Instagram link is
            # refused honestly instead of starting the form.
            reply, intent = await pv._start_download_request(
                db, contact, "پست‌های https://instagram.com/Page", settings_row
            )
            assert intent == "download_instagram_unavailable"
            assert "اینستاگرام" in reply
            await db.commit()

            # Instagram topic-only -> the same honest "unavailable" answer.
            contact.download_gate_status = "none"
            reply2, intent2 = await pv._start_download_request(
                db, contact, "دانلود ویدیوهای اینستاگرام", settings_row
            )
            assert intent2 == "download_instagram_unavailable"

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Part splitting (Eitaa ~20 MB single-file upload limit)
# ---------------------------------------------------------------------------


def test_pv_part_helpers():
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    # Part-size menu parsing (auto / minutes / MB, clamping, bare menu numbers).
    assert pv._resolve_parts("خودکار") == {"part_mode": "auto"}
    assert pv._resolve_parts("1") == {"part_mode": "auto"}
    assert pv._resolve_parts("auto") == {"part_mode": "auto"}
    assert pv._resolve_parts("18 مگ") == {"part_mode": "mb", "part_mb": 18.0}
    assert pv._resolve_parts("15 دقیقه") == {"part_mode": "minutes", "part_minutes": 15.0}
    assert pv._resolve_parts("10") == {"part_mode": "minutes", "part_minutes": 10.0}
    assert pv._resolve_parts("2") == {"ask": "minutes"}
    assert pv._resolve_parts("3") == {"ask": "mb"}
    assert pv._resolve_parts("چیزی نامعتبر") is None
    # An MB request above the cap is clamped to the cap.
    assert pv._resolve_parts("50 مگ") == {"part_mode": "mb", "part_mb": 20.0}

    # Byte cap + needs-split threshold.
    assert pv_downloader.part_cap_bytes(max_mb=20) == 20 * 1024 * 1024
    assert pv_downloader.needs_split(21 * 1024 * 1024, max_mb=20) is True
    assert pv_downloader.needs_split(19 * 1024 * 1024, max_mb=20) is False

    # Segment length: the cap is always enforced for auto/minutes.
    seg_auto = pv_downloader.compute_segment_seconds(
        100.0, 100 * 1024 * 1024, part_mode="auto", max_mb=20
    )
    assert seg_auto and seg_auto == pytest.approx(100.0 / 6, rel=0.05)
    seg_minutes = pv_downloader.compute_segment_seconds(
        100.0, 100 * 1024 * 1024, part_mode="minutes", part_minutes=5, max_mb=20
    )
    assert seg_minutes == seg_auto  # a 5-min part would exceed the cap -> cap wins
    seg_mb = pv_downloader.compute_segment_seconds(
        100.0, 100 * 1024 * 1024, part_mode="mb", part_mb=10, max_mb=20
    )
    assert seg_mb == pytest.approx(10.0)
    assert pv_downloader.compute_segment_seconds(None, 100 * 1024 * 1024, max_mb=20) is None

    # Only long content (or a single long video) triggers the question.
    from app.models.private_chat import PvDownloadRequest

    req_long = PvDownloadRequest(entries={"kind": "long"})
    req_any = PvDownloadRequest(entries={"kind": "any"})
    req_single = PvDownloadRequest(entries={"kind": "any", "single_long": True})
    assert pv._needs_part_question(req_long) is True
    assert pv._needs_part_question(req_single) is True
    assert pv._needs_part_question(req_any) is False

    # Part captions carry an index note only when there is more than one part.
    assert pv_downloader._part_caption("کپشن", 1, 1) == "کپشن"
    assert pv_downloader._part_caption("کپشن", 2, 3) == "کپشن\n\n📦 پارت 2 از 3"


def test_pv_download_long_parts_flow_and_reconcile(tmp_path, monkeypatch, db_factory):
    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    monkeypatch.setattr(pv_downloader, "probe", _probe_stub("https://youtu.be/chan"))

    async def fake_download(entry, *, quality, caption_lang=None, request_id="", max_height=None, token=None):
        root = Path(pv_downloader.download_root()) / request_id
        root.mkdir(parents=True, exist_ok=True)
        out = root / ((entry.get("id") or "x") + ".mp4")
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42x")
        return {
            "ok": True,
            "path": str(out),
            "file_name": out.name,
            "mime": "video/mp4",
            "size": 25 * 1024 * 1024,  # over the 20 MB cap -> must split
            "title": entry.get("title"),
            "duration": entry.get("duration"),
            "is_short": bool(entry.get("is_short")),
            "subtitle_text": "",
        }

    async def fake_caption(engine, **kwargs):
        return "کپشن تست"

    split_calls = []

    async def fake_split(path, *, duration=None, part_mode="auto", part_minutes=None, part_mb=None, max_mb=None, force=False):
        split_calls.append({"mode": part_mode, "mb": part_mb, "minutes": part_minutes})
        src = Path(path)
        folder = src.parent / f"{src.stem}_parts"
        folder.mkdir(parents=True, exist_ok=True)
        parts = []
        for i in (1, 2):
            part = folder / f"part_{i:03d}.mp4"
            part.write_bytes(b"p" * 32)
            parts.append(str(part))
        return {"ok": True, "parts": parts, "split": True, "mode": part_mode}

    monkeypatch.setattr(pv_downloader, "download_item", fake_download)
    monkeypatch.setattr(pv_downloader, "generate_caption", fake_caption)
    monkeypatch.setattr(pv_downloader, "split_media", fake_split)

    user = f"69{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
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

            # Long kind -> range menu.
            _, intent = await pv._handle_download_menu(db, contact, req, "2")
            await db.commit()
            assert intent == "download_range_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "1")  # newest 1
            await db.commit()
            assert intent == "download_selection_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "1")  # pick post 1
            await db.commit()
            assert intent == "download_quality_menu"

            # Quality -> the part-size question (long content).
            _, intent = await pv._handle_download_menu(db, contact, req, "1")  # best
            await db.commit()
            assert intent == "download_parts_menu" and req.status == "awaiting_parts"

            # Choose MB sizing -> the part-gap question (spacing around the part note).
            _, intent = await pv._handle_download_menu(db, contact, req, "18 مگ")
            await db.commit()
            assert intent == "download_part_gap_menu" and req.status == "awaiting_part_gap"
            assert (req.entries or {}).get("part_mode") == "mb"
            assert (req.entries or {}).get("part_mb") == 18.0

            # Part gap -> caption language.
            _, intent = await pv._handle_download_menu(db, contact, req, "۲")
            await db.commit()
            assert intent == "download_language_menu"
            assert (req.entries or {}).get("part_gap") == 3

            await pv._handle_download_menu(db, contact, req, "رد کردن")  # skip caption
            _, intent = await pv._handle_download_menu(db, contact, req, "نه")  # no header
            assert intent == "download_destination_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "نه")  # this PV
            assert intent == "download_tag_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "بدون تگ")
            assert intent == "download_send_strategy_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "2")  # فوری
            assert intent == "download_started"
            assert (req.entries or {}).get("send_strategy") == "stream"
            await db.commit()

            # Worker splits the oversized file and queues one file per part.
            stats = await pv_downloader.process_download_queue(db, engine=None)
            await db.commit()
            assert stats["queued"] == 1
            assert split_calls and split_calls[0]["mode"] == "mb"
            assert split_calls[0]["mb"] == 18.0

            from sqlalchemy import select as _select
            from app.models.private_chat import PvDownloadItem

            item = (
                await db.execute(
                    _select(PvDownloadItem).where(PvDownloadItem.request_id == req.id)
                )
            ).scalars().one()
            await db.refresh(item)
            assert item.status == "queued"
            parts = (item.result_detail or {}).get("parts")
            assert isinstance(parts, list) and len(parts) == 2
            # Chained sending: only the FIRST part is queued now.
            assert parts[0].get("outbox_id")
            assert not parts[1].get("outbox_id")
            assert not parts[1].get("queued")
            file_items = [o for o in bridge_service.read_outbox_items() if o.get("kind") == "file"]
            assert len(file_items) == 1
            assert all(o.get("media_path") for o in file_items)
            first_outbox_id = parts[0]["outbox_id"]

            # Confirming part 1 queues part 2 (and never more than one at a time).
            bridge_service.write_outbox_result(
                {"id": first_outbox_id, "ok": True, "mid": "1", "kind": "file"}
            )
            changed = await pv_downloader.reconcile_download_items(db, commit=True)
            await db.refresh(item)
            assert changed == 1 and item.status == "queued"
            parts = (item.result_detail or {}).get("parts")
            assert parts[0].get("ok") is True
            assert parts[1].get("outbox_id")
            file_items = [o for o in bridge_service.read_outbox_items() if o.get("kind") == "file"]
            assert len(file_items) == 2

            # Only after the second part also has a real ok result is it sent.
            bridge_service.write_outbox_result(
                {"id": parts[1]["outbox_id"], "ok": True, "mid": "2", "kind": "file"}
            )
            changed = await pv_downloader.reconcile_download_items(db, commit=True)
            await db.refresh(item)
            assert changed == 1 and item.status == "sent" and item.sent_at is not None

    asyncio.run(scenario())


def test_pv_split_media_real_ffmpeg(tmp_path):
    """Split a real (tiny) ffmpeg-generated clip; parts never exceed the cap."""

    from app.bot.services import pv_downloader

    if not pv_downloader.ffmpeg_available():
        pytest.skip("ffmpeg not available")

    out = tmp_path / "clip.mp4"
    subprocess.run(
        [
            pv_downloader.ffmpeg_path(),
            "-hide_banner", "-y",
            "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
            "-t", "2", "-g", "5", "-keyint_min", "5",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-b:v", "1500k",
            str(out),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    size = out.stat().st_size
    assert size > 0

    # A cap well above the file -> returned unchanged (no split).
    res_small = asyncio.run(
        pv_downloader.split_media(str(out), duration=2.0, max_mb=(size * 2) / (1024 * 1024))
    )
    assert res_small["ok"] is True and res_small["split"] is False
    assert res_small["parts"] == [str(out)]

    # A cap about half the file -> split into parts, each at/under the cap.
    cap_mb = (size * 0.5) / (1024 * 1024)
    res = asyncio.run(
        pv_downloader.split_media(
            str(out), duration=2.0, part_mode="mb", part_mb=cap_mb, max_mb=cap_mb
        )
    )
    assert res["ok"] is True and res["split"] is True
    cap_bytes = pv_downloader.part_cap_bytes(max_mb=cap_mb)
    assert res["parts"]
    for part in res["parts"]:
        assert Path(part).stat().st_size <= cap_bytes


def test_pv_ytdlp_error_classification_and_common_args(tmp_path, monkeypatch):
    """Common yt-dlp errors are classified and turned into honest Persian hints."""

    from app.bot.services import pv_downloader

    # Classification of the documented common errors.
    assert pv_downloader.is_bot_check_error("Sign in to confirm you're not a bot") is True
    assert pv_downloader.is_bot_check_error("Use --cookies-from-browser for auth") is True
    assert pv_downloader.is_forbidden_error("HTTP Error 403: Forbidden") is True
    assert pv_downloader.is_forbidden_error("missing a po token") is True
    assert pv_downloader.is_format_error("Requested format is not available") is True
    assert pv_downloader.is_retryable_download_error("Sign in to confirm you're not a bot") is True
    assert pv_downloader.is_retryable_download_error("Video unavailable") is False
    assert pv_downloader.classify_ytdlp_error("This video is unavailable") == "unavailable"
    assert pv_downloader.classify_ytdlp_error("not available in your country") == "geo_restricted"
    assert pv_downloader.classify_ytdlp_error("Sign in to confirm your age") == "age_restricted"

    bot_msg = pv_downloader.explain_download_error("Sign in to confirm you're not a bot")
    assert "ربات" in bot_msg and "کوکی" in bot_msg
    assert "boom" in pv_downloader.explain_download_error("boom")  # falls back to raw tail

    # YouTube gets player-client fallbacks (+ a progressive-format fallback);
    # other platforms do not.
    yt = pv_downloader._download_attempts("https://youtu.be/abc", "o.%(ext)s", quality="best")
    assert len(yt) >= 3
    assert any("--extractor-args" in a for argv in yt for a in argv)
    ig = pv_downloader._download_attempts("https://instagram.com/reel/x", "o.%(ext)s", quality="best")
    assert len(ig) == 1

    # A player client becomes a youtube extractor-arg.
    cmd = pv_downloader.download_command("https://youtu.be/abc", "o.%(ext)s", quality="720", player_client="ios")
    assert "youtube:player_client=ios" in cmd

    # Cookies: a cookies.txt file wins over a browser, else the browser is used.
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setattr(pv_downloader.settings, "PV_DOWNLOAD_COOKIES_FILE", str(cookie_file))
    monkeypatch.setattr(pv_downloader.settings, "PV_DOWNLOAD_COOKIES_FROM_BROWSER", "chrome")
    assert pv_downloader._cookies_args() == ["--cookies", str(cookie_file)]
    monkeypatch.setattr(pv_downloader.settings, "PV_DOWNLOAD_COOKIES_FILE", "")
    assert pv_downloader._cookies_args() == ["--cookies-from-browser", "chrome"]

    # Common args always carry the network retries (and a JS runtime when present).
    common = pv_downloader._common_args()
    assert "--retries" in common and "--socket-timeout" in common
    if pv_downloader.js_runtime_path():
        assert "--js-runtimes" in common


def test_pv_download_item_player_client_fallback(tmp_path, monkeypatch):
    """A bot-check on the first attempt is retried with another player client."""

    from app.bot.services import pv_downloader

    monkeypatch.setattr(pv_downloader.settings, "PV_DOWNLOAD_DIR", str(tmp_path / "dl"))
    calls = {"n": 0}
    folder = tmp_path / "dl" / "req1"

    async def fake_run(args, *, timeout, sleep=False, token=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return 1, "", "ERROR: [youtube] Sign in to confirm you're not a bot. Use --cookies"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "abc.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42x")
        return 0, "", ""

    monkeypatch.setattr(pv_downloader, "_run", fake_run)
    res = asyncio.run(
        pv_downloader.download_item(
            {"url": "https://youtu.be/abc", "id": "abc", "title": "t"},
            quality="best",
            caption_lang="fa",
            request_id="req1",
        )
    )
    assert res["ok"] is True and calls["n"] >= 2
    assert Path(res["path"]).exists()

    # When every attempt fails with a bot-check, an honest message is returned
    # and the raw text is preserved for the rate-limit scheduler.
    async def always_fail(args, *, timeout, sleep=False, token=None):
        return 1, "", "ERROR: Sign in to confirm you're not a bot."

    monkeypatch.setattr(pv_downloader, "_run", always_fail)
    failed = asyncio.run(
        pv_downloader.download_item(
            {"url": "https://youtu.be/x", "id": "x"},
            quality="best",
            request_id="req2",
        )
    )
    assert failed["ok"] is False and failed["error"] == "bot_check"
    assert "کوکی" in failed["message"] and "bot" in failed["raw_error"].casefold()


def test_pv_subtitle_429_never_fails_media(tmp_path, monkeypatch):
    """YouTube's auto-translated subtitle 429 (yt-dlp #13831) must not fail the
    media download: ``--ignore-errors`` keeps yt-dlp going and, defensively, a
    subtitle-only error with the media already on disk is treated as success."""

    from app.bot.services import pv_downloader

    sub_error = (
        "ERROR: Unable to download video subtitles for 'fa': "
        "HTTP Error 429: Too Many Requests"
    )
    # The subtitle failure is classified and explained honestly.
    assert pv_downloader.is_subtitle_error(sub_error) is True
    assert pv_downloader.classify_ytdlp_error(sub_error) == "subtitle"
    explain = pv_downloader.explain_download_error(sub_error)
    assert "زیرنویس" in explain and "ویدیو" in explain

    # Subtitle requests carry --ignore-errors (and an optional --sleep-subtitles).
    monkeypatch.setattr(pv_downloader.settings, "PV_DOWNLOAD_SLEEP_SUBTITLES", 0, raising=False)
    plain = pv_downloader.download_command(
        "https://youtu.be/abc", "o.%(ext)s", quality="best", subtitle_lang="fa"
    )
    assert "--ignore-errors" in plain
    assert "--sleep-subtitles" not in plain
    monkeypatch.setattr(pv_downloader.settings, "PV_DOWNLOAD_SLEEP_SUBTITLES", 60, raising=False)
    slept = pv_downloader.download_command(
        "https://youtu.be/abc", "o.%(ext)s", quality="best", subtitle_lang="fa"
    )
    idx = slept.index("--sleep-subtitles")
    assert slept[idx + 1] == "60.0" or slept[idx + 1].startswith("60")
    # No subtitle request -> no subtitle-only flags.
    no_sub = pv_downloader.download_command(
        "https://youtu.be/abc", "o.%(ext)s", quality="best"
    )
    assert "--ignore-errors" not in no_sub and "--write-auto-subs" not in no_sub

    # A subtitle-only failure that left the media on disk is reported as success.
    folder = tmp_path / "dl" / "req1"
    monkeypatch.setattr(pv_downloader.settings, "PV_DOWNLOAD_DIR", str(tmp_path / "dl"), raising=False)

    async def subtitle_fail(args, *, timeout, sleep=False, token=None):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "abc.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42x")
        return 1, "", sub_error

    monkeypatch.setattr(pv_downloader, "_run", subtitle_fail)
    res = asyncio.run(
        pv_downloader.download_item(
            {"url": "https://youtu.be/abc", "id": "abc", "title": "t"},
            quality="best",
            caption_lang="fa",
            request_id="req1",
        )
    )
    assert res["ok"] is True and Path(res["path"]).exists()


# ---------------------------------------------------------------------------
# Mid-flight download cancellation (chat + dashboard)
# ---------------------------------------------------------------------------


def test_pv_cancel_command_parsing():
    from app.bot.services import private_chat as pv

    # Whole-request cancel words.
    assert pv._parse_cancel_target("لغو") == ("all", None)
    assert pv._parse_cancel_target("توقف") == ("all", None)
    assert pv._parse_cancel_target("stop") == ("all", None)
    assert pv._parse_cancel_target("لغو دانلود") == ("all", None)
    assert pv._parse_cancel_target("لغو کل") == ("all", None)
    # Single-item cancel (ASCII + Persian digits, several word orders).
    assert pv._parse_cancel_target("لغو 14") == ("item", 14)
    assert pv._parse_cancel_target("لغو شماره 14") == ("item", 14)
    assert pv._parse_cancel_target("لغو پست ۱۴") == ("item", 14)
    assert pv._parse_cancel_target("لغو ویدیو 3") == ("item", 3)
    assert pv._parse_cancel_target("14 رو لغو کن") == ("item", 14)
    assert pv._parse_cancel_target("پست 5 را کنسل کن") == ("item", 5)
    # Ordinary chat / non-cancel text is never hijacked.
    assert pv._parse_cancel_target("سلام خوبی؟") is None
    assert pv._parse_cancel_target("ویدیو شماره 14") is None
    assert pv._parse_cancel_target("") is None

    assert pv._is_status_request("وضعیت دانلود") is True
    assert pv._is_status_request("دانلودها") is True
    assert pv._is_status_request("وضعیت دانلود عالیه") is False
    assert pv._is_status_request("سلام") is False


def test_pv_cancel_item_and_request(tmp_path, monkeypatch, db_factory):
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, "74001", type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            req = PvDownloadRequest(
                contact_id=contact.id, user_id=contact.user_id,
                peer_id=contact.peer_id, status="downloading", selected=[],
            )
            db.add(req)
            await db.flush()
            items = []
            for pos in range(1, 4):
                it = PvDownloadItem(
                    request_id=req.id, contact_id=contact.id, user_id=contact.user_id,
                    peer_id=contact.peer_id, position=pos, title=f"پست {pos}",
                    source_url=f"https://youtu.be/p{pos}", status="pending",
                )
                db.add(it)
                items.append(it)
            await db.commit()

            # Cancel one item only; the others stay untouched.
            res = await pv_downloader.cancel_download_item(db, items[1], reason="test")
            await db.commit()
            assert res["ok"] is True and res["status"] == "cancelled"
            await db.refresh(items[1])
            assert items[1].status == "cancelled"
            await db.refresh(items[0])
            assert items[0].status == "pending"
            # Re-cancelling a terminal item is an honest no-op.
            again = await pv_downloader.cancel_download_item(db, items[1], reason="x")
            assert again["ok"] is False

            # Whole-request cancel stops the remaining active items.
            summary = await pv_downloader.cancel_download_request(db, req, reason="test")
            await db.commit()
            assert summary["cancelled_items"] == 2
            for it in items:
                await db.refresh(it)
                assert it.status == "cancelled"
            await db.refresh(req)
            assert req.status == "cancelled"

    asyncio.run(scenario())


def test_pv_cancel_removes_queued_outbox(tmp_path, monkeypatch, db_factory):
    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, "74002", type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            req = PvDownloadRequest(
                contact_id=contact.id, user_id=contact.user_id,
                peer_id=contact.peer_id, status="downloading", selected=[],
            )
            db.add(req)
            await db.flush()
            media = tmp_path / "video.mp4"
            media.write_bytes(b"\x00\x00\x00\x18ftypmp42x")
            it = PvDownloadItem(
                request_id=req.id, contact_id=contact.id, user_id=contact.user_id,
                peer_id=contact.peer_id, position=1, title="v",
                source_url="https://youtu.be/v", status="queued",
                file_path=str(media), file_name="video.mp4", mime_type="video/mp4",
            )
            db.add(it)
            await db.flush()
            queued = bridge_service.enqueue_private_file(
                contact.user_id, contact.peer_id, media_path=str(media), caption="c",
                filename="video.mp4", mime="video/mp4", download_item_id=it.id,
            )
            it.outbox_item_id = str(queued["id"])
            await db.commit()
            assert any(o.get("id") == str(queued["id"]) for o in bridge_service.read_outbox_items())

            res = await pv_downloader.cancel_download_item(db, it, reason="test")
            await db.commit()
            assert res["removed_outbox"] == 1
            assert not any(
                o.get("id") == str(queued["id"]) for o in bridge_service.read_outbox_items()
            )
            assert it.status == "cancelled" and it.outbox_item_id is None

    asyncio.run(scenario())


def test_pv_handle_cancel_and_status_commands(tmp_path, monkeypatch, db_factory):
    from app.bot.services import private_chat as pv
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, "74003", type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            req = PvDownloadRequest(
                contact_id=contact.id, user_id=contact.user_id,
                peer_id=contact.peer_id, status="downloading", selected=[],
            )
            db.add(req)
            await db.flush()
            items = []
            for pos in range(1, 4):
                it = PvDownloadItem(
                    request_id=req.id, contact_id=contact.id, user_id=contact.user_id,
                    peer_id=contact.peer_id, position=pos, title=f"ویدیو {pos}",
                    source_url=f"https://youtu.be/v{pos}", status="pending",
                )
                db.add(it)
                items.append(it)
            await db.commit()

            reply, intent = await pv._handle_status_command(db, req)
            assert intent == "download_status"
            assert "1)" in reply and "3)" in reply and "ویدیو 2" in reply

            reply2, intent2 = await pv._handle_cancel_command(db, contact, req, "لغو 2")
            assert intent2 == "download_item_cancelled"
            await db.refresh(items[1])
            assert items[1].status == "cancelled"

            reply3, intent3 = await pv._handle_cancel_command(db, contact, req, "لغو 99")
            assert intent3 == "download_cancel_invalid"

            reply4, intent4 = await pv._handle_cancel_command(db, contact, req, "لغو")
            assert intent4 == "download_cancelled"
            await db.refresh(req)
            assert req.status == "cancelled"
            for it in items:
                await db.refresh(it)
                assert it.status == "cancelled"

    asyncio.run(scenario())


def test_pv_process_event_routes_cancel_while_downloading(tmp_path, monkeypatch, db_factory):
    from sqlalchemy import select as _select

    from app.bot.services import private_chat as pv
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest
    from app.schemas.chatbot import ChatbotEventRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    user = f"74{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            req = PvDownloadRequest(
                contact_id=contact.id, user_id=contact.user_id,
                peer_id=contact.peer_id, status="downloading", selected=[],
            )
            db.add(req)
            await db.flush()
            for pos in range(1, 16):
                db.add(
                    PvDownloadItem(
                        request_id=req.id, contact_id=contact.id, user_id=contact.user_id,
                        peer_id=contact.peer_id, position=pos, title=f"ویدیو {pos}",
                        source_url=f"https://youtu.be/v{pos}", status="pending",
                    )
                )
            await db.commit()
            req_id = req.id

            status_payload = ChatbotEventRequest(
                event="message", private_chat=True, peer_id=user, user_id=user,
                text="وضعیت دانلود", message_type="text", bridge_mid="c1",
            )
            out = await pv.process_private_event(db, user, status_payload, engine=None)
            assert out["intent"] == "download_status"
            assert "14" in out["reply"]

            cancel_payload = ChatbotEventRequest(
                event="message", private_chat=True, peer_id=user, user_id=user,
                text="لغو 14", message_type="text", bridge_mid="c2",
            )
            out2 = await pv.process_private_event(db, user, cancel_payload, engine=None)
            assert out2["intent"] == "download_item_cancelled"

            item14 = (
                await db.execute(
                    _select(PvDownloadItem).where(
                        PvDownloadItem.request_id == req_id,
                        PvDownloadItem.position == 14,
                    )
                )
            ).scalar_one()
            await db.refresh(item14)
            assert item14.status == "cancelled"
            # The other items are still pending (only #14 was cancelled).
            remaining = (
                await db.execute(
                    _select(PvDownloadItem).where(
                        PvDownloadItem.request_id == req_id,
                        PvDownloadItem.status == "pending",
                    )
                )
            ).scalars().all()
            assert len(remaining) == 14

    asyncio.run(scenario())


def test_pv_dashboard_cancel_endpoints(tmp_path, monkeypatch, db_factory):
    from app.api.deps import get_db
    from app.bot.services import private_chat as pv
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    user = f"75{uuid.uuid4().int % 100000:05d}"

    async def setup():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            req = PvDownloadRequest(
                contact_id=contact.id, user_id=contact.user_id,
                peer_id=contact.peer_id, status="downloading", selected=[],
            )
            db.add(req)
            await db.flush()
            it_one = PvDownloadItem(
                request_id=req.id, contact_id=contact.id, user_id=contact.user_id,
                peer_id=contact.peer_id, position=1, title="v1",
                source_url="https://youtu.be/v1", status="pending",
            )
            it_two = PvDownloadItem(
                request_id=req.id, contact_id=contact.id, user_id=contact.user_id,
                peer_id=contact.peer_id, position=2, title="v2",
                source_url="https://youtu.be/v2", status="pending",
            )
            db.add_all([it_one, it_two])
            await db.commit()
            return req.id, it_one.id, it_two.id

    req_id, item_one, item_two = asyncio.run(setup())

    async def get_status(item_id: str) -> str:
        async with db_factory() as db:
            it = await db.get(PvDownloadItem, item_id)
            await db.refresh(it)
            return str(it.status)

    # Point the app's DB dependency at the isolated factory so the real routes
    # are exercised without touching the shared session-wide engine.
    async def override_get_db():
        async with db_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            _login(client)
            # Cancel a single item from the dashboard.
            resp = client.post(f"/api/private/downloads/items/{item_one}/cancel")
            assert resp.status_code == 200 and resp.json()["ok"] is True
            assert asyncio.run(get_status(item_one)) == "cancelled"
            assert asyncio.run(get_status(item_two)) == "pending"

            # Cancel the whole request (cancels the remaining item).
            resp2 = client.post(f"/api/private/downloads/{req_id}/cancel")
            assert resp2.status_code == 200 and resp2.json()["ok"] is True
            assert asyncio.run(get_status(item_two)) == "cancelled"

            # Cancelling a missing item reports 404 honestly.
            assert client.post("/api/private/downloads/items/nope/cancel").status_code == 404
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_pv_part_caption_order_caption_then_part_then_tag():
    from app.bot.services import pv_downloader

    # caption -> «پارت i از N» -> tag (the tag is always last).
    assert pv_downloader._part_caption("کپشن", 1, 3, "‎#تگ من") == (
        "کپشن\n\n📦 پارت 1 از 3\n\n‎#تگ من"
    )
    # No tag: caption -> part only.
    assert pv_downloader._part_caption("کپشن", 2, 2) == "کپشن\n\n📦 پارت 2 از 2"
    # Single file (no split): caption -> tag (no part note).
    assert pv_downloader._part_caption("کپشن", 1, 1, "#tag") == "کپشن\n\n#tag"
    # Tag only, no caption.
    assert pv_downloader._part_caption("", 1, 2, "#tag") == "📦 پارت 1 از 2\n\n#tag"


def test_pv_part_caption_custom_part_gap():
    from app.bot.services import pv_downloader

    # part_gap=1 -> the note sits on the next line (no blank line) on both sides.
    assert pv_downloader._part_caption("کپشن", 1, 2, "#تگ", gap=2, part_gap=1) == (
        "کپشن\n📦 پارت 1 از 2\n#تگ"
    )
    # part_gap=3 -> two blank lines around the note.
    assert pv_downloader._part_caption("کپشن", 2, 3, "#تگ", gap=2, part_gap=3) == (
        "کپشن\n\n\n📦 پارت 2 از 3\n\n\n#تگ"
    )
    # A single (non-split) file ignores part_gap and keeps the caption → tag gap.
    assert pv_downloader._part_caption("کپشن", 1, 1, "#تگ", gap=2, part_gap=3) == (
        "کپشن\n\n#تگ"
    )


def test_pv_queue_parts_orders_caption_and_reuses_stored(tmp_path, monkeypatch):
    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import pv_downloader
    from app.models.private_chat import PvDownloadItem

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    media_dir = tmp_path / "media"
    monkeypatch.setenv("MEDIA_DIR", str(media_dir))

    item = PvDownloadItem(
        request_id="r1", contact_id="c1", user_id="1", peer_id="1",
        position=1, title="t", source_url="https://youtu.be/x", status="downloading",
    )
    parts = [
        {"path": str(media_dir / "a.mp4"), "name": "a.mp4", "mime": "video/mp4", "index": 1, "total": 2},
        {"path": str(media_dir / "b.mp4"), "name": "b.mp4", "mime": "video/mp4", "index": 2, "total": 2},
    ]
    records = pv_downloader._queue_parts(item, None, parts, "کپشن", tag="#تگ")
    assert [r["caption"] for r in records] == [
        "کپشن\n\n📦 پارت 1 از 2\n\n#تگ",
        "کپشن\n\n📦 پارت 2 از 2\n\n#تگ",
    ]
    # A re-send reuses the exact stored caption (never re-orders/re-tags).
    resent = pv_downloader._queue_parts(
        item, None, [{"path": parts[0]["path"], "name": "a.mp4", "mime": "video/mp4",
                      "index": 1, "total": 2, "caption": records[0]["caption"]}],
        "IGNORED", tag="#DIFFERENT",
    )
    assert resent[0]["caption"] == records[0]["caption"]


def test_pv_outbox_items_preserve_enqueue_order(tmp_path, monkeypatch):
    from app.bot.services import eitaa_bridge as bridge_service

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    ids = [
        str(bridge_service.enqueue_private_text(1, f"msg-{i}")["id"])
        for i in range(1, 26)
    ]
    read_ids = [str(o["id"]) for o in bridge_service.read_outbox_items()]
    # Files sort in creation order, so parts/posts are sent in the queued order.
    assert read_ids == ids


def test_pv_parse_selection_preserves_user_order():
    from app.bot.services import private_chat as pv

    # Plain list keeps the exact user order.
    assert pv._parse_selection("3,1,2", 5) == [3, 1, 2]
    # Descending range stays descending.
    assert pv._parse_selection("5-1", 5) == [5, 4, 3, 2, 1]
    # Ascending range stays ascending; duplicates dropped in first-seen order.
    assert pv._parse_selection("1 تا 3", 5) == [1, 2, 3]
    assert pv._parse_selection("2,2,1", 5) == [2, 1]


def test_pv_cookies_auto_browser_detection(monkeypatch):
    from app.bot.services import pv_downloader
    from app.core.config import settings

    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_FILE", "", raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_FROM_BROWSER", "", raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_AUTO_BROWSER", True, raising=False)
    monkeypatch.setattr(pv_downloader, "detect_cookie_browser", lambda: "chrome")
    assert pv_downloader._cookies_args() == ["--cookies-from-browser", "chrome"]

    # An explicit browser name wins over auto-detection.
    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_FROM_BROWSER", "firefox", raising=False)
    assert pv_downloader._cookies_args() == ["--cookies-from-browser", "firefox"]

    # Disabling auto-detection with nothing configured yields no cookie args.
    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_FROM_BROWSER", "", raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_AUTO_BROWSER", False, raising=False)
    assert pv_downloader._cookies_args() == []

    # The dashboard status surfaces the cookie state honestly.
    monkeypatch.setattr(pv_downloader, "detect_cookie_browser", lambda: None)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_AUTO_BROWSER", True, raising=False)
    status = pv_downloader.tool_status()
    assert status["cookies_auto_browser"] is True
    assert status["cookies_browser"] is None
    assert "concurrency" in status


def test_pv_process_queue_filters_request_ids(tmp_path, monkeypatch, db_factory):
    from sqlalchemy import select as _select

    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    monkeypatch.setattr(pv_downloader, "probe", _probe_stub("https://youtu.be/chan"))

    async def fake_download(entry, *, quality, caption_lang=None, request_id="", max_height=None, token=None):
        root = Path(pv_downloader.download_root()) / request_id
        root.mkdir(parents=True, exist_ok=True)
        out = root / ((entry.get("id") or "x") + ".mp4")
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42x")
        return {
            "ok": True,
            "path": str(out),
            "file_name": out.name,
            "mime": "video/mp4",
            "size": out.stat().st_size,
            "title": entry.get("title"),
            "duration": entry.get("duration"),
            "is_short": bool(entry.get("is_short")),
            "subtitle_text": "",
        }

    async def fake_caption(engine, **kwargs):
        return "کپشن"

    monkeypatch.setattr(pv_downloader, "download_item", fake_download)
    monkeypatch.setattr(pv_downloader, "generate_caption", fake_caption)

    async def _make_downloading(db, contact, user):
        req = PvDownloadRequest(
            contact_id=contact.id,
            user_id=contact.user_id,
            peer_id=user,
            status="downloading",
            source_ref="https://youtu.be/chan",
            entries={
                "plan": "gold",
                "chosen": [
                    {"index": 1, "id": "a", "url": "https://youtu.be/a", "title": "A", "duration": 10, "is_short": False}
                ],
                "tag": "",
                "header": False,
                "destination": None,
            },
        )
        db.add(req)
        await db.flush()
        item = PvDownloadItem(
            request_id=req.id,
            contact_id=contact.id,
            user_id=contact.user_id,
            peer_id=user,
            position=1,
            source_url="https://youtu.be/a",
            title="A",
            status="pending",
        )
        db.add(item)
        await db.commit()
        return req

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(db, "67" + uuid.uuid4().hex[:6], type("P", (), {"first_name": "ت", "last_name": None, "username": None})())
            await db.commit()
            req1 = await _make_downloading(db, contact, contact.peer_id)
            req2 = await _make_downloading(db, contact, contact.peer_id)

            # Only req1 is processed when request_ids is given.
            stats = await pv_downloader.process_download_queue(
                db, engine=None, request_ids=[req1.id]
            )
            await db.commit()
            assert stats["queued"] == 1

            await db.refresh(req1)
            await db.refresh(req2)
            assert req1.status == "queued"
            assert req2.status == "downloading"  # untouched, still waiting its turn

            items2 = (
                await db.execute(_select(PvDownloadItem).where(PvDownloadItem.request_id == req2.id))
            ).scalars().all()
            assert all(i.status == "pending" for i in items2)

            # An empty filter is a no-op (never processes everything).
            assert await pv_downloader.process_download_queue(db, request_ids=[]) == {
                "processed": 0,
                "queued": 0,
                "failed": 0,
                "retrying": 0,
            }

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Per-user download limit + saved presets/queue + custom extractor + cookies
# ---------------------------------------------------------------------------


def test_pv_set_download_limit_override(tmp_path, monkeypatch, db_factory):
    from app.bot.services import private_chat as pv
    from app.bot.services import subscriptions

    _isolate_bridge(monkeypatch, tmp_path)

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, "68" + uuid.uuid4().hex[:6],
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            await db.commit()
            plan_limit = subscriptions.pv_monthly_limit(contact)

            # A dashboard override wins over the plan limit.
            res = await pv.set_download_limit(db, contact.id, action="set", value=12)
            assert res["ok"]
            assert res["contact"]["download_limit_override"] == 12
            assert subscriptions.effective_pv_monthly_limit(contact) == 12

            # increase/decrease move by the step.
            await pv.set_download_limit(db, contact.id, action="increase", step=5)
            assert contact.download_limit_override == 17
            await pv.set_download_limit(db, contact.id, action="decrease", step=5)
            assert contact.download_limit_override == 12

            # decrease never goes below zero.
            await pv.set_download_limit(db, contact.id, action="decrease", step=999)
            assert contact.download_limit_override == 0
            # 0 = unlimited (not a hard zero).
            assert subscriptions.effective_pv_monthly_limit(contact) == 0

            # reset drops the override so the plan limit applies again.
            await pv.set_download_limit(db, contact.id, action="reset")
            assert contact.download_limit_override is None
            assert subscriptions.effective_pv_monthly_limit(contact) == plan_limit

            # reset_usage restarts the month's counter from now.
            await pv.set_download_limit(db, contact.id, action="reset_usage")
            assert contact.download_quota_reset_at is not None

    asyncio.run(scenario())


def test_pv_presets_save_match_and_default(tmp_path, monkeypatch, db_factory):
    from app.bot.services import pv_presets
    from app.bot.services import private_chat as pv

    _isolate_bridge(monkeypatch, tmp_path)

    async def scenario():
        async with db_factory() as db:
            user = "69" + uuid.uuid4().hex[:6]
            saved = await pv_presets.save_preset(
                db,
                name="شورت‌های من",
                source_ref="https://youtu.be/chan",
                count_spec="3",
                settings={"quality": "720", "caption_lang": "fa", "tag": "🔸 @Kanal"},
            )
            assert saved["ok"]
            # A default profile for this user.
            await pv_presets.save_preset(
                db,
                name="پیش‌فرض کاربر",
                owner_user_id=user,
                is_default=True,
                settings={"quality": "480"},
            )

            rows = await pv_presets.list_presets(db, user)
            assert len(rows) == 2

            # Match by exact name and by «دانلود ۱» numbering.
            by_name = await pv_presets.match_preset(db, user, "شورت‌های من")
            assert by_name is not None and by_name.name == "شورت‌های من"
            by_number = await pv_presets.match_preset(db, user, "دانلود 1")
            assert by_number is not None
            assert await pv_presets.match_preset(db, user, "سلام خوبی؟") is None

            default = await pv_presets.default_preset_for(db, user)
            assert default is not None and default.name == "پیش‌فرض کاربر"

            # Renaming keeps a single default per owner.
            await pv_presets.save_preset(
                db, name="پیش‌فرض دوم", owner_user_id=user, is_default=True
            )
            rows = await pv_presets.list_presets(db, user)
            defaults = [r for r in rows if r.is_default]
            assert len(defaults) == 1

            # Delete.
            removed = await pv_presets.delete_preset(db, by_name.id)
            assert removed["ok"]

    asyncio.run(scenario())


def test_pv_run_preset_without_menu(tmp_path, monkeypatch, db_factory):
    from sqlalchemy import select as _select

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader, pv_presets
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    monkeypatch.setattr(pv_downloader, "probe", _probe_stub("https://youtu.be/chan"))

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, "70" + uuid.uuid4().hex[:6],
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            await db.commit()
            saved = await pv_presets.save_preset(
                db,
                name="پریست دو پست",
                source_ref="https://youtu.be/chan",
                count_spec="2",
                settings={"quality": "720", "caption_lang": "off"},
            )
            preset = await pv_presets.get_preset(db, saved["preset"]["id"])
            settings_row = await pv.get_settings_row(db)

            reply, intent = await pv._run_preset(db, contact, settings_row, preset, "پریست دو پست")
            await db.commit()
            assert intent == "download_started", reply
            assert "دانلود" in reply

            req = (
                await db.execute(
                    _select(PvDownloadRequest).where(PvDownloadRequest.contact_id == contact.id)
                )
            ).scalars().first()
            assert req is not None and req.status == "downloading"
            assert req.quality == "720"
            assert req.caption_lang == "off"

            items = (
                await db.execute(_select(PvDownloadItem).where(PvDownloadItem.request_id == req.id))
            ).scalars().all()
            assert len(items) == 2
            await db.refresh(preset)
            assert preset.run_count == 1

    asyncio.run(scenario())


def test_pv_link_queue_uses_default_profile(tmp_path, monkeypatch, db_factory):
    from sqlalchemy import select as _select

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader, pv_presets
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    monkeypatch.setattr(pv_downloader, "probe", _probe_stub("https://youtu.be/chan"))

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, "71" + uuid.uuid4().hex[:6],
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            await db.commit()
            await pv_presets.save_preset(
                db,
                name="پروفایل پیش‌فرض",
                owner_user_id=contact.user_id,
                is_default=True,
                count_spec="1",
                settings={"quality": "480"},
            )
            default = await pv_presets.default_preset_for(db, contact.user_id)
            profile = dict(default.settings)
            profile["count_spec"] = default.count_spec
            settings_row = await pv.get_settings_row(db)

            reply, intent = await pv._run_link_queue(
                db,
                contact,
                settings_row,
                ["https://youtu.be/one", "https://youtu.be/two"],
                profile,
            )
            await db.commit()
            assert intent == "download_started", reply

            req = (
                await db.execute(
                    _select(PvDownloadRequest).where(PvDownloadRequest.contact_id == contact.id)
                )
            ).scalars().first()
            assert req is not None
            assert (req.entries or {}).get("queue") is True
            items = (
                await db.execute(_select(PvDownloadItem).where(PvDownloadItem.request_id == req.id))
            ).scalars().all()
            assert len(items) == 2
            assert all(i.quality == "480" for i in items)

    asyncio.run(scenario())


def test_pv_custom_extractor_parse_and_pick(monkeypatch, tmp_path):
    import json as _json

    from app.bot.services import pv_custom

    assert pv_custom.is_supported("https://www.youtube.com/watch?v=abc")
    assert pv_custom.is_supported("https://youtu.be/abc")
    assert not pv_custom.is_supported("https://instagram.com/p/x")

    player = {
        "playabilityStatus": {"status": "OK"},
        "videoDetails": {"title": "ویدیوی تست"},
        "streamingData": {
            "formats": [
                {"mimeType": "video/mp4", "height": 360, "url": "https://x/360", "audioQuality": "AUDIO_QUALITY_LOW"},
                {"mimeType": "video/mp4", "height": 720, "url": "https://x/720", "audioQuality": "AUDIO_QUALITY_MEDIUM"},
            ],
            "adaptiveFormats": [
                {"mimeType": "video/webm", "height": 1080, "url": "https://x/1080video"},
            ],
        },
    }
    html = "<script>var ytInitialPlayerResponse = " + _json.dumps(player) + ";</script>"
    info = pv_custom.extract_info(html, max_height=720)
    assert info["ok"]
    assert info["url"] == "https://x/720"
    assert info["title"] == "ویدیوی تست"

    # Adaptive-only videos honestly return no progressive URL.
    adaptive_only = {
        "playabilityStatus": {"status": "OK"},
        "streamingData": {
            "adaptiveFormats": [
                {"mimeType": "video/webm", "height": 1080, "url": "https://x/v"},
            ]
        },
    }
    html2 = "<script>ytInitialPlayerResponse = " + _json.dumps(adaptive_only) + ";</script>"
    assert pv_custom.extract_info(html2)["ok"] is False

    # A bot wall is reported, not bypassed.
    bot = {
        "playabilityStatus": {"status": "LOGIN_REQUIRED", "reason": "Sign in to confirm you're not a bot"},
    }
    html3 = "<script>ytInitialPlayerResponse = " + _json.dumps(bot) + ";</script>"
    blocked = pv_custom.extract_info(html3)
    assert blocked["ok"] is False
    assert blocked["error"] == "unplayable"


def test_pv_write_and_detect_managed_cookies(tmp_path, monkeypatch):
    from app.bot.services import pv_downloader
    from app.core.config import settings

    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_FILE", "", raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_FROM_BROWSER", "", raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_DIR", str(tmp_path / "dl"), raising=False)
    monkeypatch.setattr(pv_downloader, "detect_cookie_browser", lambda: None)

    assert pv_downloader.cookies_source() is None
    saved = pv_downloader.write_managed_cookies("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tX\tY\n")
    assert saved["ok"]
    assert Path(saved["path"]).is_file()
    assert saved["lines"] == 2
    assert pv_downloader._cookies_args() == ["--cookies", saved["path"]]
    assert pv_downloader.cookies_source() == saved["path"]
    assert pv_downloader.tool_status()["cookies_source"] == saved["path"]

    # Empty content is refused honestly.
    assert pv_downloader.write_managed_cookies("   ")["ok"] is False


def test_pv_cookie_copy_error_detection_and_fallback(tmp_path, monkeypatch):
    from app.bot.services import pv_downloader
    from app.core.config import settings

    # Detection + classification of yt-dlp issue #7271.
    raw = (
        "ERROR: Could not copy Chrome cookie database. See "
        "https://github.com/yt-dlp/yt-dlp/issues/7271 for more info"
    )
    assert pv_downloader.is_cookie_copy_error(raw)
    assert pv_downloader.is_cookie_copy_error("Could not copy Firefox cookie database")
    assert not pv_downloader.is_cookie_copy_error("Sign in to confirm you're not a bot")
    assert pv_downloader.classify_ytdlp_error(raw) == "cookie_copy"
    explained = pv_downloader.explain_download_error(raw)
    assert "cookies.txt" in explained and "فایرفاکس" in explained

    # A live-browser cookie read is dropped when browser=False, but a cookies.txt
    # file is still honoured (a plain file copy never hits the browser DB lock).
    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_FILE", "", raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_FROM_BROWSER", "", raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_DIR", str(tmp_path / "dl"), raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_COOKIES_AUTO_BROWSER", True, raising=False)
    monkeypatch.setattr(pv_downloader, "detect_cookie_browser", lambda: "chrome")
    assert pv_downloader._cookies_args() == ["--cookies-from-browser", "chrome"]
    assert pv_downloader._cookies_args(browser=False) == []
    assert "--cookies-from-browser" in pv_downloader._common_args()
    assert "--cookies-from-browser" not in pv_downloader._common_args(cookies_from_browser=False)

    saved = pv_downloader.write_managed_cookies(
        "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tA\tB\n"
    )
    assert saved["ok"]
    assert pv_downloader._cookies_args(browser=False) == ["--cookies", saved["path"]]

    # The fallback retries once without the live-browser read.
    calls = []

    async def fake_run(args, *, timeout, sleep=False, token=None, cookies_from_browser=True):
        calls.append(cookies_from_browser)
        if len(calls) == 1:
            return 1, "", raw
        return 0, "ok", ""

    monkeypatch.setattr(pv_downloader, "_run", fake_run)
    code, out, _ = asyncio.run(pv_downloader._run_with_cookie_fallback(["x"], timeout=5))
    assert code == 0 and out == "ok"
    assert calls == [True, False]


def test_pv_limit_presets_cookies_api_roundtrip(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    with TestClient(app) as client:
        _login(client)
        added = client.post("/api/private/contacts", json={"user_id": "777777", "note": "تست"})
        assert added.status_code == 200, added.text
        cid = added.json()["contact"]["id"]

        # Limit priority: increase/decrease/reset via the dashboard control.
        inc = client.post(f"/api/private/contacts/{cid}/limit", json={"action": "increase", "step": 7})
        assert inc.status_code == 200, inc.text
        assert inc.json()["contact"]["download_limit_override"] is not None
        reset = client.post(f"/api/private/contacts/{cid}/limit", json={"action": "reset"})
        assert reset.status_code == 200
        assert reset.json()["contact"]["download_limit_override"] is None

        # Presets CRUD.
        created = client.post(
            "/api/private/presets",
            json={"name": "آمادهٔ من", "source_ref": "https://youtu.be/x", "count_spec": "3",
                  "settings": {"quality": "720"}},
        )
        assert created.status_code == 200, created.text
        pid = created.json()["preset"]["id"]
        listed = client.get("/api/private/presets").json()
        assert listed["count"] == 1
        patched = client.patch(f"/api/private/presets/{pid}", json={"is_default": True})
        assert patched.status_code == 200
        assert patched.json()["preset"]["is_default"] is True
        removed = client.delete(f"/api/private/presets/{pid}")
        assert removed.status_code == 200
        assert client.get("/api/private/presets").json()["count"] == 0

        # Cookies status + upload.
        status = client.get("/api/private/cookies").json()
        assert status["ok"] is True
        up = client.post(
            "/api/private/cookies",
            json={"content": "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tA\tB\n"},
        )
        assert up.status_code == 200, up.text
        assert up.json()["ok"] is True


def test_pv_download_back_navigation_and_selection_echo(tmp_path, monkeypatch, db_factory):
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    monkeypatch.setattr(pv_downloader, "probe", _probe_stub("https://youtu.be/chan"))

    user = f"71{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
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

            # kind -> range
            _, intent = await pv._handle_download_menu(db, contact, req, "3")
            assert intent == "download_range_menu" and req.status == "awaiting_range"

            # «قبلی» steps back to the kind menu.
            _, intent = await pv._handle_download_menu(db, contact, req, "قبلی")
            assert intent == "download_kind_menu" and req.status == "awaiting_kind"

            # Go forward again, then choose the range: the list of that range is shown.
            await pv._handle_download_menu(db, contact, req, "3")
            reply, intent = await pv._handle_download_menu(db, contact, req, "1 تا 2")
            assert intent == "download_selection_menu" and req.status == "awaiting_selection"
            assert "پست‌های بازهٔ" in reply
            assert (req.entries or {}).get("window") == [1, 2]

            # Pick both posts -> quality; the selection is echoed first.
            reply, intent = await pv._handle_download_menu(db, contact, req, "همه")
            assert intent == "download_quality_menu"
            assert "پست‌های انتخابی" in reply and "2 مورد" in reply
            assert len((req.entries or {}).get("chosen") or []) == 2

            # Back from quality returns to the selection list.
            _, intent = await pv._handle_download_menu(db, contact, req, "قبلی")
            assert intent == "download_selection_menu" and req.status == "awaiting_selection"

    asyncio.run(scenario())


def test_pv_range_first_then_list_then_select(tmp_path, monkeypatch, db_factory):
    """The user picks the range first, the list of that range is shown, then a
    single/group/total selection is made from inside the range."""

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    async def _probe(_url, **_kwargs):
        return {
            "ok": True,
            "kind": "playlist",
            "title": "کانال بزرگ",
            "entries": [
                {
                    "index": i,
                    "id": f"v{i:04d}",
                    "url": f"https://youtu.be/v{i:04d}",
                    "title": f"پست {i}",
                    "duration": 90,
                    "is_short": False,
                }
                for i in range(1, 601)
            ],
        }

    monkeypatch.setattr(pv_downloader, "probe", _probe)
    user = f"75{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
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

            # kind -> range menu
            _, intent = await pv._handle_download_menu(db, contact, req, "3")
            assert intent == "download_range_menu"

            # Range 500..600 -> the list of exactly that range is shown.
            reply, intent = await pv._handle_download_menu(db, contact, req, "500 تا 600")
            assert intent == "download_selection_menu"
            assert req.status == "awaiting_selection"
            assert (req.entries or {}).get("window") == list(range(500, 601))
            assert "بازهٔ 500 تا 600" in reply
            assert "500)" in reply and "پست 500" in reply

            # A single post from inside the range.
            _, intent = await pv._handle_download_menu(db, contact, req, "فقط 550")
            assert intent == "download_quality_menu"
            chosen = (req.entries or {}).get("chosen") or []
            assert len(chosen) == 1 and chosen[0]["title"] == "پست 550"

            # Back to the selection list, then a group/range pick.
            _, intent = await pv._handle_download_menu(db, contact, req, "قبلی")
            assert intent == "download_selection_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "500 تا 502")
            assert intent == "download_quality_menu"
            chosen = (req.entries or {}).get("chosen") or []
            assert [c["title"] for c in chosen] == ["پست 500", "پست 501", "پست 502"]

            # A number outside the window is refused.
            await pv._handle_download_menu(db, contact, req, "قبلی")  # back to selection
            _, intent = await pv._handle_download_menu(db, contact, req, "40")
            assert intent == "download_selection_out_of_range"
            assert req.status == "awaiting_selection"

    asyncio.run(scenario())


def test_pv_range_step_enumerates_whole_channel(tmp_path, monkeypatch, db_factory):
    """At the range step the bot enumerates the whole channel (limit=0) and
    announces the real total before the user picks a window."""

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    limits = []

    async def _probe_kind(_url, *, kind="any", limit=None):
        limits.append(limit)
        size = 800 if limit == 0 else 6
        return {
            "ok": True,
            "kind": "playlist",
            "title": "کانال بزرگ",
            "capped": limit != 0,
            "entries": [
                {
                    "index": i,
                    "id": f"v{i:04d}",
                    "url": f"https://youtu.be/v{i:04d}",
                    "title": f"پست {i}",
                    "duration": 90,
                    "is_short": False,
                }
                for i in range(1, size + 1)
            ],
        }

    monkeypatch.setattr(pv_downloader, "probe_kind", _probe_kind)
    user = f"76{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            req = pv.PvDownloadRequest(
                contact_id=contact.id,
                user_id=contact.user_id,
                peer_id=contact.peer_id or contact.user_id,
                status="awaiting_range",
                source_kind="url",
                source_ref="https://youtu.be/chan",
                selected=[],
                entries={"kind": "long"},
            )
            db.add(req)
            await db.flush()

            ok = await pv._prepare_range_entries(req, "long")
            assert ok is True
            assert 0 in limits  # a full enumeration was requested
            assert (req.entries or {}).get("enum_all") is True

            text = pv._range_menu_text(req)
            assert "800" in text
            assert "بررسی" in text

    asyncio.run(scenario())


def test_pv_range_reports_total_when_kind_tab_missing(tmp_path, monkeypatch, db_factory):
    """A shorts-only channel where the user picked «بلند» still reports the real
    total and lists the base channel posts (never a stale capped list)."""

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    SHORTS = 3032

    async def _probe_kind(_url, *, kind="any", limit=None):
        if kind == "long":
            # The /videos tab does not exist for this channel.
            return {"ok": False, "error": "probe_failed", "message": "no videos tab"}
        size = SHORTS if limit == 0 else 6
        return {
            "ok": True,
            "kind": "playlist",
            "title": "کانال شورت",
            "capped": limit != 0,
            "header_count": SHORTS,
            "entries": [
                {
                    "index": i,
                    "id": f"s{i:04d}",
                    "url": f"https://www.youtube.com/shorts/s{i:04d}",
                    "title": f"شورت {i}",
                    "duration": 30,
                    "is_short": True,
                }
                for i in range(1, size + 1)
            ],
        }

    monkeypatch.setattr(pv_downloader, "probe_kind", _probe_kind)
    user = f"78{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            req = pv.PvDownloadRequest(
                contact_id=contact.id,
                user_id=contact.user_id,
                peer_id=contact.peer_id or contact.user_id,
                status="awaiting_kind",
                source_kind="url",
                source_ref="https://www.youtube.com/@SinShinTV",
                selected=[],
                entries={"kind": "long"},
            )
            db.add(req)
            await db.flush()

            ok = await pv._prepare_range_entries(req, "long")
            assert ok is True
            assert (req.entries or {}).get("header_count") == SHORTS
            assert len(pv._request_entries(req)) == SHORTS
            text = pv._range_menu_text(req)
            assert str(SHORTS) in text

    asyncio.run(scenario())


def test_pv_channel_link_announces_both_counts(tmp_path, monkeypatch, db_factory):
    """A channel link makes the bot announce the long-video and shorts counts and
    then ask which kind the user wants (the requested conversation)."""

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    async def _counts(_url):
        return {"ok": True, "long": 22, "short": 1030}

    async def _probe_kind(_url, *, kind="any", limit=None):
        # The base probe fails for a shorts-only channel; the /shorts tab works.
        if kind in ("any", "long"):
            return {"ok": False, "error": "probe_failed"}
        return {
            "ok": True,
            "kind": "playlist",
            "title": "کانال",
            "entries": [
                {
                    "index": i,
                    "id": f"s{i}",
                    "url": f"https://www.youtube.com/shorts/s{i}",
                    "title": f"شورت {i}",
                    "duration": 30,
                    "is_short": True,
                }
                for i in range(1, 4)
            ],
        }

    monkeypatch.setattr(pv_downloader, "channel_kind_counts", _counts)
    monkeypatch.setattr(pv_downloader, "probe_kind", _probe_kind)
    user = f"79{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            reply, intent = await pv._start_download_request(
                db,
                contact,
                "https://www.youtube.com/@SinShinTV",
                await pv.get_settings_row(db),
            )
            assert intent == "download_kind_menu"
            assert "22" in reply and "1030" in reply
            assert "ویدیوی بلند" in reply and "شورت" in reply
            req = await pv._active_download_request(db, contact)
            assert (req.entries or {}).get("long_count") == 22
            assert (req.entries or {}).get("short_count") == 1030

    asyncio.run(scenario())


def test_pv_destination_picker_lists_joined_groups(tmp_path, monkeypatch, db_factory):
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(
        tmp_path,
        dialogs=[
            {"peer_id": "-100500", "title": "کانال مقصد", "username": "destchan", "type": "channel"},
            {"peer_id": "-100600", "title": "گروه دوم", "username": None, "type": "group"},
            {"peer_id": "777", "title": "کاربر شخصی", "type": "user"},
        ],
    )

    # Private user chats are never offered as a destination.
    dests = pv.joined_destinations()
    assert [d["peer_id"] for d in dests] == ["-100500", "-100600"]
    assert pv._destination_from_choice("2")["peer_id"] == "-100600"
    assert pv._destination_from_choice("9") is None
    assert pv._destination_from_choice("https://eitaa.com/destchan") is None
    picker = pv._destination_picker_text()
    assert "کانال مقصد" in picker and "گروه دوم" in picker

    monkeypatch.setattr(pv_downloader, "probe", _probe_stub("https://youtu.be/chan"))
    user = f"72{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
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
            _, intent = await pv._handle_download_menu(db, contact, req, "3")  # kind = any
            assert intent == "download_range_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "1")  # range: newest 1
            assert intent == "download_selection_menu"
            await pv._handle_download_menu(db, contact, req, "1")  # pick post 1
            await pv._handle_download_menu(db, contact, req, "1")  # best quality
            _, intent = await pv._handle_download_menu(db, contact, req, "رد کردن")
            assert intent == "download_header_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "نه")
            assert intent == "download_destination_menu"
            reply, intent = await pv._handle_download_menu(db, contact, req, "بله")
            assert intent == "download_destination_link_menu"
            assert "گروه دوم" in reply
            # Pick the second joined group by its number.
            _, intent = await pv._handle_download_menu(db, contact, req, "2")
            assert intent == "download_tag_menu"
            assert (req.entries or {}).get("destination", {}).get("peer_id") == "-100600"

    asyncio.run(scenario())


def test_pv_quota_over_limit_stops_before_download(tmp_path, monkeypatch, db_factory):
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.bot.services import subscriptions as subs

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    monkeypatch.setattr(pv_downloader, "probe", _probe_stub("https://youtu.be/chan"))

    async def _used(_db, _user_id, **_kwargs):
        return 149

    monkeypatch.setattr(subs, "pv_posts_used_this_month", _used)
    user = f"73{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            contact.subscription_plan = "silver"  # monthly_posts = 150
            from app.models.private_chat import PrivateChatContact as _PCC

            # ensure token balance does not block the quota check under test
            contact.token_balance = 100.0
            await db.commit()
            await pv._start_download_request(
                db, contact, "https://youtu.be/chan", await pv.get_settings_row(db)
            )
            await db.commit()
            req = await pv._active_download_request(db, contact)
            assert (req.entries or {}).get("quota_remaining") == 1
            await pv._handle_download_menu(db, contact, req, "3")  # kind = any
            await pv._handle_download_menu(db, contact, req, "2")  # range: newest 2
            # Selecting 2 posts when only 1 remains must stop, not silently trim.
            reply, intent = await pv._handle_download_menu(db, contact, req, "همه")
            assert intent == "download_quota_exceeded_count"
            assert "@HoseinChaman" in reply and "سقف مصرف" in reply
            assert req.status == "awaiting_selection"

    asyncio.run(scenario())


def test_pv_done_message_only_after_all_sent(tmp_path, monkeypatch, db_factory):
    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from sqlalchemy import select as _select
    from app.models.private_chat import PvDownloadItem

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    monkeypatch.setattr(pv_downloader, "probe", _probe_stub("https://youtu.be/chan"))

    async def fake_download(entry, *, quality, caption_lang=None, request_id="", max_height=None, token=None):
        root = Path(pv_downloader.download_root()) / request_id
        root.mkdir(parents=True, exist_ok=True)
        out = root / ((entry.get("id") or "x") + ".mp4")
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42x")
        return {
            "ok": True, "path": str(out), "file_name": out.name, "mime": "video/mp4",
            "size": out.stat().st_size, "title": entry.get("title"),
            "duration": entry.get("duration"), "is_short": bool(entry.get("is_short")),
            "subtitle_text": "",
        }

    async def fake_caption(engine, **kwargs):
        return "کپشن تست"

    monkeypatch.setattr(pv_downloader, "download_item", fake_download)
    monkeypatch.setattr(pv_downloader, "generate_caption", fake_caption)

    def _done_texts():
        return [
            str(o.get("text") or "")
            for o in bridge_service.read_outbox_items()
            if o.get("kind") == "send" and "پایان فرایند ارسال" in str(o.get("text") or "")
        ]

    user = f"74{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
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
            await pv._handle_download_menu(db, contact, req, "3")  # kind = any
            await pv._handle_download_menu(db, contact, req, "2")  # range: newest 2
            await pv._handle_download_menu(db, contact, req, "همه")  # select both
            await pv._handle_download_menu(db, contact, req, "3")  # quality
            await pv._handle_download_menu(db, contact, req, "1")  # caption language
            await pv._handle_download_menu(db, contact, req, "1")  # caption length: short
            await pv._handle_download_menu(db, contact, req, "نه")  # no header
            await pv._handle_download_menu(db, contact, req, "نه")  # no destination
            await pv._handle_download_menu(db, contact, req, "بدون تگ")
            # The final send-strategy question, then the download starts.
            await pv._handle_download_menu(db, contact, req, "1")
            await db.commit()
            assert req.status == "downloading"

            await pv_downloader.process_download_queue(db, engine=None)
            await db.commit()
            await db.refresh(req)
            # Downloads are queued, not sent: no "پایان فرایند ارسال" yet.
            assert req.status == "queued"
            assert _done_texts() == []

            items = (
                await db.execute(_select(PvDownloadItem).where(PvDownloadItem.request_id == req.id))
            ).scalars().all()
            # Sequential sending: confirm post 1 -> it is sent and post 2 is
            # queued (still no finish message).
            bridge_service.write_outbox_result(
                {"id": items[0].outbox_item_id, "ok": True, "mid": "7001", "message_id": 1, "kind": "file"}
            )
            await pv_downloader.reconcile_download_items(db, commit=True)
            assert _done_texts() == []
            await db.refresh(items[1])
            assert items[1].status == "queued" and items[1].outbox_item_id

            # Confirm the rest: now the finish message is emitted exactly once.
            bridge_service.write_outbox_result(
                {"id": items[1].outbox_item_id, "ok": True, "mid": "7002", "message_id": 2, "kind": "file"}
            )
            await pv_downloader.reconcile_download_items(db, commit=True)
            await db.refresh(req)
            assert req.status == "queued" or req.status == "complete"
            dones = _done_texts()
            assert len(dones) == 1
            # The finish message now also tells the user their remaining tokens.
            assert "هرباکس دانلود باقی" in dones[0]
            assert "از 300" in dones[0]
            # Idempotent: a further reconcile does not send it again.
            await pv_downloader.reconcile_download_items(db, commit=True)
            assert len(_done_texts()) == 1

    asyncio.run(scenario())


def test_pv_topic_search_asks_kind_then_lists(tmp_path, monkeypatch, db_factory):
    """A topic (no link) is searched on YouTube; the bot asks shorts vs. long,
    then the range, searches for that many, and lists the matches to choose."""

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    calls = []

    async def _search(_query, *, limit=8, kind=None, sort="relevance"):
        calls.append({"query": _query, "limit": limit, "kind": kind, "sort": sort})
        mixed = [
            {"index": 1, "id": "s1", "url": "https://www.youtube.com/shorts/s1",
             "title": "شورت یک", "duration": 30, "is_short": True},
            {"index": 2, "id": "l1", "url": "https://youtu.be/l1",
             "title": "ویدیوی بلند", "duration": 600, "is_short": False},
            {"index": 3, "id": "s2", "url": "https://www.youtube.com/shorts/s2",
             "title": "شورت دو", "duration": 45, "is_short": True},
        ]
        if kind == "short":
            entries = [e for e in mixed if e["is_short"]]
        elif kind == "long":
            entries = [e for e in mixed if not e["is_short"]]
        else:
            entries = mixed
        entries = entries[:limit]
        return {
            "ok": True, "kind": "playlist", "title": f"نتایج جستجو: {_query}",
            "extractor": "ytsearch", "entries": entries,
        }

    async def _probe_kind(_url, *, kind="any", limit=None):  # must not be called
        raise AssertionError("a topic search must not fall through to probe_kind")

    monkeypatch.setattr(pv_downloader, "search", _search)
    monkeypatch.setattr(pv_downloader, "probe_kind", _probe_kind)
    user = f"77{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            contact.subscription_plan = "gold"
            await db.commit()
            # The explicit topic command -> search, then the kind question.
            reply, intent = await pv._start_download_request(
                db, contact, "دانلود موضوع «سرودهای حماسی»", await pv.get_settings_row(db),
                topic="سرودهای حماسی",
            )
            assert intent == "download_kind_menu"
            assert "راهنمای دانلود" in reply
            req = await pv._active_download_request(db, contact)
            assert req.source_kind == "search"
            assert req.source_ref == "سرودهای حماسی"
            assert calls and calls[0]["query"] == "سرودهای حماسی"
            calls.clear()

            # Pick «فقط شورت» -> the sort is asked, then the range, BEFORE any search.
            reply2, intent2 = await pv._handle_download_menu(db, contact, req, "1")
            assert intent2 == "download_sort_menu"
            assert "سرودهای حماسی" in reply2
            assert calls == []  # no search yet at the kind step

            # Sort «۱ = بیشترین بازدید» -> then the range is asked.
            reply2b, intent2b = await pv._handle_download_menu(db, contact, req, "1")
            assert intent2b == "download_range_menu"
            assert "نتایج یوتیوب" in reply2b and "سرودهای حماسی" in reply2b
            assert calls == []  # no search yet at the range step

            # Range «20» -> search runs for exactly that many (filtered to shorts),
            # then the matching results are listed for selection.
            reply3, intent3 = await pv._handle_download_menu(db, contact, req, "20")
            assert intent3 == "download_selection_menu"
            assert req.status == "awaiting_selection"
            assert calls and calls[-1]["kind"] == "short" and calls[-1]["limit"] == 20
            assert calls[-1]["sort"] == "views"
            entries = pv._request_entries(req)
            assert entries and all(e["is_short"] for e in entries)
            assert (req.entries or {}).get("window") == [1, 2]
            assert "نتایج بازهٔ 1 تا 2" in reply3
            assert "شورت یک" in reply3 and "شورت دو" in reply3

            # Select all from the range -> quality menu; both shorts chosen.
            _, intent4 = await pv._handle_download_menu(db, contact, req, "همه")
            assert intent4 == "download_quality_menu"
            chosen = (req.entries or {}).get("chosen") or []
            assert [c["title"] for c in chosen] == ["شورت یک", "شورت دو"]

    asyncio.run(scenario())


def test_pv_topic_search_range_lists_requested_count(tmp_path, monkeypatch, db_factory):
    """A topic search honours an explicit range: it searches for that many
    results and lists exactly that window, capped at the real search limit."""

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    calls = []

    async def _search(_query, *, limit=8, kind=None, sort="relevance"):
        calls.append({"limit": limit, "kind": kind, "sort": sort})
        entries = [
            {
                "index": i, "id": f"v{i}", "url": f"https://youtu.be/v{i}",
                "title": f"نتیجه {i}", "duration": 60, "is_short": False,
            }
            for i in range(1, limit + 1)
        ]
        return {"ok": True, "kind": "playlist", "title": f"نتایج: {_query}", "entries": entries}

    monkeypatch.setattr(pv_downloader, "search", _search)
    user = f"78{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            contact.subscription_plan = "gold"
            await db.commit()
            _, intent = await pv._start_download_request(
                db, contact, "دانلود موضوع «مستندهای فضایی»", await pv.get_settings_row(db),
                topic="مستندهای فضایی",
            )
            assert intent == "download_kind_menu"
            req = await pv._active_download_request(db, contact)
            calls.clear()

            _, intent = await pv._handle_download_menu(db, contact, req, "2")  # long
            assert intent == "download_sort_menu"
            _, intent = await pv._handle_download_menu(db, contact, req, "1")  # sort: views
            assert intent == "download_range_menu"

            # «10 تا 30» -> fetch 30 results; the window is exactly 10..30.
            reply, intent = await pv._handle_download_menu(db, contact, req, "10 تا 30")
            assert intent == "download_selection_menu"
            assert calls and calls[-1]["limit"] == 30
            assert calls[-1]["sort"] == "views"
            assert (req.entries or {}).get("window") == list(range(10, 31))
            assert "نتایج بازهٔ 10 تا 30" in reply

            # A range past the search cap is capped honestly: search for 40 max.
            await pv._handle_download_menu(db, contact, req, "قبلی")  # back to range
            _, intent = await pv._handle_download_menu(db, contact, req, "500 تا 600")
            assert intent == "download_selection_menu"
            assert calls[-1]["limit"] == pv._SEARCH_MAX_RESULTS
            window = (req.entries or {}).get("window") or []
            assert window == list(range(1, pv._SEARCH_MAX_RESULTS + 1))

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Download-queue management (list + cancel/retry)
# ---------------------------------------------------------------------------


def test_pv_download_queue_retry_service(tmp_path, monkeypatch, db_factory):
    """Failed posts can be genuinely re-queued; sent/cancelled ones are final."""

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    async def scenario():
        async with db_factory() as db:
            cid = str(uuid.uuid4())
            req = PvDownloadRequest(
                status="failed", entries={}, contact_id=cid, user_id="5001", peer_id="1",
                selected=[],
            )
            db.add(req)
            await db.flush()
            sent = PvDownloadItem(
                request_id=req.id, contact_id=cid, user_id="5001", peer_id="1",
                position=1, status="sent",
            )
            failed = PvDownloadItem(
                request_id=req.id, contact_id=cid, user_id="5001", peer_id="1",
                position=2, status="failed", error="boom",
            )
            cancelled = PvDownloadItem(
                request_id=req.id, contact_id=cid, user_id="5001", peer_id="1",
                position=3, status="cancelled",
            )
            db.add_all([sent, failed, cancelled])
            await db.commit()

            # Terminal items are refused honestly.
            assert (await pv_downloader.retry_download_item(db, sent))["ok"] is False
            assert (await pv_downloader.retry_download_item(db, cancelled))["ok"] is False

            # The dict surfaces the retryable flag only for a failed item.
            assert pv.download_item_dict(sent)["retryable"] is False
            assert pv.download_item_dict(failed)["retryable"] is True

            # A failed item is genuinely re-opened (status pending, errors cleared).
            res = await pv_downloader.retry_download_item(db, failed)
            assert res["ok"] and failed.status == "pending"
            assert failed.error is None and failed.outbox_item_id is None
            await db.refresh(req)
            assert req.status == "downloading" and req.error is None
            await db.commit()

            # Request-level retry re-queues every failed item, and refuses when none.
            failed.status = "failed"
            req.status = "failed"
            req.error = "x"
            await db.commit()
            out = await pv_downloader.retry_download_request(db, req)
            assert out["ok"] and out["requeued"] == 1
            await db.refresh(failed)
            assert failed.status == "pending"
            again = await pv_downloader.retry_download_request(db, req)
            assert again["ok"] is False and again["requeued"] == 0

    asyncio.run(scenario())


def test_pv_download_queue_api_filters_and_retry(tmp_path, monkeypatch, db_factory):
    """The queue endpoint reports real per-request progress and filters; the
    request/item retry endpoints re-queue genuinely failed posts."""

    from app.api.deps import get_db
    from app.bot.services import private_chat as pv
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    user = f"80{uuid.uuid4().int % 100000:05d}"

    async def setup():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            active = PvDownloadRequest(
                contact_id=contact.id, user_id=contact.user_id, peer_id=contact.peer_id,
                status="downloading", selected=[], entries={}, source_ref="https://youtu.be/chan",
            )
            done = PvDownloadRequest(
                contact_id=contact.id, user_id=contact.user_id, peer_id=contact.peer_id,
                status="queued", selected=[], entries={}, source_ref="https://youtu.be/chan",
            )
            db.add_all([active, done])
            await db.flush()
            a_item = PvDownloadItem(
                request_id=active.id, contact_id=contact.id, user_id=contact.user_id,
                peer_id=contact.peer_id, position=1, status="pending", title="فعال",
                source_url="https://youtu.be/a",
            )
            d_ok = PvDownloadItem(
                request_id=done.id, contact_id=contact.id, user_id=contact.user_id,
                peer_id=contact.peer_id, position=1, status="sent", title="ارسال‌شده",
                source_url="https://youtu.be/b",
            )
            d_fail = PvDownloadItem(
                request_id=done.id, contact_id=contact.id, user_id=contact.user_id,
                peer_id=contact.peer_id, position=2, status="failed", title="ناموفق",
                source_url="https://youtu.be/c", error="boom",
            )
            db.add_all([a_item, d_ok, d_fail])
            await db.commit()
            return active.id, done.id, a_item.id, d_ok.id, d_fail.id

    async def override_get_db():
        async with db_factory() as session:
            yield session

    active_id, done_id, a_item_id, d_ok_id, d_fail_id = asyncio.run(setup())

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            _login(client)
            data = client.get(f"/api/private/downloads?limit=50&user={user}").json()
            by_id = {r["id"]: r for r in data["requests"]}
            assert set(by_id) == {active_id, done_id}

            active = by_id[active_id]
            assert active["cancellable"] is True and active["retryable"] is False
            assert active["item_counts"]["active"] == 1
            assert active["item_counts"]["total"] == 1

            done = by_id[done_id]
            assert done["cancellable"] is False and done["retryable"] is True
            assert done["complete"] is False
            assert done["item_counts"] == {
                "total": 2, "sent": 1, "failed": 1, "cancelled": 0, "active": 0,
            }
            # The item rows carry the honest action flags.
            items = {i["id"]: i for i in data["items"]}
            assert items[a_item_id]["cancellable"] is True
            assert items[d_ok_id]["retryable"] is False
            assert items[d_fail_id]["retryable"] is True and items[d_fail_id]["cancellable"] is False

            # Request-status filter: only the active request is returned.
            only_active = client.get(
                f"/api/private/downloads?rstatus=active&user={user}"
            ).json()
            assert {r["id"] for r in only_active["requests"]} == {active_id}

            # A different user filter matches nothing.
            none = client.get("/api/private/downloads?user=no_such_user_zzz").json()
            assert none["requests"] == []

            # Retry the failed item, then the whole request's remaining failures.
            r1 = client.post(f"/api/private/downloads/items/{d_fail_id}/retry")
            assert r1.status_code == 200 and r1.json()["ok"] is True
            r2 = client.post(f"/api/private/downloads/{active_id}/retry")
            assert r2.status_code == 400  # nothing failed in this request
    finally:
        app.dependency_overrides.pop(get_db, None)


# ---------------------------------------------------------------------------
# PV image generation («عکس بساز»)
# ---------------------------------------------------------------------------


def _read_outbox_items(tmp_path: Path):
    outdir = tmp_path / "outbox"
    items = []
    if outdir.exists():
        for path in sorted(outdir.glob("*.json")):
            items.append(json.loads(path.read_text(encoding="utf-8")))
    return items


def test_pv_image_request_generates_and_queues_photo(tmp_path, monkeypatch, db_factory):
    from app.bot.services import media as media_service
    from app.bot.services import private_chat as pv
    from app.schemas.chatbot import ChatbotEventRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    user = f"76{uuid.uuid4().int % 100000:05d}"

    calls = {}

    async def fake_generate(db, group, config, prompt, **kwargs):
        calls["prompt"] = prompt
        calls["group"] = group
        calls["from_reply"] = kwargs.get("from_reply")
        calls["user_id"] = kwargs.get("user_id")
        return {
            "ok": True,
            "caption": "🎨 **تصویر ساخته‌شده توسط هربی**\n✍️ پرامپت (انگلیسی): a cat\n💐 تقدیم به تو",
            "action": {
                "action": "send_photo",
                "image_b64": "aGVsbG8=",
                "mime": "image/png",
                "filename": "herby.png",
                "width": 512,
                "height": 384,
                "caption_from_reply": False,
            },
            "detail": {"provider": "test", "prompt": "a cat"},
            "generation_id": "gen-pv-1",
        }

    monkeypatch.setattr(media_service, "generate_image", fake_generate)

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            contact.subscription_plan = "gold"
            await db.commit()
            payload = ChatbotEventRequest(
                event="message", private_chat=True, peer_id=user, user_id=user,
                text="عکس بساز: یک گربه فضانورد", message_type="text", bridge_mid="img1",
            )
            out = await pv.process_private_event(db, user, payload, engine=None)
            assert out["intent"] == "image_sent"
            assert out["reply"] == ""
            assert out["detail"].get("image_queued") is True
            assert calls["prompt"] == "یک گربه فضانورد"
            assert calls["group"] is None
            assert calls["user_id"] == user

    asyncio.run(scenario())

    queued = _read_outbox_items(tmp_path)
    photos = [i for i in queued if i.get("kind") == "photo"]
    assert len(photos) == 1
    assert photos[0]["pv_user_id"] == user
    assert photos[0]["image_b64"] == "aGVsbG8="
    assert "herby.png" in (photos[0].get("filename") or "")
    assert photos[0].get("reply_to_mid") == "img1" or photos[0].get("reply_to_mid") is None


def test_pv_image_reply_uses_quoted_text(tmp_path, monkeypatch, db_factory):
    from app.bot.services import media as media_service
    from app.bot.services import private_chat as pv
    from app.schemas.chatbot import ChatbotEventRequest, InboundReplyTo

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    user = f"77{uuid.uuid4().int % 100000:05d}"

    calls = {}

    async def fake_generate(db, group, config, prompt, **kwargs):
        calls["prompt"] = prompt
        calls["from_reply"] = kwargs.get("from_reply")
        return {
            "ok": True,
            "caption": "🎨 ساخته شد\n💐 تقدیم",
            "action": {"action": "send_photo", "image_b64": "aGVsbG8=", "mime": "image/png"},
            "detail": {},
            "generation_id": "gen-pv-2",
        }

    monkeypatch.setattr(media_service, "generate_image", fake_generate)

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            contact.subscription_plan = "gold"
            await db.commit()
            # A bare «عکس بساز» replying to a post uses that post's text.
            payload = ChatbotEventRequest(
                event="message", private_chat=True, peer_id=user, user_id=user,
                text="عکس بساز", message_type="text", bridge_mid="img2",
                reply_to=InboundReplyTo(message_id=555, text="یک قلعه در ابرها"),
            )
            out = await pv.process_private_event(db, user, payload, engine=None)
            assert out["intent"] == "image_sent"
            assert calls["prompt"] == "یک قلعه در ابرها"
            assert calls["from_reply"] is True

    asyncio.run(scenario())


def test_pv_image_usage_and_plan_lock(tmp_path, monkeypatch, db_factory):
    from app.bot.services import media as media_service
    from app.bot.services import private_chat as pv
    from app.schemas.chatbot import ChatbotEventRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    user = f"78{uuid.uuid4().int % 100000:05d}"

    async def fake_generate(db, group, config, prompt, **kwargs):  # pragma: no cover
        raise AssertionError("generation must not run when not allowed")

    monkeypatch.setattr(media_service, "generate_image", fake_generate)

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            # A bare «عکس بساز» with nothing quoted → usage hint.
            usage = await pv.process_private_event(
                db, user,
                ChatbotEventRequest(
                    event="message", private_chat=True, peer_id=user, user_id=user,
                    text="عکس بساز", message_type="text", bridge_mid="img3",
                ),
                engine=None,
            )
            assert usage["intent"] == "image_usage"
            assert "چه تصویری" in usage["reply"]

            # Free plan has no image generation.
            contact.subscription_plan = "free"
            await db.commit()
            locked = await pv.process_private_event(
                db, user,
                ChatbotEventRequest(
                    event="message", private_chat=True, peer_id=user, user_id=user,
                    text="عکس بساز: یک اژدها", message_type="text", bridge_mid="img4",
                ),
                engine=None,
            )
            assert locked["intent"] == "image_locked"
            assert "ارتقا" in locked["reply"]

    asyncio.run(scenario())


def test_pv_plan_catalog_has_image_gen_feature():
    from app.bot.services import subscriptions as subs

    for code, allowed in (("free", False), ("bronze", True), ("silver", True), ("gold", True)):
        assert subs.PV_PLANS[code]["features"]["image_gen"] is allowed


def test_pv_under_quality_gets_honest_notice(tmp_path, monkeypatch, db_factory):
    """A requested quality that is unavailable is reported honestly, not hidden.

    The downloader must never silently send a lower resolution: when the actual
    downloaded height is below the requested one, the real heights are stored on
    the item and the user gets an explicit notice.
    """

    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    async def fake_download(
        entry, *, quality, caption_lang=None, request_id="", max_height=None, token=None
    ):
        root = Path(pv_downloader.download_root()) / request_id
        root.mkdir(parents=True, exist_ok=True)
        out = root / ((entry.get("id") or "x") + ".mp4")
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42x")
        return {
            "ok": True,
            "path": str(out),
            "file_name": out.name,
            "mime": "video/mp4",
            "size": out.stat().st_size,
            "title": entry.get("title"),
            "duration": entry.get("duration"),
            "is_short": False,
            "height": 480,  # the real file is only 480p
            "subtitle_text": "",
        }

    async def fake_caption(engine, **kwargs):
        return "کپشن تست"

    monkeypatch.setattr(pv_downloader, "download_item", fake_download)
    monkeypatch.setattr(pv_downloader, "generate_caption", fake_caption)

    user = f"88{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            req = PvDownloadRequest(
                contact_id=contact.id,
                user_id=user,
                peer_id=user,
                status="downloading",
                quality="720",  # user asked for 720p
                caption_lang="fa",
                total_items=1,
                entries={"max_height": 1080},
            )
            db.add(req)
            await db.flush()
            item = PvDownloadItem(
                request_id=req.id,
                contact_id=contact.id,
                user_id=user,
                peer_id=user,
                position=1,
                source_url="https://youtu.be/a",
                source_id="a",
                title="پست تست",
                status="pending",
                is_short=False,
            )
            db.add(item)
            await db.commit()

            stats = await pv_downloader.process_download_queue(db, engine=None)
            await db.commit()
            assert stats["queued"] == 1
            await db.refresh(item)
            detail = item.result_detail or {}
            assert detail.get("requested_height") == 720
            assert detail.get("sent_height") == 480

            texts = [
                str(o.get("text") or "")
                for o in bridge_service.read_outbox_items()
                if o.get("kind") == "send"
            ]
            joined = "\n".join(texts)
            assert "720" in joined and "480" in joined
            assert "کیفیت" in joined

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Dedup robustness (the live PV HTTP 500) + in-flight guard
# ---------------------------------------------------------------------------


def test_pv_duplicate_event_key_never_500(tmp_path, monkeypatch):
    """A duplicated dedup row must not break PV handling (the reported 500).

    After a laptop restart the bridge re-posts recent messages; a race could
    insert two ``processed_events`` rows for one event key, which then made the
    dedup lookup raise ``MultipleResultsFound`` and returned HTTP 500 for every
    later re-post (so no reply was ever sent).  The lookup is now duplicate-
    tolerant and the second copy is reported as a duplicate, never a 500.
    """

    from app.core.database import AsyncSessionLocal
    from app.models.part10 import ProcessedEvent

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    peer = "5551" + str(uuid.uuid4().int % 100000).zfill(5)
    base = {
        "event": "message",
        "private_chat": True,
        "peer_id": peer,
        "user_id": peer,
        "message_type": "text",
        "bridge_mid": "91001",
        "text": "سلام هربی",
    }
    with TestClient(app) as client:
        _login(client)
        client.patch("/api/private/settings", json={"enabled": True})
        first = client.post(
            f"/api/v1/webhook/eitaa/pv/{peer}", json=base, headers=_WEBHOOK_HEADERS
        )
        assert first.status_code == 200, first.text

        # Simulate the race that produced duplicate dedup rows in the live DB.
        async def _add_duplicate() -> None:
            async with AsyncSessionLocal() as db:
                db.add(
                    ProcessedEvent(
                        event_key=f"pv:{peer}:91001",
                        event_type="private_message",
                        result={"intent": "chat"},
                    )
                )
                await db.commit()

        asyncio.run(_add_duplicate())

        again = client.post(
            f"/api/v1/webhook/eitaa/pv/{peer}", json=base, headers=_WEBHOOK_HEADERS
        )
        assert again.status_code == 200, again.text
        assert again.json()["detail"]["reason"] == "duplicate"


def test_pv_in_flight_guard_blocks_concurrent_duplicate(monkeypatch):
    """A second concurrent copy of the same message is short-circuited."""

    from app.bot.services import private_chat as pv

    class _Payload:
        peer_id = "123456"
        user_id = "123456"
        private_chat = True
        bridge_mid = "777"

        def model_dump(self):
            return {"bridge_mid": "777", "text": "hi", "peer_id": "123456"}

    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_inner(db, peer_ref, payload, engine):
        started.set()
        await release.wait()
        return {
            "ok": True,
            "private_chat": True,
            "handled": True,
            "ignored": False,
            "intent": "chat",
            "reply": "پاسخ",
            "actions": [],
            "detail": {},
        }

    monkeypatch.setattr(pv, "_process_private_event_inner", fake_inner)

    async def scenario():
        first_task = asyncio.create_task(
            pv.process_private_event(None, "123456", _Payload(), None)
        )
        await started.wait()
        second = await pv.process_private_event(None, "123456", _Payload(), None)
        assert second["ok"] is True
        assert second["detail"]["reason"] == "in_flight"
        release.set()
        first = await first_task
        assert first["handled"] is True
        # Once finished, the guard is cleared and a normal call is processed.
        third = await pv.process_private_event(None, "123456", _Payload(), None)
        assert third["handled"] is True

    asyncio.run(scenario())


def test_pv_clear_history_service_and_api(tmp_path, monkeypatch, db_factory):
    """Clearing one user's history wipes their PV messages and starts fresh."""

    from sqlalchemy import func, select

    from app.bot.services import private_chat as pv
    from app.models.private_chat import PrivateChatMessage, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, "66001", type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()
            for i in range(3):
                await pv._record_message(
                    db,
                    contact,
                    direction="in" if i % 2 == 0 else "out",
                    text=f"m{i}",
                    intent="inbound" if i % 2 == 0 else "chat",
                    status="received",
                )
            # A half-finished download form/menu is active for this user: this is
            # exactly the state where the bot kept replying "گزینهٔ معتبری انتخاب
            # نشد؛ یکی از شماره‌های منو را بفرست".
            active = PvDownloadRequest(
                contact_id=contact.id,
                user_id=contact.user_id,
                peer_id=contact.peer_id,
                status="awaiting_quality",
                source_kind="url",
                source_ref="https://youtu.be/x",
            )
            db.add(active)
            await db.commit()

            before = (
                await db.execute(
                    select(func.count())
                    .select_from(PrivateChatMessage)
                    .where(PrivateChatMessage.contact_id == contact.id)
                )
            ).scalar()
            assert int(before) == 3

            res = await pv.clear_contact_history(db, contact.id, commit=True)
            assert res["ok"] is True and res["deleted"] == 3
            # The stuck flow was cancelled so the next message is normal chat.
            assert res["flow_cancelled"] == 1
            await db.refresh(active)
            assert active.status == "cancelled"
            after = (
                await db.execute(
                    select(func.count())
                    .select_from(PrivateChatMessage)
                    .where(PrivateChatMessage.contact_id == contact.id)
                )
            ).scalar()
            assert int(after) == 0
            await db.refresh(contact)
            assert contact.last_message_at is None
            # A real "reset + hello" message was queued to the bridge outbox.
            outbox = tmp_path / "outbox"
            queued = list(outbox.glob("*.json")) if outbox.exists() else []
            greetings = [
                p
                for p in queued
                if "ریست شد" in json.loads(p.read_text(encoding="utf-8")).get("text", "")
            ]
            assert greetings, "expected a reset greeting outbox item"

    asyncio.run(scenario())

    # The dashboard endpoint clears through the same real service.
    peer = "5552" + str(uuid.uuid4().int % 100000).zfill(5)
    with TestClient(app) as client:
        _login(client)
        client.patch("/api/private/settings", json={"enabled": True})
        client.post(
            f"/api/v1/webhook/eitaa/pv/{peer}",
            json={
                "event": "message",
                "private_chat": True,
                "peer_id": peer,
                "user_id": peer,
                "message_type": "text",
                "bridge_mid": "92001",
                "text": "سلام",
            },
            headers=_WEBHOOK_HEADERS,
        )
        contacts = client.get("/api/private/contacts").json()["contacts"]
        cid = [c for c in contacts if c["user_id"] == peer][0]["id"]
        cleared = client.post(f"/api/private/contacts/{cid}/clear-history")
        assert cleared.status_code == 200, cleared.text
        body = cleared.json()
        assert body["ok"] is True and body["deleted"] >= 1


def test_pv_addon_gates_caption_and_destination(tmp_path, monkeypatch, db_factory):
    """Section 2: caption/repo add-ons skip their steps for a user without them."""

    from app.bot.services import private_chat as pv

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    user = f"79{uuid.uuid4().int % 1000000:06d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user,
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            contact.subscription_plan = "gold"
            await db.commit()
            from app.models.private_chat import PvDownloadRequest

            entry = {"url": "https://youtu.be/a", "id": "a", "title": "A", "is_short": True}
            req = PvDownloadRequest(
                contact_id=contact.id, user_id=user, peer_id=user,
                status="awaiting_quality", source_kind="url", selected=[1],
                entries={
                    "entries": [entry], "chosen": [entry],
                    "plan": "gold", "max_height": 1080, "caption_style": "smart",
                    "addons": {"topic_search": True, "repo_post": False,
                               "caption": False, "repo_target": False},
                },
            )
            db.add(req)
            await db.flush()
            # Quality -> a Short is offered a ratio (Section 3) before the rest.
            reply, intent = await pv._handle_download_menu(db, contact, req, "1")
            assert intent == "download_ratio_menu", (reply, intent)
            # Ratio «نسبت اصلی» -> caption add-on off -> the language step is skipped.
            reply, intent = await pv._handle_download_menu(db, contact, req, "1")
            assert intent == "download_header_menu", (reply, intent)
            assert req.caption_lang == "off"
            # Header answered -> destination add-on off -> straight to the tag step.
            reply, intent = await pv._handle_download_menu(db, contact, req, "نه")
            assert intent == "download_tag_menu", (reply, intent)
            assert req.status == "awaiting_tag"

    asyncio.run(scenario())


def test_pv_shorts_gets_part_question(tmp_path, monkeypatch, db_factory):
    """A shorts selection is offered the part-size question (like long videos).

    The part-splitting capability is now enabled for shorts too, so answering
    the ratio step leads to the part-size menu instead of jumping ahead.
    """

    from app.bot.services import private_chat as pv
    from app.models.private_chat import PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    user = f"93{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db,
                user,
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            contact.subscription_plan = "gold"
            await db.commit()
            entry = {"url": "https://youtu.be/s1", "id": "s1", "title": "S1", "is_short": True}
            req = PvDownloadRequest(
                contact_id=contact.id,
                user_id=user,
                peer_id=user,
                status="awaiting_ratio",
                source_kind="url",
                selected=[1],
                entries={
                    "entries": [entry], "chosen": [entry], "kind": "short",
                    "plan": "gold", "max_height": 1080, "caption_style": "smart",
                },
            )
            db.add(req)
            await db.commit()
            # Answering the ratio step for a shorts selection now leads to the
            # part-size question (the capability is enabled for shorts too).
            reply, intent = await pv._handle_download_menu(db, contact, req, "1")
            await db.commit()
            assert intent == "download_parts_menu", (reply, intent)
            assert req.status == "awaiting_parts"
            # «خودکار» answers the part question -> the part-gap spacing step.
            _, intent = await pv._handle_download_menu(db, contact, req, "خودکار")
            await db.commit()
            assert intent == "download_part_gap_menu", intent
            assert req.status == "awaiting_part_gap"

    asyncio.run(scenario())


def test_pv_verify_completion_counts_posts(tmp_path, monkeypatch, db_factory):
    """«تست تکمیل» counts the real bridge outcomes: complete vs deficient."""

    from sqlalchemy import select as _select

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)
    user = f"95{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db,
                user,
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            await db.commit()
            req = PvDownloadRequest(
                contact_id=contact.id, user_id=user, peer_id=user,
                status="queued", source_kind="url", entries={},
            )
            db.add(req)
            await db.flush()
            for pos, st in ((1, "sent"), (2, "failed")):
                db.add(
                    PvDownloadItem(
                        request_id=req.id, contact_id=contact.id, user_id=user,
                        peer_id=user, position=pos, source_url=f"https://x/{pos}",
                        title=f"پست {pos}", status=st,
                    )
                )
            await db.commit()

            # One sent + one failed -> deficient, with honest counts.
            verdict = await pv_downloader.verify_download_completion(db, req)
            assert verdict["complete"] is False
            assert verdict["total"] == 2
            assert verdict["sent"] == 1 and verdict["failed"] == 1
            assert "کسری" in verdict["note"]

            # Once the second post is really sent the queue is complete.
            item2 = (
                await db.execute(
                    _select(PvDownloadItem).where(
                        PvDownloadItem.request_id == req.id,
                        PvDownloadItem.position == 2,
                    )
                )
            ).scalar_one()
            item2.status = "sent"
            await db.commit()
            verdict2 = await pv_downloader.verify_download_completion(db, req)
            assert verdict2["complete"] is True
            assert verdict2["sent"] == 2 and verdict2["total"] == 2
            assert "تکمیل شد" in verdict2["note"]

    asyncio.run(scenario())








# ---------------------------------------------------------------------------
# Multi-task downloader + deferred PV reply (never lose a slow reply)
# ---------------------------------------------------------------------------


def test_pv_multitask_spawns_one_lane_per_request(monkeypatch):
    """PV_DOWNLOAD_CONCURRENCY=0 gives every waiting request its own lane."""

    from sqlalchemy import delete

    from app.bot.services import pv_downloader
    from app.core.config import settings
    from app.core.database import AsyncSessionLocal
    from app.models.private_chat import PrivateChatContact, PvDownloadRequest

    monkeypatch.setattr(settings, "PV_DOWNLOADER_ENABLED", True)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_CONCURRENCY", 0)
    assert pv_downloader.tool_status()["concurrency_unlimited"] is True

    spawned = []

    async def fake_task(request_id, engine):
        spawned.append(request_id)
        pv_downloader._INFLIGHT_REQUESTS.discard(request_id)

    monkeypatch.setattr(pv_downloader, "_download_request_task", fake_task)
    monkeypatch.setattr(pv_downloader, "_INFLIGHT_REQUESTS", set())
    monkeypatch.setattr(pv_downloader, "_WORKER_TASKS", set())

    ids = [str(uuid.uuid4()) for _ in range(3)]
    tag = "multitask-" + uuid.uuid4().hex[:6]
    contact_id = str(uuid.uuid4())

    async def scenario():
        async with AsyncSessionLocal() as db:
            db.add(PrivateChatContact(id=contact_id, user_id=tag, peer_id="1"))
            await db.flush()
            for rid in ids:
                db.add(
                    PvDownloadRequest(
                        id=rid,
                        contact_id=contact_id,
                        user_id=tag,
                        peer_id="1",
                        status="downloading",
                        source_kind="url",
                        source_ref="https://youtu.be/chan",
                    )
                )
            await db.commit()
        try:
            started = await pv_downloader._spawn_download_tasks(None)
            tasks = list(pv_downloader._WORKER_TASKS)
            if tasks:
                await asyncio.gather(*tasks)
            # Unlimited: all three requests started their own lane at once.
            assert started >= 3
            for rid in ids:
                assert rid in spawned

            # A positive cap still limits how many lanes start at the same time.
            monkeypatch.setattr(settings, "PV_DOWNLOAD_CONCURRENCY", 1)
            spawned.clear()
            pv_downloader._INFLIGHT_REQUESTS.clear()
            capped = await pv_downloader._spawn_download_tasks(None)
            assert capped <= 1
            for task in list(pv_downloader._WORKER_TASKS):
                if not task.done():
                    await task
        finally:
            async with AsyncSessionLocal() as db:
                await db.execute(
                    delete(PvDownloadRequest).where(PvDownloadRequest.id.in_(ids))
                )
                await db.execute(
                    delete(PrivateChatContact).where(
                        PrivateChatContact.id == contact_id
                    )
                )
                await db.commit()

    asyncio.run(scenario())


def test_pv_deferred_reply_delivers_via_outbox_when_slow(tmp_path, monkeypatch):
    """A slow PV step answers the webhook fast and sends the real reply by outbox."""

    from sqlalchemy import select

    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv
    from app.core.database import AsyncSessionLocal
    from app.models.private_chat import PrivateChatContact, PrivateChatMessage

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    class _Payload:
        private_chat = True

        def __init__(self, peer, mid, text="سلام"):
            self.peer_id = peer
            self.user_id = peer
            self.bridge_mid = str(mid)
            self.message_id = int(mid)
            self.text = text

        def model_dump(self):
            return {
                "bridge_mid": self.bridge_mid,
                "text": self.text,
                "peer_id": self.peer_id,
            }

    class _Engine:
        async def close(self):
            return None

    release = asyncio.Event()
    real_reply = "📊 این کانال ۲ ویدیوی بلند و ۳ شورت دارد."

    async def slow_inner(db, peer_ref, payload, engine):
        await release.wait()
        return {
            "ok": True,
            "private_chat": True,
            "handled": True,
            "ignored": False,
            "intent": "download_kind_menu",
            "reply": real_reply,
            "detail": {},
        }

    async def fast_inner(db, peer_ref, payload, engine):
        return {
            "ok": True,
            "private_chat": True,
            "handled": True,
            "ignored": False,
            "intent": "chat",
            "reply": "پاسخ سریع",
            "detail": {},
        }

    peer = "7411" + str(uuid.uuid4().int % 10000).zfill(4)
    monkeypatch.setattr(pv, "_process_private_event_inner", slow_inner)

    async def scenario():
        # An outbound message row recorded by the handler (returned_to_bridge).
        contact_id = str(uuid.uuid4())
        async with AsyncSessionLocal() as db:
            db.add(PrivateChatContact(id=contact_id, user_id=peer, peer_id=peer))
            await db.flush()
            db.add(
                PrivateChatMessage(
                    contact_id=contact_id,
                    user_id=peer,
                    peer_id=peer,
                    direction="out",
                    text=real_reply,
                    status="returned_to_bridge",
                    intent="download_kind_menu",
                )
            )
            await db.commit()

        ack = await pv.process_private_event_deferred(
            peer, _Payload(peer, 501), wait_seconds=0.05, engine_factory=lambda: _Engine()
        )
        # The webhook answers immediately with an empty reply (no «چک میکنم»
        # placeholder anymore); the real reply is delivered via the outbox.
        assert ack["deferred"] is True
        assert ack["intent"] == "processing"
        assert ack["reply"] == ""
        tasks = list(pv._PV_DEFERRED_TASKS)
        assert tasks, "the background deferred task must be kept alive by a reference"
        release.set()
        await asyncio.gather(*tasks)

        items = [
            it
            for it in bridge_service.read_outbox_items()
            if it.get("text") == real_reply
        ]
        assert len(items) == 1
        assert items[0]["pv_user_id"] == peer
        assert int(items[0]["peer_id"]) == int(peer)
        assert items[0].get("reply_to_mid") == 501

        async with AsyncSessionLocal() as db:
            row = (
                await db.execute(
                    select(PrivateChatMessage).where(
                        PrivateChatMessage.user_id == peer,
                        PrivateChatMessage.direction == "out",
                    )
                )
            ).scalars().one()
            assert row.status == "queued"

        # A fast handler returns its own reply directly and queues no outbox item.
        monkeypatch.setattr(pv, "_process_private_event_inner", fast_inner)
        fast = await pv.process_private_event_deferred(
            peer, _Payload(peer, 502), wait_seconds=5.0, engine_factory=lambda: _Engine()
        )
        assert fast["reply"] == "پاسخ سریع"
        assert not fast.get("deferred")
        assert not any(
            it.get("text") == "پاسخ سریع"
            for it in bridge_service.read_outbox_items()
        )

    asyncio.run(scenario())


def test_pv_channel_count_budget_timeout_falls_back(tmp_path, monkeypatch, db_factory):
    """A slow channel count read times out honestly (no invented counts)."""

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.core.config import settings

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    async def _slow_counts(_url):
        await asyncio.sleep(5)
        return {"ok": True, "long": 100, "short": 200}

    probe_calls = []

    async def _probe_kind(_url, *, kind="any", limit=None):
        probe_calls.append(kind)
        await asyncio.sleep(5)
        return {"ok": True, "entries": []}

    monkeypatch.setattr(pv_downloader, "channel_kind_counts", _slow_counts)
    monkeypatch.setattr(pv_downloader, "probe_kind", _probe_kind)
    monkeypatch.setattr(settings, "PV_CHANNEL_COUNT_BUDGET_SECONDS", 0.05)
    user = f"74{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db,
                user,
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            reply, intent = await pv._start_download_request(
                db,
                contact,
                "https://www.youtube.com/@SinShinTV",
                await pv.get_settings_row(db),
            )
            assert intent == "download_kind_menu"
            # Honest "counts unavailable" flow, never invented counts, no slow probe.
            assert "ویدیوهای بلند" in reply and "شورت" in reply
            assert "نتوانستم تعداد" in reply
            assert "100" not in reply and "200" not in reply
            assert probe_calls == []
            req = await pv._active_download_request(db, contact)
            assert (req.entries or {}).get("long_count") is None
            assert (req.entries or {}).get("counts_unavailable")

    asyncio.run(scenario())


def test_bridge_pv_webhook_retries_connection_error_not_timeout(monkeypatch):
    """A transient PV webhook connection error is retried once; a timeout is not."""

    bridge_mod = _load_bridge_module("pv_webhook_retry")

    class _Resp:
        status_code = 200
        text = "{}"

        def json(self):
            return {"ok": True, "reply": ""}

    calls = []

    class _HttpOK:
        async def post(self, url, **kwargs):
            calls.append(url)
            if len(calls) == 1:
                raise ConnectionError("stale keep-alive connection")
            return _Resp()

    class _Fake:
        secret = "s"
        api_base = "http://127.0.0.1:8000"
        http = _HttpOK()

    code, data, err = asyncio.run(
        bridge_mod.BridgeRunner.post_private_webhook(_Fake(), 123, {"text": "x"})
    )
    assert len(calls) == 2
    assert code == 200 and err is None

    timeout_calls = []

    class _HttpTimeout:
        async def post(self, url, **kwargs):
            timeout_calls.append(url)
            raise TimeoutError("read timed out")

    class _FakeTimeout(_Fake):
        http = _HttpTimeout()

    code, data, err = asyncio.run(
        bridge_mod.BridgeRunner.post_private_webhook(_FakeTimeout(), 123, {"text": "x"})
    )
    assert len(timeout_calls) == 1
    assert code == 0 and err


def test_pv_download_all_first_then_send_one_by_one(tmp_path, monkeypatch, db_factory):
    """The requested flow: download EVERY post first, then upload one by one.

    A post/part is queued to the bridge outbox only while it is the lead; the
    next post is queued only after the previous one has a real ``ok=true``
    bridge result (or ended failed/cancelled).
    """

    from sqlalchemy import select as _select

    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.core.database import AsyncSessionLocal
    from app.models.private_chat import PrivateChatContact, PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    async def fake_download(entry, *, quality, caption_lang=None, request_id="", max_height=None, token=None):
        root = Path(pv_downloader.download_root()) / request_id
        root.mkdir(parents=True, exist_ok=True)
        out = root / ((entry.get("id") or "x") + ".mp4")
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42x")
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
    tag = "seq-" + uuid.uuid4().hex[:6]

    async def scenario():
        async with AsyncSessionLocal() as db:
            db.add(PrivateChatContact(id=contact_id, user_id=tag, peer_id="1"))
            await db.flush()
            req = PvDownloadRequest(
                contact_id=contact_id, user_id=tag, peer_id="1", status="downloading",
                quality="best", entries={"tag": "", "header": False},
            )
            db.add(req)
            await db.flush()
            for pos in (1, 2, 3):
                db.add(
                    PvDownloadItem(
                        request_id=req.id, contact_id=contact_id, user_id=tag,
                        peer_id="1", position=pos, source_url=f"https://youtu.be/p{pos}",
                        source_id=f"p{pos}", title=f"پست {pos}", is_short=True,
                        status="pending",
                    )
                )
            await db.commit()
            try:
                stats = await pv_downloader.process_download_queue(db, engine=None)
                await db.commit()
                # Phase 1 done: all three posts are downloaded (files on disk).
                items = (
                    await db.execute(
                        _select(PvDownloadItem)
                        .where(PvDownloadItem.request_id == req.id)
                        .order_by(PvDownloadItem.position.asc())
                    )
                ).scalars().all()
                for it in items:
                    await db.refresh(it)
                    assert it.file_path and Path(it.file_path).exists()
                # Phase 2: ONLY the first post is queued; the others wait.
                assert stats["queued"] == 1
                assert items[0].status == "queued" and items[0].outbox_item_id
                assert items[1].status == "downloaded" and not items[1].outbox_item_id
                assert items[2].status == "downloaded" and not items[2].outbox_item_id
                assert req.status == "queued"

                def _files():
                    return [
                        o for o in bridge_service.read_outbox_items()
                        if o.get("kind") == "file"
                    ]

                assert len(_files()) == 1

                # Confirm post 1 -> it is sent and post 2 is queued (never ahead).
                bridge_service.write_outbox_result(
                    {"id": items[0].outbox_item_id, "ok": True, "mid": "1", "kind": "file"}
                )
                assert await pv_downloader.reconcile_download_items(db, commit=True) == 1
                await db.refresh(items[0])
                await db.refresh(items[1])
                assert items[0].status == "sent" and items[0].sent_at is not None
                assert items[1].status == "queued" and items[1].outbox_item_id
                assert items[2].status == "downloaded"
                assert len(_files()) == 2

                # Confirm post 2 -> post 3 becomes the lead and is queued.
                bridge_service.write_outbox_result(
                    {"id": items[1].outbox_item_id, "ok": True, "mid": "2", "kind": "file"}
                )
                assert await pv_downloader.reconcile_download_items(db, commit=True) == 1
                await db.refresh(items[1])
                await db.refresh(items[2])
                assert items[1].status == "sent"
                assert items[2].status == "queued" and items[2].outbox_item_id
                assert len(_files()) == 3

                # Confirm post 3 -> the whole request finished.
                bridge_service.write_outbox_result(
                    {"id": items[2].outbox_item_id, "ok": True, "mid": "3", "kind": "file"}
                )
                assert await pv_downloader.reconcile_download_items(db, commit=True) == 1
                await db.refresh(items[2])
                assert items[2].status == "sent"
                await db.refresh(req)
                assert req.status == "queued"
                done_texts = [
                    str(o.get("text") or "")
                    for o in bridge_service.read_outbox_items()
                    if o.get("kind") == "send" and "پایان فرایند ارسال" in str(o.get("text") or "")
                ]
                assert len(done_texts) == 1
            finally:
                from sqlalchemy import delete

                async with AsyncSessionLocal() as db2:
                    await db2.execute(
                        delete(PvDownloadItem).where(PvDownloadItem.request_id == req.id)
                    )
                    await db2.execute(
                        delete(PvDownloadRequest).where(PvDownloadRequest.id == req.id)
                    )
                    await db2.execute(
                        delete(PrivateChatContact).where(
                            PrivateChatContact.id == contact_id
                        )
                    )
                    await db2.commit()

    asyncio.run(scenario())


def test_pv_landscape_short_auto_vertical(tmp_path, monkeypatch, db_factory):
    """Every delivered Short must be vertical: a landscape short is re-framed."""

    from sqlalchemy import select as _select

    from app.bot.services import private_chat as pv
    from app.bot.services import pv_downloader
    from app.models.private_chat import PvDownloadItem, PvDownloadRequest

    _isolate_bridge(monkeypatch, tmp_path)
    _write_pv_state(tmp_path)

    async def fake_download(entry, *, quality, caption_lang=None, request_id="", max_height=None, token=None):
        root = Path(pv_downloader.download_root()) / request_id
        root.mkdir(parents=True, exist_ok=True)
        out = root / ((entry.get("id") or "x") + ".mp4")
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42x")
        return {
            "ok": True, "path": str(out), "file_name": out.name, "mime": "video/mp4",
            "size": out.stat().st_size, "title": entry.get("title"), "duration": 30.0,
            "is_short": True, "subtitle_text": "",
        }

    async def fake_caption(engine, **kwargs):
        return "کپشن تست"

    calls = {"n": 0}

    async def fake_apply_ratio(src, ratio):
        calls["n"] += 1
        assert ratio == "9:16"
        srcp = Path(src)
        outp = srcp.with_name(srcp.stem + "-9x16.mp4")
        outp.write_bytes(srcp.read_bytes())
        return {
            "ok": True, "path": str(outp), "file_name": outp.name,
            "size": outp.stat().st_size, "ratio": ratio,
        }

    monkeypatch.setattr(pv_downloader, "download_item", fake_download)
    monkeypatch.setattr(pv_downloader, "generate_caption", fake_caption)
    monkeypatch.setattr(pv_downloader, "apply_ratio", fake_apply_ratio)

    user = f"91{uuid.uuid4().int % 100000:05d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db, user, type("P", (), {"first_name": "ت", "last_name": None, "username": None})()
            )
            await db.commit()

            async def _make_request():
                req = PvDownloadRequest(
                    contact_id=contact.id, user_id=user, peer_id=user,
                    status="downloading", quality="best", caption_lang="fa",
                    total_items=1, entries={"tag": ""},  # no ratio chosen
                )
                db.add(req)
                await db.flush()
                item = PvDownloadItem(
                    request_id=req.id, contact_id=contact.id, user_id=user,
                    peer_id=user, position=1, source_url="https://youtu.be/s1",
                    source_id="s1", title="شورت", is_short=True, status="pending",
                )
                db.add(item)
                await db.commit()
                return req, item

            # A landscape short with no explicit ratio -> auto 9:16 re-frame.
            req, item = await _make_request()
            monkeypatch.setattr(pv_downloader, "probe_dimensions", lambda p: (1920, 1080))
            stats = await pv_downloader.process_download_queue(db, engine=None)
            await db.commit()
            assert stats["queued"] == 1
            await db.refresh(item)
            assert calls["n"] == 1
            assert item.result_detail.get("auto_vertical") is True
            assert str(item.file_path).endswith("-9x16.mp4")

            # A vertical short is left alone (never re-encoded needlessly).
            req2, item2 = await _make_request()
            monkeypatch.setattr(pv_downloader, "probe_dimensions", lambda p: (1080, 1920))
            stats2 = await pv_downloader.process_download_queue(db, engine=None)
            await db.commit()
            assert stats2["queued"] == 1
            await db.refresh(item2)
            assert calls["n"] == 1  # no extra conversion
            assert not item2.result_detail.get("auto_vertical")

    asyncio.run(scenario())
