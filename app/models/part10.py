"""Additive models for the Part 01-10 runtime features.

None of these tables modify or replace existing tables/rows.  Per-group
settings continue to live in ``GroupConfig.feature_settings`` / ``stats_prefs``
/ ``ai_config`` JSON columns.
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
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ProcessedEvent(Base, TimestampMixin):
    """Deduplication ledger for inbound events/actions (never double-count)."""

    __tablename__ = "processed_events"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[Optional[str]] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("groups.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    event_key: Mapped[str] = mapped_column(String(200), index=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(60), default="event", nullable=False)
    result: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )


class SecurityViolation(Base, TimestampMixin):
    """Persisted anti-spam / security incident history."""

    __tablename__ = "security_violations"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("groups.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[Optional[str]] = mapped_column(String(100), index=True, nullable=True)
    username: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    violation_type: Mapped[str] = mapped_column(String(60), index=True, nullable=False)
    message_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(40), default="observe", nullable=False)
    duration_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    result: Mapped[str] = mapped_column(String(24), default="success", nullable=False)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    detail: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, index=True, nullable=False
    )


class CleanupReport(Base, TimestampMixin):
    """Result of a group message cleanup (purge/range/category)."""

    __tablename__ = "cleanup_reports"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("groups.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    category: Mapped[str] = mapped_column(String(60), default="all", nullable=False)
    range_start: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    range_end: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    scanned: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    deleted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="completed", nullable=False)
    actor_user_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    detail: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class ContentItem(Base, TimestampMixin):
    """Sourced/safe reusable content: facts, jokes, quotes, Hafez, poetry."""

    __tablename__ = "content_items"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    type: Mapped[str] = mapped_column(String(30), index=True, nullable=False)
    topic: Mapped[str] = mapped_column(String(60), default="general", index=True, nullable=False)
    category: Mapped[str] = mapped_column(String(60), default="general", index=True, nullable=False)
    style: Mapped[str] = mapped_column(String(60), default="general", nullable=False)
    poet: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    language: Mapped[str] = mapped_column(String(10), default="fa", nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    edition: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    license: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    ai_generated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    fingerprint: Mapped[Optional[str]] = mapped_column(String(64), index=True, nullable=True)
    payload: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ContentUsage(Base, TimestampMixin):
    """Per-group content delivery history for dedup/cooldowns."""

    __tablename__ = "content_usages"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("groups.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    content_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("content_items.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    content_type: Mapped[str] = mapped_column(String(30), index=True, nullable=False)
    topic: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    style: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, index=True, nullable=False
    )


class ServiceCache(Base, TimestampMixin):
    """TTL cache for external web/search/weather/news/translation results."""

    __tablename__ = "service_cache"
    __table_args__ = (
        UniqueConstraint("namespace", "cache_key", name="uq_service_cache_key"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    namespace: Mapped[str] = mapped_column(String(60), index=True, nullable=False)
    cache_key: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    payload: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    provider: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False
    )
