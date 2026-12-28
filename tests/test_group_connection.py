"""Offline tests for adding any Eitaa group and connecting it via the bridge.

No browser, bridge process or live Eitaa call is started: bridge state/map
files are pointed at ``tmp_path`` and written directly.
"""

from __future__ import annotations

import json
import os
import uuid

from fastapi.testclient import TestClient

from app.main import app


def _login(client: TestClient) -> None:
    resp = client.post(
        "/dashboard/login", data={"secret": "test-secret"}, follow_redirects=False
    )
    assert resp.status_code == 303


def _isolate_bridge(monkeypatch, tmp_path):
    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv(
        "EITAA_BRIDGE_OUTBOX_RESULTS_DIR", str(tmp_path / "outbox_results")
    )
    monkeypatch.setenv("EITAA_BRIDGE_LOG_FILE", str(tmp_path / "bridge.log"))


def test_add_any_group_and_connect_dialog_from_dashboard(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "status": "running",
                "mode": "headless",
                "message": "پل آزمایشی فعال است",
                "self": {"id": "9001", "name": "مدیر آزمایشی", "username": "tester"},
                "dialogs": [
                    {
                        "peer_id": "-100777",
                        "title": "گروه دوم آزمایشی",
                        "type": "group",
                        "username": None,
                        "member_count": 24,
                    },
                    {
                        "peer_id": "-100888",
                        "title": "کانال اطلاع‌رسانی",
                        "type": "channel",
                        "username": "notice_ch",
                        "member_count": 100,
                    },
                    {
                        "peer_id": "555",
                        "title": "چت خصوصی",
                        "type": "user",
                        "username": "someone",
                        "member_count": None,
                    },
                ],
                "groups": {},
                "recent": [],
                "errors": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    chat_id = f"@newgroup_{uuid.uuid4().hex[:8]}"
    with TestClient(app) as client:
        _login(client)

        # Dialog picker lists only groups/channels, never private chats.
        dialogs_resp = client.get("/api/bridge/dialogs")
        assert dialogs_resp.status_code == 200, dialogs_resp.text
        dialogs = dialogs_resp.json()
        assert dialogs["logged_in"] is True
        assert [d["peer_id"] for d in dialogs["dialogs"]] == ["-100777", "-100888"]

        # Creating a group without explicit bot_is_admin stays honest (False).
        created = client.post(
            "/api/groups",
            json={"chat_id": chat_id, "title": "گروه تازه‌وارد", "member_count": 24},
        )
        assert created.status_code == 200, created.text
        group = created.json()
        group_id = group["id"]
        assert group["bot_is_admin"] is False
        try:
            page = client.get(f"/dashboard/groups/{group_id}")
            assert page.status_code == 200
            html = page.text
            # Full management panel + bridge connection card exist for any group.
            assert 'id="bridgeCard"' in html
            assert "startBridge" in html
            assert "bindBridge" in html
            assert "id=\"lock_" in html
            assert "id=\"securityCard\"" in html
            assert "id=\"rulesCanonicalCard\"" in html
            assert "id=\"chatCard\"" in html
            assert "{{" not in html

            # Before binding, the group is reported as not connected.
            status_resp = client.get(f"/api/groups/{group_id}/bridge/status")
            assert status_resp.status_code == 200
            sdata = status_resp.json()
            assert sdata["running"] is True
            assert sdata["binding"] is None
            assert sdata["self"]["id"] == "9001"

            sys_before = client.get("/api/system/status").json()
            assert sys_before["bridge"]["running"] is True
            row = next(
                g for g in sys_before["bridge"]["groups"] if g["group_id"] == group_id
            )
            assert row["binding"] is None

            # Binding to a dialog from the signed-in account works for the new group.
            bound = client.post(
                f"/api/groups/{group_id}/bridge/bind", json={"peer_id": "-100777"}
            )
            assert bound.status_code == 200, bound.text
            bdata = bound.json()
            assert bdata["binding"]["peer_id"] == "-100777"
            assert bdata["bound_dialog"]["title"] == "گروه دوم آزمایشی"

            sys_after = client.get("/api/system/status").json()
            assert sys_after["bridge"]["running"] is True
            row = next(
                g for g in sys_after["bridge"]["groups"] if g["group_id"] == group_id
            )
            assert row["binding"]["peer_id"] == "-100777"
            assert row["bound_title"] == "گروه دوم آزمایشی"

            # Updating title/chat id from the group edit form uses PATCH /api/groups/{id}.
            updated = client.patch(
                f"/api/groups/{group_id}",
                json={"title": "عنوان ویرایش‌شده", "telegram_id": "-100777"},
            )
            assert updated.status_code == 200, updated.text
            assert updated.json()["title"] == "عنوان ویرایش‌شده"
            assert updated.json()["telegram_id"] == "-100777"

            # Unbind removes the connection.
            unbound = client.post(f"/api/groups/{group_id}/bridge/unbind")
            assert unbound.status_code == 200
            assert unbound.json()["binding"] is None
        finally:
            client.delete(f"/api/groups/{group_id}")


def test_main_dashboard_bridge_restart_opens_login_window(tmp_path, monkeypatch):
    """Main dashboard can recreate the shared bridge and open Eitaa Web.

    ``restart_bridge`` is mocked so no real bridge/Chrome process is started.
    """

    from app.bot.services import eitaa_bridge as bridge_service

    _isolate_bridge(monkeypatch, tmp_path)
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "status": "running",
                "mode": "headless",
                "message": "پل آزمایشی فعال است",
                "self": {"id": "9001", "name": "مدیر آزمایشی", "username": "tester"},
                "dialogs": [],
                "groups": {},
                "recent": [],
                "errors": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    calls = []

    def fake_restart(*, login=True, headed=True):
        calls.append({"login": login, "headed": headed})
        return {
            "was_running": True,
            "stopped": True,
            "started": True,
            "already_running": False,
            "pid": 5151,
            "login": login,
            "headed": headed,
        }

    monkeypatch.setattr(bridge_service, "restart_bridge", fake_restart)

    chat_id = f"@restartgroup_{uuid.uuid4().hex[:8]}"
    with TestClient(app) as client:
        _login(client)

        # Shared bridge overview + visible main-dashboard control.
        overview = client.get("/api/bridge/status")
        assert overview.status_code == 200, overview.text
        assert overview.json()["running"] is True
        page = client.get("/dashboard")
        assert page.status_code == 200
        html = page.text
        assert 'id="mainBridgeCard"' in html
        assert 'id="restartBridgeBtn"' in html
        assert "/api/bridge/restart" in html
        assert 'data-bridge-restart' in html
        assert "v=3.3.0" in html

        # Recreate bridge with default body (login window + headed).
        resp = client.post("/api/bridge/restart", json={})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["restart"]["started"] is True
        assert calls == [{"login": True, "headed": True}]

        # Group page login button requests restart and reports honest start info.
        created = client.post(
            "/api/groups", json={"chat_id": chat_id, "title": "گروه ری‌استارت"}
        )
        assert created.status_code == 200, created.text
        group_id = created.json()["id"]
        try:
            started = client.post(
                f"/api/groups/{group_id}/bridge/start",
                json={"login": True, "headed": False, "restart": True},
            )
            assert started.status_code == 200, started.text
            sdata = started.json()
            assert sdata["start"]["started"] is True
            assert sdata["restart"]["started"] is True
            assert calls[-1] == {"login": True, "headed": False}
        finally:
            client.delete(f"/api/groups/{group_id}")


def test_restart_bridge_stops_running_pid_before_spawning_login(tmp_path, monkeypatch):
    """restart_bridge kills a running headless bridge before spawning --login."""

    from app.bot.services import eitaa_bridge as bridge_service

    _isolate_bridge(monkeypatch, tmp_path)
    (tmp_path / "state.json").write_text(
        json.dumps({"pid": 424242, "status": "running", "mode": "headless"}),
        encoding="utf-8",
    )
    alive = {"value": True}
    events = []

    def fake_pid_alive(pid):
        return alive["value"] and str(pid) == "424242"

    def fake_stop(pid=None, timeout=8.0):
        events.append(("stop", pid))
        alive["value"] = False
        return {"stopped": True, "was_running": True, "alive": False}

    def fake_spawn(*, login=False, headed=False):
        events.append(("spawn", login, headed))
        return {"started": True, "already_running": False, "pid": 777}

    monkeypatch.setattr(bridge_service, "pid_alive", fake_pid_alive)
    monkeypatch.setattr(bridge_service, "stop_bridge", fake_stop)
    monkeypatch.setattr(bridge_service, "spawn_bridge", fake_spawn)

    result = bridge_service.restart_bridge(login=True, headed=True)
    assert events == [("stop", 424242), ("spawn", True, True)]
    assert result["was_running"] is True
    assert result["started"] is True
    assert result["already_running"] is False
    assert result["pid"] == 777


def test_bridge_dialogs_requires_admin_role(tmp_path, monkeypatch):
    _isolate_bridge(monkeypatch, tmp_path)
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
        denied = viewer.get("/api/bridge/dialogs")
        assert denied.status_code == 403
        denied_restart = viewer.post("/api/bridge/restart", json={})
        assert denied_restart.status_code == 403
