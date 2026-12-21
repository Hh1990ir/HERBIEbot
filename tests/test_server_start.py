"""Server, dashboard auth and dashboard API tests.

These tests run against the local SQLite database.  A temporary group is
created and removed again; no message is sent to Eitaa because all send
endpoints are avoided.
"""

import os
import sqlite3
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["STARTUP_BROADCAST_ENABLED"] = "false"
os.environ["SHUTDOWN_BROADCAST_ENABLED"] = "false"
os.environ["OLLAMA_ENABLED"] = "false"
# Keep tests fully offline even when the developer's .env has real cloud keys.
os.environ["NVIDIA_ENABLED"] = "false"
os.environ["OPENCODE_ENABLED"] = "false"
os.environ["OPENAI_API_KEY"] = ""
os.environ["DASHBOARD_SECRET"] = "test-secret"
# Never write test outbox/bridge state into the live data/ and logs/ folders.
_BRIDGE_TEST_DIR = Path(tempfile.mkdtemp(prefix="herby_test_bridge_"))
os.environ["EITAA_BRIDGE_STATE_FILE"] = str(_BRIDGE_TEST_DIR / "state.json")
os.environ["EITAA_BRIDGE_MAP_FILE"] = str(_BRIDGE_TEST_DIR / "map.json")
os.environ["EITAA_BRIDGE_CURSORS_FILE"] = str(_BRIDGE_TEST_DIR / "cursors.json")
os.environ["EITAA_BRIDGE_OUTBOX_DIR"] = str(_BRIDGE_TEST_DIR / "outbox")
os.environ["EITAA_BRIDGE_OUTBOX_RESULTS_DIR"] = str(_BRIDGE_TEST_DIR / "outbox_results")
os.environ["HERBY_SENT_LOG"] = str(_BRIDGE_TEST_DIR / "sent.jsonl")
os.environ["EITAA_BRIDGE_LOG_FILE"] = str(_BRIDGE_TEST_DIR / "bridge.log")

from fastapi.testclient import TestClient  # noqa: E402

from app.bot.services.eitaa_client import EitaaClient  # noqa: E402
from app.bot.services.formatting import strip_markdown, to_eitaa_html  # noqa: E402
from app.bot.services.locks import LOCK_KEYS  # noqa: E402
from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402


def _sqlite_path() -> Path:
    raw = settings.DATABASE_URL.replace("sqlite+aiosqlite:///", "")
    return Path(raw) if os.path.isabs(raw) else Path.cwd() / raw


def test_root():
    with TestClient(app) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        assert resp.json()["platform"] == "eitaa"


def test_health():
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"


def test_docs():
    with TestClient(app) as client:
        resp = client.get("/docs")
        assert resp.status_code == 200


def test_dashboard_requires_login_then_cookie_works():
    with TestClient(app) as client:
        resp = client.get("/dashboard")
        assert resp.status_code == 200
        assert "ورود به داشبورد" in resp.text

        bad = client.post("/dashboard/login", data={"secret": "wrong"})
        assert bad.status_code == 401

        good = client.post(
            "/dashboard/login",
            data={"secret": "test-secret"},
            follow_redirects=False,
        )
        assert good.status_code == 303
        assert good.headers["location"] == "/dashboard"

        page = client.get("/dashboard")
        assert page.status_code == 200
        assert "چت با هربی" in page.text

        status = client.get("/api/ollama/status")
        assert status.status_code == 200
        assert status.json()["enabled"] is False

    # API must reject unauthenticated requests
    with TestClient(app) as anon:
        assert anon.get("/api/ollama/status").status_code == 401
        assert anon.get("/api/groups").status_code == 401


def test_query_secret_login_sets_cookie():
    with TestClient(app) as client:
        resp = client.get(
            "/dashboard?secret=test-secret", follow_redirects=False
        )
        assert resp.status_code == 303
        assert "herby_secret" in resp.cookies


def test_group_command_flow():
    chat_id = f"@herby_test_{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        client.post("/dashboard/login", data={"secret": "test-secret"})
        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه تست هربی", "bot_is_admin": True},
        )
        assert created.status_code == 200, created.text
        group_id = created.json()["id"]

        try:
            # Natural-language command executes locally without calling Ollama
            cmd = client.post(
                "/api/chat",
                json={"message": "لینک‌ها را قفل کن", "group_id": group_id},
            )
            assert cmd.status_code == 200, cmd.text
            body = cmd.json()
            assert body["intent"] == "lock_links"
            assert body["applied"] is True
            assert "قفل" in body["reply"]

            config = client.get(f"/api/groups/{group_id}/config")
            assert config.status_code == 200
            assert config.json()["locks"]["links"] is True

            # Add / list / delete a word filter
            flt = client.post(
                f"/api/groups/{group_id}/filters",
                json={"pattern": "تبلیغات", "pattern_type": "word", "action": "warn"},
            )
            assert flt.status_code == 200, flt.text
            filter_id = flt.json()["id"]

            listed = client.get(f"/api/groups/{group_id}/filters")
            assert listed.status_code == 200
            assert any(f["id"] == filter_id for f in listed.json())

            deleted_flt = client.delete(
                f"/api/groups/{group_id}/filters/{filter_id}"
            )
            assert deleted_flt.status_code == 200

            updated = client.patch(
                f"/api/groups/{group_id}",
                json={"title": "گروه تست ویرایش‌شده", "telegram_id": chat_id + "_new"},
            )
            assert updated.status_code == 200, updated.text
            assert updated.json()["title"] == "گروه تست ویرایش‌شده"
            assert updated.json()["telegram_id"] == chat_id + "_new"

            # Free chat without Ollama returns a friendly configured message
            chat = client.post("/api/chat", json={"message": "سلام"})
            assert chat.status_code == 200
            assert "Ollama" in chat.json()["reply"]
        finally:
            client.delete(f"/api/groups/{group_id}")


def _cleanup_group_rows(group_id: str) -> None:
    path = _sqlite_path()
    if not path.exists():
        return
    # SQLAlchemy's UUID column type stores 32 hex characters (no hyphens) on SQLite.
    ids = {group_id, group_id.replace("-", "")}
    with sqlite3.connect(path) as conn:
        for table in (
            "message_stats",
            "members",
            "bans",
            "restrictions",
            "moderation_logs",
            "word_filters",
            "auto_replies",
            "command_stats",
            "custom_commands",
            "group_configs",
        ):
            try:
                for value in ids:
                    conn.execute(f"DELETE FROM {table} WHERE group_id = ?", (value,))
            except sqlite3.OperationalError:
                pass
        conn.commit()


def _group_member_count(group_id: str) -> int:
    path = _sqlite_path()
    ids = {group_id, group_id.replace("-", "")}
    with sqlite3.connect(path) as conn:
        placeholders = ",".join("?" for _ in ids)
        row = conn.execute(
            f"SELECT COUNT(*) FROM members WHERE group_id IN ({placeholders})",
            tuple(ids),
        ).fetchone()
        return int(row[0] if row else 0)


def test_eitaa_bold_html_formatting():
    assert settings.EITAA_PARSE_MODE.lower() == "html"
    assert settings.EITAA_BOLD is True

    raw = "📊 **آمار**\n\n| شاخص | مقدار |\n| --- | --- |\n| پیام | ۱۲ |\n5 < 6 & سالم"
    stripped = strip_markdown(raw)
    assert "**" not in stripped
    assert "| --- |" not in stripped
    html = to_eitaa_html(raw)
    assert html.startswith("<b>📊 آمار</b>")
    assert "<b>| شاخص | مقدار |</b>" in html
    assert "5 &lt; 6 &amp; سالم" in html
    assert "&lt;b&gt;" not in html  # original text had no literal <b> tag

    outgoing, parse_mode = EitaaClient._prepare_text("سلام **هربی**")
    assert parse_mode == "html"
    assert outgoing == "<b>سلام هربی</b>"
    plain, _ = EitaaClient._prepare_text("سلام", bold=False)
    assert plain == "سلام"

    code_md = "مثال:\n```python\nprint('سلام')\n```\nو `x = 1`"
    cleaned = strip_markdown(code_md)
    assert "```" not in cleaned
    assert "print('سلام')" in cleaned
    assert "`" not in cleaned and "x = 1" in cleaned

    long_text = "\n".join(f"خط شماره {i} — محتوای تست طولانی برای بررسی محدودیت ایتا" for i in range(200))
    limited = to_eitaa_html(long_text)
    assert len(limited) <= 4000
    assert limited.startswith("<b>خط شماره 0")
    assert limited.rstrip().endswith("</b>")


def test_ai_reply_uses_reply_to_as_assistant_turn():
    import asyncio

    from app.bot.services.herby_commands import _ai_reply

    class FakeOllama:
        def __init__(self):
            self.messages = None

        async def chat(self, messages, **kwargs):
            self.messages = messages
            return "پاسخ آزمایشی"

    fake = FakeOllama()
    out = asyncio.run(
        _ai_reply(
            fake,
            None,
            "یعنی چی؟",
            history=[{"role": "user", "content": "سلام"}],
            reply_to="قفل لینک یعنی اعضا نمی‌توانند لینک بفرستند.",
        )
    )
    assert out == "پاسخ آزمایشی"
    assert [m["role"] for m in fake.messages] == ["system", "user", "assistant", "user"]
    assert fake.messages[-2]["content"].startswith("قفل لینک")
    assert fake.messages[-1]["content"] == "یعنی چی؟"
    assert "ریپلای" in fake.messages[0]["content"]


