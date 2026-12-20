"""Spam middleware stub (Eitaa platform)."""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict


class SpamMiddleware:
    async def __call__(
        self,
        handler: Callable[[Any, Dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: Dict[str, Any],
    ) -> Any:
        data["herby_spam_flag"] = False
        return await handler(event, data)