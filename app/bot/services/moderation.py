"""Moderation action service (warn, mute, ban)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from aiogram import Bot
from aiogram.types import ChatPermissions

from app.core.database import AsyncSessionLocal
from app.models.member import Member
from app.models.moderation import Ban, ModerationLog

from sqlalchemy import select


class ModerationService:
    def __init__(self, bot: Bot) -> None:
        self.bot = bot

    async def log(
        self,
        session,
        group_id: str,
        actor_user_id: str,
        action: str,
        target_user_id: Optional[str] = None,
        target_message_id: Optional[int] = None,
        reason: Optional[str] = None,
        duration_minutes: Optional[int] = None,
    ) -> ModerationLog:
        expires_at = None
        if duration_minutes:
            expires_at = datetime.now(timezone.utc) + timedelta(
                minutes=duration_minutes
            )
        log = ModerationLog(
            group_id=group_id,
            actor_user_id=actor_user_id,
            target_user_id=target_user_id,
            target_message_id=target_message_id,
            action=action,
            reason=reason,
            duration_minutes=duration_minutes,
            expires_at=expires_at,
        )
        session.add(log)
        await session.commit()
        return log

    async def warn(
        self,
        session,
        group_id: str,
        actor_user_id: str,
        target_user_id: str,
        reason: Optional[str] = None,
    ) -> Member:
        member = (
            await session.execute(
                select(Member).where(
                    Member.group_id == group_id, Member.user_id == target_user_id
                )
            )
        ).scalar_one_or_none()
        if not member:
            raise ValueError("Member not found")
        member.warning_count += 1
        await self.log(
            session,
            group_id,
            actor_user_id,
            "warn",
            target_user_id=target_user_id,
            reason=reason,
        )
        await session.commit()
        return member

    async def mute(
        self,
        session,
        group_id: str,
        actor_user_id: str,
        target_user_id: str,
        duration_minutes: int,
        reason: Optional[str] = None,
        until_date: Optional[datetime] = None,
    ) -> None:
        until = until_date or (
            datetime.now(timezone.utc) + timedelta(minutes=duration_minutes)
        )
        member = (
            await session.execute(
                select(Member).where(
                    Member.group_id == group_id, Member.user_id == target_user_id
                )
            )
        ).scalar_one_or_none()
        if member:
            member.is_restricted = True
            member.restriction_until = until
        await self.log(
            session,
            group_id,
            actor_user_id,
            "mute",
            target_user_id=target_user_id,
            reason=reason,
            duration_minutes=duration_minutes,
            expires_at=until,
        )
        await session.commit()
        try:
            await self.bot.restrict_chat_member(
                chat_id=int(group_id),
                user_id=int(target_user_id),
                permissions=ChatPermissions(can_send_messages=False),
                until_date=until,
            )
        except Exception as exc:
            raise RuntimeError(f"Telegram API mute failed: {exc}")

    async def ban(
        self,
        session,
        group_id: str,
        actor_user_id: str,
        target_user_id: str,
        reason: Optional[str] = None,
        until_date: Optional[datetime] = None,
    ) -> Ban:
        ban = Ban(
            group_id=group_id,
            user_id=target_user_id,
            banned_by=actor_user_id,
            reason=reason,
            banned_at=datetime.now(timezone.utc),
            unbanned_at=None,
        )
        session.add(ban)
        member = (
            await session.execute(
                select(Member).where(
                    Member.group_id == group_id, Member.user_id == target_user_id
                )
            )
        ).scalar_one_or_none()
        if member:
            member.status = "banned"
            member.is_restricted = True
            member.restriction_until = until_date
        await self.log(
            session,
            group_id,
            actor_user_id,
            "ban",
            target_user_id=target_user_id,
            reason=reason,
        )
        await session.commit()
        try:
            await self.bot.ban_chat_member(
                chat_id=int(group_id),
                user_id=int(target_user_id),
                until_date=until_date,
            )
        except Exception as exc:
            raise RuntimeError(f"Telegram API ban failed: {exc}")
        return ban