def test_short_commands_and_lock_api():
    chat_id = f"@herby_lock_{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        client.post("/dashboard/login", data={"secret": "test-secret"})
        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه قفل", "bot_is_admin": True},
        )
        assert created.status_code == 200, created.text
        group_id = created.json()["id"]
        try:
            cfg = client.get(f"/api/groups/{group_id}/config").json()
            assert len(LOCK_KEYS) == 36
            assert set(cfg["locks"].keys()) == set(LOCK_KEYS)
            assert not any(cfg["locks"].values())

            locked = client.post(
                "/api/chat", json={"message": "قفل گروه", "group_id": group_id}
            ).json()
            assert locked["intent"] == "lock_all"
            assert locked["applied"] is True
            assert "🔐" in locked["reply"]
            cfg = client.get(f"/api/groups/{group_id}/config").json()
            assert all(cfg["locks"].get(key) for key in LOCK_KEYS)

            mention = client.post(
                "/api/chat", json={"message": "قفل همگانی", "group_id": group_id}
            ).json()
            assert mention["intent"] == "lock_mention"

            opened = client.post(
                "/api/chat", json={"message": "باز", "group_id": group_id}
            ).json()
            assert opened["intent"] == "unlock_all"
            assert opened["applied"] is True
            cfg = client.get(f"/api/groups/{group_id}/config").json()
            assert not any(cfg["locks"].get(key) for key in LOCK_KEYS)

            resp = client.post(
                f"/api/groups/{group_id}/lock",
                json={"lock": "mention", "enabled": True},
            )
            assert resp.status_code == 200
            assert "قفل" in resp.json()["message"]
            assert client.get(f"/api/groups/{group_id}/config").json()["locks"]["mention"] is True

            resp = client.post(
                f"/api/groups/{group_id}/lock",
                json={"lock": "all", "enabled": True},
            )
            assert resp.status_code == 200
            assert all(
                client.get(f"/api/groups/{group_id}/config").json()["locks"].get(key)
                for key in LOCK_KEYS
            )

            bad = client.post(
                f"/api/groups/{group_id}/lock",
                json={"lock": "does_not_exist", "enabled": True},
            )
            assert bad.status_code == 400
        finally:
            client.delete(f"/api/groups/{group_id}")
            _cleanup_group_rows(group_id)


def test_stats_last_24h_table_and_leaderboard():
    chat_id = f"@herby_stats_{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        client.post("/dashboard/login", data={"secret": "test-secret"})
        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه آمار", "bot_is_admin": True},
        )
        group_id = created.json()["id"]
        db_group_id = group_id.replace("-", "")
        now = datetime.now(timezone.utc)
        path = _sqlite_path()
        rows = [
            (str(uuid.uuid4()), db_group_id, "1001", 1, now - timedelta(hours=1), "text", 0, 0, 0),
            (str(uuid.uuid4()), db_group_id, "1001", 2, now - timedelta(hours=2), "text", 0, 0, 0),
            (str(uuid.uuid4()), db_group_id, "2002", 3, now - timedelta(minutes=30), "photo", 0, 0, 0),
            (str(uuid.uuid4()), db_group_id, "3003", 4, now - timedelta(hours=48), "text", 0, 0, 0),
        ]
        try:
            with sqlite3.connect(path) as conn:
                for row in rows:
                    stamp = row[4].strftime("%Y-%m-%d %H:%M:%S.%f")
                    conn.execute(
                        "INSERT INTO message_stats (id, group_id, user_id, message_id, date, "
                        "message_type, is_spam, is_deleted, is_ai_response, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (*row, stamp, stamp),
                    )
                conn.commit()

            resp = client.post(
                "/api/chat", json={"message": "آمار", "group_id": group_id}
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["intent"] == "group_stats"
            reply = body["reply"]
            assert "۲۴ ساعت اخیر" in reply
            assert "لیدربورد" in reply
            assert "| --- |" in reply
            assert "| 💬 پیام‌ها | ۳ |" in reply
            assert "| 👥 کاربران فعال | ۲ |" in reply
            assert "1001" in reply and "3003" not in reply
            detail = body["detail"]
            assert detail["window_hours"] == 24
            assert detail["messages_24h"] == 3
            assert detail["active_users"] == 2
            assert detail["leaderboard"][0]["user_id"] == "1001"
            assert detail["leaderboard"][0]["messages"] == 2
            assert detail["leaderboard"][1]["user_id"] == "2002"
            assert detail["leaderboard"][1]["messages"] == 1
        finally:
            _cleanup_group_rows(group_id)
            client.delete(f"/api/groups/{group_id}")
            _cleanup_group_rows(group_id)


def test_digi_anti_commands_flow():
    chat_id = f"@herby_digi_{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        client.post("/dashboard/login", data={"secret": "test-secret"})
        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه دیجی", "bot_is_admin": True},
        )
        group_id = created.json()["id"]

        def send(message: str) -> dict:
            resp = client.post(
                "/api/chat", json={"message": message, "group_id": group_id}
            )
            assert resp.status_code == 200, (message, resp.text)
            return resp.json()

        try:
            # --- welcome ---
            assert send("خوشامد روشن")["applied"] is True
            assert send("خوشامد خاموش")["applied"] is True
            assert client.get(f"/api/groups/{group_id}/config").json()["welcome"]["enabled"] is False

            saved = send("متن خوشامد : سلام {FIRST_NAME} عزیز، به {GROUP_NAME} خوش آمدی! 🌿")
            assert saved["intent"] == "set_welcome"
            assert saved["applied"] is True
            assert "علی" in saved["detail"]["rendered"]
            cfg = client.get(f"/api/groups/{group_id}/config").json()
            assert cfg["welcome"]["enabled"] is True
            assert "{FIRST_NAME}" in cfg["welcome"]["text"]

            preview = send("خوشامد سارا")
            assert preview["intent"] == "welcome_test"
            assert "سارا" in preview["detail"]["rendered"]
            assert "{FIRST_NAME}" not in preview["detail"]["rendered"]

            api_preview = client.post(
                f"/api/groups/{group_id}/welcome/preview",
                json={
                    "template": "{PERSON} | {USERID} | {GROUP_NAME} | {CHATID} | {TIME} | {DATE}",
                    "name": "سارا محمدی",
                    "user_id": "98765",
                },
            )
            assert api_preview.status_code == 200, api_preview.text
            pdata = api_preview.json()
            text = pdata["text"]
            assert "سارا محمدی" in text and "98765" in text and "گروه دیجی" in text
            assert chat_id in text
            assert "{" not in text
            assert pdata["context"]["FIRST_NAME"] == "سارا"
            assert pdata["context"]["LAST_NAME"] == "محمدی"
            assert pdata["context"]["YEAR"]

            # --- rules ---
            assert send("تنظیم قوانین : ۱. احترام ۲. بدون تبلیغ")["applied"] is True
            assert "احترام" in send("قوانین")["reply"]

            # --- filters ---
            added = send("فیلتر کردن تبلیغات")
            assert added["intent"] == "add_filter" and added["applied"] is True
            listed = send("لیست فیلتر")
            assert "تبلیغات" in listed["reply"]
            removed = send("حذف فیلتر تبلیغات")
            assert removed["applied"] is True
            assert send("پاکسازی فیلترها")["detail"]["removed"] == 0

            # --- auto replies ---
            reply_added = send("پاسخ سلام = علیکم و رحمت الله")
            assert reply_added["applied"] is True
            assert "سلام" in send("لیست پاسخ‌ها")["reply"]
            assert send("حذف پاسخ سلام")["applied"] is True

            # --- admins / special users ---
            assert send("افزودن مدیر @ali")["applied"] is True
            assert "@ali" in send("لیست مدیران")["reply"]
            assert send("عزل مدیر @ali")["applied"] is True
            assert send("افزودن ویژه @sara")["applied"] is True
            assert "@sara" in send("لیست ویژه")["reply"]
            assert send("عزل ویژه @sara")["applied"] is True

            # --- bans ---
            banned = send("بن @baduser")
            assert banned["applied"] is True
            assert banned["detail"].get("queued") is True
            assert banned["detail"].get("action") == "ban_user"
            assert banned["actions"] == [{"action": "ban_user", "user_id": "@baduser"}]
            assert "@baduser" in send("لیست بن‌ها")["reply"]
            assert send("رفع بن @baduser")["applied"] is True
            send("بن @other")
            cleared = send("پاکسازی بن‌ها")
            assert cleared["applied"] is True and cleared["detail"]["removed"] == 1

            # --- mutes ---
            muted = send("سکوت @ali 26")
            assert muted["applied"] is True
            assert muted["detail"]["duration_minutes"] == 26
            assert "@ali" in send("لیست سکوت")["reply"]
            assert send("لغو سکوت @ali")["applied"] is True
            send("سکوت @ali 10")
            assert send("پاکسازی سکوت‌ها")["detail"]["removed"] == 1

            # --- warnings ---
            assert send("تعداد اخطار 4")["detail"]["warn_limit"] == 4
            warned = send("اخطار @ali")
            assert warned["detail"]["warning_count"] == 1
            unwarned = send("کسر اخطار @ali")
            assert unwarned["detail"]["warning_count"] == 0

            # --- moderation actions queued for the bridge/account ---
            kicked = send("اخراج @ali")
            assert kicked["detail"].get("queued") is True
            assert kicked["detail"].get("action") == "kick_user"
            delete_many = send("حذف 100")
            assert delete_many["detail"]["amount"] == 100
            assert delete_many["actions"] == [{"action": "purge_messages", "amount": 100}]
            spam = send("پاکسازی اسپم")
            assert spam["detail"].get("queued") is True
            assert spam["detail"].get("action") == "purge_spam"

            # --- reputation ---
            assert send("+ @ali")["detail"]["score"] == 1
            assert send("+ @ali")["detail"]["score"] == 2
            assert send("- @ali")["detail"]["score"] == 1
            assert "@ali" in send("لیست امتیاز")["reply"]

            # --- fun (local, no network) & status ---
            assert "جوک" in send("جوک")["reply"]
            assert "فال حافظ" in send("فال حافظ")["reply"]
            assert "هربی" in send("لود")["reply"]

            # --- clear all lists ---
            cleared = send("پاکسازی لیست‌ها")
            assert cleared["applied"] is True
        finally:
            client.delete(f"/api/groups/{group_id}")
            _cleanup_group_rows(group_id)


