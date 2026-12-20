"""Invite-link service."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from uuid import uuid4

from aiogram import Bot

from app.core.database import AsyncSessionLocal
from app.models.invite import InviteLink


class InviteService:
    def __init__(self, bot: Bot) -> None:
        self.bot = bot

    async def create_link(
        self,
        session,
        group_id: str,
        creator_user_id: str,
        expire_minutes: Optional[int] = None,
        member_limit: Optional[int] = None,
        request_required: bool = False,
    ) -> InviteLink:
        expires_at = None
        if expire_minutes:
            expires_at = datetime.now(timezone.utc) + timedelta(
                minutes=expire_minutes
            )
        link = await self.bot.create_chat_invite_link(
            chat_id=int(group_id),
            expire_date=expires_at,
            member_limit=member_limit,
            creates_join_request=request_required,
        )
        record = InviteLink(
            id=str(uuid4()),
            group_id=group_id,
            invite_link=link.invite_link,
            creator_user_id=creator_user_id,
            expires_at=expires_at,
            member_limit=member_limit,
            request_required=request_required,
        )
        session.add(record)
        await session.commit()
        return record

    async def revoke_link(
        self, session, group_id: str, invite_link: str
    ) -> Optional[InviteLink]:
        from sqlalchemy import select

        record = (
            await session.execute(
                select(InviteLink).where(
                    InviteLink.group_id == group_id,
                    InviteLink.invite_link == invite_link,
                )
            )
        ).scalar_one_or_none()
        if not record:
            return None
        try:
            await self.bot.revoke_chat_invite_link(
                chat_id=int(group_id), invite_link=invite_link
            )
        except Exception:
            pass
        record.revoked_at = datetime.now(timezone.utc)
        await session.commit()
        return record