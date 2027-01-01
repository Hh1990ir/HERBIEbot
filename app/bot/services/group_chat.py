"""In-group chatbot engine for Herby.

Herby works through the user's normal signed-in Eitaa Web account.  This module
does **not** talk to any HTTP bot API; it processes group events that reach it
through:

* the dashboard simulator (manual test),
* the local Eitaa Web bridge posting to ``/api/v1/webhook/eitaa/{group_id}``.

For every accepted event it applies the group's chatbot settings, executes
Herby commands, talks to Ollama when appropriate and returns the answer text
plus executable account actions.  For bridge events the bridge itself sends
the answer as a real reply to the triggering message and executes the actions
(ban, mute, kick, pin, delete, locks, …) through the signed-in account.
"""

from __future__ import annotations

import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.natural import parse_natural
from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services import media_analysis
from app.bot.services.herby_agent import load_history, save_history
from app.bot.services.herby_commands import handle_text_command
from app.bot.services.ai import OllamaEngine
from app.bot.services.ai.identity import creator_guard_reply
from app.bot.services.feature_settings import get_feature_settings
from app.core.config import settings
from app.core.rate_limit import check_rate_limit
from app.models.group import Group, GroupConfig
from app.models.features import MemberEvent
from app.models.member import Member
from app.models.message import MessageStat
from app.schemas.chatbot import ChatbotEventRequest

logger = logging.getLogger("herby.chatbot")

CHATBOT_DEFAULTS: Dict[str, Any] = {
    "enabled": True,
    "commands_enabled": True,
    "ai_enabled": True,
    "trigger": "addressed",
    "prefix": "هربی",
    "admin_only_commands": True,
    # When on, Herby refuses any command that would harm its own account in the
    # group (kick / ban / mute / demote).  A real Eitaa admin can still remove
    # the bot at the platform level; this guard only blocks the bot from being
    # tricked into harming itself via chat commands.
    "self_protect": True,
}

TRIGGER_LABELS: Dict[str, str] = {
    "all": "همه پیام‌ها",
    "addressed": "ریپلای/منشن/نام هربی",
    "prefix": "فقط با پیشوند",
    "commands_only": "فقط دستورها",
}

TRIGGER_MODES = tuple(TRIGGER_LABELS)

_ADMIN_ROLES = {"OWNER", "SUPER_ADMIN", "ADMIN", "MODERATOR"}

# Commands that change group settings or moderation lists.  These are the
# commands protected by ``admin_only_commands`` for inbound group messages.
_MANAGEMENT_INTENTS = {
    "rename_group",
    "set_rules",
    "add_admin",
    "remove_admin",
    "add_special",
    "remove_special",
    "ban_user",
    "unban_user",
    "clear_bans",
    "mute_user",
    "unmute_user",
    "clear_mutes",
    "set_warn_limit",
    "warn_user",
    "unwarn_user",
    "kick_user",
    "pin_message",
    "delete_message",
    "purge_messages",
    "purge_spam",
    "clear_lists",
    "cleanup_messages",
    "cleanup_curse_words",
    "schedule_action",
    "schedule_cancel",
    "saved_report_delete",
}

# Recent bot message ids per group let us detect replies even when a bridge
# cannot mark ``reply_to.from_bot`` itself.  This is intentionally in-memory:
# it is only a convenience, and the bridge can always send the flag.
_RECENT_BOT_MESSAGES: Dict[str, Deque[int]] = {}
# Cached incremental reader for the sent log (reply-to-bot fallback).
_SENT_TRACKER: Optional[Tuple[str, Any]] = None
# Last events per group, shown in the dashboard (lost on restart by design).
_RECENT_EVENTS: Dict[str, Deque[Dict[str, Any]]] = {}


