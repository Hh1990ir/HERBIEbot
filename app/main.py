"""Herby application entry point (Eitaa via signed-in Eitaa Web account + Ollama AI)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import select

# Importing the models package registers every mapper/relationship.
import app.models  # noqa: F401
from app.api.v1.api import api_router
from app.api.v1.endpoints import dashboard as dashboard_router
from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services.ai_provider import AIGateway
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.models.group import Group

logging.basicConfig(
    level=logging.DEBUG if settings.DEBUG else logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logging.getLogger("aiosqlite").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("herby")

STARTUP_TEXT = (
    "🔄 هربی دوباره روشن شد.\n\n"
    "سلام! من هربی هستم؛ دستیار هوش مصنوعی و مدیر گروه شما.\n"
    "از این به بعد پیامهای مدیریتی و اطلاعرسانی گروه از طرف من ارسال میشود.\n\n"
    "امکانات فعال:\n"
    "• پاسخگویی به پیام‌ها با ریپلای واقعی از حساب ایتای شما و اجرای دستورهای مدیریتی\n"
    "• پاسخگویی هوش مصنوعی (Ollama) در داشبورد و گروه\n"
    "• اطلاعرسانی خودکار هنگام خاموش شدن یا خطا\n"
    "• ثبت تنظیمات گروه (قفلها، فیلتر کلمات، قوانین و …)\n\n"
    "موفق باشید 🌿"
)

SHUTDOWN_TEXT = (
    "🔴 هربی در حال خاموش شدن است.\n"
    "بهزودی دوباره روشن میشوم و اطلاع میدهم."
)


ollama: AIGateway | None = None


async def _active_groups() -> list[tuple[str, str]]:
    """Return ``(group_id, telegram_id)`` for every active group."""

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Group).where(Group.is_active == True)  # noqa: E712
        )
        return [
            (str(g.id), str(g.telegram_id or ""))
            for g in result.scalars().all()
        ]


async def notify_all_groups(kind: str) -> None:
    """Queue a status message for every active group's bridge outbox."""

    text = STARTUP_TEXT if kind == "startup" else SHUTDOWN_TEXT
    try:
        groups = await _active_groups()
        if not groups:
            logger.info("No active groups for %s notification.", kind)
            return
        queued = 0
        for group_id, telegram_id in groups:
            item = bridge_service.enqueue_send(
                group_id, text, chat_id=telegram_id or None
            )
            if item.get("queued"):
                queued += 1
            else:
                logger.warning(
                    "%s notification queue failed for %s: %s",
                    kind,
                    telegram_id or group_id,
                    item.get("error"),
                )
        logger.info(
            "%s notification queued for %d/%d groups",
            kind,
            queued,
            len(groups),
        )
    except Exception as exc:  # pragma: no cover - startup guard
        logger.error("Failed to queue %s notification: %s", kind, exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global ollama

    ollama = AIGateway()

    if settings.STARTUP_BROADCAST_ENABLED:
        await notify_all_groups("startup")

    logger.info(
        "Herby (Eitaa) started. Dashboard at http://%s:%d/dashboard",
        "127.0.0.1" if settings.API_HOST == "0.0.0.0" else settings.API_HOST,
        settings.API_PORT,
    )
    logger.info(
        "AI gateway: %s (providers=%s, primary_model=%s, url=%s)",
        "enabled" if ollama.enabled else "disabled",
        ", ".join(ollama.provider_names()) or "none",
        ollama.model,
        ollama.base_url,
    )

    try:
        yield
    finally:
        if settings.SHUTDOWN_BROADCAST_ENABLED:
            await notify_all_groups("shutdown")
        if ollama:
            await ollama.close()
        logger.info("Herby (Eitaa) shutdown complete")


app = FastAPI(
    title="Herby - Eitaa Group Management System",
    version="2.1.0",
    lifespan=lifespan,
)

# JSON API under /api/v1 (groups, stats, webhooks)
app.include_router(api_router, prefix="/api/v1")

# Dashboard HTML pages + dashboard API at root (/dashboard, /api/...)
app.include_router(dashboard_router.router)


@app.get("/")
async def root():
    return JSONResponse(
        {
            "name": "Herby",
            "platform": "eitaa",
            "version": "2.1.0",
            "status": "running",
            "docs": "/docs",
            "dashboard": "/dashboard",
        }
    )


@app.get("/health")
async def health():
    return {"status": "ok", "platform": "eitaa"}


if __name__ == "__main__":
    import os

    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.API_HOST,
        port=int(os.getenv("PORT") or settings.API_PORT),
        proxy_headers=True,
        forwarded_allow_ips="*",
    )
