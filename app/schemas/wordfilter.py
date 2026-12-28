"""Word filter schemas."""

from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class WordFilterBase(BaseModel):
    pattern: str
    pattern_type: str = "word"  # word, phrase, regex
    action: str = "warn"  # warn, delete, mute, escalate
    case_insensitive: bool = True
    persian_normalized: bool = True
    is_enabled: bool = True
    category: str = "other"
    phrases: List[str] = Field(default_factory=list)
    mute_minutes: Optional[int] = None


class WordFilterCreate(WordFilterBase):
    pass


class WordFilterRead(WordFilterBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    group_id: UUID