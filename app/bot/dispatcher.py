"""Eitaa dispatcher stub.

Eitaa Web events arrive through the local bridge webhook (no long-polling
getUpdates), so this is a compatibility placeholder.  FastAPI dashboard,
the Eitaa Web bridge and the outbox handle messaging.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("herby.bot.dispatcher")


class Dispatcher:
    def __init__(self) -> None:
        self.sub_routers: list = []

    def include_router(self, router) -> None:  # noqa: ANN001
        self.sub_routers.append(router)

    async def start_polling(self, bot) -> None:  # noqa: ANN001
        logger.info("Eitaa dispatcher start_polling is a no-op (use the Eitaa Web bridge)")


def setup_dispatcher(bot) -> Dispatcher:  # noqa: ANN001
    return Dispatcher()