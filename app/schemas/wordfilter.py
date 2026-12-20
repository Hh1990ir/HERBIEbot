"""Word filter schemas."""

from typing import Any, Dict, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class WordFilterBase(BaseModel):
    pattern: str
    pattern_type: str = "word"  # word, phrase, regex
    action: str = "warn"  # warn, delete, mute, escalate
    case_insensitive: bool = True
    persian_normalized: bool = True
    is_enabled: bool = True


class WordFilterCreate(WordFilterBase):
    pass


class WordFilterRead(WordFilterBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    group_id: UUID