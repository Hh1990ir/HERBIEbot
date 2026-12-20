"""Statistics API endpoints."""

from __future__ import annotations

from typing import List

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.api.deps import get_db, verify_dashboard_secret
from app.models.stats import GroupStat
from app.schemas.stats import GroupStatRead

router = APIRouter()


@router.get(
    "",
    response_model=List[GroupStatRead],
    dependencies=[Depends(verify_dashboard_secret)],
)
async def list_stats(
    db: AsyncSession = Depends(get_db),
    group_id: str | None = Query(None),
    limit: int = Query(30, ge=1, le=100),
):
    stmt = select(GroupStat).order_by(GroupStat.date.desc()).limit(limit)
    if group_id:
        stmt = stmt.where(GroupStat.group_id == group_id)
    result = await db.execute(stmt)
    return list(result.scalars().all())