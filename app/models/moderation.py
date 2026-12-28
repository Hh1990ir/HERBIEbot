"""Moderation action models."""

from datetime import datetime
from typing import Any, Dict, Optional
from uuid import uuid4

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin


class ModerationLog(Base, TimestampMixin):
    __tablename__ = "moderation_logs"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("groups.id"), index=True, nullable=False
    )
    actor_user_id: Mapped[str] = mapped_column(String, nullable=False)
    target_user_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    target_message_id: Mapped[Optional[int]] = mapped_column(nullable=True)
    action: Mapped[str] = mapped_column(String, nullable=False)  # warn, mute, ban, kick, restrict, delete, pin, lock
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    duration_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    log_metadata: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="success", nullable=False)
    result: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    platform: Mapped[str] = mapped_column(String(30), default="eitaa", nullable=False)
    username: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    group = relationship("Group", back_populates="moderation_logs")

    def __repr__(self) -> str:
        return f"<ModerationLog action={self.action} target={self.target_user_id}>"


class Ban(Base, TimestampMixin):
    __tablename__ = "bans"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("groups.id"), index=True, nullable=False
    )
    user_id: Mapped[str] = mapped_column(String, nullable=False)
    banned_by: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    banned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    unbanned_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    group = relationship("Group", back_populates="bans")


class Restriction(Base, TimestampMixin):
    __tablename__ = "restrictions"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("groups.id"), index=True, nullable=False
    )
    user_id: Mapped[str] = mapped_column(String, nullable=False)
    restriction_type: Mapped[str] = mapped_column(String, nullable=False)  # mute, ban, etc.
    until_date: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    lifted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    lift_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    group = relationship("Group", back_populates="restrictions")