def test_reply_to_ai_context_and_help():
    with TestClient(app) as client:
        client.post("/dashboard/login", data={"secret": "test-secret"})
        resp = client.post(
            "/api/chat",
            json={
                "message": "بیشتر توضیح بده",
                "reply_to": "پیام قبلی هربی درباره قفل لینک",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["intent"] == "chat"
        assert data["detail"]["reply_to_used"] is True
        assert "Ollama" in data["reply"]

        help_resp = client.post("/api/chat", json={"message": "راهنما"})
        assert help_resp.status_code == 200
        hdata = help_resp.json()
        assert hdata["intent"] == "help"
        assert "قفل گروه" in hdata["reply"]
        assert "آمار" in hdata["reply"]
        assert "DIGI ANTI" in hdata["reply"]

        sections = client.get("/api/help").json()["sections"]
        assert len(sections) >= 8


def test_dashboard_pages_show_new_ui():
    chat_id = f"@herby_ui_{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        client.post("/dashboard/login", data={"secret": "test-secret"})
        home = client.get("/dashboard")
        assert home.status_code == 200
        assert "renderRich" in home.text
        assert "replyBar" in home.text
        assert "قفل گروه" in home.text
        assert "DIGI ANTI" in home.text

        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه رابط", "bot_is_admin": True},
        )
        group_id = created.json()["id"]
        try:
            page = client.get(f"/dashboard/groups/{group_id}")
            assert page.status_code == 200
            html = page.text
            assert html.count('id="lock_') == 36
            assert "lock_mention" in html
            assert "previewWelcome" in html
            assert "sendWelcomeTest" in html
            assert "replyBar" in html
            assert "renderRich" in html
            assert "DEFAULT_WELCOME" in html
            assert "خوش آمدی" in html
            assert "chatbotCard" in html
            assert "runChatbotSim" in html
            assert "chatbotWebhookUrl" in html
            assert "chatbot_curl_example" not in html
            assert "curl -X POST" in html
            assert "چت‌بات داخل گروه" in html
            # Real Eitaa Web bridge card + goodbye template UI
            assert "bridgeCard" in html
            assert "startBridge" in html
            assert "bindBridge" in html
            assert "پل دریافت واقعی از ایتا وب" in html
            assert "goodbyeText" in html
            assert "goodbyeEnabled" in html
            assert "DEFAULT_GOODBYE" in html
            assert "خداحافظی" in html
        finally:
            client.delete(f"/api/groups/{group_id}")
            _cleanup_group_rows(group_id)


def test_ollama_payload_thinking_flag():
    from app.bot.services.ollama_service import OllamaService, model_supports_thinking

    assert model_supports_thinking("qwen3:4b") is True
    assert model_supports_thinking("qwen2.5:3b") is False

    svc = OllamaService()
    svc.model = "qwen3:4b"
    payload = svc.build_chat_payload([{"role": "user", "content": "سلام"}])
    assert payload["think"] is False
    assert payload["stream"] is False
    assert payload["options"]["num_ctx"] == settings.OLLAMA_NUM_CTX

    svc.model = "qwen2.5:3b"
    payload = svc.build_chat_payload([{"role": "user", "content": "سلام"}])
    assert "think" not in payload


def test_group_chatbot_simulator_triggers_and_permissions():
    chat_id = f"@herby_chatbot_{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        client.post("/dashboard/login", data={"secret": "test-secret"})
        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه چت‌بات", "bot_is_admin": True},
        )
        assert created.status_code == 200, created.text
        group_id = created.json()["id"]

        def sim(**body):
            resp = client.post(
                f"/api/groups/{group_id}/chatbot/simulate", json=body
            )
            assert resp.status_code == 200, (body, resp.text)
            return resp.json()

        def patch_cfg(**body):
            resp = client.patch(
                f"/api/groups/{group_id}/chatbot/config", json=body
            )
            assert resp.status_code == 200, resp.text
            return resp.json()["chatbot"]

        try:
            cfg = patch_cfg(
                enabled=True,
                commands_enabled=True,
                ai_enabled=True,
                trigger="addressed",
                prefix="هربی",
                admin_only_commands=True,
            )
            assert cfg["trigger"] == "addressed"
            assert cfg["enabled"] is True

            # A dry-run simulation (save_stats=False) does not create member
            # rows or stats for the fake sender.
            dry = sim(
                text="آمار",
                name="کاربر خشک",
                user_id="2099",
                is_admin=False,
                save_stats=False,
            )
            assert dry["intent"] == "group_stats"
            assert dry["detail"]["total_members"] == 0
            assert _group_member_count(group_id) == 0

            # A message that is not addressed to the bot is ignored.
            ignored = sim(
                text="سلام بچه‌ها",
                name="عضو عادی",
                user_id="2001",
                is_admin=False,
            )
            assert ignored["handled"] is False
            assert ignored["intent"] == "ignored"
            assert ignored["reply"] is None

            # A management command from an admin executes and persists.
            locked = sim(
                text="قفل لینک",
                name="مدیر گروه",
                user_id="2002",
                is_admin=True,
            )
            assert locked["handled"] is True
            assert locked["intent"] == "lock_links"
            assert locked["sent_to_group"] is False
            config = client.get(f"/api/groups/{group_id}/config").json()
            assert config["locks"]["links"] is True

            # The same command from a regular member is denied, even when the
            # simulator reuses the same user id and switches the role.
            denied = sim(
                text="باز کردن لینک",
                name="عضو عادی",
                user_id="2002",
                is_admin=False,
            )
            assert denied["intent"] == "permission_denied"
            assert denied["handled"] is True
            assert "مدیران" in denied["reply"]
            config = client.get(f"/api/groups/{group_id}/config").json()
            assert config["locks"]["links"] is True

            # Addressing the bot by name routes to Ollama (disabled in tests,
            # so the friendly configured message mentions Ollama).
            ai = sim(
                text="هربی سلام، خودت را معرفی کن",
                name="عضو کنجکاو",
                user_id="2004",
                is_admin=False,
            )
            assert ai["handled"] is True
            assert ai["intent"] == "chat"
            assert "Ollama" in ai["reply"]
            assert ai["detail"]["addressed"] is True

            # Reply-to-bot triggers AI even without the bot name and passes
            # the quoted bot message as context.
            reply_ai = sim(
                text="بیشتر توضیح بده",
                name="عضو کنجکاو",
                user_id="2004",
                is_admin=False,
                reply_to_bot=True,
                reply_to_text="من هربی هستم؛ دستیار هوش مصنوعی و مدیر گروه.",
            )
            assert reply_ai["intent"] == "chat"
            assert reply_ai["detail"]["reply_to_bot"] is True
            assert reply_ai["detail"]["reply_to_used"] is True

            # Prefix mode only answers messages starting with the prefix.
            patch_cfg(trigger="prefix", prefix="ربات")
            not_prefixed = sim(
                text="هربی سلام",
                user_id="2005",
                name="عضو",
                is_admin=False,
            )
            assert not_prefixed["handled"] is False
            prefixed = sim(
                text="ربات سلام",
                user_id="2005",
                name="عضو",
                is_admin=False,
            )
            assert prefixed["intent"] == "chat"
            assert prefixed["handled"] is True

            # Command-only mode ignores free chat but still runs commands.
            patch_cfg(trigger="commands_only")
            chat_off = sim(
                text="هربی سلام",
                user_id="2006",
                name="عضو",
                is_admin=False,
            )
            assert chat_off["handled"] is False
            reply_off = sim(
                text="بیشتر توضیح بده",
                user_id="2006",
                name="عضو",
                is_admin=False,
                reply_to_bot=True,
                reply_to_text="من هربی هستم.",
            )
            assert reply_off["handled"] is False
            assert reply_off["intent"] == "ignored"
            stats_cmd = sim(
                text="آمار",
                user_id="2007",
                name="عضو",
                is_admin=False,
            )
            assert stats_cmd["intent"] == "group_stats"
            assert stats_cmd["detail"]["messages_24h"] >= 4
            assert all(
                row["user_id"] != "herby"
                for row in stats_cmd["detail"]["leaderboard"]
            )

            # Master switch off ignores even commands.
            patch_cfg(enabled=False, trigger="addressed", prefix="هربی")
            off = sim(
                text="قفل گروه",
                user_id="2002",
                name="مدیر گروه",
                is_admin=True,
            )
            assert off["handled"] is False
            assert off["intent"] == "chatbot_disabled"
        finally:
            client.delete(f"/api/groups/{group_id}")
            _cleanup_group_rows(group_id)


