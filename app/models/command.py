"""Custom command and auto-reply models."""

from typing import Any, Dict, Optional
from uuid import uuid4

from sqlalchemy import Boolean, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin


class CustomCommand(Base, TimestampMixin):
    __tablename__ = "custom_commands"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("groups.id"), index=True, nullable=False
    )
    command: Mapped[str] = mapped_column(String, nullable=False)
    response: Mapped[str] = mapped_column(Text, nullable=False)
    response_type: Mapped[str] = mapped_column(String, default="text")  # text, media
    media_file_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    min_role: Mapped[str] = mapped_column(String, default="REGULAR_MEMBER")
    aliases: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)

    group = relationship("Group", back_populates="custom_commands")


class AutoReply(Base, TimestampMixin):
    __tablename__ = "auto_replies"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("groups.id"), index=True, nullable=False
    )
    trigger: Mapped[str] = mapped_column(String, nullable=False)
    trigger_type: Mapped[str] = mapped_column(String, default="exact")  # exact, phrase, regex, keyword
    response: Mapped[str] = mapped_column(Text, nullable=False)
    case_insensitive: Mapped[bool] = mapped_column(Boolean, default=True)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, default=30)
    min_role: Mapped[str] = mapped_column(String, default="REGULAR_MEMBER")
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    delay_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    reply_to_original: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    group = relationship("Group", back_populates="auto_replies")