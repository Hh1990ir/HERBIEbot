"""Group management API endpoints for the dashboard."""

from __future__ import annotations

from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.api.deps import get_db, verify_dashboard_secret
from app.models.group import Group, GroupConfig
from app.schemas.group import (
    GroupRead,
    GroupUpdate,
    GroupConfigRead,
    GroupConfigUpdate,
    LockToggle,
)
from app.schemas.base import MessageResponse

router = APIRouter()


@router.get("", response_model=List[GroupRead], dependencies=[Depends(verify_dashboard_secret)])
async def list_groups(
    db: AsyncSession = Depends(get_db),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
):
    result = await db.execute(
        select(Group).where(Group.is_active == True).offset(skip).limit(limit)  # noqa: E712
    )
    return list(result.scalars().all())


@router.get("/{group_id}", response_model=GroupRead, dependencies=[Depends(verify_dashboard_secret)])
async def get_group(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    return group


@router.patch("/{group_id}", response_model=GroupRead, dependencies=[Depends(verify_dashboard_secret)])
async def update_group(
    group_id: str,
    payload: GroupUpdate,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    data = payload.model_dump(exclude_unset=True)
    for key, value in data.items():
        setattr(group, key, value)
    await db.commit()
    await db.refresh(group)
    return group


@router.get("/{group_id}/config", response_model=GroupConfigRead, dependencies=[Depends(verify_dashboard_secret)])
async def get_config(group_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(GroupConfig).where(GroupConfig.group_id == group_id)
    )
    config = result.scalar_one_or_none()
    if not config:
        raise HTTPException(status_code=404, detail="Config not found")
    return config


@router.patch("/{group_id}/config", response_model=GroupConfigRead, dependencies=[Depends(verify_dashboard_secret)])
async def update_config(
    group_id: str,
    payload: GroupConfigUpdate,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(GroupConfig).where(GroupConfig.group_id == group_id)
    )
    config = result.scalar_one_or_none()
    if not config:
        raise HTTPException(status_code=404, detail="Config not found")
    data = payload.model_dump(exclude_unset=True)
    for key, value in data.items():
        setattr(config, key, value)
    await db.commit()
    await db.refresh(config)
    return config


@router.post("/{group_id}/lock", response_model=MessageResponse, dependencies=[Depends(verify_dashboard_secret)])
async def toggle_lock(
    group_id: str,
    payload: LockToggle,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(GroupConfig).where(GroupConfig.group_id == group_id)
    )
    config = result.scalar_one_or_none()
    if not config:
        raise HTTPException(status_code=404, detail="Config not found")
    locks = dict(config.locks)
    locks[payload.lock] = payload.enabled
    config.locks = locks
    await db.commit()
    return MessageResponse(message=f"Lock {payload.lock} set to {payload.enabled}")


@router.delete("/{group_id}", response_model=MessageResponse, dependencies=[Depends(verify_dashboard_secret)])
async def delete_group(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    await db.delete(group)
    await db.commit()
    return MessageResponse(message="Group removed")