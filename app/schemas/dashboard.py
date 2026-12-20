"""Dashboard request/response schemas."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator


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
    bot_is_admin: bool = True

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


class ChatResponse(BaseModel):
    reply: str
    intent: str = "chat"
    applied: bool = False
    sent_to_group: bool = False
    actions: List[Dict[str, Any]] = []
    detail: Optional[Dict[str, Any]] = None
