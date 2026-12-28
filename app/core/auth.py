"""Dashboard authentication, sessions, RBAC and audit helpers.

Passwords use stdlib ``hashlib.scrypt`` with per-password random salts; session
and CSRF tokens are random 256-bit values stored only as SHA-256 hashes.  No
plaintext password or token is ever persisted or logged.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

logger = logging.getLogger("herby.auth")

ROLE_RANK = {"viewer": 1, "operator": 2, "admin": 3, "owner": 4}
VALID_ROLES = tuple(sorted(ROLE_RANK, key=ROLE_RANK.get))
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{3,64}$")
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _hash_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("رمز عبور باید حداقل ۸ کاراکتر باشد.")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return (
        f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}$"
        f"{salt.hex()}${digest.hex()}"
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, digest_hex = str(encoded or "").split("$")
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.scrypt(
            (password or "").encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def hash_token(token: str) -> str:
    return _hash_sha256(token)


def hash_ip(value: Optional[str]) -> Optional[str]:
    return _hash_sha256(value) if value else None


@dataclass
class Principal:
    """Resolved dashboard caller (legacy shared-secret or DB session user)."""

    user_id: Optional[str]
    username: str
    role: str = "viewer"
    group_ids: Optional[Set[str]] = None  # None means all groups
    csrf_token_hash: Optional[str] = field(default=None, repr=False)
    legacy: bool = False
    session_id: Optional[str] = None
    auth_method: str = "session"

    @property
    def rank(self) -> int:
        return ROLE_RANK.get(self.role, 0)

    def has_role(self, minimum: str) -> bool:
        return self.rank >= ROLE_RANK.get(minimum, 99)

    @property
    def can_write(self) -> bool:
        return self.has_role("operator")

    @property
    def can_manage_users(self) -> bool:
        return self.role == "owner"

    @property
    def can_manage_global(self) -> bool:
        return self.has_role("admin")

    def can_access_group(self, group_id: str) -> bool:
        if self.has_role("admin"):
            return True
        if self.group_ids is None:
            return True
        return str(group_id) in self.group_ids

    def can_write_group(self, group_id: str) -> bool:
        return self.can_write and self.can_access_group(group_id)

    def public_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "role": self.role,
            "group_ids": sorted(self.group_ids) if self.group_ids is not None else None,
            "legacy": self.legacy,
            "auth_method": self.auth_method,
            "can_write": self.can_write,
            "can_manage_users": self.can_manage_users,
        }


async def audit_event(
    db: AsyncSession,
    action: str,
    *,
    actor: Optional[Principal] = None,
    group_id: Optional[str] = None,
    status: str = "success",
    detail: Optional[Dict[str, Any]] = None,
    source: str = "dashboard",
    feature: str = "auth",
) -> None:
    """Record an auth/RBAC audit row (sanitized; never stores secrets)."""

    from app.core.operations import record_operation

    safe_detail = dict(detail or {})
    safe_detail.pop("password", None)
    safe_detail.pop("token", None)
    safe_detail.pop("secret", None)
    await record_operation(
        db,
        action=action,
        group_id=group_id,
        user_id=(actor.user_id or actor.username) if actor is not None else None,
        source=source,
        platform="dashboard",
        feature=feature,
        operation=action,
        status=status,
        detail=safe_detail,
        commit=False,
    )


async def list_users(db: AsyncSession) -> List[Dict[str, Any]]:
    from app.models.auth import DashboardUser, DashboardUserGroup

    users = (await db.execute(select(DashboardUser).order_by(DashboardUser.username))).scalars().all()
    rows = []
    for user in users:
        scopes = (
            await db.execute(
                select(DashboardUserGroup.group_id).where(DashboardUserGroup.user_id == user.id)
            )
        ).scalars().all()
        rows.append(user_public_dict(user, list(scopes)))
    return rows


def user_public_dict(user: Any, group_ids: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "role": user.role,
        "is_active": bool(user.is_active),
        "locked_until": _as_utc(user.locked_until).isoformat() if user.locked_until else None,
        "last_login_at": _as_utc(user.last_login_at).isoformat() if user.last_login_at else None,
        "group_ids": list(group_ids) if group_ids is not None else [],
        "created_at": _as_utc(user.created_at).isoformat() if user.created_at else None,
    }


async def create_user(
    db: AsyncSession,
    *,
    username: str,
    password: str,
    role: str = "viewer",
    email: Optional[str] = None,
    group_ids: Optional[Iterable[str]] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    from app.models.auth import DashboardUser, DashboardUserGroup
    from app.models.group import Group

    username = (username or "").strip()
    if not _USERNAME_RE.match(username):
        return {"ok": False, "error": "invalid_username", "message": "نام کاربری معتبر نیست (۳ تا ۶۴ کاراکتر انگلیسی/عدد/._-@)."}
    role = (role or "viewer").strip().lower()
    if role not in ROLE_RANK:
        return {"ok": False, "error": "invalid_role", "message": "نقش نامعتبر است."}
    existing = (
        await db.execute(select(DashboardUser).where(DashboardUser.username == username))
    ).scalar_one_or_none()
    if existing is not None:
        return {"ok": False, "error": "username_exists", "message": "این نام کاربری قبلاً ثبت شده است."}
    try:
        password_hash = hash_password(password)
    except ValueError as exc:
        return {"ok": False, "error": "weak_password", "message": str(exc)}

    user = DashboardUser(
        username=username,
        email=(email or "").strip() or None,
        password_hash=password_hash,
        role=role,
        is_active=True,
    )
    db.add(user)
    await db.flush()

    scope_ids: List[str] = []
    for raw in group_ids or []:
        gid = str(raw).strip()
        if not gid:
            continue
        group = await db.get(Group, gid)
        if group is None:
            await db.rollback()
            return {"ok": False, "error": "group_not_found", "message": "گروه انتخاب‌شده پیدا نشد."}
        if gid in scope_ids:
            continue
        scope_ids.append(gid)
        db.add(DashboardUserGroup(user_id=user.id, group_id=gid))
    if commit:
        await db.commit()
        await db.refresh(user)
    return {"ok": True, "user": user_public_dict(user, scope_ids)}


async def update_user(
    db: AsyncSession,
    user_id: str,
    *,
    role: Optional[str] = None,
    is_active: Optional[bool] = None,
    password: Optional[str] = None,
    email: Optional[str] = None,
    group_ids: Optional[Iterable[str]] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    from app.models.auth import DashboardSession, DashboardUser, DashboardUserGroup
    from app.models.group import Group

    user = await db.get(DashboardUser, user_id)
    if user is None:
        return {"ok": False, "error": "user_not_found", "message": "کاربر پیدا نشد."}
    if role is not None:
        role_n = role.strip().lower()
        if role_n not in ROLE_RANK:
            return {"ok": False, "error": "invalid_role", "message": "نقش نامعتبر است."}
        user.role = role_n
    if is_active is not None:
        user.is_active = bool(is_active)
        if not user.is_active:
            now = _now()
            sessions = (
                await db.execute(
                    select(DashboardSession).where(
                        DashboardSession.user_id == user.id,
                        DashboardSession.revoked_at.is_(None),
                    )
                )
            ).scalars().all()
            for session in sessions:
                session.revoked_at = now
    if password is not None:
        try:
            user.password_hash = hash_password(password)
        except ValueError as exc:
            return {"ok": False, "error": "weak_password", "message": str(exc)}
        user.failed_login_count = 0
        user.locked_until = None
        sessions = (
            await db.execute(
                select(DashboardSession).where(
                    DashboardSession.user_id == user.id,
                    DashboardSession.revoked_at.is_(None),
                )
            )
        ).scalars().all()
        for session in sessions:
            session.revoked_at = _now()
    if email is not None:
        user.email = email.strip() or None
    if group_ids is not None:
        await db.execute(delete(DashboardUserGroup).where(DashboardUserGroup.user_id == user.id))
        for raw in group_ids:
            gid = str(raw).strip()
            if not gid:
                continue
            if await db.get(Group, gid) is None:
                await db.rollback()
                return {"ok": False, "error": "group_not_found", "message": "گروه انتخاب‌شده پیدا نشد."}
            db.add(DashboardUserGroup(user_id=user.id, group_id=gid))
    if commit:
        await db.commit()
        await db.refresh(user)
    scopes = (
        await db.execute(select(DashboardUserGroup.group_id).where(DashboardUserGroup.user_id == user.id))
    ).scalars().all()
    return {"ok": True, "user": user_public_dict(user, list(scopes))}


async def authenticate_user(
    db: AsyncSession, username: str, password: str
) -> Dict[str, Any]:
    """Validate credentials with failed-login lockout.  Returns user or error."""

    from app.models.auth import DashboardUser

    username = (username or "").strip()
    if not username or not password:
        return {"ok": False, "error": "invalid_credentials"}
    user = (
        await db.execute(select(DashboardUser).where(DashboardUser.username == username))
    ).scalar_one_or_none()
    if user is None:
        # Burn comparable work to reduce username enumeration timing.
        verify_password(password, "scrypt$16384$8$1$" + "00" * 16 + "$" + "00" * 32)
        return {"ok": False, "error": "invalid_credentials"}

    now = _now()
    locked_until = _as_utc(user.locked_until)
    if locked_until and locked_until > now:
        return {"ok": False, "error": "locked", "locked_until": locked_until.isoformat()}
    if not user.is_active:
        return {"ok": False, "error": "inactive"}

    if not verify_password(password, user.password_hash):
        user.failed_login_count = int(user.failed_login_count or 0) + 1
        if user.failed_login_count >= settings.DASHBOARD_LOGIN_MAX_FAILURES:
            user.locked_until = now + timedelta(minutes=settings.DASHBOARD_LOGIN_LOCKOUT_MINUTES)
            user.failed_login_count = 0
        await db.commit()
        return {"ok": False, "error": "invalid_credentials"}

    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = now
    await db.commit()
    await db.refresh(user)
    return {"ok": True, "user": user}


async def user_scopes(db: AsyncSession, user_id: str) -> Optional[Set[str]]:
    from app.models.auth import DashboardUserGroup

    rows = (
        await db.execute(select(DashboardUserGroup.group_id).where(DashboardUserGroup.user_id == user_id))
    ).scalars().all()
    return set(rows)


async def create_session(
    db: AsyncSession,
    user: Any,
    *,
    ip: Optional[str] = None,
    user_agent: Optional[str] = None,
    ttl_hours: Optional[int] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    """Create a hashed DB session.

    ``ttl_hours`` overrides the default TTL (used for the "remember me"
    long-lived login); the value is always clamped to the configured bounds.
    """

    from app.models.auth import DashboardSession

    hours = int(ttl_hours or settings.DASHBOARD_SESSION_TTL_HOURS)
    hours = max(1, min(hours, settings.DASHBOARD_SESSION_REMEMBER_TTL_HOURS))
    token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(24)
    now = _now()
    session = DashboardSession(
        user_id=user.id,
        token_hash=hash_token(token),
        csrf_token_hash=hash_token(csrf_token),
        expires_at=now + timedelta(hours=hours),
        ip_hash=hash_ip(ip),
        user_agent_hash=hash_ip((user_agent or "")[:300] or None),
    )
    db.add(session)
    if commit:
        await db.commit()
        await db.refresh(session)
    return {
        "session": session,
        "token": token,
        "csrf_token": csrf_token,
        "csrf_token_hash": session.csrf_token_hash,
        "max_age": hours * 3600,
    }


async def resolve_session(db: AsyncSession, token: str) -> Optional[Dict[str, Any]]:
    """Return ``{"user", "session", "csrf_token_hash"}`` for an active session."""

    from app.models.auth import DashboardSession, DashboardUser

    if not token:
        return None
    session = (
        await db.execute(
            select(DashboardSession).where(DashboardSession.token_hash == hash_token(token))
        )
    ).scalar_one_or_none()
    if session is None or session.revoked_at is not None:
        return None
    expires = _as_utc(session.expires_at)
    if expires is None or expires <= _now():
        return None
    user = await db.get(DashboardUser, session.user_id)
    if user is None or not user.is_active:
        return None
    return {"user": user, "session": session, "csrf_token_hash": session.csrf_token_hash}


async def revoke_token(
    db: AsyncSession, token: str, *, commit: bool = True
) -> Optional[str]:
    from app.models.auth import DashboardSession

    if not token:
        return None
    session = (
        await db.execute(
            select(DashboardSession).where(DashboardSession.token_hash == hash_token(token))
        )
    ).scalar_one_or_none()
    if session is None:
        return None
    if session.revoked_at is None:
        session.revoked_at = _now()
        if commit:
            await db.commit()
    return session.user_id


def check_csrf(csrf_token_hash: str, provided: Optional[str]) -> bool:
    if not provided:
        return False
    return hmac.compare_digest(hash_token(provided), csrf_token_hash or "")


async def change_password(
    db: AsyncSession,
    user: Any,
    current_password: str,
    new_password: str,
    *,
    keep_session_id: Optional[str] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    """Change a dashboard user's password after verifying the current one.

    All other active sessions are revoked (the current session is kept) and
    lockout counters are reset.  No plaintext secret is ever stored or logged.
    """

    from app.models.auth import DashboardSession

    if user is None:
        return {"ok": False, "error": "user_not_found", "message": "کاربر پیدا نشد."}
    if not verify_password(current_password or "", user.password_hash):
        return {
            "ok": False,
            "error": "invalid_credentials",
            "message": "رمز عبور فعلی اشتباه است.",
        }
    try:
        user.password_hash = hash_password(new_password or "")
    except ValueError as exc:
        return {"ok": False, "error": "weak_password", "message": str(exc)}

    user.failed_login_count = 0
    user.locked_until = None
    now = _now()
    sessions = (
        await db.execute(
            select(DashboardSession).where(
                DashboardSession.user_id == user.id,
                DashboardSession.revoked_at.is_(None),
            )
        )
    ).scalars().all()
    revoked = 0
    for session in sessions:
        if keep_session_id and session.id == keep_session_id:
            continue
        session.revoked_at = now
        revoked += 1
    if commit:
        await db.commit()
    return {"ok": True, "revoked_sessions": revoked, "message": "رمز عبور با موفقیت تغییر کرد."}


def session_public_dict(session: Any, current_session_id: Optional[str] = None) -> Dict[str, Any]:
    """Safe, hash-only view of a session row (never the token itself)."""

    return {
        "id": str(session.id),
        "created_at": _as_utc(session.created_at).isoformat() if session.created_at else None,
        "expires_at": _as_utc(session.expires_at).isoformat() if session.expires_at else None,
        "is_current": bool(current_session_id and str(session.id) == str(current_session_id)),
    }


async def list_user_sessions(
    db: AsyncSession, user_id: str, *, current_session_id: Optional[str] = None
) -> List[Dict[str, Any]]:
    """Active (non-revoked, non-expired) sessions of a user, newest first."""

    from app.models.auth import DashboardSession

    rows = (
        await db.execute(
            select(DashboardSession)
            .where(
                DashboardSession.user_id == user_id,
                DashboardSession.revoked_at.is_(None),
            )
            .order_by(DashboardSession.created_at.desc())
        )
    ).scalars().all()
    now = _now()
    out: List[Dict[str, Any]] = []
    for row in rows:
        expires = _as_utc(row.expires_at)
        if expires is not None and expires <= now:
            continue
        out.append(session_public_dict(row, current_session_id))
    return out


async def revoke_all_user_sessions(
    db: AsyncSession,
    user_id: str,
    *,
    except_session_id: Optional[str] = None,
    commit: bool = True,
) -> int:
    """Revoke every active session of a user except (optionally) one; return count."""

    from app.models.auth import DashboardSession

    sessions = (
        await db.execute(
            select(DashboardSession).where(
                DashboardSession.user_id == user_id,
                DashboardSession.revoked_at.is_(None),
            )
        )
    ).scalars().all()
    now = _now()
    revoked = 0
    for session in sessions:
        if except_session_id and session.id == except_session_id:
            continue
        session.revoked_at = now
        revoked += 1
    if commit and revoked:
        await db.commit()
    return revoked


async def ensure_owner_bootstrap(db: AsyncSession) -> Optional[str]:
    """Create the initial owner from env vars if no dashboard users exist."""

    from app.models.auth import DashboardUser

    count = len((await db.execute(select(DashboardUser.id))).scalars().all())
    if count:
        return None
    username = (settings.DASHBOARD_OWNER_USERNAME or "").strip()
    password = settings.DASHBOARD_OWNER_PASSWORD or ""
    if not username or not password:
        return None
    result = await create_user(
        db, username=username, password=password, role="owner", commit=True
    )
    return username if result.get("ok") else None
