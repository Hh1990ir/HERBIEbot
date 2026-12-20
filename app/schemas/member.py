"""Member schemas."""

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class MemberBase(BaseModel):
    user_id: str
    username: Optional[str] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    status: str = "member"
    is_telegram_admin: bool = False
    herby_role: str = "REGULAR_MEMBER"
    warning_count: int = 0
    reputation_score: int = 0


class MemberRead(MemberBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    group_id: UUID
    is_restricted: bool
    restriction_until: Optional[datetime] = None
    joined_at: Optional[datetime] = None


class MemberAction(BaseModel):
    user_id: str
    reason: Optional[str] = None
    duration_minutes: Optional[int] = None