def test_inbound_eitaa_webhook_and_member_join_welcome():
    chat_id = f"@herby_hook_{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        client.post("/dashboard/login", data={"secret": "test-secret"})
        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه وب‌هوک", "bot_is_admin": True},
        )
        assert created.status_code == 200, created.text
        group_id = created.json()["id"]

        try:
            url = f"/api/v1/webhook/eitaa/{group_id}"
            headers = {"X-Herby-Secret": "test-secret"}

            payload = {
                "event": "message",
                "text": "آمار",
                "user_id": "3001",
                "first_name": "عضو",
                "is_admin": False,
                "send_to_group": False,
                "save_stats": True,
            }
            # No secret -> 401
            assert client.post(url, json=payload).status_code == 401
            # Wrong secret -> 401
            assert (
                client.post(
                    url, json=payload, headers={"X-Herby-Secret": "wrong"}
                ).status_code
                == 401
            )

            ok = client.post(url, json=payload, headers=headers)
            assert ok.status_code == 200, ok.text
            data = ok.json()
            assert data["ok"] is True
            assert data["intent"] == "group_stats"
            assert data["handled"] is True
            assert data["sent_to_group"] is False

            # Resolve the group by its Eitaa chat_id in the URL.
            by_chat = client.post(
                f"/api/v1/webhook/eitaa/{chat_id}",
                json={
                    "text": "راهنما",
                    "user_id": "3001",
                    "first_name": "عضو",
                    "send_to_group": False,
                },
                headers=headers,
            )
            assert by_chat.status_code == 200, by_chat.text
            assert by_chat.json()["intent"] == "help"

            # Pathless endpoint reads chat_id from the payload.
            pathless = client.post(
                "/api/v1/webhook/eitaa",
                json={
                    "chat_id": chat_id,
                    "text": "جوک",
                    "user_id": "3001",
                    "first_name": "عضو",
                    "send_to_group": False,
                },
                headers=headers,
            )
            assert pathless.status_code == 200, pathless.text
            assert pathless.json()["intent"] == "fun_joke"

            # Missing user -> 400
            missing_user = client.post(
                url,
                json={"text": "سلام", "send_to_group": False},
                headers=headers,
            )
            assert missing_user.status_code == 400

            # Member join produces the beautiful welcome (dry-run).
            joined = client.post(
                url,
                json={
                    "event": "member_join",
                    "user_id": "3002",
                    "first_name": "سارا",
                    "send_to_group": False,
                },
                headers=headers,
            )
            assert joined.status_code == 200, joined.text
            jdata = joined.json()
            assert jdata["handled"] is True
            assert jdata["intent"] == "member_join"
            assert "سارا" in jdata["reply"]
            assert "{FIRST_NAME}" not in jdata["reply"]

            # All three messages were recorded for the 24h stats.
            stats = client.post(
                "/api/chat", json={"message": "آمار", "group_id": group_id}
            ).json()
            assert stats["detail"]["messages_24h"] >= 3

            # Bot echoes can be flagged and are ignored (no reply loop).  They
            # do not need a user_id (the engine drops them before processing).
            echo = client.post(
                url,
                json={
                    "text": "قفل گروه",
                    "is_bot": True,
                    "send_to_group": False,
                },
                headers=headers,
            )
            assert echo.status_code == 200
            assert echo.json()["intent"] == "ignored_bot"
            assert echo.json()["handled"] is False

            # Recent events are available to the dashboard.
            events = client.get(f"/api/groups/{group_id}/chatbot/events")
            assert events.status_code == 200
            assert len(events.json()["events"]) >= 4
        finally:
            client.delete(f"/api/groups/{group_id}")
            _cleanup_group_rows(group_id)


