"""Offline tests for the HERBIE subscription/plan system.

No live bridge/Ollama/provider call is made.  Plans are assigned per group and
per PV user through the dashboard API and enforced at real choke points
(download quality/quota, group schedule/AI config).  Tests run against a fresh
temp DB created from the models.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all mappers
from app.bot.services import private_chat as pv
from app.bot.services import pv_downloader, subscriptions
from app.main import app
from app.models.base import Base


def _login(client: TestClient) -> None:
    resp = client.post(
        "/dashboard/login", data={"secret": "test-secret"}, follow_redirects=False
    )
    assert resp.status_code == 303


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'subs_test.db'}")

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
# Catalog + resolution helpers
# ---------------------------------------------------------------------------


def test_catalog_and_normalization():
    assert subscriptions.GROUP_PLAN_CODES == ["bronze", "silver", "gold"]
    assert subscriptions.PV_PLAN_CODES == ["free", "bronze", "silver", "gold"]
    # Unknown/None values resolve to the configured default (gold preserves
    # current live behaviour).
    assert subscriptions.normalize_group_plan(None) == subscriptions.default_group_plan()
    assert subscriptions.normalize_pv_plan("nonsense") == subscriptions.default_pv_plan()
    # Catalog payload exposes both families.
    payload = subscriptions.catalog_payload()
    assert {p["code"] for p in payload["group_plans"]} == set(subscriptions.GROUP_PLAN_CODES)
    assert {p["code"] for p in payload["pv_plans"]} == set(subscriptions.PV_PLAN_CODES)


def test_group_plan_code_reads_model_and_dict():
    class Cfg:
        subscription_plan = "bronze"

    assert subscriptions.group_plan_code(Cfg()) == "bronze"
    assert subscriptions.group_plan_code({"subscription_plan": "silver"}) == "silver"
    assert subscriptions.group_plan_code(None) == subscriptions.default_group_plan()


def test_quality_options_respect_plan_height():
    class C:
        subscription_plan = "free"

    keys = [k for k, _ in subscriptions.quality_options_for(subscriptions.pv_max_height(C()))]
    assert "360" not in keys and "480" not in keys and "1080" not in keys
    assert "best" in keys and "audio" in keys

    class G:
        subscription_plan = "gold"

    keys_g = [k for k, _ in subscriptions.quality_options_for(subscriptions.pv_max_height(G()))]
    assert {"best", "1080", "720", "480", "360", "audio"}.issubset(set(keys_g))


def test_pv_feature_flags_per_plan():
    class Free:
        subscription_plan = "free"

    class Gold:
        subscription_plan = "gold"

    assert subscriptions.pv_feature(Free(), "part_split", default=False) is False
    assert subscriptions.pv_feature(Free(), "destination", default=False) is False
    assert subscriptions.pv_feature(Free(), "web_search", default=False) is False
    assert subscriptions.pv_feature(Gold(), "part_split", default=False) is True
    assert subscriptions.pv_feature(Gold(), "canned", default=False) is True
    assert subscriptions.pv_monthly_limit(Free()) == 5
    assert subscriptions.pv_monthly_limit(Gold()) == 300


# ---------------------------------------------------------------------------
# Dashboard API: assign plans
# ---------------------------------------------------------------------------


def test_subscriptions_api_and_page(tmp_path, monkeypatch):
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    with TestClient(app) as client:
        _login(client)
        page = client.get("/dashboard/subscriptions")
        assert page.status_code == 200
        assert "اشتراک" in page.text
        # Token controls now live on the subscriptions page and are named «هرباکس».
        assert "هرباکس باقی‌مانده" in page.text and "کیف پول هرباکس" in page.text
        assert "قابلیت‌های اضافی" in page.text
        # The token price list is embedded for the price cards next to the plans.
        assert "token_prices" in page.text and "subTokenPrices" in page.text
        # Section 2: per-user add-on controls + editable-rate editor are present.
        assert "subPricingEditor" in page.text and "ویرایش نرخ" in page.text
        assert "افزودنی" in page.text and "حالت مصرف" in page.text

        data = client.get("/api/subscriptions").json()
        assert "group_plans" in data and "pv_plans" in data
        assert "groups" in data and "contacts" in data

        # Create a group and assign the bronze plan.
        created = client.post(
            "/api/groups",
            json={"chat_id": f"@subgrp_{uuid.uuid4().hex[:8]}", "title": "گروه اشتراک"},
        )
        assert created.status_code == 200
        group_id = created.json()["id"]
        try:
            resp = client.post(
                "/api/subscriptions/groups",
                json={"plan": "bronze", "ids": [group_id]},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["ok"] and body["plan"] == "bronze" and body["changed"] == 1

            # Invalid plan code is rejected.
            bad = client.post(
                "/api/subscriptions/groups", json={"plan": "diamond", "ids": [group_id]}
            )
            assert bad.status_code == 400

            # The assigned plan shows up in the overview.
            overview = client.get("/api/subscriptions").json()
            row = next(g for g in overview["groups"] if g["id"] == group_id)
            assert row["plan"] == "bronze" and row["plan_explicit"] is True
        finally:
            client.delete(f"/api/groups/{group_id}")


def test_group_plan_gates_schedule_and_ai(tmp_path, monkeypatch):
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    with TestClient(app) as client:
        _login(client)
        created = client.post(
            "/api/groups",
            json={"chat_id": f"@gate_{uuid.uuid4().hex[:8]}", "title": "گروه گیت"},
        )
        group_id = created.json()["id"]
        try:
            # Default plan (gold) allows scheduling.
            ok = client.post(
                f"/api/groups/{group_id}/schedules",
                json={"action": "lock_all", "run_at": "23:59", "timezone": "Asia/Tehran"},
            )
            assert ok.status_code == 200, ok.text

            # Downgrade to bronze -> scheduling and AI config are blocked.
            client.post(
                "/api/subscriptions/groups", json={"plan": "bronze", "ids": [group_id]}
            )
            blocked = client.post(
                f"/api/groups/{group_id}/schedules",
                json={"action": "lock_all", "run_at": "23:59", "timezone": "Asia/Tehran"},
            )
            assert blocked.status_code == 403
            assert "پلن گروهی" in blocked.json()["detail"]

            ai_blocked = client.patch(
                f"/api/groups/{group_id}/ai/config", json={"updates": {"ai_enabled": True}}
            )
            assert ai_blocked.status_code == 403
        finally:
            client.delete(f"/api/groups/{group_id}")


# ---------------------------------------------------------------------------
# PV enforcement
# ---------------------------------------------------------------------------


def test_pv_assign_plan_and_quality_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    peer = f"70{uuid.uuid4().int % 1000000:06d}"
    headers = {"X-Herby-Secret": "test-secret"}
    with TestClient(app) as client:
        _login(client)
        client.patch(
            "/api/private/settings", json={"enabled": True, "open_access": True}
        )
        # An open-access sender auto-registers; it then appears in the API.
        client.post(
            f"/api/v1/webhook/eitaa/pv/{peer}",
            json={"event": "message", "private_chat": True, "peer_id": peer, "text": "سلام"},
            headers=headers,
        )
        contacts = client.get("/api/private/contacts").json()["contacts"]
        contact = next(c for c in contacts if str(c["user_id"]) == peer)

        resp = client.post(
            "/api/subscriptions/pv", json={"plan": "free", "ids": [contact["id"]]}
        )
        assert resp.status_code == 200 and resp.json()["changed"] == 1
        overview = client.get("/api/subscriptions").json()
        row = next(c for c in overview["contacts"] if c["id"] == contact["id"])
        assert row["plan"] == "free" and row["posts_limit"] == 5


def test_subscriptions_overview_reports_tokens(tmp_path, monkeypatch):
    """The subscriptions page exposes remaining tokens / cap and edits them.

    The per-user token controls moved here from the PV page; the token numbers
    are the same real plan/override values enforced at the download choke point.
    """

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    peer = f"75{uuid.uuid4().int % 1000000:06d}"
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
            c for c in client.get("/api/private/contacts").json()["contacts"]
            if str(c["user_id"]) == peer
        )
        client.post("/api/subscriptions/pv", json={"plan": "free", "ids": [contact["id"]]})

        row = next(
            c for c in client.get("/api/subscriptions").json()["contacts"]
            if c["id"] == contact["id"]
        )
        assert row["effective_limit"] == 5
        assert row["token_remaining"] == 5
        assert row["download_limit_override"] is None

        # Explicit token number via the dashboard limit API (used by the page).
        setr = client.post(
            f"/api/private/contacts/{contact['id']}/limit",
            json={"action": "set", "value": 9},
        )
        assert setr.status_code == 200
        assert setr.json()["contact"]["download_limit_override"] == 9
        row2 = next(
            c for c in client.get("/api/subscriptions").json()["contacts"]
            if c["id"] == contact["id"]
        )
        assert row2["effective_limit"] == 9 and row2["token_remaining"] == 9
        assert row2["download_limit_override"] == 9

        # 0 = unlimited -> no remaining number.
        client.post(
            f"/api/private/contacts/{contact['id']}/limit",
            json={"action": "set", "value": 0},
        )
        row3 = next(
            c for c in client.get("/api/subscriptions").json()["contacts"]
            if c["id"] == contact["id"]
        )
        assert row3["effective_limit"] == 0 and row3["token_remaining"] is None


def test_pv_download_quota_blocks_when_exhausted(tmp_path, monkeypatch, db_factory):
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    user = f"71{uuid.uuid4().int % 1000000:06d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db,
                user,
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            contact.subscription_plan = "free"
            await db.commit()
            settings_row = await pv.get_settings_row(db)
            # Five posts already consumed this month -> next request is blocked.
            from app.models.private_chat import PvDownloadItem, PvDownloadRequest

            req = PvDownloadRequest(
                contact_id=contact.id,
                user_id=user,
                peer_id=user,
                status="queued",
                source_kind="url",
                selected=[],
                entries={},
            )
            db.add(req)
            await db.flush()
            for i in range(5):
                db.add(
                    PvDownloadItem(
                        request_id=req.id,
                        contact_id=contact.id,
                        user_id=user,
                        peer_id=user,
                        position=i + 1,
                        status="sent",
                    )
                )
            await db.commit()
            reply, intent = await pv._start_download_request(
                db, contact, "https://youtu.be/abc", settings_row
            )
            assert intent == "download_quota_exceeded"
            assert "سقف" in reply

    asyncio.run(scenario())


def test_pv_free_plan_skips_optional_steps(tmp_path, monkeypatch, db_factory):
    """A free-plan user goes quality -> straight to download (no lang/header/dest)."""
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    user = f"72{uuid.uuid4().int % 1000000:06d}"

    async def fake_download(entry, *, quality, caption_lang=None, request_id="", max_height=None, token=None):
        return {
            "ok": True,
            "file_path": str(tmp_path / f"{entry.get('id')}.mp4"),
            "title": entry.get("title"),
            "ext": "mp4",
            "size": 1024,
            "mime": "video/mp4",
            "duration": entry.get("duration"),
            "is_short": bool(entry.get("is_short")),
            "subtitle_text": "",
        }

    monkeypatch.setattr(pv_downloader, "download_item", fake_download)

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db,
                user,
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            contact.subscription_plan = "free"
            await db.commit()
            settings_row = await pv.get_settings_row(db)
            # Build a request directly with plan metadata.
            from app.models.private_chat import PvDownloadRequest

            req = PvDownloadRequest(
                contact_id=contact.id,
                user_id=user,
                peer_id=user,
                status="awaiting_quality",
                source_kind="url",
                selected=[],
                entries={
                    "entries": [
                        {"url": "https://youtu.be/a", "id": "a", "title": "A", "is_short": True}
                    ],
                    "chosen": [
                        {"url": "https://youtu.be/a", "id": "a", "title": "A", "is_short": True}
                    ],
                    "plan": "free",
                    "max_height": 240,
                    "caption_style": "none",
                },
            )
            db.add(req)
            await db.flush()
            reply, intent = await pv._handle_download_menu(db, contact, req, "1")
            # The chosen post is a Short, so the ratio (Section 3) is asked first.
            assert intent == "download_ratio_menu"
            reply, intent = await pv._handle_download_menu(db, contact, req, "1")
            # With caption_style none, free skips lang/header/dest and reaches
            # the final send-strategy question.
            assert intent == "download_send_strategy_menu"
            reply, intent = await pv._handle_download_menu(db, contact, req, "رد کردن")
            # «رد کردن» keeps the dashboard/env default strategy.
            assert intent == "download_started"
            assert req.status == "downloading"
            # The chosen ratio (نسبت اصلی) is stored on the request.
            assert (req.entries or {}).get("ratio") == "original"

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Section 2: per-user add-ons + editable rates
# ---------------------------------------------------------------------------


def test_catalog_exposes_addons_billing_and_pricing():
    """The catalog carries the four add-ons, the two billing modes and rates."""

    payload = subscriptions.catalog_payload()
    assert {a["key"] for a in payload["addons"]} == set(subscriptions.PV_ADDONS)
    assert {m["key"] for m in payload["billing_modes"]} == {"plan", "tokens"}
    assert "token_prices" in payload["pricing"]
    assert payload["pricing"]["token_prices"]["short"]["1080"] == 2.5


def test_effective_pv_addons_plan_then_user_override():
    class Free:
        subscription_plan = "free"
        addon_topic_search = None
        addon_repo_post = None
        addon_caption = None
        addon_repo_target = None

    class Gold:
        subscription_plan = "gold"
        addon_topic_search = None
        addon_repo_post = None
        addon_caption = None
        addon_repo_target = None

    free = subscriptions.effective_pv_addons(Free())
    assert free["topic_search"] is True      # free default on
    assert free["repo_post"] is False        # free default off
    assert free["caption"] is False

    gold = subscriptions.effective_pv_addons(Gold())
    assert gold == {"topic_search": True, "repo_post": True, "caption": True, "repo_target": True}

    # A per-user override (True/False) wins over the plan default.
    Free.addon_repo_post = True
    Free.addon_caption = False
    over = subscriptions.effective_pv_addons(Free())
    assert over["repo_post"] is True
    assert over["caption"] is False


def test_normalize_token_prices_validates_and_clamps():
    normalised = subscriptions.normalize_token_prices({"short": {"720": "3.5", "bogus": 9}})
    assert normalised["short"]["720"] == 3.5
    assert "bogus" not in normalised["short"]
    # Out-of-range / non-numeric values are ignored (defaults kept).
    bad = subscriptions.normalize_token_prices({"short": {"480": -1, "360": "x"}})
    assert bad["short"]["480"] == 1.5 and bad["short"]["360"] == 1.0


def test_pricing_override_changes_download_cost():
    try:
        subscriptions.set_token_prices({"short": {"1080": 7.5}})
        assert subscriptions.download_cost("short", "1080") == 7.5
    finally:
        subscriptions.set_token_prices(None)
    # Back to the built-in default after clearing the override.
    assert subscriptions.download_cost("short", "1080") == 2.5


def test_pricing_api_roundtrip(tmp_path, monkeypatch, db_factory):
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    folders = ("EITAA_BRIDGE_PV_FILE", "EITAA_BRIDGE_STATE_FILE", "EITAA_BRIDGE_OUTBOX_DIR",
               "EITAA_BRIDGE_RESULTS_DIR", "EITAA_BRIDGE_MAP_FILE", "EITAA_BRIDGE_CURSORS_FILE")
    for name in folders:
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    with TestClient(app) as client:
        _login(client)
        got = client.get("/api/subscriptions/pricing")
        assert got.status_code == 200
        body = got.json()
        assert body["token_prices"]["long"]["best"] == 3.0
        assert body["default_billing_mode"] in {"plan", "tokens"}

        saved = client.post(
            "/api/subscriptions/pricing",
            json={"token_prices": {"short": {"1080": 4.5}}, "default_billing_mode": "tokens"},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["token_prices"]["short"]["1080"] == 4.5
        assert saved.json()["default_billing_mode"] == "tokens"
        # Restore the shared persisted row (and the in-memory overrides) so other
        # tests — which reuse this temp DB — still see the built-in defaults.
        restored = client.post(
            "/api/subscriptions/pricing",
            json={"token_prices": {}, "default_billing_mode": "plan"},
        )
        assert restored.status_code == 200
        subscriptions.set_token_prices(None)
        subscriptions.set_default_billing_mode(None)


def test_pv_addon_api_and_effective_gate(tmp_path, monkeypatch):
    """Admin grants the repo_post add-on for one user via the dashboard API."""

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    peer = f"76{uuid.uuid4().int % 1000000:06d}"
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
            c for c in client.get("/api/private/contacts").json()["contacts"]
            if str(c["user_id"]) == peer
        )
        # Free plan -> repo_post defaults off.
        client.post("/api/subscriptions/pv", json={"plan": "free", "ids": [contact["id"]]})
        row = next(
            c for c in client.get("/api/subscriptions").json()["contacts"]
            if c["id"] == contact["id"]
        )
        assert row["addons"]["repo_post"] is False

        grant = client.post(
            "/api/subscriptions/pv/addons",
            json={"ids": [contact["id"]], "addons": {"repo_post": True}},
        )
        assert grant.status_code == 200 and grant.json()["changed"] == 1
        row2 = next(
            c for c in client.get("/api/subscriptions").json()["contacts"]
            if c["id"] == contact["id"]
        )
        assert row2["addons"]["repo_post"] is True
        assert row2["addon_overrides"]["repo_post"] is True

        # Clear back to the plan default.
        client.post(
            "/api/subscriptions/pv/addons",
            json={"ids": [contact["id"]], "addons": {"repo_post": "default"}},
        )
        row3 = next(
            c for c in client.get("/api/subscriptions").json()["contacts"]
            if c["id"] == contact["id"]
        )
        assert row3["addons"]["repo_post"] is False
        assert row3["addon_overrides"]["repo_post"] is None


def test_topic_search_addon_gate(tmp_path, monkeypatch, db_factory):
    """A user without the topic-search add-on cannot run «دانلود موضوع»."""

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    user = f"77{uuid.uuid4().int % 1000000:06d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db,
                user,
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            contact.subscription_plan = "free"
            contact.addon_topic_search = False
            await db.commit()
            settings_row = await pv.get_settings_row(db)
            reply, intent = await pv._start_download_request(
                db, contact, "دانلود موضوع \"گربه\"", settings_row, topic="گربه"
            )
            assert intent == "download_topic_search_locked"
            assert "جست" in reply

    asyncio.run(scenario())


def test_billing_mode_tokens_skips_plan_limit(tmp_path, monkeypatch, db_factory):
    """In ``tokens`` mode the plan monthly cap does not gate the download."""

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    user = f"78{uuid.uuid4().int % 1000000:06d}"

    async def scenario():
        async with db_factory() as db:
            await pv.update_settings(db, enabled=True, open_access=True, commit=True)
            contact = await pv._auto_register_contact(
                db,
                user,
                type("P", (), {"first_name": "ت", "last_name": None, "username": None})(),
            )
            contact.subscription_plan = "free"
            contact.billing_mode = "tokens"
            contact.token_balance = 50.0  # pays from the wallet instead
            await db.commit()
            settings_row = await pv.get_settings_row(db)
            from app.models.private_chat import PvDownloadItem, PvDownloadRequest

            req = PvDownloadRequest(
                contact_id=contact.id, user_id=user, peer_id=user,
                status="queued", source_kind="url", selected=[], entries={},
            )
            db.add(req)
            await db.flush()
            for i in range(5):
                db.add(PvDownloadItem(
                    request_id=req.id, contact_id=contact.id, user_id=user,
                    peer_id=user, position=i + 1, status="sent",
                ))
            await db.commit()
            early, plan_code, feats, _h, remaining = await pv._download_preflight(
                db, contact, settings_row, text="https://youtu.be/abc"
            )
            # No plan-cap block even though 5 posts are used on a 5-post plan.
            assert early is None
            assert remaining is None

    asyncio.run(scenario())


def test_group_subscription_dates_api_and_group_page(tmp_path, monkeypatch):
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    with TestClient(app) as client:
        _login(client)
        created = client.post(
            "/api/groups",
            json={"chat_id": f"@dates_{uuid.uuid4().hex[:8]}", "title": "گروه تاریخ"},
        )
        group_id = created.json()["id"]
        try:
            page = client.get(f"/dashboard/groups/{group_id}")
            assert page.status_code == 200
            assert "subscriptionCard" in page.text and "تاریخ شروع اشتراک" in page.text

            saved = client.post(
                "/api/subscriptions/groups/dates",
                json={"id": group_id, "start_date": "2027-01-01", "end_date": "2027-02-01"},
            )
            assert saved.status_code == 200, saved.text
            assert saved.json()["subscription_start"] == "2027-01-01"
            assert saved.json()["subscription_end"] == "2027-02-01"

            overview = client.get("/api/subscriptions").json()
            row = next(g for g in overview["groups"] if g["id"] == group_id)
            assert row["subscription_start"] == "2027-01-01"
            assert row["subscription_end"] == "2027-02-01"
        finally:
            client.delete(f"/api/groups/{group_id}")
