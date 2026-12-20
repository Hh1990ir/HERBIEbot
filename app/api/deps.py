"""API dependencies: database session and dashboard authentication."""

from __future__ import annotations

from typing import Optional

from fastapi import Header, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal

COOKIE_NAME = "herby_secret"


async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session


def is_valid_secret(value: Optional[str]) -> bool:
    return bool(value) and bool(settings.DASHBOARD_SECRET) and value == settings.DASHBOARD_SECRET


async def verify_dashboard_secret(
    request: Request,
    x_dashboard_secret: Optional[str] = Header(None),
    secret: Optional[str] = Query(None),
) -> bool:
    """Authorize dashboard API calls.

    Browsers use the HttpOnly-ish cookie set by the login page, while curl /
    scripts can send ``X-Dashboard-Secret`` or ``?secret=...``.
    """

    if settings.DASHBOARD_SECRET == "change-me":
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="DASHBOARD_SECRET not configured",
        )

    provided = x_dashboard_secret or secret or request.cookies.get(COOKIE_NAME)
    if not is_valid_secret(provided):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid dashboard secret",
        )
    return True
