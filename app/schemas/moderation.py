"""Moderation schemas."""

from datetime import datetime
from typing import Any, Dict, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ModerationLogBase(BaseModel):
    actor_user_id: str
    target_user_id: Optional[str] = None
    target_message_id: Optional[int] = None
    action: str
    reason: Optional[str] = None
    duration_minutes: Optional[int] = None


class ModerationLogRead(ModerationLogBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    group_id: UUID
    created_at: datetime