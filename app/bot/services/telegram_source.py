"""Real Telegram source client for «ادمین پست» (Section 5).

This is a thin, honest wrapper around Telethon.  It is only ever active when the
operator configures the credentials in the environment:

* ``TELEGRAM_ENABLED=true``
* ``TELEGRAM_API_ID`` + ``TELEGRAM_API_HASH`` (from my.telegram.org)
* ``TELEGRAM_SESSION`` — a Telethon ``StringSession`` for the operator account.
  A **user** session is required to join and read arbitrary source channels; a
  bot token alone can only reach channels the bot itself administers.

Nothing here is faked: every function returns ``{"ok": False, "error": ...}`` with
a clear reason when Telethon is not installed, the credentials are missing or the
network call fails.  A real join is only reported after Telegram confirms it.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.core.config import settings

# Reason/status codes surfaced to the dashboard and the bot (honest labels).
_STATUS_UNCONFIGURED = "unconfigured"
_STATUS_NO_TELETHON = "telethon_missing"
_STATUS_DISABLED = "disabled"
_STATUS_OK = "ok"
_STATUS_ERROR = "error"


def telethon_available() -> bool:
    try:
        import telethon  # noqa: F401
    except Exception:
        return False
    return True


def telegram_configured() -> bool:
    return bool(
        getattr(settings, "TELEGRAM_ENABLED", False)
        and int(getattr(settings, "TELEGRAM_API_ID", 0) or 0) > 0
        and str(getattr(settings, "TELEGRAM_API_HASH", "") or "").strip()
        and str(getattr(settings, "TELEGRAM_SESSION", "") or "").strip()
    )


def telegram_status() -> Dict[str, Any]:
    """Honest status of the Telegram source client (never claims readiness)."""

    enabled = bool(getattr(settings, "TELEGRAM_ENABLED", False))
    api_id = int(getattr(settings, "TELEGRAM_API_ID", 0) or 0)
    has_hash = bool(str(getattr(settings, "TELEGRAM_API_HASH", "") or "").strip())
    has_session = bool(str(getattr(settings, "TELEGRAM_SESSION", "") or "").strip())
    has_bot = bool(str(getattr(settings, "TELEGRAM_BOT_TOKEN", "") or "").strip())
    installed = telethon_available()
    configured = enabled and api_id > 0 and has_hash and has_session
    if not enabled:
        state = _STATUS_DISABLED
        note = "کلاینت تلگرام در تنظیمات محیطی خاموش است (TELEGRAM_ENABLED=false)."
    elif not installed:
        state = _STATUS_NO_TELETHON
        note = "کتابخانهٔ Telethon نصب نیست؛ برای منبع تلگرام آن را نصب کنید."
    elif not (api_id > 0 and has_hash and has_session):
        state = _STATUS_UNCONFIGURED
        note = (
            "برای منبع تلگرام باید TELEGRAM_API_ID، TELEGRAM_API_HASH و "
            "TELEGRAM_SESSION (سشن کاربر) تنظیم شود."
        )
    else:
        state = _STATUS_OK
        note = "کلاینت تلگرام برای منبع‌ها آماده است."
    return {
        "enabled": enabled,
        "configured": configured,
        "installed": installed,
        "state": state,
        "note": note,
        "has_api_id": api_id > 0,
        "has_api_hash": has_hash,
        "has_session": has_session,
        "has_bot_token": has_bot,
        "target_chat": str(getattr(settings, "TELEGRAM_TARGET_CHAT", "") or ""),
    }


def normalize_link(link: str) -> str:
    raw = str(link or "").strip()
    raw = re.sub(r"^https?://", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"^t\.me/", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"^telegram\.me/", "", raw, flags=re.IGNORECASE)
    return raw.strip().strip("/")


def _build_client_unused():
    """Deprecated helper kept out of the runtime path (see ``_with_client``)."""

    raise NotImplementedError


async def _with_client(coro_factory):
    """Run ``coro_factory(client)`` inside a started Telethon client.

    Returns an honest error dict when the client cannot be created/started.
    """

    status = telegram_status()
    if not status["installed"]:
        return {"ok": False, "state": _STATUS_NO_TELETHON, "error": status["note"]}
    if not status["enabled"]:
        return {"ok": False, "state": _STATUS_DISABLED, "error": status["note"]}
    if not (status["has_api_id"] and status["has_api_hash"] and status["has_session"]):
        return {"ok": False, "state": _STATUS_UNCONFIGURED, "error": status["note"]}

    client = None
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession

        api_id = int(getattr(settings, "TELEGRAM_API_ID", 0) or 0)
        api_hash = str(getattr(settings, "TELEGRAM_API_HASH", "") or "").strip()
        session_str = str(getattr(settings, "TELEGRAM_SESSION", "") or "").strip()
        client = TelegramClient(StringSession(session_str), api_id, api_hash)
        await client.connect()
        if not await client.is_user_authorized():
            return {
                "ok": False,
                "state": _STATUS_UNCONFIGURED,
                "error": "سشن تلگرام معتبر نیست (کاربر تأیید نشده است).",
            }
        return await coro_factory(client)
    except Exception as exc:  # pragma: no cover - network/telethon errors
        return {"ok": False, "state": _STATUS_ERROR, "error": _preview(exc)}
    finally:
        try:
            if client is not None:
                await client.disconnect()
        except Exception:  # pragma: no cover - defensive
            pass


def _preview(exc: BaseException, limit: int = 300) -> str:
    message = str(exc).strip() or type(exc).__name__
    return message[:limit]


def _media_info(message: Any) -> Dict[str, Any]:
    info: Dict[str, Any] = {"type": "text"}
    if getattr(message, "photo", None):
        info["type"] = "photo"
    elif getattr(message, "video", None):
        info["type"] = "video"
    elif getattr(message, "voice", None):
        info["type"] = "voice"
    elif getattr(message, "audio", None):
        info["type"] = "audio"
    elif getattr(message, "document", None):
        info["type"] = "document"
    elif getattr(message, "sticker", None):
        info["type"] = "sticker"
    elif getattr(message, "gif", None):
        info["type"] = "gif"
    return info


async def resolve_source(link: str) -> Dict[str, Any]:
    """Resolve a source channel's title/username (honest on failure)."""

    target = normalize_link(link)
    if not target:
        return {"ok": False, "error": "لینک منبع خالی است."}

    async def _inner(client):
        entity = await client.get_entity(target)
        return {
            "ok": True,
            "title": getattr(entity, "title", None) or getattr(entity, "username", None) or target,
            "username": getattr(entity, "username", None),
            "id": str(getattr(entity, "id", "")),
        }

    return await _with_client(_inner)


