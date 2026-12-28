"""Persistent group/user memory (Part 05) with sensitive-data rejection."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services.feature_settings import get_feature_settings, update_feature_settings
from app.core.operations import record_error, record_operation
from app.models.features import GroupMemory
from app.models.group import Group, GroupConfig

MAX_CONTENT_CHARS = 500

_SENSITIVE_PATTERNS = [
    (re.compile(r"(?i)\b(?:password|passwd|pwd|رمز\s*عبور|رمزعبور|رمز\s*ورود)\b"), "رمز عبور"),
    (re.compile(r"(?i)\b(?:api[_ -]?key|apikey|secret[_ -]?key|access[_ -]?token|bearer\s+[a-z0-9._-]{8,})\b"), "کلید یا توکن"),
    (re.compile(r"(?i)\b(?:sk|pk|rk)-[A-Za-z0-9_-]{12,}\b"), "کلید محرمانه"),
    (re.compile(r"\b\d{13,19}\b"), "شماره کارت بانکی"),
    (re.compile(r"(?i)\b(?:cvv2?|cvc)\s*[:=]?\s*\d{3,4}\b"), "کد امنیتی کارت"),
    (re.compile(r"(?i)\b(?:رمز\s*دوم|رمز\s*پویا|otp|کد\s*تأیید|کد\s*تایید)\b"), "کد تأیید"),
    (re.compile(r"(?i)(?:cookie|session[_-]?id)\s*[:=]"), "کوکی نشست"),
    (re.compile(r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY-----"), "کلید خصوصی"),
]


class MemoryError(ValueError):
    """Base memory error with a user-facing Persian message."""


class SensitiveMemoryError(MemoryError):
    pass


class MemoryQuotaError(MemoryError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def clean_content(value: Any) -> str:
    text = " ".join(str(value or "").split()).strip()
    return text.strip("«»\"'“”`")


def check_sensitive(text: str) -> Optional[str]:
    for pattern, label in _SENSITIVE_PATTERNS:
        if pattern.search(text or ""):
            return label
    return None


async def add_memory(
    db: AsyncSession,
    group: Group,
    *,
    content: str,
    user_id: Optional[str] = None,
    category: str = "note",
    source: str = "chat",
    actor: Optional[str] = None,
    commit: bool = True,
) -> GroupMemory:
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group.id))
    ).scalar_one_or_none()
    settings_data = get_feature_settings(config, "memory")
    if not settings_data.get("enabled", True):
        raise MemoryError("حافظه برای این گروه غیرفعال است.")
    text = clean_content(content)
    if not text:
        raise MemoryError("متن حافظه خالی است.")
    if len(text) > MAX_CONTENT_CHARS:
        raise MemoryError(f"متن حافظه طولانی است (حداکثر {MAX_CONTENT_CHARS} کاراکتر).")
    sensitive = check_sensitive(text)
    if sensitive:
        try:
            await record_error(
                db,
                source="memory",
                message=f"rejected sensitive memory: {sensitive}",
                group_id=group.id,
                context={"category": "sensitive_rejection"},
            )
            await record_operation(
                db,
                action="memory.rejected",
                group_id=group.id,
                user_id=actor or user_id,
                feature="memory",
                status="blocked",
                error_code="sensitive_data",
            )
        except Exception:
            pass
        raise SensitiveMemoryError(
            f"ذخیره نشد: این اطلاعات حساس به نظر می‌رسد ({sensitive}). هرگز رمز، توکن یا اطلاعات کارت بانکی را در حافظه ذخیره نکن."
        )

    # Isolation: same user scope (user_id or group-shared when None) + group.
    scope_filter = GroupMemory.user_id.is_(None) if user_id is None else GroupMemory.user_id == str(user_id)
    existing = (
        await db.execute(
            select(GroupMemory).where(
                GroupMemory.group_id == group.id,
                scope_filter,
                GroupMemory.is_active == True,  # noqa: E712
                func.lower(GroupMemory.content) == text.casefold(),
            )
        )
    ).scalars().first()
    if existing is not None:
        existing.category = (category or "note")[:40]
        if commit:
            await db.commit()
        else:
            await db.flush()
        return existing

    max_entries = max(1, int(settings_data.get("max_entries") or 100))
    count = (
        await db.execute(
            select(func.count())
            .select_from(GroupMemory)
            .where(
                GroupMemory.group_id == group.id,
                scope_filter,
                GroupMemory.is_active == True,  # noqa: E712
            )
        )
    ).scalar() or 0
    if int(count) >= max_entries:
        raise MemoryQuotaError(
            f"ظرفیت حافظه پر است ({max_entries} مورد). ابتدا چند مورد را حذف کن."
        )

    row = GroupMemory(
        group_id=group.id,
        user_id=str(user_id) if user_id is not None else None,
        content=text,
        category=(category or "note")[:40],
        source=(source or "chat")[:40],
        is_active=True,
    )
    db.add(row)
    try:
        await record_operation(
            db,
            action="memory.add",
            group_id=group.id,
            user_id=actor or user_id,
            feature="memory",
            status="success",
            detail={"category": row.category, "source": row.source},
        )
    except Exception:
        pass
    if commit:
        await db.commit()
        await db.refresh(row)
    else:
        await db.flush()
    return row


async def list_memories(
    db: AsyncSession,
    group_id: str,
    *,
    user_id: Optional[str] = None,
    include_shared: bool = False,
    include_inactive: bool = False,
    limit: int = 100,
) -> List[GroupMemory]:
    stmt = select(GroupMemory).where(GroupMemory.group_id == group_id)
    if not include_inactive:
        stmt = stmt.where(GroupMemory.is_active == True)  # noqa: E712
    if user_id is not None:
        if include_shared:
            stmt = stmt.where(
                (GroupMemory.user_id == str(user_id)) | GroupMemory.user_id.is_(None)
            )
        else:
            stmt = stmt.where(GroupMemory.user_id == str(user_id))
    stmt = stmt.order_by(GroupMemory.created_at.desc()).limit(max(1, min(limit, 500)))
    return list((await db.execute(stmt)).scalars().all())


async def get_memory(
    db: AsyncSession, group_id: str, memory_id: str, *, user_id: Optional[str] = None
) -> Optional[GroupMemory]:
    row = (
        await db.execute(
            select(GroupMemory).where(
                GroupMemory.id == memory_id, GroupMemory.group_id == group_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    if user_id is not None and row.user_id is not None and row.user_id != str(user_id):
        return None
    return row


async def delete_memory(
    db: AsyncSession,
    group_id: str,
    *,
    memory_id: Optional[str] = None,
    content_query: Optional[str] = None,
    user_id: Optional[str] = None,
    allow_any_scope: bool = False,
    commit: bool = True,
) -> int:
    stmt = select(GroupMemory).where(GroupMemory.group_id == group_id)
    if memory_id:
        stmt = stmt.where(GroupMemory.id == memory_id)
    elif content_query:
        stmt = stmt.where(
            func.lower(GroupMemory.content).contains(str(content_query).strip().casefold())
        )
    else:
        return 0
    if user_id is not None and not allow_any_scope:
        stmt = stmt.where(
            (GroupMemory.user_id == str(user_id)) | GroupMemory.user_id.is_(None)
        )
    rows = list((await db.execute(stmt.limit(100))).scalars().all())
    deleted = 0
    for row in rows:
        # Real physical deletion so private data is truly removed.
        await db.delete(row)
        deleted += 1
    if deleted:
        try:
            await record_operation(
                db,
                action="memory.delete",
                group_id=group_id,
                user_id=user_id,
                feature="memory",
                status="success",
                detail={"deleted": deleted, "by_id": bool(memory_id)},
            )
        except Exception:
            pass
    if commit:
        await db.commit()
    else:
        await db.flush()
    return deleted


async def clear_memories(
    db: AsyncSession, group_id: str, *, user_id: Optional[str] = None, include_shared: bool = False, commit: bool = True
) -> int:
    stmt = select(GroupMemory).where(GroupMemory.group_id == group_id)
    if user_id is not None:
        if include_shared:
            stmt = stmt.where(
                (GroupMemory.user_id == str(user_id)) | GroupMemory.user_id.is_(None)
            )
        else:
            stmt = stmt.where(GroupMemory.user_id == str(user_id))
    rows = list((await db.execute(stmt.limit(1000))).scalars().all())
    for row in rows:
        await db.delete(row)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return len(rows)


async def prune_memories(
    db: AsyncSession, group_id: str, retention_days: Optional[int] = None, *, commit: bool = True
) -> int:
    days = int(retention_days or 365)
    cutoff = _now() - timedelta(days=max(1, days))
    rows = list(
        (
            await db.execute(
                select(GroupMemory).where(
                    GroupMemory.group_id == group_id,
                    GroupMemory.created_at < cutoff,
                    GroupMemory.source != "dashboard",
                ).limit(500)
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        await db.delete(row)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return len(rows)


async def memory_context(
    db: AsyncSession,
    group: Group,
    user_id: Optional[str],
    *,
    limit: int = 10,
) -> Dict[str, Any]:
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group.id))
    ).scalar_one_or_none()
    settings_data = get_feature_settings(config, "memory")
    if not settings_data.get("enabled", True) or not settings_data.get("use_in_ai", True):
        return {"lines": [], "personality": settings_data.get("personality") or "friendly"}
    rows = await list_memories(
        db, group.id, user_id=user_id, include_shared=True, limit=max(1, min(limit, 30))
    )
    lines = [f"• {row.content}" for row in rows]
    return {
        "lines": lines,
        "personality": settings_data.get("personality") or "friendly",
        "reply_style": settings_data.get("reply_style") or "friendly",
        "entries": len(rows),
    }


PERSONALITY_LABELS = {
    "friendly": "صمیمی و مهربان",
    "formal": "رسمی و مؤدب",
    "concise": "کوتاه و دقیق",
    "funny": "شوخ‌طبع اما محترم",
}


def personality_prompt(personality: str) -> str:
    return PERSONALITY_LABELS.get(str(personality or "friendly"), PERSONALITY_LABELS["friendly"])


async def update_memory_settings(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], updates: Dict[str, Any], *, commit: bool = True
) -> Dict[str, Any]:
    allowed = {"enabled", "max_entries", "use_in_ai", "retention_days", "personality", "reply_style"}
    clean = {k: v for k, v in (updates or {}).items() if k in allowed}
    if "personality" in clean and clean["personality"] not in PERSONALITY_LABELS:
        clean["personality"] = "friendly"
    if "reply_style" in clean and clean["reply_style"] not in PERSONALITY_LABELS:
        clean["reply_style"] = "friendly"
    if "max_entries" in clean:
        clean["max_entries"] = max(1, min(int(clean["max_entries"]), 500))
    result = update_feature_settings(config, "memory", clean)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return result


def memory_public(row: GroupMemory) -> Dict[str, Any]:
    return {
        "id": row.id,
        "group_id": row.group_id,
        "user_id": row.user_id,
        "content": row.content,
        "category": row.category,
        "source": row.source,
        "is_active": bool(row.is_active),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
