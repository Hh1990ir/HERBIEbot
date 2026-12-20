"""Member reputation service."""

from __future__ import annotations

from typing import Optional

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.member import Member


class ReputationService:
    async def add_points(
        self,
        session,
        group_id: str,
        user_id: str,
        points: int,
        reason: Optional[str] = None,
    ) -> Member:
        member = (
            await session.execute(
                select(Member).where(
                    Member.group_id == group_id, Member.user_id == user_id
                )
            )
        ).scalar_one_or_none()
        if not member:
            raise ValueError("Member not found")
        member.reputation_score += points
        await session.commit()
        return member

    async def remove_points(
        self,
        session,
        group_id: str,
        user_id: str,
        points: int,
        reason: Optional[str] = None,
    ) -> Member:
        return await self.add_points(session, group_id, user_id, -abs(points), reason)

    async def leaderboard(
        self, session, group_id: str, limit: int = 10
    ) -> list[Member]:
        result = await session.execute(
            select(Member)
            .where(Member.group_id == group_id)
            .order_by(Member.reputation_score.desc())
            .limit(limit)
        )
        return list(result.scalars().all())