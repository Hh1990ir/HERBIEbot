"""Database session and engine for Herby."""

from typing import AsyncGenerator

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.models.base import Base

# SQL echo is intentionally disabled even in DEBUG mode: aiosqlite logs every
# statement at DEBUG level and makes the console unreadable.
engine = create_async_engine(settings.DATABASE_URL, echo=False, pool_pre_ping=True)

if settings.DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine.sync_engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        if bool(getattr(settings, "SQLITE_WAL", True)):
            cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(
            "PRAGMA busy_timeout=%d" % int(getattr(settings, "SQLITE_BUSY_TIMEOUT_MS", 30000) or 0)
        )
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()

AsyncSessionLocal = async_sessionmaker(
    engine, class_=AsyncSession, expire_on_commit=False
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session
