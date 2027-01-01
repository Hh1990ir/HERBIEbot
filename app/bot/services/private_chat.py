"""Eitaa private chats (PV / DM) via the signed-in local Web bridge.

Only users explicitly allowlisted in the dashboard get replies, and every
message from an allowlisted user is processed (no prefix/trigger needed).
PV supports free local-Ollama AI chat (with PV-scoped history and the same
web-search tool as the group agent, but no group-management tools/commands)
and a media downloader (YouTube and any yt-dlp-supported site) driven by an
in-chat download form (kind -> count -> quality -> caption language -> tag);
downloaded files are captioned (with emojis) and sent through the bridge.

Inbound media (photo/video/file/voice) is NOT analysed: the PV video-analysis
workflow was removed because it was abused to spam GIFs and it blocked the
shared bridge loop.  Such media gets a short honest "not supported" reply.

No Telegram path exists here.  Queued outbox items are never reported as
delivered; a bridge result file with ``ok=true`` is required for ``sent``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services import pv_downloader
from app.bot.services import pv_presets
from app.bot.services import media_analysis
from app.bot.services import subscriptions
from app.bot.services.ai import OllamaEngine, TOOL_DEFINITIONS, build_messages, execute_tool
from app.bot.services.ai.engine import AIUnavailable
from app.bot.services.ai.identity import IDENTITY_PROMPT, creator_guard_reply
from app.bot.services.ai.style import (
    ANTI_REFUSAL_PROMPT,
    SEARCH_RETRY_NUDGE,
    looks_like_knowledge_refusal,
)
from app.core.config import settings
from app.core.operations import record_operation, scrub_text
from app.core.rate_limit import check_rate_limit
from app.models.part10 import ProcessedEvent
from app.models.private_chat import (
    PrivateChatContact,
    PrivateChatMessage,
    PrivateChatSetting,
    PvCannedMessage,
    PvDownloadItem,
    PvDownloadRequest,
)

logger = logging.getLogger("herby.private_chat")

# In-process guard against two concurrent webhook posts of the same message.
# The bridge can re-post a message while the first (slow AI) reply is still
# running; without this guard both would pass the DB dedup check and insert
# duplicate ``processed_events`` rows (which then broke the dedup lookup with
# ``MultipleResultsFound`` and returned HTTP 500 for every later re-post).
_PV_INFLIGHT: "set[str]" = set()
# Strong references to background deferred PV tasks.  Without this the event
# loop only holds a weak reference and a slow task can be garbage-collected
# mid-flight, silently losing the real reply.
_PV_DEFERRED_TASKS: "set[asyncio.Task]" = set()

PV_SETTINGS_ID = "global"
PV_CHAT_INTENT = "chat"
PV_MENU_STATUSES = (
    "awaiting_form",
    "awaiting_kind",
    "awaiting_sort",
    "awaiting_range",
    "awaiting_count",
    "awaiting_selection",
    "awaiting_quality",
    "awaiting_ratio",
    "awaiting_parts",
    "awaiting_part_gap",
    "awaiting_language",
    "awaiting_caption_length",
    "awaiting_header",
    "awaiting_destination",
    "awaiting_destination_link",
    "awaiting_tag",
    "awaiting_tag_gap",
    "awaiting_send_strategy",
)
# Request states where a download is actually running or waiting to send; the
# user can still cancel the whole request or a single numbered item here.
PV_LIVE_STATUSES = PV_MENU_STATUSES + ("downloading", "queued")

# Item 6: hint appended to every general PV chat reply (a greeting, a chat
# start, or a question): the «کمک» command lists every feature, and any problem
# should be reported to the creator's PV.  Command replies (help/download/…)
# never get this footer.
_CHAT_HELP_HINT = (
    "💡 با دستور «کمک» می‌تونی همهٔ قابلیت‌های ربات رو ببینی.\n"
    "📮 در صورت بروز مشکل به @HoseinChaman گزارش بده."
)

_CANCEL_WORDS = {"لغو", "انصراف", "کنسل", "لغو کن", "cancel"}
# Words that cancel (or stop) the whole current download request.
_CANCEL_ALL_WORDS = _CANCEL_WORDS | {
    "توقف", "استاپ", "stop", "لغو دانلود", "لغو همه", "لغو کل", "لغو تمام",
    "توقف دانلود", "متوقف کن", "لغو کن همه",
}
# Words that step one stage *back* in the download form (undo/return).  Exact
# match after Persian normalisation so ordinary text is never hijacked.
_BACK_WORDS = {
    "قبلی", "مرحله قبل", "مرحلهٔ قبل", "بازگشت", "برگرد", "برگرد به قبل",
    "عقب", "اصلاح", "تغییر", "ویرایش", "back", "previous", "undo", "بازگشت به عقب",
}
# Status/list request words (exact match after Persian normalisation).
_STATUS_WORDS = {
    "وضعیت دانلود", "وضعیت دانلودها", "دانلودها", "دانلود ها", "صف دانلود",
    "وضعیت صف", "لیست دانلود", "دانلودهای من", "downloads", "download status",
    "downloads status", "status",
}
# Item-cancel patterns: «لغو 14»، «لغو شماره 14»، «لغو پست 14»، «لغو ویدیو 14».
_CANCEL_ITEM_RE = re.compile(
    r"(?:لغو|کنسل|انصراف|توقف|استاپ|cancel|stop)\s*(?:کردن)?\s*"
    r"(?:شماره|پست|ویدیو|ویدئو|فایل|آیتم|ایتم|قسمت|item|#)?\s*(\d+)"
)
# Reverse form: «14 رو لغو کن»، «پست 14 را لغو کن».
_CANCEL_ITEM_REV_RE = re.compile(
    r"(?:شماره|پست|ویدیو|ویدئو|فایل|آیتم|ایتم|قسمت|item|#)?\s*(\d+)\s*"
    r"(?:رو|را|و)?\s*(?:لغو|کنسل|انصراف|توقف|استاپ|cancel|stop)"
)
# Persian/Arabic digits -> ASCII so «لغو ۱۴» and «14 رو لغو کن» both parse.
_DIGIT_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
# Strict help triggers: an exact match (after Persian normalisation) so ordinary
# chat is never hijacked.  "کمک"/"help" both work as the user requested.
_HELP_WORDS = {
    "کمک", "کمکی", "کمک کن", "راهنما", "راهنمایی", "راهنما بده",
    "دستورات", "دستورها", "منو", "منوی راهنما", "help", "menu", "commands",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Settings + allowlist
# ---------------------------------------------------------------------------


async def get_settings_row(db: AsyncSession) -> PrivateChatSetting:
    row = await db.get(PrivateChatSetting, PV_SETTINGS_ID)
    if row is None:
        row = PrivateChatSetting(id=PV_SETTINGS_ID, enabled=False, ai_enabled=True)
        db.add(row)
        await db.flush()
    return row


def settings_dict(row: PrivateChatSetting) -> Dict[str, Any]:
    return {
        "enabled": bool(row.enabled),
        "ai_enabled": bool(row.ai_enabled),
        "open_access": bool(getattr(row, "open_access", True)),
        "downloader_enabled": bool(getattr(row, "downloader_enabled", True)),
        "web_search_enabled": bool(getattr(row, "web_search_enabled", True)),
        "canned_enabled": bool(getattr(row, "canned_enabled", True)),
        "nontext_reply_enabled": bool(getattr(row, "nontext_reply_enabled", True)),
        "download_gate_enabled": bool(getattr(row, "download_gate_enabled", False)),
        "download_gate_text": getattr(row, "download_gate_text", None),
        "updated_by": row.updated_by,
        "updated_at": _iso(row.updated_at),
    }


async def update_settings(
    db: AsyncSession,
    *,
    enabled: Optional[bool] = None,
    ai_enabled: Optional[bool] = None,
    open_access: Optional[bool] = None,
    downloader_enabled: Optional[bool] = None,
    web_search_enabled: Optional[bool] = None,
    canned_enabled: Optional[bool] = None,
    nontext_reply_enabled: Optional[bool] = None,
    download_gate_enabled: Optional[bool] = None,
    download_gate_text: Optional[str] = None,
    updated_by: Optional[str] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    row = await get_settings_row(db)
    if enabled is not None:
        row.enabled = bool(enabled)
    if ai_enabled is not None:
        row.ai_enabled = bool(ai_enabled)
    if open_access is not None:
        row.open_access = bool(open_access)
    if downloader_enabled is not None:
        row.downloader_enabled = bool(downloader_enabled)
    if web_search_enabled is not None:
        row.web_search_enabled = bool(web_search_enabled)
    if canned_enabled is not None:
        row.canned_enabled = bool(canned_enabled)
    if nontext_reply_enabled is not None:
        row.nontext_reply_enabled = bool(nontext_reply_enabled)
    if download_gate_enabled is not None:
        row.download_gate_enabled = bool(download_gate_enabled)
    if download_gate_text is not None:
        cleaned = str(download_gate_text).strip()[:4000]
        row.download_gate_text = cleaned or None
    if updated_by:
        row.updated_by = str(updated_by)[:100]
    if commit:
        await db.commit()
        await db.refresh(row)
        sync_bridge_pv_config_from_db(row, await _contacts_for_bridge(db))
    else:
        await db.flush()
    return settings_dict(row)


async def _contacts_for_bridge(db: AsyncSession) -> List[PrivateChatContact]:
    rows = (
        await db.execute(
            select(PrivateChatContact).order_by(PrivateChatContact.created_at.asc())
        )
    ).scalars().all()
    return list(rows)


def _pv_bridge_payload(
    row: Optional[PrivateChatSetting], contacts: List[PrivateChatContact]
) -> Dict[str, Any]:
    return {
        "enabled": bool(row.enabled) if row is not None else False,
        "open_access": bool(getattr(row, "open_access", True)) if row is not None else True,
        "updated_at": _now().isoformat(),
        "users": [
            {
                "user_id": str(contact.user_id),
                "peer_id": str(contact.peer_id or contact.user_id),
                "first_name": contact.first_name,
                "last_name": contact.last_name,
                "username": contact.username,
                "enabled": bool(contact.enabled),
            }
            for contact in contacts
            if contact.enabled
            and not bool(getattr(contact, "blocked", False))
            and str(contact.user_id).isdigit()
        ],
        "blocked": [
            str(contact.user_id)
            for contact in contacts
            if bool(getattr(contact, "blocked", False)) and str(contact.user_id).isdigit()
        ],
    }


def sync_bridge_pv_config_from_db(
    row: Optional[PrivateChatSetting], contacts: List[PrivateChatContact]
) -> bool:
    """Write the local allowlist file the bridge reads each poll loop."""

    payload = _pv_bridge_payload(row, contacts)
    ok = bridge_service.write_json(bridge_service.bridge_pv_config_path(), payload)
    if not ok:
        logger.warning("Writing PV bridge config failed: %s", bridge_service.bridge_pv_config_path())
    return ok


async def sync_bridge_pv_config(db: AsyncSession) -> bool:
    row = await get_settings_row(db)
    contacts = await _contacts_for_bridge(db)
    return sync_bridge_pv_config_from_db(row, contacts)


def contact_dict(contact: PrivateChatContact) -> Dict[str, Any]:
    name = " ".join(
        part for part in (contact.first_name, contact.last_name) if part
    ).strip()
    return {
        "id": contact.id,
        "user_id": contact.user_id,
        "peer_id": contact.peer_id,
        "first_name": contact.first_name,
        "last_name": contact.last_name,
        "username": contact.username,
        "display_name": name or (f"@{contact.username}" if contact.username else contact.user_id),
        "note": contact.note,
        "enabled": bool(contact.enabled),
        "blocked": bool(getattr(contact, "blocked", False)),
        "auto_discovered": bool(getattr(contact, "auto_discovered", False)),
        "download_approved": bool(getattr(contact, "download_approved", False)),
        "download_gate_status": str(getattr(contact, "download_gate_status", "none") or "none"),
        "download_gate_note": getattr(contact, "download_gate_note", None),
        "download_gate_requested_at": _iso(getattr(contact, "download_gate_requested_at", None)),
        "download_gate_decided_at": _iso(getattr(contact, "download_gate_decided_at", None)),
        "download_gate_decided_by": getattr(contact, "download_gate_decided_by", None),
        "added_by": contact.added_by,
        "subscription_plan": subscriptions.pv_plan_code(contact),
        "subscription_plan_explicit": bool(getattr(contact, "subscription_plan", None)),
        "download_limit_override": getattr(contact, "download_limit_override", None),
        "download_quota_reset_at": _iso(getattr(contact, "download_quota_reset_at", None)),
        "plan_download_limit": subscriptions.pv_monthly_limit(contact),
        "effective_download_limit": subscriptions.effective_pv_monthly_limit(contact),
        "token_balance": subscriptions.effective_token_balance(contact),
        "token_grant": subscriptions.token_grant(contact),
        "token_reset_at": _iso(getattr(contact, "token_reset_at", None)),
        "billing_mode": subscriptions.effective_billing_mode(contact),
        "billing_mode_explicit": getattr(contact, "billing_mode", None),
        "addons": subscriptions.effective_pv_addons(contact),
        "addon_overrides": {
            name: getattr(contact, f"addon_{name}", None) for name in subscriptions.PV_ADDONS
        },
        "last_message_at": _iso(contact.last_message_at),
        "created_at": _iso(contact.created_at),
    }


def _clean_username(value: Any) -> Optional[str]:
    raw = str(value or "").strip().lstrip("@")
    return raw[:120] or None


def _clean_name(value: Any) -> Optional[str]:
    raw = " ".join(str(value or "").split())
    return raw[:120] or None


def _find_dialog(
    db_dialogs: List[Dict[str, Any]], *, user_id: str, username: Optional[str]
) -> Optional[Dict[str, Any]]:
    wanted_uname = (username or "").lstrip("@").casefold()
    for dialog in db_dialogs:
        if not isinstance(dialog, dict):
            continue
        d_uid = str(dialog.get("user_id") or dialog.get("peer_id") or "").strip()
        if user_id and d_uid == user_id:
            return dialog
        d_uname = str(dialog.get("username") or "").lstrip("@").casefold()
        if wanted_uname and d_uname and d_uname == wanted_uname:
            return dialog
    return None


async def add_contact(
    db: AsyncSession,
    *,
    user_id: Optional[str] = None,
    username: Optional[str] = None,
    first_name: Optional[str] = None,
    last_name: Optional[str] = None,
    note: Optional[str] = None,
    added_by: Optional[str] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    """Add/update an allowlisted PV user from a numeric id or @username.

    Discovered private dialogs come only from the signed-in bridge session
    (``state["pv_dialogs"]``).  An explicit numeric positive user id is also
    accepted; non-numeric references must match a discovered private dialog,
    so random group/channel links are never added by accident.
    """

    raw_id = str(user_id or "").strip()
    uname = _clean_username(username)
    if raw_id.startswith("@"):
        uname = uname or _clean_username(raw_id)
        raw_id = ""
    dialogs = [
        d
        for d in (bridge_service.read_bridge_state().get("pv_dialogs") or [])
        if isinstance(d, dict)
    ]
    dialog = _find_dialog(dialogs, user_id=raw_id if raw_id.isdigit() else "", username=uname)
    if raw_id and not raw_id.isdigit():
        return {"ok": False, "error": "invalid_user_id", "message": "شناسه کاربر پیوی باید عددی مثبت باشد یا از فهرست گفتگوهای کشف‌شده انتخاب شود."}
    if raw_id.isdigit():
        uid = raw_id
    elif dialog is not None:
        uid = str(dialog.get("user_id") or dialog.get("peer_id") or "").strip()
    else:
        return {"ok": False, "error": "user_not_found", "message": "این نام کاربری در گفتگوهای پیوی کشف‌شده از ایتا وب پیدا نشد؛ می‌توانید شناسه عددی کاربر را وارد کنید."}
    if not uid.isdigit() or int(uid) <= 0:
        return {"ok": False, "error": "invalid_user_id", "message": "شناسه کاربر پیوی باید عددی مثبت باشد."}

    meta = dialog or {}
    existing = (
        await db.execute(select(PrivateChatContact).where(PrivateChatContact.user_id == uid))
    ).scalar_one_or_none()
    if existing is None:
        existing = PrivateChatContact(
            user_id=uid,
            peer_id=uid,
            added_by=(str(added_by)[:100] if added_by else None),
        )
        db.add(existing)
    existing.peer_id = uid
    existing.enabled = True
    first = _clean_name(first_name) or _clean_name(meta.get("first_name") or meta.get("first_name"))
    last = _clean_name(last_name) or _clean_name(meta.get("last_name"))
    if not (first or last):
        title = _clean_name(meta.get("title") or meta.get("name"))
        if title:
            parts = title.split(" ", 1)
            first = parts[0][:120]
            last = parts[1][:120] if len(parts) > 1 else None
    if first and not existing.first_name:
        existing.first_name = first
    if last and not existing.last_name:
        existing.last_name = last
    found_uname = uname or _clean_username(meta.get("username"))
    if found_uname and not existing.username:
        existing.username = found_uname
    if note is not None:
        existing.note = str(note).strip()[:500] or None
    await db.flush()
    if commit:
        await db.commit()
        await db.refresh(existing)
        row = await get_settings_row(db)
        sync_bridge_pv_config_from_db(row, await _contacts_for_bridge(db))
    return {"ok": True, "contact": contact_dict(existing)}


async def update_contact(
    db: AsyncSession,
    contact_id: str,
    *,
    enabled: Optional[bool] = None,
    blocked: Optional[bool] = None,
    note: Optional[str] = None,
    first_name: Optional[str] = None,
    last_name: Optional[str] = None,
    username: Optional[str] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    contact = await db.get(PrivateChatContact, contact_id)
    if contact is None:
        return {"ok": False, "error": "not_found", "message": "کاربر لیست پیوی پیدا نشد."}
    if enabled is not None:
        contact.enabled = bool(enabled)
    if blocked is not None:
        contact.blocked = bool(blocked)
    if note is not None:
        contact.note = str(note).strip()[:500] or None
    if first_name is not None:
        contact.first_name = _clean_name(first_name)
    if last_name is not None:
        contact.last_name = _clean_name(last_name)
    if username is not None:
        contact.username = _clean_username(username)
    await db.flush()
    if commit:
        await db.commit()
        await db.refresh(contact)
        row = await get_settings_row(db)
        sync_bridge_pv_config_from_db(row, await _contacts_for_bridge(db))
    return {"ok": True, "contact": contact_dict(contact)}


async def delete_contact(db: AsyncSession, contact_id: str, *, commit: bool = True) -> Dict[str, Any]:
    contact = await db.get(PrivateChatContact, contact_id)
    if contact is None:
        return {"ok": False, "error": "not_found", "message": "کاربر لیست پیوی پیدا نشد."}
    # Explicit child deletes keep SQLite (FK pragma often off) and PostgreSQL
    # consistent with the migration's ON DELETE CASCADE.
    await db.execute(delete(PrivateChatMessage).where(PrivateChatMessage.contact_id == contact.id))
    await db.execute(delete(PvDownloadItem).where(PvDownloadItem.contact_id == contact.id))
    await db.execute(delete(PvDownloadRequest).where(PvDownloadRequest.contact_id == contact.id))
    await db.delete(contact)
    await db.flush()
    if commit:
        await db.commit()
        row = await get_settings_row(db)
        sync_bridge_pv_config_from_db(row, await _contacts_for_bridge(db))
    return {"ok": True, "contact_id": contact_id}


async def clear_contact_history(
    db: AsyncSession, contact_id: str, *, commit: bool = True
) -> Dict[str, Any]:
    """Delete one PV user's recorded messages and reset their live chat flow.

    Removes the contact's ``private_chat_messages`` rows (which are also the PV
    AI conversation memory), resets ``last_message_at``, and **cancels any
    in-progress download form/menu or running download** for this user so their
    chat returns to the normal state instead of staying stuck on a menu (the
    "گزینه معتبری انتخاب نشد؛ یکی از شماره‌های منو را بفرست" loop).  A short
    "reset + hello" message is queued to the user through the real bridge outbox.
    The contact row, their plan/quota, download history and every other user are
    left untouched.
    """

    contact = await db.get(PrivateChatContact, contact_id)
    if contact is None:
        return {"ok": False, "error": "not_found", "message": "کاربر لیست پیوی پیدا نشد."}
    result = await db.execute(
        delete(PrivateChatMessage).where(PrivateChatMessage.contact_id == contact.id)
    )
    deleted = int(result.rowcount or 0)
    contact.last_message_at = None

    # Cancel the whole ongoing flow (download form/menu steps and any running
    # download) so the next message is handled as ordinary chat again.
    flow_cancelled = 0
    active_requests = (
        await db.execute(
            select(PvDownloadRequest).where(
                PvDownloadRequest.contact_id == contact.id,
                PvDownloadRequest.status.in_(PV_LIVE_STATUSES),
            )
        )
    ).scalars().all()
    for req in active_requests:
        await pv_downloader.cancel_download_request(
            db, req, reason="ریست توسط مدیر — پیوی از نو شروع شد."
        )
        flow_cancelled += 1

    await db.flush()
    if commit:
        await db.commit()

    # Tell the user the bot was reset (a real bridge outbox message, pending
    # until the bridge confirms delivery — never claimed as delivered here).
    settings_row = await get_settings_row(db)
    if bool(getattr(settings_row, "enabled", False)):
        try:
            bridge_service.enqueue_private_text(
                int(contact.peer_id or contact.user_id), _reset_greeting_text(settings_row)
            )
        except Exception:  # noqa: BLE001 - a queue failure must not break the reset
            logger.warning("PV reset greeting could not be queued for %s", contact.user_id)
    return {
        "ok": True,
        "contact_id": contact_id,
        "deleted": deleted,
        "flow_cancelled": flow_cancelled,
    }


async def set_download_limit(
    db: AsyncSession,
    contact_id: str,
    *,
    action: str = "set",
    value: Optional[int] = None,
    step: int = 5,
    commit: bool = True,
) -> Dict[str, Any]:
    """Dashboard control of one PV user's monthly download cap («کم/زیاد/ریست»).

    ``action`` is one of ``increase``/``decrease`` (move the override by
    ``step``), ``reset`` (drop the override so the plan limit applies again),
    ``reset_usage`` (restart this month's counter from now) or ``set`` (explicit
    ``value``; ``0`` = unlimited).  Nothing is faked: the value is stored on the
    contact and enforced at the real download choke point.
    """

    contact = await db.get(PrivateChatContact, contact_id)
    if contact is None:
        return {"ok": False, "error": "not_found", "message": "کاربر لیست پیوی پیدا نشد."}
    plan_limit = subscriptions.pv_monthly_limit(contact)
    current = contact.download_limit_override
    if current is None:
        current = int(plan_limit or 0)
    key = str(action or "set").strip()
    changed = True
    if key == "increase":
        contact.download_limit_override = int(current) + int(step or 5)
    elif key == "decrease":
        contact.download_limit_override = max(0, int(current) - int(step or 5))
    elif key == "reset":
        contact.download_limit_override = None
    elif key == "reset_usage":
        contact.download_quota_reset_at = _now()
        changed = False
    else:  # set
        if value is None:
            return {"ok": False, "error": "missing_value", "message": "مقدار سقف لازم است."}
        contact.download_limit_override = max(0, int(value))
    if commit:
        await db.commit()
        await db.refresh(contact)
    else:
        await db.flush()
    used = await subscriptions.pv_posts_used_this_month(
        db, contact.user_id, since=subscriptions.download_quota_reset_at(contact)
    )
    result = contact_dict(contact)
    result["used_this_month"] = used
    return {"ok": True, "contact": result, "plan_limit": plan_limit, "changed": changed}


async def set_token_balance(
    db: AsyncSession,
    contact_id: str,
    *,
    action: str = "set",
    value: Optional[float] = None,
    step: float = 5.0,
    commit: bool = True,
) -> Dict[str, Any]:
    """Dashboard control of one PV user's token balance (item 6).

    ``action`` is one of ``increase``/``decrease`` (move the balance by
    ``step``), ``reset`` (drop an explicit balance so the plan grant applies
    again), ``reset_to_grant`` (set the balance to the plan's monthly grant), or
    ``set`` (explicit decimal ``value``; ``0`` really means "no tokens left").
    The stored balance is what the downloader enforces and what a confirmed send
    deducts — nothing is faked.
    """

    contact = await db.get(PrivateChatContact, contact_id)
    if contact is None:
        return {"ok": False, "error": "not_found", "message": "کاربر لیست پیوی پیدا نشد."}
    grant = subscriptions.token_grant(contact)
    current = subscriptions.effective_token_balance(contact)
    if current is None:
        current = float(grant or 0.0)
    key = str(action or "set").strip()
    if key == "increase":
        contact.token_balance = round(float(current) + float(step or 5.0), 2)
        contact.token_reset_at = _now()
    elif key == "decrease":
        contact.token_balance = max(0.0, round(float(current) - float(step or 5.0), 2))
        contact.token_reset_at = _now()
    elif key == "reset":
        contact.token_balance = None
        contact.token_reset_at = None
    elif key == "reset_to_grant":
        contact.token_balance = float(grant or 0.0)
        contact.token_reset_at = _now()
    else:  # set
        if value is None:
            return {"ok": False, "error": "missing_value", "message": "مقدار هرباکس لازم است."}
        contact.token_balance = max(0.0, round(float(value), 2))
        contact.token_reset_at = _now()
    if commit:
        await db.commit()
        await db.refresh(contact)
    else:
        await db.flush()
    result = contact_dict(contact)
    return {"ok": True, "contact": result, "grant": grant}


async def set_contact_addons(
    db: AsyncSession,
    contact_id: str,
    *,
    addons: Optional[Dict[str, Any]] = None,
    billing_mode: Optional[str] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    """Dashboard control of one PV user's per-user add-ons (Section 2).

    ``addons`` maps an add-on name (``topic_search``/``repo_post``/``caption``/
    ``repo_target``) to ``True``/``False`` (an explicit per-user grant/revoke) or
    ``None``/``"default"`` to clear the override so the plan default applies.
    ``billing_mode`` is ``plan``/``tokens`` or ``None``/``"default"`` to clear it.
    Only the stored values change here; the real download choke point reads them.
    """

    contact = await db.get(PrivateChatContact, contact_id)
    if contact is None:
        return {"ok": False, "error": "not_found", "message": "کاربر لیست پیوی پیدا نشد."}
    if isinstance(addons, dict):
        for name, raw in addons.items():
            key = str(name or "").strip()
            if key not in subscriptions.PV_ADDONS:
                continue
            if raw is None or (isinstance(raw, str) and raw.strip().lower() in {"", "default", "inherit"}):
                setattr(contact, f"addon_{key}", None)
            else:
                setattr(contact, f"addon_{key}", bool(raw))
    if billing_mode is not None:
        mode = subscriptions.normalize_billing_mode(billing_mode)
        if isinstance(billing_mode, str) and billing_mode.strip().lower() in {"", "default", "inherit"}:
            contact.billing_mode = None
        elif mode:
            contact.billing_mode = mode
        else:
            return {
                "ok": False,
                "error": "invalid_billing_mode",
                "message": "حالت مصرف باید «plan» یا «tokens» باشد.",
            }
    if commit:
        await db.commit()
        await db.refresh(contact)
    else:
        await db.flush()
    return {"ok": True, "contact": contact_dict(contact)}


# ---------------------------------------------------------------------------
# Dashboard serialization
# ---------------------------------------------------------------------------


def download_request_dict(request: PvDownloadRequest) -> Dict[str, Any]:
    entries = request.entries if isinstance(request.entries, dict) else {}
    items = entries.get("entries") if isinstance(entries.get("entries"), list) else []
    return {
        "id": request.id,
        "contact_id": request.contact_id,
        "user_id": request.user_id,
        "peer_id": request.peer_id,
        "status": request.status,
        "source_kind": request.source_kind,
        "source_ref": request.source_ref,
        "source_title": request.source_title,
        "extractor": request.extractor,
        "entry_count": len(items),
        "entries": items[:50],
        "selected": request.selected if isinstance(request.selected, list) else [],
        "quality": request.quality,
        "caption_lang": request.caption_lang,
        "caption_mode": request.caption_mode,
        "total_items": int(request.total_items or 0),
        "done_items": int(request.done_items or 0),
        "failed_items": int(request.failed_items or 0),
        "error": request.error,
        "created_at": _iso(request.created_at),
        "updated_at": _iso(request.updated_at),
    }


def download_item_dict(item: PvDownloadItem) -> Dict[str, Any]:
    return {
        "id": item.id,
        "request_id": item.request_id,
        "user_id": item.user_id,
        "peer_id": item.peer_id,
        "position": int(item.position or 0),
        "source_url": item.source_url,
        "title": item.title,
        "duration_seconds": item.duration_seconds,
        "is_short": bool(item.is_short),
        "quality": item.quality,
        "caption_lang": item.caption_lang,
        "caption": item.caption,
        "file_name": item.file_name,
        "mime_type": item.mime_type,
        "size_bytes": item.size_bytes,
        "status": item.status,
        "outbox_item_id": item.outbox_item_id,
        "result_detail": item.result_detail or {},
        "sent_at": _iso(item.sent_at),
        "error": item.error,
        "rate_limited": bool(
            str(item.status or "") == "retrying"
            or pv_downloader.is_rate_limit_error(item.error)
        ),
        "created_at": _iso(item.created_at),
        "token_cost": float(getattr(item, "token_cost", 0) or 0),
        "tokens_charged": bool(getattr(item, "tokens_charged", False)),
        "manually_confirmed": bool(
            isinstance(item.result_detail, dict)
            and item.result_detail.get("manual_confirm")
        ),
        "cancellable": str(item.status or "") in pv_downloader.CANCELLABLE_ITEM_STATUSES,
        "retryable": str(item.status or "") == "failed",
    }


def message_dict(msg: PrivateChatMessage) -> Dict[str, Any]:
    return {
        "id": msg.id,
        "contact_id": msg.contact_id,
        "user_id": msg.user_id,
        "peer_id": msg.peer_id,
        "direction": msg.direction,
        "message_id": msg.message_id,
        "reply_to_message_id": msg.reply_to_message_id,
        "message_type": msg.message_type,
        "text": msg.text,
        "media": msg.media or {},
        "status": msg.status,
        "intent": msg.intent,
        "error": msg.error,
        "created_at": _iso(msg.created_at),
    }


# ---------------------------------------------------------------------------
# Download condition / gate (admin-authored, manually approved)
# ---------------------------------------------------------------------------


def download_gate_required(settings_row: PrivateChatSetting) -> bool:
    return bool(getattr(settings_row, "download_gate_enabled", False))


def download_gate_condition(settings_row: PrivateChatSetting) -> str:
    text = str(getattr(settings_row, "download_gate_text", "") or "").strip()
    return text or "برای فعال شدن دانلود باید شرایطی که مدیر تعیین کرده را کامل کنی."


def contact_download_allowed(settings_row: PrivateChatSetting, contact: PrivateChatContact) -> bool:
    """Whether this contact may start downloads right now.

    When the gate is off everyone is allowed; when it is on, only an admin
    approval (``download_approved``) unlocks the downloader for that user.
    """

    if not download_gate_required(settings_row):
        return True
    return bool(getattr(contact, "download_approved", False))


def _gate_pending_message(settings_row: PrivateChatSetting) -> str:
    condition = download_gate_condition(settings_row)
    return (
        "🔒 برای استفاده از قابلیت دانلود، ابتدا باید این شرط را کامل کنی:\n\n"
        f"«{condition}»\n\n"
        "بعد از انجام، همینجا یک پیام بفرست تا درخواستت برای بررسی و تأیید مدیر "
        "ثبت شود. پس از تأیید مدیر، امکان دانلود برایت فعال میشود."
    )


async def register_download_gate_request(
    db: AsyncSession, contact: PrivateChatContact, note: Optional[str]
) -> None:
    """Put this contact in the dashboard's pending-approval queue."""

    contact.download_gate_status = "pending"
    contact.download_gate_requested_at = _now()
    if note:
        contact.download_gate_note = str(note).strip()[:1000] or None
    await db.flush()


async def decide_download_gate(
    db: AsyncSession,
    contact_id: str,
    *,
    approve: bool,
    decided_by: Optional[str] = None,
    note: Optional[str] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    """Approve/reject a user's download request (dashboard action)."""

    contact = await db.get(PrivateChatContact, contact_id)
    if contact is None:
        return {"ok": False, "error": "not_found", "message": "کاربر پیوی پیدا نشد."}
    contact.download_approved = bool(approve)
    contact.download_gate_status = "approved" if approve else "rejected"
    contact.download_gate_decided_at = _now()
    contact.download_gate_decided_by = (str(decided_by)[:100] if decided_by else None)
    if note is not None:
        contact.download_gate_note = str(note).strip()[:1000] or contact.download_gate_note
    await db.flush()
    if commit:
        await db.commit()
        await db.refresh(contact)
    # Notify the user of the outcome (queued to the bridge outbox only).
    try:
        if approve:
            text = (
                "✅ درخواست دانلود شما تأیید شد. از این پس میتوانی لینک/کانال را بفرستی "
                "تا دانلود کنیم."
            )
        else:
            text = (
                "❌ درخواست دانلود شما تأیید نشد. اگر شرط را انجام دادهاید دوباره پیام "
                "بفرستید تا برای بررسی ثبت شود."
            )
        bridge_service.enqueue_private_text(int(contact.peer_id or contact.user_id), text)
    except Exception as exc:  # pragma: no cover - queue guard
        logger.debug("Gate decision notify failed: %s", exc)
    return {"ok": True, "contact": contact_dict(contact)}


async def pending_gate_contacts(db: AsyncSession) -> List[PrivateChatContact]:
    rows = (
        await db.execute(
            select(PrivateChatContact)
            .where(PrivateChatContact.download_gate_status == "pending")
            .order_by(PrivateChatContact.download_gate_requested_at.asc())
        )
    ).scalars().all()
    return list(rows)


# ---------------------------------------------------------------------------
# Ready / canned messages (dashboard-authored, broadcast on an interval)
# ---------------------------------------------------------------------------


def canned_dict(row: PvCannedMessage) -> Dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "text": row.text,
        "interval_minutes": int(row.interval_minutes or 60),
        "enabled": bool(row.enabled),
        "last_sent_at": _iso(row.last_sent_at),
        "next_run_at": _iso(row.next_run_at),
        "sent_count": int(row.sent_count or 0),
        "last_error": row.last_error,
        "created_by": row.created_by,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


async def list_canned_messages(db: AsyncSession) -> List[PvCannedMessage]:
    rows = (
        await db.execute(
            select(PvCannedMessage).order_by(PvCannedMessage.created_at.desc())
        )
    ).scalars().all()
    return list(rows)


async def save_canned_message(
    db: AsyncSession,
    *,
    message_id: Optional[str] = None,
    title: Optional[str] = None,
    text: Optional[str] = None,
    interval_minutes: Optional[int] = None,
    enabled: Optional[bool] = None,
    created_by: Optional[str] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    row = await db.get(PvCannedMessage, message_id) if message_id else None
    if message_id and row is None:
        return {"ok": False, "error": "not_found", "message": "پیام آماده پیدا نشد."}
    if row is None:
        row = PvCannedMessage(enabled=False, interval_minutes=60, text="")
        db.add(row)
    if title is not None:
        row.title = str(title).strip()[:200] or None
    if text is not None:
        cleaned = str(text).strip()[:4000]
        if not cleaned:
            return {"ok": False, "error": "empty_text", "message": "متن پیام آماده لازم است."}
        row.text = cleaned
    if interval_minutes is not None:
        row.interval_minutes = max(1, min(int(interval_minutes), 43200))
    if enabled is not None:
        row.enabled = bool(enabled)
    if created_by and not row.created_by:
        row.created_by = str(created_by)[:100]
    # A freshly enabled message with no schedule should run at the next cycle.
    if row.enabled and row.next_run_at is None:
        row.next_run_at = _now()
    if not row.enabled:
        row.next_run_at = None
    await db.flush()
    if commit:
        await db.commit()
        await db.refresh(row)
    return {"ok": True, "message": canned_dict(row)}


async def delete_canned_message(
    db: AsyncSession, message_id: str, *, commit: bool = True
) -> Dict[str, Any]:
    row = await db.get(PvCannedMessage, message_id)
    if row is None:
        return {"ok": False, "error": "not_found", "message": "پیام آماده پیدا نشد."}
    await db.delete(row)
    await db.flush()
    if commit:
        await db.commit()
    return {"ok": True, "message_id": message_id}


async def _broadcast_group_targets(db: AsyncSession) -> List[Tuple[str, str]]:
    """Active groups that receive the ready-message broadcast (all groups)."""

    from app.models.group import Group

    rows = (
        await db.execute(select(Group).where(Group.is_active == True))  # noqa: E712
    ).scalars().all()
    return [(str(g.id), str(g.telegram_id or "")) for g in rows]


async def process_due_canned_messages(db: AsyncSession, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Send every enabled ready-message that is due to all active PV users.

    Delivery is queued to the bridge outbox only (never claimed as delivered);
    the schedule advances by the message's own interval regardless of how many
    contacts were reachable, so a slow/unavailable bridge cannot wedge it.
    The same message is also broadcast to every active group (group-wide
    ready-message, like the PV broadcast).
    """

    row = await get_settings_row(db)
    moment = now or _now()
    due = (
        await db.execute(
            select(PvCannedMessage)
            .where(
                PvCannedMessage.enabled.is_(True),
                PvCannedMessage.next_run_at.is_not(None),
                PvCannedMessage.next_run_at <= moment,
            )
            .order_by(PvCannedMessage.next_run_at.asc())
        )
    ).scalars().all()
    if not due:
        return {"sent": 0}
    pv_enabled = bool(row.enabled) and bool(getattr(row, "canned_enabled", True))
    contacts = [
        c
        for c in await _contacts_for_bridge(db)
        if pv_enabled
        and c.enabled
        and not bool(getattr(c, "blocked", False))
        and bool(subscriptions.pv_feature(c, "canned", default=False))
    ]
    groups = await _broadcast_group_targets(db)
    sent_total = 0
    for message in due:
        text = str(message.text or "").strip()
        delivered = 0
        if text:
            for contact in contacts:
                if not str(contact.user_id).isdigit():
                    continue
                try:
                    result = bridge_service.enqueue_private_text(
                        int(contact.peer_id or contact.user_id), text
                    )
                    if result.get("queued"):
                        delivered += 1
                except Exception as exc:  # pragma: no cover - queue guard
                    logger.debug("Canned enqueue failed for %s: %s", contact.user_id, exc)
            for group_id, chat_id in groups:
                try:
                    item = bridge_service.enqueue_send(
                        group_id, text, chat_id=chat_id or None
                    )
                    if item.get("queued"):
                        delivered += 1
                except Exception as exc:  # pragma: no cover - queue guard
                    logger.debug("Canned group enqueue failed for %s: %s", group_id, exc)
        message.last_sent_at = moment
        message.sent_count = int(message.sent_count or 0) + delivered
        message.last_error = None if delivered else "no_reachable_contacts"
        interval = max(1, int(message.interval_minutes or 60))
        message.next_run_at = moment + timedelta(minutes=interval)
        sent_total += delivered
    await db.flush()
    return {"sent": sent_total, "messages": len(due)}


# ---------------------------------------------------------------------------
# PV media downloader (interactive quality/language menu)
# ---------------------------------------------------------------------------


async def _auto_register_contact(
    db: AsyncSession, user_id: str, payload: Any
) -> PrivateChatContact:
    """Auto-register a newly discovered open-access PV sender."""

    contact = PrivateChatContact(
        user_id=user_id,
        peer_id=user_id,
        first_name=_clean_name(getattr(payload, "first_name", None)),
        last_name=_clean_name(getattr(payload, "last_name", None)),
        username=_clean_username(getattr(payload, "username", None)),
        enabled=True,
        auto_discovered=True,
        added_by="pv-open-access",
    )
    db.add(contact)
    await db.flush()
    return contact


async def _active_download_request(
    db: AsyncSession, contact: PrivateChatContact
) -> Optional[PvDownloadRequest]:
    return (
        await db.execute(
            select(PvDownloadRequest)
            .where(
                PvDownloadRequest.contact_id == contact.id,
                PvDownloadRequest.status.in_(PV_MENU_STATUSES),
            )
            .order_by(PvDownloadRequest.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def _live_download_request(
    db: AsyncSession, contact: PrivateChatContact
) -> Optional[PvDownloadRequest]:
    """The request the user can still act on (a menu, or a running download).

    A menu request is returned as-is; otherwise the newest request that still
    has at least one *cancellable* item (pending/downloading/queued/…​) is
    returned so the chat can list numbers and cancel a specific post.  A fully
    sent/failed/cancelled request is never returned, so ordinary chat is not
    hijacked once the download is over.
    """

    menu = await _active_download_request(db, contact)
    if menu is not None:
        return menu
    item = (
        await db.execute(
            select(PvDownloadItem)
            .where(
                PvDownloadItem.contact_id == contact.id,
                PvDownloadItem.status.in_(pv_downloader.CANCELLABLE_ITEM_STATUSES),
            )
            .order_by(PvDownloadItem.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if item is None:
        return None
    return await db.get(PvDownloadRequest, item.request_id)


def _parse_cancel_target(text: str) -> Optional[Tuple[str, Optional[int]]]:
    """Parse a cancel command.

    Returns ``("all", None)`` to cancel the whole request, ``("item", n)`` to
    cancel item number *n*, or ``None`` when the text is not a cancel command.
    Persian/Arabic digits are folded to ASCII so «لغو ۱۴» works too.
    """

    raw = _normalize_persian(text).casefold()
    if not raw:
        return None
    raw = raw.translate(_DIGIT_TRANS)
    if raw in {_normalize_persian(w).casefold() for w in _CANCEL_ALL_WORDS}:
        return ("all", None)
    if len(raw) > 40:
        return None
    match = _CANCEL_ITEM_RE.search(raw) or _CANCEL_ITEM_REV_RE.search(raw)
    if match:
        try:
            return ("item", int(match.group(1)))
        except (TypeError, ValueError):
            return None
    return None


def _is_status_request(text: str) -> bool:
    """True only for an exact status/list request (never partial)."""

    return _normalize_persian(text).casefold() in {
        _normalize_persian(w).casefold() for w in _STATUS_WORDS
    }


_DOWNLOAD_STATUS_LABELS = {
    "pending": "در انتظار",
    "downloading": "در حال دانلود",
    "downloaded": "دانلود شد",
    "uploading": "در حال ارسال",
    "queued": "در صف ارسال",
    "retrying": "در انتظار تلاش دوباره",
    "sent": "ارسال شد ✅",
    "failed": "ناموفق ❌",
    "cancelled": "لغو شد 🚫",
}


async def _request_items(
    db: AsyncSession, request: PvDownloadRequest
) -> List[PvDownloadItem]:
    return (
        await db.execute(
            select(PvDownloadItem)
            .where(PvDownloadItem.request_id == request.id)
            .order_by(PvDownloadItem.position.asc())
        )
    ).scalars().all()


def _download_status_text(items: List[PvDownloadItem]) -> str:
    if not items:
        return "هنوز پستی برای این درخواست انتخاب نشده است."
    lines = [f"📋 وضعیت دانلود ({len(items)} پست):"]
    for item in items:
        num = int(item.position or 0)
        label = _DOWNLOAD_STATUS_LABELS.get(str(item.status or ""), str(item.status or ""))
        title = str(item.title or item.source_url or "بدون عنوان")[:60]
        lines.append(f"{num}) «{title}» — {label}")
    lines.append("برای لغو یک پست، شمارهٔ آن را بفرست: مثلاً «لغو 14». برای لغو کل «لغو».")
    return "\n".join(lines)


async def _handle_status_command(
    db: AsyncSession, request: PvDownloadRequest
) -> Tuple[str, str]:
    items = await _request_items(db, request)
    return (_download_status_text(items), "download_status")


async def _handle_cancel_command(
    db: AsyncSession,
    contact: PrivateChatContact,
    request: PvDownloadRequest,
    text: str,
) -> Tuple[str, str]:
    """Cancel the whole download or a single numbered post (chat side)."""

    target = _parse_cancel_target(text) or ("all", None)
    mode, number = target
    if mode == "all":
        summary = await pv_downloader.cancel_download_request(
            db, request, reason="توسط کاربر در پیوی لغو شد."
        )
        await db.commit()
        return (
            f"🚫 دانلود لغو شد. {int(summary.get('cancelled_items') or 0)} مورد از صف حذف شد "
            "(فایل‌هایی که هنوز ارسال نشده بودند ارسال نمی‌شوند).",
            "download_cancelled",
        )
    items = await _request_items(db, request)
    wanted = int(number or 0)
    item = next((i for i in items if int(i.position or 0) == wanted), None)
    if item is None:
        return (
            f"پستی با شمارهٔ {wanted} پیدا نشد. برای دیدن شماره‌ها «وضعیت دانلود» را بفرست.",
            "download_cancel_invalid",
        )
    outcome = await pv_downloader.cancel_download_item(
        db, item, reason="توسط کاربر در پیوی لغو شد."
    )
    await db.commit()
    if not outcome.get("ok"):
        return (
            f"مورد شمارهٔ {wanted} قبلاً تمام یا لغو شده بود و قابل لغو نیست.",
            "download_cancel_noop",
        )
    title = str(item.title or item.source_url or "")[:60]
    return (
        f"🚫 پست شمارهٔ {wanted} «{title}» لغو شد"
        + (" (دانلود در حال اجرا هم متوقف شد)" if outcome.get("was_downloading") else "")
        + ". اگر هنوز ارسال نشده بود، از صف ارسال هم حذف شد.",
        "download_item_cancelled",
    )


def _entry_line(index: int, entry: Dict[str, Any]) -> str:
    duration = pv_downloader._fmt_duration(entry.get("duration"))
    tag = " · شورت" if entry.get("is_short") else ""
    head = f"«{str(entry.get('title') or 'بدون عنوان')[:80]}»"
    tail = f" ({duration})" if duration else ""
    return f"{index}) {head}{tail}{tag}"


def _quality_menu_text(max_height: Optional[int] = None) -> str:
    ceiling = int(max_height or settings.PV_DOWNLOAD_MAX_HEIGHT or 1080)
    lines = ["🎚 کیفیت را انتخاب کن:"]
    for i, (_, label) in enumerate(subscriptions.quality_options_for(ceiling), start=1):
        lines.append(f"{i}) {label}")
    lines.append("شماره یا نام گزینه را بفرست (مثال: «2» یا «720»). برای لغو «لغو».")
    lines.append(
        "✅ همان کیفیتی که انتخاب کنی دقیقاً از yt-dlp گرفته و همان ارسال می‌شود؛ "
        "اگر برای آن ویدیو موجود نبود، نزدیک‌ترین کیفیت کمتر می‌فرستم و صادقانه اطلاع می‌دهم."
    )
    return "\n".join(lines)


def _chosen_are_shorts(request: PvDownloadRequest) -> bool:
    """True when every chosen post is a Short (so a ratio can be offered)."""

    entries = request.entries if isinstance(request.entries, dict) else {}
    chosen = entries.get("chosen")
    if not isinstance(chosen, list) or not chosen:
        return False
    return all(bool(e.get("is_short")) for e in chosen if isinstance(e, dict))


def _parts_menu_text() -> str:
    cap = int(settings.PV_DOWNLOAD_PART_MAX_MB or 20)
    return (
        f"📦 محدودیت ارسال ویدیوی ایتا حدود {cap} مگابایت است. پست‌های بلندتر از این، "
        "به‌صورت خودکار «پارت‌پارت» ارسال می‌شوند. برای شورت‌ها و پست‌های کوچک‌تر هم "
        "می‌توانی دلخواه پارت‌بندی کنی (مثلاً پارت‌های ~۱ مگ).\n"
        "پارت‌ها را چطور تقسیم کنم؟\n"
        "۱) خودکار (به‌اندازهٔ لازم تقسیم شود تا هر پارت زیر سقف بماند)\n"
        "۲) بر اساس مدت زمان — مثال: «15 دقیقه»\n"
        "۳) بر اساس حجم — مثال: «18 مگ» یا «1 مگ»\n"
        f"شماره، یا مستقیم مثل «10 دقیقه» / «18 مگ» / «خودکار» را بفرست "
        f"(هر پارت همیشه زیر {cap} مگ نگه داشته می‌شود). برای لغو «لغو»."
    )


def _part_gap_menu_text() -> str:
    return (
        "↕️ چقدر بین پیام پارت («📦 پارت i از N») و کپشن/تگ فاصله بگذارم؟ "
        "(تعداد خط خالی)\n"
        "۰) بدون خط خالی (چسبیده)\n"
        "۱) یک خط خالی\n"
        "۲) دو خط خالی\n"
        "۳) سه خط خالی\n"
        "عدد ۰ تا ۳ را بفرست. برای لغو «لغو»."
    )


def _language_menu_text() -> str:
    lines = ["🌐 زبان کپشن را انتخاب کن (اختیاری):"]
    for i, (_, label) in enumerate(pv_downloader.LANGUAGE_OPTIONS, start=1):
        lines.append(f"{i}) {label}")
    lines.append("شماره را بفرست (مثال: «1») یا برای گذشتن/بدون کپشن «رد کردن». برای لغو «لغو».")
    return "\n".join(lines)


def _caption_length_menu_text() -> str:
    lines = ["✂️ کپشن کوتاه باشد یا بلند؟"]
    for i, (_, label) in enumerate(pv_downloader.CAPTION_LENGTH_OPTIONS, start=1):
        lines.append(f"{i}) {label}")
    lines.append("شماره را بفرست (مثال: «1») یا برای حالت بلند «رد کردن». برای لغو «لغو».")
    return "\n".join(lines)


def _kind_menu_text(request: Optional[PvDownloadRequest] = None) -> str:
    lines = ["🎞 چه نوع محتوایی می‌خواهی؟"]
    meta = request.entries if (request is not None and isinstance(request.entries, dict)) else {}

    def _meta_count(key: str) -> Optional[int]:
        if key not in meta:
            return None
        try:
            return int(meta.get(key) or 0)
        except (TypeError, ValueError):
            return None

    long_count = _meta_count("long_count")
    short_count = _meta_count("short_count")
    if long_count is not None or short_count is not None:
        parts = []
        if long_count is not None:
            parts.append(f"{long_count} ویدیوی بلند")
        if short_count is not None:
            parts.append(f"{short_count} شورت")
        lines.append("📊 این کانال " + " و ".join(parts) + " دارد.")
    else:
        count = _meta_count("header_count")
        if count:
            lines.append(f"📊 این کانال {count} پست دارد.")
        elif meta.get("counts_unavailable"):
            # The count could not be read (bot wall / transient).  Do not
            # dead-end: the user can still pick a kind, which is enumerated at
            # the range step; the real reason is shown honestly.
            note = meta.get("counts_unavailable")
            lines.append("ℹ️ الان نتوانستم تعداد پست‌های کانال را بخوانم" + (
                f" ({note})." if isinstance(note, str) else "."
            ) + " بااین‌حال نوع محتوا را انتخاب کن؛ در مرحلهٔ بعد دوباره تلاش می‌کنم.")
    for i, (_, label) in enumerate(pv_downloader.KIND_OPTIONS, start=1):
        lines.append(f"{i}) {label}")
    lines.append(
        "شماره را بفرست (مثال: «1») یا برای حالت لیستی/فرمی «فرم» را بفرست تا "
        "همهٔ گزینه‌های فعال حسابت را یک‌جا پر کنی. برای لغو «لغو»."
    )
    return "\n".join(lines)


def _download_intro_text() -> str:
    """Short Persian instructions shown before the download selection starts.

    Command-driven (item 2): a **link** starts a download; a **topic** is
    searched only through the explicit ``دانلود موضوع "..."`` command; anything
    else is ordinary chat.  Instagram support is currently disabled (item 7).
    """

    return (
        "🎬 راهنمای دانلود رسانه\n"
        "برای دانلود یکی از این راه‌ها را استفاده کن:\n"
        "۱) «لینک کانال/پست» را بفرست (یوتیوب یا هر سایت پشتیبانی‌شده)؛ خودم تشخیص "
        "می‌دهم که دانلود است و فرم را شروع می‌کنم.\n"
        "۲) برای جست‌وجوی موضوعی دستور «دانلود موضوع \"...\"» را بفرست (مثلاً "
        "«دانلود موضوع \"داستان‌های ترسناک\"»)؛ فوراً در یوتیوب جست‌وجو می‌کنم، بعد "
        "نوع (شورت/بلند) و ترتیب نتایج (پربازدید/پربازدید لایک/جدیدترین) و بازهٔ "
        "نتایج را می‌پرسم، سپس فهرست را نشانت می‌دهم.\n"
        "سپس کیفیت، نسبت شورت، تقسیم پارت، کپشن، مقصد و در پایان **روش ارسال** "
        "(۱) ارسال همهٔ پست‌ها یک‌جا — اول دانلود همه، بعد ارسال دونه‌به‌دونه، یا "
        "(۲) ارسال فوری — هر پست به‌محض دانلود شدن ارسال شود) را می‌پرسم. "
        "💡 اگر می‌خواهی همهٔ گزینه‌های فعال را یک‌جا پر کنی، همین اول کلمهٔ «فرم» را بفرست "
        "تا حالت لیستی/فرمی باز شود (گزینه‌های غیرفعالِ حساب تو در فرم نمایش داده نمی‌شود).\n"
        "(دانلود اینستاگرام فعلاً غیرفعال است.)"
    )


def _with_intro(text: str) -> str:
    return f"{_download_intro_text()}\n\n{text}"


def _count_menu_text(request: PvDownloadRequest) -> str:
    entries = _request_entries(request)
    meta = request.entries if isinstance(request.entries, dict) else {}
    plan_code = str(meta.get("plan") or subscriptions.default_pv_plan())
    allow_ranges = bool(subscriptions.pv_features(plan_code).get("posting_ranges", False))
    plan_title = subscriptions.PV_PLANS[plan_code]["title_fa"]
    total = max(1, len(entries))
    header_count = meta.get("header_count")
    try:
        header_count = int(header_count) if header_count else None
    except (TypeError, ValueError):
        header_count = None
    shown_total = header_count or total
    lines = [f"🔢 چند پست آخر را می‌خواهی؟ (۱ تا {shown_total})"]
    if header_count and header_count != total:
        lines.append(
            f"📊 این کانال {header_count} پست دارد؛ در حال حاضر {total} مورد فهرست شده."
        )
    # Subscription reminder: show the plan and how many posts the user may still
    # download this month, so an over-limit request is caught before it starts.
    remaining = meta.get("quota_remaining")
    if isinstance(remaining, int):
        lines.append(
            f"🏆 پلن «{plan_title}» — سقف مجاز ماهانه: {remaining} پست دیگر "
            "(درخواست بیشتر از این رد می‌شود)."
        )
    else:
        lines.append(f"🏆 پلن «{plan_title}» — دانلود نامحدود در این دوره.")
    if allow_ranges:
        lines.append(
            "مثال: «5» برای ۵ پست آخر؛ «فقط 30» برای فقط پست شماره ۳۰؛ "
            "«20 تا 50» یا «1,3-5» برای شماره‌های خاص؛ «همه» برای همه."
        )
    else:
        lines.append("مثال: «5» برای ۵ پست آخر؛ «فقط 30» برای فقط پست شماره ۳۰.")
        lines.append("انتخاب بازه‌ای («20 تا 50» یا «همه») در پلن نقره‌ای و طلایی فعال است.")
    # List the found posts (newest first) so the user can pick a range, but cap
    # the preview so the message stays within the Eitaa length limit.
    preview_limit = min(len(entries), 50)
    for i, entry in enumerate(entries[:preview_limit], start=1):
        lines.append(_entry_line(i, entry))
    if len(entries) > preview_limit:
        lines.append(f"… و {len(entries) - preview_limit} پست دیگر (برای همه «همه» را بفرست).")
    lines.append("برای اصلاح مرحلهٔ قبل «قبلی» و برای لغو «لغو» را بفرست.")
    return "\n".join(lines)


# How many posts of a chosen range are echoed in the list message before the
# user picks which ones to download (keeps the message under Eitaa's limit).
_WINDOW_PREVIEW_LIMIT = 50

# A topic search cannot return an unbounded number of posts; yt-dlp's flat
# search is capped (see ``pv_downloader.search``).  The range step for a search
# is therefore limited to this many results and says so honestly.
_SEARCH_MAX_RESULTS = 40


def _search_range_menu_text(request: PvDownloadRequest) -> str:
    """Range step for a **topic search** (no channel link) — ask how many of the
    matching results the user wants before the bot searches that many."""

    topic = str(request.source_ref or "").strip()
    entries = _request_entries(request)
    found = len(entries)
    kind = str((request.entries or {}).get("kind") or "")
    kind_label = {"short": "شورت", "long": "ویدیوی بلند"}.get(kind, "همه")
    lines = [
        f"🎯 مرتبط‌ترین نتایج یوتیوب برای «{topic}» ({kind_label}):",
        f"در جست‌وجوی اولیه {found} مورد پیدا کردم (هر جست‌وجو حداکثر {_SEARCH_MAX_RESULTS} نتیجه).",
        "چند نتیجه یا کدام بازه را می‌خواهی؟ مثال: «20» یعنی ۲۰ نتیجهٔ اول؛ "
        "«10 تا 30» یعنی نتایج ۱۰ تا ۳۰؛ «همه» یعنی همه.",
        "به تعداد بازه‌ای که بدهی همان‌ها را از یوتیوب می‌آورم و فهرست می‌کنم تا انتخاب کنی. "
        "برای لغو «لغو».",
    ]
    return "\n".join(lines)


def _sort_menu_text(request: PvDownloadRequest) -> str:
    """Ask how a **topic search** should be ordered (Section 3)."""

    topic = str(request.source_ref or "").strip()
    kind = str((request.entries or {}).get("kind") or "")
    kind_label = {"short": "شورت", "long": "ویدیوی بلند"}.get(kind, "همه")
    lines = [
        f"🔀 نتایج «{topic}» ({kind_label}) را چطور مرتب کنم؟",
        "",
    ]
    for i, (_, label) in enumerate(pv_downloader.SEARCH_SORTS, start=1):
        lines.append(f"{i}) {label}")
    lines += [
        "",
        "شماره یا نام گزینه را بفرست (پیشنهاد: «1» یعنی بیشترین بازدید — "
        "نتایج کم‌بازدید خودکار حذف می‌شوند).",
        "برای لغو «لغو».",
    ]
    return "\n".join(lines)


def _ratio_menu_text() -> str:
    """Ask for a Short's output aspect ratio (Section 3)."""

    lines = ["🖼 نسبت (ابعاد) ویدیوی شورت را انتخاب کن:"]
    for i, (_, label) in enumerate(pv_downloader.RATIO_OPTIONS, start=1):
        lines.append(f"{i}) {label}")
    lines.append(
        "شماره یا نام گزینه را بفرست (مثال: «1»). شورت‌های افقی به‌طور پیش‌فرض "
        "عمودی (۹:۱۶) می‌شوند؛ برای مربع یا افقی، شمارهٔ همان گزینه را بفرست. "
        "برای لغو «لغو»."
    )
    return "\n".join(lines)


def _range_menu_text(request: PvDownloadRequest) -> str:
    """Ask the user to pick the post range (window) before the list is shown."""

    if getattr(request, "source_kind", None) == "search":
        return _search_range_menu_text(request)

    entries = _request_entries(request)
    total = len(entries)
    meta = request.entries if isinstance(request.entries, dict) else {}
    enumerated_all = bool(meta.get("enum_all"))
    header_count = meta.get("header_count")
    try:
        header_count = int(header_count) if header_count else None
    except (TypeError, ValueError):
        header_count = None
    if total <= 0:
        head = "🎯 اول بازهٔ پست‌ها را انتخاب کن (شماره‌ها از جدید به قدیم؛ ۱ = جدیدترین)."
    elif header_count and header_count != total:
        head = (
            "🎯 اول بازهٔ پست‌ها را انتخاب کن (شماره‌ها از جدید به قدیم؛ ۱ = جدیدترین پست).\n"
            f"📊 پل صفحهٔ یوتیوب کانال را باز کرد و طبق آن {header_count} پست دارد؛ "
            f"در حال حاضر {total} مورد فهرست شده (۱ تا {total})."
        )
    else:
        shown_total = header_count if header_count else total
        source = (
            "این کانال را کامل از پل بررسی کردم"
            if enumerated_all
            else "این کانال"
        )
        head = (
            "🎯 اول بازهٔ پست‌ها را انتخاب کن (شماره‌ها از جدید به قدیم؛ ۱ = جدیدترین پست).\n"
            f"📊 {source} و {shown_total} پست دارد (۱ تا {shown_total})."
        )
    lines = [
        head,
        "مثال: «500 تا 600» یعنی پست‌های ۵۰۰ تا ۶۰۰؛ یا «20» یعنی ۲۰ پست آخر؛ "
        "«همه» یعنی همهٔ پست‌ها.",
        "پس از انتخاب بازه، فهرست همان بازه را نشان می‌دهم تا از داخلش انتخاب کنی. "
        "برای لغو «لغو».",
    ]
    return "\n".join(lines)


async def _prepare_range_entries(request: PvDownloadRequest, kind: str) -> bool:
    """Enumerate the **whole** channel through the bridge before the range step.

    The user asked that after sending a channel link the bot reports every
    existing post so a range can be chosen accurately.  Returns ``True`` when a
    fresh full list was fetched (the caller falls back to the first probe list
    otherwise, so a failure never blocks the form).
    """

    if request.source_kind != "url" or not request.source_ref:
        return False
    try:
        resolved = await pv_downloader.probe_kind(
            request.source_ref, kind=kind or "any", limit=0
        )
    except Exception:  # noqa: BLE001 - never break the form on a probe error
        resolved = {"ok": False}
    entries = (
        [e for e in (resolved.get("entries") or []) if isinstance(e, dict)]
        if resolved.get("ok")
        else []
    )
    if not entries and str(kind or "any") != "any":
        # The requested tab may not exist (e.g. a shorts-only channel asked for
        # long videos).  Enumerate the base channel so the user still sees the
        # real total and can choose; nothing is invented.
        try:
            resolved = await pv_downloader.probe_kind(request.source_ref, kind="any", limit=0)
        except Exception:  # noqa: BLE001
            resolved = {"ok": False}
        entries = (
            [e for e in (resolved.get("entries") or []) if isinstance(e, dict)]
            if resolved.get("ok")
            else []
        )
    if not entries:
        # Last resort: at least report the channel's real total so the range
        # menu stays honest even when the entry list could not be read.
        try:
            total = await pv_downloader.channel_post_count(request.source_ref)
        except Exception:  # noqa: BLE001
            total = {"ok": False}
        if total.get("ok"):
            meta = dict(request.entries or {})
            meta["header_count"] = int(total["count"])
            request.entries = meta
        return False
    meta = dict(request.entries or {})
    meta["entries"] = entries
    meta["enum_all"] = bool(resolved.get("capped") is False)
    header_count = resolved.get("header_count")
    if not header_count:
        header_count = len(entries)
    try:
        meta["header_count"] = int(header_count)
    except (TypeError, ValueError):
        pass
    request.entries = meta
    if resolved.get("title"):
        request.source_title = resolved.get("title")
    request.total_items = len(entries)
    return True


def _resolve_window(text: str, total: int) -> Optional[List[int]]:
    """Resolve the user's range input into 1-based absolute post indices.

    Accepts ``500 تا 600`` / ``500-600`` (a range), ``1,3-5`` (indices), a bare
    number ``20`` (the newest 20) or ``همه`` (all posts).  Values are clamped to
    ``1..total``; returns ``None`` when nothing valid was given.
    """

    if total <= 0:
        return None
    raw = _normalize_persian(text).casefold()
    if raw in _ALL_WORDS:
        return list(range(1, total + 1))
    if "," in raw or re.search(r"\d+\s*(?:-|–|—|تا|to)\s*\d+", raw):
        picked = _parse_selection(text, total)
        return picked or None
    match = re.search(r"\d+", raw)
    if not match:
        return None
    value = int(match.group(0))
    if value <= 0:
        return None
    return list(range(1, min(value, total) + 1))


def _requested_end(text: str, total: int) -> int:
    """Highest absolute post index referenced by a range input (0 = none).

    Used to decide whether more of the channel must be enumerated before the
    window can be listed (e.g. «500 تا 600» needs at least 600 entries).
    """

    raw = _normalize_persian(text).casefold()
    if raw in _ALL_WORDS:
        return total
    values = [int(n) for n in re.findall(r"\d+", raw) if n]
    return max(values) if values else 0


def _window_indices(request: PvDownloadRequest) -> List[int]:
    """Return the stored post range for a request (sanitised), or ``[]``."""

    meta = request.entries if isinstance(request.entries, dict) else {}
    raw = meta.get("window")
    if not isinstance(raw, list):
        return []
    out: List[int] = []
    for value in raw:
        try:
            idx = int(value)
        except (TypeError, ValueError):
            continue
        if idx not in out:
            out.append(idx)
    return out


def _window_list_text(request: PvDownloadRequest, window: List[int]) -> str:
    """List the posts inside the chosen range and ask which ones to download."""

    entries = _request_entries(request)
    total = len(entries)
    shown = [i for i in window if 1 <= i <= total]
    if not shown:
        return _range_menu_text(request)
    lo, hi = min(shown), max(shown)
    label = "نتایج بازهٔ" if getattr(request, "source_kind", None) == "search" else "پست‌های بازهٔ"
    lines = [f"📋 {label} {lo} تا {hi} ({len(shown)} مورد):"]
    for abs_idx in shown[: _WINDOW_PREVIEW_LIMIT]:
        lines.append(_entry_line(abs_idx, entries[abs_idx - 1]))
    if len(shown) > _WINDOW_PREVIEW_LIMIT:
        lines.append(
            f"… و {len(shown) - _WINDOW_PREVIEW_LIMIT} مورد دیگر "
            "(می‌توانی شمارهٔ هرکدام از بازه را مستقیم بفرستی)."
        )
    lines.append(
        "کدام‌ها را دانلود کنم؟ یک شماره (مثلاً «550»)، چند شماره/بازه («500 تا 510») "
        "یا «همه» (همهٔ همین بازه)."
    )
    lines.append("برای اصلاح بازه «قبلی» و برای لغو «لغو» را بفرست.")
    return "\n".join(lines)


def _record_stage(request: PvDownloadRequest) -> None:
    """Push the current menu status onto the form's history stack (for «قبلی»)."""

    meta = dict(request.entries or {})
    history = meta.get("stage_history")
    if not isinstance(history, list):
        history = []
    current = str(request.status or "")
    if current and (not history or history[-1] != current):
        history = (history + [current])[-20:]
    meta["stage_history"] = history
    request.entries = meta


def _go_back(request: PvDownloadRequest) -> Optional[str]:
    """Pop the form history and return the previous status (or ``None``)."""

    meta = dict(request.entries or {})
    history = meta.get("stage_history")
    if not isinstance(history, list) or not history:
        return None
    previous = str(history.pop() or "")
    meta["stage_history"] = history
    request.entries = meta
    if not previous:
        return None
    request.status = previous
    return previous


def _selection_confirm_text(chosen: List[Dict[str, Any]], *, limit: int = 40) -> str:
    """Echo the selected posts so a large range is listed before download starts."""

    if len(chosen) <= 1:
        return ""
    lines = [f"📋 پست‌های انتخابی ({len(chosen)} مورد):"]
    for i, entry in enumerate(chosen[:limit], start=1):
        title = str(entry.get("title") or entry.get("url") or "بدون عنوان")[:70]
        lines.append(f"{i}) {title}")
    if len(chosen) > limit:
        lines.append(f"… و {len(chosen) - limit} پست دیگر.")
    return "\n".join(lines)


def _header_menu_text() -> str:
    return (
        "🔗 آیا پیش از فرستادن هر فایل، یک پیام شامل عنوان و لینک پست ارسال شود؟\n"
        "۱) بله (عنوان + لینک قبل از فایل)\n"
        "۲) نه (فقط خود فایل)\n"
        "شماره یا «بله/نه» را بفرست. برای اصلاح «قبلی» و برای لغو «لغو»."
    )


async def refresh_joined_destinations(wait_seconds: float = 4.0) -> List[Dict[str, Any]]:
    """Ask the bridge to re-read the account's real groups/channels right now.

    Called every time a user chooses «ارسال به مخزن مشخص» so the destination
    list is refreshed from the signed-in Eitaa Web session (all joined groups
    and channels) instead of relying only on an old snapshot.  If the bridge is
    not running or does not answer in time, the current honest snapshot is
    returned.
    """

    state = bridge_service.read_bridge_state()
    alive = bool(state.get("pid") or str(state.get("status") or "") == "running")
    if alive:
        try:
            item = bridge_service.enqueue_action(None, {"action": "refresh_dialogs"})
            item_id = str(item.get("id") or "")
            if item_id and item.get("queued"):
                deadline = time.monotonic() + max(0.5, float(wait_seconds or 0.5))
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.2)
                    res = bridge_service.read_outbox_result(item_id)
                    if res is not None:
                        break
                    cur = bridge_service.read_bridge_state()
                    if cur.get("dialogs_updated_at") != state.get("dialogs_updated_at"):
                        break
        except Exception as exc:  # pragma: no cover - refresh must never break flow
            logger.debug("Destination refresh failed: %s", exc)
    return joined_destinations()


def _destination_menu_text() -> str:
    return (
        "📤 آیا فایل‌ها به یک گروه/کانال مقصد ارسال شوند؟\n"
        "۱) بله (فهرست گروه‌ها/کانال‌هایی که ربات عضو آن‌هاست را نشان می‌دهم تا یکی را انتخاب کنی)\n"
        "۲) نه، همین پیوی خودت\n"
        "شماره یا «بله/نه» را بفرست. برای اصلاح «قبلی» و برای لغو «لغو»."
    )


def _tag_menu_text() -> str:
    return (
        "🏷 متنی که می‌خواهی زیر کپشن بگذارم (تگ/امضا/هشتگ‌ها) را بفرست.\n"
        "برای بدون تگ «بدون تگ» را بفرست. برای لغو «لغو»."
    )


def _tag_gap_menu_text() -> str:
    return (
        "↕️ چقدر بین کپشن و تگ فاصله بگذارم؟ (تعداد خط خالی)\n"
        "۰) بدون خط خالی (تگ در خط بعد)\n"
        "۱) یک خط خالی\n"
        "۲) دو خط خالی\n"
        "۳) سه خط خالی\n"
        "عدد ۰ تا ۳ را بفرست. برای لغو «لغو»."
    )


_TAG_GAP_WORDS = {
    "بدون": 0, "بدون فاصله": 0, "بی فاصله": 0, "هم خط": 0, "همخط": 0,
    "هیچ": 0, "none": 0,
    "یک": 1, "یک خط": 1, "یه": 1, "یه خط": 1,
    "دو": 2, "دو خط": 2,
    "سه": 3, "سه خط": 3,
}


def _resolve_blank_lines(text: str) -> Optional[int]:
    """Blank lines (0..3) between caption and tag from the user's answer."""

    raw = _normalize_persian(text).casefold().strip()
    if not raw:
        return None
    if raw in _TAG_GAP_WORDS:
        return _TAG_GAP_WORDS[raw]
    match = re.fullmatch(r"([0-9۰-۹]+)", raw)
    if match:
        digits = str(match.group(1))
        digits = digits.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789"))
        if digits.isdigit() and 0 <= int(digits) <= 3:
            return int(digits)
    return None


def _send_strategy_menu_text() -> str:
    """The requested send-strategy question (asked at the end of the form)."""

    default = pv_downloader.send_strategy_default()
    lines = [
        "🚚 روش ارسال پست‌ها را انتخاب کن:",
        "",
    ]
    for index, (key, label) in enumerate(pv_downloader.SEND_STRATEGY_OPTIONS, start=1):
        note = " (پیش‌فرض)" if key == default else ""
        lines.append(f"{index}) {label}{note}")
    lines.append("")
    lines.append(
        "در حالت «فوری»، هر پستی که دانلود شود بی‌درنگ برای ارسال صف می‌شود "
        "(بدون صبر برای پایان دانلود بقیهٔ پست‌ها). پست‌های پارت‌بندی‌شده همیشه "
        "«همه یک‌جا» می‌مانند تا همهٔ پارت‌ها کامل دانلود شوند. "
        "برای پیش‌فرض «رد کردن» و برای لغو «لغو» را بفرست."
    )
    return "\n".join(lines)


def _resolve_send_strategy(text: str) -> Optional[str]:
    """Map the user's answer to a send-strategy key (None when unrecognised)."""

    matched = _match_option(text, pv_downloader.SEND_STRATEGY_OPTIONS)
    if matched:
        return matched
    return pv_downloader.normalize_send_strategy(text)


_YES_WORDS = {"1", "۱", "بله", "اره", "آره", "بلی", "yes", "y", "true", "بعد", "باشه"}
_NO_WORDS = {"2", "۲", "نه", "خیر", "no", "n", "false", "نمیخوام", "نمی‌خواهم"}
_SKIP_WORDS = {
    "رد", "رد کردن", "ردکن", "skip", "پیشفرض", "پیش فرض", "بدون", "بدون کپشن",
    "فرقی ندارد", "فرقی نداره", "هیچ", "هیچکدام", "هیچ کدام",
}
# Destination link/username patterns (Eitaa public links and @usernames).
_GROUP_LINK_RE = re.compile(
    r"(?:eitaa\.com/|eitaa\.me/|eitaa\.ir/|@)([A-Za-z0-9_]{3,})", re.IGNORECASE
)


def _yesno(text: str) -> Optional[bool]:
    raw = _normalize_persian(text).casefold().strip()
    if raw in _YES_WORDS:
        return True
    if raw in _NO_WORDS:
        return False
    return None


def _is_skip(text: str) -> bool:
    return _normalize_persian(text).casefold() in {
        _normalize_persian(w).casefold() for w in _SKIP_WORDS
    }


_AUTO_PARTS_WORDS = {
    "1", "۱", "خودکار", "auto", "اتومات", "اتوماتیک", "خودم", "پیشفرض",
    "پیش فرض", "تقسیم خودکار", "هیچ", "فرقی ندارد", "فرقی نداره",
}
_MB_PART_MARKERS = ("مگ", "mb", "mbyte", "megabyte")
_MIN_PART_MARKERS = ("دقیقه", "دقیقهای", "دقیقه ای", "دقیقە", "min", "minute", "دقیقه‌ای")


def _needs_part_question(request: PvDownloadRequest) -> bool:
    """Ask the part-size question for long content AND shorts.

    Both kinds are asked so the user can choose how to divide the parts — and,
    for shorts (or any small/under-cap file), can even divide the post into
    chosen part sizes (e.g. ~1 MB parts).  A file over the upload cap is always
    split automatically regardless of this question.
    """

    entries = request.entries if isinstance(request.entries, dict) else {}
    kind = str(entries.get("kind") or "").strip().lower()
    if kind in ("short", "long"):
        return True
    return bool(entries.get("single_long"))


def _resolve_parts(text: str) -> Optional[Dict[str, Any]]:
    """Parse the part-size answer into a mode dict.

    Returns ``{"part_mode": "auto"}``, ``{"part_mode": "minutes",
    "part_minutes": N}``, ``{"part_mode": "mb", "part_mb": N}`` or an ``{"ask":
    ...}`` hint when a bare menu number is sent; ``None`` when unparsable.
    """

    raw = _normalize_persian(text).casefold().strip()
    if not raw:
        return None
    if raw in _AUTO_PARTS_WORDS:
        return {"part_mode": "auto"}
    if raw in {"2", "۲"}:
        return {"ask": "minutes"}
    if raw in {"3", "۳"}:
        return {"ask": "mb"}
    cap = max(1, int(settings.PV_DOWNLOAD_PART_MAX_MB or 20))
    match = re.search(r"(\d+(?:[.,]\d+)?)", raw)
    if not match:
        return None
    try:
        value = float(match.group(1).replace(",", "."))
    except ValueError:
        return None
    has_mb = any(marker in raw for marker in _MB_PART_MARKERS)
    has_min = any(marker in raw for marker in _MIN_PART_MARKERS)
    if has_mb and not has_min:
        return {"part_mode": "mb", "part_mb": min(max(value, 1.0), float(cap))}
    if has_min and not has_mb:
        return {
            "part_mode": "minutes",
            "part_minutes": min(max(value, 1.0), 600.0),
        }
    # A bare number is treated as minutes (the most intuitive reading).
    return {"part_mode": "minutes", "part_minutes": min(max(value, 1.0), 600.0)}


def _destination_keys(link: str) -> Dict[str, str]:
    """Extract candidate username / numeric peer keys from a destination link."""

    raw = _normalize_persian(link).strip()
    keys = {"raw": raw, "username": "", "peer": ""}
    username = ""
    match = _GROUP_LINK_RE.search(str(link or ""))
    if match:
        username = match.group(1)
    elif raw.startswith("@") and len(raw) > 1:
        username = raw.lstrip("@").strip()
    elif re.fullmatch(r"[A-Za-z0-9_]{3,}", raw):
        username = raw
    if username.casefold() in {"joinchat", "addstickers", "join", "invite"}:
        # Invite/join links have no public username to match; fall back to an
        # exact peer/title match, otherwise fail honestly.
        username = ""
    keys["username"] = username
    numeric = re.sub(r"[^\d-]", "", raw)
    if re.fullmatch(r"-?\d{4,}", numeric or ""):
        keys["peer"] = numeric
    return keys


def _dest_from_dialog(dialog: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "ok": True,
        "peer_id": str(dialog.get("peer_id") or "").strip(),
        "title": str(dialog.get("title") or "").strip(),
        "type": str(dialog.get("type") or "group"),
        "username": dialog.get("username"),
    }


def resolve_destination(link: str) -> Dict[str, Any]:
    """Resolve a destination link/username/title to a bridge dialog peer id.

    Uses ONLY the signed-in bridge's live dialog list (groups/channels the bot
    is already a member of); it never invents a peer.  The caller is expected
    to have told the user to add the bot to the target first.
    """

    state = bridge_service.read_bridge_state()
    dialogs = [d for d in (state.get("dialogs") or []) if isinstance(d, dict)]
    keys = _destination_keys(link)
    uname = keys["username"].casefold()
    if uname:
        for dialog in dialogs:
            if str(dialog.get("username") or "").lstrip("@").casefold() == uname:
                return _dest_from_dialog(dialog)
    if keys["peer"]:
        for dialog in dialogs:
            if str(dialog.get("peer_id") or "").strip() == keys["peer"]:
                return _dest_from_dialog(dialog)
    raw = keys["raw"].casefold()
    if raw and not raw.startswith("http") and not raw.startswith("@"):
        for dialog in dialogs:
            if str(dialog.get("title") or "").strip().casefold() == raw:
                return _dest_from_dialog(dialog)
    return {
        "ok": False,
        "error": "destination_not_found",
        "dialogs_available": len(dialogs),
    }


def joined_destinations() -> List[Dict[str, Any]]:
    """All group/channel dialogs the signed-in bridge account is a member of.

    Private user chats are never returned (the bot must not deliver a download
    into an arbitrary person's DM).  The list is drawn ONLY from the live bridge
    state file, so it is an honest snapshot of the real joined groups/channels.
    """

    state = bridge_service.read_bridge_state()
    out: List[Dict[str, Any]] = []
    for dialog in state.get("dialogs") or []:
        if not isinstance(dialog, dict):
            continue
        peer_id = str(dialog.get("peer_id") or "").strip()
        if not peer_id:
            continue
        if str(dialog.get("type") or "group") == "user":
            continue
        out.append(
            {
                "peer_id": peer_id,
                "title": str(dialog.get("title") or "").strip() or peer_id,
                "type": str(dialog.get("type") or "group"),
                "username": dialog.get("username"),
            }
        )
    return out


def _destination_from_choice(text: str) -> Optional[Dict[str, Any]]:
    """Resolve a bare menu number into one of the joined destinations.

    Lets the user pick a joined group/channel by its number in the picker list
    instead of typing a link.  Returns ``None`` when the text is not a pure
    number or is out of range (the caller then falls back to link resolution).
    """

    raw = _normalize_persian(text).strip().translate(_DIGIT_TRANS)
    if not re.fullmatch(r"\d+", raw):
        return None
    index = int(raw)
    destinations = joined_destinations()
    if 1 <= index <= len(destinations):
        return _dest_from_dialog(destinations[index - 1])
    return None


def _destination_picker_text() -> str:
    """Show the complete list of joined groups/channels to pick as destination.

    Implements the "always keep checking the groups the account is a member of"
    requirement: the user gets every joined group/channel and can pick one by
    number, or still paste an invite link/@username.
    """

    destinations = joined_destinations()
    lines = [
        "📌 یکی از گروه‌ها/کانال‌های زیر را انتخاب کن (فقط گفتگوهایی که حساب ربات "
        "عضو آن‌هاست نمایش داده می‌شوند). شمارهٔ آن را بفرست، یا لینک/آیدی (‎@username) "
        "را مستقیم بفرست.",
    ]
    if not destinations:
        lines.append(
            "⛔ در حال حاضر هیچ گروه/کانالی در فهرست حساب ربات پیدا نشد. مطمئن شوید پل "
            "روشن و وارد حساب است و ربات در گروه/کانال مقصد عضو است، سپس دوباره تلاش کنید."
        )
    else:
        for i, dest in enumerate(destinations, start=1):
            kind = "کانال" if dest.get("type") == "channel" else "گروه"
            uname = f" (@{dest['username']})" if dest.get("username") else ""
            lines.append(f"{i}) [{kind}] {dest['title']}{uname}")
        lines.append(
            "مثال: شمارهٔ «3» را بفرست. اگر ربات را همین حالا اضافه کردید، چند لحظه صبر "
            "کنید، سپس «قبلی» و دوباره «بله» را بفرستید تا فهرست تازه شود."
        )
    lines.append("برای لغو «لغو». برای بازگشت به مرحلهٔ قبل «قبلی» را بفرست.")
    return "\n".join(lines)


_KIND_SHORT_WORDS = ("shorts", "شورت", "short")
_KIND_LONG_WORDS = ("long", "لانگ", "بلند", "ویدیو بلند")
_KIND_ANY_WORDS = ("هر دو", "هردو", "both", "همه")


def _kind_hint(text: str) -> Optional[str]:
    low = _normalize_persian(text).casefold()
    if not low:
        return None
    if any(word in low for word in _KIND_ANY_WORDS):
        return "any"
    if any(word in low for word in _KIND_SHORT_WORDS):
        return "short"
    if any(word in low for word in _KIND_LONG_WORDS):
        return "long"
    return None


def _request_entries(request: PvDownloadRequest) -> List[Dict[str, Any]]:
    raw = (request.entries or {}).get("entries") or []
    return [e for e in raw if isinstance(e, dict)]


_ALL_WORDS = {"همه", "همش", "all", "کل", "هرهمه"}
# A *single* post is requested explicitly (e.g. «فقط 30» / «شماره ۳۰» / «پست
# 30» / «#30») so a bare number keeps meaning "the last N" and is never
# silently re-interpreted as item #N.
_SINGLE_KEYWORDS = (
    "فقط", "شماره", "پست", "ویدیو", "ویدئو", "فیلم", "کلیپ", "آیتم", "ایتم",
    "قسمت", "number", "item", "#",
)


def _classify_count_input(text: str) -> str:
    """Classify the user's count/selection input.

    Returns one of ``all`` (همه), ``range`` (comma list / ``A تا B``),
    ``single`` (explicit one post), ``count`` (a bare number = the last N) or
    ``invalid``.  Used to gate range selections by subscription plan.
    """

    raw = _normalize_persian(text).casefold()
    if raw in _ALL_WORDS:
        return "all"
    if "," in raw or re.search(r"\d+\s*(?:-|–|—|تا|to)\s*\d+", raw):
        return "range"
    if not re.search(r"\d+", raw):
        return "invalid"
    if any(word in raw for word in _SINGLE_KEYWORDS):
        return "single"
    return "count"


def _resolve_count(
    text: str,
    entries: List[Dict[str, Any]],
    *,
    allow_ranges: bool = True,
) -> List[Dict[str, Any]]:
    """Resolve the user's count/selection into a concrete entry list.

    Accepts ``5`` (the 5 newest), ``فقط 30`` / ``شماره ۳۰`` (only post #30),
    ``1,3-5`` / ``همه`` (explicit indices on the discovered+filtered list) —
    never invents entries.  ``allow_ranges=False`` (a plan without
    ``posting_ranges``) rejects range/all selections while still allowing a
    plain count and a single post.
    """

    if not entries:
        return []
    kind = _classify_count_input(text)
    if kind in ("all", "range"):
        if not allow_ranges:
            return []
        picked = _parse_selection(text, len(entries))
        if not picked:
            return []
        return [entries[i - 1] for i in picked if 1 <= i <= len(entries)]
    match = re.search(r"\d+", _normalize_persian(text))
    if not match:
        return []
    value = int(match.group(0))
    if value <= 0:
        return []
    if kind == "single":
        return [entries[value - 1]] if 1 <= value <= len(entries) else []
    return entries[: min(value, len(entries))]


def _is_cancel(text: str) -> bool:
    low = _normalize_persian(text).casefold()
    return low in {_normalize_persian(w).casefold() for w in _CANCEL_WORDS}


def _is_back(text: str) -> bool:
    """True only for an exact back/undo command (never partial)."""

    low = _normalize_persian(text).casefold()
    return low in {_normalize_persian(w).casefold() for w in _BACK_WORDS}


def _is_help_request(text: str) -> bool:
    """True only for an exact ``کمک``/``HELP``-style match (never partial)."""

    low = _normalize_persian(text).casefold()
    return low in {_normalize_persian(w).casefold() for w in _HELP_WORDS}


def _reset_greeting_text(settings_row: PrivateChatSetting) -> str:
    """A short "reset + hello" message queued when an admin clears a user."""

    lines = [
        "♻️ هربی ریست شد.",
        "سلام! من «هربی» هستم، دستیار هوشمند این حساب. حافظهٔ گفتگو و هر فرایند "
        "نیمه‌کارهٔ قبلی پاک شد و از نو شروع می‌کنیم.",
    ]
    if bool(getattr(settings_row, "ai_enabled", True)):
        lines.append("هر سؤالی داری بپرس؛ مثلاً می‌توانم تحلیل کنم، جست‌وجوی وب کنم یا عکس بسازم.")
    if bool(getattr(settings_row, "downloader_enabled", False)) and bool(
        settings.PV_DOWNLOADER_ENABLED
    ):
        lines.append("برای دانلود ویدیو کافی است لینک بفرستی.")
    lines.append("برای دیدن همهٔ کارها کلمهٔ «راهنما» را بفرست.")
    return "\n".join(lines)


def _download_commands_text(settings_row: PrivateChatSetting) -> str:
    """A short, exact list of downloader commands (item 2)."""

    lines = [
        "🎬 برای دانلود، این دستورها را بفرست:",
        "۱) **لینک** کانال یا پست را بفرست (مثلاً «پست‌های https://www.youtube.com/@Kanal» "
        "یا «دانلود https://youtu.be/XXXX»)؛ خودم تشخیص می‌دهم که دانلود است.",
        "۲) **دانلود موضوع \"...\"** — مثلاً «دانلود موضوع \"داستان‌های ترسناک\"»؛ فوراً در "
        "یوتیوب جست‌وجو می‌کنم، بعد نوع (شورت/بلند) و بازه را می‌پرسم.",
    ]
    if bool(getattr(settings_row, "ai_enabled", True)):
        lines.append(
            "برای سؤال یا گفتگوی عادی فقط پیامت را بنویس (نیازی به دستور دانلود نیست)."
        )
    lines.append("برای دیدن همهٔ امکانات کلمهٔ «راهنما» را بفرست.")
    return "\n".join(lines)


def _help_text(settings_row: PrivateChatSetting) -> str:
    """Short Persian guide for the PV chatbot and media downloader."""

    lines = [
        "🧭 راهنمای هربی در پیوی",
        "من دستیار هوشمند این حساب هستم. اینها کارهایی است که می‌توانم انجام دهم:",
    ]
    if bool(getattr(settings_row, "ai_enabled", True)):
        lines.append(
            "۱) 💬 گفتگو/چت‌بات: هر سؤال یا پیامی بفرستی با هوش مصنوعی محلی جواب می‌دهم "
            "و در صورت نیاز موضوع‌های روز را در وب جست‌وجو می‌کنم."
        )
        lines.append(
            "🎨 ساخت تصویر: بنویس «عکس بساز: یک گربه فضانورد» یا روی یک پیام ریپلای کن و "
            "بنویس «عکس بساز» تا همان پیام را به تصویر تبدیل کنم. تصویر با یک پیام تقدیم "
            "کوتاه برایت ارسال می‌شود (در پلن‌های برنزی به بالا)."
        )
        lines.append(
            "🖼 تجزیه و تحلیل رسانه: عکس و ویدیو را خودم به‌طور خودکار تحلیل می‌کنم؛ "
            "برای گیف و استیکر اول می‌پرسم و با «بله» تحلیل می‌کنم (یا در کپشن بنویس "
            "«تجزیه کن»). پیام‌های صوتی هم به متن تبدیل و مثل یک پیام متنی پاسخ داده می‌شوند."
        )
    else:
        lines.append("۱) 💬 گفتگو/چت‌بات: در حال حاضر غیرفعال است.")
    if bool(getattr(settings_row, "downloader_enabled", False)) and bool(settings.PV_DOWNLOADER_ENABLED):
        lines.append(
            "۲) 🎬 دانلود ویدیو (دستوری): «لینک کانال/پست» را بفرست تا فرم دانلود را شروع "
            "کنم؛ برای جست‌وجوی موضوعی دستور «دانلود موضوع \"...\"» را بفرست. "
            "سپس نوع (شورت/ویدیوی بلند)، **بازهٔ پست‌ها** (مثلاً «500 تا 600»، یا «20» "
            "یعنی ۲۰ پست آخر، یا «همه») را انتخاب می‌کنی، بعد **فهرست همان بازه** را نشان "
            "می‌دهم و از داخلش با شمارهٔ پست (تکی مثل «550»، چند/گروهی مثل «500 تا 510»، "
            "یا «همه») انتخاب می‌کنی. "
            "انتخاب بازه در پلن نقره‌ای و طلایی فعال است (پلن‌های پایین‌تر عدد/تک‌پست دارند). "
            "کیفیت، نحوهٔ تقسیم پارت‌ها برای ویدیوهای بلند (خودکار/بر اساس دقیقه/بر اساس مگ)، "
            "زبان کپشن (اختیاری)، اینکه پیام لینک قبل از فایل بیاید یا نه (اختیاری)، "
            "مقصد (همین پیوی یا یک گروه/کانال) و متن تگ. "
            "کیفیت را یک پله بالاتر از انتخاب تو دانلود می‌کنم چون ایتا ویدیو را فشرده "
            "می‌کند، تا همان کیفیتی که خواستی به دستت برسد. دانلود اینستاگرام فعلاً غیرفعال است."
        )
        lines.append(
            "🪙 هرباکس: هر دانلود به‌اندازهٔ فهرست قیمت هرباکس کم می‌کند و هرباکس فقط پس از "
            "ارسال واقعی کسر می‌شود (شورت/بلند؛ بلند به‌ازای هر پارت). فهرست قیمت در "
            "داشبورد کنار «اشتراک‌ها» است."
        )
        lines.append(
            "↩️ اصلاح و بازگشت: در هر مرحله از فرم، با فرستادن «قبلی» (یا «بازگشت») به مرحلهٔ "
            "قبل برمی‌گردی و می‌توانی انتخاب‌ات را عوض کنی."
        )
        lines.append(
            "🏆 سقف پلن: پیش از هر دانلود، سقف مجاز پلن و تعداد باقی‌ماندهٔ پست‌ها را نشان "
            "می‌دهم. اگر بیش از باقی‌مانده درخواست کنی، به‌جای شروع، مقدار مجاز را اعلام می‌کنم."
        )
        lines.append(
            "۳) ✍️ کپشن و لینک (اختیاری): در فرم می‌توانی زبان کپشن را انتخاب کنی یا «رد کنی» "
            "(بدون کپشن)، و انتخاب کنی که پیامِ عنوان+لینک پیش از فایل ارسال شود یا نه؛ متن تگ هم زیر کپشن قرار می‌گیرد."
        )
        lines.append(
            "۴) 📤 مقصد ارسال (اختیاری): می‌توانی فایل‌ها را به یک گروه/کانال بفرستی. "
            "برای این کار اول ربات (HERBIE) را داخل آن گروه/کانال اضافه کن (برای کانال باید "
            "ادمین با اجازهٔ ارسال باشم)؛ سپس من فهرست همهٔ گروه‌ها/کانال‌هایی که ربات عضو "
            "آن‌هاست را نشان می‌دهم و کافی است شمارهٔ مقصد را بفرستی (یا لینک/آیدی آن را)."
        )
        lines.append(
            "۵) 📦 پارت‌پارت‌کردن: ایتا ویدیوی بزرگ‌تر از حدود ۲۰ مگابایت را نمی‌پذیرد؛ "
            "هر پست بزرگ‌تر از این حد **به‌صورت اجباری** به چند پارت تقسیم و پشت‌سرهم ارسال "
            "می‌شود. برای ویدیوهای بلند، در فرم می‌پرسم که پارت‌ها بر اساس چند «دقیقه» یا چند "
            "«مگ» باشد (یا «خودکار») و هر پارت همیشه زیر سقف ۲۰ مگ نگه داشته می‌شود."
        )
        lines.append(
            "۶) 🚚 روش ارسال: در پایان فرم می‌پرسم پست‌ها را «یک‌جا» بفرستم (اول دانلود همهٔ "
            "پست‌ها، بعد ارسال دونه‌به‌دونه) یا «فوری» (هر پست به‌محض دانلود شدن، برای ارسال "
            "صف شود — مناسب پست عجله‌ای). پست‌های پارت‌بندی‌شده همیشه حالت «یک‌جا» را دارند "
            "تا همهٔ پارت‌ها کامل دانلود شوند."
        )
    else:
        lines.append("۲) 🎬 دانلود ویدیو: در حال حاضر غیرفعال است.")
    if bool(getattr(settings_row, "download_gate_enabled", False)):
        lines.append(
            "🔒 شرط دانلود: برای فعال شدن دانلود باید شرطی که مدیر تعیین کرده را کامل کنی و "
            "مدیر درخواستت را تأیید کند."
        )
    lines.append(
        "مثال دانلود: «پست‌های https://www.youtube.com/@Kanal رو دانلود کن، بخش Shorts» یا "
        "«دانلود https://youtu.be/XXXX» یا دستور موضوعی «دانلود موضوع \"داستان‌های ترسناک\"». "
        "برای جست‌وجوی موضوعی فقط از دستور «دانلود موضوع «...»» استفاده کن. برای لغو کار جاری "
        "«لغو» را بفرست."
    )
    if bool(getattr(settings_row, "downloader_enabled", False)) and bool(settings.PV_DOWNLOADER_ENABLED):
        lines.append(
            "⭐ لیست آماده: اگر مدیر پریست‌هایی ساخته باشد، فقط نام پریست (یا «دانلود ۱») را "
            "بفرست تا بدون پرسیدن منو با همان تنظیمات ذخیره‌شده دانلود شود. اگر چند لینک را "
            "یک‌جا بفرستی، همه با پروفایل پیش‌فرض (کیفیت/تعداد/زبان) دانلود می‌شوند."
        )
    if bool(getattr(settings_row, "downloader_enabled", False)) and bool(settings.PV_DOWNLOADER_ENABLED):
        lines.append(
            "🛑 لغو و توقف دانلود: در هر مرحله با «لغو» کل درخواست لغو می‌شود. برای لغو یک پست "
            "خاص (حتی وسط دانلود)، «وضعیت دانلود» را بفرست تا شماره‌ها را ببینی، سپس مثلاً "
            "«لغو 14» را بفرست تا همان پست شمارهٔ ۱۴ متوقف و از صف ارسال حذف شود."
        )
    lines.append(
        "📎 پیام‌های غیرمتنی (عکس/ویدیو/فایل/صوت) تحلیل نمی‌شوند؛ برای ارسال فایل از "
        "«دانلود ویدیو» استفاده کن."
    )
    lines.append(
        "📤 ادمین پست: با «منبع ها» فهرست منبع‌ها، با «افزودن منبع <link>» ثبت منبع و با "
        "«ادمین پست <link>» یک درخواست کپی می‌سازی؛ مدیریت کامل (مقصد، زمان‌بندی، گزینه‌ها) "
        "در تب «ادمین پست» داشبورد است."
    )
    return "\n".join(lines)


def _parse_post_admin_command(text: str) -> Optional[Dict[str, Any]]:
    """Recognise post-admin chat commands without stealing download intents."""

    raw = (text or "").strip()
    if not raw:
        return None
    low = raw.casefold()
    if "دانلود موضوع" in low or "وضعیت دانلود" in low or "لغو" in low:
        return None
    from app.bot.services import post_admin

    return post_admin.parse_post_admin_command(raw)


async def _handle_post_admin_command(
    db: Any, contact: Any, settings_row: Any, command: Dict[str, Any]
) -> tuple[str, str]:
    """Answer a post-admin chat command honestly (sources + draft requests)."""

    from app.bot.services import post_admin

    action = str(command.get("action") or "")
    user_id = str(contact.user_id)
    post_settings = await post_admin.get_settings_row(db)
    if not post_settings.enabled:
        return "📤 سرویس «ادمین پست» در حال حاضر خاموش است.", "post_admin_disabled"

    if action == "list_sources":
        rows = await post_admin.list_sources(db, owner_user_id=user_id)
        if not rows:
            return (
                "هنوز منبعی برای تو ثبت نشده است. با «افزودن منبع <link>» یکی اضافه کن.",
                "post_admin_sources",
            )
        lines = ["🗃 منبع‌های کانال تو:"]
        for index, row in enumerate(rows, 1):
            joined = "✅" if row.joined else "—"
            lines.append(f"{index}) {row.name} — {row.platform} — عضویت: {joined}")
        lines.append("برای ساخت درخواست کپی: «ادمین پست <link>».")
        return "\n".join(lines), "post_admin_sources"

    if action == "add_source":
        link = str(command.get("link") or "").strip()
        if not link:
            return (
                "لینک منبع را بعد از «افزودن منبع» بفرست؛ مثلاً «افزودن منبع @channel».",
                "post_admin_add_source",
            )
        platform = "telegram" if ("t.me" in link or link.startswith("@")) else "eitaa"
        row = await post_admin.create_source(
            db,
            name=link,
            link=link,
            platform=platform,
            owner_user_id=user_id,
            contact_id=contact.id,
            actor=user_id,
        )
        return (
            f"✅ منبع «{row.name}» ثبت شد. عضویت واقعی منبع تلگرام از داشبورد یا با تنظیم "
            "اعتبارنامه‌ها انجام می‌شود؛ تا آن زمان وضعیت «عضو نیست» است.",
            "post_admin_source_added",
        )

    if action == "delete_source":
        query = str(command.get("query") or "").strip()
        rows = await post_admin.list_sources(db, owner_user_id=user_id)
        target = None
        for row in rows:
            if query and (query in row.name or query in row.link):
                target = row
                break
        if target is None:
            return "منبعی با این نام/لینک پیدا نشد.", "post_admin_source_missing"
        await post_admin.delete_source(db, target.id)
        return f"🗑 منبع «{target.name}» حذف شد.", "post_admin_source_deleted"

    if action == "start":
        link = str(command.get("link") or "").strip()
        row = await post_admin.create_request(
            db,
            user_id=user_id,
            contact_id=contact.id,
            peer_id=contact.peer_id,
            title=(link or "درخواست ادمین پست"),
            source_ref=(link or None),
            target_kind="repo",
            options={},
            actor=user_id,
        )
        return (
            "📤 درخواست ادمین پست ساخته و به‌صورت «پیش‌نویس» ذخیره شد.\n"
            "برای نهایی‌کردن، این پاسخ‌ها در داشبورد «ادمین پست» لازم است:\n"
            "۱) مقصد: کانال ایتا یا مخزن پست\n"
            "۲) زمان‌بندی: همین حالا / هر N دقیقه N پست / سر ساعت N (به وقت ایران)\n"
            "۳) گزینه‌ها: کپشن بولد، تگ بولد، ایموجی، voice/استیکر/گیف، سانسور تصاویر، "
            "فیلتر کلمات زشت.\n"
            f"شناسهٔ درخواست: {row.id}"
        ), "post_admin_started"

    return "", ""


def _parse_selection(text: str, count: int) -> Optional[List[int]]:
    raw = _normalize_persian(text).casefold()
    if raw in {"همه", "همش", "all", "کل", "هرهمه"}:
        return list(range(1, count + 1))
    tokens = re.findall(r"\d+\s*(?:-|–|—|تا|to)\s*\d+|\d+", raw)
    picked: List[int] = []
    for token in tokens:
        parts = re.split(r"[-–—]|تا|to", token, maxsplit=1)
        if len(parts) == 2:
            try:
                start, end = int(parts[0].strip()), int(parts[1].strip())
            except ValueError:
                continue
            # Respect the user's direction: «5 تا 1» selects 5,4,3,2,1.
            step = 1 if start <= end else -1
            picked.extend(
                i for i in range(start, end + step, step) if 1 <= i <= count
            )
        else:
            try:
                value = int(parts[0].strip())
            except ValueError:
                continue
            if 1 <= value <= count:
                picked.append(value)
    seen: List[int] = []
    for value in picked:
        if value not in seen:
            seen.append(value)
    return seen or None


def _match_option(text: str, options: List[Tuple[str, str]]) -> Optional[str]:
    raw = _normalize_persian(text).casefold()
    if not raw:
        return None
    for i, (key, label) in enumerate(options, start=1):
        if raw == str(i):
            return key
    for key, label in options:
        kl = key.casefold()
        if raw == kl or raw == _normalize_persian(label).casefold() or kl in raw:
            return key
    return None


async def _download_preflight(
    db: AsyncSession,
    contact: PrivateChatContact,
    settings_row: PrivateChatSetting,
    *,
    text: str = "",
) -> Tuple[
    Optional[Tuple[str, str]], str, Dict[str, Any], int, Optional[int]
]:
    """Shared gate/quota/tool checks before any download starts.

    Returns ``(early, plan_code, feats, plan_max_height, remaining)``.  When
    ``early`` is a ``(reply, intent)`` tuple the caller must return it straight
    away.  ``remaining`` is ``None`` when the user has no cap (unlimited or an
    override of ``0``), so the item-commit step never truncates an unlimited
    user to zero.
    """

    plan_code = subscriptions.pv_plan_code(contact)
    feats = subscriptions.pv_features(plan_code)
    plan_title = subscriptions.PV_PLANS[plan_code]["title_fa"]
    try:
        plan_max_height = int(feats.get("max_height") or settings.PV_DOWNLOAD_MAX_HEIGHT or 1080)
    except (TypeError, ValueError):
        plan_max_height = int(settings.PV_DOWNLOAD_MAX_HEIGHT or 1080)
    if not settings_row.downloader_enabled or not settings.PV_DOWNLOADER_ENABLED:
        # Item 7: the download feature is not enabled for this user — point them
        # to the owner/creator's PV to get it enabled (instead of a dead end).
        return (
            (
                "قابلیت دانلود در پیوی برای شما فعال نیست. 🔒\n"
                "برای فعال شدن قابلیت دانلود به پیوی مالک و سازنده مراجعه کنید: @HoseinChaman",
                "downloader_disabled",
            ),
            plan_code, feats, plan_max_height, None,
        )
    status = pv_downloader.tool_status()
    if not status.get("yt_dlp_available") and not bool(
        getattr(settings, "PV_DOWNLOAD_CUSTOM_EXTRACTOR", True)
    ):
        return (
            (
                "⚠️ ابزار دانلود (yt-dlp) روی سرور نصب نیست؛ فعلاً امکان دانلود نیست.",
                "downloader_unavailable",
            ),
            plan_code, feats, plan_max_height, None,
        )
    # Optional admin download condition (gate): a user must be approved before
    # any download starts.  The request is queued for manual dashboard review.
    if download_gate_required(settings_row) and not contact_download_allowed(
        settings_row, contact
    ):
        if contact.download_gate_status not in {"pending", "approved"}:
            await register_download_gate_request(db, contact, text)
        return (
            (_gate_pending_message(settings_row), "download_gate_pending"),
            plan_code, feats, plan_max_height, None,
        )
    used = await subscriptions.pv_posts_used_this_month(
        db, contact.user_id, since=subscriptions.download_quota_reset_at(contact)
    )
    try:
        limit = int(subscriptions.effective_pv_monthly_limit(contact))
    except (TypeError, ValueError):
        limit = 0
    # Usage mode (Section 2): in ``tokens`` mode the user pays per item from the
    # token wallet, so the plan's monthly post cap does not gate the flow (the
    # balance does).  In ``plan`` mode the monthly cap applies as before.
    billing_mode = subscriptions.effective_billing_mode(contact)
    if billing_mode == "tokens":
        limit = 0
    # A limit of 0 (no plan cap, or an admin override of 0) means unlimited.
    remaining = max(0, limit - used) if limit else None
    if limit and remaining is not None and remaining <= 0:
        return (
            (
                subscriptions.QUOTA_EXHAUSTED_MESSAGE,
                "download_quota_exceeded",
            ),
            plan_code, feats, plan_max_height, remaining,
        )
    # Token/credit gate (item 6): a zero balance blocks any new download until the
    # admin charges tokens or a new month restores the plan grant.  The exact
    # cost is settled (and deducted) per item only after a real send.
    balance = subscriptions.effective_token_balance(contact)
    if balance is not None and balance <= 0:
        return (
            (
                subscriptions.QUOTA_EXHAUSTED_MESSAGE,
                "download_tokens_exhausted",
            ),
            plan_code, feats, plan_max_height, remaining,
        )
    return (None, plan_code, feats, plan_max_height, remaining)


def _probe_failure_reason(probe: Dict[str, Any], *, fallback: str) -> str:
    """A real, honest reason for a failed probe (never a bare generic line)."""

    for key in ("message", "count_failed_message", "error"):
        value = str((probe or {}).get(key) or "").strip()
        if value:
            return value
    category = str((probe or {}).get("category") or "").strip()
    if category:
        return f"دریافت اطلاعات این لینک ناموفق بود ({category})."
    return fallback


async def _start_download_request(
    db: AsyncSession,
    contact: PrivateChatContact,
    text: str,
    settings_row: PrivateChatSetting,
    *,
    topic: Optional[str] = None,
) -> Tuple[str, str]:
    """Resolve the link/channel the user sent (or a topic command) and return
    the selection menu.

    A channel link without a kind reads both tabs to announce the counts; when
    that read fails (YouTube bot wall / transient error) the flow is **not**
    dead-ended — the real reason is surfaced and the user can still pick a kind,
    which is enumerated at the range step.  A topic arrives only through the
    explicit ``دانلود موضوع "..."`` command (item 2/3), never guessed from chat.
    """

    early, plan_code, feats, plan_max_height, remaining = await _download_preflight(
        db, contact, settings_row, text=text
    )
    if early is not None:
        return early
    url = pv_downloader.extract_url(text)
    kind_hint = _kind_hint(text)
    platform = pv_downloader.detect_platform(url or text)
    if (url and pv_downloader.is_instagram_url(url)) or (
        not url and platform == "instagram"
    ):
        # Instagram downloads are disabled for now (item 7).
        return (
            "ℹ️ دانلود از اینستاگرام موقتاً غیرفعال شده است. لطفاً لینک یوتیوب یا "
            "سایر سایت‌های پشتیبانی‌شده را بفرست.",
            "download_instagram_unavailable",
        )
    topic_query = str(topic or "").strip()
    # Per-user add-ons (Section 2): the four features detached from the downloader
    # core are resolved once here and stored on the request so every later step
    # (caption, destination) is gated consistently for this user.
    addons = subscriptions.effective_pv_addons(contact)
    if topic_query and not addons.get("topic_search"):
        return (
            "🔒 «جست‌وجوی موضوعی» برای حساب شما فعال نیست. این قابلیت را می‌توانی "
            "جدا از پلن از مدیر بخری. در همین حال می‌توانی لینک کانال یا پست را "
            "بفرستی تا دانلود شود.",
            "download_topic_search_locked",
        )
    kind_counts: Optional[Dict[str, Any]] = None
    is_channel = bool(url) and pv_downloader._looks_like_channel_url(url)
    is_channel_menu = bool(url) and is_channel and not kind_hint
    request = PvDownloadRequest(
        contact_id=contact.id,
        user_id=contact.user_id,
        peer_id=contact.peer_id or contact.user_id,
        status="awaiting_kind",
        source_kind="url" if url else "search",
        source_ref=url or topic_query or text[:500],
        selected=[],
        entries={"kind": kind_hint} if kind_hint else {},
    )
    probe: Dict[str, Any] = {}
    if url:
        if is_channel_menu:
            # A channel link: read both tabs so the bot can announce how many
            # long videos and how many shorts the channel has before asking.
            # No entry list is fetched here — the chosen kind is enumerated at
            # the range step, so we never enumerate the channel twice.
            # X #2: bound the count read so a slow/bot-walled channel cannot
            # keep the user waiting for many minutes.  On timeout the honest
            # "counts unavailable, pick a kind" flow is used instead.
            budget = float(
                getattr(settings, "PV_CHANNEL_COUNT_BUDGET_SECONDS", 20) or 20
            )
            count_timed_out = False
            try:
                kind_counts = await asyncio.wait_for(
                    pv_downloader.channel_kind_counts(url), timeout=budget
                )
            except asyncio.TimeoutError:
                kind_counts = {"ok": False, "error": "count_timeout"}
                count_timed_out = True
            except Exception:  # noqa: BLE001 - never break on a count error
                kind_counts = None
            if kind_counts and kind_counts.get("ok"):
                probe = {"ok": True, "title": kind_counts.get("title")}
            elif not count_timed_out:
                # The counts could not be read (bot wall / transient).  Do NOT
                # dead-end: fall back to a plain probe so the user can still
                # pick a kind, keeping the honest reason for the message.  The
                # fallback shares the same budget so a slow channel can never
                # hold the reply for minutes.
                try:
                    probe = await asyncio.wait_for(
                        pv_downloader.probe_kind(url, kind="any"), timeout=budget
                    )
                except asyncio.TimeoutError:
                    probe = {"ok": False, "error": "probe_timeout"}
                if not probe.get("ok"):
                    message = str((kind_counts or {}).get("message") or "").strip()
                    if message:
                        probe["count_failed_message"] = message
            else:
                # Counts timed out: skip the plain-probe fallback entirely so the
                # reply is not held hostage by the same slow/bot-walled channel.
                probe = {"ok": False, "error": "count_timeout"}
        else:
            probe = await pv_downloader.probe_kind(url, kind=kind_hint or "any")
    elif topic_query:
        probe = await pv_downloader.search(
            topic_query,
            limit=int(getattr(settings, "PV_DOWNLOAD_SEARCH_LIMIT", 20) or 20),
            kind=kind_hint if kind_hint in ("short", "long") else None,
        )
    else:
        # No link and no explicit topic command: never guess a topic (item 2).
        return (
            "برای دانلود یا یک **لینک** (کانال/پست) بفرست یا دستور "
            "«دانلود موضوع \"...\"» را بفرست. برای دیدن همهٔ دستورها کلمهٔ «راهنما» را بفرست.",
            "download_needs_link_or_topic",
        )
    entries = [e for e in (probe.get("entries") or []) if isinstance(e, dict)]
    have_counts = bool(kind_counts and kind_counts.get("ok"))
    if not entries and not have_counts and not is_channel_menu:
        return (
            "⚠️ "
            + _probe_failure_reason(
                probe, fallback="دریافت اطلاعات این لینک ناموفق بود."
            ),
            "download_probe_failed",
        )
    request.entries = {
        "entries": entries,
        "plan": plan_code,
        "max_height": plan_max_height,
        "caption_style": str(feats.get("smart_caption") or "smart"),
        "quota_remaining": remaining,
        "addons": addons,
    }
    balance = subscriptions.effective_token_balance(contact)
    if balance is not None:
        request.entries["token_balance"] = round(float(balance), 2)
    if probe.get("header_count"):
        try:
            request.entries["header_count"] = int(probe["header_count"])
        except (TypeError, ValueError):
            pass
    if have_counts:
        request.entries["long_count"] = int(kind_counts.get("long") or 0)
        request.entries["short_count"] = int(kind_counts.get("short") or 0)
    if is_channel_menu and not have_counts:
        # Honest note: the counts could not be read right now; the chosen kind is
        # enumerated at the range step.  Keep the real reason when we have one.
        note = str(
            probe.get("count_failed_message") or probe.get("message") or ""
        ).strip()
        request.entries["counts_unavailable"] = note or True
    if kind_hint:
        request.entries["kind"] = kind_hint
    if platform:
        request.entries["platform"] = platform
    if topic_query:
        request.entries["topic"] = topic_query
    request.source_title = probe.get("title")
    request.extractor = probe.get("extractor")
    request.total_items = len(entries)
    db.add(request)
    await db.flush()
    if probe.get("kind") == "video" or len(entries) == 1:
        # A single item: kind/count are moot; jump straight to quality.
        request.entries["chosen"] = entries
        if not bool(entries[0].get("is_short")):
            # A single long video (no kind menu was shown) still gets the
            # part-size question, since it may exceed the upload cap.
            request.entries["single_long"] = True
        request.status = "awaiting_quality"
        return (_with_intro(_quality_menu_text(plan_max_height)), "download_quality_menu")
    if kind_hint:
        if feats.get("posting_ranges") and (url or request.source_kind == "search"):
            # Range-first for a channel link *or* a topic search: for a link the
            # whole channel is enumerated; for a topic the search itself runs at
            # the range step for the exact number the user asks for.
            if url:
                await _prepare_range_entries(request, kind_hint)
            request.status = "awaiting_range"
            return (_with_intro(_range_menu_text(request)), "download_range_menu")
        request.status = "awaiting_count"
        return (_with_intro(_count_menu_text(request)), "download_count_menu")
    request.status = "awaiting_kind"
    return (_with_intro(_kind_menu_text(request)), "download_kind_menu")


def _commit_items_for_request(
    db: AsyncSession,
    contact: PrivateChatContact,
    request: PvDownloadRequest,
    entries: List[Dict[str, Any]],
    feats: Dict[str, Any],
    caption_style: str,
    remaining: Optional[int],
) -> Tuple[str, str]:
    """Queue the chosen entries as download items and return the start reply."""

    request.entries = dict(request.entries or {})
    if feats.get("header_tag", True):
        request.entries.setdefault("header", True)
    else:
        request.entries["header"] = False
    chosen = request.entries.get("chosen")
    if not isinstance(chosen, list) or not chosen:
        chosen = entries
    chosen = [e for e in chosen if isinstance(e, dict)]
    requested_count = len(chosen)
    if remaining is not None and remaining >= 0:
        chosen = chosen[: max(0, remaining)]
    quality = request.quality or "best"
    # Token pre-check (item 6): refuse a selection the user clearly cannot afford
    # before anything downloads.  The exact cost is still settled per real part
    # and deducted only after a confirmed send.
    _token_balance = subscriptions.effective_token_balance(contact)
    if _token_balance is not None and chosen:
        _estimate = round(
            sum(
                subscriptions.download_cost(
                    "short" if bool(e.get("is_short")) else "long", quality
                )
                for e in chosen
            ),
            2,
        )
        if _estimate > 0 and _estimate > float(_token_balance) + 1e-9:
            request.status = "cancelled"
            return (
                subscriptions.QUOTA_EXHAUSTED_MESSAGE,
                "download_tokens_insufficient",
            )
    if caption_style == "none":
        lang = "off"
    else:
        lang = request.caption_lang or "fa"
    count = 0
    for position, entry in enumerate(chosen, start=1):
        db.add(
            PvDownloadItem(
                request_id=request.id,
                contact_id=contact.id,
                user_id=contact.user_id,
                peer_id=contact.peer_id or contact.user_id,
                position=position,
                source_url=str(entry.get("url") or "")[:2000] or None,
                source_id=str(entry.get("id") or "")[:160] or None,
                title=str(entry.get("title") or "")[:300] or None,
                duration_seconds=entry.get("duration"),
                is_short=bool(entry.get("is_short")),
                quality=quality,
                caption_lang=lang,
                status="pending",
            )
        )
        count += 1
    request.status = "downloading"
    request.total_items = count
    destination = request.entries.get("destination")
    if isinstance(destination, dict) and destination.get("peer_id"):
        target_note = (
            f"و ارسال به مقصد «{destination.get('title') or destination.get('peer_id')}»"
        )
    else:
        target_note = "و ارسال به همین پیوی"
    quota_note = ""
    if remaining is not None and 0 <= remaining < requested_count:
        quota_note = f" (به‌خاطر سقف ماهانهٔ پلن فقط {count} پست مجاز بود)"
    return (
        f"⬇️ دانلود {count} مورد با کیفیت «{quality}» آغاز شد {target_note}.{quota_note} "
        "هر فایل پس از دانلود با کپشن (و تگ انتخابی) ارسال می‌شود "
        "(ارسال فقط با نتیجهٔ واقعی پل تأیید می‌شود؛ در صورت خطای «Too Many Requests» "
        "دانلود موقتاً متوقف و پس از رفع محدودیت ادامه می‌یابد).",
        "download_started",
    )


def _apply_download_profile(
    request: PvDownloadRequest, profile: Dict[str, Any], *, plan_max_height: int
) -> None:
    """Apply a saved preset/default profile to a request (no menu questions)."""

    data = profile if isinstance(profile, dict) else {}
    request.entries = dict(request.entries or {})
    ceiling = int(plan_max_height or 0) or int(settings.PV_DOWNLOAD_MAX_HEIGHT or 1080)
    request.entries["max_height"] = ceiling
    request.quality = str(data.get("quality") or "best").strip() or "best"
    request.caption_lang = str(data.get("caption_lang") or "fa").strip() or "fa"
    for key in ("part_mode", "part_minutes", "part_mb", "tag"):
        value = data.get(key)
        if value not in (None, ""):
            request.entries[key] = value
    strategy = pv_downloader.normalize_send_strategy(data.get("send_strategy"))
    if strategy:
        request.entries["send_strategy"] = strategy
    if "header" in data:
        request.entries["header"] = bool(data["header"])
    dest = data.get("destination")
    if isinstance(dest, dict) and dest.get("peer_id"):
        request.entries["destination"] = dest


def _select_entries_for_preset(
    entries: List[Dict[str, Any]],
    count_spec: Optional[str],
    *,
    allow_ranges: bool,
    fallback_count: int,
) -> List[Dict[str, Any]]:
    """Resolve a preset's saved count against the discovered entries."""

    spec = str(count_spec or "").strip()
    if spec:
        picked = _resolve_count(spec, entries, allow_ranges=allow_ranges)
        if picked:
            return picked
    return entries[: max(1, int(fallback_count or 1))]


async def _probe_source_entries(
    source: str, kind_hint: Optional[str]
) -> Tuple[bool, Dict[str, Any]]:
    """Probe one link/channel into entries, honestly reporting failures."""

    platform = pv_downloader.detect_platform(source)
    url = pv_downloader.extract_url(source)
    if url:
        probe = await pv_downloader.probe_kind(url, kind=kind_hint or "any")
    elif platform == "instagram":
        return False, {
            "intent": "download_instagram_unavailable",
            "message": (
                "ℹ️ دانلود از اینستاگرام موقتاً غیرفعال شده است. لطفاً لینک یوتیوب یا "
                "سایر سایت‌های پشتیبانی‌شده را بفرست."
            ),
        }
    else:
        probe = await pv_downloader.search(source)
    if not probe.get("ok"):
        return False, {
            "intent": "download_probe_failed",
            "message": "⚠️ " + str(probe.get("message") or "دریافت اطلاعات این لینک ناموفق بود."),
        }
    entries = [e for e in (probe.get("entries") or []) if isinstance(e, dict)]
    if not entries:
        return False, {"intent": "download_no_entries", "message": "⚠️ هیچ پستی در این لینک پیدا نشد."}
    return True, {"probe": probe, "entries": entries, "platform": platform, "url": url}


async def _run_preset(
    db: AsyncSession,
    contact: PrivateChatContact,
    settings_row: PrivateChatSetting,
    preset: Any,
    text: str,
) -> Tuple[str, str]:
    """Run a named preset end-to-end (no menu): probe, select, download."""

    early, plan_code, feats, plan_max_height, remaining = await _download_preflight(
        db, contact, settings_row, text=text
    )
    if early is not None:
        return early
    profile = dict(getattr(preset, "settings", None) or {})
    source = str(getattr(preset, "source_ref", None) or "").strip()
    urls = pv_downloader.extract_urls(text)
    if not source and urls:
        source = urls[0]
    if not source:
        return (
            "ℹ️ این پریست فقط «تنظیمات» است؛ لینک یا نام کانال را همراه نام پریست بفرست.",
            "preset_needs_source",
        )
    kind_hint = str(getattr(preset, "kind", None) or "").strip() or _kind_hint(source)
    ok, data = await _probe_source_entries(source, kind_hint)
    if not ok:
        return str(data.get("message")), str(data.get("intent"))
    platform = data.get("platform")
    if platform == "instagram" and not feats.get("instagram", True):
        return (
            "ℹ️ پلن فعلی دانلود اینستاگرام را شامل نمی‌شود.",
            "download_instagram_locked",
        )
    entries = data["entries"]
    allow_ranges = bool(feats.get("posting_ranges", False))
    is_single = len(entries) == 1
    chosen = _select_entries_for_preset(
        entries,
        getattr(preset, "count_spec", None),
        allow_ranges=allow_ranges,
        fallback_count=1 if is_single else min(5, len(entries)),
    )
    if not chosen:
        return (
            "⚠️ انتخاب پریست با پلن فعلی سازگار نیست (بازه/همه در پلن نقره‌ای و طلایی است).",
            "preset_count_locked",
        )
    request = PvDownloadRequest(
        contact_id=contact.id,
        user_id=contact.user_id,
        peer_id=contact.peer_id or contact.user_id,
        status="downloading",
        source_kind="url" if data.get("url") else "search",
        source_ref=str(data.get("url") or source)[:500],
        selected=list(range(1, len(chosen) + 1)),
        entries={
            "entries": entries,
            "chosen": chosen,
            "plan": plan_code,
            "caption_style": str(feats.get("smart_caption") or "smart"),
            "quota_remaining": remaining,
            "preset_id": getattr(preset, "id", None),
            "preset_name": getattr(preset, "name", None),
        },
        source_title=(data.get("probe") or {}).get("title"),
        extractor=(data.get("probe") or {}).get("extractor"),
        total_items=len(chosen),
    )
    if kind_hint:
        request.entries["kind"] = kind_hint
    if platform:
        request.entries["platform"] = platform
    _apply_download_profile(request, profile, plan_max_height=plan_max_height)
    db.add(request)
    await db.flush()
    try:
        preset.run_count = int(getattr(preset, "run_count", 0) or 0) + 1
        preset.last_run_at = _now()
    except Exception:  # pragma: no cover - defensive
        pass
    reply, intent = _commit_items_for_request(
        db, contact, request, chosen, feats, str(feats.get("smart_caption") or "smart"), remaining
    )
    return reply, intent


async def _run_link_queue(
    db: AsyncSession,
    contact: PrivateChatContact,
    settings_row: PrivateChatSetting,
    urls: List[str],
    profile: Dict[str, Any],
) -> Tuple[str, str]:
    """Download every URL in one message using the saved default profile."""

    early, plan_code, feats, plan_max_height, remaining = await _download_preflight(
        db, contact, settings_row, text="\n".join(urls)[:1000]
    )
    if early is not None:
        return early
    collected: List[Dict[str, Any]] = []
    notes: List[str] = []
    count_spec = (profile or {}).get("count_spec") or (profile or {}).get("count")
    allow_ranges = bool(feats.get("posting_ranges", False))
    for raw in urls[:10]:
        ok, data = await _probe_source_entries(raw, _kind_hint(raw))
        if not ok:
            notes.append(f"⚠️ {raw}: {data.get('message')}")
            continue
        if data.get("platform") == "instagram" and not feats.get("instagram", True):
            notes.append(f"ℹ️ {raw}: اینستاگرام در پلن فعلی نیست.")
            continue
        entries = data["entries"]
        picked = _select_entries_for_preset(
            entries, count_spec, allow_ranges=allow_ranges, fallback_count=1
        )
        collected.extend(picked)
    if not collected:
        tail = ("\n" + "\n".join(notes)) if notes else ""
        return ("⚠️ هیچ لینک قابل دانلودی پیدا نشد." + tail, "queue_no_entries")
    if remaining is not None and 0 <= remaining < len(collected):
        collected = collected[:remaining]
    request = PvDownloadRequest(
        contact_id=contact.id,
        user_id=contact.user_id,
        peer_id=contact.peer_id or contact.user_id,
        status="downloading",
        source_kind="queue",
        source_ref="\n".join(urls)[:500],
        selected=list(range(1, len(collected) + 1)),
        entries={
            "entries": collected,
            "chosen": collected,
            "plan": plan_code,
            "caption_style": str(feats.get("smart_caption") or "smart"),
            "quota_remaining": remaining,
            "queue": True,
        },
        total_items=len(collected),
    )
    _apply_download_profile(request, profile, plan_max_height=plan_max_height)
    db.add(request)
    await db.flush()
    reply, intent = _commit_items_for_request(
        db, contact, request, collected, feats, str(feats.get("smart_caption") or "smart"), remaining
    )
    if notes:
        reply = reply + "\n" + "\n".join(notes[:5])
    return reply, intent


async def _continue_topic_search(
    request: PvDownloadRequest, kind: str, feats: Dict[str, Any]
) -> Tuple[str, str]:
    """After the kind (and sort) are chosen, run a topic search or ask the range.

    A plan with ``posting_ranges`` asks the range first (the search then runs for
    exactly that many results at the range step); otherwise the search runs here
    with the user's sort so the listed posts are already curated.
    """

    source_ref = str(request.source_ref or "").strip()
    sort = str((request.entries or {}).get("sort") or "views")
    if feats.get("posting_ranges"):
        _record_stage(request)
        request.status = "awaiting_range"
        return (_range_menu_text(request), "download_range_menu")
    resolved = await pv_downloader.search(
        source_ref,
        kind=kind or None,
        limit=int(getattr(settings, "PV_DOWNLOAD_SEARCH_LIMIT", 20) or 20),
        sort=sort,
    )
    if not resolved.get("ok"):
        return (
            "⚠️ "
            + str(resolved.get("message") or "جست‌وجوی موضوع ناموفق بود؛ دوباره تلاش کن."),
            "download_probe_failed",
        )
    request.entries = dict(request.entries or {})
    request.entries["entries"] = [
        e for e in (resolved.get("entries") or []) if isinstance(e, dict)
    ]
    request.total_items = len(request.entries["entries"])
    if resolved.get("title"):
        request.source_title = resolved.get("title")
    entries = _request_entries(request)
    if not entries:
        request.status = "awaiting_kind"
        label = "شورت" if kind == "short" else ("ویدیوی بلند" if kind == "long" else "این گزینه")
        return (
            f"⚠️ برای {label} نتیجه‌ای پیدا نشد؛ گزینهٔ دیگری را انتخاب کن یا موضوع را "
            "دقیق‌تر/دیگری بفرست.",
            "download_kind_empty",
        )
    _record_stage(request)
    request.status = "awaiting_count"
    return (_count_menu_text(request), "download_count_menu")


_FORM_EARLY_STATUSES = {
    "awaiting_kind",
    "awaiting_sort",
    "awaiting_range",
    "awaiting_count",
    "awaiting_selection",
    "awaiting_quality",
}

_FORM_KEY_ALIASES = {
    "نوع": "kind", "نوع محتوا": "kind", "نوع ویدیو": "kind", "kind": "kind",
    "ترتیب": "sort", "ترتیب نتایج": "sort", "sort": "sort",
    "بازه": "range", "بازه نتایج": "range", "محدوده": "range", "range": "range",
    "تعداد": "count", "تعداد پست": "count", "count": "count",
    "انتخاب": "selection", "انتخاب از بازه": "selection", "selection": "selection",
    "کیفیت": "quality", "quality": "quality",
    "نسبت": "ratio", "نسبت شورت": "ratio", "نسبت تصویر": "ratio", "ratio": "ratio",
    "پارت": "parts", "پارتبندی": "parts", "تقسیم": "parts", "parts": "parts",
    "فاصله پارت": "part_gap", "part_gap": "part_gap",
    "زبان": "language", "زبان کپشن": "language", "language": "language",
    "طول کپشن": "caption_length", "اندازه کپشن": "caption_length",
    "caption_length": "caption_length",
    "سرصفحه": "header", "هدر": "header", "header": "header",
    "مقصد": "destination", "مخزن": "destination", "destination": "destination",
    "تگ": "tag", "tag": "tag",
    "فاصله تگ": "tag_gap", "tag_gap": "tag_gap",
    "استراتژی": "strategy", "استراتژی ارسال": "strategy",
    "روش ارسال": "strategy", "روش": "strategy",
    "strategy": "strategy", "send_strategy": "strategy",
}


def _is_form_request(text: str) -> bool:
    low = _normalize_persian(text).casefold()
    if not low:
        return False
    return low in {"فرم", "لیست", "حالت فرم", "حالت لیستی", "form", "list"} or low.startswith(
        ("فرم ", "حالت فرم")
    )


def _download_form_field_rows(
    request: PvDownloadRequest,
    feats: Dict[str, Any],
    addons: Dict[str, Any],
    caption_style: str,
) -> List[Tuple[str, str, str]]:
    """Active form fields for this request/user (disabled features hidden)."""

    status = str(request.status or "")
    order = {
        "awaiting_kind": 0,
        "awaiting_sort": 1,
        "awaiting_range": 2,
        "awaiting_count": 2,
        "awaiting_selection": 3,
        "awaiting_quality": 4,
        "awaiting_ratio": 5,
        "awaiting_parts": 6,
        "awaiting_part_gap": 7,
        "awaiting_language": 8,
        "awaiting_caption_length": 9,
        "awaiting_header": 10,
        "awaiting_destination": 11,
        "awaiting_destination_link": 11,
        "awaiting_tag": 12,
        "awaiting_tag_gap": 13,
        "awaiting_send_strategy": 14,
    }
    current = order.get(status, 0)
    rows: List[Tuple[str, str, str]] = []
    if current <= 0:
        rows.append(("نوع", "نوع محتوا", "شورت / بلند / هر دو"))
    if current <= 1:
        rows.append(("ترتیب", "ترتیب نتایج (برای جست‌وجوی موضوعی)", "پربازدید / جدیدترین"))
    if current <= 2:
        if feats.get("posting_ranges"):
            rows.append(("بازه", "بازهٔ نتایج", "مثلاً 1 تا 10 یا 20 تا 50"))
        rows.append(("تعداد", "تعداد پست (اگر بازه نمی‌خواهی)", "مثلاً 5"))
    if current <= 3 and status in {"awaiting_range", "awaiting_selection", "awaiting_kind", "awaiting_sort"}:
        if feats.get("posting_ranges"):
            rows.append(("انتخاب", "انتخاب از بازه", "همه یا 1 تا 5 یا فقط 3"))
    if current <= 4:
        rows.append(("کیفیت", "کیفیت", "بهترین / 1080 / 720 / 480 / 360 / صدا"))
    if status == "awaiting_ratio" or (current > 5 and status != "awaiting_kind"):
        rows.append(("نسبت", "نسبت شورت (اختیاری)", "اصلی / عمودی 9:16 / مربع"))
    if current <= 6 and feats.get("part_split", True):
        rows.append(("پارت", "تقسیم پارت (برای ویدیوی بلند/شورت، اختیاری)", "خودکار / 15 دقیقه / 18 مگ"))
    if current <= 7 and feats.get("part_split", True):
        rows.append(("فاصله پارت", "خط خالی اطراف پیام پارت (0 تا 3)", "1"))
    has_caption = caption_style != "none" and bool(addons.get("caption", True))
    if has_caption and current <= 8:
        rows.append(("زبان کپشن", "زبان کپشن", "فارسی / انگلیسی / بدون کپشن"))
    if has_caption and current <= 9:
        rows.append(("طول کپشن", "طول کپشن", "کوتاه / بلند"))
    if feats.get("header_tag", True) and current <= 10:
        rows.append(("سرصفحه", "پیام عنوان+لینک قبل از فایل؟", "بله / نه"))
    if (
        feats.get("destination", True)
        and bool(addons.get("repo_post", True))
        and bool(addons.get("repo_target", True))
        and current <= 11
    ):
        rows.append(("مقصد", "ارسال به مخزن/کانال مقصد؟", "نه / نام یا لینک یا شمارهٔ مقصد"))
    if feats.get("header_tag", True) and current <= 12:
        rows.append(("تگ", "متن تگ زیر کپشن", "متن تگ یا بدون تگ"))
    if feats.get("header_tag", True) and current <= 13:
        rows.append(("فاصله تگ", "خط خالی بین کپشن و تگ (0 تا 3)", "1"))
    if current <= 14:
        rows.append(("استراتژی", "روش ارسال (پایان فرم)", "همه یک‌جا / فوری"))
    return rows


def _download_form_menu_text(
    request: PvDownloadRequest,
    feats: Dict[str, Any],
    addons: Dict[str, Any],
    caption_style: str,
) -> str:
    rows = _download_form_field_rows(request, feats, addons, caption_style)
    lines = [
        "📋 حالت فرم/لیستی — همهٔ گزینه‌های فعال را در یک پیام بفرست.",
        "هر خط را به شکل «کلید: مقدار» بنویس؛ هر خطی را که ننویسی مقدار پیش‌فرض می‌گیرد.",
        "قابلیت‌هایی که برای حساب تو یا پلنت خاموش است در این فهرست نمایش داده نمی‌شوند.",
        "",
    ]
    for index, (key, label, example) in enumerate(rows, start=1):
        lines.append(f"{index}) {key} — {label} (مثال: {example})")
    lines.append("")
    lines.append("نمونه:")
    for key, _label, example in rows[:4]:
        lines.append(f"{key}: {example.split(' / ')[0]}")
    lines.append("برای لغو «لغو»؛ برای بازگشت به حالت پرسش‌وپاسخ «قبلی».")
    return "\n".join(lines)


def _parse_download_form_values(text: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    raw = str(text or "").strip()
    if not raw:
        return values
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        match = re.match(r"^([^:=]+?)\s*[:=]\s*(.+)$", line)
        if not match:
            continue
        raw_key = _normalize_persian(match.group(1)).replace("‌", " ").strip().casefold()
        raw_key = re.sub(r"^\d+[\)\.\-]\s*", "", raw_key).strip()
        key = _FORM_KEY_ALIASES.get(raw_key)
        if not key:
            for alias, mapped in _FORM_KEY_ALIASES.items():
                if alias in raw_key:
                    key = mapped
                    break
        if key:
            values[key] = match.group(2).strip()
    return values


async def _handle_download_menu_step(
    db: AsyncSession,
    contact: PrivateChatContact,
    request: PvDownloadRequest,
    text: str,
) -> Tuple[str, str]:
    if _is_cancel(text):
        request.status = "cancelled"
        request.error = "توسط کاربر لغو شد."
        return ("دانلود لغو شد. ✅", "download_cancelled")

    entries = _request_entries(request)
    meta = request.entries if isinstance(request.entries, dict) else {}
    plan_code = str(meta.get("plan") or subscriptions.pv_plan_code(contact))
    feats = subscriptions.pv_features(plan_code)
    plan_title = subscriptions.PV_PLANS[plan_code]["title_fa"]
    caption_style = str(meta.get("caption_style") or feats.get("smart_caption") or "smart")
    try:
        plan_max_height = int(meta.get("max_height") or settings.PV_DOWNLOAD_MAX_HEIGHT or 1080)
    except (TypeError, ValueError):
        plan_max_height = int(settings.PV_DOWNLOAD_MAX_HEIGHT or 1080)
    remaining = meta.get("quota_remaining")
    if not isinstance(remaining, int):
        remaining = None
    # Per-user add-ons (Section 2).  Prefer the ones captured when the request
    # started (so a mid-flow admin change cannot alter an in-flight request);
    # fall back to resolving live for an older request without them.
    addons = meta.get("addons")
    if not isinstance(addons, dict):
        addons = subscriptions.effective_pv_addons(contact)

    def _menu_for_status(status: str) -> Optional[Tuple[str, str]]:
        """Re-render the menu text for a status (used by «قبلی»/back)."""

        if status == "awaiting_kind":
            return (_kind_menu_text(request), "download_kind_menu")
        if status == "awaiting_sort":
            return (_sort_menu_text(request), "download_sort_menu")
        if status == "awaiting_range":
            return (_range_menu_text(request), "download_range_menu")
        if status == "awaiting_count":
            return (_count_menu_text(request), "download_count_menu")
        if status == "awaiting_selection":
            window = _window_indices(request)
            if window:
                return (_window_list_text(request, window), "download_selection_menu")
            return (_range_menu_text(request), "download_range_menu")
        if status == "awaiting_quality":
            return (_quality_menu_text(plan_max_height), "download_quality_menu")
        if status == "awaiting_ratio":
            return (_ratio_menu_text(), "download_ratio_menu")
        if status == "awaiting_parts":
            return (_parts_menu_text(), "download_parts_menu")
        if status == "awaiting_part_gap":
            return (_part_gap_menu_text(), "download_part_gap_menu")
        if status == "awaiting_language":
            return (_language_menu_text(), "download_language_menu")
        if status == "awaiting_caption_length":
            return (_caption_length_menu_text(), "download_caption_length_menu")
        if status == "awaiting_header":
            return (_header_menu_text(), "download_header_menu")
        if status == "awaiting_destination":
            return (_destination_menu_text(), "download_destination_menu")
        if status == "awaiting_destination_link":
            return (_destination_picker_text(), "download_destination_link_menu")
        if status == "awaiting_tag":
            return (_tag_menu_text(), "download_tag_menu")
        if status == "awaiting_tag_gap":
            return (_tag_gap_menu_text(), "download_tag_gap_menu")
        if status == "awaiting_send_strategy":
            return (_send_strategy_menu_text(), "download_send_strategy_menu")
        return None

    if _is_back(text):
        previous = _go_back(request)
        if previous is None:
            return (
                "مرحلهٔ قبلی‌ای برای بازگشت وجود ندارد. برای شروع دوباره لینک/نام کانال را بفرست.",
                "download_back_none",
            )
        menu = _menu_for_status(previous)
        if menu is None:
            return ("مرحلهٔ قبلی قابل بازگشت نیست.", "download_back_none")
        return menu

    # -- list/form entry mode ----------------------------------------------
    if request.status in _FORM_EARLY_STATUSES and _is_form_request(text):
        request.entries = dict(request.entries or {})
        request.entries["form_base_status"] = request.status
        request.status = "awaiting_form"
        return (
            _download_form_menu_text(request, feats, addons, caption_style),
            "download_form_menu",
        )
    if request.status == "awaiting_form":
        values = _parse_download_form_values(text)
        if not values:
            return (
                "فرم را به شکل «کلید: مقدار» در چند خط بفرست (مثلاً «نوع: شورت»).\n\n"
                + _download_form_menu_text(request, feats, addons, caption_style),
                "download_form_invalid",
            )
        meta_now = dict(request.entries or {})
        base_status = str(meta_now.pop("form_base_status", "") or "awaiting_kind")
        request.entries = meta_now
        request.status = base_status
        defaults = {
            "awaiting_kind": values.get("kind") or "any",
            "awaiting_sort": values.get("sort") or "views",
            "awaiting_range": values.get("range") or values.get("count") or "10",
            "awaiting_count": values.get("count") or values.get("range") or "5",
            "awaiting_selection": values.get("selection") or "همه",
            "awaiting_quality": values.get("quality") or "best",
            "awaiting_ratio": values.get("ratio") or "original",
            "awaiting_parts": values.get("parts") or "خودکار",
            "awaiting_part_gap": values.get("part_gap") or "1",
            "awaiting_language": values.get("language") or "fa",
            "awaiting_caption_length": values.get("caption_length") or "long",
            "awaiting_header": values.get("header") or "نه",
            "awaiting_tag": values.get("tag") or "بدون تگ",
            "awaiting_tag_gap": values.get("tag_gap") or "1",
            "awaiting_send_strategy": values.get("strategy")
            or pv_downloader.send_strategy_default(),
        }
        dest_val = values.get("destination")
        dest_no = _normalize_persian(dest_val or "").casefold() in {
            "نه", "خیر", "no", "0", "ندارد", "بدون",
        }
        for _step in range(30):
            status = str(request.status or "")
            if status in {"downloading", "cancelled", "completed", "failed"}:
                break
            if status == "awaiting_destination":
                answer = "نه" if (not dest_val or dest_no) else "بله"
            elif status == "awaiting_destination_link":
                answer = str(dest_val or "").strip()
            else:
                answer = defaults.get(status)
            if answer is None:
                return (
                    "ادامهٔ فرم ممکن نشد؛ لطفاً دوباره لینک/موضوع را بفرست.",
                    "download_form_failed",
                )
            reply, intent = await _handle_download_menu_step(
                db, contact, request, str(answer)
            )
            if intent == "download_started" or request.status in {
                "downloading", "cancelled", "completed", "failed",
            }:
                return reply, intent
            if (
                intent in _DOWNLOAD_MENU_INVALID_INTENTS
                or intent.endswith("_invalid")
                or "locked" in intent
            ):
                return reply, intent
            if request.status == status and intent.startswith("download_"):
                return reply, intent
        return (
            "پردازش فرم کامل نشد؛ لطفاً دوباره تلاش کن.",
            "download_form_failed",
        )

    # -- plan-aware step routing -------------------------------------------
    def _commit_items() -> Tuple[str, str]:
        return _commit_items_for_request(
            db, contact, request, entries, feats, caption_style, remaining
        )

    def _goto_tag() -> Tuple[str, str]:
        if not feats.get("header_tag", True):
            return _goto_send_strategy()
        _record_stage(request)
        request.status = "awaiting_tag"
        return (_tag_menu_text(), "download_tag_menu")

    def _goto_send_strategy() -> Tuple[str, str]:
        # The requested behaviour: before anything starts, Herby asks the user
        # how the posts should be sent ("all at once" vs "each one as soon as
        # it is downloaded"), so an urgent post never waits for the whole queue.
        _record_stage(request)
        request.status = "awaiting_send_strategy"
        return (_send_strategy_menu_text(), "download_send_strategy_menu")

    def _goto_destination() -> Tuple[str, str]:
        if not feats.get("destination", True) or not addons.get("repo_post", True):
            return _goto_tag()
        _record_stage(request)
        request.status = "awaiting_destination"
        return (_destination_menu_text(), "download_destination_menu")

    def _goto_header() -> Tuple[str, str]:
        if not feats.get("header_tag", True):
            return _goto_destination()
        _record_stage(request)
        request.status = "awaiting_header"
        return (_header_menu_text(), "download_header_menu")

    def _goto_language() -> Tuple[str, str]:
        if caption_style == "none" or not addons.get("caption", True):
            # Caption creation is a per-user add-on (Section 2); when it is off
            # no caption is generated (``off``) and the flow moves on.
            request.caption_lang = "off"
            return _goto_header()
        _record_stage(request)
        request.status = "awaiting_language"
        return (_language_menu_text(), "download_language_menu")

    def _goto_caption_length() -> Tuple[str, str]:
        # Caption length (Section 4.1): only asked when a caption will be made.
        _record_stage(request)
        request.status = "awaiting_caption_length"
        return (_caption_length_menu_text(), "download_caption_length_menu")

    if request.status == "awaiting_sort":
        sort = _match_option(text, pv_downloader.SEARCH_SORTS)
        if not sort and _is_skip(text):
            sort = "views"
        if not sort:
            return (
                "گزینهٔ مرتب‌سازی معتبر نبود؛ یکی از شماره‌های منو را بفرست.",
                "download_sort_invalid",
            )
        request.entries = dict(request.entries or {})
        request.entries["sort"] = sort
        kind = str(request.entries.get("kind") or "")
        return await _continue_topic_search(request, kind, feats)
    if request.status == "awaiting_kind":
        kind = _match_option(text, pv_downloader.KIND_OPTIONS)
        if not kind:
            return (
                "گزینهٔ معتبری انتخاب نشد؛ یکی از شماره‌های منو را بفرست.",
                "download_kind_invalid",
            )
        request.entries = dict(request.entries or {})
        request.entries["kind"] = kind
        # Re-resolve the matching content: a channel re-reads its shorts/videos
        # tab; a topic search re-runs the search filtered to shorts or long.
        source_ref = str(request.source_ref or "").strip()
        if request.source_kind == "url" and source_ref:
            resolved = await pv_downloader.probe_kind(source_ref, kind=kind)
            resolved_entries = (
                [e for e in (resolved.get("entries") or []) if isinstance(e, dict)]
                if resolved.get("ok")
                else []
            )
            if not resolved_entries and kind != "any":
                # The requested tab may not exist (e.g. a shorts-only channel
                # asked for long videos); fall back to the channel's other
                # content so the user still gets a list to choose from.
                fallback = await pv_downloader.probe_kind(source_ref, kind="any")
                if fallback.get("ok"):
                    fb_entries = [
                        e for e in (fallback.get("entries") or []) if isinstance(e, dict)
                    ]
                    if fb_entries:
                        resolved, resolved_entries = fallback, fb_entries
            if resolved_entries:
                request.entries["entries"] = resolved_entries
                request.total_items = len(resolved_entries)
                if resolved.get("title"):
                    request.source_title = resolved.get("title")
            if resolved.get("header_count"):
                try:
                    request.entries["header_count"] = int(resolved["header_count"])
                except (TypeError, ValueError):
                    pass
        elif request.source_kind == "search" and source_ref:
            # A topic search is ordered per the user's choice (Section 3): ask
            # for the sort before the range so a popularity sort can drop
            # low-view/低-like items (nothing is invented).
            if not str(request.entries.get("sort") or "").strip():
                _record_stage(request)
                request.status = "awaiting_sort"
                return (_sort_menu_text(request), "download_sort_menu")
            return await _continue_topic_search(request, kind, feats)
        entries = _request_entries(request)
        if not entries:
            request.status = "awaiting_kind"
            label = "شورت" if kind == "short" else ("ویدیوی بلند" if kind == "long" else "این گزینه")
            return (
                f"⚠️ برای {label} نتیجه‌ای پیدا نشد؛ گزینهٔ دیگری را انتخاب کن یا موضوع را "
                "دقیق‌تر/دیگری بفرست.",
                "download_kind_empty",
            )
        _record_stage(request)
        if feats.get("posting_ranges") and request.source_kind == "url":
            # Enumerate the whole channel through the bridge so the range menu
            # can report the true total before the user picks a window.
            await _prepare_range_entries(request, kind)
            entries = _request_entries(request)
            request.status = "awaiting_range"
            return (_range_menu_text(request), "download_range_menu")
        request.status = "awaiting_count"
        return (_count_menu_text(request), "download_count_menu")
    if request.status == "awaiting_range":
        if request.source_kind == "search" and request.source_ref:
            # A topic search: fetch exactly as many matching results as the
            # range asks for (capped at the real search limit), then list them.
            topic = str(request.source_ref)
            kind = str((request.entries or {}).get("kind") or "")
            if kind not in ("short", "long"):
                kind = ""
            need = _requested_end(text, len(entries))
            if need <= 0:
                need = max(1, len(entries))
            need = min(need, _SEARCH_MAX_RESULTS)
            sort = str((request.entries or {}).get("sort") or "views")
            try:
                resolved = await pv_downloader.search(
                    topic, kind=kind or None, limit=need, sort=sort
                )
            except Exception:  # noqa: BLE001 - never break the form on a search error
                resolved = {"ok": False}
            if not resolved.get("ok"):
                return (
                    "⚠️ "
                    + str(resolved.get("message") or "جست‌وجوی موضوع ناموفق بود؛ دوباره تلاش کن."),
                    "download_probe_failed",
                )
            found = [e for e in (resolved.get("entries") or []) if isinstance(e, dict)]
            if not found:
                label = "شورت" if kind == "short" else ("ویدیوی بلند" if kind == "long" else "این نوع")
                return (
                    f"⚠️ برای {label} نتیجه‌ای پیدا نشد؛ موضوع یا نوع دیگری را امتحان کن.",
                    "download_kind_empty",
                )
            request.entries = dict(request.entries or {})
            request.entries["entries"] = found
            request.total_items = len(found)
            if resolved.get("title"):
                request.source_title = resolved.get("title")
            entries = found
            window = _resolve_window(text, len(entries))
            if not window:
                if need > 0:
                    # The requested numbers reach past what a single search can
                    # return; list every result we genuinely fetched (never
                    # invent entries beyond the cap).
                    window = list(range(1, len(entries) + 1))
                else:
                    return (
                        f"بازهٔ معتبری داده نشد. برای این موضوع {len(entries)} نتیجه آمده "
                        f"(حداکثر {_SEARCH_MAX_RESULTS}). مثلاً «20» یا «همه». برای لغو «لغو».",
                        "download_range_invalid",
                    )
            request.entries["window"] = window
            _record_stage(request)
            request.status = "awaiting_selection"
            return (_window_list_text(request, window), "download_selection_menu")
        # A range like «500 تا 600» may reach past what the first probe fetched
        # (capped at PV_DOWNLOAD_MAX_ITEMS); enumerate enough of the channel
        # before listing the window so the numbers are real, never invented.
        need = _requested_end(text, len(entries))
        if need > len(entries) and request.source_kind == "url" and request.source_ref:
            kind = str((request.entries or {}).get("kind") or "any")
            refreshed = await pv_downloader.probe_kind(
                request.source_ref, kind=kind, limit=need
            )
            if refreshed.get("ok"):
                grown = [
                    e for e in (refreshed.get("entries") or []) if isinstance(e, dict)
                ]
                if len(grown) > len(entries):
                    request.entries = dict(request.entries or {})
                    request.entries["entries"] = grown
                    entries = grown
        window = _resolve_window(text, len(entries))
        if not window:
            total = max(1, len(entries))
            return (
                f"بازهٔ معتبری داده نشد. این کانال {total} پست دارد (۱ تا {total}). "
                "مثلاً «500 تا 600» یا «20» (۲۰ پست آخر) یا «همه». برای لغو «لغو».",
                "download_range_invalid",
            )
        request.entries = dict(request.entries or {})
        request.entries["window"] = window
        _record_stage(request)
        request.status = "awaiting_selection"
        return (_window_list_text(request, window), "download_selection_menu")
    if request.status == "awaiting_selection":
        window = _window_indices(request)
        if not window:
            request.status = "awaiting_range"
            return (_range_menu_text(request), "download_range_menu")
        window_set = set(window)
        picked: List[int]
        if _normalize_persian(text).casefold() in _ALL_WORDS:
            picked = list(window)
        else:
            parsed = _parse_selection(text, len(entries))
            if not parsed:
                return (
                    "انتخاب معتبری نشد. یک شماره (مثلاً «550»)، چند شماره/بازه "
                    "(«500 تا 510») یا «همه» را بفرست. برای لغو «لغو».",
                    "download_selection_invalid",
                )
            picked = [i for i in parsed if i in window_set]
            if not picked:
                lo, hi = min(window), max(window)
                return (
                    f"شماره‌ها باید داخل بازهٔ {lo} تا {hi} باشند. دوباره بفرست یا برای "
                    "تغییر بازه «قبلی» را بزن. برای لغو «لغو».",
                    "download_selection_out_of_range",
                )
        chosen = [entries[i - 1] for i in picked if 1 <= i <= len(entries)]
        if not chosen:
            return (
                "پستی برای این انتخاب پیدا نشد؛ شماره‌ها را داخل بازه بفرست.",
                "download_selection_invalid",
            )
        if remaining is not None and remaining >= 0 and len(chosen) > remaining:
            return (
                subscriptions.QUOTA_EXHAUSTED_MESSAGE,
                "download_quota_exceeded_count",
            )
        request.entries = dict(request.entries or {})
        request.entries["chosen"] = chosen
        request.selected = list(range(1, len(chosen) + 1))
        _record_stage(request)
        request.status = "awaiting_quality"
        # List the selected posts first, then continue to the quality step.
        confirm = _selection_confirm_text(chosen)
        quality_text = _quality_menu_text(plan_max_height)
        reply = f"{confirm}\n\n{quality_text}" if confirm else quality_text
        return (reply, "download_quality_menu")
    if request.status == "awaiting_count":
        allow_ranges = bool(feats.get("posting_ranges", False))
        kind = _classify_count_input(text)
        if kind in ("all", "range") and not allow_ranges:
            return (
                "🔒 انتخاب بازه‌ای/گروهی («20 تا 50» یا «همه») در پلن نقره‌ای و طلایی فعال است. "
                "برای پلن فعلی می‌توانی یک عدد (مثلاً «5» برای ۵ پست آخر) یا شمارهٔ یک پست "
                "(مثلاً «فقط 30») بفرستی. برای لغو «لغو».",
                "download_range_locked",
            )
        chosen = _resolve_count(text, entries, allow_ranges=allow_ranges)
        if not chosen:
            return (
                "تعداد/شمارهٔ معتبری داده نشد. مثال: «5»، «فقط 30» یا «1,3-5». برای لغو «لغو».",
                "download_count_invalid",
            )
        # Subscription reminder + honest over-limit stop: if the user asked for
        # more posts than the plan allows this period, do not silently start a
        # larger job — tell them the remaining allowance and let them re-pick.
        if remaining is not None and remaining >= 0 and len(chosen) > remaining:
            return (
                subscriptions.QUOTA_EXHAUSTED_MESSAGE,
                "download_quota_exceeded_count",
            )
        request.entries = dict(request.entries or {})
        request.entries["chosen"] = chosen
        request.selected = list(range(1, len(chosen) + 1))
        _record_stage(request)
        request.status = "awaiting_quality"
        # List the selected posts first, then continue to the quality step.
        confirm = _selection_confirm_text(chosen)
        quality_text = _quality_menu_text(plan_max_height)
        reply = f"{confirm}\n\n{quality_text}" if confirm else quality_text
        return (reply, "download_quality_menu")
    if request.status == "awaiting_quality":
        quality = _match_option(text, subscriptions.quality_options_for(plan_max_height))
        if not quality:
            return (
                "کیفیت معتبری انتخاب نشد؛ یکی از شماره‌های منو را بفرست.",
                "download_quality_invalid",
            )
        request.quality = quality
        # Shorts may be re-framed to a chosen aspect ratio (Section 3).  Only ask
        # when the whole selection is shorts and the output is not audio-only.
        if (
            quality != "audio"
            and _chosen_are_shorts(request)
            and not str((request.entries or {}).get("ratio") or "").strip()
        ):
            _record_stage(request)
            request.status = "awaiting_ratio"
            return (_ratio_menu_text(), "download_ratio_menu")
        if feats.get("part_split", True) and _needs_part_question(request):
            _record_stage(request)
            request.status = "awaiting_parts"
            return (_parts_menu_text(), "download_parts_menu")
        return _goto_language()
    if request.status == "awaiting_ratio":
        ratio = _match_option(text, pv_downloader.RATIO_OPTIONS)
        if not ratio and _is_skip(text):
            ratio = "original"
        if not ratio:
            return (
                "نسبت معتبری انتخاب نشد؛ یکی از شماره‌های منو را بفرست.",
                "download_ratio_invalid",
            )
        request.entries = dict(request.entries or {})
        request.entries["ratio"] = ratio
        if feats.get("part_split", True) and _needs_part_question(request):
            _record_stage(request)
            request.status = "awaiting_parts"
            return (_parts_menu_text(), "download_parts_menu")
        return _goto_language()
    if request.status == "awaiting_parts":
        parts = _resolve_parts(text)
        if parts is None:
            return (
                "گزینهٔ تقسیم معتبر نبود. «خودکار» یا مثلاً «15 دقیقه» یا «18 مگ» را بفرست. "
                "برای لغو «لغو».",
                "download_parts_invalid",
            )
        if parts.get("ask") == "minutes":
            return (
                "⏱ هر پارت چند دقیقه باشد؟ مثال: «15 دقیقه» را بفرست.",
                "download_parts_ask_minutes",
            )
        if parts.get("ask") == "mb":
            cap = int(settings.PV_DOWNLOAD_PART_MAX_MB or 20)
            return (
                f"📦 هر پارت چند مگ باشد؟ (حداکثر {cap}) مثال: «18 مگ» را بفرست.",
                "download_parts_ask_mb",
            )
        request.entries = dict(request.entries or {})
        request.entries["part_mode"] = str(parts.get("part_mode") or "auto")
        if parts.get("part_minutes"):
            request.entries["part_minutes"] = parts["part_minutes"]
        if parts.get("part_mb"):
            request.entries["part_mb"] = parts["part_mb"]
        # Ask how much space to leave around the «📦 پارت i از N» note.
        _record_stage(request)
        request.status = "awaiting_part_gap"
        return (_part_gap_menu_text(), "download_part_gap_menu")
    if request.status == "awaiting_part_gap":
        blank = _resolve_blank_lines(text)
        if blank is None:
            return (
                "یک عدد بین ۰ تا ۳ بفرست (تعداد خط خالی بین پیام پارت و کپشن/تگ).",
                "download_part_gap_invalid",
            )
        request.entries = dict(request.entries or {})
        request.entries["part_gap"] = blank + 1
        return _goto_language()
    if request.status == "awaiting_language":
        lang = _match_option(text, pv_downloader.LANGUAGE_OPTIONS)
        if not lang and _is_skip(text):
            lang = "off"
        if not lang:
            return (
                "زبان معتبری انتخاب نشد؛ شمارهٔ منو یا «رد کردن» را بفرست.",
                "download_language_invalid",
            )
        request.caption_lang = lang
        if lang == "off":
            return _goto_header()
        # A caption will be made -> ask the length (Section 4.1).
        return _goto_caption_length()
    if request.status == "awaiting_caption_length":
        length = _match_option(text, pv_downloader.CAPTION_LENGTH_OPTIONS)
        if not length and _is_skip(text):
            length = "long"
        if not length:
            return (
                "گزینهٔ معتبر نبود؛ عدد ۱ (کوتاه) یا ۲ (بلند) را بفرست.",
                "download_caption_length_invalid",
            )
        request.entries = dict(request.entries or {})
        request.entries["caption_length"] = length
        return _goto_header()
    if request.status == "awaiting_header":
        choice = _yesno(text)
        if choice is None:
            return ("لطفاً «بله» یا «نه» را بفرست.", "download_header_invalid")
        request.entries = dict(request.entries or {})
        request.entries["header"] = bool(choice)
        return _goto_destination()
    if request.status == "awaiting_destination":
        choice = _yesno(text)
        if choice is None:
            return ("لطفاً «بله» یا «نه» را بفرست.", "download_destination_invalid")
        request.entries = dict(request.entries or {})
        if not choice:
            request.entries.pop("destination", None)
            return _goto_tag()
        if not addons.get("repo_target", True):
            # Choosing a *specific* repository target is its own add-on.
            request.entries.pop("destination", None)
            tag_reply, _ = _goto_tag()
            return (
                "🔒 «ارسال به مخزن مورد نظر» برای حساب شما فعال نیست؛ فایل‌ها به "
                "پیوی خودت ارسال می‌شود. برای فعال‌کردن این قابلیت از مدیر بخواه.\n\n"
                + tag_reply,
                "download_repo_target_locked",
            )
        # Every time the user picks «send to a specific repository», ask the
        # bridge to refresh the real groups/channels list first.
        await refresh_joined_destinations()
        _record_stage(request)
        request.status = "awaiting_destination_link"
        return (_destination_picker_text(), "download_destination_link_menu")
    if request.status == "awaiting_destination_link":
        # First try a numeric pick from the joined-groups list, then a link.
        resolved = _destination_from_choice(text)
        if resolved is None:
            resolved = resolve_destination(text)
        if not resolved.get("ok"):
            await refresh_joined_destinations()
            return (
                "⚠️ این مقصد را در فهرست گروه‌ها/کانال‌های ربات پیدا نکردم. مطمئن شوید ربات را "
                "به آن گروه/کانال اضافه کرده‌اید (برای کانال: ادمین با اجازهٔ ارسال)، سپس شمارهٔ "
                "آن را از فهرست یا لینک/آیدی درست را بفرستید.\n"
                + _destination_picker_text(),
                "download_destination_not_found",
            )
        request.entries = dict(request.entries or {})
        request.entries["destination"] = {
            "peer_id": resolved["peer_id"],
            "title": resolved.get("title"),
            "type": resolved.get("type"),
            "username": resolved.get("username"),
        }
        _record_stage(request)
        request.status = "awaiting_tag"
        return (
            f"✅ مقصد ثبت شد: «{resolved.get('title') or resolved['peer_id']}».\n"
            + _tag_menu_text(),
            "download_tag_menu",
        )
    if request.status == "awaiting_tag":
        raw_tag = _normalize_persian(text).casefold()
        tag = "" if raw_tag in {"بدون تگ", "بدونتگ", "no tag", "notag", "-", "هیچ"} else text.strip()[:500]
        request.entries = dict(request.entries or {})
        request.entries["tag"] = tag
        if not tag:
            # No tag -> nothing to space, so skip the gap question.
            request.entries["tag_gap"] = 2
            return _goto_send_strategy()
        # The spacing between caption and tag is always chosen by the user.
        _record_stage(request)
        request.status = "awaiting_tag_gap"
        return (_tag_gap_menu_text(), "download_tag_gap_menu")
    if request.status == "awaiting_tag_gap":
        blank = _resolve_blank_lines(text)
        if blank is None:
            return (
                "یک عدد بین ۰ تا ۳ بفرست (تعداد خط خالی بین کپشن و تگ).",
                "download_tag_gap_invalid",
            )
        request.entries = dict(request.entries or {})
        request.entries["tag_gap"] = blank + 1
        return _goto_send_strategy()
    if request.status == "awaiting_send_strategy":
        strategy = _resolve_send_strategy(text)
        if not strategy and _is_skip(text):
            strategy = pv_downloader.send_strategy_default()
        if not strategy:
            return (
                "یکی از دو گزینهٔ منو را بفرست (۱ = همه یک‌جا، ۲ = فوری) یا «رد کردن» "
                "برای پیش‌فرض. برای لغو «لغو».",
                "download_send_strategy_invalid",
            )
        request.entries = dict(request.entries or {})
        request.entries["send_strategy"] = strategy
        return _commit_items()
    return ("این درخواست قابل ادامه نیست؛ دوباره لینک را بفرست.", "download_menu_unknown")


# A menu step that could not understand the answer.  After a few of these in a
# row the form *auto-closes* so the chat can never get stuck replying
# «گزینهٔ معتبری انتخاب نشد؛ یکی از شماره‌های منو را بفرست» forever.
_DOWNLOAD_MENU_INVALID_INTENTS = frozenset({
    "download_kind_invalid",
    "download_sort_invalid",
    "download_range_invalid",
    "download_selection_invalid",
    "download_selection_out_of_range",
    "download_count_invalid",
    "download_quality_invalid",
    "download_ratio_invalid",
    "download_parts_invalid",
    "download_part_gap_invalid",
    "download_language_invalid",
    "download_header_invalid",
    "download_destination_invalid",
    "download_tag_gap_invalid",
    "download_send_strategy_invalid",
})
_DOWNLOAD_MENU_MAX_INVALID = 3
_ESCAPE_HINT = "برای خروج از فرم «لغو» را بفرست."


async def _handle_download_menu(
    db: AsyncSession,
    contact: PrivateChatContact,
    request: PvDownloadRequest,
    text: str,
) -> Tuple[str, str]:
    """Run one download-form step, tracking invalid answers as an escape hatch.

    Every menu accepts «لغو»; if the user sends three unrecognised answers in a
    row the form closes by itself and the next message is ordinary chat again.
    """

    reply, intent = await _handle_download_menu_step(db, contact, request, text)
    entries = request.entries if isinstance(request.entries, dict) else {}
    attempts = int(entries.get("invalid_attempts") or 0)
    if intent in _DOWNLOAD_MENU_INVALID_INTENTS:
        attempts += 1
        if attempts >= _DOWNLOAD_MENU_MAX_INVALID:
            request.entries = dict(entries)
            request.entries["invalid_attempts"] = 0
            request.status = "cancelled"
            request.error = "به دلیل پاسخ‌های نامعتبر مکرر بسته شد."
            return (
                "چند بار پاسخت با گزینه‌های منو جور نشد، پس این فرم را بستم تا "
                "حالت عادی برگردد. 🌱\nهر وقت خواستی دوباره لینک یا موضوع را بفرست، "
                "یا «کمک» بگیر.",
                "download_flow_escaped",
            )
        request.entries = dict(entries)
        request.entries["invalid_attempts"] = attempts
        if _ESCAPE_HINT not in reply:
            reply = f"{reply}\n({_ESCAPE_HINT})"
        return (reply, intent)
    if attempts:
        request.entries = dict(entries)
        request.entries["invalid_attempts"] = 0
    return (reply, intent)


# ---------------------------------------------------------------------------
# Inbound processing
# ---------------------------------------------------------------------------


def _event_key(payload: Dict[str, Any], user_id: str) -> str:
    mid = str(payload.get("bridge_mid") or payload.get("message_id") or "").strip()
    if not mid:
        seed = f"{user_id}:{payload.get('text') or ''}:{payload.get('date') or ''}"
        mid = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]
    return f"pv:{user_id}:{mid}"[:200]


def _media_summary(media: Any) -> Dict[str, Any]:
    raw = media if isinstance(media, dict) else {}
    out: Dict[str, Any] = {}
    for key in (
        "kind", "mime", "mime_type", "filename", "file_name", "size", "width",
        "height", "duration", "doc_id", "media_key",
    ):
        if raw.get(key) is not None:
            value = raw.get(key)
            if isinstance(value, str):
                value = value[:200]
            out[key] = value
    return out


def _normalize_persian(text: str) -> str:
    value = (
        str(text or "")
        .translate(_DIGIT_TRANS)
        .replace("ي", "ی")
        .replace("ك", "ک")
        .replace("\u200c", " ")
    )
    value = re.sub(r"[\u064B-\u065F\u0670]", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    value = re.sub(r"[.!؟?،,؛;:]+$", "", value).strip()
    return value


async def _record_message(
    db: AsyncSession,
    contact: PrivateChatContact,
    *,
    direction: str,
    text: str,
    message_id: Optional[str] = None,
    reply_to: Optional[str] = None,
    message_type: str = "text",
    media: Optional[Dict[str, Any]] = None,
    status: str = "received",
    intent: Optional[str] = None,
    error: Optional[str] = None,
) -> PrivateChatMessage:
    msg = PrivateChatMessage(
        contact_id=contact.id,
        user_id=contact.user_id,
        peer_id=contact.peer_id or contact.user_id,
        direction=direction,
        message_id=str(message_id)[:128] if message_id is not None else None,
        reply_to_message_id=str(reply_to)[:128] if reply_to is not None else None,
        message_type=message_type or "text",
        text=str(text or "")[:4000],
        media=dict(media or {}),
        status=status,
        intent=intent,
        error=scrub_text(error, limit=300) if error else None,
    )
    db.add(msg)
    await db.flush()
    return msg


async def _load_chat_history(
    db: AsyncSession, contact: PrivateChatContact
) -> List[Dict[str, str]]:
    limit = max(2, int(settings.AI_CONTEXT_MAX_MESSAGES or 20))
    cutoff = _now() - timedelta(hours=max(1, int(settings.AI_CONTEXT_TTL_HOURS or 24)))
    rows = (
        await db.execute(
            select(PrivateChatMessage)
            .where(
                PrivateChatMessage.contact_id == contact.id,
                PrivateChatMessage.intent == PV_CHAT_INTENT,
                PrivateChatMessage.created_at >= cutoff,
            )
            .order_by(PrivateChatMessage.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    history: List[Dict[str, str]] = []
    for row in reversed(rows):
        role = "user" if row.direction == "in" else "assistant"
        if row.text and row.text.strip():
            history.append({"role": role, "content": row.text[:2000]})
    return history


def _pv_system_prompt(contact: PrivateChatContact) -> str:
    name = " ".join(part for part in (contact.first_name, contact.last_name) if part).strip()
    label = name or (f"@{contact.username}" if contact.username else contact.user_id)
    return (
        "تو «هربی» هستی؛ دستیار هوشمند و صمیمی این حساب در ایتا. این گفتگو یک "
        "«پیوی» (چت خصوصی) در ایتا است.\n"
        f"کاربر مجاز این پیوی: {label}.\n"
        "قواعد این پیوی:\n"
        "۱) فقط به فارسی و کوتاه، دقیق و مفید پاسخ بده.\n"
        "۲) تو در پیوی دسترسی مدیریت گروه، قفل/باز کردن، حذف پیام، تغییر عنوان، "
        "قوانین گروه یا ارسال به گروه/کانال را نداری؛ اگر کاربر چنین چیزی خواست، "
        "صادقانه بگو که این کارها فقط در گروه و توسط مدیران انجام می‌شود.\n"
        "۳) برای موضوع‌های روز، اخبار جدید، اطلاعات نامطمئن یا هر چیزی که به جستجوی "
        "وب نیاز دارد، از ابزار web_search استفاده کن؛ اگر نتیجه نداد کوئری را دو-سه بار "
        "بازنویسی کن و باز بگرد و سپس خودت تحلیل کن و پاسخ مفید بده.\n"
        "۴) اگر کاربر خواست ویدیو/پست از یوتیوب، اینستاگرام یا هر سایتی دانلود شود، فقط "
        "کافی است لینک یا نام کانال را بفرستد؛ سیستم خودش منوی انتخاب پست، کیفیت و زبان "
        "کپشن را نشان می‌دهد. تو خودت دانلود نمی‌کنی و فقط راهنمایی کن.\n"
        "۵) هرگز اطلاعات حساس یا حدس‌های ساختگی را به‌عنوان واقعیت ارائه نده.\n"
        "۶) اگر کاربر «کمک» یا «HELP» فرستاد، راهنمای کارها (چت، دانلود ویدیو، "
        "کپشن‌نویسی) برایش ارسال می‌شود؛ تو خودت کوتاه راهنمایی کن.\n"
        + IDENTITY_PROMPT
        + ANTI_REFUSAL_PROMPT
    )


async def _ai_chat_reply(
    db: AsyncSession,
    engine: Any,
    contact: PrivateChatContact,
    history: List[Dict[str, str]],
    text: str,
    *,
    enable_web_search: bool = True,
) -> Tuple[str, Dict[str, Any]]:
    if not getattr(engine, "enabled", True):
        return (
            "هوش مصنوعی محلی (Ollama) در حال حاضر غیرفعال است؛ بعداً دوباره تلاش کن.",
            {"ai": False, "reason": "disabled"},
        )
    messages = build_messages(_pv_system_prompt(contact), history, text)
    tools = [
        item
        for item in TOOL_DEFINITIONS
        if isinstance(item, dict)
        and isinstance(item.get("function"), dict)
        and item["function"].get("name") == "web_search"
    ]
    if not enable_web_search:
        tools = []
    tool_trace: List[Dict[str, Any]] = []
    reply = ""
    can_tools = bool(tools) and callable(getattr(engine, "chat_with_tools", None))
    try:
        if can_tools:
            max_rounds = max(1, min(3, int(settings.AI_AGENT_MAX_TOOL_ROUNDS or 3)))
            resp = None
            for round_index in range(max_rounds):
                resp = await engine.chat_with_tools(
                    messages,
                    tools,
                    temperature=0.3,
                    max_tokens=int(settings.AI_MAX_TOKENS or 800),
                )
                calls = getattr(resp, "tool_calls", None) or []
                if not calls:
                    reply = str(getattr(resp, "text", "") or "").strip()
                    break
                assistant_msg: Dict[str, Any] = {
                    "role": "assistant",
                    "content": getattr(resp, "text", "") or "",
                    "tool_calls": [
                        {
                            "id": call.get("id") or f"call_{i + 1}",
                            "type": "function",
                            "function": {
                                "name": call.get("name") or "",
                                "arguments": json.dumps(
                                    call.get("arguments") or {}, ensure_ascii=False
                                ),
                            },
                        }
                        for i, call in enumerate(calls)
                    ],
                }
                messages.append(assistant_msg)
                for call in calls:
                    tool_name = str(call.get("name") or "")
                    tool_args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
                    if tool_name != "web_search":
                        outcome = {
                            "ok": False,
                            "message": "این ابزار در پیوی در دسترس نیست.",
                            "detail": {"error": "tool_not_allowed_in_pv"},
                            "actions": [],
                        }
                    else:
                        try:
                            outcome = await execute_tool(
                                db,
                                None,  # type: ignore[arg-type] - web_search accepts no group
                                None,
                                tool_name,
                                tool_args,
                                allow_management=False,
                            )
                        except Exception as exc:  # pragma: no cover - defensive
                            logger.warning("PV web_search failed: %s", exc)
                            outcome = {
                                "ok": False,
                                "message": f"جستجوی وب ناموفق بود: {str(exc)[:200]}",
                                "detail": {"error": "search_failed"},
                                "actions": [],
                            }
                    tool_trace.append(
                        {
                            "name": tool_name,
                            "ok": bool(outcome.get("ok")),
                            "arguments": tool_args,
                        }
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id") or "",
                            "name": tool_name,
                            "content": json.dumps(
                                {
                                    "ok": bool(outcome.get("ok")),
                                    "message": outcome.get("message") or "",
                                    "detail": outcome.get("detail") or {},
                                },
                                ensure_ascii=False,
                            ),
                        }
                    )
                if round_index == max_rounds - 1:
                    resp = None
            if not reply and resp is not None:
                reply = str(getattr(resp, "text", "") or "").strip()
        else:
            reply = await engine.chat(
                messages,
                temperature=0.3,
                max_tokens=int(settings.AI_MAX_TOKENS or 800),
            )
            # ``chat()`` returns the engine's technical message on failure
            # (instead of raising).  Never send that to a member: mask it with a
            # calm, generic Persian reply (the reason stays in the log/detail).
            if getattr(engine, "last_chat_failed", False):
                logger.warning("PV AI chat failed; masking the engine message")
                reply = (
                    "متأسفانه الان ارتباط با سرویس هوش مصنوعی برقرار نشد. 🙏\n"
                    "لطفاً چند لحظه بعد دوباره تلاش کن؛ اگر مشکل تکرار شد به سازنده گزارش بده."
                )
    except AIUnavailable as exc:
        # Never send a raw/engine error to the user: log the technical reason
        # (and keep it in the dashboard detail) but reply with a calm, generic
        # Persian message that never mentions Ollama or any internal error.
        logger.warning("PV AI unavailable: %s", exc)
        return (
            "متأسفانه الان ارتباط با سرویس هوش مصنوعی برقرار نشد. 🙏\n"
            "لطفاً چند لحظه بعد دوباره تلاش کن؛ اگر مشکل تکرار شد به سازنده گزارش بده.",
            {"ai": False, "tool_calls": tool_trace, "ai_error": str(exc)[:300]},
        )
    except Exception as exc:
        logger.exception("PV AI chat failed")
        return (
            "متأسفانه در پاسخ‌دهی هوش مصنوعی مشکلی پیش آمد. 🙏\n"
            "لطفاً چند لحظه بعد دوباره تلاش کن؛ اگر مشکل تکرار شد به سازنده گزارش بده.",
            {"ai": False, "tool_calls": tool_trace, "ai_error": str(exc)[:300]},
        )
    reply = str(reply or "").strip()
    # Anti-refusal: if the model gave a dead-end knowledge reply (or nothing) but
    # web search is available, retry once with a strong "go search + analyse"
    # nudge instead of letting the user sit with «نمی‌توانم/نمی‌دانم».
    if enable_web_search and can_tools and (not reply or looks_like_knowledge_refusal(reply)):
        try:
            retry_messages: List[Dict[str, Any]] = list(messages) + [
                {"role": "user", "content": SEARCH_RETRY_NUDGE}
            ]
            retry_resp = await engine.chat_with_tools(
                retry_messages,
                tools,
                temperature=0.2,
                max_tokens=int(settings.AI_MAX_TOKENS or 800),
            )
            retry_calls = getattr(retry_resp, "tool_calls", None) or []
            retry_text = str(getattr(retry_resp, "text", "") or "").strip()
            if retry_calls:
                retry_messages.append(
                    {
                        "role": "assistant",
                        "content": getattr(retry_resp, "text", "") or "",
                        "tool_calls": [
                            {
                                "id": call.get("id") or f"rt_{i + 1}",
                                "type": "function",
                                "function": {
                                    "name": call.get("name") or "",
                                    "arguments": json.dumps(
                                        call.get("arguments") or {}, ensure_ascii=False
                                    ),
                                },
                            }
                            for i, call in enumerate(retry_calls)
                        ],
                    }
                )
                for call in retry_calls:
                    tool_name = str(call.get("name") or "")
                    tool_args = (
                        call.get("arguments")
                        if isinstance(call.get("arguments"), dict)
                        else {}
                    )
                    if tool_name != "web_search":
                        outcome: Dict[str, Any] = {
                            "ok": False,
                            "message": "این ابزار در پیوی در دسترس نیست.",
                            "detail": {"error": "tool_not_allowed_in_pv"},
                            "actions": [],
                        }
                    else:
                        try:
                            outcome = await execute_tool(
                                db,
                                None,  # type: ignore[arg-type] - web_search accepts no group
                                None,
                                tool_name,
                                tool_args,
                                allow_management=False,
                            )
                        except Exception as exc:  # pragma: no cover - defensive
                            logger.warning("PV retry web_search failed: %s", exc)
                            outcome = {
                                "ok": False,
                                "message": f"جستجوی وب ناموفق بود: {str(exc)[:200]}",
                                "detail": {"error": "search_failed"},
                                "actions": [],
                            }
                    tool_trace.append(
                        {"name": tool_name, "ok": bool(outcome.get("ok")), "arguments": tool_args}
                    )
                    retry_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id") or "",
                            "name": tool_name,
                            "content": json.dumps(
                                {
                                    "ok": bool(outcome.get("ok")),
                                    "message": outcome.get("message") or "",
                                    "detail": outcome.get("detail") or {},
                                },
                                ensure_ascii=False,
                            ),
                        }
                    )
                follow = await engine.chat_with_tools(
                    retry_messages,
                    tools,
                    temperature=0.2,
                    max_tokens=int(settings.AI_MAX_TOKENS or 800),
                )
                retry_text = str(getattr(follow, "text", "") or "").strip() or retry_text
            if retry_text and not looks_like_knowledge_refusal(retry_text):
                reply = retry_text
        except Exception as exc:  # pragma: no cover - retry must never break replies
            logger.warning("PV anti-refusal retry failed: %s", exc)
    if not reply:
        reply = "متأسفانه پاسخی دریافت نشد؛ لطفاً دوباره تلاش کن."
    return reply, {"ai": True, "tool_calls": tool_trace}


def _image_request(text: str, reply_text: Optional[str] = None) -> Tuple[bool, str, bool]:
    """Detect a PV image request and resolve its prompt.

    Returns ``(True, prompt, used_reply)`` for an image request (``prompt`` may
    be empty when the user only said «عکس بساز»), ``(False, "", False)``
    otherwise.  A bare request falls back to the replied-to text so replying to
    a post with «عکس بساز» renders that post's content, exactly like the group
    flow (``used_reply`` is then True).
    """

    try:
        from app.bot.handlers.natural import parse_natural

        parsed = parse_natural(text)
    except Exception:  # pragma: no cover - parser must never break PV
        return False, "", False
    if str(getattr(parsed, "intent", "")) != "fun_image":
        return False, "", False
    prompt = str(getattr(parsed, "text_arg", None) or "").strip()
    used_reply = False
    if not prompt:
        prompt = str(reply_text or "").strip()
        used_reply = bool(prompt)
    return True, prompt, used_reply


async def _handle_image_request(
    db: AsyncSession,
    contact: PrivateChatContact,
    settings_row: PrivateChatSetting,
    engine: Any,
    prompt: str,
    *,
    from_reply: bool = False,
    reply_to_mid: Optional[int] = None,
) -> Tuple[str, str, bool, Dict[str, Any]]:
    """Generate a real image and queue it for PV delivery.

    Returns ``(reply, intent, queued, detail)``.  On success ``reply`` is empty
    (the caption travels with the photo) and the image is queued to the bridge
    outbox tagged ``pv:<user_id>``; delivery stays pending until a real bridge
    result confirms the upload.  Nothing is ever claimed delivered here.
    """

    from app.bot.services import media as media_service

    if not bool(getattr(settings_row, "ai_enabled", True)):
        return ("چت هوش مصنوعی در پیوی در حال حاضر غیرفعال است.", "ai_disabled", False, {})
    if not str(prompt or "").strip():
        return (
            "🎨 چه تصویری بسازم؟ کافی است بنویسی «عکس بساز: یک گربه فضانورد» یا روی یک "
            "پیام ریپلای کنی و بنویسی «عکس بساز» تا همان پیام را تصویر کنم.",
            "image_usage",
            False,
            {},
        )
    if not subscriptions.pv_feature(contact, "image_gen", default=False):
        plan_title = subscriptions.PV_PLANS[subscriptions.pv_plan_code(contact)]["title_fa"]
        return (
            f"🎨 ساخت تصویر در پلن «{plan_title}» فعال نیست. برای استفاده از «عکس بساز» "
            "پلن خود را ارتقا بده.",
            "image_locked",
            False,
            {},
        )
    if not bool(getattr(settings, "IMAGE_GENERATION_ENABLED", True)):
        return ("🎨 ساخت تصویر در حال حاضر غیرفعال است؛ کمی بعد دوباره تلاش کن.", "image_disabled", False, {})
    try:
        outcome = await media_service.generate_image(
            db,
            None,
            None,
            prompt,
            gateway=engine,
            from_reply=bool(from_reply),
            user_id=str(getattr(contact, "user_id", "") or ""),
            commit=False,
        )
    except Exception as exc:  # pragma: no cover - generation must never crash PV
        logger.warning("PV image generation failed: %s", exc)
        return ("🎨 ساخت تصویر ناموفق بود؛ کمی بعد دوباره تلاش کن.", "image_failed", False, {})
    if not outcome.get("ok") or not outcome.get("action"):
        caption = str(outcome.get("caption") or "").strip() or (
            "🎨 ساخت تصویر ناموفق بود؛ کمی بعد دوباره تلاش کن."
        )
        return (caption, "image_failed", False, dict(outcome.get("detail") or {}))
    action = dict(outcome["action"] or {})
    bridge_service.enqueue_private_photo(
        str(contact.user_id),
        str(contact.user_id),
        str(action.get("image_b64") or ""),
        caption=str(outcome.get("caption") or action.get("caption") or ""),
        mime=str(action.get("mime") or "image/jpeg"),
        filename=str(action.get("filename") or ""),
        width=action.get("width"),
        height=action.get("height"),
        reply_to_mid=reply_to_mid,
    )
    detail = dict(outcome.get("detail") or {})
    detail["image_queued"] = True
    return "", "image_sent", True, detail


_PV_ENTERTAINMENT_INTENTS = {
    "fun_joke",
    "fun_fact",
    "fun_hafez",
    "fun_quote",
    "fun_quran",
    "fun_weather",
    "fun_math",
    "fun_currency",
    "fun_bourse",
    "fun_news",
    "economy_rates",
    "calendar_today",
    "date_convert",
}


async def pv_entertainment_reply(text: str) -> Optional[Tuple[str, str]]:
    """Answer the group entertainment commands in PV too (no group needed).

    Uses the same services/fallbacks as the group dispatcher so فکت، جوک، فال
    حافظ، هوا، ارز، بورس، اخبار، محاسبه، تقویم و بازی‌ها work in private chat.
    Returns ``None`` when the text is not an entertainment command.
    """

    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        from app.bot.handlers.natural import parse_natural

        parsed = parse_natural(raw)
    except Exception:
        return None
    intent = str(getattr(parsed, "intent", "") or "")
    if intent not in _PV_ENTERTAINMENT_INTENTS:
        # Group games (dice/coin/rock-paper-scissors/riddle/...).
        try:
            from app.bot.services import games as games_service

            game_reply = games_service.play(raw)
        except Exception:
            game_reply = None
        if game_reply:
            return (str(game_reply), "fun_game")
        return None
    from app.bot.services import fun as fun_service

    arg = str(getattr(parsed, "text_arg", None) or "").strip()
    try:
        if intent == "fun_joke":
            return (fun_service.get_joke(), intent)
        if intent == "fun_fact":
            return (fun_service.get_fact(), intent)
        if intent == "fun_hafez":
            return (fun_service.get_hafez(), intent)
        if intent == "fun_quote":
            return (fun_service.get_daily_quote(), intent)
        if intent == "fun_quran":
            return (
                "📖 برای دریافت آیهٔ قرآن کافی است بپرسی «یک آیه قرآن با ترجمه بفرست»؛ "
                "در پیوی آیهٔ تصادفی از پایگاه‌دادهٔ گروه در دسترس نیست، ولی هوش "
                "مصنوعی محلی می‌تواند آیه و ترجمه را برایت بنویسد.",
                intent,
            )
        if intent == "fun_weather":
            return (await fun_service.get_weather(arg or "تهران"), intent)
        if intent == "fun_math":
            return (fun_service.get_math(arg), intent)
        if intent in {"fun_currency", "economy_rates"}:
            low = raw.casefold()
            if "بورس" in low:
                return (await fun_service.get_bourse(), intent)
            return (await fun_service.get_currency(), intent)
        if intent == "fun_bourse":
            return (await fun_service.get_bourse(), intent)
        if intent == "fun_news":
            return (await fun_service.get_news(), intent)
        if intent == "calendar_today":
            from app.bot.services import calendar_service

            return (calendar_service.format_calendar_reply("Asia/Tehran"), intent)
        if intent == "date_convert":
            from app.bot.services import calendar_service

            return (
                calendar_service.format_date_conversion(
                    arg, source=str(getattr(parsed, "action", None) or "auto")
                ),
                intent,
            )
    except Exception as exc:  # pragma: no cover - never break PV replies
        logger.debug("PV entertainment failed (%s): %s", intent, exc)
        return ("متأسفانه دریافت این مورد الان ممکن نشد؛ کمی بعد دوباره تلاش کن.", intent)
    return None


_MEDIA_FETCH_MAX_BYTES = 12 * 1024 * 1024
_MEDIA_ANALYZE_TIMEOUT = 20.0

# Shared with the group chat: explicit-request detection for media analysis.
looks_like_media_analysis_request = media_analysis.looks_like_media_analysis_request


async def _fetch_pv_media_bytes(
    peer_id: str, mid: Any, *, wait_seconds: float = _MEDIA_ANALYZE_TIMEOUT
) -> Dict[str, Any]:
    """Ask the bridge to fetch one media file's bytes (PV or group peer)."""

    return await media_analysis.fetch_media_bytes(
        peer_id, mid, wait_seconds=wait_seconds
    )


def _ffmpeg_extract_images(data: bytes, filename: str, frames: int = 1) -> List[str]:
    """Extract one or more JPEG frames from image/video bytes via ffmpeg."""

    return media_analysis.ffmpeg_extract_images(data, filename, frames)


async def _media_analysis_reply(
    payload: Any,
    media_meta: Dict[str, Any],
    text: str,
    engine: Any,
) -> Tuple[str, str]:
    """Fetch + analyse one inbound PV media message (photo/gif/sticker/video)."""

    media_meta = media_meta if isinstance(media_meta, dict) else {}
    kind = media_analysis.media_kind(
        media_meta,
        str(getattr(payload, "media", None) or getattr(payload, "message_type", None) or ""),
    )
    if kind in {"voice", "audio"}:
        return (
            "🎙 این پیام صوتی است؛ متن آن با تشخیص گفتار استخراج و مثل پیام متنی پردازش می‌شود.",
            "media_analysis_voice_as_text",
        )
    mid = media_analysis.resolve_media_mid(
        media_meta,
        getattr(payload, "bridge_mid", None),
        getattr(payload, "message_id", None),
    )
    peer_id = str(
        getattr(payload, "peer_id", None)
        or getattr(payload, "user_id", None)
        or ""
    ).strip()
    fetched = await _fetch_pv_media_bytes(peer_id, mid)
    if not fetched.get("ok"):
        return (
            "نتوانستم فایل رسانه را از پل دریافت کنم؛ "
            f"علت: {fetched.get('error') or 'نامشخص'}. "
            "اگر ممکن است تصویر را دوباره بفرست یا توضیح متنی بده تا پاسخ دهم.",
            "media_analysis_fetch_failed",
        )
    return await media_analysis.analyze_media(
        engine,
        kind=kind,
        data=fetched["bytes"],
        media_meta=media_meta,
        ask=text,
    )


async def _analyze_pending_media(
    engine: Any,
    peer_id: str,
    pending: Dict[str, Any],
    ask: str,
) -> Tuple[str, str]:
    """Analyse a gif/sticker the user just confirmed (yes) in PV."""

    media_meta = dict(pending.get("media_meta") or {})
    kind = str(pending.get("kind") or "sticker")
    mid = pending.get("mid")
    fetched = await _fetch_pv_media_bytes(peer_id, mid)
    if not fetched.get("ok"):
        return (
            "نتوانستم فایل رسانه را از پل دریافت کنم؛ "
            f"علت: {fetched.get('error') or 'نامشخص'}.",
            "media_analysis_fetch_failed",
        )
    return await media_analysis.analyze_media(
        engine,
        kind=kind,
        data=fetched["bytes"],
        media_meta=media_meta,
        ask=ask,
    )


async def process_private_event(
    db: AsyncSession,
    peer_ref: str,
    payload: Any,
    engine: Any,
) -> Dict[str, Any]:
    """Serialise PV handling per message and guard against duplicate posts.

    The bridge can re-post the same private message (e.g. after a restart or a
    slow reply).  An in-process guard keyed by the message's event key keeps two
    concurrent copies from both running the (slow) AI reply and inserting
    duplicate dedup rows; the second copy returns an honest "in flight" result
    so the bridge stops retrying it.
    """

    user_id = str(
        getattr(payload, "peer_id", None)
        or peer_ref
        or getattr(payload, "user_id", None)
        or ""
    ).strip()
    payload_dump = payload.model_dump() if hasattr(payload, "model_dump") else {}
    event_key = _event_key(payload_dump, user_id)
    if event_key in _PV_INFLIGHT:
        return {
            "ok": True,
            "private_chat": True,
            "handled": False,
            "ignored": True,
            "intent": None,
            "reply": "",
            "actions": [],
            "sent_to_group": False,
            "detail": {"reason": "in_flight"},
        }
    _PV_INFLIGHT.add(event_key)
    try:
        return await _process_private_event_inner(db, peer_ref, payload, engine)
    finally:
        _PV_INFLIGHT.discard(event_key)


def _payload_reply_to_mid(payload: Any) -> Optional[int]:
    raw = getattr(payload, "bridge_mid", None) or getattr(payload, "message_id", None)
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


async def _mark_latest_outbound_queued(db: AsyncSession, user_id: str) -> None:
    """Honest status for a deferred reply: it is queued to the bridge outbox."""

    row = (
        await db.execute(
            select(PrivateChatMessage)
            .where(
                PrivateChatMessage.user_id == str(user_id),
                PrivateChatMessage.direction == "out",
                PrivateChatMessage.status == "returned_to_bridge",
            )
            .order_by(PrivateChatMessage.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is not None:
        row.status = "queued"
        await db.commit()


async def _pv_deferred_worker(
    peer_ref: str,
    payload: Any,
    engine_factory: Any = None,
    state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Finish one slow PV message in the background and send its reply via outbox.

    The app's PV webhook must not keep the bridge's HTTP call open for minutes
    (a channel-link probe/enumeration can exceed the bridge's 180 s timeout, and
    the bridge then drops the reply even though the app recorded it in the
    dashboard).  This worker owns its own DB session.  When the webhook already
    timed out (``state["deferred"]`` is set) the real reply is queued to the
    bridge outbox so the signed-in bridge sends it as a normal private message
    and writes a real result file; when the webhook is still waiting the reply
    travels back in the HTTP response instead (never both — that would send the
    same message twice).
    """

    state = state if isinstance(state, dict) else {}

    from app.core.database import AsyncSessionLocal

    peer_text = str(getattr(payload, "peer_id", None) or peer_ref or "").strip()
    user_id = peer_text or str(getattr(payload, "user_id", None) or "").strip()
    engine = None
    try:
        try:
            engine = engine_factory() if callable(engine_factory) else OllamaEngine()
        except Exception:  # pragma: no cover - engine must not block the reply
            engine = None
        async with AsyncSessionLocal() as db:
            try:
                res = await process_private_event(db, peer_ref, payload, engine)
            except Exception as exc:  # noqa: BLE001 - report honestly, never silent
                logger.warning("Deferred PV processing failed: %s", exc)
                res = {
                    "ok": False,
                    "private_chat": True,
                    "handled": True,
                    "ignored": False,
                    "intent": "error",
                    "reply": "⚠️ پردازش پیام با خطا مواجه شد؛ لطفاً دوباره تلاش کن.",
                    "detail": {"error": str(exc)[:300]},
                }
            reply = str(res.get("reply") or "").strip()
            if not reply or res.get("ignored") or not res.get("handled"):
                return res
            if not state.get("deferred"):
                # The webhook response still carries this reply directly to the
                # bridge.  Do not also queue it to the outbox (double send).
                return res
            try:
                peer_int = int(user_id)
            except (TypeError, ValueError):
                return res
            if peer_int <= 0:
                return res
            queued = bridge_service.enqueue_private_text(
                peer_int, reply, reply_to_mid=_payload_reply_to_mid(payload)
            )
            res["delivery"] = {
                "via": "outbox",
                "queued": bool(queued.get("queued")),
                "outbox_id": queued.get("id"),
            }
            if queued.get("queued"):
                try:
                    await _mark_latest_outbound_queued(db, user_id)
                except Exception as exc:  # pragma: no cover - status only
                    logger.debug("Deferred PV status update failed: %s", exc)
            return res
    finally:
        if engine is not None:
            try:
                await engine.close()
            except Exception:
                pass


async def process_private_event_deferred(
    peer_ref: str,
    payload: Any,
    *,
    wait_seconds: Optional[float] = None,
    engine_factory: Any = None,
) -> Dict[str, Any]:
    """Answer the PV webhook quickly; continue slow work in the background.

    Runs the normal handler in an independent task and waits at most
    ``PV_WEBHOOK_REPLY_WAIT_SECONDS``.  If it finishes in time the exact same
    result is returned to the bridge as before.  If not, an immediate honest
    acknowledgement is returned (so the bridge sends it and never times out)
    while the background task keeps running and delivers the real reply through
    the bridge outbox when done.
    """

    wait = (
        float(wait_seconds)
        if wait_seconds is not None
        else float(getattr(settings, "PV_WEBHOOK_REPLY_WAIT_SECONDS", 30.0) or 30.0)
    )
    wait = max(0.05, wait)
    state: Dict[str, Any] = {"deferred": False}
    task = asyncio.ensure_future(
        _pv_deferred_worker(peer_ref, payload, engine_factory, state)
    )
    _PV_DEFERRED_TASKS.add(task)

    def _log_done(done: "asyncio.Future[Any]") -> None:
        _PV_DEFERRED_TASKS.discard(done)  # type: ignore[arg-type]
        try:
            exc = done.exception()
        except asyncio.CancelledError:
            return
        except Exception:  # pragma: no cover - callback guard
            return
        if exc is not None:  # pragma: no cover - worker already catches
            logger.warning("Deferred PV task failed: %s", exc)

    task.add_done_callback(_log_done)
    done, _pending = await asyncio.wait({task}, timeout=wait)
    if task in done:
        try:
            return task.result()
        except Exception as exc:  # pragma: no cover - worker already catches
            logger.warning("PV webhook handler failed: %s", exc)
            return {
                "ok": False,
                "private_chat": True,
                "handled": True,
                "ignored": False,
                "intent": "error",
                "reply": "⚠️ پردازش پیام با خطا مواجه شد؛ لطفاً دوباره تلاش کن.",
                "detail": {"error": str(exc)[:300]},
            }
    # The handler did not finish in time: tell the background worker to deliver
    # the real reply through the bridge outbox once it is ready.
    state["deferred"] = True
    return {
        "ok": True,
        "private_chat": True,
        "handled": True,
        "ignored": False,
        "intent": "processing",
        "reply": "",
        "deferred": True,
        "detail": {"reason": "processing_in_background"},
    }


async def _process_private_event_inner(
    db: AsyncSession,
    peer_ref: str,
    payload: Any,
    engine: Any,
) -> Dict[str, Any]:
    """Process one inbound PV webhook payload from the local bridge.

    Always returns a JSON-serializable result for the bridge; the bridge is
    responsible for sending ``reply`` back as a real reply in the same positive
    peer chat.  Non-allowlisted senders are ignored with no reply.
    """

    result: Dict[str, Any] = {
        "ok": True,
        "private_chat": True,
        "handled": False,
        "ignored": False,
        "intent": None,
        "reply": "",
        "actions": [],
        "sent_to_group": False,
        "detail": {},
    }
    user_id = str(getattr(payload, "peer_id", None) or peer_ref or getattr(payload, "user_id", None) or "").strip()
    sender_id = str(getattr(payload, "user_id", None) or "").strip()
    if not user_id.isdigit() or int(user_id) <= 0:
        result.update({"ignored": True, "detail": {"reason": "invalid_peer"}})
        return result
    # A positive persistent peer id in Eitaa/Telegram is the user id; require
    # the sender to match it so a crafted payload cannot impersonate a user.
    if sender_id and sender_id != user_id:
        result.update({"ignored": True, "detail": {"reason": "sender_mismatch"}})
        return result
    if getattr(payload, "private_chat", True) is not True:
        result.update({"ignored": True, "detail": {"reason": "not_private_chat"}})
        return result

    settings_row = await get_settings_row(db)
    if not settings_row.enabled:
        result.update(
            {"handled": False, "ignored": True, "detail": {"reason": "private_chat_disabled"}}
        )
        return result
    contact = (
        await db.execute(select(PrivateChatContact).where(PrivateChatContact.user_id == user_id))
    ).scalar_one_or_none()
    if contact is not None and bool(getattr(contact, "blocked", False)):
        result.update(
            {"handled": False, "ignored": True, "detail": {"reason": "blocked"}}
        )
        return result
    open_access = bool(getattr(settings_row, "open_access", True))
    if contact is not None and not contact.enabled and not open_access:
        result.update(
            {"handled": False, "ignored": True, "detail": {"reason": "not_allowlisted"}}
        )
        return result
    if contact is None:
        if not open_access:
            result.update(
                {"handled": False, "ignored": True, "detail": {"reason": "not_allowlisted"}}
            )
            return result
        # Open access: any sender who messages the account becomes a chatbot
        # user (auto-registered so the dashboard can still block/list them).
        contact = await _auto_register_contact(db, user_id, payload)
        await db.flush()
        sync_bridge_pv_config_from_db(settings_row, await _contacts_for_bridge(db))
    if not contact.enabled:
        contact.enabled = True

    await pv_downloader.reconcile_download_items(db, user_id=user_id, commit=True)

    event_key = _event_key(payload.model_dump() if hasattr(payload, "model_dump") else {}, user_id)
    duplicate = (
        await db.execute(
            select(ProcessedEvent)
            .where(ProcessedEvent.event_key == event_key)
            .order_by(ProcessedEvent.occurred_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if duplicate is not None:
        result.update({"handled": False, "ignored": True, "detail": {"reason": "duplicate"}})
        return result

    text = str(getattr(payload, "text", "") or "").strip()[: int(settings.PRIVATE_CHAT_MAX_MESSAGE_CHARS or 4000)]
    message_type = str(getattr(payload, "message_type", "") or "text").strip().lower() or "text"
    media_meta = _media_summary(getattr(payload, "media", None))
    reply_to = None
    reply_text: Optional[str] = None
    reply_obj = getattr(payload, "reply_to", None)
    if reply_obj is not None:
        reply_to = getattr(reply_obj, "message_id", None)
        reply_text = getattr(reply_obj, "text", None)
    source_message = await _record_message(
        db,
        contact,
        direction="in",
        text=text,
        message_id=getattr(payload, "bridge_mid", None) or getattr(payload, "message_id", None),
        reply_to=reply_to,
        message_type=message_type,
        media=media_meta,
        status="received",
        intent="inbound",
    )
    contact.last_message_at = _now()
    await db.commit()

    allowed, retry_after = await check_rate_limit(
        f"private-chat:{user_id}",
        int(settings.RATE_LIMIT_PRIVATE_CHAT_PER_MINUTE or 20),
        60,
        db=db,
    )
    if not allowed:
        reply = (
            f"تعداد پیام‌های شما زیاد است؛ لطفاً {retry_after} ثانیه دیگر دوباره تلاش کن."
        )
        await _record_message(
            db, contact, direction="out", text=reply, status="returned_to_bridge",
            intent="rate_limited", reply_to=source_message.message_id,
        )
        db.add(ProcessedEvent(event_key=event_key, event_type="private_message", result={"intent": "rate_limited"}))
        await db.commit()
        result.update({"handled": True, "intent": "rate_limited", "reply": reply})
        return result

    reply = ""
    intent = "chat"
    out_status = "returned_to_bridge"
    detail: Dict[str, Any] = {"message_type": message_type}

    _media_done = False
    if message_type not in {"text", ""}:
        mkind = media_analysis.media_kind(media_meta, message_type)
        mid_candidate = (
            getattr(payload, "bridge_mid", None)
            or getattr(payload, "message_id", None)
        )
        analysis_requested = looks_like_media_analysis_request(text)
        ai_on = bool(getattr(settings_row, "ai_enabled", True))
        nontext_allowed = bool(getattr(settings_row, "nontext_reply_enabled", True)) and bool(
            subscriptions.pv_feature(contact, "nontext_reply", default=True)
        )
        if mkind in {"voice", "audio"}:
            # ASR: every voice message becomes a text input.
            tr = await media_analysis.transcribe_media(media_meta, user_id, mid_candidate)
            transcript = str(tr.get("text") or "").strip() if tr.get("ok") else ""
            if tr.get("ok") and transcript:
                text = transcript[:4000]
                source_message.text = text
                message_type = "text"
                detail["message_type"] = "voice_as_text"
                detail["voice_transcript"] = True
            else:
                reply, intent = media_analysis.voice_failure_reply(tr)
                detail["voice_transcript"] = False
                _media_done = True
        elif not nontext_allowed:
            reply = ""
            intent = "nontext_locked"
            _media_done = True
        elif ai_on and analysis_requested and media_analysis.kind_analyzable(mkind):
            # Explicit request («این گیف رو تجزیه کن» / «این عکس رو تحلیل کن»).
            reply, intent = await _media_analysis_reply(payload, media_meta, text, engine)
            detail["media_analysis"] = True
            detail["media_kind"] = mkind
            _media_done = True
        elif ai_on and mkind in {"photo", "video", "video_note"}:
            # Photos and videos are analysed automatically.
            reply, intent = await _media_analysis_reply(payload, media_meta, text, engine)
            detail["media_analysis"] = True
            detail["media_kind"] = mkind
            _media_done = True
        elif ai_on and mkind in {"gif", "sticker"}:
            # GIF/sticker: only after asking the user (yes/no consent).
            media_analysis.set_pending_media(
                f"pv:{user_id}",
                {
                    "kind": mkind,
                    "media_meta": dict(media_meta),
                    "mid": mid_candidate,
                    "caption": text[:500],
                    "_at": time.time(),
                },
            )
            reply = (
                f"🤔 این {media_analysis.media_label(mkind)} رو برات تجزیه و تحلیل کنم؟ "
                "اگر بله بنویس «بله» و اگر نه بنویس «نه»."
            )
            intent = "media_analysis_confirm"
            detail["media_analysis_confirm"] = True
            _media_done = True
        elif nontext_allowed:
            reply = (
                "در پیوی فعلاً فقط گفتگوی متنی پشتیبانی می‌شود؛ برای عکس، ویدیو، فایل، "
                "صوت یا استیکر پاسخی ارائه نمی‌شود. اگر می‌خواهی همین رسانه را تحلیل "
                "کنم، در کپشن بنویس «تجزیه کن» (مثلاً «این گیف رو تجزیه کن»). "
                "برای گرفتن فایل هم از قابلیت «دانلود ویدیو» استفاده کن."
            )
            intent = "unsupported_media"
        else:
            reply = ""
            intent = "nontext_locked"

    if not _media_done and message_type in {"text", ""}:
        if not text:
            reply = "متن پیام خالی است."
            intent = "empty"
        else:
            _pending_consumed = False
            _pending_media = media_analysis.get_pending_media(f"pv:{user_id}")
            if _pending_media is not None:
                if media_analysis.looks_like_yes(text):
                    media_analysis.clear_pending_media(f"pv:{user_id}")
                    if bool(getattr(settings_row, "ai_enabled", True)):
                        reply, intent = await _analyze_pending_media(
                            engine, user_id, _pending_media, text
                        )
                        detail["media_analysis"] = True
                    else:
                        reply = "⚠️ چت هوش مصنوعی در پیوی در حال حاضر غیرفعال است."
                        intent = "ai_disabled"
                    _pending_consumed = True
                elif media_analysis.looks_like_no(text):
                    media_analysis.clear_pending_media(f"pv:{user_id}")
                    reply = "باشه، تحلیلش نمی‌کنم. 🌱"
                    intent = "media_analysis_declined"
                    _pending_consumed = True
                else:
                    media_analysis.clear_pending_media(f"pv:{user_id}")
            active_download = await _active_download_request(db, contact)
            # While a download request is pending manual approval, keep the
            # dashboard review note fresh with the user's latest message.
            if (
                download_gate_required(settings_row)
                and not contact_download_allowed(settings_row, contact)
                and str(getattr(contact, "download_gate_status", "none")) == "pending"
                and active_download is None
            ):
                contact.download_gate_note = text[:1000]
                await db.flush()
            _creator_defence = creator_guard_reply(text)
            if _pending_consumed:
                pass
            elif _creator_defence is not None:
                reply = _creator_defence
                intent = "creator_guard"
            elif _is_help_request(text):
                reply = _help_text(settings_row)
                intent = "help"
            elif (_post_cmd := _parse_post_admin_command(text)) is not None:
                reply, intent = await _handle_post_admin_command(
                    db, contact, settings_row, _post_cmd
                )
                detail["post_admin_action"] = _post_cmd.get("action")
            elif (live_download := await _live_download_request(db, contact)) is not None and _is_status_request(text):
                reply, intent = await _handle_status_command(db, live_download)
                detail["download_request_id"] = live_download.id
                detail["download_status"] = live_download.status
            elif active_download is None and live_download is not None and _parse_cancel_target(text) is not None:
                # A running download (not a menu): cancel the whole request or a
                # single numbered post right from the chat.
                reply, intent = await _handle_cancel_command(db, contact, live_download, text)
                detail["download_request_id"] = live_download.id
                detail["download_status"] = live_download.status
            elif active_download is not None:
                reply, intent = await _handle_download_menu(db, contact, active_download, text)
                detail["download_request_id"] = active_download.id
                detail["download_status"] = active_download.status
            elif settings_row.downloader_enabled and (
                matched_preset := await pv_presets.match_preset(db, contact.user_id, text)
            ) is not None:
                reply, intent = await _run_preset(db, contact, settings_row, matched_preset, text)
                detail["preset_id"] = matched_preset.id
            elif settings_row.downloader_enabled and (
                _dl_cmd := pv_downloader.parse_download_command(text)
            ) is not None:
                # Command-driven (item 2/3): a link -> the link/channel flow; the
                # explicit «دانلود موضوع "..."» -> a YouTube topic search.
                if _dl_cmd.get("command") == "topic":
                    reply, intent = await _start_download_request(
                        db, contact, text, settings_row, topic=str(_dl_cmd.get("query") or "")
                    )
                    detail["download_topic"] = str(_dl_cmd.get("query") or "")
                else:
                    queue_urls = pv_downloader.extract_urls(text)
                    default_preset = (
                        await pv_presets.default_preset_for(db, contact.user_id)
                        if queue_urls
                        else None
                    )
                    if len(queue_urls) >= 2 or (queue_urls and default_preset is not None):
                        profile = dict(getattr(default_preset, "settings", None) or {})
                        if default_preset is not None and default_preset.count_spec:
                            profile["count_spec"] = default_preset.count_spec
                        reply, intent = await _run_link_queue(
                            db, contact, settings_row, queue_urls, profile
                        )
                        detail["queue"] = True
                    else:
                        reply, intent = await _start_download_request(db, contact, text, settings_row)
            elif settings_row.downloader_enabled and pv_downloader.looks_like_download_wish(text):
                # A download wish without a link/topic command: never guess a
                # topic — answer with the exact command list instead (item 2).
                reply = _download_commands_text(settings_row)
                intent = "download_commands"
            elif (image_hit := _image_request(text, reply_text))[0]:
                reply, intent, image_queued, image_detail = await _handle_image_request(
                    db,
                    contact,
                    settings_row,
                    engine,
                    image_hit[1],
                    from_reply=image_hit[2],
                    reply_to_mid=getattr(payload, "message_id", None),
                )
                detail.update(image_detail)
                if image_queued:
                    out_status = "queued"
            elif (ent_hit := await pv_entertainment_reply(text)) is not None:
                reply, intent = ent_hit
            elif not settings_row.ai_enabled:
                reply = "چت هوش مصنوعی در پیوی در حال حاضر غیرفعال است."
                intent = "ai_disabled"
            else:
                plan_title = subscriptions.PV_PLANS[subscriptions.pv_plan_code(contact)]["title_fa"]
                chat_limit = subscriptions.pv_chat_daily_limit(contact)
                chat_used = await subscriptions.pv_chat_used_today(db, user_id)
                if chat_limit and chat_used >= chat_limit:
                    reply = subscriptions.QUOTA_EXHAUSTED_MESSAGE
                    intent = "chat_quota_exceeded"
                else:
                    history = await _load_chat_history(db, contact)
                    reply, ai_detail = await _ai_chat_reply(
                        db,
                        engine,
                        contact,
                        history,
                        text,
                        enable_web_search=bool(getattr(settings_row, "web_search_enabled", True))
                        and bool(subscriptions.pv_feature(contact, "web_search", default=True)),
                    )
                    detail.update(ai_detail)
                    # Item 6: a greeting / chat-start / question always ends with
                    # the «کمک» + creator-report hint (never on an AI failure or
                    # an empty reply).
                    if reply and ai_detail.get("ai"):
                        reply = f"{reply}\n\n{_CHAT_HELP_HINT}"

    reply = str(reply or "").strip()[:4000]
    if reply:
        await _record_message(
            db,
            contact,
            direction="out",
            text=reply,
            reply_to=source_message.message_id,
            message_type="text",
            status=out_status,
            intent=intent,
        )
    db.add(
        ProcessedEvent(
            event_key=event_key,
            event_type="private_message",
            result={"intent": intent, "has_reply": bool(reply)},
        )
    )
    try:
        await record_operation(
            db,
            action="pv.message.processed",
            group_id=None,
            user_id=user_id,
            source="bridge",
            platform="eitaa",
            feature="private_chat",
            operation=intent,
            status="success",
            detail={
                "message_type": message_type,
                "intent": intent,
                "has_reply": bool(reply),
            },
        )
    except Exception as exc:  # pragma: no cover - audit must not break replies
        logger.warning("PV operation log failed: %s", exc)
    await db.commit()

    result.update(
        {
            "handled": True,
            "intent": intent,
            "reply": reply,
            "detail": detail,
        }
    )
    return result


# ---------------------------------------------------------------------------
# Dashboard overview helpers
# ---------------------------------------------------------------------------


async def build_overview(
    db: AsyncSession, *, message_limit: int = 50, job_limit: int = 30
) -> Dict[str, Any]:
    await pv_downloader.reconcile_download_items(db, commit=True)
    row = await get_settings_row(db)
    contacts = (
        await db.execute(
            select(PrivateChatContact).order_by(PrivateChatContact.created_at.desc())
        )
    ).scalars().all()
    messages = (
        await db.execute(
            select(PrivateChatMessage)
            .order_by(PrivateChatMessage.created_at.desc())
            .limit(message_limit)
        )
    ).scalars().all()
    downloads = (
        await db.execute(
            select(PvDownloadRequest)
            .order_by(PvDownloadRequest.created_at.desc())
            .limit(job_limit)
        )
    ).scalars().all()
    download_items = (
        await db.execute(
            select(PvDownloadItem).order_by(PvDownloadItem.created_at.desc()).limit(job_limit)
        )
    ).scalars().all()
    msg_count = (
        await db.execute(select(func.count(PrivateChatMessage.id)))
    ).scalar_one_or_none() or 0
    canned = await list_canned_messages(db)
    pending_gate = await pending_gate_contacts(db)
    await db.commit()
    return {
        "settings": settings_dict(row),
        "contacts": [contact_dict(c) for c in contacts],
        "enabled_contacts": sum(1 for c in contacts if c.enabled and not c.blocked),
        "blocked_contacts": sum(1 for c in contacts if getattr(c, "blocked", False)),
        "download_requests": [download_request_dict(r) for r in downloads],
        "download_items": [download_item_dict(i) for i in download_items],
        "downloader": pv_downloader.tool_status(),
        "canned_messages": [canned_dict(c) for c in canned],
        "canned_count": len(canned),
        "gate_pending_contacts": [contact_dict(c) for c in pending_gate],
        "gate_pending_count": len(pending_gate),
        "messages": [message_dict(m) for m in messages],
        "message_count": int(msg_count),
        "bridge": bridge_service.bridge_status_for_private_chat(),
        "limits": {
            "rate_per_minute": int(settings.RATE_LIMIT_PRIVATE_CHAT_PER_MINUTE or 20),
            "download_max_mb": int(settings.PV_DOWNLOAD_MAX_MB or 2048),
            "download_max_items": int(settings.PV_DOWNLOAD_MAX_ITEMS or 10),
            "part_max_mb": int(settings.PV_DOWNLOAD_PART_MAX_MB or 20),
        },
    }
