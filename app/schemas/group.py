"""Group schemas."""

from datetime import datetime
from typing import Any, Dict, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.security import HerbyRole


class GroupBase(BaseModel):
    telegram_id: str
    title: str
    username: Optional[str] = None
    type: str = "supergroup"
    member_count: Optional[int] = None
    admin_count: Optional[int] = None


class GroupCreate(GroupBase):
    pass


class GroupUpdate(BaseModel):
    telegram_id: Optional[str] = None
    title: Optional[str] = None
    username: Optional[str] = None
    is_active: Optional[bool] = None


class GroupRead(GroupBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    bot_is_admin: bool
    is_active: bool
    created_at: datetime


class GroupConfigBase(BaseModel):
    locks: Dict[str, Any] = Field(default_factory=dict)
    anti_spam: Dict[str, Any] = Field(default_factory=dict)
    anti_link: Dict[str, Any] = Field(default_factory=dict)
    welcome: Dict[str, Any] = Field(default_factory=dict)
    goodbye: Dict[str, Any] = Field(default_factory=dict)
    ai_config: Dict[str, Any] = Field(default_factory=dict)
    reputation_enabled: bool = True


class GroupConfigUpdate(BaseModel):
    locks: Optional[Dict[str, bool]] = None
    anti_spam: Optional[Dict[str, Any]] = None
    anti_link: Optional[Dict[str, Any]] = None
    welcome: Optional[Dict[str, Any]] = None
    goodbye: Optional[Dict[str, Any]] = None
    ai_config: Optional[Dict[str, Any]] = None
    reputation_enabled: Optional[bool] = None


class GroupConfigRead(GroupConfigBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    group_id: UUID


class LockToggle(BaseModel):
    lock: str
    enabled: bool