def test_member_leave_goodbye_and_bridge_dashboard_api(tmp_path, monkeypatch):
    import json

    from app.bot.services import eitaa_bridge as bridge_service

    state_file = tmp_path / "bridge_state.json"
    map_file = tmp_path / "bridge_map.json"
    cursors_file = tmp_path / "bridge_cursors.json"
    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(state_file))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(map_file))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(cursors_file))

    chat_id = f"@herby_leave_{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        client.post("/dashboard/login", data={"secret": "test-secret"})
        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه خداحافظی", "bot_is_admin": True},
        )
        assert created.status_code == 200, created.text
        group_id = created.json()["id"]
        url = f"/api/v1/webhook/eitaa/{group_id}"
        headers = {"X-Herby-Secret": "test-secret"}

        try:
            # Custom goodbye template is saved through the config PATCH endpoint.
            patched = client.patch(
                f"/api/groups/{group_id}/config",
                json={
                    "goodbye": {
                        "enabled": True,
                        "text": "🚪 {PERSON} عزیز از «{GROUP_NAME}» رفت؛ موفق باشی! ({MEMBER_COUNT})",
                    }
                },
            )
            assert patched.status_code == 200, patched.text
            assert patched.json()["goodbye"]["enabled"] is True

            # Member join creates the member row and renders the welcome.
            joined = client.post(
                url,
                json={
                    "event": "member_join",
                    "user_id": "4001",
                    "first_name": "مینا",
                    "last_name": "کریمی",
                    "username": "mina",
                    "send_to_group": False,
                },
                headers=headers,
            )
            assert joined.status_code == 200, joined.text
            assert joined.json()["intent"] == "member_join"
            assert "مینا" in joined.json()["reply"]

            # Member leave renders the custom goodbye and marks the member left.
            left = client.post(
                url,
                json={
                    "event": "member_leave",
                    "user_id": "4001",
                    "first_name": "مینا",
                    "last_name": "کریمی",
                    "username": "mina",
                    "send_to_group": False,
                },
                headers=headers,
            )
            assert left.status_code == 200, left.text
            ldata = left.json()
            assert ldata["handled"] is True
            assert ldata["intent"] == "member_leave"
            assert "مینا کریمی" in ldata["reply"]
            assert "گروه خداحافظی" in ldata["reply"]
            assert "{PERSON}" not in ldata["reply"]
            assert ldata["detail"]["goodbye"] is True

            path = _sqlite_path()
            with sqlite3.connect(path) as conn:
                row = conn.execute(
                    "SELECT status FROM members WHERE group_id IN (?, ?) AND user_id = ?",
                    (group_id, group_id.replace("-", ""), "4001"),
                ).fetchone()
            assert row is not None and row[0] == "left"

            # A leave event without a user is rejected like any other event.
            no_user = client.post(
                url,
                json={"event": "member_leave", "send_to_group": False},
                headers=headers,
            )
            assert no_user.status_code == 400

            # Disabling goodbye suppresses the message.
            patched_off = client.patch(
                f"/api/groups/{group_id}/config",
                json={"goodbye": {"enabled": False}},
            )
            assert patched_off.status_code == 200
            disabled = client.post(
                url,
                json={
                    "event": "member_leave",
                    "user_id": "4002",
                    "first_name": "رضا",
                    "send_to_group": False,
                },
                headers=headers,
            )
            assert disabled.status_code == 200
            assert disabled.json()["intent"] == "goodbye_disabled"
            assert disabled.json()["handled"] is False

            # ---- bridge dashboard API (no real browser is started) ----
            status = client.get(f"/api/groups/{group_id}/bridge/status")
            assert status.status_code == 200, status.text
            sdata = status.json()
            assert sdata["running"] is False
            assert sdata["status"] == "stopped"
            assert sdata["binding"] is None
            assert sdata["dialogs"] == []

            # Unknown dialog cannot be bound.
            bad_bind = client.post(
                f"/api/groups/{group_id}/bridge/bind",
                json={"peer_id": "-100999"},
            )
            assert bad_bind.status_code == 400
            assert map_file.exists() is False or "groups" not in map_file.read_text(encoding="utf-8")

            # The bridge process wrote its dialog list into the state file.
            dialogs = [
                {"peer_id": "-100123", "title": "گروه آزمایشی ایتا", "type": "group", "username": None, "member_count": 12},
                {"peer_id": "-100456", "title": "کانال آزمایشی", "type": "channel", "username": "testch", "member_count": 3},
            ]
            state_file.write_text(
                json.dumps(
                    {
                        "pid": 999999,
                        "status": "running",
                        "message": "stale",
                        "self": {"id": "229009", "name": "حسین", "username": "hh_admin"},
                        "dialogs": dialogs,
                        "recent": [],
                        "errors": [],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            stale = client.get(f"/api/groups/{group_id}/bridge/status").json()
            # A stale pid (process not alive) is reported as stopped.
            assert stale["running"] is False
            assert stale["status"] == "stopped"
            assert stale["self"]["id"] == "229009"
            assert [d["peer_id"] for d in stale["dialogs"]] == ["-100123", "-100456"]

            # Bind the group to the first dialog.
            bound = client.post(
                f"/api/groups/{group_id}/bridge/bind",
                json={"peer_id": "-100123"},
            )
            assert bound.status_code == 200, bound.text
            bdata = bound.json()
            assert bdata["binding"]["peer_id"] == "-100123"
            assert bdata["binding"]["title"] == "گروه آزمایشی ایتا"
            assert bdata["bound_dialog"]["peer_id"] == "-100123"
            saved_map = json.loads(map_file.read_text(encoding="utf-8"))
            assert saved_map["groups"][group_id]["peer_id"] == "-100123"

            # Cursors survive a re-bind to the same dialog and reset on change.
            cursors_file.write_text(
                json.dumps({"cursors": {f"{group_id}:-100123": "50", "other:-1": "9"}}),
                encoding="utf-8",
            )
            client.post(f"/api/groups/{group_id}/bridge/bind", json={"peer_id": "-100123"})
            cur = json.loads(cursors_file.read_text(encoding="utf-8"))["cursors"]
            assert cur[f"{group_id}:-100123"] == "50"
            client.post(f"/api/groups/{group_id}/bridge/bind", json={"peer_id": "-100456"})
            cur = json.loads(cursors_file.read_text(encoding="utf-8"))["cursors"]
            assert f"{group_id}:-100123" not in cur
            assert cur["other:-1"] == "9"

            # Starting uses the spawn helper; mock it so no browser opens.
            spawn_calls = []

            def fake_spawn(*, login=False, headed=False):
                spawn_calls.append({"login": login, "headed": headed})
                return {"started": True, "already_running": False, "pid": 4242}

            monkeypatch.setattr(bridge_service, "spawn_bridge", fake_spawn)
            started = client.post(
                f"/api/groups/{group_id}/bridge/start",
                json={"login": True},
            )
            assert started.status_code == 200, started.text
            assert started.json()["start"]["started"] is True
            assert spawn_calls == [{"login": True, "headed": False}]

            bg = client.post(f"/api/groups/{group_id}/bridge/start", json={})
            assert bg.status_code == 200
            assert spawn_calls[-1] == {"login": False, "headed": False}

            # Unbind removes the mapping and cursors.
            unbind = client.post(f"/api/groups/{group_id}/bridge/unbind")
            assert unbind.status_code == 200
            assert unbind.json()["unbound"] is True
            assert unbind.json()["binding"] is None
            saved_map = json.loads(map_file.read_text(encoding="utf-8"))
            assert group_id not in saved_map["groups"]
            cur = json.loads(cursors_file.read_text(encoding="utf-8"))["cursors"]
            assert cur == {"other:-1": "9"}
        finally:
            client.delete(f"/api/groups/{group_id}")
            _cleanup_group_rows(group_id)


def test_bridge_conversion_sent_tracker_and_bind_files(tmp_path, monkeypatch):
    import json
    import time

    from app.bot.services import eitaa_bridge as bridge
    from app.bot.services.sent_log import normalize_text, record_sent

    # ---- text normalisation -------------------------------------------
    assert normalize_text("<b>سلام هربی!</b>") == normalize_text("سلام   هربی")
    assert normalize_text("كتاب") == normalize_text("کتاب")
    assert normalize_text("  ") == ""

    # ---- sent log + SentTracker (echo / reply-to-bot detection) --------
    sent_file = tmp_path / "sent.jsonl"
    monkeypatch.setenv("HERBY_SENT_LOG", str(sent_file))
    record_sent(
        "11335704",
        "<b>پاسخ آزمایشی هربی به شما</b>",
        {"ok": True, "result": {"message_id": 777}},
    )
    assert sent_file.exists()
    tracker = bridge.SentTracker(path=sent_file)
    tracker.refresh()
    assert tracker.is_tracked(mid="555", server_id="777", text="متن دیگر") is not None
    assert tracker.is_tracked(mid="555", server_id="888", text="پاسخ آزمایشی هربی به شما") is not None
    assert tracker.is_tracked(mid="555", server_id="888", text="سلام معمولی") is None
    # Expired entries are ignored.
    assert (
        tracker.is_tracked(
            mid="555", server_id="777", text="", now=time.time() + 5000
        )
        is None
    )

    users = {
        "501": {"first_name": "سارا", "last_name": "احمدی", "username": "sara"},
        "502": {"first_name": "رضا", "is_bot": False},
        "600": {"first_name": "ربات ایتا", "is_bot": True},
    }
    admins = ["502"]

    def convert(raw, tracker_obj=tracker):
        return bridge.convert_web_message(
            raw,
            self_id="229009",
            users=users,
            admin_ids=admins,
            tracker=tracker_obj,
        )

    # Echo of a message Herby sent is dropped (no reply loop).
    echo = convert(
        {
            "mid": "900",
            "id": 901,
            "date": 1700000000,
            "from_id": "229009",
            "outgoing": True,
            "text": "پاسخ آزمایشی هربی به شما",
            "media": None,
            "reply_to_msg_id": None,
            "action": None,
        }
    )
    assert echo.kind == "bot_echo"
    assert echo.payloads == []

    # Normal message replying to a tracked bot message.
    reply = convert(
        {
            "mid": "902",
            "id": 902,
            "date": 1700000100,
            "from_id": "501",
            "outgoing": False,
            "text": "هربی بیشتر توضیح بده",
            "media": None,
            "reply_to_msg_id": 900,
            "reply": {
                "mid": "900",
                "id": 901,
                "from_id": "229009",
                "outgoing": True,
                "text": "پاسخ آزمایشی هربی به شما",
                "date": 1700000000,
            },
            "action": None,
        }
    )
    assert reply.kind == "message"
    payload = reply.payloads[0]
    assert payload["event"] == "message"
    assert payload["text"] == "هربی بیشتر توضیح بده"
    assert payload["message_id"] == 902
    assert payload["user_id"] == "501"
    assert payload["first_name"] == "سارا"
    assert payload["username"] == "sara"
    assert payload["is_admin"] is False
    assert payload["is_bot"] is False
    # Bridge-mode events: the bridge sends the reply itself as a real reply
    # to the asker's message and executes the returned actions.
    assert payload["send_to_group"] is False
    assert payload["bridge"] is True
    assert payload["reply_to"]["from_bot"] is True
    assert payload["reply_to"]["is_bot"] is True
    assert payload["reply_to"]["text"] == "پاسخ آزمایشی هربی به شما"
    assert payload["reply_to"]["message_id"] == 900
    assert payload["date"].startswith("2023-11-14")

    # Reply to another member (not the bot) and admin flag from admin list.
    reply_user = convert(
        {
            "mid": "903",
            "id": 903,
            "date": 1700000200,
            "from_id": "502",
            "outgoing": False,
            "text": "قفل گروه",
            "media": None,
            "reply_to_msg_id": 902,
            "reply": {
                "mid": "902",
                "id": 902,
                "from_id": "501",
                "outgoing": False,
                "text": "هربی بیشتر توضیح بده",
                "date": 1700000100,
            },
            "action": None,
        }
    )
    p2 = reply_user.payloads[0]
    assert p2["is_admin"] is True
    assert p2["reply_to"]["from_bot"] is False
    assert p2["reply_to"]["is_bot"] is False
    assert p2["reply_to"]["message_id"] == 902

    # Reply header without quoted details is still passed along.
    bare_reply = convert(
        {
            "mid": "904",
            "id": 904,
            "date": 1700000300,
            "from_id": "501",
            "outgoing": False,
            "text": "ادامه بده",
            "media": None,
            "reply_to_msg_id": 900,
            "reply": None,
            "action": None,
        }
    )
    assert bare_reply.payloads[0]["reply_to"]["from_bot"] is False
    assert bare_reply.payloads[0]["reply_to"]["message_id"] == 900

    # Mention / command texts are passed through untouched.
    mention = convert(
        {
            "mid": "905",
            "id": 905,
            "date": 1700000400,
            "from_id": "501",
            "outgoing": False,
            "text": "@hh_admin آمار",
            "media": None,
            "reply_to_msg_id": None,
            "reply": None,
            "action": None,
        }
    )
    assert mention.payloads[0]["text"] == "@hh_admin آمار"

    # Outgoing messages are echoes of the bridge account itself, even when
    # from_id is missing: they must never trigger another reply.
    outgoing = convert(
        {
            "mid": "906",
            "id": 906,
            "date": 1700000500,
            "from_id": None,
            "outgoing": True,
            "text": "سلام از خودم",
            "media": None,
            "reply_to_msg_id": None,
            "reply": None,
            "action": None,
        }
    )
    assert outgoing.kind == "bot_echo"
    assert outgoing.payloads == []

    # Bot-account messages are flagged with is_bot for the engine.
    bot_user = convert(
        {
            "mid": "907",
            "id": 907,
            "date": 1700000600,
            "from_id": "600",
            "outgoing": False,
            "text": "پیام ربات دیگر",
            "media": None,
            "reply_to_msg_id": None,
            "reply": None,
            "action": None,
        }
    )
    assert bot_user.payloads[0]["is_bot"] is True

    # Empty text (media without caption) is skipped.
    media_only = convert(
        {
            "mid": "908",
            "id": 908,
            "date": 1700000700,
            "from_id": "501",
            "outgoing": False,
            "text": "",
            "media": "photo",
            "reply_to_msg_id": None,
            "reply": None,
            "action": None,
        }
    )
    assert media_only.kind == "skip"

    # ---- join events ------------------------------------------------
    joined = convert(
        {
            "mid": "910",
            "id": 910,
            "date": 1700000800,
            "from_id": "501",
            "outgoing": False,
            "text": "",
            "media": None,
            "reply_to_msg_id": None,
            "reply": None,
            "action": {"_": "messageActionChatAddUser", "users": ["502", "229009"]},
        }
    )
    assert joined.kind == "member_join"
    assert len(joined.payloads) == 1  # self (229009) is never announced
    jp = joined.payloads[0]
    assert jp["event"] == "member_join"
    assert jp["user_id"] == "502"
    assert jp["first_name"] == "رضا"
    assert jp["send_to_group"] is False
    assert jp["bridge"] is True
    assert jp["save_stats"] is False
    assert jp["message_id"] == 910

    by_link = convert(
        {
            "mid": "911",
            "id": 911,
            "date": 1700000900,
            "from_id": "501",
            "outgoing": False,
            "text": "",
            "media": None,
            "reply_to_msg_id": None,
            "reply": None,
            "action": {"_": "messageActionChatJoinedByLink"},
        }
    )
    assert by_link.kind == "member_join"
    assert by_link.payloads[0]["user_id"] == "501"

    self_join = convert(
        {
            "mid": "912",
            "id": 912,
            "date": 1700001000,
            "from_id": "229009",
            "outgoing": False,
            "text": "",
            "media": None,
            "reply_to_msg_id": None,
            "reply": None,
            "action": {"_": "messageActionChatJoinedByLink"},
        }
    )
    assert self_join.kind == "service_ignored"
    assert self_join.payloads == []

    # ---- leave events -----------------------------------------------
    kicked = convert(
        {
            "mid": "920",
            "id": 920,
            "date": 1700001100,
            "from_id": "501",
            "outgoing": False,
            "text": "",
            "media": None,
            "reply_to_msg_id": None,
            "reply": None,
            "action": {"_": "messageActionChatDeleteUser", "user_id": "502"},
        }
    )
    assert kicked.kind == "member_leave"
    kp = kicked.payloads[0]
    assert kp["event"] == "member_leave"
    assert kp["user_id"] == "502"
    assert kp["first_name"] == "رضا"
    assert kp["send_to_group"] is False
    assert kp["bridge"] is True
    assert kp["save_stats"] is False

    left = convert(
        {
            "mid": "921",
            "id": 921,
            "date": 1700001200,
            "from_id": "501",
            "outgoing": False,
            "text": "",
            "media": None,
            "reply_to_msg_id": None,
            "reply": None,
            "action": {"_": "messageActionChatLeave"},
        }
    )
    assert left.kind == "member_leave"
    assert left.payloads[0]["user_id"] == "501"

    self_leave = convert(
        {
            "mid": "922",
            "id": 922,
            "date": 1700001300,
            "from_id": "229009",
            "outgoing": False,
            "text": "",
            "media": None,
            "reply_to_msg_id": None,
            "reply": None,
            "action": {"_": "messageActionChatLeave"},
        }
    )
    assert self_leave.kind == "service_ignored"

    other_action = convert(
        {
            "mid": "923",
            "id": 923,
            "date": 1700001400,
            "from_id": "501",
            "outgoing": False,
            "text": "",
            "media": None,
            "reply_to_msg_id": None,
            "reply": None,
            "action": {"_": "messageActionPinMessage"},
        }
    )
    assert other_action.kind == "service_ignored"

    # ---- mapping / cursor files + status ----------------------------
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))
    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))

    binding = bridge.bind_group(
        "g1", {"peer_id": "-1001", "title": "گروه اول", "type": "group"}
    )
    assert binding["peer_id"] == "-1001"
    assert bridge.read_bridge_map()["g1"]["title"] == "گروه اول"

    bridge.write_cursors({"g1:-1001": "55", "g2:-2002": "10"})
    bridge.bind_group("g1", {"peer_id": "-1001", "title": "گروه اول", "type": "group"})
    assert bridge.read_cursors()["g1:-1001"] == "55"
    bridge.bind_group("g1", {"peer_id": "-3003", "title": "گروه جدید", "type": "group"})
    cursors = bridge.read_cursors()
    assert "g1:-1001" not in cursors
    assert cursors["g2:-2002"] == "10"

    assert bridge.unbind_group("g1") is True
    assert bridge.unbind_group("g1") is False
    assert "g1" not in bridge.read_bridge_map()

    bridge.write_bridge_state(
        {"pid": 999999, "status": "running", "message": "x", "dialogs": [], "recent": []}
    )
    status = bridge.bridge_status_for_group("g1")
    assert status["running"] is False
    assert status["status"] == "stopped"
    assert status["binding"] is None

    # Atomic JSON round-trip sanity.
    assert json.loads((tmp_path / "map.json").read_text(encoding="utf-8")) == {"groups": {}}