@dataclass
class ChatbotResult:
    handled: bool
    event: str
    intent: str
    reply: Optional[str] = None
    sent: bool = False
    send_result: Dict[str, Any] = field(default_factory=dict)
    detail: Dict[str, Any] = field(default_factory=dict)
    actions: List[Dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Configuration helpers
# ---------------------------------------------------------------------------


def chatbot_config(config: Optional[GroupConfig]) -> Dict[str, Any]:
    """Return a complete, validated chatbot config (merged with defaults)."""

    raw = getattr(config, "ai_config", None) if config is not None else None
    raw = raw if isinstance(raw, dict) else {}
    merged = dict(CHATBOT_DEFAULTS)
    for key in CHATBOT_DEFAULTS:
        if key in raw:
            merged[key] = raw[key]

    merged["enabled"] = bool(merged.get("enabled", True))
    merged["commands_enabled"] = bool(merged.get("commands_enabled", True))
    merged["ai_enabled"] = bool(merged.get("ai_enabled", True))
    merged["admin_only_commands"] = bool(merged.get("admin_only_commands", True))
    merged["self_protect"] = bool(merged.get("self_protect", True))

    trigger = str(merged.get("trigger") or "addressed").strip().lower()
    merged["trigger"] = trigger if trigger in TRIGGER_MODES else "addressed"

    prefix = str(merged.get("prefix") or "").strip()
    merged["prefix"] = prefix or "هربی"
    return merged


def recent_events(group_id: str, limit: int = 20) -> List[Dict[str, Any]]:
    return list(_RECENT_EVENTS.get(group_id, ()))[: max(1, limit)]


async def _get_or_create_config(db: AsyncSession, group: Group) -> GroupConfig:
    result = await db.execute(
        select(GroupConfig).where(GroupConfig.group_id == group.id)
    )
    config = result.scalar_one_or_none()
    if config is None:
        config = GroupConfig(
            group_id=group.id,
            locks={},
            anti_spam={},
            anti_link={},
            welcome={},
            ai_config=dict(CHATBOT_DEFAULTS),
            stats_prefs={},
            reputation_enabled=True,
        )
        db.add(config)
        await db.flush()
    return config


# ---------------------------------------------------------------------------
# Address / trigger helpers
# ---------------------------------------------------------------------------


def _prefix_pattern(prefix: str) -> str:
    return rf"^\s*{re.escape(prefix)}(?=\s|$|[،,:؛;.!؟\-])"


def _starts_with_prefix(text: str, prefix: str) -> bool:
    if not prefix:
        return False
    return bool(re.search(_prefix_pattern(prefix), text or "", flags=re.IGNORECASE))


def _strip_prefix(text: str, prefix: str) -> str:
    if not prefix:
        return (text or "").strip()
    pattern = rf"^\s*{re.escape(prefix)}\s*[،,:؛;.!؟\-]*\s*"
    return re.sub(pattern, "", text or "", count=1, flags=re.IGNORECASE).strip()


# Cached identity of the signed-in Eitaa Web account (see _bridge_self_identity).
_BRIDGE_IDENTITY_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def _bridge_self_identity() -> Dict[str, Any]:
    """Return the signed-in bridge account (name/username) when available.

    Herby runs through the user's normal Eitaa account, so its mention handle
    and display name are whatever that account has (for example ``@S1N4AM`` /
    ``HERBY``), not a hard-coded bot username.
    """

    try:
        state_path = str(bridge_service.bridge_state_path())
    except Exception:
        state_path = ""
    now = time.time()
    cached = _BRIDGE_IDENTITY_CACHE.get(state_path)
    if cached and now - cached[0] < 10.0:
        return cached[1]
    info: Dict[str, Any] = {}
    try:
        state = bridge_service.read_bridge_state()
        self_info = state.get("self") if isinstance(state.get("self"), dict) else {}
        if isinstance(self_info, dict):
            username = str(self_info.get("username") or "").strip().lstrip("@")
            name = " ".join(str(self_info.get("name") or "").split())
            info = {
                "id": str(self_info.get("id") or "").strip(),
                "username": username,
                "name": name,
            }
    except Exception:
        info = {}
    _BRIDGE_IDENTITY_CACHE[state_path] = (now, info)
    return info


def _bot_usernames() -> List[str]:
    names: List[str] = []
    candidates = (
        settings.BOT_USERNAME,
        "herby_eitaa_bot",
        _bridge_self_identity().get("username"),
    )
    for value in candidates:
        name = (value or "").strip().lstrip("@")
        if name and name.casefold() not in {item.casefold() for item in names}:
            names.append(name)
    return names


def _bot_names() -> List[str]:
    """Display names that address Herby (Persian/English + signed-in account)."""

    names: List[str] = ["هربی", "هربى", "herby", "herbi", "herbee"]
    account_name = str(_bridge_self_identity().get("name") or "").strip()
    if account_name:
        names.append(account_name)
        for part in account_name.split():
            if len(part) >= 3:
                names.append(part)
    deduped: List[str] = []
    for name in names:
        name = name.strip()
        if name and name.casefold() not in {item.casefold() for item in deduped}:
            deduped.append(name)
    return deduped


def _mentions_bot(text: str) -> bool:
    low = (text or "").casefold()
    if not low:
        return False
    for username in _bot_usernames():
        if f"@{username.casefold()}" in low:
            return True
    # «هربی» / «herby» / the signed-in account's own display name as a
    # standalone word (Persian-aware boundaries; case-insensitive).
    for name in _bot_names():
        pattern = (
            rf"(?<![\w\u0600-\u06FF]){re.escape(name.casefold())}"
            rf"(?![\w\u0600-\u06FF])"
        )
        if re.search(pattern, low, flags=re.IGNORECASE):
            return True
    return False


def _clean_for_ai(text: str, config: Dict[str, Any]) -> str:
    """Remove the bot's address/prefix from the beginning of a message."""

    cleaned = (text or "").strip()
    prefix = str(config.get("prefix") or "")
    if prefix and _starts_with_prefix(cleaned, prefix):
        cleaned = _strip_prefix(cleaned, prefix)

    for username in _bot_usernames():
        cleaned = re.sub(
            rf"@{re.escape(username)}\b",
            " ",
            cleaned,
            flags=re.IGNORECASE,
        )

    names = sorted(
        {name for name in _bot_names() if name}, key=len, reverse=True
    )
    if names:
        alternation = "|".join(re.escape(name) for name in names)
        cleaned = re.sub(
            rf"^\s*(?:{alternation})\s*[،,:؛;.!؟\-]*\s*",
            "",
            cleaned,
            count=1,
            flags=re.IGNORECASE,
        )
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or "سلام"


def _is_addressed(
    text: str,
    config: Dict[str, Any],
    *,
    reply_to_bot: bool,
) -> bool:
    trigger = config.get("trigger", "addressed")
    # In commands-only mode free AI chat is always off, even for replies to the
    # bot; commands are dispatched separately before this check.
    if trigger == "commands_only":
        return False
    if trigger == "all":
        return True
    if reply_to_bot:
        return True
    if trigger == "prefix":
        return _starts_with_prefix(text, str(config.get("prefix") or ""))
    # ``addressed`` (recommended): mention/name or the prefix.
    return _mentions_bot(text) or _starts_with_prefix(
        text, str(config.get("prefix") or "")
    )


def is_management_intent(intent: str) -> bool:
    return (
        intent in _MANAGEMENT_INTENTS
        or intent.startswith("lock_")
        or intent.startswith("unlock_")
    )


# ---------------------------------------------------------------------------
# Database / message helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> datetime:
    if value is None:
        return _now()
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _stat_message_id(value: Optional[int]) -> int:
    if value is not None:
        try:
            return int(value)
        except (TypeError, ValueError):
            pass
    return int(time.time() * 1000) % 2_147_483_647


def _record_stat(
    db: AsyncSession,
    group: Group,
    *,
    user_id: str,
    message_id: Optional[int],
    date: Optional[datetime],
    message_type: str = "text",
    is_ai_response: bool = False,
) -> MessageStat:
    stat = MessageStat(
        group_id=group.id,
        user_id=user_id or "unknown",
        message_id=_stat_message_id(message_id),
        date=_as_utc(date),
        message_type=(message_type or "text")[:30],
        is_spam=False,
        is_deleted=False,
        is_ai_response=is_ai_response,
    )
    db.add(stat)
    return stat


async def _upsert_member(
    db: AsyncSession,
    group: Group,
    *,
    user_id: str,
    first_name: Optional[str],
    last_name: Optional[str],
    username: Optional[str],
    is_admin: bool,
    mark_admin: bool = True,
) -> Tuple[Member, bool]:
    result = await db.execute(
        select(Member).where(
            Member.group_id == group.id,
            Member.user_id == user_id,
        )
    )
    member = result.scalar_one_or_none()
    created = member is None
    if member is None:
        member = Member(
            group_id=group.id,
            user_id=user_id,
            first_name=first_name or None,
            last_name=last_name or None,
            username=(username or "").lstrip("@") or None,
            status="member",
            herby_role="REGULAR_MEMBER",
            joined_at=_now(),
        )
        db.add(member)
        await db.flush()
    else:
        if first_name:
            member.first_name = first_name
        if last_name:
            member.last_name = last_name
        if username:
            member.username = username.lstrip("@")

    # Simulator events must not mark fake test users as real group admins in
    # the database; real webhook events carry the bridge's admin flag.
    if is_admin and mark_admin:
        member.is_telegram_admin = True
        member.status = "administrator"
    return member, created


async def _record_member_event(
    db: AsyncSession,
    group: Group,
    *,
    user_id: str,
    event_name: str,
    source: str,
    detail: Optional[Dict[str, Any]] = None,
    occurred_at: Optional[datetime] = None,
    event_key: Optional[str] = None,
) -> MemberEvent:
    row = MemberEvent(
        group_id=group.id,
        user_id=str(user_id),
        event=event_name,
        detail=dict(detail or {}),
        event_key=event_key,
        source=source,
        occurred_at=occurred_at or _now(),
    )
    db.add(row)
    await db.flush()
    return row


def _is_admin(
    member: Optional[Member],
    event: ChatbotEventRequest,
    *,
    source: str = "webhook",
) -> bool:
    if event.is_admin or (event.user is not None and event.user.is_admin):
        return True
    # The simulator's "role" selector is authoritative so an admin test user
    # can be switched back to a regular member without editing the DB.
    if source == "simulator":
        return False
    if member is None:
        return False
    return bool(
        member.is_telegram_admin
        or member.status in {"administrator", "creator"}
        or member.herby_role in _ADMIN_ROLES
    )


def _resolve_user(event: ChatbotEventRequest) -> Dict[str, Any]:
    user = event.user
    user_id = (
        event.user_id
        or (user.id if user is not None else None)
        or (user.user_id if user is not None else None)
        or ""
    ).strip()
    first_name = (
        event.first_name or (user.first_name if user is not None else None) or ""
    ).strip() or None
    last_name = (
        event.last_name or (user.last_name if user is not None else None) or ""
    ).strip() or None
    username = (
        event.username or (user.username if user is not None else None) or ""
    ).strip() or None
    is_admin = bool(event.is_admin or (user is not None and user.is_admin))
    return {
        "user_id": user_id,
        "first_name": first_name,
        "last_name": last_name,
        "username": username,
        "is_admin": is_admin,
    }


def _display_user(user: Dict[str, Any]) -> str:
    name = " ".join(
        part for part in (user.get("first_name"), user.get("last_name")) if part
    ).strip()
    username = f"@{str(user.get('username')).lstrip('@')}" if user.get("username") else ""
    if name and username:
        return f"{name} ({username})"
    return name or username or str(user.get("user_id") or "عضو")


# ---------------------------------------------------------------------------
# Sending / recent activity
# ---------------------------------------------------------------------------


def _extract_message_id(response: Dict[str, Any]) -> Optional[int]:
    candidates = [
        response.get("message_id"),
        (response.get("result") or {}).get("message_id")
        if isinstance(response.get("result"), dict)
        else None,
        (
            (response.get("result") or {}).get("message", {}).get("message_id")
            if isinstance(response.get("result"), dict)
            and isinstance((response.get("result") or {}).get("message"), dict)
            else None
        ),
    ]
    for value in candidates:
        try:
            if value is not None:
                return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _remember_bot_message(group_id: str, message_id: Optional[int]) -> None:
    if message_id is None:
        return
    _RECENT_BOT_MESSAGES.setdefault(group_id, deque(maxlen=300)).appendleft(message_id)


def _sent_tracker_for_current_log() -> Any:
    """Return an incrementally-updated SentTracker for the current sent log."""

    from app.bot.services.sent_log import sent_log_path

    global _SENT_TRACKER
    path = str(sent_log_path())
    cached = _SENT_TRACKER
    if cached is None or cached[0] != path:
        tracker = bridge_service.SentTracker(path=sent_log_path())
        tracker.refresh()
        _SENT_TRACKER = (path, tracker)
        return tracker
    cached[1].refresh()
    return cached[1]


def _is_reply_to_bot(
    group_id: str, reply_to: Any
) -> bool:
    if reply_to is None:
        return False
    if getattr(reply_to, "bot", False) or getattr(reply_to, "from_bot", False):
        return True
    message_id = getattr(reply_to, "message_id", None)
    if message_id is None:
        return False
    try:
        if int(message_id) in _RECENT_BOT_MESSAGES.get(group_id, ()):
            return True
    except (TypeError, ValueError):
        return False
    # Bridge replies are sent directly by the bridge (not queued through the
    # outbox), so they never reach _RECENT_BOT_MESSAGES.  The sent-log has
    # every message Herby sent with its server/mid id; consult it so a reply
    # to Herby still counts even when the quoted message could not be loaded.
    try:
        tracker = _sent_tracker_for_current_log()
        return (
            tracker.is_tracked(mid=message_id, server_id=message_id) is not None
        )
    except Exception:
        return False


async def _send_to_group(
    group: Group, text: str, *, reply_to_mid: Optional[int] = None
) -> Tuple[bool, Dict[str, Any]]:
    """Queue a proactive group message for the Eitaa Web bridge.

    The signed-in account sends the message itself; the web server never talks
    to the Eitaayar HTTP API.  ``ok`` means the item was written to the outbox.
    """

    try:
        queued = bridge_service.enqueue_send(
            group.id,
            text,
            chat_id=group.telegram_id,
            reply_to_mid=reply_to_mid,
        )
    except Exception as exc:  # pragma: no cover - filesystem guard
        logger.warning("Chatbot outbox enqueue failed for %s: %s", group.id, exc)
        return False, {"ok": False, "error": str(exc), "description": str(exc)}
    ok = bool(queued.get("queued"))
    result: Dict[str, Any] = {
        "ok": ok,
        "queued": ok,
        "outbox_id": queued.get("id"),
        "via": "eitaa_web_bridge",
    }
    if ok:
        result["description"] = "پیام در صف ارسال پل ایتا وب قرار گرفت."
    else:
        message = queued.get("error") or "نوشتن پیام در صف ارسال پل ناموفق بود."
        result["error"] = message
        result["description"] = message
    return ok, result


def _log_event(
    group_id: str,
    *,
    source: str,
    event: str,
    user: Dict[str, Any],
    text: str,
    intent: str,
    reply: Optional[str],
    sent: bool,
    send_error: Optional[str] = None,
) -> None:
    _RECENT_EVENTS.setdefault(group_id, deque(maxlen=40)).appendleft(
        {
            "at": _now().isoformat(),
            "source": source,
            "event": event,
            "user_name": _display_user(user),
            "user_id": user.get("user_id") or "",
            "text": (text or "")[:500],
            "intent": intent,
            "reply": (reply or "")[:1000],
            "sent": sent,
            "send_error": send_error,
        }
    )


# ---------------------------------------------------------------------------
# Media handling helpers (ASR + vision analysis in groups)
# ---------------------------------------------------------------------------


def _group_peer_id(group: Group) -> Optional[int]:
    """Resolve the signed negative Eitaa peer id for a Herby group."""

    try:
        mapping = bridge_service.read_bridge_map().get(str(group.id))
        if isinstance(mapping, dict) and mapping.get("peer_id"):
            value = int(str(mapping["peer_id"]))
            if value < 0:
                return value
    except Exception:
        pass
    raw = str(getattr(group, "telegram_id", "") or "").strip()
    if raw.lstrip("-").isdigit():
        value = int(raw)
        if value < 0:
            return value
    return None


async def _analyze_group_media(
    engine: Any,
    peer_id: int,
    mid: Any,
    media_meta: Dict[str, Any],
    kind: str,
    ask: str,
) -> Tuple[str, str]:
    """Fetch one group media file from the bridge and describe it with Ollama."""

    if not mid:
        return ("شناسهٔ پیام رسانه در دسترس نیست.", "media_analysis_no_message_id")
    fetched = await media_analysis.fetch_media_bytes(peer_id, mid)
    if not fetched.get("ok"):
        return (
            "نتوانستم فایل رسانه را از پل دریافت کنم؛ "
            f"علت: {fetched.get('error') or 'نامشخص'}.",
            "media_analysis_fetch_failed",
        )
    return await media_analysis.analyze_media(
        engine, kind=kind, data=fetched["bytes"], media_meta=media_meta, ask=ask
    )


async def _finish_group_media(
    db: AsyncSession,
    group: Group,
    event: ChatbotEventRequest,
    user: Dict[str, Any],
    *,
    source: str,
    text: str,
    reply: str,
    intent: str,
    detail_extra: Optional[Dict[str, Any]] = None,
) -> ChatbotResult:
    """Send/log an immediate media reply (analysis, consent question, ASR error)."""

    sent = False
    send_result: Dict[str, Any] = {}
    if event.send_to_group and not event.bridge and reply:
        sent, send_result = await _send_to_group(group, reply)
        if sent:
            group.bot_is_admin = True
            rid = _extract_message_id(send_result)
            if rid is not None:
                _remember_bot_message(group.id, rid)
    await db.commit()
    error = None
    if event.send_to_group and not sent and not event.bridge:
        error = (
            send_result.get("description")
            or send_result.get("error")
            or "ارسال پاسخ به گروه ناموفق بود."
        )
    _log_event(
        group.id,
        source=source,
        event=event.event,
        user=user,
        text=text,
        intent=intent,
        reply=reply,
        sent=sent,
        send_error=error,
    )
    detail: Dict[str, Any] = {"source": source, "send_error": error}
    if detail_extra:
        detail.update(detail_extra)
    return ChatbotResult(
        handled=True,
        event=event.event,
        intent=intent,
        reply=reply,
        sent=sent,
        send_result=send_result,
        detail=detail,
    )


# ---------------------------------------------------------------------------
# Main event processor
# ---------------------------------------------------------------------------


async def process_group_event(
    db: AsyncSession,
    group: Group,
    event: ChatbotEventRequest,
    ollama: OllamaEngine,
    *,
    source: str = "webhook",
) -> ChatbotResult:
    """Process one inbound group event and optionally reply in the group."""

    user = _resolve_user(event)
    if event.is_bot:
        _log_event(
            group.id,
            source=source,
            event=event.event,
            user=user,
            text=event.text,
            intent="ignored_bot",
            reply=None,
            sent=False,
        )
        return ChatbotResult(
            handled=False,
            event=event.event,
            intent="ignored_bot",
            detail={"reason": "پیام از خود ربات است و برای جلوگیری از حلقه نادیده گرفته شد."},
        )

    if not user["user_id"]:
        return ChatbotResult(
            handled=False,
            event=event.event,
            intent="missing_user",
            detail={"reason": "شناسه کاربر (user_id) ارسال نشده است."},
        )

    if not group.is_active:
        _log_event(
            group.id,
            source=source,
            event=event.event,
            user=user,
            text=event.text,
            intent="group_inactive",
            reply=None,
            sent=False,
        )
        return ChatbotResult(
            handled=False,
            event=event.event,
            intent="group_inactive",
            detail={"reason": "این گروه در هربی غیرفعال است."},
        )

    config = await _get_or_create_config(db, group)
    cfg = chatbot_config(config)
    # A dry-run event (save_stats=False) must not create fake member rows.
    # Existing members are still looked up so stored admin rights can be used
    # when a webhook omits ``is_admin``.  Join/leave events always upsert the member.
    if event.event in {"member_join", "member_leave"} or event.save_stats:
        member, created = await _upsert_member(
            db,
            group,
            user_id=user["user_id"],
            first_name=user["first_name"],
            last_name=user["last_name"],
            username=user["username"],
            is_admin=user["is_admin"],
            mark_admin=source != "simulator",
        )
    else:
        member = (
            await db.execute(
                select(Member).where(
                    Member.group_id == group.id,
                    Member.user_id == user["user_id"],
                )
            )
        ).scalar_one_or_none()
        created = False

    # ------------------------------------------------------------------
    # New member → welcome
    # ------------------------------------------------------------------
    if event.event == "member_join":
        if event.member_count is not None:
            group.member_count = event.member_count
        elif created and group.member_count is not None:
            group.member_count = int(group.member_count) + 1
        joined_now = event.date or _now()
        if member is not None:
            if (member.status or "") == "left":
                member.status = "member"
            member.left_at = None
            member.joined_at = member.joined_at or joined_now
        await _record_member_event(
            db,
            group,
            user_id=user["user_id"],
            event_name="member_join",
            source=source,
            detail={
                "username": user.get("username"),
                "display": _display_user(user),
                "member_count": group.member_count,
            },
            occurred_at=joined_now,
            event_key=f"join:{group.id}:{user['user_id']}:{event.message_id or ''}",
        )
        await db.commit()

    # ------------------------------------------------------------------
    # Normal message
    # ------------------------------------------------------------------
    text = (event.text or "").strip()
    media_meta: Dict[str, Any] = {}
    if isinstance(event.media_meta, dict):
        media_meta.update(event.media_meta)
    if isinstance(event.media, dict):
        for key, value in event.media.items():
            media_meta.setdefault(key, value)
    media_kind_value = media_analysis.media_kind(
        media_meta, str(event.message_type or "")
    )
    if media_kind_value == "text":
        media_kind_value = ""
    if not text and not media_kind_value:
        return ChatbotResult(
            handled=False,
            event=event.event,
            intent="empty_message",
            detail={"reason": "متن پیام خالی است."},
        )

    # ------------------------------------------------------------------
    # Media handling: voice→ASR (treated as text), photo/video auto-analysis,
    # GIF/sticker only after an explicit request or a yes/no confirmation.
    # ------------------------------------------------------------------
    media_peer_id = _group_peer_id(group)
    media_mid = media_analysis.resolve_media_mid(media_meta, event.message_id)
    reply_to_bot0 = _is_reply_to_bot(group.id, event.reply_to)
    addressed0 = _is_addressed(text, cfg, reply_to_bot=reply_to_bot0) if text else bool(reply_to_bot0)
    if media_kind_value and media_peer_id is not None:
        if media_kind_value in {"voice", "audio"}:
            tr = await media_analysis.transcribe_media(
                media_meta, media_peer_id, media_mid
            )
            transcript = str(tr.get("text") or "").strip() if tr.get("ok") else ""
            if tr.get("ok") and transcript:
                text = transcript[:4000]
                event = event.model_copy(update={"text": text, "message_type": "text"})
            else:
                failure_reply, failure_intent = media_analysis.voice_failure_reply(tr)
                return await _finish_group_media(
                    db, group, event, user,
                    source=source, text=text, reply=failure_reply,
                    intent=failure_intent,
                    detail_extra={"voice_transcript": False},
                )
        elif (cfg["enabled"] and cfg["ai_enabled"]
              and media_analysis.looks_like_media_analysis_request(text)
              and media_analysis.kind_analyzable(media_kind_value)):
            reply_text, reply_intent = await _analyze_group_media(
                ollama, media_peer_id, media_mid, media_meta, media_kind_value, text
            )
            return await _finish_group_media(
                db, group, event, user,
                source=source, text=text, reply=reply_text, intent=reply_intent,
                detail_extra={"media_analysis": True, "media_kind": media_kind_value},
            )
        elif (cfg["enabled"] and cfg["ai_enabled"]
              and media_kind_value in {"photo", "video", "video_note"}):
            reply_text, reply_intent = await _analyze_group_media(
                ollama, media_peer_id, media_mid, media_meta, media_kind_value, text
            )
            return await _finish_group_media(
                db, group, event, user,
                source=source, text=text, reply=reply_text, intent=reply_intent,
                detail_extra={"media_analysis": True, "media_kind": media_kind_value},
            )
        elif (cfg["enabled"] and cfg["ai_enabled"]
              and media_kind_value in {"gif", "sticker"}):
            if addressed0:
                media_analysis.set_pending_media(
                    f"group:{group.id}:{user['user_id']}",
                    {
                        "kind": media_kind_value,
                        "media_meta": dict(media_meta),
                        "mid": media_mid,
                        "peer_id": media_peer_id,
                        "caption": text[:500],
                        "_at": time.time(),
                    },
                )
                confirm_text = (
                    f"🤔 این {media_analysis.media_label(media_kind_value)} رو برات تجزیه و تحلیل کنم؟ "
                    "اگر بله بنویس «بله» و اگر نه بنویس «نه»."
                )
                return await _finish_group_media(
                    db, group, event, user,
                    source=source, text=text, reply=confirm_text,
                    intent="media_analysis_confirm",
                    detail_extra={"media_analysis_confirm": True},
                )
            _log_event(
                group.id, source=source, event=event.event, user=user,
                text=text, intent="ignored_media", reply=None, sent=False,
            )
            return ChatbotResult(
                handled=False, event=event.event, intent="ignored_media",
                detail={"reason": "استیکر/گیف بدون درخواست تحلیل نادیده گرفته شد."},
            )
        elif media_analysis.kind_analyzable(media_kind_value):
            _log_event(
                group.id, source=source, event=event.event, user=user,
                text=text, intent="ignored_media", reply=None, sent=False,
            )
            return ChatbotResult(
                handled=False, event=event.event, intent="ignored_media",
                detail={"reason": "تحلیل رسانه در این گروه غیرفعال است."},
            )

    # Pending GIF/sticker consent in groups (handled as a text answer).
    if text and event.event == "message":
        _g_pending_key = f"group:{group.id}:{user['user_id']}"
        _g_pending = media_analysis.get_pending_media(_g_pending_key)
        if _g_pending is not None:
            media_analysis.clear_pending_media(_g_pending_key)
            if media_analysis.looks_like_yes(text):
                if cfg["enabled"] and cfg["ai_enabled"]:
                    _gp_peer = _g_pending.get("peer_id") or media_peer_id
                    if _gp_peer is not None:
                        reply_text, reply_intent = await _analyze_group_media(
                            ollama, _gp_peer, _g_pending.get("mid"),
                            dict(_g_pending.get("media_meta") or {}),
                            str(_g_pending.get("kind") or "sticker"),
                            str(_g_pending.get("caption") or text),
                        )
                    else:
                        reply_text = "شناسهٔ گروه برای دریافت رسانه در دسترس نیست."
                        reply_intent = "media_analysis_no_peer"
                else:
                    reply_text = "⚠️ هوش مصنوعی این گروه در حال حاضر غیرفعال است."
                    reply_intent = "ai_disabled"
                return await _finish_group_media(
                    db, group, event, user,
                    source=source, text=text, reply=reply_text, intent=reply_intent,
                    detail_extra={"media_analysis": True},
                )
            if media_analysis.looks_like_no(text):
                return await _finish_group_media(
                    db, group, event, user,
                    source=source, text=text, reply="باشه، تحلیلش نمی‌کنم. 🌱",
                    intent="media_analysis_declined",
                )

    if event.save_stats:
        _record_stat(
            db,
            group,
            user_id=user["user_id"],
            message_id=event.message_id,
            date=event.date,
            message_type=event.message_type,
        )
    # Bounded inbound text index in service_cache so «پاک‌سازی کلمه» can find
    # matching messages by id without any schema change. Never logged.
    try:
        from app.bot.services import security as security_service

        await security_service.record_inbound_message(
            db,
            group.id,
            message_id=event.message_id,
            text=text,
            user_id=user["user_id"],
            occurred_at=event.date,
        )
    except Exception as exc:  # pragma: no cover - indexing must not break chat
        logger.warning("Inbound message index failed for group %s: %s", group.id, exc)
    await db.commit()

    # Part 02/10: anti-spam / word-filter enforcement.  Uses real DB evidence
    # and queues bridge actions; delivery stays pending until the bridge
    # confirms.  Disabled categories are off by default, so ordinary chat is
    # untouched unless configured for this group.
    try:
        from app.bot.services import security as security_service

        violation = await security_service.evaluate_and_enforce(
            db,
            group,
            config,
            text,
            user_id=user["user_id"],
            username=user.get("username"),
            message_id=event.message_id,
            message_type=event.message_type or "text",
            commit=True,
        )
    except Exception as exc:  # pragma: no cover - security must not crash chat
        logger.warning("Security evaluation failed for group %s: %s", group.id, exc)
        violation = None
    if violation:
        _log_event(
            group.id,
            source=source,
            event=event.event,
            user=user,
            text=text,
            intent="security_violation",
            reply=None,
            sent=False,
        )
        return ChatbotResult(
            handled=True,
            event=event.event,
            intent="security_violation",
            sent=False,
            detail={
                "source": source,
                "violation": violation,
                "actions_queued": violation.get("actions") or [],
            },
        )

    if not cfg["enabled"]:
        _log_event(
            group.id,
            source=source,
            event=event.event,
            user=user,
            text=text,
            intent="chatbot_disabled",
            reply=None,
            sent=False,
        )
        return ChatbotResult(
            handled=False,
            event=event.event,
            intent="chatbot_disabled",
            detail={"reason": "چت‌بات این گروه غیرفعال است."},
        )

    reply_to_bot = _is_reply_to_bot(group.id, event.reply_to)
    clean_text = _clean_for_ai(text, cfg)
    parsed = parse_natural(clean_text, chat_id=group.telegram_id)
    raw_is_command = parsed.intent != "unknown"
    is_command = raw_is_command and cfg["commands_enabled"]

    admin = _is_admin(member, event, source=source)
    if (
        is_command
        and cfg["admin_only_commands"]
        and is_management_intent(parsed.intent)
        and not admin
    ):
        denial = (
            "⛔️ **دسترسی نداری.**\n"
            "این دستور فقط برای مدیران گروه است. برای اجرای آن از مدیر گروه بخواه "
            "یا در داشبورد هربی انجامش بده. 🙏"
        )
        sent = False
        send_result: Dict[str, Any] = {}
        if event.send_to_group:
            sent, send_result = await _send_to_group(group, denial)
            if sent:
                group.bot_is_admin = True
                await db.commit()
        _log_event(
            group.id,
            source=source,
            event=event.event,
            user=user,
            text=text,
            intent="permission_denied",
            reply=denial,
            sent=sent,
            send_error=None if sent or not event.send_to_group else send_result.get("description"),
        )
        return ChatbotResult(
            handled=True,
            event=event.event,
            intent="permission_denied",
            reply=denial,
            sent=sent,
            send_result=send_result,
            detail={
                "source": source,
                "admin": admin,
                "command": parsed.intent,
                "send_error": None if sent or not event.send_to_group else send_result.get("description"),
            },
        )

    # Use the original text here: ``clean_text`` has the address removed.
    addressed = _is_addressed(text, cfg, reply_to_bot=reply_to_bot)
    # Herby defends her creator even when she was not explicitly tagged: a
    # message that insults «حسین چمن» is always answered.
    creator_insult = creator_guard_reply(text) is not None
    # «محرک» triggers (Section 4.4): a configured word fires a bound capability
    # even when the message is not addressed to Herby and even when the AI chat
    # is off.  Compute the match so the message is not dropped below.
    trigger_match = None
    if not is_command:
        try:
            from app.bot.services.feature_settings import get_feature_settings
            from app.bot.services import triggers as triggers_service

            trigger_match = triggers_service.match_trigger(
                get_feature_settings(config, "triggers"), text
            )
        except Exception:  # pragma: no cover - a trigger must never crash chat
            trigger_match = None
    if (
        not is_command
        and trigger_match is None
        and (not cfg["ai_enabled"] or not (addressed or creator_insult))
    ):
        _log_event(
            group.id,
            source=source,
            event=event.event,
            user=user,
            text=text,
            intent="ignored",
            reply=None,
            sent=False,
        )
        reason = (
            "پاسخ هوش مصنوعی غیرفعال است."
            if not cfg["ai_enabled"]
            else "پیام خطاب به چت‌بات نبود (ریپلای/منشن/پیشوند لازم است)."
        )
        return ChatbotResult(
            handled=False,
            event=event.event,
            intent="ignored",
            detail={
                "reason": reason,
                "trigger": cfg["trigger"],
                "addressed": addressed,
                "reply_to_bot": reply_to_bot,
                "admin": admin,
            },
        )

    prompt = clean_text
    reply_to_text: Optional[str] = None
    history: List[Dict[str, str]] = []
    if not is_command:
        history = await load_history(db, group.id, user["user_id"])
    if not is_command and event.reply_to is not None and event.reply_to.text:
        if reply_to_bot:
            # Pass the quoted bot message as an assistant turn; this is the
            # strongest signal for "reply to the bot" conversations.
            reply_to_text = event.reply_to.text
        else:
            prompt = (
                f"↩️ در پاسخ به پیام «{event.reply_to.text[:600]}»:\n{prompt}"
            )

    actor = dict(user)
    reply_to_mid = (
        event.reply_to.message_id if event.reply_to is not None else None
    )
    reply_to_user: Optional[Dict[str, Any]] = None
    if (
        event.reply_to is not None
        and not reply_to_bot
        and event.reply_to.user_id
    ):
        reply_to_user = {"user_id": str(event.reply_to.user_id)}
    command_context: Dict[str, Any] = {
        "message_id": event.message_id,
        "reply_to_mid": reply_to_mid,
        "reply_to_user": reply_to_user,
        "reply_to_is_bot": bool(reply_to_bot),
        "reply_to_text": (
            event.reply_to.text
            if event.reply_to is not None and event.reply_to.text
            else None
        ),
        "is_admin": bool(admin),
        "from_group": True,
        "bridge": bool(event.bridge),
    }

    allowed, retry_after = await check_rate_limit(
        f"group-command:{group.id}:{user['user_id']}",
        settings.RATE_LIMIT_COMMAND_PER_MINUTE,
        60,
        db=db,
    )
    if not allowed:
        _log_event(
            group.id,
            source=source,
            event=event.event,
            user=user,
            text=text,
            intent="rate_limited",
            reply=None,
            sent=False,
        )
        return ChatbotResult(
            handled=False,
            event=event.event,
            intent="rate_limited",
            detail={
                "reason": "تعداد پیام‌های شما زیاد بود؛ کمی بعد دوباره تلاش کن.",
                "retry_after": retry_after,
                "rate_limited": True,
            },
        )

    result = await handle_text_command(
        db,
        group,
        prompt,
        ollama,
        history=history,
        reply_to=reply_to_text,
        allow_commands=is_command,
        actor=actor,
        context=command_context,
    )

    if result.intent == "chat" and (result.detail or {}).get("provider"):
        await save_history(
            db, group.id, user["user_id"], clean_text, result.reply or ""
        )

    actions = [
        dict(item)
        for item in (result.actions or [])
        if isinstance(item, dict) and item.get("action")
    ]
    sent = False
    send_result: Dict[str, Any] = {}
    photo_caption_pending = any(
        isinstance(item, dict)
        and item.get("action") == "send_photo"
        and item.get("caption_from_reply")
        for item in actions
    )
    # Bridge events are answered by the bridge itself (a real MTProto reply to
    # the triggering message); only non-bridge callers queue an outbox send.
    # For generated photos the caption on the photo replaces the text reply.
    if (
        event.send_to_group
        and not event.bridge
        and result.reply
        and not photo_caption_pending
    ):
        sent, send_result = await _send_to_group(group, result.reply)
        if sent:
            group.bot_is_admin = True

    reply_message_id = _extract_message_id(send_result) if send_result else None
    if sent:
        _remember_bot_message(group.id, reply_message_id)
        if result.intent == "chat" and event.save_stats:
            _record_stat(
                db,
                group,
                user_id="herby",
                message_id=reply_message_id,
                date=_now(),
                message_type="text",
                is_ai_response=True,
            )
    await db.commit()

    error = None
    if event.send_to_group and not sent:
        error = (
            send_result.get("description")
            or send_result.get("error")
            or "ارسال پاسخ به گروه ناموفق بود."
        )
    _log_event(
        group.id,
        source=source,
        event=event.event,
        user=user,
        text=text,
        intent=result.intent,
        reply=result.reply,
        sent=sent,
        send_error=error,
    )
    detail = dict(result.detail or {})
    detail.update(
        {
            "source": source,
            "trigger": cfg["trigger"],
            "addressed": addressed,
            "creator_insult": creator_insult,
            "reply_to_bot": reply_to_bot,
            "reply_to_used": bool(reply_to_text),
            "admin": admin,
            "send_error": error,
        }
    )
    if actions:
        from app.bot.services.image_gen import public_action

        detail["actions"] = [public_action(item) for item in actions]
    return ChatbotResult(
        handled=True,
        event=event.event,
        intent=result.intent,
        reply=result.reply,
        sent=sent,
        send_result=send_result,
        detail=detail,
        actions=actions,
    )
