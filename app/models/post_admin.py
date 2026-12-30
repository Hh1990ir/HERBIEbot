"""«ادمین پست» (post-admin) models: sources, requests and settings.

Phase 3 (Section 5): an always-connected Herby copies posts from an outside
source channel (Telegram or Eitaa) into the operator's Eitaa channel or a
post-repository, with the operator's pre-finalization answers (target,
schedule, bold caption/tag, emoji, voices/stickers/gifs, image censoring and
curse filtering).

All tables are additive and independent from every other table.  Secrets
(Telegram API id/hash/token) live only in the environment, never here.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PostAdminSetting(Base, TimestampMixin):
    """Singleton post-admin settings row (``id='global'``).

    Holds the master switch, the Telegram-source switch and the admin-editable
    post-admin rate/volume tables shown on the subscriptions page.  Secrets are
    environment-only and never stored here.
    """

    __tablename__ = "post_admin_settings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default="global")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Whether Telegram sources are allowed (a real Telethon user/bot session must
    # also be configured in the environment).
    telegram_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # ``{"bronze": 100, "silver": 300, "gold": 800}`` — monthly post volume per
    # post-admin plan tier.
    volumes: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    # Admin-editable per-plan rates (token/rial) for the post-admin service.
    prices: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)


class PostAdminSource(Base, TimestampMixin):
    """A source channel Herby copies posts from.

    ``owner_user_id`` NULL means the source is global (available to every
    post-admin request); otherwise it belongs to one Eitaa user.  ``platform``
    is ``telegram`` or ``eitaa``.  ``joined`` is only ever set true by a real,
    confirmed join through the matching client — never optimistically.
    """

    __tablename__ = "post_admin_sources"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    contact_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("private_chat_contacts.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    owner_user_id: Mapped[Optional[str]] = mapped_column(
        String(100), index=True, nullable=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    link: Mapped[str] = mapped_column(Text, nullable=False)
    platform: Mapped[str] = mapped_column(String(20), default="telegram", nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    joined: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    joined_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)


class PostAdminRequest(Base, TimestampMixin):
    """One post-admin job: a source copied to a target with saved answers.

    Status: ``draft`` (collecting answers) -> ``ready`` -> ``scheduled``
    (waiting for ``next_run_at``) -> ``running`` -> ``idle`` (done a run, will
    run again) / ``done`` (one-shot finished) / ``cancelled``.  Every delivered
    item is confirmed by a real bridge/Telegram result, never optimistically.
    """

    __tablename__ = "post_admin_requests"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    contact_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("private_chat_contacts.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    user_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    peer_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    title: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    source_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("post_admin_sources.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    source_ref: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_title: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    sample_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    sample_media: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    # channel = the operator's own Eitaa channel; repo = a post-repository.
    target_kind: Mapped[str] = mapped_column(String(20), default="repo", nullable=False)
    target_peer_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    target_title: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    # immediate | interval (every N minutes, M posts) | hourly (at hour H, N posts)
    schedule_mode: Mapped[str] = mapped_column(String(20), default="immediate", nullable=False)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    posts_per_run: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    run_hour: Mapped[int] = mapped_column(Integer, default=9, nullable=False)
    run_minute: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Pre-finalization answers: bold_caption, bold_tag, emoji, voices,
    # stickers, gifs, censor_images, curse_filter.
    options: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    entries: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_run_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), index=True, nullable=True
    )
    run_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sent_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
