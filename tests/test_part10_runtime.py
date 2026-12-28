"""Offline tests for Part 10 dashboard sections A-J and extended parsing.

All tests are strictly offline/mocked: no live Eitaa bridge session, no external
provider HTTP calls. Bridge deliveries stay queued/pending and are never marked
delivered unless a bridge result file exists.
"""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.bot.handlers.natural import parse_natural
from app.main import app


def _login(client: TestClient) -> None:
    resp = client.post(
        "/dashboard/login", data={"secret": "test-secret"}, follow_redirects=False
    )
    assert resp.status_code == 303


def _new_group(client: TestClient) -> str:
    resp = client.post(
        "/api/groups",
        json={
            "chat_id": f"@part10_{uuid.uuid4().hex[:10]}",
            "title": "گروه آزمایشی پارت ۱۰",
            "bot_is_admin": True,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def test_extended_parser_intents_and_strictness():
    cases = {
        "عکس بساز: یک گربه سیاه": "fun_image",
        "به حافظه اضافه کن علی فوتبال دوست دارد": "add_memory",
        "حافظه": "list_memory",
        "فراموش کن فوتبال": "delete_memory",
        "گزارش آماری هفته": "analytics_report",
        "گزارش اعضا": "member_report",
        "ذخیره گزارش با نام هفتگی هفته": "saved_report_save",
        "تبدیل تاریخ ۱۴۰۳/۰۱/۰۱": "date_convert",
        "امروز چندمه": "calendar_today",
        "ترجمه سلام به انگلیسی": "translate_text",
        "جستجو هوش مصنوعی": "web_search",
        "خبر درباره فناوری": "fun_news",
        "شعر بگو درباره باران": "ai_poem",
        "صدا بساز: سلام دنیا": "tts_generate",
        "تاریخچه محتوا": "content_history",
        "تاریخچه تخلفات": "violation_history",
        "تاریخچه قوانین": "rules_history",
        "پاکسازی تبلیغات تایید": "cleanup_messages",
        "زمان‌بندی قفل 23:30": "schedule_action",
        "زمان‌بندی‌ها": "schedule_list",
        "لغو زمان‌بندی sched-1": "schedule_cancel",
    }
    for text, expected in cases.items():
        assert parse_natural(text).intent == expected, text

    cleanup = parse_natural("پاکسازی تبلیغات")
    assert cleanup.intent == "cleanup_messages"
    assert cleanup.text_arg == "ads"
    assert cleanup.text_arg2.endswith("|0")

    # Free-form conversation/harmless text must stay unparsed as a command.
    for prose in (
        "امروز هوا خیلی خوب است و حالم خوبه",
        "دیروز رفتم خرید",
        "سلام خوبی؟",
    ):
        assert parse_natural(prose).intent in {"chat", "unknown", "greeting"}, prose


def test_part10_dashboard_a_j_flow():
    with TestClient(app) as client:
        _login(client)
        group_id = _new_group(client)
        try:
            # --- A/B system + platform status (no secrets) ---
            sys_resp = client.get("/api/system/status")
            assert sys_resp.status_code == 200, sys_resp.text
            sys_data = sys_resp.json()
            assert sys_data["database"]["ok"] is True
            assert sys_data["service"]["status"] == "ok"
            assert sys_data["database"]["counts"]["groups"] >= 1
            assert "telegram" in sys_data["platforms"]
            assert "test-secret" not in sys_resp.text

            plat = client.get("/api/platforms/status")
            assert plat.status_code == 200, plat.text
            plat_data = plat.json()
            assert plat_data["telegram"]["functional"] is False
            assert "eitaa" in plat_data["platforms"] and "telegram" in plat_data["platforms"]
            assert isinstance(plat_data["providers"], list)
            assert "API_KEY=" not in plat.text

            tg = client.post("/api/platforms/telegram/test", json={})
            assert tg.status_code == 200
            assert tg.json()["supported"] is False
            assert tg.json()["status"] == "unsupported"

            eitaa_test = client.post(
                "/api/platforms/eitaa/test", json={"group_id": group_id}
            )
            assert eitaa_test.status_code == 200
            assert eitaa_test.json()["live_verified"] is False

            logs = client.get("/api/logs")
            assert logs.status_code == 200
            assert "logs" in logs.json()
            cleanup_logs = client.post("/api/logs/cleanup")
            assert cleanup_logs.status_code == 200
            assert "removed" in cleanup_logs.json()

            # --- Feature settings validation + persistence ---
            feats = client.get(f"/api/groups/{group_id}/features")
            assert feats.status_code == 200
            assert set(feats.json()["features"]) >= {
                "security", "analytics", "memory", "media", "search",
                "news", "weather", "calendar", "translation", "economy",
            }
            bad = client.patch(
                f"/api/groups/{group_id}/features/security",
                json={"updates": {"not_a_real_key": True}},
            )
            assert bad.status_code == 400
            sec_save = client.patch(
                f"/api/groups/{group_id}/features/security",
                json={"updates": {"mute_minutes": 90, "anti_spam_enabled": False}},
            )
            assert sec_save.status_code == 200, sec_save.text
            assert sec_save.json()["settings"]["mute_minutes"] == 90
            assert sec_save.json()["settings"]["anti_spam_enabled"] is False
            read_back = client.get(f"/api/groups/{group_id}/features/security").json()
            assert read_back["settings"]["mute_minutes"] == 90

            # --- C management / members / moderation queue ---
            mgmt = client.get(f"/api/groups/{group_id}/management")
            assert mgmt.status_code == 200, mgmt.text
            mgmt_data = mgmt.json()
            assert len(mgmt_data["locks"]["keys"]) == 36
            assert mgmt_data["locks"]["profile"] != "locked"
            assert "members" in mgmt_data

            members = client.get(f"/api/groups/{group_id}/members")
            assert members.status_code == 200
            assert members.json()["count"] >= 0

            mod = client.post(
                f"/api/groups/{group_id}/members/900001/moderation",
                json={"action": "warn", "reason": "تست هشدار"},
            )
            assert mod.status_code == 200, mod.text
            mod_data = mod.json()
            assert mod_data["parsed_intent"] == "warn_user"
            assert "edit_about" not in str(mod_data)

            # --- E analytics / exports / saved reports ---
            analytics = client.get(
                f"/api/groups/{group_id}/analytics", params={"range": "week"}
            )
            assert analytics.status_code == 200, analytics.text
            adata = analytics.json()
            assert len(adata["charts"]) == 8
            assert "messages" in adata["metrics"]
            assert adata["range"]["key"] == "week"
            assert "peak_hour_label" in adata

            member_stats = client.get(
                f"/api/groups/{group_id}/analytics/members",
                params={"range": "week", "sort_by": "messages", "order": "desc"},
            )
            assert member_stats.status_code == 200
            assert "members" in member_stats.json()

            csv_resp = client.get(
                f"/api/groups/{group_id}/analytics/export", params={"format": "csv"}
            )
            assert csv_resp.status_code == 200
            assert "text/csv" in csv_resp.headers["content-type"]
            assert len(csv_resp.content) > 0
            xlsx_resp = client.get(
                f"/api/groups/{group_id}/analytics/export", params={"format": "xlsx"}
            )
            assert xlsx_resp.status_code == 200
            assert xlsx_resp.content[:2] == b"PK"
            bad_fmt = client.get(
                f"/api/groups/{group_id}/analytics/export", params={"format": "pdf"}
            )
            assert bad_fmt.status_code == 400

            saved = client.post(
                f"/api/groups/{group_id}/analytics/reports",
                json={"name": "گزارش هفتگی تست", "range_key": "week"},
            )
            assert saved.status_code == 200, saved.text
            report_id = saved.json()["report"]["id"]
            reports = client.get(f"/api/groups/{group_id}/analytics/reports").json()
            assert any(r["id"] == report_id for r in reports["reports"])
            selected = client.post(
                f"/api/groups/{group_id}/analytics/reports/{report_id}/select"
            )
            assert selected.status_code == 200
            assert selected.json()["ok"] is True
            deleted = client.delete(
                f"/api/groups/{group_id}/analytics/reports/{report_id}"
            )
            assert deleted.status_code == 200

            # --- D security cleanup confirm flow + scheduled actions ---
            sec = client.get(f"/api/groups/{group_id}/security")
            assert sec.status_code == 200
            assert sec.json()["settings"]["anti_spam_enabled"] is False

            need_confirm = client.post(
                f"/api/groups/{group_id}/security/cleanup",
                json={"category": "ads", "confirm": False},
            )
            assert need_confirm.status_code == 200, need_confirm.text
            assert need_confirm.json()["report"]["status"] == "awaiting_confirmation"

            confirmed = client.post(
                f"/api/groups/{group_id}/security/cleanup",
                json={"category": "ads", "confirm": True},
            )
            assert confirmed.status_code == 200, confirmed.text
            assert confirmed.json()["report"]["status"] in {"pending_bridge", "no_candidates"}
            if confirmed.json()["report"]["status"] == "pending_bridge":
                assert confirmed.json()["note"]

            sched_bad = client.post(
                f"/api/groups/{group_id}/schedules",
                json={"action": "delete_everything", "run_at": "23:30"},
            )
            assert sched_bad.status_code == 400
            sched = client.post(
                f"/api/groups/{group_id}/schedules",
                json={"action": "lock_all", "run_at": "23:30", "recurrence": "daily"},
            )
            assert sched.status_code == 200, sched.text
            sched_id = sched.json()["schedule"]["id"]
            listed = client.get(f"/api/groups/{group_id}/schedules").json()
            assert any(s["id"] == sched_id for s in listed["schedules"])
            cancelled = client.delete(f"/api/groups/{group_id}/schedules/{sched_id}")
            assert cancelled.status_code == 200

            # --- F AI + memory ---
            ai = client.get(f"/api/groups/{group_id}/ai")
            assert ai.status_code == 200, ai.text
            assert "AI_PROVIDER_ORDER" not in str(ai.json().keys())
            assert "chatbot" in ai.json() and "memory" in ai.json()
            ai_patch = client.patch(
                f"/api/groups/{group_id}/ai/config",
                json={"updates": {"trigger": "addressed", "prefix": "هربی", "personality": "friendly"}},
            )
            assert ai_patch.status_code == 200, ai_patch.text
            assert ai_patch.json()["chatbot"]["trigger"] == "addressed"

            mem_add = client.post(
                f"/api/groups/{group_id}/memories",
                json={"content": "علی فوتبال دوست دارد", "category": "preference", "user_id": "123"},
            )
            assert mem_add.status_code == 200, mem_add.text
            memory_id = mem_add.json()["memory"]["id"]
            sensitive = client.post(
                f"/api/groups/{group_id}/memories",
                json={"content": "رمز عبور من 12345678 است", "category": "note"},
            )
            assert sensitive.status_code == 400
            memories = client.get(f"/api/groups/{group_id}/memories").json()
            assert any(m["id"] == memory_id for m in memories["memories"])
            assert all("12345678" not in m["content"] for m in memories["memories"])
            deleted_mem = client.delete(f"/api/groups/{group_id}/memories/{memory_id}")
            assert deleted_mem.status_code == 200
            cleared = client.delete(f"/api/groups/{group_id}/memories")
            assert cleared.status_code == 200

            # --- G media ---
            media = client.get(f"/api/groups/{group_id}/media")
            assert media.status_code == 200, media.text
            assert "providers" in media.json() and "storage" in media.json()
            assert "unsupported" in media.json()["delivery_note"]
            media_patch = client.patch(
                f"/api/groups/{group_id}/features/media",
                json={"updates": {"daily_image_limit": 5, "tts_enabled": False}},
            )
            assert media_patch.status_code == 200
            assert media_patch.json()["settings"]["daily_image_limit"] == 5

            # --- H/I internet, calendar, translation, economy, content ---
            services = client.get(f"/api/groups/{group_id}/services")
            assert services.status_code == 200, services.text
            svc = services.json()
            assert svc["calendar"]["today"]["jalali"]["text"]
            assert "providers" in svc["translation"]
            assert "providers" in svc["economy"]
            assert "settings" in svc["internet"]["search"]

            for section, updates in (
                ("search", {"enabled": False, "max_results": 4}),
                ("news", {"enabled": False, "max_items": 6}),
                ("weather", {"enabled": False, "default_city": "اصفهان"}),
                ("translation", {"enabled": False, "default_target": "en"}),
                ("economy", {"enabled": False}),
                ("calendar", {"timezone": "Asia/Tehran"}),
                ("analytics", {"timezone": "Asia/Tehran", "default_range": "week"}),
            ):
                patch = client.patch(
                    f"/api/groups/{group_id}/features/{section}",
                    json={"updates": updates},
                )
                assert patch.status_code == 200, (section, patch.text)

            bad_tz = client.patch(
                f"/api/groups/{group_id}/features/calendar",
                json={"updates": {"timezone": "Not/AZone"}},
            )
            assert bad_tz.status_code == 400

            cache_clear = client.post(f"/api/groups/{group_id}/services/cache/clear")
            assert cache_clear.status_code == 200
            seed = client.post(f"/api/groups/{group_id}/content/seed")
            assert seed.status_code == 200, seed.text
            history = client.get(f"/api/groups/{group_id}/content/history")
            assert history.status_code == 200
            assert "history" in history.json()

            # --- J rules editor / preview / no bio / no auto-pin ---
            long_rules = "\n".join(
                f"بند {i}: رعایت احترام و قوانین گروه الزامی است. " * 12
                for i in range(1, 10)
            )
            preview = client.post(
                f"/api/groups/{group_id}/rules/preview", json={"content": long_rules}
            )
            assert preview.status_code == 200, preview.text
            pdata = preview.json()
            assert pdata["part_count"] >= 2
            assert pdata["bio_modified"] is False
            assert pdata["auto_pinned"] is False
            saved_rules = client.put(
                f"/api/groups/{group_id}/rules", json={"content": long_rules}
            )
            assert saved_rules.status_code == 200, saved_rules.text
            assert saved_rules.json()["bio_modified"] is False
            assert saved_rules.json()["auto_pinned"] is False
            rule_history = client.get(f"/api/groups/{group_id}/rules/history")
            assert rule_history.status_code == 200
            assert len(rule_history.json()["history"]) >= 1

            # --- UI page exposes sections A-J and does not request fake actions ---
            page = client.get(f"/dashboard/groups/{group_id}")
            assert page.status_code == 200
            html = page.text
            for marker in (
                "managementCard", "securityCard", "analyticsCard", "aiMemoryCard",
                "mediaCard", "servicesCard", "rulesCanonicalCard",
                "canonicalRulesText", "biography", "بیو",
            ):
                if marker == "biography":
                    continue
                assert marker in html, marker
            assert "edit_about" not in html
        finally:
            client.delete(f"/api/groups/{group_id}")


def test_system_dashboard_renders_status_card():
    with TestClient(app) as client:
        _login(client)
        page = client.get("/dashboard")
        assert page.status_code == 200
        assert "systemStatusCard" in page.text
        assert "loadSystemStatus" in page.text
