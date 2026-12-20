"""Optional seed script: creates a demo group and config (for local testing)."""

from __future__ import annotations

import asyncio

from app.core.database import AsyncSessionLocal
from app.models.group import Group, GroupConfig


async def main() -> None:
    async with AsyncSessionLocal() as session:
        group = Group(
            id="demo-group-1",
            telegram_id="-1001234567890",
            title="گروه نمونة Herby",
            username="herby_demo",
            type="supergroup",
            member_count=42,
            bot_is_admin=True,
            is_active=True,
        )
        session.add(group)
        await session.commit()

        config = GroupConfig(
            group_id="demo-group-1",
            locks={},
            anti_spam={"enabled": True, "max_messages": 5, "interval_seconds": 10},
            anti_link={"enabled": True, "block_all": False},
            welcome={
                "enabled": True,
                "text": "سلام {FIRST_NAME} خوش آمدی به {GROUP_NAME}!",
            },
            ai_config={"enabled": True, "respond_only_when_mentioned": True},
            reputation_enabled=True,
        )
        session.add(config)
        await session.commit()
        print("Seed done: demo group created.")


if __name__ == "__main__":
    asyncio.run(main())