def test_fun_fact_locks_mapping_and_outbox_helpers(tmp_path, monkeypatch):
    from app.bot.services import eitaa_bridge as bridge
    from app.bot.services.fun import FACTS, get_fact
    from app.bot.services.locks import MANAGED_RIGHTS, locks_to_rights

    # Fun-fact catalog is local and rendered with a heading.
    assert len(FACTS) >= 10
    assert "دانستنی" in get_fact()

    # Herby content locks map to Eitaa chatBannedRights flags; baseline rights
    # outside the managed set are preserved while managed ones are reset.
    baseline = {
        "embed_links": True,
        "change_info": True,
        "invite_users": True,
        "view_participants": True,
    }
    flags = locks_to_rights(
        {"links": True, "photos": True, "text": False, "bold": True}, baseline
    )
    assert flags == {
        "change_info": True,
        "invite_users": True,
        "view_participants": True,
        "embed_links": True,
        "send_photos": True,
    }
    assert "send_messages" not in MANAGED_RIGHTS
    assert "bold" not in MANAGED_RIGHTS
    opened = locks_to_rights({}, baseline)
    assert "embed_links" not in opened
    assert opened["change_info"] is True
    videos = locks_to_rights({"videos": True})
    assert videos == {"send_videos": True, "send_roundvideos": True}

    # Outbox round trip in an isolated directory.
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_RESULTS_DIR", str(tmp_path / "results"))
    item = bridge.enqueue_send("g-1", "سلام **هربی**", chat_id="11335704")
    assert item["queued"] is True and item["kind"] == "send"
    assert bridge.outbox_counts()["pending"] == 1
    items = bridge.read_outbox_items()
    assert len(items) == 1 and items[0]["id"] == item["id"]
    assert items[0]["text"] == "سلام **هربی**"
    assert items[0]["chat_id"] == "11335704"

    action_item = bridge.enqueue_action(
        "g-1", {"action": "sync_locks", "locks": {"links": True}}
    )
    assert action_item["queued"] is True and action_item["kind"] == "action"
    assert action_item["action"]["action"] == "sync_locks"
    assert bridge.outbox_counts()["pending"] == 2

    assert bridge.write_outbox_result({"id": item["id"], "ok": True, "mid": "4295"})
    result = bridge.read_outbox_result(item["id"])
    assert result["ok"] is True and result["mid"] == "4295"
    bridge.remove_outbox_item(items[0])
    remaining = bridge.read_outbox_items()
    assert len(remaining) == 1 and remaining[0]["id"] == action_item["id"]


