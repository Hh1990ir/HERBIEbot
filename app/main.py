"""H.E.R.B.I.E application entry point (Eitaa via signed-in Eitaa Web account + Ollama AI)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

# Importing the models package registers every mapper/relationship.
import app.models  # noqa: F401
from app.api.v1.api import api_router
from app.api.v1.endpoints import dashboard as dashboard_router
from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services.ai import OllamaEngine
from app.core.auth import ensure_owner_bootstrap
from app.core.config import settings
from app.core.database import AsyncSessionLocal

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


ollama: OllamaEngine | None = None


async def _resolve_creator_peer() -> "int | None":
    """Resolve the creator's private-chat peer id from config / bridge dialogs."""

    override = str(getattr(settings, "CREATOR_PV_USER_ID", "") or "").strip()
    if override.isdigit() and int(override) > 0:
        return int(override)
    wanted = (
        str(getattr(settings, "CREATOR_PV_USERNAME", "") or "")
        .strip()
        .lstrip("@")
        .casefold()
    )
    if not wanted:
        return None
    try:
        state = bridge_service.read_bridge_state()
    except Exception:  # pragma: no cover - state read guard
        return None
    for key in ("pv_dialogs", "dialogs"):
        for dialog in state.get(key) or []:
            if not isinstance(dialog, dict):
                continue
            uname = str(dialog.get("username") or "").lstrip("@").casefold()
            if not uname or uname != wanted:
                continue
            uid = str(dialog.get("user_id") or dialog.get("peer_id") or "").strip()
            if uid.isdigit() and int(uid) > 0:
                return int(uid)
    return None


