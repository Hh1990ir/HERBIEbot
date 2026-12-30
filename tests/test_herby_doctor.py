"""Offline tests for the HERBY diagnostics engine (``app.bot.services.doctor``).

Nothing here touches the network or the live ``herby.db``: the doctor reads the
same isolated temp DB/bridge files the rest of the suite uses, and the server /
Ollama probes are either skipped (``offline=True``) or injected with a fake.
"""

from __future__ import annotations

import asyncio
import json

from app.bot.services import doctor
from app.bot.services.eitaa_bridge import write_bridge_state


def test_doctor_offline_report_structure():
    report = doctor.run_diagnostics(offline=True, include_tests=False)
    assert report["ok"] is True
    assert report["offline"] is True
    assert report["overall"] in {"ok", "warn", "fail"}
    assert isinstance(report["checks"], list) and report["checks"]
    names = [c["name"] for c in report["checks"]]
    # The core areas are always reported.
    assert any("دیتابیس" in n or "یکپارچگی" in n for n in names)
    assert any("پیوی" in n for n in names)
    assert any("پل" in n for n in names)
    # Offline skips local HTTP probes honestly.
    skipped = [c for c in report["checks"] if c["status"] == doctor.SKIP]
    assert any("سرور" in c["name"] for c in skipped)
    assert any("Ollama" in c["name"] for c in skipped)
    # Text render includes the summary and overall line.
    text = doctor.render_text(report)
    assert "HERBY Doctor" in text
    assert "نتیجهٔ کلی" in text


def test_doctor_flags_duplicate_event_keys():
    from app.core.database import AsyncSessionLocal
    from app.models.part10 import ProcessedEvent

    async def _seed() -> None:
        async with AsyncSessionLocal() as db:
            key = "doctor-dup-key-test"
            for _ in range(2):
                db.add(
                    ProcessedEvent(
                        event_key=key,
                        event_type="private_message",
                        result={"intent": "chat"},
                    )
                )
            await db.commit()

    asyncio.run(_seed())
    report = doctor.run_diagnostics(offline=True, include_tests=False)
    dup = [c for c in report["checks"] if "تکراری" in c["name"]]
    assert dup and dup[0]["status"] == doctor.WARN
    assert dup[0]["hint"]  # explains it no longer causes a 500


def test_doctor_reads_bridge_state(tmp_path, monkeypatch):
    # The suite already points the bridge state file at an isolated temp path;
    # write a live-looking state and confirm the doctor reads it honestly.
    from app.core.config import settings

    write_bridge_state(
        {
            "status": "running",
            "mode": "login",
            "updated_at": doctor._now(),
            "self": {"id": 79920367, "name": "HERBIE", "username": "HERBIE"},
            "dialogs": [{"peer_id": -1}],
            "pv_dialogs": [{"user_id": 1}, {"user_id": 2}],
            "pv_enabled": True,
            "errors": [],
        }
    )
    report = doctor.run_diagnostics(offline=True, include_tests=False)
    bridge = {c["name"]: c for c in report["checks"]}
    assert bridge["وضعیت پل"]["status"] == doctor.OK
    assert "running" in bridge["وضعیت پل"]["detail"]
    assert bridge["ورود حساب"]["status"] == doctor.OK
    assert "2 پیوی" in bridge["گفتگوها"]["detail"]


def test_doctor_server_probe_uses_injected_get():
    report = doctor.run_diagnostics(
        offline=False,
        include_tests=False,
        http_get=lambda url: {"status": "ok", "platform": "eitaa"},
    )
    server = [c for c in report["checks"] if c["name"] == "سرور برنامه"]
    assert server and server[0]["status"] == doctor.OK
    assert "eitaa" in server[0]["detail"]


def test_doctor_write_report(tmp_path):
    report = doctor.run_diagnostics(offline=True, include_tests=False, root=tmp_path)
    path = doctor.write_report(report, tmp_path)
    assert path.exists() and path.suffix == ".txt"
    js = path.with_suffix(".json")
    assert js.exists()
    data = json.loads(js.read_text(encoding="utf-8"))
    assert data["overall"] in {"ok", "warn", "fail"}


def test_doctor_cli_json_output(capsys):
    rc = doctor.main(["--offline", "--json", "--no-write"])
    assert rc in (0, 1)
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["offline"] is True
    assert "checks" in payload