def test_fun_fact_reply_context_actions_and_queued_dashboard_sends(tmp_path, monkeypatch):
    chat_id = f"@herby_test_{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        client.post("/dashboard/login", data={"secret": "test-secret"})
        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه فکت", "bot_is_admin": True},
        )
        assert created.status_code == 200, created.text
        group_id = created.json()["id"]
        try:
            # Fun fact via dashboard chat.
            fact = client.post(
                "/api/chat",
                json={"message": "هربی یک فکت بگو", "group_id": group_id},
            ).json()
            assert fact["intent"] == "fun_fact"
            assert "دانستنی" in fact["reply"]

            # Dashboard test send / lock toggle / preview chat send queue into
            # the bridge outbox instead of calling any Eitaayar HTTP endpoint.
            test_resp = client.post(
                f"/api/groups/{group_id}/test", json={"text": "سلام **تست**"}
            ).json()
            assert test_resp["ok"] is True and test_resp["queued"] is True
            assert "صف" in test_resp["description"]

            lock_resp = client.post(
                f"/api/groups/{group_id}/lock", json={"lock": "links", "enabled": True}
            ).json()
            assert lock_resp["detail"]["queued"] is True
            assert lock_resp["detail"]["action"] == "sync_locks"

            chat_send = client.post(
                "/api/chat",
                json={
                    "message": "قفل عکس",
                    "group_id": group_id,
                    "send_to_group": True,
                },
            ).json()
            assert chat_send["sent_to_group"] is True
            assert chat_send["detail"]["queued_to_group"] is True
            assert chat_send["detail"]["queued_actions"][0]["action"] == "sync_locks"

            # Reply-context actions via the bridge webhook: target/quoted mid
            # come from the replied-to message when the text has no @user.
            def hook(text, *, mid, reply_to=None, user="777", is_admin=True):
                payload = {
                    "event": "message",
                    "text": text,
                    "message_id": mid,
                    "user_id": user,
                    "first_name": "علی",
                    "is_admin": is_admin,
                    "bridge": True,
                    "send_to_group": False,
                    "save_stats": False,
                }
                if reply_to is not None:
                    payload["reply_to"] = reply_to
                resp = client.post(
                    f"/api/v1/webhook/eitaa/{group_id}",
                    json=payload,
                    headers={"X-Herby-Secret": "test-secret"},
                )
                assert resp.status_code == 200, resp.text
                return resp.json()

            banned = hook(
                "بن",
                mid=5001,
                reply_to={"message_id": 4990, "user_id": "555", "from_bot": False},
            )
            assert banned["intent"] == "ban_user"
            assert banned["actions"] == [{"action": "ban_user", "user_id": "555"}]
            # Bridge events are answered by the bridge itself.
            assert banned["sent_to_group"] is False
            assert banned["reply"]

            kicked = hook(
                "اخراج",
                mid=5002,
                reply_to={"message_id": 4991, "user_id": "556", "from_bot": False},
            )
            assert kicked["intent"] == "kick_user"
            assert kicked["actions"] == [{"action": "kick_user", "user_id": "556"}]

            pinned = hook(
                "پین",
                mid=5003,
                reply_to={"message_id": 4992, "user_id": "557", "from_bot": False},
            )
            assert pinned["intent"] == "pin_message"
            assert pinned["actions"] == [{"action": "pin_message", "message_id": 4992}]

            deleted = hook(
                "حذف پیام",
                mid=5004,
                reply_to={"message_id": 4993, "user_id": "558", "from_bot": False},
            )
            assert deleted["intent"] == "delete_message"
            assert deleted["actions"] == [
                {"action": "delete_message", "message_ids": [4993]}
            ]

            muted = hook(
                "سکوت 15",
                mid=5005,
                reply_to={"message_id": 4994, "user_id": "559", "from_bot": False},
            )
            assert muted["intent"] == "mute_user"
            mute_action = muted["actions"][0]
            assert mute_action["action"] == "mute_user"
            assert mute_action["user_id"] == "559"
            assert mute_action["minutes"] == 15
            assert isinstance(mute_action["until_date"], int)

            # Non-admin members cannot run management commands when the group
            # is configured with admin-only commands (default).
            denied = hook(
                "بن @someone",
                mid=5006,
                user="888",
                is_admin=False,
            )
            assert denied["intent"] == "permission_denied"
            assert denied["actions"] == []
        finally:
            client.delete(f"/api/groups/{group_id}")
            _cleanup_group_rows(group_id)


def test_eitaa_client_queues_to_outbox(tmp_path, monkeypatch):
    from app.bot.services import eitaa_bridge as bridge

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_RESULTS_DIR", str(tmp_path / "results"))
    chat_id = f"@herby_test_{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        client.post("/dashboard/login", data={"secret": "test-secret"})
        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه صف", "bot_is_admin": True},
        )
        assert created.status_code == 200, created.text
        group_id = created.json()["id"]

        try:
            # Run the async client inside the app's event loop (portal) so
            # the SQLite engine is used on the same loop as the requests.
            res = client.portal.call(
                EitaaClient().send_message, chat_id, "پیام **تست**"
            )
            assert res["ok"] is True and res["queued"] is True
            assert res["via"] == "eitaa_web_bridge"
            assert res["group_id"] == group_id
            assert "صف" in res["description"]
            items = bridge.read_outbox_items()
            assert len(items) == 1
            assert items[0]["group_id"] == group_id
            assert items[0]["chat_id"] == chat_id
            # Markdown markers are stripped before queueing for plain-text send.
            assert items[0]["text"] == "پیام تست"
            # get_me reports the bridge state (not signed in in tests).
            me = client.portal.call(EitaaClient().get_me)
            assert me["via"] == "eitaa_web_bridge"
            assert "ok" in me
        finally:
            client.delete(f"/api/groups/{group_id}")
            _cleanup_group_rows(group_id)


def test_bridge_poll_group_replies_to_asker_and_runs_actions(tmp_path, monkeypatch):
    import asyncio
    import importlib.util

    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))
    monkeypatch.setenv("HERBY_SENT_LOG", str(tmp_path / "sent.jsonl"))

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "eitaa_bridge.py"
    spec = importlib.util.spec_from_file_location(
        "herby_bridge_script_under_test", script_path
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.self_id = "229009"
    group_id = "g-poll"
    peer_id = -117850525
    runner.group_map = {
        group_id: {"peer_id": str(peer_id), "title": "مآرول گپ", "type": "group"}
    }
    ask_mid = 4295000100
    quoted_mid = 4295000050
    join_mid = 4295000200
    runner.cursors = {f"{group_id}:{peer_id}": "4295000000"}

    users = {
        "501": {"first_name": "سارا", "username": "sara"},
        "502": {"first_name": "رضا"},
    }
    inbound = {
        "mid": str(ask_mid),
        "id": 100,
        "date": 1766200000,
        "from_id": "501",
        "outgoing": False,
        "text": "هربی سلام",
        "media": None,
        "reply_to_msg_id": quoted_mid,
        "reply": {
            "mid": str(quoted_mid),
            "id": 50,
            "from_id": "229009",
            "outgoing": True,
            "text": "پاسخ قبلی هربی",
            "date": 1766190000,
        },
        "action": None,
    }
    joined = {
        "mid": str(join_mid),
        "id": 200,
        "date": 1766200100,
        "from_id": "501",
        "outgoing": False,
        "text": "",
        "media": None,
        "reply_to_msg_id": None,
        "reply": None,
        "action": {"_": "messageActionChatAddUser", "users": ["502"]},
    }
    pages = [
        {"mids": [str(ask_mid)], "messages": [inbound], "users": users},
        {"mids": [str(join_mid)], "messages": [joined], "users": users},
    ]
    page_state = {"index": 0}
    charts: list = []
    send_calls: list = []
    action_calls: list = []

    async def fake_js(expr, arg=None):
        if expr == mod.JS_CHAT:
            return {"title": "مآرول گپ", "type": "group"}
        if expr == mod.JS_ADMINS:
            return {"ids": ["501"]}
        if expr == mod.JS_POLL:
            return pages[page_state["index"]]
        if expr == mod.JS_HEARTBEAT:
            charts.append(arg)
            return {"ok": True, "mid": "4295000999", "deleted": True}
        return None

    async def fake_post(gid, payload):
        if payload.get("event") == "member_join":
            return (
                200,
                {
                    "intent": "member_join",
                    "reply": "🎉 خوش آمدی رضا!",
                    "actions": [],
                    "detail": {},
                },
                None,
            )
        return (
            200,
            {
                "intent": "chat",
                "reply": "سلام سارا! 👋",
                "actions": [{"action": "delete_message", "message_ids": [quoted_mid]}],
                "detail": {},
            },
            None,
        )

    async def fake_send(p, text, *, reply_to_mid=None, timeout_ms=15000):
        send_calls.append({"peer_id": p, "text": text, "reply_to_mid": reply_to_mid})
        return {"ok": True, "mid": str(ask_mid + 1), "id": 37514}

    async def fake_action(p, action):
        action_calls.append({"peer_id": p, "action": action})
        return {"ok": True, "action": action.get("action")}

    runner.js = fake_js
    runner.post_webhook = fake_post
    runner._send_text = fake_send
    runner._run_action = fake_action

    async def scenario():
        await runner.poll_group(group_id, runner.group_map[group_id])
        # Cursor advanced to the triggering message.
        assert runner.cursors[f"{group_id}:{peer_id}"] == str(ask_mid)
        # Reply goes to the asker's message using the plain server id (100),
        # NOT the older quoted message and NOT Eitaa Web's 2^32+id mid.
        assert send_calls == [
            {"peer_id": peer_id, "text": "سلام سارا! 👋", "reply_to_mid": 100}
        ]
        assert action_calls == [
            {
                "peer_id": peer_id,
                "action": {"action": "delete_message", "message_ids": [quoted_mid]},
            }
        ]

        # Second poll: member join → welcome sent as a plain message (no reply target).
        page_state["index"] = 1
        await runner.poll_group(group_id, runner.group_map[group_id])
        assert runner.cursors[f"{group_id}:{peer_id}"] == str(join_mid)
        assert send_calls[-1] == {
            "peer_id": peer_id,
            "text": "🎉 خوش آمدی رضا!",
            "reply_to_mid": None,
        }

        # Heartbeat sends "." and deletes it via JS_HEARTBEAT and records state.
        gstate = runner.ensure_group_state(
            group_id, runner.group_map[group_id], peer_id
        )
        hb = await runner.heartbeat_group(
            group_id, runner.group_map[group_id], peer_id, gstate
        )
        assert hb["ok"] is True and charts == [peer_id]
        assert gstate["heartbeat_ok"] is True
        assert gstate["last_heartbeat_at"]
        assert gstate["heartbeat_error"] is None

        # Outbox processing: send item targets the bound group and marks result.
        from app.bot.services import eitaa_bridge as bridge_service

        monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
        monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_RESULTS_DIR", str(tmp_path / "results"))
        item = bridge_service.enqueue_send(group_id, "پیام صف")
        send_calls.clear()
        await runner.process_outbox()
        assert send_calls == [
            {"peer_id": peer_id, "text": "پیام صف", "reply_to_mid": None}
        ]
        assert bridge_service.read_outbox_items() == []
        res = bridge_service.read_outbox_result(item["id"])
        assert res["ok"] is True
        assert res["id"] == item["id"]
        assert res["message_id"] == 37514
        assert res["mid"] == str(ask_mid + 1)
        assert res["kind"] == "send"

        # Unbound group targets fail cleanly and are still removed from the queue.
        origin = bridge_service.enqueue_send("no-such-group", "ناموفق")
        await runner.process_outbox()
        res = bridge_service.read_outbox_result(origin["id"])
        assert res["ok"] is False and res["error"]

        # Action item executes through the bridge and reports its action name.
        action_item = bridge_service.enqueue_action(
            group_id, {"action": "sync_locks", "flags": {"embed_links": True}}
        )
        action_calls.clear()
        await runner.process_outbox()
        assert action_calls == [
            {
                "peer_id": peer_id,
                "action": {"action": "sync_locks", "flags": {"embed_links": True}},
            }
        ]
        res = bridge_service.read_outbox_result(action_item["id"])
        assert res["ok"] is True and res["action"] == "sync_locks"

    asyncio.run(scenario())


def test_bot_identity_reads_signed_in_web_account(tmp_path, monkeypatch):
    from app.bot.services import eitaa_bridge as bridge_service
    from app.bot.services import group_chat

    state_file = tmp_path / "state.json"
    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(state_file))
    bridge_service.write_bridge_state(
        {
            "pid": None,
            "status": "running",
            "self": {"id": "79920367", "name": "HERBY", "username": "S1N4AM"},
            "groups": {},
        }
    )
    monkeypatch.setattr(group_chat, "_BRIDGE_IDENTITY_CACHE", {})
    monkeypatch.setattr(group_chat.settings, "BOT_USERNAME", "old_bot_handle")

    usernames = {name.casefold() for name in group_chat._bot_usernames()}
    assert "s1n4am" in usernames
    assert "old_bot_handle" in usernames

    assert group_chat._mentions_bot("@S1N4AM سلام") is True
    assert group_chat._mentions_bot("HERBY جان سلام") is True
    assert group_chat._mentions_bot("هربی سلام") is True
    assert group_chat._mentions_bot("سلام بچه‌ها") is False
    assert group_chat._clean_for_ai("@S1N4AM HERBY سلام", {}) == "سلام"


