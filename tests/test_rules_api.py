"""Dashboard API tests for rules management and operation reconciliation."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.bot.services import eitaa_bridge as bridge_service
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
            "chat_id": f"@rules_api_{uuid.uuid4().hex[:10]}",
            "title": "گروه آزمایشی قوانین",
            "bot_is_admin": True,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


def test_rules_api_flow_and_result_reconciliation():
    with TestClient(app) as client:
        _login(client)
        group_id = _new_group(client)
        try:
            initial = client.get(f"/api/groups/{group_id}/rules")
            assert initial.status_code == 200, initial.text
            assert initial.json()["rule"]["exists"] is False

            saved = client.put(
                f"/api/groups/{group_id}/rules",
                json={"content": "۱. احترام به همه اعضا\n۲. تبلیغات ممنوع"},
            )
            assert saved.status_code == 200, saved.text
            body = saved.json()
            assert body["bio_modified"] is False
            assert body["auto_pinned"] is False
            assert body["rule"]["version"] == 1
            assert "تبلیغات ممنوع" in body["rule"]["content"]

            # Config is preserved and no edit_about action is created.
            cfg = client.get(f"/api/groups/{group_id}/config").json()
            assert "edit_about" not in str(cfg)

            sent = client.post(f"/api/groups/{group_id}/rules/send", json={"resend": False})
            assert sent.status_code == 200, sent.text
            sent_body = sent.json()
            assert sent_body["queued"] == 1
            assert sent_body["delivery_verified"] is False
            assert len(sent_body["parts"]) == 1
            outbox_id = sent_body["parts"][0]["outbox_id"]

            ops = client.get(
                "/api/operations", params={"group_id": group_id, "feature": "rules"}
            )
            assert ops.status_code == 200
            pending = [
                op for op in ops.json()["operations"] if op["action"] == "rules.send"
            ]
            assert pending and pending[0]["status"] == "pending"

            # Rule is still pending delivery, not marked sent.
            current = client.get(f"/api/groups/{group_id}/rules").json()["rule"]
            assert current["status"] == "pending"
            assert current["message_id"] is None

            # Simulate bridge success result and reconcile via API.
            for item in bridge_service.read_outbox_items():
                if item.get("group_id") == group_id:
                    bridge_service.remove_outbox_item(item)
            assert bridge_service.write_outbox_result(
                {
                    "id": outbox_id,
                    "kind": "send",
                    "group_id": group_id,
                    "ok": True,
                    "mid": 777,
                }
            )
            reconciled = client.post("/api/operations/reconcile")
            assert reconciled.status_code == 200, reconciled.text
            assert reconciled.json()["reconciled"]["success"] >= 1

            done = client.get(f"/api/groups/{group_id}/rules").json()
            assert done["rule"]["status"] == "sent"
            assert done["rule"]["message_id"] == "777"
            ops_after = client.get(
                "/api/operations",
                params={"group_id": group_id, "feature": "rules", "status": "success"},
            ).json()["operations"]
            assert any(op["action"] == "rules.send" for op in ops_after)

            ref = client.post(
                f"/api/groups/{group_id}/rules/reference",
                json={"message_id": "888", "message_link": "https://eitaa.com/g/888"},
            )
            assert ref.status_code == 200, ref.text
            assert ref.json()["rule"]["message_id"] == "888"

            bad_ref = client.post(
                f"/api/groups/{group_id}/rules/reference",
                json={"message_link": "ftp://bad"},
            )
            assert bad_ref.status_code == 400

            history = client.get(f"/api/groups/{group_id}/rules/history").json()["history"]
            changes = [row["change"] for row in history]
            assert "save" in changes and "reference" in changes and "delivered" in changes

            more = client.post(
                f"/api/groups/{group_id}/rules/send", json={"resend": True}
            )
            assert more.status_code == 200
            assert more.json()["queued"] == 1
        finally:
            for item in bridge_service.read_outbox_items():
                if item.get("group_id") == group_id:
                    bridge_service.remove_outbox_item(item)
            client.delete(f"/api/groups/{group_id}")
