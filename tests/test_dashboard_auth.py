"""Dashboard users, sessions, CSRF, RBAC, lockout, headers and rate limiting."""

from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.rate_limit import check_rate_limit
from app.main import app


def _legacy_login(client: TestClient) -> None:
    resp = client.post(
        "/dashboard/login", data={"secret": "test-secret"}, follow_redirects=False
    )
    assert resp.status_code == 303, resp.text


def _create_user(client: TestClient, **payload) -> dict:
    body = {
        "username": f"user_{uuid.uuid4().hex[:10]}",
        "password": "StrongPass123!",
        "role": "viewer",
        "group_ids": [],
    }
    body.update(payload)
    resp = client.post("/api/users", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["user"]


def _new_group(client: TestClient, title: str = "گروه تست") -> str:
    resp = client.post(
        "/api/groups",
        json={
            "chat_id": f"@auth_{uuid.uuid4().hex[:10]}",
            "title": title,
            "bot_is_admin": True,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def _password_login(client: TestClient, username: str, password: str = "StrongPass123!"):
    return client.post(
        "/dashboard/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )


def test_session_login_rbac_csrf_and_group_scope():
    with TestClient(app) as admin:
        _legacy_login(admin)
        group_a = _new_group(admin, "A")
        group_b = _new_group(admin, "B")

        viewer = _create_user(admin, role="viewer", group_ids=[group_a])
        operator = _create_user(admin, role="operator", group_ids=[group_a])

    # Viewer: read-only and only sees scoped group.
    with TestClient(app) as viewer_client:
        resp = _password_login(viewer_client, viewer["username"])
        assert resp.status_code == 303
        assert resp.headers["location"] == "/dashboard"
        assert settings.DASHBOARD_SESSION_COOKIE in viewer_client.cookies
        assert "herby_csrf" in viewer_client.cookies

        me = viewer_client.get("/api/auth/me").json()["user"]
        assert me["role"] == "viewer"
        assert me["can_write"] is False
        assert me["group_ids"] == [group_a]

        groups = viewer_client.get("/api/groups").json()
        ids = {g["id"] for g in groups}
        assert group_a in ids and group_b not in ids

        assert viewer_client.get(f"/api/groups/{group_a}/config").status_code == 200
        assert viewer_client.get(f"/api/groups/{group_b}/config").status_code == 403

        denied = viewer_client.patch(
            f"/api/groups/{group_a}/config",
            json={"settings": {}},
            headers={"X-CSRF-Token": viewer_client.cookies["herby_csrf"]},
        )
        assert denied.status_code == 403

        # Viewer cannot manage users or broadcast.
        assert viewer_client.get("/api/users").status_code == 403
        assert viewer_client.post("/api/broadcast", json={"text": "x"}).status_code == 403

        # Logout revokes the server-side session.
        viewer_client.get("/dashboard/logout", follow_redirects=False)
        assert viewer_client.get("/api/groups").status_code == 401
        page = viewer_client.get("/dashboard")
        assert "ورود به داشبورد" in page.text

    # Operator: writes only in scoped groups and must send CSRF header.
    with TestClient(app) as op_client:
        assert _password_login(op_client, operator["username"]).status_code == 303
        csrf = op_client.cookies["herby_csrf"]

        no_csrf = op_client.patch(
            f"/api/groups/{group_a}/config",
            json={"settings": {}},
        )
        assert no_csrf.status_code == 403
        bad_csrf = op_client.patch(
            f"/api/groups/{group_a}/config",
            json={"settings": {}},
            headers={"X-CSRF-Token": "wrong-token"},
        )
        assert bad_csrf.status_code == 403

        ok = op_client.patch(
            f"/api/groups/{group_a}/config",
            json={"settings": {}},
            headers={"X-CSRF-Token": csrf},
        )
        assert ok.status_code == 200, ok.text

        out_of_scope = op_client.patch(
            f"/api/groups/{group_b}/config",
            json={"settings": {}},
            headers={"X-CSRF-Token": csrf},
        )
        assert out_of_scope.status_code == 403

        # Chat body referencing an out-of-scope group is denied too.
        chat = op_client.post(
            "/api/chat",
            json={"message": "سلام", "group_id": group_b},
            headers={"X-CSRF-Token": csrf},
        )
        assert chat.status_code == 403

        # Operator cannot create users / manage globally.
        assert op_client.get("/api/users").status_code == 403
        assert (
            op_client.post("/api/groups", json={"chat_id": "@x", "title": "x"}).status_code
            == 403
        )


def test_login_lockout_and_expired_session_rejection():
    with TestClient(app) as admin:
        _legacy_login(admin)
        user = _create_user(admin, role="viewer")

    with TestClient(app) as client:
        for _ in range(settings.DASHBOARD_LOGIN_MAX_FAILURES):
            bad = _password_login(client, user["username"], "WrongPassword1!")
            assert bad.status_code == 401
        locked = _password_login(client, user["username"])
        assert locked.status_code == 401

    # Unlock manually in DB and verify an expired session is rejected.
    db_path = os.environ["DATABASE_URL"].split("///")[-1]
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE dashboard_users SET locked_until = NULL, failed_login_count = 0 WHERE username = ?",
        (user["username"],),
    )
    conn.commit()
    conn.close()

    with TestClient(app) as client:
        ok = _password_login(client, user["username"])
        assert ok.status_code == 303

        conn = sqlite3.connect(db_path)
        # SQLAlchemy's native UUID type stores 32-char hex (no dashes) on SQLite.
        conn.execute(
            "UPDATE dashboard_sessions SET expires_at = ? WHERE user_id = ?",
            ("2020-01-01 00:00:00.000000", user["id"].replace("-", "")),
        )
        conn.commit()
        conn.close()

        assert client.get("/api/auth/me").status_code == 401
        assert client.get("/api/groups").status_code == 401


def test_legacy_auth_flag_disables_shared_secret_and_headers_present(monkeypatch):
    with TestClient(app) as client:
        page = client.get("/dashboard")
        assert page.status_code == 200
        assert page.headers["x-frame-options"] == "DENY"
        assert page.headers["x-content-type-options"] == "nosniff"
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert page.headers["cache-control"] == "no-store"

        monkeypatch.setattr(settings, "DASHBOARD_LEGACY_AUTH_ENABLED", False)
        denied = client.post(
            "/dashboard/login", data={"secret": "test-secret"}, follow_redirects=False
        )
        assert denied.status_code == 401
        assert client.get("/dashboard", params={"secret": "test-secret"}).status_code == 200
        assert "ورود به داشبورد" in client.get("/dashboard", params={"secret": "test-secret"}).text
        assert client.get("/api/groups", cookies={"herby_secret": "test-secret"}).status_code == 401
        assert client.get("/api/groups", headers={"X-Dashboard-Secret": "test-secret"}).status_code == 401


def test_owner_bootstrap_guards_and_audit_trail():
    with TestClient(app) as admin:
        _legacy_login(admin)
        owner = _create_user(admin, role="owner")

        # Only owner role can use user management.
        listed = admin.get("/api/users")
        assert listed.status_code == 200
        users = listed.json()["users"]
        assert any(u["username"] == owner["username"] for u in users)
        assert all("password_hash" not in u and "password" not in u for u in users)

        # Deactivating the last active DB owner is refused.
        patch = admin.patch(f"/api/users/{owner['id']}", json={"is_active": False})
        assert patch.status_code == 400
        # Changing role away from owner is also refused while sole owner.
        demote = admin.patch(f"/api/users/{owner['id']}", json={"role": "admin"})
        assert demote.status_code == 400
        # Updating other fields still works and audit rows carry safe metadata only.
        react = admin.patch(
            f"/api/users/{owner['id']}", json={"is_active": True, "email": "owner@example.test"}
        )
        assert react.status_code == 200

        ops = admin.get("/api/operations", params={"feature": "auth"})
        assert ops.status_code == 200
        body = ops.json()
        assert body["operations"], body
        serialized = str(body)
        assert "StrongPass123!" not in serialized
        assert "test-secret" not in serialized


@pytest.mark.asyncio
async def test_rate_limiter_blocks_after_limit():
    key = f"unit:{uuid.uuid4().hex}"
    for i in range(3):
        allowed, _ = await check_rate_limit(key, 3, 60)
        assert allowed is True
    allowed, retry = await check_rate_limit(key, 3, 60)
    assert allowed is False
    assert retry >= 1


def test_remember_me_extends_session_and_change_password_flow():
    """'Remember me' uses the long TTL; self-service password change works."""
    with TestClient(app) as admin:
        _legacy_login(admin)
        user = _create_user(admin, role="operator")

    with TestClient(app) as client:
        resp = client.post(
            "/dashboard/login",
            data={"username": user["username"], "password": "StrongPass123!", "remember": "1"},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        # 720 hours (default remember TTL) == 2,592,000 seconds.
        set_cookie = resp.headers.get("set-cookie", "")
        assert "max-age=2592000" in set_cookie.lower()

        csrf = client.cookies["herby_csrf"]
        # Wrong current password is rejected without changing anything.
        bad = client.post(
            "/api/auth/change-password",
            json={"current_password": "WrongPass123!", "new_password": "NewerPass456!"},
            headers={"X-CSRF-Token": csrf},
        )
        assert bad.status_code == 401

        ok = client.post(
            "/api/auth/change-password",
            json={"current_password": "StrongPass123!", "new_password": "NewerPass456!"},
            headers={"X-CSRF-Token": csrf},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["ok"] is True

    # Old password no longer works; the new one does.
    with TestClient(app) as old_client:
        assert (
            _password_login(old_client, user["username"], "StrongPass123!").status_code
            == 401
        )
    with TestClient(app) as new_client:
        assert (
            _password_login(new_client, user["username"], "NewerPass456!").status_code
            == 303
        )


def test_session_listing_and_revoke_all_other_devices():
    with TestClient(app) as admin:
        _legacy_login(admin)
        user = _create_user(admin, role="operator")

    with TestClient(app) as client_a, TestClient(app) as client_b:
        assert _password_login(client_a, user["username"]).status_code == 303
        assert _password_login(client_b, user["username"]).status_code == 303

        listed = client_a.get("/api/auth/sessions")
        assert listed.status_code == 200
        sessions = listed.json()["sessions"]
        assert len(sessions) >= 2
        assert any(s["is_current"] for s in sessions)
        assert sum(1 for s in sessions if s["is_current"]) == 1
        # No token material may ever leak through the API.
        assert all("token" not in s for s in sessions)

        revoke = client_a.post(
            "/api/auth/sessions/revoke-all",
            headers={"X-CSRF-Token": client_a.cookies["herby_csrf"]},
        )
        assert revoke.status_code == 200, revoke.text
        assert revoke.json()["ok"] is True
        assert revoke.json()["revoked"] >= 1

        # The other device's session is dead; this device keeps working.
        assert client_b.get("/api/auth/me").status_code == 401
        assert client_a.get("/api/auth/me").status_code == 200


def test_change_password_requires_database_account():
    """Legacy shared-secret callers have no DB user; endpoints say so honestly."""
    with TestClient(app) as client:
        _legacy_login(client)
        denied = client.post(
            "/api/auth/change-password",
            json={"current_password": "x", "new_password": "LongEnough123!"},
        )
        assert denied.status_code == 403
        revoked = client.post("/api/auth/sessions/revoke-all")
        assert revoked.status_code == 403
        listed = client.get("/api/auth/sessions")
        assert listed.status_code == 200
        assert listed.json()["sessions"] == []


def test_account_page_renders_for_session_user():
    with TestClient(app) as admin:
        _legacy_login(admin)
        user = _create_user(admin, role="operator")

    with TestClient(app) as client:
        assert _password_login(client, user["username"]).status_code == 303
        page = client.get("/dashboard/account")
        assert page.status_code == 200
        assert "تغییر رمز عبور" in page.text
        assert "نشست‌های فعال" in page.text
        assert user["username"] in page.text


def test_static_assets_headers_and_cache_policy():
    """Shared CSS/JS are served with correct MIME + cache headers, pages stay no-store."""
    with TestClient(app) as client:
        css = client.get("/static/css/herbie.css?v=3.3.0")
        assert css.status_code == 200
        assert css.headers["content-type"].startswith("text/css")
        assert "max-age=86400" in css.headers.get("cache-control", "")
        assert "default-src 'self'" in css.headers.get("content-security-policy", "")
        assert css.headers.get("x-content-type-options") == "nosniff"

        js = client.get("/static/js/herbie-3d.js?v=3.3.0")
        assert js.status_code == 200
        assert "javascript" in js.headers.get("content-type", "")

        missing = client.get("/static/does-not-exist.css")
        assert missing.status_code == 404
        assert missing.headers.get("cache-control") == "no-store"

        page = client.get("/dashboard")
        assert page.status_code == 200
        assert page.headers.get("cache-control") == "no-store"
        assert '/static/css/herbie.css?v=3.3.0' in page.text
        assert '/static/js/herbie-3d.js?v=3.3.0' in page.text
        # Smoke check: the 3D canvas mount point is present in the page shell.
        assert 'id="herbie3d"' in page.text
