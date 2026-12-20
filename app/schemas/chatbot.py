"""Schemas for Herby's in-group chatbot.

Herby works through the user's normal Eitaa Web account: inbound group events
reach the inbound webhook from the local Eitaa Web bridge (or from the dashboard
simulator), and the bridge sends replies and executes account actions through
the same signed-in account.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


TriggerMode = Literal["all", "addressed", "prefix", "commands_only"]


class ChatbotConfigUpdate(BaseModel):
    """Partial update for ``GroupConfig.ai_config``."""

    enabled: Optional[bool] = None
    commands_enabled: Optional[bool] = None
    ai_enabled: Optional[bool] = None
    trigger: Optional[TriggerMode] = None
    prefix: Optional[str] = Field(default=None, max_length=30)
    admin_only_commands: Optional[bool] = None


class InboundReplyTo(BaseModel):
    """The message this inbound event replies to (optional)."""

    message_id: Optional[int] = None
    text: Optional[str] = Field(default=None, max_length=4000)
    from_bot: bool = False
    is_bot: bool = False
    user_id: Optional[str] = Field(default=None, max_length=100)

    @property
    def bot(self) -> bool:
        return bool(self.from_bot or self.is_bot)


class InboundUser(BaseModel):
    """Telegram-like sender object accepted by the webhook."""

    id: Optional[str] = Field(default=None, max_length=100)
    user_id: Optional[str] = Field(default=None, max_length=100)
    first_name: Optional[str] = Field(default=None, max_length=120)
    last_name: Optional[str] = Field(default=None, max_length=120)
    username: Optional[str] = Field(default=None, max_length=120)
    is_admin: bool = False


class ChatbotEventRequest(BaseModel):
    """A group event accepted by the inbound webhook.

    ``event`` is ``message`` for a normal group message, ``member_join`` for a
    new member (welcome) or ``member_leave`` for a member who left (goodbye).
    A bridge can send flat user fields or a Telegram-like ``user`` object.
    """

    event: Literal["message", "member_join", "member_leave"] = "message"
    group_id: Optional[str] = Field(default=None, max_length=100)
    chat_id: Optional[str] = Field(default=None, max_length=512)

    text: str = Field(default="", max_length=4000)
    message_id: Optional[int] = None
    message_type: str = Field(default="text", max_length=30)
    date: Optional[datetime] = None

    user_id: Optional[str] = Field(default=None, max_length=100)
    first_name: Optional[str] = Field(default=None, max_length=120)
    last_name: Optional[str] = Field(default=None, max_length=120)
    username: Optional[str] = Field(default=None, max_length=120)
    is_admin: bool = False
    user: Optional[InboundUser] = None

    reply_to: Optional[InboundReplyTo] = None
    member_count: Optional[int] = Field(default=None, ge=0)

    # Bridges normally want the bot to answer in the group.  Dry-run callers
    # (tests/dashboard preview) can turn this off.
    send_to_group: bool = True
    save_stats: bool = True

    # True when this event came from the local Eitaa Web bridge.  In that mode
    # the bridge sends the engine's reply itself as a real MTProto reply to the
    # triggering message and executes the returned admin actions.
    bridge: bool = False

    # Set this to true when forwarding a message sent by the bot itself; it
    # prevents an accidental reply loop.
    is_bot: bool = False


class ChatbotSimulateRequest(BaseModel):
    """A fake group message typed in the dashboard simulator."""

    text: str = Field(min_length=1, max_length=4000)
    name: str = Field(default="علی رضایی", max_length=120)
    username: Optional[str] = Field(default=None, max_length=120)
    user_id: str = Field(default="1001", max_length=100)
    is_admin: bool = True
    reply_to_bot: bool = False
    reply_to_text: Optional[str] = Field(default=None, max_length=4000)
    send_to_group: bool = False
    save_stats: bool = True


class BridgeStartRequest(BaseModel):
    """Start the local Eitaa Web bridge (login window or background runner)."""

    login: bool = False
    headed: bool = False


class BridgeBindRequest(BaseModel):
    """Bind a Herby group to a dialog found in the signed-in Eitaa Web account."""

    peer_id: str = Field(min_length=1, max_length=64)
