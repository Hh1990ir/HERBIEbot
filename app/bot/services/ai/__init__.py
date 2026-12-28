"""Unified local AI package for Herby (Ollama + Gemma 4).

All AI features (group chatbot, dashboard chat, simulator, agent tool loop and
conversation memory) share this single local engine, context builder and tool
registry.  No cloud chat-completion providers are part of this package.
"""

from app.bot.services.ai.context import (
    build_agent_system_prompt,
    build_messages,
    load_history,
    save_history,
)
from app.bot.services.ai.engine import (
    AIUnavailable,
    CompletionResult,
    OllamaEngine,
    model_supports_thinking,
)
from app.bot.services.ai.identity import (
    CREATOR_NAME_FA,
    IDENTITY_PROMPT,
    creator_guard_reply,
    is_creator_insult,
    mentions_creator,
)
from app.bot.services.ai.tools import TOOL_DEFINITIONS, execute_tool

__all__ = [
    "AIUnavailable",
    "CREATOR_NAME_FA",
    "CompletionResult",
    "IDENTITY_PROMPT",
    "OllamaEngine",
    "TOOL_DEFINITIONS",
    "build_agent_system_prompt",
    "build_messages",
    "creator_guard_reply",
    "execute_tool",
    "is_creator_insult",
    "load_history",
    "mentions_creator",
    "model_supports_thinking",
    "save_history",
]
