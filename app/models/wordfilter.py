"""Word-filter model (matches the ``word_filters`` table)."""

from __future__ import annotations

from uuid import uuid4

from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Integer, JSON, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin


class WordFilter(Base, TimestampMixin):
    __tablename__ = "word_filters"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    group_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("groups.id"), index=True, nullable=False
    )
    pattern: Mapped[str] = mapped_column(String, nullable=False)
    pattern_type: Mapped[str] = mapped_column(String, default="word")  # word, phrase, regex
    action: Mapped[str] = mapped_column(String, default="warn")  # warn, delete, mute
    case_insensitive: Mapped[bool] = mapped_column(Boolean, default=True)
    persian_normalized: Mapped[bool] = mapped_column(Boolean, default=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    category: Mapped[str] = mapped_column(String(30), default="other", nullable=False)
    phrases: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    mute_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    group = relationship("Group", back_populates="word_filters")

    def __repr__(self) -> str:
        return f"<WordFilter pattern={self.pattern!r} action={self.action}>"
