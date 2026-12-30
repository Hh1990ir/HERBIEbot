"""Offline tests for «ادمین پست» (post-admin, Sections 5-6).

No live bridge/Telegram/Ollama/provider call is made.  Telegram fetching is
replaced with a fake coroutine; Eitaa delivery is queued to a temp outbox (a
real ``queued`` result, never a claimed delivered one).
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all mappers
from app.bot.services import post_admin, telegram_source
from app.main import app
from app.models.base import Base
from app.models.private_chat import PrivateChatContact


def _login(client: TestClient) -> None:
    resp = client.post(
        "/dashboard/login", data={"secret": "test-secret"}, follow_redirects=False
    )
    assert resp.status_code == 303


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'post_admin.db'}")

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
# Parsing / normalization
# ---------------------------------------------------------------------------


def test_post_admin_command_parsing():
    assert post_admin.parse_post_admin_command("منبع ها") == {"action": "list_sources"}
    assert post_admin.parse_post_admin_command("فهرست منابع") == {"action": "list_sources"}
    add = post_admin.parse_post_admin_command("افزودن منبع @my_channel")
    assert add and add["action"] == "add_source" and add["link"] == "@my_channel"
    delete = post_admin.parse_post_admin_command("حذف منبع کانال A")
    assert delete and delete["action"] == "delete_source" and "کانال A" in delete["query"]
    start = post_admin.parse_post_admin_command(
        "ادمین پست https://t.me/example_channel"
    )
    assert start and start["action"] == "start"
    assert "t.me/example_channel" in start["link"]
    assert post_admin.parse_post_admin_command("سلام چطوری؟") is None


def test_schedule_normalization_and_next_run():
    sched = post_admin.normalize_schedule(
        {
            "schedule_mode": "interval",
            "interval_minutes": 5,
            "posts_per_run": 3,
            "run_hour": 25,
            "run_minute": 99,
        }
    )
    assert sched == {
        "schedule_mode": "interval",
        "interval_minutes": 5,
        "posts_per_run": 3,
        "run_hour": 23,
        "run_minute": 59,
    }
    assert post_admin.normalize_schedule({"schedule_mode": "bogus"})["schedule_mode"] == "immediate"

    class R:
        schedule_mode = "interval"
        interval_minutes = 30
        run_hour = 0
        run_minute = 0

    now = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    assert post_admin.compute_next_run(R(), now=now) == now + timedelta(minutes=30)

    class H:
        schedule_mode = "hourly"
        interval_minutes = 60
        run_hour = 9
        run_minute = 30

    nxt = post_admin.compute_next_run(H(), now=now)
    local = nxt.astimezone(post_admin.iran_tz())
    assert (local.hour, local.minute) == (9, 30) and nxt > now

    class I:
        schedule_mode = "immediate"

    assert post_admin.compute_next_run(I(), now=now) is None


def test_caption_build_and_curse_filter():
    opts = {"bold_caption": True, "bold_tag": True, "emoji": True, "curse_filter": True}
    out = post_admin.build_caption("خبر مهم", opts, tag="کانال ما", index=0)
    assert out["filtered"] is False
    assert out["caption"].startswith("<b>")
    assert "خبر مهم" in out["caption"] and "کانال ما" in out["caption"]
    assert "<b>" in out["caption"]

    filtered = post_admin.build_caption("این یک فحش است", opts)
    assert filtered["filtered"] is True and filtered["caption"] == ""

    plain = post_admin.build_caption("متن", {"curse_filter": False}, html=False)
    assert "<b>" not in plain["caption"]


def test_settings_volumes_prices_roundtrip():
    assert post_admin.normalize_volumes({"bronze": 42, "gold": "x", "silver": "9"}) == {
        "bronze": 42,
        "silver": 9,
        "gold": 800,
    }
    prices = post_admin.normalize_prices({"silver": {"per_post": 2.5, "monthly": 7}})
    assert prices["silver"] == {"monthly": 7.0, "per_post": 2.5}
    assert prices["bronze"] == post_admin.default_prices()["bronze"]


def test_telegram_status_honest_when_disabled():
    status = telegram_source.telegram_status()
    # Default build has Telegram disabled; the client reports it honestly.
    assert status["state"] in {"disabled", "unconfigured", "telethon_missing", "ok"}
    assert "note" in status and status["enabled"] is False


# ---------------------------------------------------------------------------
# Service: sources, requests, run pipeline, usage
# ---------------------------------------------------------------------------


def test_source_crud(db_factory):
    async def scenario():
        async with db_factory() as db:
            row = await post_admin.create_source(
                db, name="منبع A", link="@chan_a", platform="telegram"
            )
            assert row.joined is False and row.platform == "telegram"
            rows = await post_admin.list_sources(db, owner_user_id="77")
            # owner None + global visible
            assert any(r.id == row.id for r in rows)
            assert await post_admin.delete_source(db, row.id) is True
            assert await post_admin.delete_source(db, "missing") is False

    asyncio.run(scenario())


def test_request_lifecycle_and_activation(db_factory):
    async def scenario():
        async with db_factory() as db:
            row = await post_admin.create_request(
                db,
                user_id="88",
                source_ref="@chan",
                target_kind="repo",
                target_peer_id="-100123",
                schedule={"schedule_mode": "interval", "interval_minutes": 15},
            )
            assert row.status == "draft" and row.active is False

            # Missing target -> activation refused honestly.
            row.target_peer_id = None
            await db.commit()
            with pytest.raises(ValueError):
                await post_admin.set_active(db, row.id, True)

            upd = await post_admin.update_request(db, row.id, {"target_peer_id": "-1009"})
            assert upd.target_peer_id == "-1009"
            active = await post_admin.set_active(db, row.id, True)
            assert active.active is True and active.status == "scheduled"
            assert active.next_run_at is not None

            data = post_admin.request_dict(active, include_entries=True)
            assert data["schedule_mode"] == "interval" and data["entries"] == {}

            stopped = await post_admin.set_active(db, row.id, False)
            assert stopped.active is False and stopped.next_run_at is None

    asyncio.run(scenario())


def test_run_request_queues_to_bridge_and_counts_history(db_factory, tmp_path, monkeypatch):
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))

    async def fake_fetch(link, *, limit=5):
        return {
            "ok": True,
            "posts": [
                {"id": "1", "text": "پست اول", "media": {"type": "text"}},
                {"id": "2", "text": "پست دوم", "media": {"type": "text"}},
            ],
        }

    async def fake_download(link, post_id, dest_dir):
        return {"ok": False, "error": "no media"}

    monkeypatch.setattr(telegram_source, "fetch_posts", fake_fetch)
    monkeypatch.setattr(telegram_source, "download_media", fake_download)

    async def scenario():
        async with db_factory() as db:
            row = await post_admin.create_request(
                db,
                user_id="99",
                source_ref="@chan",
                target_peer_id="-100777",
                schedule={"schedule_mode": "immediate"},
                options={"emoji": False, "curse_filter": False},
            )
            result = await post_admin.run_request(db, row)
            assert result["ok"] is True and result["sent"] == 2
            assert result["delivery_verified"] is False
            assert row.sent_count == 2 and row.status == "done" and row.active is False
            assert len(row.entries.get("history") or []) == 1

            used = await post_admin.posts_used_this_month(db, "99")
            assert used == 2

    asyncio.run(scenario())


def test_run_request_pending_without_target(db_factory, tmp_path, monkeypatch):
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))

    async def fake_fetch(link, *, limit=5):
        return {"ok": True, "posts": [{"id": "1", "text": "x", "media": {"type": "text"}}]}

    monkeypatch.setattr(telegram_source, "fetch_posts", fake_fetch)

    async def scenario():
        async with db_factory() as db:
            row = await post_admin.create_request(db, user_id="100", source_ref="@chan")
            result = await post_admin.run_request(db, row)
            # No target peer -> the item fails honestly (never faked as sent).
            assert result["failed"] == 1 and result["sent"] == 0
            assert row.failed_count == 1

    asyncio.run(scenario())


def test_plan_view_payload(db_factory):
    async def scenario():
        async with db_factory() as db:
            settings_row = await post_admin.get_settings_row(db)
            assert settings_row.enabled is True

            class Contact:
                post_admin_plan = "silver"

            assert post_admin.is_post_admin_enabled(Contact()) is True
            assert post_admin.remaining_posts(settings_row, Contact(), 10) == 290
            view = post_admin.view_payload(settings_row, Contact(), used=10)
            assert view == {
                "enabled": True,
                "plan": "silver",
                "plan_title": post_admin.POST_PLANS["silver"]["title_fa"],
                "volume": 300,
                "used": 10,
                "remaining": 290,
            }

            class Off:
                post_admin_plan = None

            assert post_admin.is_post_admin_enabled(Off()) is False
            assert post_admin.view_payload(settings_row, Off())["enabled"] is False

    asyncio.run(scenario())


def test_worker_disabled_returns_none(monkeypatch):
    monkeypatch.setattr(post_admin.settings, "POST_ADMIN_ENABLED", False)
    assert post_admin.start_post_admin_worker() is None


# ---------------------------------------------------------------------------
# Dashboard API + pages (Sections 5-6)
# ---------------------------------------------------------------------------


def test_post_admin_page_and_api(tmp_path, monkeypatch):
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("POST_ADMIN_DIR", str(tmp_path / "pa_media"))
    peer = f"78{uuid.uuid4().int % 1000000:06d}"
    headers = {"X-Herby-Secret": "test-secret"}
    with TestClient(app) as client:
        _login(client)
        client.patch("/api/private/settings", json={"enabled": True, "open_access": True})
        client.post(
            f"/api/v1/webhook/eitaa/pv/{peer}",
            json={"event": "message", "private_chat": True, "peer_id": peer, "text": "سلام"},
            headers=headers,
        )
        contact = next(
            c
            for c in client.get("/api/private/contacts").json()["contacts"]
            if str(c["user_id"]) == peer
        )

        # Pages render with the real «ادمین پست» chrome.
        page = client.get("/dashboard/post-admin")
        assert page.status_code == 200 and "ادمین پست" in page.text
        subs = client.get("/dashboard/subscriptions")
        assert subs.status_code == 200 and "ادمین پست" in subs.text

        overview = client.get("/api/post-admin").json()
        assert "settings" in overview and "telegram" in overview
        assert overview["settings"]["enabled"] is True

        # Settings edit (volumes + rates) round-trips.
        upd = client.post(
            "/api/post-admin/settings",
            json={"volumes": {"gold": 900}, "prices": {"gold": {"per_post": 4}}},
        )
        assert upd.status_code == 200
        assert upd.json()["settings"]["volumes"]["gold"] == 900
        assert upd.json()["settings"]["prices"]["gold"]["per_post"] == 4.0

        # Source CRUD via the API.
        src = client.post(
            "/api/post-admin/sources",
            json={"name": "منبع تست", "link": "@test_chan", "platform": "telegram"},
        )
        assert src.status_code == 200
        source_id = src.json()["source"]["id"]

        # Request create + activate requires a target.
        req = client.post(
            "/api/post-admin/requests",
            json={
                "user_id": peer,
                "source_id": source_id,
                "target_kind": "repo",
                "target_peer_id": "-100555",
                "schedule_mode": "hourly",
                "run_hour": 8,
                "run_minute": 15,
            },
        )
        assert req.status_code == 200
        request_id = req.json()["request"]["id"]
        act = client.post(
            f"/api/post-admin/requests/{request_id}/activate?active=true"
        )
        assert act.status_code == 200 and act.json()["request"]["active"] is True

        # Enable post-admin for the user via the subscriptions endpoint.
        assign = client.post(
            "/api/subscriptions/post-admin",
            json={"plan": "gold", "ids": [contact["id"]]},
        )
        assert assign.status_code == 200 and assign.json()["changed"] == 1
        overview = client.get("/api/post-admin").json()
        user_row = next(u for u in overview["users"] if u["id"] == contact["id"])
        assert user_row["post_admin"]["plan"] == "gold"
        assert user_row["post_admin"]["remaining"] == 900

        # Invalid plan is rejected.
        bad = client.post(
            "/api/subscriptions/post-admin",
            json={"plan": "diamond", "ids": [contact["id"]]},
        )
        assert bad.status_code == 400

        # Disabling clears the plan (user drops out of the post-admin list).
        off = client.post(
            "/api/subscriptions/post-admin",
            json={"plan": "off", "ids": [contact["id"]]},
        )
        assert off.status_code == 200 and off.json()["plan"] is None

        client.delete(f"/api/post-admin/sources/{source_id}")
        client.delete(f"/api/post-admin/requests/{request_id}")

        # Restore the shared temp DB's PV switch (other tests assume the default
        # ``enabled=False`` state; the settings row is a singleton).
        client.patch("/api/private/settings", json={"enabled": False})


def test_post_admin_requires_global_manage(tmp_path, monkeypatch):
    """The post-admin API/page is manage-global only."""

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    with TestClient(app) as client:
        # Unauthenticated page -> redirect; API -> 401.
        page = client.get("/dashboard/post-admin", follow_redirects=False)
        assert page.status_code in (303, 403)
        resp = client.get("/api/post-admin")
        assert resp.status_code == 401
