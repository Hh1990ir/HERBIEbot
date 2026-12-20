"""Custom command and auto-reply schemas."""

from typing import Any, Dict, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CustomCommandBase(BaseModel):
    command: str
    response: str
    response_type: str = "text"
    media_file_id: Optional[str] = None
    min_role: str = "REGULAR_MEMBER"
    aliases: Dict[str, Any] = Field(default_factory=dict)


class CustomCommandCreate(CustomCommandBase):
    pass


class CustomCommandUpdate(BaseModel):
    response: Optional[str] = None
    min_role: Optional[str] = None
    is_enabled: Optional[bool] = None


class CustomCommandRead(CustomCommandBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    group_id: UUID


class AutoReplyBase(BaseModel):
    trigger: str
    trigger_type: str = "exact"
    response: str
    case_insensitive: bool = True
    cooldown_seconds: int = 30
    min_role: str = "REGULAR_MEMBER"
    is_enabled: bool = True


class AutoReplyCreate(AutoReplyBase):
    pass


class AutoReplyRead(AutoReplyBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    group_id: UUID