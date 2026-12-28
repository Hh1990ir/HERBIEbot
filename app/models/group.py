"""Group and group-configuration models."""

from typing import Any, Dict, Optional
from uuid import uuid4

from sqlalchemy import Boolean, ForeignKey, JSON, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin


class Group(Base, TimestampMixin):
    __tablename__ = "groups"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    telegram_id: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=False)
    title: Mapped[str] = mapped_column(String, nullable=False)
    username: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    type: Mapped[str] = mapped_column(String, default="supergroup")
    member_count: Mapped[Optional[int]] = mapped_column(nullable=True)
    admin_count: Mapped[Optional[int]] = mapped_column(nullable=True)
    bot_is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    bot_permissions: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    config = relationship("GroupConfig", back_populates="group", uselist=False, cascade="all, delete-orphan")
    members = relationship("Member", back_populates="group", cascade="all, delete-orphan")
    moderation_logs = relationship("ModerationLog", back_populates="group", cascade="all, delete-orphan")
    custom_commands = relationship("CustomCommand", back_populates="group", cascade="all, delete-orphan")
    auto_replies = relationship("AutoReply", back_populates="group", cascade="all, delete-orphan")
    word_filters = relationship("WordFilter", back_populates="group", cascade="all, delete-orphan")
    ai_conversations = relationship("AIConversation", back_populates="group", cascade="all, delete-orphan")
    stats = relationship("GroupStat", back_populates="group", cascade="all, delete-orphan")
    invite_links = relationship("InviteLink", back_populates="group", cascade="all, delete-orphan")
    bans = relationship("Ban", back_populates="group", cascade="all, delete-orphan")
    restrictions = relationship("Restriction", back_populates="group", cascade="all, delete-orphan")
    memories = relationship("GroupMemory", back_populates="group", cascade="all, delete-orphan")
    scheduled_actions = relationship(
        "ScheduledAction", back_populates="group", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Group telegram_id={self.telegram_id} title={self.title!r}>"


class GroupConfig(Base, TimestampMixin):
    __tablename__ = "group_configs"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("groups.id"), index=True, nullable=False
    )

    locks: Mapped[Dict[str, bool]] = mapped_column(JSON, default=dict)
    anti_spam: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    anti_link: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    welcome: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    goodbye: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    ai_config: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    stats_prefs: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    reputation_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    feature_settings: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    # Subscription plan assigned to this group/channel (bronze|silver|gold).
    # Nullable: an unset value resolves to SUBSCRIPTION_DEFAULT_GROUP_PLAN.
    subscription_plan: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)

    group = relationship("Group", back_populates="config")

    def __repr__(self) -> str:
        return f"<GroupConfig group_id={self.group_id}>"