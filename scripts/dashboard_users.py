"""CLI for bootstrapping and managing dashboard users (DB-backed RBAC).

Usage (from repo root, with local .env / DATABASE_URL loaded):

  python scripts/dashboard_users.py create owner 'Hh' --role owner
  python scripts/dashboard_users.py list
  python scripts/dashboard_users.py set-password owner '123456'
  python scripts/dashboard_users.py set-role owner admin
  python scripts/dashboard_users.py delete owner
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from sqlalchemy import select

from app.core.auth import (
    authenticate_user,
    create_session,
    create_user,
    list_users,
    update_user,
)
from app.core.database import AsyncSessionLocal
from app.models.auth import DashboardUser


async def _run(args: argparse.Namespace) -> int:
    async with AsyncSessionLocal() as db:
        if args.cmd == "create":
            result = await create_user(
                db,
                username=args.username,
                password=args.password,
                role=args.role,
                email=args.email,
                group_ids=args.group,
                commit=True,
            )
        elif args.cmd == "list":
            result = {"ok": True, "users": await list_users(db)}
        elif args.cmd == "set-password":
            user = (
                await db.execute(select(DashboardUser).where(DashboardUser.username == args.username))
            ).scalar_one_or_none()
            if user is None:
                result = {"ok": False, "error": "user_not_found"}
            else:
                result = await update_user(db, user.id, password=args.password, commit=True)
        elif args.cmd == "set-role":
            user = (
                await db.execute(select(DashboardUser).where(DashboardUser.username == args.username))
            ).scalar_one_or_none()
            if user is None:
                result = {"ok": False, "error": "user_not_found"}
            else:
                result = await update_user(db, user.id, role=args.role, commit=True)
        elif args.cmd == "delete":
            user = (
                await db.execute(select(DashboardUser).where(DashboardUser.username == args.username))
            ).scalar_one_or_none()
            if user is None:
                result = {"ok": False, "error": "user_not_found"}
            else:
                result = await update_user(db, user.id, is_active=False, commit=True)
        elif args.cmd == "login-test":
            check = await authenticate_user(db, args.username, args.password)
            if not check.get("ok"):
                result = {"ok": False, "error": check.get("error")}
            else:
                sess = await create_session(db, check["user"])
                result = {"ok": True, "csrf_token": sess["csrf_token"], "session_created": True}
        else:  # pragma: no cover
            result = {"ok": False, "error": "unknown_command"}
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result.get("ok") else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage Herby dashboard users")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_create = sub.add_parser("create")
    p_create.add_argument("username")
    p_create.add_argument("password")
    p_create.add_argument("--role", default="viewer", choices=["owner", "admin", "operator", "viewer"])
    p_create.add_argument("--email", default=None)
    p_create.add_argument("--group", action="append", default=[])

    sub.add_parser("list")

    for name in ("set-password", "set-role", "delete"):
        p = sub.add_parser(name)
        p.add_argument("username")
        if name == "set-password":
            p.add_argument("password")
        if name == "set-role":
            p.add_argument("role", choices=["owner", "admin", "operator", "viewer"])

    p_login = sub.add_parser("login-test")
    p_login.add_argument("username")
    p_login.add_argument("password")

    args = parser.parse_args()
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
