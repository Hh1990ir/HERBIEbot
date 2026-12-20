"""Statistics schemas."""

from datetime import datetime
from typing import Any, Dict, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class GroupStatRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    group_id: UUID
    date: datetime
    messages_count: int
    active_users: int
    new_members: int
    departures: int
    moderation_events: int
    spam_detections: int
    warnings: int
    mutes: int
    bans: int
    ai_responses: int