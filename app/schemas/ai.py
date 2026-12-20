"""AI conversation schemas."""

from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class AIMessage(BaseModel):
    role: str  # user, assistant, system
    content: str


class AIConversationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    group_id: UUID
    user_id: str
    message_count: int


class AIConfig(BaseModel):
    enabled: bool = True
    respond_only_when_mentioned: bool = True
    context_max_messages: int = 20
    model: str = "gpt-4o-mini"