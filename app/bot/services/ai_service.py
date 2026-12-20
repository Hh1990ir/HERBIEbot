"""AI assistant service for group conversations."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from openai import AsyncOpenAI

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.ai import AIConversation

logger = logging.getLogger("herby.ai")


class AIService:
    def __init__(self) -> None:
        self.enabled = settings.AI_ENABLED and bool(settings.OPENAI_API_KEY)
        self.client = None
        if self.enabled:
            self.client = AsyncOpenAI(
                api_key=settings.OPENAI_API_KEY,
                base_url=settings.OPENAI_BASE_URL,
            )

    async def is_enabled(self) -> bool:
        return self.enabled

    async def get_context(
        self, session, group_id: str, user_id: str
    ) -> List[Dict[str, str]]:
        from sqlalchemy import select

        conv = (
            await session.execute(
                select(AIConversation).where(
                    AIConversation.group_id == group_id,
                    AIConversation.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if not conv:
            return []
        return conv.messages or []

    async def save_context(
        self,
        session,
        group_id: str,
        user_id: str,
        messages: List[Dict[str, str]],
    ) -> None:
        from sqlalchemy import select

        conv = (
            await session.execute(
                select(AIConversation).where(
                    AIConversation.group_id == group_id,
                    AIConversation.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        max_messages = settings.AI_CONTEXT_MAX_MESSAGES
        trimmed = messages[-max_messages:] if max_messages else messages
        if not conv:
            conv = AIConversation(
                group_id=group_id,
                user_id=user_id,
                messages=trimmed,
                message_count=len(trimmed),
            )
            session.add(conv)
        else:
            conv.messages = trimmed
            conv.message_count = len(trimmed)
        await session.commit()

    async def respond(
        self,
        group_id: str,
        user_id: str,
        user_message: str,
        system_prompt: Optional[str] = None,
    ) -> str:
        if not self.enabled or not self.client:
            return (
                "من یک دستیار هوش مصنوعی هستم، اما سرویس هوش مصنوعی پیکربندی نشده است."
            )

        async with AsyncSessionLocal() as session:
            context = await self.get_context(session, group_id, user_id)

        system = system_prompt or (
            "شما Herby هستید، یک دستیار هوش مصنوعی ربات مدیریت گروه تلگرام. "
            "همیشه به زبان فارسی پاسخ دهید و مشخص کنید که یک هوش مصنوعی هستید."
        )

        messages: List[Dict[str, str]] = [{"role": "system", "content": system}]
        messages.extend(context)
        messages.append({"role": "user", "content": user_message})

        try:
            completion = await self.client.chat.completions.create(
                model=settings.OPENAI_MODEL,
                messages=messages,
                temperature=0.7,
                max_tokens=500,
            )
            reply = completion.choices[0].message.content or "در حال حاضر پاسخ ندارم."
        except Exception as exc:
            logger.error("AI response error: %s", exc)
            reply = "متأسفانه در پاسخگویی به سوال شما مشکلی پیش آمد."

        async with AsyncSessionLocal() as session:
            context.append({"role": "user", "content": user_message})
            context.append({"role": "assistant", "content": reply})
            await self.save_context(session, group_id, user_id, context)

        return reply