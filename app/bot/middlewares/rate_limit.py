"""Rate-limit middleware stub (Eitaa platform)."""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict


class RateLimitMiddleware:
    def __init__(self, max_messages: int = 10, window_seconds: float = 10.0):
        self.max_messages = max_messages
        self.window = window_seconds

    async def __call__(
        self,
        handler: Callable[[Any, Dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: Dict[str, Any],
    ) -> Any:
        return await handler(event, data)