def test_bridge_heartbeat_retry_and_pending_dot_cleanup(tmp_path, monkeypatch):
    import asyncio
    import importlib.util

    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "eitaa_bridge.py"
    spec = importlib.util.spec_from_file_location(
        "herby_bridge_script_heartbeat_test", script_path
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    runner = mod.BridgeRunner(login_mode=False, headed=False)
    group_id = "g-heartbeat"
    peer_id = -117850525
    binding = {"peer_id": str(peer_id), "title": "گروه ضربان", "type": "group"}
    runner.group_map = {group_id: binding}
    gstate = runner.ensure_group_state(group_id, binding, peer_id)
    calls = []

    async def fake_js(expr, arg=None):
        calls.append((expr, arg))
        if expr == mod.JS_HEARTBEAT:
            return {
                "ok": False,
                "error": "حذف نقطه ناموفق: TIMEOUT deleteMessages",
                "sent_mid": "4295005129.0006",
                "needs_delete": True,
            }
        if expr == mod.JS_DELETE:
            return {"ok": True, "deleted": ["4295005129.0006"]}
        return None

    runner.js = fake_js

    async def scenario():
        res = await runner.heartbeat_group(group_id, binding, peer_id, gstate)
        assert res["ok"] is False
        assert runner._pending_heartbeat_deletes[group_id] == ["4295005129.0006"]
        assert gstate["heartbeat_ok"] is False
        await runner.retry_pending_heartbeat_deletes()
        assert group_id not in runner._pending_heartbeat_deletes
        assert gstate["heartbeat_error"] is None

    asyncio.run(scenario())
    assert calls == [
        (mod.JS_HEARTBEAT, peer_id),
        (
            mod.JS_DELETE,
            {"peerId": peer_id, "mids": ["4295005129.0006"]},
        ),
    ]


def test_bridge_retries_failed_reply_to_triggering_message(tmp_path, monkeypatch):
    import asyncio
    import importlib.util

    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "eitaa_bridge.py"
    spec = importlib.util.spec_from_file_location(
        "herby_bridge_script_reply_test", script_path
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.self_id = "229009"
    group_id = "g-reply"
    peer_id = -117850525
    binding = {"peer_id": str(peer_id), "title": "گروه پاسخ", "type": "group"}
    runner.group_map = {group_id: binding}
    ask_mid = 4295000300
    runner.cursors = {f"{group_id}:{peer_id}": str(ask_mid - 100)}
    message = {
        "mid": str(ask_mid),
        "id": 101,
        "date": 1766200000,
        "from_id": "501",
        "outgoing": False,
        "text": "هربی سلام",
        "media": None,
        "reply_to_msg_id": None,
        "reply": None,
        "action": None,
    }

    async def fake_js(expr, arg=None):
        if expr == mod.JS_CHAT:
            return {"title": "گروه پاسخ", "type": "group"}
        if expr == mod.JS_ADMINS:
            return {"ids": []}
        if expr == mod.JS_POLL:
            return {
                "mids": [str(ask_mid)],
                "messages": [message],
                "users": {"501": {"first_name": "سارا", "username": "sara"}},
            }
        return None

    async def fake_post(gid, payload):
        return (
            200,
            {
                "intent": "chat",
                "reply": "سلام سارا!",
                "actions": [],
                "detail": {},
            },
            None,
        )

    send_calls = []

    async def fake_send(p, text, *, reply_to_mid=None, timeout_ms=15000):
        send_calls.append(
            {"peer_id": p, "text": text, "reply_to_mid": reply_to_mid}
        )
        if len(send_calls) == 1:
            return {"ok": False, "error": "TIMEOUT sendText"}
        return {"ok": True, "mid": str(ask_mid + 1), "id": 37515}

    runner.js = fake_js
    runner.post_webhook = fake_post
    runner._send_text = fake_send

    async def scenario():
        await runner.poll_group(group_id, binding)
        # The immediate send failed after JS retries; the reply is queued and
        # still targets the asker's triggering message via its plain server id.
        assert runner._pending_replies[group_id][0]["reply_to_mid"] == 101
        assert send_calls == [
            {"peer_id": peer_id, "text": "سلام سارا!", "reply_to_mid": 101}
        ]
        await runner.retry_pending_replies()
        assert group_id not in runner._pending_replies
        assert send_calls[-1] == {
            "peer_id": peer_id,
            "text": "سلام سارا!",
            "reply_to_mid": 101,
        }
        assert runner.cursors[f"{group_id}:{peer_id}"] == str(ask_mid)

    asyncio.run(scenario())


def test_bridge_outbox_resolves_hyphenless_group_id(tmp_path, monkeypatch):
    import importlib.util

    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "eitaa_bridge.py"
    spec = importlib.util.spec_from_file_location(
        "herby_bridge_script_outbox_target_test", script_path
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    runner = mod.BridgeRunner(login_mode=False, headed=False)
    canonical = "270d6d3b-0ea3-45f5-bc94-eb96340975a1"
    binding = {"peer_id": "-117850525", "title": "گروه", "type": "channel"}
    runner.group_map = {canonical: binding}
    gid, resolved, peer_id = runner._resolve_outbox_target(
        {"group_id": "270d6d3b0ea345f5bc94eb96340975a1"}
    )
    assert gid == canonical
    assert resolved is binding
    assert peer_id == -117850525


def test_bridge_uses_positive_chat_ids_for_admin_actions():
    source = (
        Path(__file__).resolve().parents[1] / "scripts" / "eitaa_bridge.py"
    ).read_text(encoding="utf-8")
    # Eitaa Web's appChatsManager is keyed by positive chat ids, while peer ids
    # are negative.  The old ``-Math.abs`` made sync_locks / admin actions fail.
    assert "-Math.abs" not in source
    assert "bridge.ensureChat" in source
    assert "isTransientError" in source
