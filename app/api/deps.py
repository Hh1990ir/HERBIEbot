"""API dependencies: database session, dashboard authentication, RBAC, CSRF."""

from __future__ import annotations

import hmac
import re
from typing import Optional

from fastapi import Depends, Header, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import (
    Principal,
    audit_event,
    check_csrf,
    resolve_session,
    user_scopes,
)
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.rate_limit import enforce_rate_limit

COOKIE_NAME = "herby_secret"
CSRF_COOKIE_NAME = "herby_csrf"
CSRF_HEADER = "X-CSRF-Token"
_MUTATION_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_GLOBAL_ADMIN_MUTATIONS = (
    "/api/broadcast",
    "/api/operations/reconcile",
    "/api/users",
    "/api/bridge/restart",
    "/api/private",
)
_GROUP_PATH_RE = re.compile(r"^/api/groups/([^/]+)")


async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session


def is_valid_secret(value: Optional[str]) -> bool:
    return (
        bool(value)
        and bool(settings.DASHBOARD_SECRET)
        and settings.DASHBOARD_SECRET != "change-me"
        and hmac.compare_digest(str(value), str(settings.DASHBOARD_SECRET))
    )


def legacy_principal() -> Principal:
    return Principal(
        user_id=None,
        username="legacy-secret",
        role="owner",
        group_ids=None,
        legacy=True,
        auth_method="legacy_secret",
    )


async def optional_principal(request: Request, db: AsyncSession) -> Optional[Principal]:
    """Resolve the caller from a hashed DB session or legacy shared secret."""

    if getattr(request.state, "principal", None) is not None:
        return request.state.principal

    token = request.cookies.get(settings.DASHBOARD_SESSION_COOKIE)
    if token:
        resolved = await resolve_session(db, token)
        if resolved is not None:
            user = resolved["user"]
            scopes = await user_scopes(db, user.id)
            principal = Principal(
                user_id=user.id,
                username=user.username,
                role=user.role,
                group_ids=None if user.role in ("owner", "admin") else scopes,
                csrf_token_hash=resolved["csrf_token_hash"],
                session_id=resolved["session"].id,
                auth_method="session",
            )
            request.state.principal = principal
            return principal

    if settings.DASHBOARD_LEGACY_AUTH_ENABLED:
        provided = (
            request.headers.get("X-Dashboard-Secret")
            or request.query_params.get("secret")
            or request.cookies.get(COOKIE_NAME)
        )
        if is_valid_secret(provided):
            principal = legacy_principal()
            request.state.principal = principal
            return principal
    return None


async def verify_dashboard_secret(
    request: Request,
    db: AsyncSession = Depends(get_db),
    x_dashboard_secret: Optional[str] = Header(None),
    secret: Optional[str] = Query(None),
) -> Principal:
    """Authenticate + authorize dashboard API calls.

    * Legacy shared-secret cookie/header/query works only while
      ``DASHBOARD_LEGACY_AUTH_ENABLED`` is true; it carries a full owner
      principal for transition compatibility.
    * Session users are backed by hashed DB sessions; state-changing requests
      require ``X-CSRF-Token`` and a writable role, plus group scoping.
    """

    principal = await optional_principal(request, db)
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid dashboard credentials",
        )

    method = request.method.upper()
    is_mutation = method in _MUTATION_METHODS
    path = request.url.path

    if is_mutation:
        if not principal.can_write:
            await audit_event(
                db, "auth.permission_denied", actor=principal, status="blocked",
                detail={"path": path, "method": method, "role": principal.role},
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="نقش کاربری شما فقط اجازه مشاهده دارد.",
            )
        if not principal.legacy:
            provided_csrf = request.headers.get(CSRF_HEADER)
            if not check_csrf(principal.csrf_token_hash, provided_csrf):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="CSRF token missing or invalid",
                )
        await enforce_rate_limit(
            f"mutation:{principal.user_id or principal.username}",
            settings.RATE_LIMIT_MUTATION_PER_MINUTE,
            60,
            db=db,
        )

    group_match = _GROUP_PATH_RE.match(path)
    if group_match:
        group_id = group_match.group(1)
        if not principal.can_access_group(group_id):
            await audit_event(
                db, "auth.group_scope_denied", actor=principal, group_id=group_id,
                status="blocked", detail={"path": path, "method": method},
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="دسترسی شما به این گروه محدود شده است.",
            )
        if is_mutation and not principal.can_write_group(group_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="اجازه تغییر در این گروه را ندارید.",
            )
    elif is_mutation:
        if path == "/api/groups" or any(path.startswith(prefix) for prefix in _GLOBAL_ADMIN_MUTATIONS):
            if not principal.can_manage_global:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="این عملیات فقط برای مدیر/مالک سامانه مجاز است.",
                )

    return principal


async def require_owner(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> Principal:
    principal = await optional_principal(request, db)
    if principal is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid dashboard credentials")
    if not principal.can_manage_users:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="مدیریت کاربران فقط برای مالک سامانه مجاز است.",
        )
    return principal


def get_principal(request: Request) -> Principal:
    principal = getattr(request.state, "principal", None)
    if principal is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid dashboard credentials")
    return principal
