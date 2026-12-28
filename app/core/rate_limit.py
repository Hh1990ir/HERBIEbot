"""Portable fixed-window rate limiting.

Keyed by a SHA-256 of scope + actor/group/IP; raw identifiers are never stored.
Uses the additive ``rate_limit_windows`` table when a DB session is supplied and
an in-memory bounded fallback otherwise; failures in the limiter never crash a
request (fail-open but logged).
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

logger = logging.getLogger("herby.rate_limit")

_MEMORY_LOCK = threading.Lock()
_MEMORY: "OrderedDict[Tuple[str, int], Tuple[int, float]]" = OrderedDict()
_MEMORY_MAX_KEYS = 5000


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _memory_hit(key_hash: str, window: int, limit: int) -> Tuple[bool, int]:
    now = time.time()
    bucket = int(now // window)
    with _MEMORY_LOCK:
        _MEMORY[(key_hash, bucket)] = (_MEMORY.get((key_hash, bucket), (0, now))[0] + 1, now)
        count = _MEMORY[(key_hash, bucket)][0]
        while len(_MEMORY) > _MEMORY_MAX_KEYS:
            _MEMORY.popitem(last=False)
    retry = max(1, int((bucket + 1) * window - now))
    return count <= limit, retry


async def check_rate_limit(
    key: str,
    limit: int,
    window_seconds: int = 60,
    *,
    db: Optional[AsyncSession] = None,
) -> Tuple[bool, int]:
    """Return ``(allowed, retry_after_seconds)`` for one hit on ``key``."""

    if not settings.RATE_LIMIT_ENABLED or limit <= 0:
        return True, 0
    window = max(1, int(window_seconds))
    key_hash = _key_hash(key)
    if db is not None:
        from app.models.auth import RateLimitWindow

        now = datetime.now(timezone.utc)
        bucket_ts = int(time.time() // window) * window
        window_start = datetime.fromtimestamp(bucket_ts, tz=timezone.utc)
        expires_at = window_start + timedelta(seconds=window)
        try:
            row = (
                await db.execute(
                    select(RateLimitWindow).where(
                        RateLimitWindow.key_hash == key_hash,
                        RateLimitWindow.window_start == window_start,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                row = RateLimitWindow(
                    key_hash=key_hash,
                    window_start=window_start,
                    count=1,
                    expires_at=expires_at,
                )
                db.add(row)
            else:
                row.count = int(row.count or 0) + 1
            await db.commit()
            retry = max(1, int(expires_at.timestamp() - now.timestamp()))
            return int(row.count) <= limit, retry
        except Exception as exc:  # pragma: no cover - race/fallback guard
            logger.debug("DB rate limiter fallback: %s", type(exc).__name__)
            try:
                await db.rollback()
            except Exception:
                pass
    return _memory_hit(key_hash, window, limit)


async def enforce_rate_limit(
    key: str,
    limit: int,
    window_seconds: int = 60,
    *,
    db: Optional[AsyncSession] = None,
) -> None:
    """Raise HTTP 429 with Retry-After when the limit is exceeded."""

    allowed, retry = await check_rate_limit(key, limit, window_seconds, db=db)
    if not allowed:
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="تعداد درخواست‌ها بیش از حد مجاز است؛ کمی بعد دوباره تلاش کن.",
            headers={"Retry-After": str(retry)},
        )


async def cleanup_rate_limits(db: AsyncSession, *, now: Optional[datetime] = None) -> int:
    from sqlalchemy import delete

    from app.models.auth import RateLimitWindow

    cutoff = now or datetime.now(timezone.utc)
    result = await db.execute(delete(RateLimitWindow).where(RateLimitWindow.expires_at < cutoff))
    await db.commit()
    return int(result.rowcount or 0)
