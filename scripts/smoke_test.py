r"""Live smoke test for a running Herby server.

Usage:
    .\.venv\Scripts\python.exe scripts\smoke_test.py
    .\.venv\Scripts\python.exe scripts\smoke_test.py --ai
    .\.venv\Scripts\python.exe scripts\smoke_test.py --test-send

The script logs into the dashboard, creates a temporary group (which it
removes afterwards), runs a lock command through /api/chat and optionally
asks Ollama a question.  It never broadcasts to real groups.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--secret", default=os.getenv("DASHBOARD_SECRET", ""))
    parser.add_argument("--ai", action="store_true", help="Also test free Ollama chat")
    parser.add_argument("--test-send", action="store_true", help="Also call the Eitaa test-send endpoint")
    args = parser.parse_args()

    if not args.secret:
        print("DASHBOARD_SECRET is empty")
        return 1

    base = args.base_url.rstrip("/")
    ok = True

    def check(name: str, condition: bool, extra: str = "") -> None:
        nonlocal ok
        mark = "OK " if condition else "FAIL"
        print(f"[{mark}] {name}" + (f" — {extra}" if extra else ""))
        if not condition:
            ok = False

    with httpx.Client(base_url=base, timeout=200.0, follow_redirects=False) as client:
        r = client.get("/health")
        check("GET /health", r.status_code == 200, r.text.strip())

        r = client.get("/dashboard")
        check("GET /dashboard (login page)", r.status_code == 200 and "ورود به داشبورد" in r.text)

        r = client.post("/dashboard/login", data={"secret": args.secret})
        check("POST /dashboard/login", r.status_code == 303 and "herby_secret" in r.cookies)

        r = client.get("/dashboard")
        check("GET /dashboard (logged in)", r.status_code == 200 and "چت با هربی" in r.text)

        r = client.get("/api/ollama/status")
        data = r.json() if r.status_code == 200 else {}
        check(
            "GET /api/ollama/status",
            r.status_code == 200,
            f"enabled={data.get('enabled')} model={data.get('model')} available={data.get('available')}",
        )

        group_id = None
        try:
            chat_id = f"@herby_smoke_{uuid.uuid4().hex[:8]}"
            r = client.post(
                "/api/groups",
                json={"chat_id": chat_id, "title": "گروه تست اسموک", "bot_is_admin": True},
            )
            check("POST /api/groups", r.status_code == 200, r.text[:200])
            if r.status_code == 200:
                group_id = r.json()["id"]

                r = client.post(
                    "/api/chat",
                    json={"message": "لینک‌ها را قفل کن", "group_id": group_id},
                )
                payload = r.json() if r.status_code == 200 else {}
                check(
                    "POST /api/chat (lock command)",
                    r.status_code == 200
                    and payload.get("intent") == "lock_links"
                    and payload.get("applied") is True,
                    f"intent={payload.get('intent')} applied={payload.get('applied')}",
                )

                r = client.get(f"/api/groups/{group_id}/config")
                locks = r.json().get("locks", {}) if r.status_code == 200 else {}
                check("GET config (links locked)", locks.get("links") is True, str(locks))

                r = client.post(
                    f"/api/groups/{group_id}/filters",
                    json={"pattern": "تبلیغات", "pattern_type": "word", "action": "warn"},
                )
                filter_id = r.json().get("id") if r.status_code == 200 else None
                check("POST filter", r.status_code == 200 and bool(filter_id))
                if filter_id:
                    r = client.delete(f"/api/groups/{group_id}/filters/{filter_id}")
                    check("DELETE filter", r.status_code == 200)

                r = client.get(f"/dashboard/groups/{group_id}")
                check(
                    "GET /dashboard/groups/{id}",
                    r.status_code == 200 and "مدیریت گروه" in r.text,
                )

                if args.test_send:
                    r = client.post(f"/api/groups/{group_id}/test", json={})
                    data = r.json() if r.status_code == 200 else {}
                    print(
                        "  test-send result:",
                        "ok=" + str(data.get("ok")),
                        "description=" + str(data.get("description")),
                    )

            if args.ai:
                r = client.post(
                    "/api/chat",
                    json={"message": "سلام هربی، خودت را در دو جمله معرفی کن."},
                )
                payload = r.json() if r.status_code == 200 else {}
                reply = payload.get("reply", "")
                check(
                    "POST /api/chat (Ollama)",
                    r.status_code == 200 and bool(reply) and "Ollama" not in reply,
                    reply[:160].replace("\n", " "),
                )
        finally:
            if group_id:
                r = client.delete(f"/api/groups/{group_id}")
                check("DELETE temp group", r.status_code == 200)

        r = client.get("/dashboard/logout")
        check("GET /dashboard/logout", r.status_code == 303)

    print("\nRESULT:", "ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