async def notify_creator(kind: str) -> None:
    """Queue the start/stop notice to the creator's PV only (never the groups)."""

    text = STARTUP_TEXT if kind == "startup" else SHUTDOWN_TEXT
    try:
        peer = await _resolve_creator_peer()
        if not peer:
            logger.info(
                "Creator PV not resolved for %s notification; skipping.", kind
            )
            return
        item = bridge_service.enqueue_private_text(peer, text)
        logger.info(
            "Creator %s notification queued=%s peer=%s",
            kind,
            bool(item.get("queued")),
            peer,
        )
    except Exception as exc:  # pragma: no cover - startup guard
        logger.error("Failed to queue creator %s notification: %s", kind, exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global ollama

    ollama = OllamaEngine()

    try:
        async with AsyncSessionLocal() as session:
            bootstrapped = await ensure_owner_bootstrap(session)
            if bootstrapped:
                logger.info("Dashboard owner '%s' bootstrapped from environment.", bootstrapped)
    except Exception as exc:  # pragma: no cover - startup guard
        logger.warning("Owner bootstrap skipped: %s", type(exc).__name__)

    if settings.DASHBOARD_LEGACY_AUTH_ENABLED:
        logger.warning(
            "Legacy shared-secret dashboard login is enabled; disable "
            "DASHBOARD_LEGACY_AUTH_ENABLED after creating owner accounts."
        )

    if settings.STARTUP_BROADCAST_ENABLED:
        await notify_creator("startup")

    logger.info(
        "H.E.R.B.I.E (Eitaa) started. Dashboard at http://%s:%d/dashboard",
        "127.0.0.1" if settings.API_HOST == "0.0.0.0" else settings.API_HOST,
        settings.API_PORT,
    )
    logger.info(
        "AI engine: %s (provider=%s, model=%s, url=%s, think=%s)",
        "enabled" if ollama.enabled else "disabled",
        ", ".join(ollama.provider_names()) or "ollama",
        ollama.model,
        ollama.base_url,
        bool(settings.OLLAMA_THINK),
    )

    try:
        from app.bot.services import subscriptions as subscriptions_service

        async with AsyncSessionLocal() as session:
            await subscriptions_service.load_pricing(session)
        logger.info("Subscription pricing loaded.")
    except Exception as exc:  # pragma: no cover - startup guard
        logger.warning("Subscription pricing load failed: %s", exc)

    scheduler_task = None
    if settings.SCHEDULER_ENABLED:
        try:
            from app.bot.services.scheduler import start_scheduler

            scheduler_task = start_scheduler()
            logger.info(
                "Scheduler started (interval=%ss).",
                settings.SCHEDULER_INTERVAL_SECONDS,
            )
        except Exception as exc:  # pragma: no cover - startup guard
            logger.warning("Scheduler start failed: %s", exc)

    try:
        from app.bot.services.post_admin import start_post_admin_worker

        if start_post_admin_worker() is not None:
            logger.info("Post-admin worker started.")
    except Exception as exc:  # pragma: no cover - startup guard
        logger.warning("Post-admin worker not started: %s", type(exc).__name__)

    try:
        from app.bot.services.pv_downloader import start_download_worker

        if start_download_worker() is not None:
            logger.info("PV downloader worker started.")
    except Exception as exc:  # pragma: no cover - startup guard
        logger.warning("PV downloader worker start failed: %s", exc)

    try:
        from app.bot.services.downloader_plugins import ensure_pot_server

        pot = await ensure_pot_server()
        logger.info("bgutil PO-token provider: %s", pot.get("message") or pot)
    except Exception as exc:  # pragma: no cover - startup guard
        logger.warning("bgutil PO-token provider autostart failed: %s", exc)

    try:
        yield
    finally:
        try:
            from app.bot.services.downloader_plugins import stop_pot_server, stop_harvest

            stop_pot_server()
            stop_harvest()
        except Exception as exc:  # pragma: no cover - shutdown guard
            logger.warning("bgutil PO-token provider stop failed: %s", exc)
        try:
            from app.bot.services.pv_downloader import stop_download_worker

            await stop_download_worker()
        except Exception as exc:  # pragma: no cover - shutdown guard
            logger.warning("PV downloader worker stop failed: %s", exc)
        try:
            from app.bot.services.post_admin import stop_post_admin_worker

            await stop_post_admin_worker()
        except Exception as exc:  # pragma: no cover - shutdown guard
            logger.warning("Post-admin worker stop failed: %s", exc)
        if scheduler_task is not None:
            try:
                from app.bot.services.scheduler import stop_scheduler

                await stop_scheduler()
            except Exception as exc:  # pragma: no cover - shutdown guard
                logger.warning("Scheduler stop failed: %s", exc)
        if settings.SHUTDOWN_BROADCAST_ENABLED:
            await notify_creator("shutdown")
        if ollama:
            await ollama.close()
        logger.info("H.E.R.B.I.E (Eitaa) shutdown complete")


app = FastAPI(
    title="H.E.R.B.I.E - Eitaa Group Management System",
    version="3.0.0",
    lifespan=lifespan,
)

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    ),
}


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    for header, value in _SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    path = request.url.path
    if path.startswith("/static/"):
        # Self-hosted CSS/JS are versioned with ?v=… in the templates, so they
        # can be cached briefly by the browser while API/HTML stay no-store.
        if response.status_code == 200:
            response.headers.setdefault("Cache-Control", "public, max-age=86400")
        else:
            response.headers.setdefault("Cache-Control", "no-store")
    elif path.startswith(("/dashboard", "/api/")):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# JSON API under /api/v1 (groups, stats, webhooks)
app.include_router(api_router, prefix="/api/v1")

# Dashboard HTML pages + dashboard API at root (/dashboard, /api/...)
app.include_router(dashboard_router.router)

# Shared dashboard assets (CSS/JS, self-hosted so CSP 'self' applies offline).
# Absolute directory: independent from the process working directory.
_STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")


@app.get("/")
async def root():
    return JSONResponse(
        {
            "name": "H.E.R.B.I.E",
            "platform": "eitaa",
            "version": "3.0.0",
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
