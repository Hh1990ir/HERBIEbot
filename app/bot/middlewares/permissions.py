"""Permission middleware stub (Eitaa platform).

Eitaa public API does not provide chat member updates, so this is a
compatibility stub. The actual permission checks are done in the dashboard
and API layer.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict


class PermissionMiddleware:
    async def __call__(
        self,
        handler: Callable[[Any, Dict[str, Any]], Awaitable[Any]],
        event: Any,
        data: Dict[str, Any],
    ) -> Any:
        data["herby_group"] = None
        data["herby_member"] = None
        data["herby_checker"] = None
        return await handler(event, data)