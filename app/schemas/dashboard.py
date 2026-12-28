"""Dashboard request/response schemas."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=256)
    role: Literal["owner", "admin", "operator", "viewer"] = "viewer"
    email: Optional[str] = Field(default=None, max_length=255)
    group_ids: List[str] = Field(default_factory=list)


class UserUpdateRequest(BaseModel):
    role: Optional[Literal["owner", "admin", "operator", "viewer"]] = None
    is_active: Optional[bool] = None
    password: Optional[str] = Field(default=None, min_length=8, max_length=256)
    email: Optional[str] = Field(default=None, max_length=255)
    group_ids: Optional[List[str]] = None


class ChangePasswordRequest(BaseModel):
    """Self-service password change (current session is kept, others revoked)."""

    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


class GroupCreateRequest(BaseModel):
    """Register an Eitaa group/channel with Herby.

    ``chat_id`` accepts the group invite link, an ``@username`` or a numeric
    Eitaa chat id.  Binding the group to a dialog of the signed-in Eitaa Web
    account in the bridge card is what enables real in-group reading/sending.
    """

    chat_id: str = Field(min_length=2, max_length=512)
    title: str = Field(min_length=1, max_length=255)
    username: Optional[str] = None
    member_count: Optional[int] = Field(default=None, ge=0)
    # New groups are unverified until the real Eitaa Web dialog is bound and
    # tested; never claim admin/connection state the dashboard cannot prove.
    bot_is_admin: bool = False

    @field_validator("chat_id", "title")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()


class TestSendRequest(BaseModel):
    text: str = Field(
        default="✅ پیام تست از هربی — اتصال به گروه برقرار است.",
        min_length=1,
        max_length=4000,
    )


class BroadcastRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str = Field(min_length=1, max_length=8000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    group_id: Optional[str] = None
    history: List[ChatMessage] = Field(default_factory=list)
    send_to_group: bool = False
    reply_to: Optional[str] = Field(default=None, max_length=4000)


class WelcomePreviewRequest(BaseModel):
    template: Optional[str] = Field(default=None, max_length=4000)
    name: Optional[str] = Field(default="علی رضایی", max_length=120)
    username: Optional[str] = Field(default=None, max_length=120)
    user_id: Optional[str] = Field(default="123456789", max_length=60)


class WelcomeSendRequest(WelcomePreviewRequest):
    pass


class RulesSaveRequest(BaseModel):
    content: str = Field(min_length=1, max_length=8000)


class RulesSendRequest(BaseModel):
    resend: bool = False
    split_limit: Optional[int] = Field(default=None, ge=300, le=4000)


class RulesReferenceRequest(BaseModel):
    message_id: Optional[str] = Field(default=None, max_length=100)
    message_link: Optional[str] = Field(default=None, max_length=500)


class ChatResponse(BaseModel):
    reply: str
    intent: str = "chat"
    applied: bool = False
    sent_to_group: bool = False
    actions: List[Dict[str, Any]] = []
    detail: Optional[Dict[str, Any]] = None


class FeatureSettingsUpdate(BaseModel):
    updates: Dict[str, Any] = Field(default_factory=dict)


class MemoryCreateDashboardRequest(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    category: str = Field(default="note", max_length=40)
    user_id: Optional[str] = Field(default=None, max_length=100)


class ScheduleCreateDashboardRequest(BaseModel):
    action: str = Field(min_length=1, max_length=80)
    run_at: Optional[str] = Field(default=None, max_length=64)
    timezone: Optional[str] = Field(default=None, max_length=64)
    payload: Dict[str, Any] = Field(default_factory=dict)
    recurrence: str = Field(default="once", max_length=30)
    name: Optional[str] = Field(default=None, max_length=120)
    description: Optional[str] = Field(default=None, max_length=500)


class CurseWordAddRequest(BaseModel):
    pattern: Optional[str] = Field(default=None, max_length=300)
    words: List[str] = Field(default_factory=list, max_length=100)


class CleanupDashboardRequest(BaseModel):
    category: str = Field(default="all", max_length=60)
    range_start: Optional[str] = Field(default=None, max_length=64)
    range_end: Optional[str] = Field(default=None, max_length=64)
    confirm: bool = False
    amount: Optional[int] = Field(default=None, ge=1, le=100)


class SavedReportCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    range_key: str = Field(default="24h", max_length=80)


class AiConfigUpdateRequest(BaseModel):
    updates: Dict[str, Any] = Field(default_factory=dict)


class PlatformTestRequest(BaseModel):
    group_id: Optional[str] = Field(default=None, max_length=64)