async def join_source(link: str) -> Dict[str, Any]:
    """Join a source channel (a real join is only reported after confirmation)."""

    target = normalize_link(link)
    if not target:
        return {"ok": False, "error": "لینک منبع خالی است."}

    async def _inner(client):
        from telethon.tl.functions.channels import JoinChannelRequest

        entity = await client.get_entity(target)
        await client(JoinChannelRequest(entity))
        return {
            "ok": True,
            "title": getattr(entity, "title", None) or target,
            "id": str(getattr(entity, "id", "")),
        }

    return await _with_client(_inner)


async def fetch_posts(link: str, *, limit: int = 5) -> Dict[str, Any]:
    """Fetch the most recent posts of a source channel (newest first)."""

    target = normalize_link(link)
    if not target:
        return {"ok": False, "error": "لینک منبع خالی است."}
    count = max(1, min(int(limit or 1), 100))

    async def _inner(client):
        entity = await client.get_entity(target)
        posts: List[Dict[str, Any]] = []
        async for message in client.iter_messages(entity, limit=count):
            media = _media_info(message)
            posts.append(
                {
                    "id": str(getattr(message, "id", "")),
                    "text": getattr(message, "message", "") or "",
                    "date": getattr(message, "date", None).isoformat()
                    if getattr(message, "date", None)
                    else None,
                    "media": media,
                }
            )
        return {"ok": True, "posts": posts, "count": len(posts)}

    return await _with_client(_inner)


async def download_media(link: str, post_id: str, dest_dir: str) -> Dict[str, Any]:
    """Download one post's media to ``dest_dir`` (honest when there is none)."""

    target = normalize_link(link)
    if not target or not str(post_id or "").strip():
        return {"ok": False, "error": "منبع یا شناسهٔ پست نامعتبر است."}

    async def _inner(client):
        entity = await client.get_entity(target)
        message = await client.get_messages(entity, ids=int(post_id))
        if message is None or not getattr(message, "media", None):
            return {"ok": False, "error": "این پست رسانه‌ای برای دانلود ندارد."}
        path = await client.download_media(message, file=dest_dir)
        if not path:
            return {"ok": False, "error": "دانلود رسانه از تلگرام ناموفق بود."}
        return {"ok": True, "path": str(path)}

    return await _with_client(_inner)


def run_sync(coro):
    """Run a coroutine from sync code (used by the worker/pytest helpers)."""

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # Already inside a loop: schedule and block is not possible; callers in the
    # async worker should await the coroutine directly instead.
    raise RuntimeError("run_sync must not be called from a running event loop")
