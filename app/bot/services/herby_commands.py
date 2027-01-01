"""Execute Herby's dashboard commands and AI chat.

Commands are parsed and executed against SQLite, and management actions that
the signed-in Eitaa account can perform (ban, mute, kick, pin, delete, purge,
admin promotion/demotion and native content locks) are returned as ``actions``
on :class:`CommandResult`.  The Eitaa Web bridge executes those actions and
sends replies through the user's normal Eitaa account, so no Eitaayar API token
is involved.  Locks and moderation lists are also stored in SQLite so the
dashboard reflects the current policy.

Every reply is written in bold-friendly markdown-lite text with emojis.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.natural import HELP_TEXT, parse_natural, plan_help_text
from app.bot.services import fun as fun_service
from app.bot.services import games as games_service
from app.bot.services import image_gen as image_service
from app.bot.services import rules as rules_service
from app.bot.services.formatting import fa_digits, fa_number
from app.bot.services.locks import (
    GROUP_MEMBER_RIGHTS,
    GROUP_OPEN_BANNED_RIGHTS,
    LOCK_KEYS,
    apply_group_lock_state,
    group_profile_from_locks,
    lock_label,
)
from app.bot.services.ai import OllamaEngine, build_messages, safe_chat
from app.bot.services.ai.identity import IDENTITY_PROMPT, creator_guard_reply
from app.bot.services.welcome import (
    build_welcome_context,
    preview_welcome,
    render_welcome,
    welcome_enabled,
    welcome_template,
)
from app.core.config import settings
from app.models.command import AutoReply, CustomCommand
from app.models.group import Group, GroupConfig
from app.models.member import Member
from app.models.message import MessageStat
from app.models.moderation import Ban, ModerationLog, Restriction
from app.models.wordfilter import WordFilter

logger = logging.getLogger("herby.commands")

MANUAL_ACTIONS = {
    "mute_user": "سکوت کاربر",
    "unmute_user": "رفع سکوت کاربر",
    "ban_user": "بن کاربر",
    "unban_user": "رفع بن کاربر",
    "kick_user": "اخراج کاربر",
    "pin_message": "پین کردن پیام",
    "delete_message": "حذف پیام",
    "purge_messages": "حذف گروهی پیام‌ها",
    "purge_spam": "پاک‌سازی اسپم",
    "cleanup_curse_words": "پاک‌سازی کلمات زشت",
}

_ADMIN_ROLES = ("OWNER", "SUPER_ADMIN", "ADMIN", "MODERATOR")
_SPECIAL_ROLE = "TRUSTED_MEMBER"
_MEDALS = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]


@dataclass
class CommandResult:
    reply: str
    intent: str
    applied: bool = False
    detail: Dict[str, Any] = field(default_factory=dict)
    actions: List[Dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _format_dt(value: Optional[datetime]) -> str:
    moment = _as_utc(value)
    if moment is None:
        return "—"
    return fa_digits(moment.strftime("%Y-%m-%d %H:%M UTC"))


def _actor_user_id(actor: Optional[Dict[str, Any]]) -> Optional[str]:
    if not isinstance(actor, dict):
        return None
    value = actor.get("user_id") or actor.get("id")
    return str(value) if value not in (None, "") else None


def _is_denied_admin(context: Optional[Dict[str, Any]]) -> bool:
    return isinstance(context, dict) and context.get("is_admin") is False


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
            goodbye={},
            ai_config={"enabled": True},
            stats_prefs={},
        )
        db.add(config)
        await db.flush()
    return config


async def _count(db: AsyncSession, model: Any, group_id: str) -> int:
    result = await db.execute(
        select(func.count()).select_from(model).where(model.group_id == group_id)
    )
    return int(result.scalar() or 0)


def _display_member(member: Optional[Member], fallback: str = "") -> str:
    if member is None:
        return fallback or "نامشخص"
    name = " ".join(filter(None, [member.first_name, member.last_name])).strip()
    username = f"@{member.username.lstrip('@')}" if member.username else ""
    if name and username:
        return f"{name} ({username})"
    if name:
        return name
    if username:
        return username
    return member.user_id or fallback or "نامشخص"


async def _get_or_create_member(
    db: AsyncSession, group_id: str, user_ref: str
) -> Member:
    ref = (user_ref or "").strip()
    result = await db.execute(
        select(Member).where(Member.group_id == group_id, Member.user_id == ref)
    )
    member = result.scalar_one_or_none()
    if member is not None:
        return member

    username = ref.lstrip("@") if ref.startswith("@") else None
    first_name = None
    if not ref.startswith("@") and not ref.isdigit() and ref:
        first_name = ref
    member = Member(
        group_id=group_id,
        user_id=ref,
        username=username,
        first_name=first_name,
        status="member",
        herby_role="REGULAR_MEMBER",
    )
    db.add(member)
    await db.flush()
    return member


def _log_moderation(
    db: AsyncSession,
    group: Group,
    action: str,
    *,
    target_user: Optional[str] = None,
    target_message_id: Optional[int] = None,
    reason: Optional[str] = None,
    duration_minutes: Optional[int] = None,
    expires_at: Optional[datetime] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> ModerationLog:
    log = ModerationLog(
        group_id=group.id,
        actor_user_id="dashboard",
        target_user_id=target_user,
        target_message_id=target_message_id,
        action=action,
        reason=reason,
        duration_minutes=duration_minutes,
        expires_at=expires_at,
        log_metadata={"source": "dashboard", "manual": True, **(metadata or {})},
    )
    db.add(log)
    return log


def _locks_summary(locks: Dict[str, Any]) -> str:
    locked = [key for key in LOCK_KEYS if locks.get(key)]
    unlocked = [key for key in LOCK_KEYS if not locks.get(key)]
    lines: List[str] = []
    if locked:
        lines.append(
            f"🔒 **قفل‌شده ({fa_digits(len(locked))}):** "
            + "، ".join(lock_label(key) for key in locked)
        )
    if unlocked:
        lines.append(
            f"🔓 **باز ({fa_digits(len(unlocked))}):** "
            + "، ".join(lock_label(key) for key in unlocked)
        )
    return "\n".join(lines) or "🔓 همه قفل‌ها باز هستند."


def _target_missing(what: str) -> CommandResult:
    return CommandResult(
        reply=(
            f"🤔 **مشخص کن {what} مربوط به کدام کاربر است.**\n"
            "مثال: `@username` یا آیدی عددی را بعد از دستور بنویس، یا روی پیام همان کاربر ریپلای کن. 🙏"
        ),
        intent="unknown",
        applied=False,
    )


_BRIDGE_NOTE = "⚙️ این اقدام از طریق حساب ایتای شما در گروه اعمال می‌شود."


def _resolve_target(
    parsed: Any, context: Optional[Dict[str, Any]] = None
) -> Optional[str]:
    """Target user from the command text, or the author of the replied-to message."""

    target = (getattr(parsed, "target_user", None) or "").strip()
    if target:
        return target
    if not isinstance(context, dict):
        return None
    reply_user = context.get("reply_to_user")
    if isinstance(reply_user, dict):
        for key in ("user_id", "username", "id"):
            value = str(reply_user.get(key) or "").strip()
            if value:
                return value
        return None
    if isinstance(reply_user, str):
        return reply_user.strip() or None
    return None


# ---------------------------------------------------------------------------
# Herby self-protection
# ---------------------------------------------------------------------------
#
# With ``self_protect`` on (the default), Herby refuses any command that would
# harm its own account in the group: kick / ban / mute / demote.  This stops the
# bot being tricked into harming itself through chat.  It does not (and cannot)
# stop a real Eitaa admin from removing the account at the platform level.

_SELF_HARM_INTENTS = {"kick_user", "ban_user", "mute_user", "remove_admin"}

_SELF_PROTECT_REPLY = (
    "🛡 **محافظت از هربی روشن است.**\n"
    "من هربی‌ام و اجازه نمی‌دهم کسی بلایی سرم بیاورد — نه اخراج، نه بن، نه سکوت و نه "
    "سلب مدیریت. 🙅‍♀️\n"
    "این محافظت از داشبورد هربی › «تنظیمات هوش مصنوعی گروه» قابل تغییر است."
)

# Per-group command switches (item 9).  Every management/utility command belongs
# to exactly one group; the dashboard can close the master switch (all commands)
# or a single group for a group.  Help and ordinary AI chat are never gated.
_COMMAND_GROUPS: Dict[str, Dict[str, Any]] = {
    "locks": {
        "label": "قفل/باز کردن گروه",
        "prefixes": ("lock_", "unlock_"),
        "intents": set(),
    },
    "moderation": {
        "label": "کنترل کاربران (بن/اخراج/سکوت/اخطار/حذف/پین)",
        "prefixes": (),
        "intents": {
            "ban_user", "unban_user", "list_bans", "clear_bans",
            "mute_user", "unmute_user", "list_mutes", "clear_mutes",
            "set_warn_limit", "warn_user", "unwarn_user", "kick_user",
            "pin_message", "delete_message", "violation_history", "clear_lists",
        },
    },
    "admins": {
        "label": "مدیران و کاربران ویژه",
        "prefixes": (),
        "intents": {
            "add_admin", "remove_admin", "list_admins",
            "add_special", "remove_special", "list_specials", "reload",
        },
    },
    "rules": {
        "label": "قوانین گروه",
        "prefixes": (),
        "intents": {"set_rules", "show_rules", "rules_history"},
    },
    "cleanup": {
        "label": "پاک‌سازی پیام‌ها",
        "prefixes": (),
        "intents": {
            "purge_messages", "purge_spam", "cleanup_messages", "cleanup_curse_words",
        },
    },
    "filters": {
        "label": "فیلتر کلمات",
        "prefixes": (),
        "intents": {"add_filter", "remove_filter", "list_filters", "clear_filters"},
    },
    "fun": {
        "label": "سرگرمی، آب‌وهوا، محاسبه و تصویر",
        "prefixes": (),
        "intents": {
            "fun_joke", "fun_fact", "fun_hafez", "fun_quote", "fun_quran",
            "fun_weather", "fun_math", "fun_currency", "fun_bourse", "fun_news",
            "fun_image", "economy_rates", "calendar_today", "date_convert",
        },
    },
    "points": {
        "label": "امتیاز کاربران",
        "prefixes": (),
        "intents": {"rep_plus", "rep_minus", "rep_top"},
    },
    "ai": {
        "label": "دستیار هوشمند و ابزارهای مدیریتی",
        "prefixes": (),
        "intents": {
            "web_search", "translate_text", "ai_poem", "summarize", "rename_group",
            "content_history", "analytics_report", "member_report", "group_stats",
            "saved_reports_list", "saved_report_save", "saved_report_select",
            "saved_report_delete", "schedule_action", "schedule_list",
            "schedule_cancel",
        },
    },
}


def command_group_for_intent(intent: str) -> Optional[str]:
    """Return the command group an intent belongs to, or ``None`` for chat/help."""

    value = str(intent or "")
    if not value or value in {"help", "unknown"}:
        return None
    for key, spec in _COMMAND_GROUPS.items():
        if any(value.startswith(prefix) for prefix in spec.get("prefixes") or ()):
            return key
    for key, spec in _COMMAND_GROUPS.items():
        if value in (spec.get("intents") or set()):
            return key
    return None


def command_group_labels() -> Dict[str, str]:
    """``{group_key: Persian label}`` for the dashboard controls."""

    return {key: str(spec.get("label") or key) for key, spec in _COMMAND_GROUPS.items()}


def _herby_identifiers() -> set:
    """Names/usernames/ids that identify Herby's own signed-in account."""

    values = {
        "هربی",
        "هربى",
        "هرب",
        "herby",
        "herbi",
        "herbee",
        "herbie",
    }
    try:
        for candidate in (
            getattr(settings, "BOT_USERNAME", None),
            getattr(settings, "BOT_NAME", None),
        ):
            text = str(candidate or "").strip().lstrip("@").casefold()
            if text:
                values.add(text)
    except Exception:
        pass
    try:
        from app.bot.services import eitaa_bridge as bridge_service

        state = bridge_service.read_bridge_state()
        self_info = state.get("self") if isinstance(state, dict) else None
        if isinstance(self_info, dict):
            for key in ("id", "username", "name"):
                text = str(self_info.get(key) or "").strip().lstrip("@").casefold()
                if text:
                    values.add(text)
            for part in " ".join(str(self_info.get("name") or "").split()).split():
                if len(part) >= 3:
                    values.add(part.casefold())
    except Exception:
        pass
    return {value for value in values if value}


def _looks_like_herby(value: Optional[str]) -> bool:
    """True when ``value`` names Herby's own account (name/username/id)."""

    text = str(value or "").strip().lstrip("@")
    if not text:
        return False
    try:
        from app.bot.services.filter_engine import normalize_persian

        folded = normalize_persian(text).casefold()
    except Exception:
        folded = text.casefold()
    for identifier in _herby_identifiers():
        if identifier and identifier in folded:
            return True
    return False


def _context_mid(context: Optional[Dict[str, Any]], key: str) -> Optional[int]:
    """Read a non-negative message id (global mid) from the event context."""

    if not isinstance(context, dict):
        return None
    value = context.get(key)
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _warn_settings(config: GroupConfig) -> Tuple[int, str]:
    """Warning ceiling and the action taken when it is reached.

    The dashboard writes ``warn_limit``/``warn_action`` under the group's
    ``security`` feature section; the legacy ``anti_spam`` JSON is still honored
    as a fallback so old groups keep working.
    """

    from app.bot.services.feature_settings import get_feature_settings

    sec = get_feature_settings(config, "security") or {}
    legacy = config.anti_spam or {}
    limit = sec.get("warn_limit", legacy.get("warn_limit", settings.DEFAULT_WARN_THRESHOLD))
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = settings.DEFAULT_WARN_THRESHOLD
    action = str(sec.get("warn_action") or "ban").strip().casefold()
    if action not in {"ban", "kick", "mute", "none"}:
        action = "ban"
    return max(1, limit), action


def _warn_limit(config: GroupConfig) -> int:
    return _warn_settings(config)[0]


# ---------------------------------------------------------------------------
# AI chat (Ollama)
# ---------------------------------------------------------------------------

_AI_RULES = (
    "تو «هربی» هستی؛ دستیار فارسی‌زبان، خوش‌اخلاق و دقیق برای مدیریت گروه‌های ایتا و گفت‌وگوی عمومی.\n"
    "راهنمای پاسخ‌گویی:\n"
    "۱) همیشه فارسی روان، محترمانه و صمیمی جواب بده و در جای مناسب ایموجی بگذار.\n"
    "۲) پاسخ را کوتاه و کاربردی بنویس (معمولاً ۲ تا ۵ جمله) مگر اینکه کاربر توضیح بیشتری بخواهد.\n"
    "۳) اگر کاربر روی پیام قبلی تو ریپلای کرده است، پاسخ را دقیقاً با توجه به همان پیام و سؤال تازه بده.\n"
    "۴) اگر از تو خواست متنی بنویسی (مثلاً پیام خوشامد)، متن نهایی و آماده ارائه بده.\n"
    "۵) در پرسش‌های عمومی، علمی، درسی و برنامه‌نویسی دقیق جواب بده؛ اگر پاسخ را نمی‌دانی صادقانه بگو «اطلاع دقیقی ندارم» و حدس نزن.\n"
    "۶) دربارهٔ هربی صادق باش: هربی از طریق پل ایتا وب با حساب کاربری مدیر در گروه حاضر است؛ پیام‌های گروه را می‌بیند، "
    "به سؤال‌ها با ریپلای واقعی روی همان پیام جواب می‌دهد و دستورهای مدیریتی مثل قفل، بن، سکوت، اخراج، حذف و پین را "
    "از همان حساب در ایتا اجرا می‌کند.\n"
    "۷) هرگز ادعا نکن کاری را انجام داده‌ای که انجام نشده و اطلاعات نادرست نساز."
    + IDENTITY_PROMPT
)


async def _ai_reply(
    ollama: OllamaEngine,
    group: Optional[Group],
    text: str,
    history: Optional[List[Dict[str, str]]] = None,
    reply_to: Optional[str] = None,
) -> str:
    system = _AI_RULES
    if group is not None:
        system += f"\nنام گروه فعلی: «{group.title}»."

    messages = build_messages(system, history, text, reply_to)
    # ``safe_chat`` masks any engine failure (timeout/unreachable/HTTP error)
    # so a raw Ollama error is never sent into the group.
    return await safe_chat(ollama, messages)


def _is_rules_write_request(text: str) -> bool:
    """True for direct requests like «برای من قوانین گروه رو بنویس»."""

    low = (text or "").casefold()
    has_rules = any(
        word in low
        for word in ("قوانین", "قانون", "ghavanin", "ghavaneen", "rules", " rule")
    )
    has_write = any(
        word in low
        for word in (
            "بنویس", "بنیویس", "بنویسی", "تدوین", "تهیه", "بساز", "درست کن",
            "بذار", "ثبت", "ذخیره", "benevis", "bnevis", "write", "create",
            "generate",
        )
    )
    return has_rules and has_write


def _default_rules_text(group: Group) -> str:
    """Fallback Persian rules used when the AI provider is unavailable."""

    return (
        f"📜 قوانین گروه «{group.title}»\n\n"
        "۱. با همه اعضا با احترام و ادب رفتار کنید؛ توهین، تمسخر و فحاشی ممنوع است.\n"
        "۲. ارسال تبلیغات و لینک‌های تجاری بدون اجازه مدیران ممنوع است.\n"
        "۳. از ارسال اسپم، پیام‌های تکراری و فورواردهای بی‌ربط خودداری کنید.\n"
        "۴. انتشار محتوای نامناسب، غیراخلاقی یا خشن ممنوع است.\n"
        "۵. حریم خصوصی اعضا را رعایت کنید؛ انتشار اطلاعات شخصی دیگران ممنوع است.\n"
        "۶. بحث‌های سیاسی، مذهبی و تفرقه‌انگیز که باعث تنش شود ممنوع است.\n"
        "۷. برای پیگیری مشکلات و پیشنهادها به مدیران گروه پیام دهید.\n"
        "۸. تخلف از قوانین منجر به اخطار، سکوت یا اخراج از گروه می‌شود.\n\n"
        "با تشکر از همکاری شما 🌹"
    )


# ---------------------------------------------------------------------------
# Statistics (last 24 hours)
# ---------------------------------------------------------------------------


async def _build_stats(
    db: AsyncSession, group: Group, config: GroupConfig
) -> Tuple[str, Dict[str, Any]]:
    now = _now()
    since = now - timedelta(hours=24)

    all_messages = (
        await db.execute(
            select(MessageStat).where(MessageStat.group_id == group.id)
        )
    ).scalars().all()
    messages_24h = [
        item for item in all_messages if (_as_utc(item.date) or since - timedelta(seconds=1)) >= since
    ]

    members = (
        await db.execute(select(Member).where(Member.group_id == group.id))
    ).scalars().all()
    logs = (
        await db.execute(
            select(ModerationLog).where(ModerationLog.group_id == group.id)
        )
    ).scalars().all()
    logs_24h = [
        item for item in logs if (_as_utc(item.created_at) or since - timedelta(seconds=1)) >= since
    ]
    new_members_24h = [
        item
        for item in members
        if (_as_utc(item.joined_at or item.created_at) or since - timedelta(seconds=1)) >= since
    ]

    filters_count = await _count(db, WordFilter, group.id)
    autoreplies_count = await _count(db, AutoReply, group.id)
    commands_count = await _count(db, CustomCommand, group.id)

    # Bot AI replies are stored with user_id="herby" and is_ai_response=True so
    # they can be counted separately; they must not appear in the user
    # leaderboard or inflate the "active users" number.
    user_messages_24h = [
        item for item in messages_24h if not item.is_ai_response
    ]
    counts = Counter(item.user_id for item in user_messages_24h)
    member_by_id = {member.user_id: member for member in members}
    leaderboard: List[Dict[str, Any]] = []
    for rank, (user_id, count) in enumerate(counts.most_common(10), start=1):
        member = member_by_id.get(user_id)
        leaderboard.append(
            {
                "rank": rank,
                "user_id": user_id,
                "name": _display_member(member, fallback=user_id),
                "messages": int(count),
            }
        )

    type_counts = Counter((item.message_type or "text") for item in messages_24h)
    type_labels = {
        "text": "متن",
        "photo": "عکس",
        "video": "ویدیو",
        "voice": "ویس",
        "audio": "موزیک",
        "document": "فایل",
        "sticker": "استیکر",
        "gif": "گیف",
    }
    deleted_24h = sum(1 for item in messages_24h if item.is_deleted)
    spam_24h = sum(1 for item in messages_24h if item.is_spam)
    ai_24h = sum(1 for item in messages_24h if item.is_ai_response)
    active_users = len(counts)
    locked_count = sum(1 for key in LOCK_KEYS if (config.locks or {}).get(key))

    total_messages_24h = len(messages_24h)
    lines: List[str] = [
        f"📊 **آمار گروه «{group.title}» — ۲۴ ساعت اخیر**",
        "",
        "| 📌 شاخص | مقدار |",
        "| --- | --- |",
        f"| 💬 پیام‌ها | {fa_number(total_messages_24h)} |",
        f"| 👥 کاربران فعال | {fa_number(active_users)} |",
        f"| 🗑️ حذف‌شده‌ها | {fa_number(deleted_24h)} |",
        f"| 🚨 اسپم‌ها | {fa_number(spam_24h)} |",
        f"| 🤖 پاسخ‌های هوش مصنوعی | {fa_number(ai_24h)} |",
        f"| 🛡️ رویدادهای مدیریتی | {fa_number(len(logs_24h))} |",
        f"| 🆕 اعضای جدید | {fa_number(len(new_members_24h))} |",
    ]
    if type_counts:
        types_text = "، ".join(
            f"{type_labels.get(key, key)}: {fa_number(value)}"
            for key, value in type_counts.most_common(6)
        )
        lines.append(f"| 🧩 انواع پیام | {types_text} |")

    lines.extend(["", "🏆 **لیدربورد ۲۴ ساعت اخیر**", ""])
    if leaderboard:
        lines.extend(
            [
                "| رتبه | 👤 کاربر | 💬 پیام |",
                "| --- | --- | --- |",
            ]
        )
        for row in leaderboard:
            medal = _MEDALS[row["rank"] - 1] if row["rank"] <= len(_MEDALS) else fa_digits(row["rank"])
            lines.append(f"| {medal} | {row['name']} | {fa_number(row['messages'])} |")
    else:
        lines.append("هنوز پیامی در ۲۴ ساعت اخیر ثبت نشده است. 🤷")
        lines.append(
            "ℹ️ آمار از پیام‌ها و رویدادهای ثبت‌شده در هربی محاسبه می‌شود؛ "
            "گروه‌های متصل به پل ایتا وب، پیام‌های واقعی گروه را خودکار ثبت می‌کنند."
        )

    lines.extend(
        [
            "",
            (
                "📈 **آمار کل هربی:** "
                f"👥 اعضا {fa_number(len(members))} • "
                f"🚫 فیلترها {fa_number(filters_count)} • "
                f"💬 پاسخ خودکار {fa_number(autoreplies_count)} • "
                f"🧩 دستور سفارشی {fa_number(commands_count)} • "
                f"🔐 قفل‌های فعال {fa_number(locked_count)}"
            ),
            f"🕒 بازه: از {_format_dt(since)} تا {_format_dt(now)}",
        ]
    )

    detail = {
        "window_hours": 24,
        "messages_24h": total_messages_24h,
        "active_users": active_users,
        "deleted_24h": deleted_24h,
        "spam_24h": spam_24h,
        "ai_responses_24h": ai_24h,
        "moderation_24h": len(logs_24h),
        "new_members_24h": len(new_members_24h),
        "leaderboard": leaderboard,
        "total_members": len(members),
        "locked_count": locked_count,
    }
    return "\n".join(lines), detail


# ---------------------------------------------------------------------------
# Extended feature dispatcher (Parts 01-10)
# ---------------------------------------------------------------------------


def _parse_custom_range(range_key: str) -> Tuple[str, Optional[datetime], Optional[datetime]]:
    key = str(range_key or "").strip()
    if key.startswith("custom:"):
        parts = key.split(":")
        if len(parts) >= 3:
            def _dt(value: str) -> Optional[datetime]:
                value = value.strip().replace("/", "-")
                try:
                    parsed = datetime.fromisoformat(value)
                except ValueError:
                    try:
                        from datetime import date as _date

                        d = _date.fromisoformat(value)
                        parsed = datetime(d.year, d.month, d.day)
                    except ValueError:
                        return None
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed
            return "custom", _dt(parts[1]), _dt(parts[2])
    return key or "24h", None, None


def _format_saved_reports(items: List[Dict[str, Any]]) -> str:
    if not items:
        return "🗂 هیچ گزارش ذخیره‌شده‌ای وجود ندارد."
    lines = ["🗂 **گزارش‌های ذخیره‌شده:**"]
    for idx, item in enumerate(items[:30], start=1):
        lines.append(
            f"{fa_digits(idx)}. **{item.get('name')}** — بازه: {item.get('range_key')} | "
            f"شناسه: `{item.get('id')}`"
        )
    return "\n".join(lines)


async def _dispatch_extended_command(
    db: AsyncSession,
    group: Group,
    config: GroupConfig,
    parsed: Any,
    *,
    ollama: OllamaEngine,
    text: str,
    clean_reply_to: Optional[str],
    actor: Optional[Dict[str, Any]],
    actor_id: Optional[str],
    context: Optional[Dict[str, Any]],
) -> Optional[CommandResult]:
    intent = parsed.intent
    reply_source = None
    if isinstance(context, dict):
        reply_source = context.get("reply_to_text")
    if not reply_source:
        reply_source = clean_reply_to

    if intent == "translate_text":
        from app.bot.services import translate_service
        from app.bot.services.feature_settings import get_feature_settings

        source_text = (parsed.text_arg or reply_source or "").strip()
        if not source_text:
            return CommandResult(
                reply=(
                    "🌐 **متن ترجمه مشخص نیست.**\n"
                    "مثلاً بنویس: «ترجمه به انگلیسی: سلام دنیا» یا روی یک پیام ریپلای کن "
                    "و بگو «ترجمه کن به انگلیسی»."
                ),
                intent=intent,
            )
        target = translate_service.resolve_target_language(parsed.text_arg2)
        if parsed.text_arg2 and target is None:
            return CommandResult(
                reply=f"🌐 زبان مقصد «{parsed.text_arg2}» پشتیبانی نمی‌شود.",
                intent=intent,
                detail={"error": "unsupported_target"},
            )
        if target is None:
            target = str(
                (get_feature_settings(config, "translation") or {}).get("default_target")
                or "fa"
            )
        try:
            result = await translate_service.translate_text(
                db,
                group,
                config,
                source_text,
                target=target,
                user_id=actor_id,
                commit=True,
            )
            return CommandResult(
                reply=translate_service.format_translation_reply(result),
                intent=intent,
                applied=bool(result.get("ok")),
                detail={
                    "ok": result.get("ok"),
                    "provider": result.get("provider"),
                    "source_language": result.get("source_language"),
                    "target_language": result.get("target_language"),
                    "line_breaks_preserved": result.get("line_breaks_preserved"),
                    "cache_hits": result.get("cache_hits"),
                    "error": result.get("error"),
                },
            )
        except Exception as exc:
            return CommandResult(
                reply=f"🌐 ترجمه ناموفق بود: {exc}",
                intent=intent,
                detail={"error": str(exc)},
            )

    if intent == "web_search":
        from app.bot.services import web_services

        query = (parsed.text_arg or "").strip()
        if not query:
            return CommandResult(
                reply="🔎 عبارت جستجو را بنویس؛ مثلاً: «جستجو کن هوش مصنوعی».",
                intent=intent,
            )
        result = await web_services.search_web(
            db, query, group=group, config=config, commit=True
        )
        return CommandResult(
            reply=web_services.format_search_reply(result),
            intent=intent,
            applied=bool(result.get("ok")),
            detail={
                "ok": result.get("ok"),
                "provider": result.get("provider"),
                "stale": result.get("stale"),
                "urls": result.get("urls"),
                "fetched_at": result.get("fetched_at"),
                "error": result.get("error"),
            },
        )

    if intent == "fun_image":
        from app.bot.services import media as media_service
        from app.bot.services import subscriptions as subscriptions_service

        if not subscriptions_service.group_feature(config, "image_gen"):
            return CommandResult(
                reply=(
                    "🔒 ساخت تصویر با هوش مصنوعی از پرامپت کاربر در پلن نقره‌ای و "
                    "طلایی فعال است."
                ),
                intent=intent,
                detail={"locked": "image_gen"},
            )
        prompt = (parsed.text_arg or reply_source or "").strip()
        if not prompt:
            return CommandResult(reply=image_service.IMAGE_USAGE, intent=intent)
        result = await media_service.generate_image(
            db,
            group,
            config,
            prompt,
            gateway=ollama,
            from_reply=bool(reply_source),
            user_id=actor_id,
            commit=True,
        )
        action = result.get("action")
        return CommandResult(
            reply=str(result.get("caption") or image_service.IMAGE_USAGE),
            intent=intent,
            applied=bool(result.get("ok")),
            actions=[action] if action else [],
            detail={
                "ok": bool(result.get("ok")),
                "generation_id": result.get("generation_id"),
                **(result.get("detail") or {}),
            },
        )

    if intent == "ai_poem":
        from app.bot.services import entertainment as ent_service

        topic = (parsed.text_arg or "").strip()
        if not topic:
            return CommandResult(
                reply="✍️ موضوع شعر را بنویس؛ مثلاً: «شعر درباره باران بساز».",
                intent=intent,
            )
        try:
            result = await ent_service.create_ai_poem(
                db,
                group,
                config,
                ollama,
                topic=topic,
                user_id=actor_id,
            )
            await db.commit()
            return CommandResult(
                reply=result["text"],
                intent=intent,
                applied=True,
                detail={
                    "ai_generated": True,
                    "style": result.get("style"),
                    "poet": result.get("poet"),
                    "content_id": result.get("content_id"),
                },
            )
        except Exception as exc:
            return CommandResult(
                reply=str(exc),
                intent=intent,
                detail={"error": "poem_failed"},
            )

    if intent == "content_history":
        from app.bot.services import entertainment as ent_service

        rows = await ent_service.content_history(db, group.id, limit=15)
        if not rows:
            return CommandResult(
                reply="🕘 هنوز محتوای سرگرمی برای این گروه ارائه نشده است.",
                intent=intent,
            )
        lines = ["🕘 **تاریخچه محتوای سرگرمی:**"]
        for idx, item in enumerate(rows, start=1):
            label = {
                "joke": "جوک", "fact": "فکت", "quote": "نقل‌قول",
                "hafez": "حافظ", "poem": "شعر", "quran": "قرآن",
            }.get(str(item.get("type")), str(item.get("type")))
            extra = " (هوش مصنوعی)" if item.get("ai_generated") else ""
            lines.append(
                f"{fa_digits(idx)}. [{label}{extra}] {str(item.get('preview') or '')[:90]} "
                f"— {fa_digits(str(item.get('used_at') or '')[:19])}"
            )
        return CommandResult(
            reply="\n".join(lines), intent=intent, detail={"count": len(rows)}
        )

    if intent in {"analytics_report", "member_report"}:
        from app.bot.services import analytics as analytics_service

        range_key, start, end = _parse_custom_range(parsed.text_arg or "24h")
        if intent == "analytics_report":
            data = await analytics_service.collect_analytics(
                db, group, config, range_key=range_key, start=start, end=end
            )
            return CommandResult(
                reply=analytics_service.format_text_report(data),
                intent=intent,
                detail={
                    "range": data.get("range"),
                    "metrics": data.get("metrics"),
                    "changes": data.get("changes"),
                },
            )
        rows = await analytics_service.member_activity_report(
            db,
            group,
            config,
            range_key=range_key,
            sort_by=str(parsed.action or "messages"),
            limit=15,
            start=start,
            end=end,
        )
        if not rows:
            return CommandResult(
                reply="👥 فعالیتی از اعضا در این بازه ثبت نشده است.", intent=intent
            )
        lines = [f"👥 **فعالیت اعضا ({range_key})**"]
        for idx, row in enumerate(rows, start=1):
            lines.append(
                f"{fa_digits(idx)}. {row.get('name') or row.get('user_id')} — "
                f"پیام: {fa_digits(row.get('messages', 0))} | "
                f"روز فعال: {fa_digits(row.get('active_days', 0))} | "
                f"تخلف: {fa_digits(row.get('violations', 0))}"
            )
        return CommandResult(
            reply="\n".join(lines), intent=intent, detail={"count": len(rows)}
        )

    if intent == "saved_reports_list":
        from app.bot.services import analytics as analytics_service

        rows = await analytics_service.list_saved_reports(db, group, config)
        return CommandResult(
            reply=_format_saved_reports(rows), intent=intent, detail={"count": len(rows)}
        )

    if intent == "saved_report_save":
        from app.bot.services import analytics as analytics_service

        name = (parsed.text_arg or "").strip()
        if not name:
            return CommandResult(
                reply="🗂 نام گزارش را بنویس؛ مثلاً: «ذخیره گزارش با نام گزارش هفتگی».",
                intent=intent,
            )
        range_key, start, end = _parse_custom_range(parsed.text_arg2 or "24h")
        try:
            report = await analytics_service.save_report(
                db,
                group,
                config,
                name=name,
                range_key=range_key,
                start=start,
                end=end,
                created_by=actor_id,
                commit=True,
            )
            return CommandResult(
                reply=f"🗂 گزارش «{report['name']}» ذخیره شد (`{report['id']}`).",
                intent=intent,
                applied=True,
                detail={"report": report},
            )
        except Exception as exc:
            return CommandResult(
                reply=f"🗂 ذخیره گزارش ناموفق بود: {exc}",
                intent=intent,
                detail={"error": str(exc)},
            )

    if intent == "saved_report_select":
        from app.bot.services import analytics as analytics_service

        wanted = (parsed.text_arg or "").strip()
        rows = await analytics_service.list_saved_reports(db, group, config)
        chosen = next(
            (
                item for item in rows
                if str(item.get("id")) == wanted or item.get("name") == wanted
            ),
            None,
        )
        if chosen is None:
            return CommandResult(
                reply="🗂 گزارش ذخیره‌شده‌ای با این نام یا شناسه پیدا نشد.",
                intent=intent,
            )
        selected = await analytics_service.select_saved_report(
            db, group, config, str(chosen["id"]), commit=True
        )
        start = end = None
        try:
            if chosen.get("start"):
                start = datetime.fromisoformat(str(chosen["start"]))
            if chosen.get("end"):
                end = datetime.fromisoformat(str(chosen["end"]))
        except ValueError:
            start = end = None
        data = await analytics_service.collect_analytics(
            db,
            group,
            config,
            range_key=str(chosen.get("range_key") or "24h"),
            start=start,
            end=end,
        )
        return CommandResult(
            reply=(
                f"🗂 **گزارش انتخاب‌شده: {chosen.get('name')}**\n\n"
                + analytics_service.format_text_report(data)
            ),
            intent=intent,
            detail={"report": selected, "range": data.get("range")},
        )

    if intent == "saved_report_delete":
        from app.bot.services import analytics as analytics_service

        wanted = (parsed.text_arg or "").strip()
        rows = await analytics_service.list_saved_reports(db, group, config)
        chosen = next(
            (
                item for item in rows
                if str(item.get("id")) == wanted or item.get("name") == wanted
            ),
            None,
        )
        if chosen is None:
            return CommandResult(
                reply="🗂 گزارش ذخیره‌شده‌ای با این نام یا شناسه پیدا نشد.",
                intent=intent,
            )
        deleted = await analytics_service.delete_saved_report(
            db, group, config, str(chosen["id"]), commit=True
        )
        return CommandResult(
            reply=(
                f"🗑 گزارش «{chosen.get('name')}» حذف شد."
                if deleted
                else "🗂 حذف گزارش ناموفق بود."
            ),
            intent=intent,
            applied=bool(deleted),
            detail={"deleted": deleted},
        )

    if intent == "cleanup_messages":
        from app.bot.services import security as security_service

        if _is_denied_admin(context):
            return CommandResult(
                reply="⛔️ فقط مدیران گروه اجازه پاک‌سازی پیام‌ها را دارند.",
                intent=intent,
                detail={"error": "permission_denied"},
            )
        category = str(parsed.text_arg or "all")
        raw_arg = str(parsed.text_arg2 or "|0")
        parts = raw_arg.split("|")
        range_text = parts[0] if parts else ""
        confirm = bool(parts[1] == "1") if len(parts) > 1 else False
        start = end = None
        if "|" in range_text:
            raw_start, raw_end = range_text.split("|", 1)
            try:
                start = datetime.fromisoformat(raw_start.replace("/", "-")).replace(
                    tzinfo=timezone.utc
                )
                end = datetime.fromisoformat(raw_end.replace("/", "-")).replace(
                    tzinfo=timezone.utc
                )
            except ValueError:
                start = end = None
        try:
            report = await security_service.cleanup_messages(
                db,
                group,
                category=category,
                range_start=start,
                range_end=end,
                confirm=confirm,
                actor_user_id=actor_id,
                commit=True,
            )
        except Exception as exc:
            return CommandResult(
                reply=f"🧹 پاک‌سازی ناموفق بود: {exc}",
                intent=intent,
                detail={"error": str(exc)},
            )
        detail = report.detail if isinstance(report.detail, dict) else {}
        if report.status == "awaiting_confirmation":
            candidates = int(detail.get("candidate_count") or 0)
            return CommandResult(
                reply=(
                    "🧹 **پاک‌سازی نیازمند تأیید است.**\n"
                    f"دسته: {report.category} | نامزدها: {fa_digits(candidates)} پیام\n"
                    f"برای اجرا دوباره با «تایید» بفرست: "
                    f"«پاک‌سازی {report.category} تایید»."
                ),
                intent=intent,
                applied=False,
                detail={"report_id": report.id, "status": report.status, **detail},
            )
        if report.status == "pending_bridge":
            return CommandResult(
                reply=(
                    "🧹 **پاک‌سازی در صف پل ایتا قرار گرفت.**\n"
                    f"دسته: {report.category} | نامزدها: {fa_digits(int(detail.get('candidate_count') or 0))}\n"
                    "حذف واقعی پس از نتیجه موفق پل تأیید می‌شود."
                ),
                intent=intent,
                applied=True,
                detail={"report_id": report.id, "status": report.status, **detail},
            )
        return CommandResult(
            reply=(
                "🧹 **پاک‌سازی انجام نشد.**\n"
                f"وضعیت: {report.status} | نامزدها: {fa_digits(int(detail.get('candidate_count') or 0))}\n"
                + (str(detail.get("error") or ""))
            ),
            intent=intent,
            detail={"report_id": report.id, "status": report.status, **detail},
        )

    if intent == "violation_history":
        from app.bot.services import security as security_service
        from app.bot.services.feature_settings import get_feature_settings

        if str(parsed.action or "") == "security_status":
            sec = get_feature_settings(config, "security")
            lines = ["🛡 **وضعیت امنیت گروه:**"]
            for key, label in (
                ("anti_spam_enabled", "ضد اسپم"),
                ("flood_enabled", "سیل پیام"),
                ("repeat_enabled", "پیام تکراری"),
                ("gif_enabled", "گیف"),
                ("ads_enabled", "تبلیغات"),
                ("link_enabled", "لینک"),
            ):
                lines.append(
                    f"{'✅' if sec.get(key) else '⛔️'} {label}: "
                    f"{'فعال' if sec.get(key) else 'غیرفعال'}"
                )
            lines.append(
                f"⚙️ اقدام پیش‌فرض: {sec.get('action')} | سکوت: {fa_digits(sec.get('mute_minutes', 60))} دقیقه | "
                f"حد اخطار: {fa_digits(sec.get('warn_limit', 3))} | "
                f"اقدام در سقف اخطار: {sec.get('warn_action', 'ban')}"
            )
            return CommandResult(reply="\n".join(lines), intent=intent, detail=sec)
        rows = await security_service.violation_history(db, group.id, limit=15)
        if not rows:
            return CommandResult(
                reply="🛡 تخلفی ثبت نشده است.", intent=intent
            )
        lines = ["🛡 **تاریخچه تخلفات:**"]
        for idx, row in enumerate(rows, start=1):
            lines.append(
                f"{fa_digits(idx)}. {row.violation_type} — کاربر {row.user_id or '—'} | "
                f"اقدام: {row.action} | وضعیت: {row.result} | "
                f"{fa_digits(str(row.occurred_at or '')[:19])}"
            )
        return CommandResult(
            reply="\n".join(lines), intent=intent, detail={"count": len(rows)}
        )

    if intent == "rules_history":
        rows = await rules_service.rule_history(db, group.id, limit=15)
        if not rows:
            return CommandResult(
                reply="📜 تاریخچه‌ای برای قوانین ثبت نشده است.", intent=intent
            )
        lines = ["📜 **تاریخچه نسخه‌های قوانین:**"]
        for idx, row in enumerate(rows, start=1):
            lines.append(
                f"{fa_digits(idx)}. نسخه {fa_digits(row.get('version'))} — "
                f"{row.get('change') or '—'} | {row.get('actor') or '—'} | "
                f"{fa_digits(str(row.get('created_at') or '')[:19])}"
            )
        return CommandResult(
            reply="\n".join(lines), intent=intent, detail={"count": len(rows)}
        )

    if intent in {"schedule_action", "schedule_list", "schedule_cancel"}:
        from app.bot.services import scheduler as scheduler_service
        from app.bot.services.analytics import analytics_timezone

        if intent == "schedule_list":
            rows = await scheduler_service.list_actions(db, group.id)
            if not rows:
                return CommandResult(
                    reply="🗓 زمان‌بندی فعالی ثبت نشده است.", intent=intent
                )
            lines = ["🗓 **زمان‌بندی‌ها:**"]
            for idx, row in enumerate(rows[:30], start=1):
                lines.append(
                    f"{fa_digits(idx)}. `{row.id}` — {row.action} | "
                    f"{row.status} | {fa_digits(str(row.run_at)[:16])} | تکرار: {row.recurrence}"
                )
            return CommandResult(
                reply="\n".join(lines), intent=intent, detail={"count": len(rows)}
            )

        if _is_denied_admin(context):
            return CommandResult(
                reply="⛔️ فقط مدیران گروه اجازه مدیریت زمان‌بندی را دارند.",
                intent=intent,
                detail={"error": "permission_denied"},
            )

        if intent == "schedule_cancel":
            action_id = (parsed.text_arg or "").strip()
            rows = await scheduler_service.list_actions(db, group.id)
            if not any(row.id == action_id for row in rows):
                return CommandResult(
                    reply="🗓 زمان‌بندی با این شناسه در این گروه پیدا نشد.",
                    intent=intent,
                )
            cancelled = await scheduler_service.cancel_action(
                db, action_id, commit=True
            )
            return CommandResult(
                reply=(
                    "🗑 زمان‌بندی لغو شد." if cancelled else "🗓 لغو زمان‌بندی ناموفق بود."
                ),
                intent=intent,
                applied=bool(cancelled),
                detail={"action_id": action_id},
            )

        action = str(parsed.action or "lock_all")
        hour_text = str(parsed.text_arg or "").strip()
        recurrence = str(parsed.duration or "once")
        payload_text = (parsed.text_arg2 or "").strip()
        try:
            hh, mm = (int(part) for part in hour_text.split(":", 1))
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                raise ValueError("invalid time")
        except Exception:
            return CommandResult(
                reply="🗓 ساعت را به شکل HH:MM بنویس؛ مثلاً: «زمان‌بندی قفل ساعت 23:00».",
                intent=intent,
            )
        tz_name = analytics_timezone(config)
        try:
            from zoneinfo import ZoneInfo

            zone = ZoneInfo(tz_name)
        except Exception:
            zone = timezone.utc
        now_local = datetime.now(zone)
        run_at = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if run_at <= now_local:
            run_at = run_at + timedelta(days=1)
        payload: Dict[str, Any] = {}
        if action == "send_message":
            if not payload_text:
                return CommandResult(
                    reply="🗓 متن پیام زمان‌بندی‌شده را بعد از ساعت بنویس.",
                    intent=intent,
                )
            payload = {"text": payload_text}
        elif action == "unpin" and payload_text.isdigit():
            payload = {"message_id": int(payload_text)}
        try:
            row = await scheduler_service.schedule_action(
                db,
                group.id,
                action,
                run_at=run_at.astimezone(timezone.utc),
                payload=payload,
                timezone_name=tz_name,
                created_by=actor_id,
                recurrence=recurrence,
                commit=True,
            )
        except Exception as exc:
            return CommandResult(
                reply=f"🗓 ثبت زمان‌بندی ناموفق بود: {exc}",
                intent=intent,
                detail={"error": str(exc)},
            )
        return CommandResult(
            reply=(
                "🗓 **زمان‌بندی ثبت شد.** ✅\n"
                f"شناسه: `{row.id}` | اقدام: {row.action} | تکرار: {row.recurrence}\n"
                f"اجرا: {fa_digits(str(row.run_at)[:16])} ({tz_name})"
            ),
            intent=intent,
            applied=True,
            detail={"action_id": row.id, "action": row.action, "run_at": str(row.run_at)},
        )

    return None


# ---------------------------------------------------------------------------
# In-chat trigger & filter/cleanup-word management (admins, from within Eitaa)
# ---------------------------------------------------------------------------


async def _handle_trigger_management(
    db: AsyncSession,
    group: Group,
    cmd: Dict[str, Any],
    context: Optional[Dict[str, Any]],
) -> CommandResult:
    """Add/list/remove/clear the group's «محرک» triggers from within Eitaa.

    Only group admins may change the list; listing is allowed for admins too so
    a non-admin never sees another member's management surface.  Stored in the
    existing ``feature_settings["triggers"]`` JSON (no new table).
    """

    from app.bot.services import triggers as triggers_service
    from app.bot.services.feature_settings import get_feature_settings, update_feature_settings

    op = str((cmd or {}).get("op") or "")
    is_admin = bool((context or {}).get("is_admin"))
    if not is_admin:
        return CommandResult(
            reply="⛔️ فقط مدیران گروه می‌توانند محرک‌ها را اضافه/حذف کنند.",
            intent="trigger_manage",
            applied=False,
        )

    config = await _get_or_create_config(db, group)
    current = triggers_service.normalize_triggers(get_feature_settings(config, "triggers"))
    items: List[Dict[str, Any]] = [dict(i) for i in (current.get("items") or [])]

    if op == "list":
        if not items:
            return CommandResult(
                reply=(
                    "📋 **هیچ محرکی ثبت نشده.**\n"
                    "برای اضافه کردن: «محرک <کلمه> = <پاسخ هربی>» بنویس.\n"
                    "مثال: «محرک ادپست = سلام @HoseinChaman»"
                ),
                intent="trigger_manage",
            )
        lines = ["🎯 **محرک‌های گروه:**", ""]
        for idx, item in enumerate(items, start=1):
            state = "✅" if item.get("enabled", True) else "⛔️"
            preview = str(item.get("text") or "").strip()
            if len(preview) > 80:
                preview = preview[:80] + "…"
            lines.append(f"{fa_digits(idx)}. {state} «{item.get('word')}» → {preview or '✅'}")
        lines.extend(["", f"📊 مجموع: {fa_number(len(items))} محرک"])
        return CommandResult(
            reply="\n".join(lines),
            intent="trigger_manage",
            detail={"count": len(items)},
        )

    if op == "add":
        word = str(cmd.get("word") or "").strip()
        if not word:
            return CommandResult(
                reply="🚫 کلمهٔ محرک خالی است. مثال: «محرک ادپست = سلام»",
                intent="trigger_manage",
            )
        norm_word = triggers_service.normalized_word(word)
        if any(triggers_service.normalized_word(i.get("word")) == norm_word for i in items):
            return CommandResult(
                reply=f"♻️ محرک «{word}» از قبل در لیست وجود دارد.",
                intent="trigger_manage",
            )
        items.append(
            {
                "word": word,
                "action": str(cmd.get("action") or "reply"),
                "text": str(cmd.get("text") or ""),
                "enabled": True,
            }
        )
        update_feature_settings(
            config, "triggers", {"enabled": True, "items": items[: triggers_service.MAX_TRIGGERS]}
        )
        await db.commit()
        return CommandResult(
            reply=(
                f"🎯 **محرک «{word}» ثبت شد.** ✅\n"
                "هر بار این کلمه در پیام اعضا بیاید، هربی فوراً پاسخ می‌دهد."
            ),
            intent="trigger_manage",
            applied=True,
            detail={"word": word},
        )

    if op == "remove":
        word = str(cmd.get("word") or "").strip()
        norm_word = triggers_service.normalized_word(word)
        before = len(items)
        items = [i for i in items if triggers_service.normalized_word(i.get("word")) != norm_word]
        if len(items) == before:
            return CommandResult(
                reply=f"🤷 محرکی با کلمهٔ «{word}» پیدا نشد. با «لیست محرک‌ها» ببین.",
                intent="trigger_manage",
            )
        update_feature_settings(config, "triggers", {"items": items})
        await db.commit()
        return CommandResult(
            reply=f"🗑️ **محرک «{word}» حذف شد.** ✅",
            intent="trigger_manage",
            applied=True,
            detail={"removed": before - len(items)},
        )

    if op == "clear":
        count = len(items)
        update_feature_settings(config, "triggers", {"items": []})
        await db.commit()
        return CommandResult(
            reply=f"🧹 **همهٔ محرک‌ها حذف شدند.** ({fa_number(count)} مورد) ✅",
            intent="trigger_manage",
            applied=True,
            detail={"removed": count},
        )

    return CommandResult(reply="🤷 دستور محرک ناشناخته بود.", intent="trigger_manage")


async def _handle_cleanup_word_management(
    db: AsyncSession,
    group: Group,
    cmd: Dict[str, Any],
    context: Optional[Dict[str, Any]],
) -> CommandResult:
    """Add/list/remove words in the group's filter/cleanup list from within Eitaa.

    Operates on the same list as the dashboard curse-words feature and the
    «پاک‌سازی کلمه» command (``word_filters`` with category ``insult`` and action
    ``delete``), so a word added here is auto-filtered and can be cleaned up.
    Only group admins may manage it.
    """

    from app.bot.services import security as security_service
    from app.bot.services.filter_engine import normalize_persian

    op = str((cmd or {}).get("op") or "")
    is_admin = bool((context or {}).get("is_admin"))
    if not is_admin:
        return CommandResult(
            reply="⛔️ فقط مدیران گروه می‌توانند لیست کلمات فیلتر/پاکسازی را مدیریت کنند.",
            intent="cleanup_word_manage",
            applied=False,
        )

    if op == "list":
        filters = await security_service.list_cleanup_words(db, group.id)
        if not filters:
            return CommandResult(
                reply=(
                    "📋 **لیست کلمات فیلتر/پاکسازی خالی است.**\n"
                    "برای اضافه کردن: «کلمه فیلتر <کلمه>» بنویس."
                ),
                intent="cleanup_word_manage",
            )
        lines = ["🚫 **لیست کلمات فیلتر/پاکسازی:**", ""]
        for idx, item in enumerate(filters, start=1):
            state = "✅" if item.is_enabled else "⛔️"
            lines.append(f"{fa_digits(idx)}. {state} {item.pattern}")
        lines.extend(
            [
                "",
                f"📊 مجموع: {fa_number(len(filters))} کلمه",
                "با «پاک‌سازی کلمه» کل تاریخچهٔ گروه برای این کلمات بررسی و حذف می‌شود.",
            ]
        )
        return CommandResult(
            reply="\n".join(lines),
            intent="cleanup_word_manage",
            detail={"count": len(filters)},
        )

    if op == "add":
        word = " ".join(str(cmd.get("word") or "").split()).strip()
        if not word:
            return CommandResult(
                reply="🚫 کلمه خالی است. مثال: «کلمه فیلتر تبلیغات»",
                intent="cleanup_word_manage",
            )
        existing = await security_service.list_cleanup_words(db, group.id)
        seen = {normalize_persian(f.pattern).casefold() for f in existing}
        if normalize_persian(word).casefold() in seen:
            return CommandResult(
                reply=f"♻️ کلمهٔ «{word}» از قبل در لیست وجود دارد.",
                intent="cleanup_word_manage",
            )
        try:
            await security_service.create_filter(
                db,
                group,
                word,
                action="delete",
                pattern_type="phrase" if " " in word else "word",
                category=security_service.CURSE_FILTER_CATEGORY,
                case_insensitive=True,
                persian_normalized=True,
                enabled=True,
                commit=True,
            )
        except ValueError:
            return CommandResult(
                reply="⚠️ این کلمه قابل ثبت نیست (خالی یا خیلی بلند).",
                intent="cleanup_word_manage",
            )
        return CommandResult(
            reply=(
                f"🚫 **کلمهٔ «{word}» به لیست فیلتر/پاکسازی اضافه شد.** ✅\n"
                "این کلمه خودکار فیلتر می‌شود و با «پاک‌سازی کلمه» قابل حذف است."
            ),
            intent="cleanup_word_manage",
            applied=True,
            detail={"word": word},
        )

    if op == "remove":
        word = " ".join(str(cmd.get("word") or "").split()).strip()
        removed = False
        for flt in await security_service.list_cleanup_words(db, group.id):
            if flt.pattern.strip().casefold() == word.casefold():
                await security_service.delete_filter(db, group.id, filter_id=flt.id, commit=True)
                removed = True
                break
        if not removed:
            return CommandResult(
                reply=f"🤷 کلمه‌ای با عنوان «{word}» در لیست فیلتر/پاکسازی پیدا نشد.",
                intent="cleanup_word_manage",
            )
        return CommandResult(
            reply=f"🗑️ **کلمهٔ «{word}» از لیست فیلتر/پاکسازی حذف شد.** ✅",
            intent="cleanup_word_manage",
            applied=True,
        )

    return CommandResult(reply="🤷 دستور کلمات فیلتر ناشناخته بود.", intent="cleanup_word_manage")


# ---------------------------------------------------------------------------
# Main dispatcher
# ---------------------------------------------------------------------------


async def handle_text_command(
    db: AsyncSession,
    group: Optional[Group],
    text: str,
    ollama: OllamaEngine,
    history: Optional[List[Dict[str, str]]] = None,
    reply_to: Optional[str] = None,
    allow_commands: bool = True,
    actor: Optional[Dict[str, Any]] = None,
    context: Optional[Dict[str, Any]] = None,
) -> CommandResult:
    """Interpret ``text`` and either apply a setting or ask Ollama.

    ``allow_commands=False`` forces the AI fallback.  The in-group chatbot uses
    it when command execution is disabled (or when a message is a normal chat
    message) so a quoted sentence can never trigger a management command by
    accident.

    ``actor`` describes the group member who sent the message and ``context``
    carries the triggering message id and quoted-reply information
    (``message_id``, ``reply_to_mid``, ``reply_to_user``).  Management intents
    return executable Eitaa account actions in :attr:`CommandResult.actions`.
    """

    parsed = parse_natural(text, chat_id=group.telegram_id if group else None)
    intent = parsed.intent if allow_commands else "unknown"
    clean_reply_to = (reply_to or "").strip() or None

    # Herby protects her creator: an insult aimed at «حسین چمن» always gets a
    # firm, deterministic Persian defence, whatever else the message contains.
    guard = creator_guard_reply(text)
    if guard is not None:
        return CommandResult(
            reply=guard,
            intent="creator_guard",
            detail={"creator_guard": True},
        )

    if intent == "help":
        # Show only the commands the group's subscription actually includes, so
        # a bronze group never sees silver/gold-only features in its command
        # list («لیست دستورات هر گپ بسته به اشتراک»).
        if group is not None and db is not None:
            try:
                from app.bot.services import subscriptions as subscriptions_service

                cfg = await _get_or_create_config(db, group)
                features = subscriptions_service.group_features(
                    subscriptions_service.group_plan_code(cfg)
                )
                return CommandResult(
                    reply=plan_help_text(features), intent=intent, applied=False
                )
            except Exception:  # pragma: no cover - help must never crash chat
                pass
        return CommandResult(reply=HELP_TEXT, intent=intent, applied=False)

    # --- Fun & status commands work even without a selected group ---------
    actor_id = _actor_user_id(actor)
    has_group_db = group is not None and db is not None

    # In-chat «محرک» trigger management (admin-only).  Parsed directly from the
    # text (like personality) and handled BEFORE any trigger word fires, so an
    # admin writing «محرک X = Y» is not intercepted by an existing trigger.
    if has_group_db:
        try:
            from app.bot.services import triggers as triggers_service

            _trig_mgmt = triggers_service.parse_trigger_command(text)
        except Exception:  # pragma: no cover - parsing must never crash chat
            _trig_mgmt = None
        if _trig_mgmt is not None:
            return await _handle_trigger_management(db, group, _trig_mgmt, context)

    # In-chat filter/cleanup word management (admin-only).  Same early-block
    # pattern; these words feed auto-filtering and «پاک‌سازی کلمه».
    if has_group_db:
        try:
            from app.bot.services import security as security_service

            _flt_mgmt = security_service.parse_cleanup_word_command(text)
        except Exception:  # pragma: no cover - parsing must never crash chat
            _flt_mgmt = None
        if _flt_mgmt is not None:
            return await _handle_cleanup_word_management(db, group, _flt_mgmt, context)

    # «محرک» triggers (Section 4.4): a word in the message fires a bound
    # capability regardless of whether the text is a command.  It is a separate
    # feature and is not gated by the per-command-group switches.
    if has_group_db:
        try:
            from app.bot.services.feature_settings import get_feature_settings
            from app.bot.services import triggers as triggers_service

            _trig_conf = await _get_or_create_config(db, group)
            _trig_item = triggers_service.match_trigger(
                get_feature_settings(_trig_conf, "triggers"), text
            )
        except Exception:  # pragma: no cover - a trigger must never crash chat
            _trig_item = None
        if _trig_item is not None:
            _reply = str(_trig_item.get("text") or "").strip()
            if _trig_item.get("action") == "mention":
                _handle = ""
                if isinstance(actor, dict):
                    _handle = str(actor.get("username") or "").strip().lstrip("@")
                if _handle:
                    _reply = (_reply + f"\n@{_handle}") if _reply else f"@{_handle}"
            if not _reply:
                _reply = "✅"
            return CommandResult(
                reply=_reply,
                intent="trigger",
                applied=True,
                detail={
                    "trigger": _trig_item.get("word"),
                    "action": _trig_item.get("action"),
                },
            )

    # Personality written by the owner via chat (Section 4.3): a management-level
    # action, so only group admins may change it.
    if has_group_db:
        try:
            from app.bot.services.personality import (
                parse_personality_command,
                preset_labels,
            )

            _pers_change = parse_personality_command(text)
        except Exception:  # pragma: no cover - parsing must never crash chat
            _pers_change = None
        if _pers_change is not None:
            if isinstance(context, dict) and context.get("is_admin") is False:
                return CommandResult(
                    reply="⛔️ فقط مدیران گروه می‌توانند شخصیت هربی را تغییر دهند.",
                    intent="set_personality",
                    applied=False,
                )
            from app.bot.services.feature_settings import update_feature_settings

            _pers_conf = await _get_or_create_config(db, group)
            update_feature_settings(_pers_conf, "personality", _pers_change)
            await db.commit()
            _pers_reply = "🎭 شخصیت هربی به‌روزرسانی شد."
            if _pers_change.get("preset"):
                _label = preset_labels().get(str(_pers_change["preset"]), "")
                if _label:
                    _pers_reply += f"\nحالت: {_label}"
            if _pers_change.get("custom_text"):
                _pers_reply += f"\nمتن: {str(_pers_change['custom_text'])[:200]}"
            return CommandResult(
                reply=_pers_reply,
                intent="set_personality",
                applied=True,
                detail={"personality": _pers_change},
            )

    # Per-group command switches (item 9): a closed master switch stops every
    # command group, and a closed group switch stops only its own commands.  Help
    # and ordinary AI chat are never gated (``command_group_for_intent`` returns
    # ``None`` for them).
    if has_group_db and allow_commands:
        _cmd_group = command_group_for_intent(intent)
        if _cmd_group is not None:
            from app.bot.services.feature_settings import get_feature_settings

            _cmd_conf = await _get_or_create_config(db, group)
            _cmd_settings = get_feature_settings(_cmd_conf, "commands")
            _master_on = bool(_cmd_settings.get("enabled", True))
            if not _master_on or not bool(_cmd_settings.get(_cmd_group, True)):
                _scope = "همهٔ دستورها" if not _master_on else "این دستهٔ دستورها"
                return CommandResult(
                    reply=(
                        f"⛔️ {_scope} برای این گروه در داشبورد هربی بسته شده است. "
                        "برای فعال‌سازی، مدیر گروه باید در داشبورد هربی › صفحهٔ همین "
                        "گروه › «کنترل دستورهای گروه» آن را روشن کند."
                    ),
                    intent=intent,
                    applied=False,
                    detail={"command_group_locked": _cmd_group, "master": _master_on},
                )

    # Herby self-protection: when on (default), refuse any command that would
    # harm Herby's own account (kick / ban / mute / demote), whether the target
    # is named in the text or is the message being replied to.
    if has_group_db and intent in _SELF_HARM_INTENTS:
        config = await _get_or_create_config(db, group)
        ai_conf = config.ai_config if isinstance(config.ai_config, dict) else {}
        if bool(ai_conf.get("self_protect", True)):
            target = _resolve_target(parsed, context)
            replies_to_bot = bool(
                isinstance(context, dict) and context.get("reply_to_is_bot")
            )
            if (target and _looks_like_herby(target)) or (
                not target and replies_to_bot
            ):
                return CommandResult(
                    reply=_SELF_PROTECT_REPLY,
                    intent=intent,
                    applied=False,
                    detail={"self_protect": True, "target": target},
                )

    if intent == "fun_joke":
        if has_group_db:
            try:
                from app.bot.services import entertainment as ent_service

                cfg = await _get_or_create_config(db, group)
                reply = await ent_service.get_joke(
                    db, group, cfg, user_id=actor_id
                )
                await db.commit()
                return CommandResult(reply=reply, intent=intent)
            except Exception as exc:
                from app.bot.services.entertainment import EntertainmentError

                if isinstance(exc, EntertainmentError):
                    return CommandResult(reply=str(exc), intent=intent)
                logger.debug("DB joke fallback: %s", exc)
        return CommandResult(reply=fun_service.get_joke(), intent=intent)
    if intent == "fun_fact":
        if has_group_db:
            try:
                from app.bot.services import entertainment as ent_service

                cfg = await _get_or_create_config(db, group)
                reply = await ent_service.get_fact(
                    db, group, cfg, user_id=actor_id
                )
                await db.commit()
                return CommandResult(reply=reply, intent=intent)
            except Exception as exc:
                from app.bot.services.entertainment import EntertainmentError

                if isinstance(exc, EntertainmentError):
                    return CommandResult(reply=str(exc), intent=intent)
                logger.debug("DB fact fallback: %s", exc)
        return CommandResult(reply=fun_service.get_fact(), intent=intent)
    if intent == "fun_hafez":
        if has_group_db:
            try:
                from app.bot.services import entertainment as ent_service

                cfg = await _get_or_create_config(db, group)
                reply = await ent_service.get_hafez(
                    db, group, cfg, user_id=actor_id
                )
                await db.commit()
                return CommandResult(reply=reply, intent=intent)
            except Exception as exc:
                from app.bot.services.entertainment import EntertainmentError

                if isinstance(exc, EntertainmentError):
                    return CommandResult(reply=str(exc), intent=intent)
                logger.debug("DB hafez fallback: %s", exc)
        return CommandResult(reply=fun_service.get_hafez(), intent=intent)
    if intent == "fun_quote":
        if has_group_db:
            try:
                from app.bot.services import entertainment as ent_service

                cfg = await _get_or_create_config(db, group)
                reply = await ent_service.get_quote(
                    db, group, cfg, user_id=actor_id
                )
                await db.commit()
                return CommandResult(reply=reply, intent=intent)
            except Exception as exc:
                from app.bot.services.entertainment import EntertainmentError

                if isinstance(exc, EntertainmentError):
                    return CommandResult(reply=str(exc), intent=intent)
                logger.debug("DB quote fallback: %s", exc)
        return CommandResult(reply=fun_service.get_daily_quote(), intent=intent)
    if intent == "fun_quran":
        if not has_group_db:
            return CommandResult(
                reply="📖 آیه قرآن فقط داخل یک گروه فعال قابل ارائه است.",
                intent=intent,
            )
        try:
            from app.bot.services import entertainment as ent_service

            cfg = await _get_or_create_config(db, group)
            reply = await ent_service.get_quran(db, group, cfg, user_id=actor_id)
            await db.commit()
            return CommandResult(reply=reply, intent=intent)
        except Exception as exc:
            return CommandResult(reply=str(exc), intent=intent)
    if intent == "fun_weather":
        city = (parsed.text_arg or "").strip()
        if has_group_db:
            try:
                from app.bot.services import web_services
                from app.bot.services.feature_settings import get_feature_settings

                cfg = await _get_or_create_config(db, group)
                if not city:
                    city = str(
                        (get_feature_settings(cfg, "weather") or {}).get("default_city")
                        or "تهران"
                    )
                data = await web_services.get_weather_data(
                    db, city, group=group, config=cfg, commit=True
                )
                return CommandResult(
                    reply=web_services.format_weather_reply(data),
                    intent=intent,
                    detail={
                        "provider": data.get("provider"),
                        "stale": data.get("stale"),
                        "ok": data.get("ok"),
                    },
                )
            except Exception as exc:
                logger.debug("DB weather fallback: %s", exc)
        return CommandResult(
            reply=await fun_service.get_weather(parsed.text_arg or ""), intent=intent
        )
    if intent == "fun_math":
        return CommandResult(
            reply=fun_service.get_math(parsed.text_arg or ""), intent=intent
        )
    if intent in {"fun_currency", "fun_bourse", "economy_rates"}:
        if has_group_db:
            try:
                from app.bot.services import economy as economy_service

                cfg = await _get_or_create_config(db, group)
                if intent == "fun_bourse":
                    category = "bourse"
                elif intent == "economy_rates":
                    category = economy_service.normalize_category(parsed.text_arg)
                elif intent == "fun_currency":
                    raw_low = (text or "").casefold()
                    if "طلا" in raw_low or "سکه" in raw_low:
                        category = economy_service.normalize_category(
                            "coin" if "سکه" in raw_low and "طلا" not in raw_low else "gold"
                        )
                    elif "بورس" in raw_low:
                        category = "bourse"
                    else:
                        category = "currency"
                else:
                    category = "all"
                data = await economy_service.get_economy_rates(
                    db, category=category, group=group, config=cfg, commit=True
                )
                return CommandResult(
                    reply=economy_service.format_economy_reply(data),
                    intent=intent,
                    applied=bool(data.get("ok")),
                    detail={
                        "provider": data.get("provider"),
                        "stale": data.get("stale"),
                        "ok": data.get("ok"),
                        "category": category,
                    },
                )
            except Exception as exc:
                logger.debug("DB economy fallback: %s", exc)
        if intent == "fun_bourse":
            return CommandResult(reply=await fun_service.get_bourse(), intent=intent)
        if intent == "economy_rates":
            return CommandResult(
                reply="💱 سرویس نرخ‌ها در این حالت بدون گروه/پایگاه‌داده در دسترس نیست.",
                intent=intent,
            )
        return CommandResult(reply=await fun_service.get_currency(), intent=intent)
    if intent == "fun_news":
        if has_group_db:
            try:
                from app.bot.services import web_services

                cfg = await _get_or_create_config(db, group)
                data = await web_services.get_news_items(
                    db,
                    query=(parsed.text_arg or "").strip(),
                    group=group,
                    config=cfg,
                    commit=True,
                )
                return CommandResult(
                    reply=web_services.format_news_reply(data),
                    intent=intent,
                    detail={
                        "provider": data.get("provider"),
                        "stale": data.get("stale"),
                        "ok": data.get("ok"),
                    },
                )
            except Exception as exc:
                logger.debug("DB news fallback: %s", exc)
        return CommandResult(reply=await fun_service.get_news(), intent=intent)
    if intent == "reload":
        health = await ollama.health()
        if not health.get("enabled"):
            ai_state = "⛔️ غیرفعال"
        elif health.get("available"):
            ai_state = "✅ متصل و آماده"
        elif health.get("reachable"):
            ai_state = "⚠️ مدل در دسترس نیست"
        else:
            ai_state = "⚠️ سرویس هوش مصنوعی در دسترس نیست"
        reply = (
            "🔄 **هربی به‌روز و آماده است!** 🌿\n"
            f"🤖 وضعیت هوش مصنوعی: {ai_state}\n"
            f"🧠 مدل: `{health.get('model', settings.OLLAMA_MODEL)}`\n"
            f"🕒 زمان بررسی: {_format_dt(_now())}"
        )
        return CommandResult(reply=reply, intent=intent, detail=health)

    if intent == "calendar_today":
        try:
            from app.bot.services import calendar_service

            tz = "Asia/Tehran"
            if has_group_db:
                from app.bot.services.analytics import analytics_timezone

                cfg = await _get_or_create_config(db, group)
                tz = analytics_timezone(cfg)
            return CommandResult(
                reply=calendar_service.format_calendar_reply(tz),
                intent=intent,
                detail={"timezone": tz},
            )
        except Exception as exc:
            return CommandResult(
                reply=f"📅 نمایش تقویم ممکن نشد: {exc}", intent=intent
            )
    if intent == "date_convert":
        try:
            from app.bot.services import calendar_service

            reply = calendar_service.format_date_conversion(
                parsed.text_arg or "", source=parsed.action or "auto"
            )
            return CommandResult(reply=reply, intent=intent)
        except Exception as exc:
            return CommandResult(
                reply=f"📅 تبدیل تاریخ ممکن نشد: {exc}", intent=intent
            )

    if intent == "fun_image" and not has_group_db:
        # Without a selected group (e.g. a dashboard quick-chat) there is no
        # per-group plan to gate on: use the isolated image service directly and
        # let the global IMAGE_GENERATION_ENABLED / NVIDIA_* settings decide.
        from app.bot.services import image_gen as image_service

        prompt = (parsed.text_arg or clean_reply_to or "").strip()
        if not prompt:
            return CommandResult(reply=image_service.IMAGE_USAGE, intent=intent)
        outcome = await image_service.generate_image_for_command(prompt, gateway=ollama)
        action = outcome.action
        return CommandResult(
            reply=outcome.caption,
            intent=intent,
            applied=bool(outcome.ok),
            actions=[action] if action else [],
            detail={"ok": bool(outcome.ok), **(outcome.detail or {})},
        )

    if group is None:
        reply = await _ai_reply(
            ollama, None, text, history, reply_to=clean_reply_to
        )
        return CommandResult(
            reply=reply,
            intent="chat",
            detail={"reply_to_used": bool(clean_reply_to)},
        )

    config = await _get_or_create_config(db, group)

    # --- Group games (silver/gold plans only) -----------------------------
    if allow_commands:
        game_reply = games_service.play(text)
        if game_reply is not None:
            from app.bot.services import subscriptions as subscriptions_service

            if subscriptions_service.group_feature(config, "games"):
                return CommandResult(reply=game_reply, intent="fun_game")
            return CommandResult(
                reply=(
                    "🔒 بازی‌های گروهی (تاس، شیر یا خط، سنگ‑کاغذ‑قیچی، معما و …) "
                    "در پلن نقره‌ای و طلایی فعال است."
                ),
                intent="fun_game_locked",
                detail={"locked": "games"},
            )

    # --- Curse-word cleanup (dashboard-managed list) ----------------------
    if intent == "cleanup_curse_words":
        from app.bot.services import security as security_service

        if _is_denied_admin(context):
            return CommandResult(
                reply="⛔️ فقط مدیران گروه اجازه پاک‌سازی پیام‌ها را دارند.",
                intent=intent,
                detail={"error": "permission_denied"},
            )
        bridge_context = bool(isinstance(context, dict) and context.get("bridge"))
        filters = await security_service.get_curse_filters(db, group.id)
        action = security_service.curse_word_action(filters)
        filters_count = len(filters)
        words_count = len(action.get("words") or [])
        if not filters or not words_count:
            return CommandResult(
                reply=(
                    "⚠️ **لیست کلمات زشت خالی است.**\n"
                    "ابتدا از داشبورد هربی، بخش «کلمات زشت / فحش‌ها» کلمات را اضافه کن، "
                    "سپس دوباره «پاک‌سازی کلمه» را بفرست."
                ),
                intent=intent,
                applied=False,
                detail={
                    "status": "no_filters",
                    "filters_count": filters_count,
                    "words_count": words_count,
                },
            )
        if bridge_context:
            # The signed-in bridge executes this action synchronously, scans the
            # entire chat and reports the confirmed deleted count in its reply.
            return CommandResult(
                reply="",
                intent=intent,
                applied=True,
                detail={
                    "status": "bridge_action",
                    "action": "cleanup_curse_words",
                    "full_history": True,
                    "filters_count": filters_count,
                    "words_count": words_count,
                },
                actions=[action],
            )
        try:
            report = await security_service.cleanup_curse_messages(
                db,
                group,
                actor_user_id=actor_id,
                commit=True,
            )
        except Exception as exc:
            return CommandResult(
                reply=f"🧹 پاک‌سازی کلمات ناموفق بود: {exc}",
                intent=intent,
                detail={"error": str(exc)},
            )
        detail = dict(report.detail or {})
        if report.status == "no_filters":
            return CommandResult(
                reply=(
                    "⚠️ **لیست کلمات زشت خالی است.**\n"
                    "ابتدا از داشبورد هربی، بخش «کلمات زشت / فحش‌ها» کلمات را اضافه کن، "
                    "سپس دوباره «پاک‌سازی کلمه» را بفرست."
                ),
                intent=intent,
                applied=False,
                detail={"report_id": report.id, "status": report.status, **detail},
            )
        if report.status == "pending_bridge":
            return CommandResult(
                reply=(
                    "🧹 **پاک‌سازی کلمه در صف پل ایتا قرار گرفت.**\n"
                    f"تعداد کلمات فعال: {fa_digits(filters_count)} | "
                    f"تعداد پیام‌های اخیر نمایه‌شده: {fa_digits(int(detail.get('indexed_count') or 0))}\n"
                    "پل ایتا کل تاریخچه گروه را از ابتدا بررسی می‌کند و همه پیام‌های حاوی "
                    "کلمات زشت را حذف می‌کند؛ تعداد حذف‌شده پس از نتیجه موفق پل اعلام می‌شود.\n"
                    "⚠️ صف به‌معنای حذف قطعی نیست؛ اگر پل فعال نباشد حذفی انجام نمی‌شود."
                ),
                intent=intent,
                applied=True,
                detail={"report_id": report.id, "status": report.status, **detail},
            )
        return CommandResult(
            reply=(
                "🧹 **پاک‌سازی کلمه ناموفق بود.**\n"
                f"وضعیت: {report.status}\n"
                "صف پل ایتا در دسترس نبود یا نوشتن در صف ناموفق بود."
            ),
            intent=intent,
            applied=False,
            detail={"report_id": report.id, "status": report.status, **detail},
        )

    # --- Part 01-10 extended service commands ----------------------------
    if intent in {
        "translate_text", "web_search", "ai_poem", "fun_image",
        "content_history", "analytics_report", "member_report",
        "saved_reports_list", "saved_report_save", "saved_report_select",
        "saved_report_delete", "cleanup_messages", "violation_history",
        "rules_history", "schedule_action", "schedule_list", "schedule_cancel",
    }:
        extended_result = await _dispatch_extended_command(
            db,
            group,
            config,
            parsed,
            ollama=ollama,
            text=text,
            clean_reply_to=clean_reply_to,
            actor=actor,
            actor_id=actor_id,
            context=context,
        )
        if extended_result is not None:
            return extended_result

    # --- Locks -----------------------------------------------------------
    if intent.startswith("lock_") or intent.startswith("unlock_"):
        unlock = intent.startswith("unlock_")
        full = intent.endswith("_all")
        if full:
            keys = list(LOCK_KEYS)
        else:
            key = parsed.content_type or intent.split("_", 1)[1]
            keys = [key] if key else []
        if not keys:
            return CommandResult(
                reply=(
                    "🤔 **نوع قفل را متوجه نشدم.**\n"
                    "مثلاً بگو: «قفل گروه»، «قفل لینک» یا «قفل عکس». 🔐"
                ),
                intent=intent,
            )

        locks = apply_group_lock_state(
            config.locks, keys, not unlock, full=full
        )
        config.locks = locks
        await db.commit()

        profile = group_profile_from_locks(locks) if full else None
        action: Dict[str, Any] = {"action": "sync_locks", "locks": locks}
        if profile:
            action["profile"] = profile

        emoji = "🔓" if unlock else "🔐"
        if full:
            if unlock:
                open_labels = "، ".join(
                    {
                        "send_messages": "ارسال پیام",
                        "send_forwarded_messages": "فوروارد",
                        "send_media": "رسانه",
                        "send_stickers": "استیکر و گیف",
                    }.get(flag, flag)
                    for flag in GROUP_MEMBER_RIGHTS
                    if flag not in GROUP_OPEN_BANNED_RIGHTS
                )
                reply = (
                    f"{emoji} **گروه باز شد.**\n\n"
                    f"✅ دقیقاً ۴ مجوز برای اعضای عادی باز شد: {open_labels}.\n"
                    "🔒 افزودن کاربران، مشاهده اعضا و درج لینک بسته ماند.\n\n"
                    "⚙️ این تغییر از طریق حساب ایتای شما روی تنظیمات واقعی گروه اعمال می‌شود. 🙏"
                )
            else:
                reply = (
                    f"{emoji} **گروه کاملاً قفل شد.**\n\n"
                    "🔒 هر ۷ مجوز اعضای عادی بسته شد: ارسال پیام، ارسال پیام فوروارد شده، "
                    "ارسال رسانه، ارسال استیکر و گیف، افزودن کاربران، مشاهده اعضا و درج لینک.\n\n"
                    "⚙️ این تغییر از طریق حساب ایتای شما روی تنظیمات واقعی گروه اعمال می‌شود. 🙏"
                )
        else:
            state = "باز شد" if unlock else "قفل شد"
            changed = "، ".join(lock_label(key) for key in keys)
            reply = (
                f"{emoji} **{changed} {state}.**\n\n"
                f"📋 **وضعیت فعلی قفل‌ها:**\n{_locks_summary(locks)}\n\n"
                "⚙️ این تغییر از طریق حساب ایتای شما روی گروه اعمال می‌شود. "
                "قفل‌های لینک، عکس، رسانه، ویدیو، ویس، موزیک، فایل، استیکر، گیف، فوروارد، "
                "نظرسنجی، بازی، دکمه شیشه‌ای و متن مستقیماً در ایتا اعمال می‌شوند و "
                "بقیه قفل‌ها در هربی ثبت می‌شوند. 🙏"
            )
        detail: Dict[str, Any] = {
            "locks": locks,
            "keys": keys,
            "enabled": not unlock,
            "full_group": full,
            "queued": True,
            "action": "sync_locks",
        }
        if profile:
            detail["profile"] = profile
        return CommandResult(
            reply=reply,
            intent=intent,
            applied=True,
            detail=detail,
            actions=[action],
        )

    # --- 24h stats -------------------------------------------------------
    if intent == "group_stats":
        reply, detail = await _build_stats(db, group, config)
        return CommandResult(reply=reply, intent=intent, applied=False, detail=detail)

    # --- Rename the actual Eitaa group/channel ---------------------------
    if intent == "rename_group":
        from app.bot.services.fonts import apply_font, supported_font_names

        raw_title = " ".join((parsed.text_arg or "").split()).strip().strip("«»\"'“”`")
        font_name = parsed.font
        if not raw_title and font_name and group is not None:
            # Font-only request such as «اسم گپ رو با فونت بولد بساز»:
            # restyle the current title with the requested Unicode font.
            raw_title = " ".join((group.title or "").split()).strip()
        if not raw_title:
            return CommandResult(
                reply=(
                    "✏️ **اسم جدید گروه یا کانال را بگو.**\n"
                    "مثلاً: «اسم گروه رو به Havadaran Manchester United تغییر بده» یا "
                    "«اسم گروه رو از Marvel Group تغییر بده به Havadaran Manchester United»."
                ),
                intent=intent,
                applied=False,
                detail={"needs_title": True, "font": font_name},
            )
        new_title = raw_title
        font_result: Optional[Dict[str, Any]] = None
        if font_name:
            font_result = apply_font(raw_title, font_name)
            if not font_result.get("ok"):
                return CommandResult(
                    reply="🎨 **اعمال فونت ممکن نشد.**\n"
                    + str(font_result.get("message") or "فونت نامعتبر است."),
                    intent=intent,
                    applied=False,
                    detail={
                        "error": font_result.get("error"),
                        "font": font_result.get("font"),
                        "supported_fonts": supported_font_names(),
                    },
                )
            new_title = str(font_result.get("text") or raw_title)
        if len(new_title) > 128:
            return CommandResult(
                reply="✏️ اسم جدید بیش از ۱۲۸ کاراکتر است؛ یک اسم کوتاه‌تر بفرست. 🙏",
                intent=intent,
                applied=False,
            )
        old_title = group.title
        group.title = new_title
        await db.commit()
        action = {"action": "edit_title", "title": new_title}
        reply = (
            f"✏️ **نام گروه تغییر کرد.** ✅\n"
            f"از «{old_title}» به «{new_title}»\n\n"
            "⚙️ این تغییر از طریق حساب ایتای شما روی عنوان واقعی گروه/کانال اعمال می‌شود. 🙏"
        )
        if font_result is not None and font_result.get("partial"):
            reply += (
                "\n\n🎨 فونت یونیکد روی حروف لاتین/اعداد اعمال شد؛ حروف فارسی در ایتا "
                "فونت جداگانه ندارند و بدون تغییر ماندند."
            )
        detail: Dict[str, Any] = {
            "queued": True,
            "action": "edit_title",
            "old_title": old_title,
            "new_title": new_title,
        }
        if font_result is not None:
            detail.update(
                {
                    "font": font_result.get("font"),
                    "font_converted": font_result.get("converted"),
                    "font_partial": font_result.get("partial"),
                    "font_unsupported_chars": font_result.get("unsupported_chars"),
                }
            )
        return CommandResult(
            reply=reply,
            intent=intent,
            applied=True,
            detail=detail,
            actions=[action],
        )

    # --- Rules / invite / welcome ---------------------------------------
    if intent == "set_rules":
        if not parsed.text_arg:
            return CommandResult(
                reply="📜 متن قوانین را بعد از «تنظیم قوانین :» بنویس. 🙏",
                intent=intent,
            )
        if isinstance(context, dict) and "is_admin" in context and not context.get("is_admin"):
            return CommandResult(
                reply="⛔️ فقط مدیران گروه اجازه ذخیره یا تغییر قوانین را دارند.",
                intent=intent,
                applied=False,
                detail={"error": "permission_denied"},
            )
        actor_id = str((actor or {}).get("user_id") or "group_command")
        saved = await rules_service.save_rule(
            db,
            group,
            parsed.text_arg,
            actor=actor_id,
            config=config,
            source="group_command",
            commit=True,
        )
        if not saved.get("ok"):
            return CommandResult(
                reply="⚠️ ذخیره قوانین ناموفق بود. دوباره تلاش کن. 🙏",
                intent=intent,
                detail={"error": saved.get("error")},
            )
        sent = await rules_service.send_rules(
            db,
            group,
            actor=actor_id,
            resend=False,
            config=config,
            source="group_command",
            commit=True,
        )
        queued = int(sent.get("queued") or 0)
        failed = int(sent.get("failed") or 0)
        parts_count = len(sent.get("parts") or [])
        if queued > 0:
            delivery_line = (
                f"📨 قوانین در {queued} پیام معمولیِ جداگانه در صف پل ایتا قرار گرفت "
                f"({parts_count} بخش). تحویل فقط پس از ثبت نتیجه موفق پل تأیید می‌شود."
            )
        else:
            delivery_line = (
                "⚠️ ذخیره شد، اما قرار دادن قوانین در صف ارسال پل ناموفق بود "
                f"(ناموفق: {failed}). از داشبورد دوباره ارسال کن."
            )
        return CommandResult(
            reply=(
                "📜 **قوانین گروه ذخیره شد.** ✅\n"
                f"{delivery_line}\n"
                "توضیحات/بیوی گروه (about) تغییر نکرد و پیام سنجاق هم نشد."
            ),
            intent=intent,
            applied=True,
            detail={
                "version": (saved.get("rule") or {}).get("version"),
                "queued": queued,
                "failed": failed,
                "parts": parts_count,
                "delivery_verified": False,
                "bio_modified": False,
                "auto_pinned": False,
            },
        )

    if intent == "show_rules":
        snapshot = await rules_service.get_rule(db, group, config)
        rules = snapshot.get("content") or (
            "قوانین گروه هنوز ثبت نشده است. 📝\n"
            "از داشبورد یا با دستور «تنظیم قوانین : …» آن را وارد کن."
        )
        return CommandResult(
            reply=f"📜 **قوانین گروه «{group.title}»**\n\n{rules}",
            intent=intent,
            detail={
                "version": snapshot.get("version"),
                "status": snapshot.get("status"),
                "source": snapshot.get("source"),
                "message_id": snapshot.get("message_id"),
            },
        )

    # --- Filters / admins / specials ----------------------
    if intent == "add_filter":
        pattern = (parsed.text_arg or "").strip()
        if not pattern:
            return CommandResult(
                reply="🚫 کلمه یا عبارت موردنظر را بعد از «فیلتر کردن» بنویس. مثال: «فیلتر کردن تبلیغات»",
                intent=intent,
            )
        existing = (
            await db.execute(select(WordFilter).where(WordFilter.group_id == group.id))
        ).scalars().all()
        duplicate = next(
            (item for item in existing if item.pattern.strip().casefold() == pattern.casefold()),
            None,
        )
        if duplicate:
            return CommandResult(
                reply=f"♻️ فیلتر «{pattern}» از قبل در لیست وجود دارد. ✅",
                intent=intent,
            )
        flt = WordFilter(
            group_id=group.id,
            pattern=pattern,
            pattern_type="phrase" if " " in pattern else "word",
            action="warn",
            case_insensitive=True,
            persian_normalized=True,
            is_enabled=True,
        )
        db.add(flt)
        await db.commit()
        return CommandResult(
            reply=(
                f"🚫 **فیلتر «{pattern}» اضافه شد.** ✅\n"
                "اقدام پیش‌فرض: ⚠️ هشدار. در داشبورد می‌توانی نوع و اقدامش را عوض کنی."
            ),
            intent=intent,
            applied=True,
            detail={"pattern": pattern},
        )

    if intent == "remove_filter":
        pattern = (parsed.text_arg or "").strip()
        filters = (
            await db.execute(select(WordFilter).where(WordFilter.group_id == group.id))
        ).scalars().all()
        matched = [
            item for item in filters if item.pattern.strip().casefold() == pattern.casefold()
        ]
        if not matched:
            return CommandResult(
                reply=f"🤷 فیلتری با عنوان «{pattern}» پیدا نشد.\nبا «لیست فیلتر» فیلترها را ببین. 📋",
                intent=intent,
            )
        for item in matched:
            await db.delete(item)
        await db.commit()
        return CommandResult(
            reply=f"🗑️ **فیلتر «{pattern}» حذف شد.** ✅",
            intent=intent,
            applied=True,
            detail={"removed": len(matched)},
        )

    if intent == "list_filters":
        filters = (
            await db.execute(
                select(WordFilter)
                .where(WordFilter.group_id == group.id)
                .order_by(WordFilter.created_at.asc())
            )
        ).scalars().all()
        if not filters:
            return CommandResult(
                reply="📋 **لیست فیلترها خالی است.**\nبا «فیلتر کردن کلمه» اولین فیلتر را اضافه کن. 🚫",
                intent=intent,
                detail={"filters": []},
            )
        action_emoji = {"warn": "⚠️", "delete": "🗑️", "mute": "🔇"}
        lines = ["🚫 **لیست فیلترهای کلمات:**", ""]
        for idx, item in enumerate(filters, start=1):
            emoji = action_emoji.get(item.action, "🔹")
            enabled = "✅" if item.is_enabled else "⛔️"
            lines.append(
                f"{fa_digits(idx)}. {enabled} **{item.pattern}** — {emoji} {item.action}"
            )
        lines.extend(["", f"📊 مجموع: {fa_number(len(filters))} فیلتر"])
        return CommandResult(
            reply="\n".join(lines),
            intent=intent,
            detail={"filters": [item.pattern for item in filters]},
        )

    if intent == "clear_filters":
        filters = (
            await db.execute(select(WordFilter).where(WordFilter.group_id == group.id))
        ).scalars().all()
        count = len(filters)
        for item in filters:
            await db.delete(item)
        await db.commit()
        return CommandResult(
            reply=f"🧹 **همه فیلترها پاک شدند.** ({fa_number(count)} مورد) ✅",
            intent=intent,
            applied=True,
            detail={"removed": count},
        )

    # --- Admins / special users ------------------------------------------
    if intent == "list_admins":
        rows = (
            await db.execute(
                select(Member).where(
                    Member.group_id == group.id, Member.herby_role.in_(_ADMIN_ROLES)
                )
            )
        ).scalars().all()
        header = "👑 **لیست مدیران گروه:**\n"
        if not rows:
            body = (
                "هنوز مدیری ثبت نشده است. 🤷\n"
                "با «افزودن مدیر @user» اضافه‌اش کن یا بگذار پل لیست مدیران گروه را بخواند."
            )
        else:
            body = "\n".join(
                f"{fa_digits(idx)}. 👤 {_display_member(row)} — `{row.herby_role}`"
                for idx, row in enumerate(rows, start=1)
            )
        return CommandResult(
            reply=(
                f"{header}{body}\n\n"
                "ℹ️ این فهرست با لیست مدیران اصلی گروه در ایتا همگام می‌شود؛ وقتی ربات "
                "مدیر گروه باشد و پل از اطلاعات گپ لیست مدیران را بخواند، دقیقاً با "
                "لیست اصلی گپ یکی می‌شود."
            ),
            intent=intent,
            detail={"admins": [row.user_id for row in rows]},
        )

    if intent == "add_admin":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("مدیر")
        member = await _get_or_create_member(db, group.id, target)
        member.herby_role = "ADMIN"
        await db.commit()
        action = {"action": "set_admin", "user_id": member.user_id}
        return CommandResult(
            reply=(
                f"👑 **{_display_member(member)} به‌عنوان مدیر ثبت شد.** ✅\n"
                f"{_BRIDGE_NOTE} 🙏"
            ),
            intent=intent,
            applied=True,
            detail={
                "target_user": member.user_id,
                "queued": True,
                "action": "set_admin",
            },
            actions=[action],
        )

    if intent == "remove_admin":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("مدیر")
        result = await db.execute(
            select(Member).where(
                Member.group_id == group.id, Member.user_id == target
            )
        )
        member = result.scalar_one_or_none()
        if member is None or member.herby_role not in _ADMIN_ROLES:
            return CommandResult(
                reply=f"🤷 «{target}» در لیست مدیران هربی نبود.",
                intent=intent,
            )
        member.herby_role = "REGULAR_MEMBER"
        await db.commit()
        action = {"action": "remove_admin", "user_id": member.user_id}
        return CommandResult(
            reply=(
                f"✅ **{_display_member(member)} از لیست مدیران هربی کنار گذاشته شد.**\n"
                f"{_BRIDGE_NOTE} 🙏"
            ),
            intent=intent,
            applied=True,
            detail={
                "target_user": member.user_id,
                "queued": True,
                "action": "remove_admin",
            },
            actions=[action],
        )

    if intent == "list_specials":
        rows = (
            await db.execute(
                select(Member).where(
                    Member.group_id == group.id,
                    Member.herby_role == _SPECIAL_ROLE,
                )
            )
        ).scalars().all()
        if not rows:
            reply = (
                "⭐️ **لیست کاربران ویژه خالی است.**\n"
                "با «افزودن ویژه @user» اضافه‌اش کن."
            )
        else:
            lines = ["⭐️ **لیست کاربران ویژه هربی:**", ""]
            lines.extend(
                f"{fa_digits(idx)}. 🌟 {_display_member(row)}"
                for idx, row in enumerate(rows, start=1)
            )
            reply = "\n".join(lines)
        return CommandResult(
            reply=reply,
            intent=intent,
            detail={"specials": [row.user_id for row in rows]},
        )

    if intent == "add_special":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("کاربر ویژه")
        member = await _get_or_create_member(db, group.id, target)
        member.herby_role = _SPECIAL_ROLE
        await db.commit()
        return CommandResult(
            reply=f"⭐️ **{_display_member(member)} به‌عنوان کاربر ویژه ثبت شد.** ✅",
            intent=intent,
            applied=True,
            detail={"target_user": member.user_id},
        )

    if intent == "remove_special":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("کاربر ویژه")
        result = await db.execute(
            select(Member).where(
                Member.group_id == group.id, Member.user_id == target
            )
        )
        member = result.scalar_one_or_none()
        if member is None or member.herby_role != _SPECIAL_ROLE:
            return CommandResult(
                reply=f"🤷 «{target}» در لیست کاربران ویژه نبود.",
                intent=intent,
            )
        member.herby_role = "REGULAR_MEMBER"
        await db.commit()
        return CommandResult(
            reply=f"✅ **{_display_member(member)} از لیست کاربران ویژه حذف شد.**",
            intent=intent,
            applied=True,
        )

    # --- Bans ------------------------------------------------------------
    if intent == "ban_user":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("بن")
        now = _now()
        active = (
            await db.execute(
                select(Ban).where(
                    Ban.group_id == group.id,
                    Ban.user_id == target,
                    Ban.unbanned_at.is_(None),
                )
            )
        ).scalars().first()
        if active is None:
            db.add(
                Ban(
                    group_id=group.id,
                    user_id=target,
                    banned_by="dashboard",
                    reason=text,
                    banned_at=now,
                )
            )
        _log_moderation(
            db,
            group,
            "ban",
            target_user=target,
            reason=text,
            metadata={"list": "bans"},
        )
        await db.commit()
        action = {"action": "ban_user", "user_id": target}
        return CommandResult(
            reply=(
                f"⛔️ **کاربر «{target}» در لیست بن هربی ثبت شد.**\n"
                f"{_BRIDGE_NOTE} 🙏\n"
                "💡 برای دیدن لیست: «لیست بن» • برای رفع: «رفع بن @user»"
            ),
            intent=intent,
            applied=True,
            detail={
                "queued": True,
                "action": "ban_user",
                "target_user": target,
                "list": "bans",
            },
            actions=[action],
        )

    if intent == "unban_user":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("رفع بن")
        rows = (
            await db.execute(
                select(Ban).where(
                    Ban.group_id == group.id,
                    Ban.user_id == target,
                    Ban.unbanned_at.is_(None),
                )
            )
        ).scalars().all()
        now = _now()
        for row in rows:
            row.unbanned_at = now
        _log_moderation(
            db,
            group,
            "unban",
            target_user=target,
            reason=text,
            metadata={"not_in_list": not rows},
        )
        await db.commit()
        action = {"action": "unban_user", "user_id": target}
        if rows:
            reply = (
                f"✅ **کاربر «{target}» از لیست بن هربی خارج شد.**\n"
                f"{_BRIDGE_NOTE} 🙏"
            )
        else:
            reply = (
                f"ℹ️ کاربر «{target}» در لیست بن هربی نبود؛ با این حال درخواست رفع "
                "مسدودیت از طریق حساب ایتای شما ارسال شد. 🙏"
            )
        return CommandResult(
            reply=reply,
            intent=intent,
            applied=True,
            detail={
                "queued": True,
                "action": "unban_user",
                "target_user": target,
            },
            actions=[action],
        )

    if intent == "list_bans":
        rows = (
            await db.execute(
                select(Ban)
                .where(Ban.group_id == group.id, Ban.unbanned_at.is_(None))
                .order_by(Ban.banned_at.desc())
            )
        ).scalars().all()
        if not rows:
            reply = "📋 **لیست بن هربی خالی است.** ✅"
        else:
            lines = ["⛔️ **لیست کاربران بن‌شده در هربی:**", ""]
            for idx, row in enumerate(rows, start=1):
                lines.append(
                    f"{fa_digits(idx)}. 🚫 **{row.user_id}** — 🕒 {_format_dt(row.banned_at)}"
                )
            lines.extend(["", "💡 رفع: «رفع بن @user» • پاک‌سازی: «پاک‌سازی بن‌ها»"])
            reply = "\n".join(lines)
        return CommandResult(
            reply=reply,
            intent=intent,
            detail={"bans": [row.user_id for row in rows]},
        )

    if intent == "clear_bans":
        rows = (
            await db.execute(
                select(Ban).where(
                    Ban.group_id == group.id, Ban.unbanned_at.is_(None)
                )
            )
        ).scalars().all()
        now = _now()
        for row in rows:
            row.unbanned_at = now
        await db.commit()
        return CommandResult(
            reply=f"🧹 **لیست بن‌ها پاک شد.** ({fa_number(len(rows))} مورد) ✅",
            intent=intent,
            applied=True,
            detail={"removed": len(rows)},
        )

    # --- Mutes (restrictions) -------------------------------------------
    if intent == "mute_user":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("سکوت")
        minutes = parsed.duration_minutes or settings.DEFAULT_MUTE_DURATION_MINUTES
        now = _now()
        until = now + timedelta(minutes=minutes)
        db.add(
            Restriction(
                group_id=group.id,
                user_id=target,
                restriction_type="mute",
                until_date=until,
                created_by="dashboard",
                reason=text,
            )
        )
        _log_moderation(
            db,
            group,
            "mute",
            target_user=target,
            reason=text,
            duration_minutes=minutes,
            expires_at=until,
            metadata={"list": "mutes"},
        )
        await db.commit()
        until_ts = int(until.timestamp())
        action = {
            "action": "mute_user",
            "user_id": target,
            "until_date": until_ts,
            "minutes": int(minutes),
        }
        return CommandResult(
            reply=(
                f"🔇 **سکوت {fa_digits(minutes)} دقیقه‌ای برای «{target}» ثبت شد.**\n"
                f"🕒 پایان: {_format_dt(until)}\n"
                f"{_BRIDGE_NOTE} 🙏\n"
                "💡 «لغو سکوت @user» برای رفع • «لیست سکوت» برای مشاهده"
            ),
            intent=intent,
            applied=True,
            detail={
                "queued": True,
                "action": "mute_user",
                "target_user": target,
                "duration_minutes": minutes,
                "until": until.isoformat(),
                "until_date": until_ts,
            },
            actions=[action],
        )

    if intent == "unmute_user":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("لغو سکوت")
        rows = (
            await db.execute(
                select(Restriction).where(
                    Restriction.group_id == group.id,
                    Restriction.user_id == target,
                    Restriction.restriction_type == "mute",
                )
            )
        ).scalars().all()
        for row in rows:
            await db.delete(row)
        _log_moderation(
            db,
            group,
            "unmute",
            target_user=target,
            reason=text,
            metadata={"not_in_list": not rows},
        )
        await db.commit()
        action = {"action": "unmute_user", "user_id": target}
        if rows:
            reply = (
                f"🔊 **سکوت «{target}» در هربی لغو شد.** ✅\n"
                f"{_BRIDGE_NOTE} 🙏"
            )
        else:
            reply = (
                f"ℹ️ کاربر «{target}» در لیست سکوت هربی نبود؛ با این حال درخواست رفع "
                "سکوت از طریق حساب ایتای شما ارسال شد. 🙏"
            )
        return CommandResult(
            reply=reply,
            intent=intent,
            applied=True,
            detail={
                "queued": True,
                "action": "unmute_user",
                "target_user": target,
            },
            actions=[action],
        )

    if intent == "list_mutes":
        now = _now()
        rows = (
            await db.execute(
                select(Restriction)
                .where(
                    Restriction.group_id == group.id,
                    Restriction.restriction_type == "mute",
                )
                .order_by(Restriction.created_at.desc())
            )
        ).scalars().all()
        active_rows = [
            row
            for row in rows
            if row.until_date is None or (_as_utc(row.until_date) or now) > now
        ]
        if not active_rows:
            reply = "📋 **لیست سکوت‌های هربی خالی است.** ✅"
        else:
            lines = ["🔇 **لیست کاربران سکوت‌شده در هربی:**", ""]
            for idx, row in enumerate(active_rows, start=1):
                until = _format_dt(row.until_date) if row.until_date else "نامحدود"
                lines.append(
                    f"{fa_digits(idx)}. 🔇 **{row.user_id}** — 🕒 تا {until}"
                )
            lines.extend(["", "💡 رفع: «لغو سکوت @user» • پاک‌سازی: «پاک‌سازی سکوت‌ها»"])
            reply = "\n".join(lines)
        return CommandResult(
            reply=reply,
            intent=intent,
            detail={"mutes": [row.user_id for row in active_rows]},
        )

    if intent == "clear_mutes":
        rows = (
            await db.execute(
                select(Restriction).where(
                    Restriction.group_id == group.id,
                    Restriction.restriction_type == "mute",
                )
            )
        ).scalars().all()
        count = len(rows)
        for row in rows:
            await db.delete(row)
        await db.commit()
        return CommandResult(
            reply=f"🧹 **لیست سکوت‌ها پاک شد.** ({fa_number(count)} مورد) ✅",
            intent=intent,
            applied=True,
            detail={"removed": count},
        )

    # --- Warnings --------------------------------------------------------
    if intent == "set_warn_limit":
        limit = max(1, int(parsed.amount or settings.DEFAULT_WARN_THRESHOLD))
        from app.bot.services.feature_settings import update_feature_settings

        update_feature_settings(config, "security", {"warn_limit": limit})
        anti_spam = dict(config.anti_spam or {})
        anti_spam["warn_limit"] = limit
        config.anti_spam = anti_spam
        await db.commit()
        _, warn_action = _warn_settings(config)
        return CommandResult(
            reply=(
                f"⚙️ **سقف اخطار روی {fa_digits(limit)} تنظیم شد.** ✅\n"
                "وقتی تعداد اخطار کاربر به این عدد برسد، کاربر طبق سیاست گروه "
                f"(«{warn_action}») از گروه حذف/محدود می‌شود. ⚠️"
            ),
            intent=intent,
            applied=True,
            detail={"warn_limit": limit, "warn_action": warn_action},
        )

    if intent == "warn_user":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("اخطار")
        member = await _get_or_create_member(db, group.id, target)
        member.warning_count = int(member.warning_count or 0) + 1
        limit, warn_action = _warn_settings(config)
        _log_moderation(
            db,
            group,
            "warn",
            target_user=target,
            reason=text,
            metadata={"warning_count": member.warning_count, "warn_limit": limit},
        )
        reached = member.warning_count >= limit
        actions: List[Dict[str, Any]] = []
        remove_note = ""
        if reached and warn_action != "none":
            if warn_action == "kick":
                actions.append({"action": "kick_user", "user_id": member.user_id})
                _log_moderation(
                    db, group, "kick", target_user=member.user_id,
                    reason="رسیدن به سقف اخطار",
                    metadata={"warn_limit": limit, "auto": True},
                )
                remove_note = "\n🚪 **کاربر به‌خاطر رسیدن به سقف اخطار اخراج شد.**"
            elif warn_action == "mute":
                minutes = int((config.anti_spam or {}).get("mute_minutes") or 60)
                until = _now() + timedelta(minutes=minutes)
                member.is_restricted = True
                member.restriction_until = until
                actions.append(
                    {
                        "action": "mute_user",
                        "user_id": member.user_id,
                        "minutes": minutes,
                        "until_date": int(until.timestamp()),
                    }
                )
                _log_moderation(
                    db, group, "mute", target_user=member.user_id,
                    reason="رسیدن به سقف اخطار", duration_minutes=minutes,
                    metadata={"warn_limit": limit, "auto": True},
                )
                remove_note = f"\n🔇 **کاربر به‌خاطر رسیدن به سقف اخطار برای {fa_digits(minutes)} دقیقه سکوت شد.**"
            else:  # ban
                existing = (
                    await db.execute(
                        select(Ban).where(
                            Ban.group_id == group.id,
                            Ban.user_id == member.user_id,
                            Ban.unbanned_at.is_(None),
                        )
                    )
                ).scalars().first()
                if existing is None:
                    db.add(
                        Ban(
                            group_id=group.id,
                            user_id=member.user_id,
                            banned_by="dashboard",
                            reason="رسیدن به سقف اخطار",
                            banned_at=_now(),
                        )
                    )
                member.status = "banned"
                actions.append({"action": "ban_user", "user_id": member.user_id})
                _log_moderation(
                    db, group, "ban", target_user=member.user_id,
                    reason="رسیدن به سقف اخطار",
                    metadata={"warn_limit": limit, "auto": True, "list": "bans"},
                )
                remove_note = "\n⛔️ **کاربر به‌خاطر رسیدن به سقف اخطار بن شد.**"
            member.warning_count = 0
        await db.commit()
        reply = (
            f"⚠️ **اخطار ثبت شد برای {_display_member(member)}.**\n"
            f"🔢 تعداد اخطار: {fa_digits(member.warning_count)} از {fa_digits(limit)}"
        )
        if reached:
            if remove_note:
                reply += remove_note
            else:
                reply += "\n🚨 **به سقف اخطار رسید!**"
        reply += "\n💡 «کسر اخطار @user» برای کاهش تعداد اخطار."
        return CommandResult(
            reply=reply,
            intent=intent,
            applied=True,
            detail={
                "target_user": member.user_id,
                "warning_count": member.warning_count,
                "warn_limit": limit,
                "warn_action": warn_action if reached else None,
            },
            actions=actions,
        )

    if intent == "unwarn_user":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("کسر اخطار")
        result = await db.execute(
            select(Member).where(
                Member.group_id == group.id, Member.user_id == target
            )
        )
        member = result.scalar_one_or_none()
        if member is None or int(member.warning_count or 0) <= 0:
            return CommandResult(
                reply=f"🤷 کاربر «{target}» اخطار فعالی ندارد.",
                intent=intent,
            )
        member.warning_count = max(0, int(member.warning_count) - 1)
        _log_moderation(
            db, group, "unwarn", target_user=member.user_id, reason=text
        )
        await db.commit()
        return CommandResult(
            reply=(
                f"✅ **یک اخطار از {_display_member(member)} کسر شد.**\n"
                f"🔢 تعداد اخطار فعلی: {fa_digits(member.warning_count)}"
            ),
            intent=intent,
            applied=True,
            detail={"target_user": member.user_id, "warning_count": member.warning_count},
        )

    # --- Account moderation: kick / pin / delete / purge -----------------
    if intent == "kick_user":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("اخراج")
        _log_moderation(
            db, group, "kick", target_user=target, reason=text
        )
        await db.commit()
        action = {"action": "kick_user", "user_id": target}
        return CommandResult(
            reply=(
                f"👢 **درخواست اخراج «{target}» ثبت شد.**\n"
                f"{_BRIDGE_NOTE} 🙏"
            ),
            intent=intent,
            applied=True,
            detail={"queued": True, "action": "kick_user", "target_user": target},
            actions=[action],
        )

    if intent == "pin_message":
        target_mid = _context_mid(context, "reply_to_mid") or parsed.target_message
        if target_mid is None:
            return CommandResult(
                reply=(
                    "📌 **برای پین کردن، روی همان پیام ریپلای کن و بنویس «پین».**\n"
                    "مثال: روی پیام موردنظر ریپلای کن و بفرست: «هربی پین» یا «سنجاق کن»."
                ),
                intent=intent,
                applied=False,
            )
        _log_moderation(
            db,
            group,
            "pin",
            target_user=parsed.target_user,
            target_message_id=target_mid,
            reason=text,
            metadata={"target_message_id": target_mid},
        )
        await db.commit()
        action = {"action": "pin_message", "message_id": target_mid}
        return CommandResult(
            reply=(
                "📌 **درخواست پین کردن پیام ثبت شد.**\n"
                f"{_BRIDGE_NOTE} 🙏"
            ),
            intent=intent,
            applied=True,
            detail={
                "queued": True,
                "action": "pin_message",
                "message_id": target_mid,
            },
            actions=[action],
        )

    if intent == "delete_message":
        target_mid = (
            _context_mid(context, "reply_to_mid")
            or parsed.target_message
            or _context_mid(context, "message_id")
        )
        if target_mid is None:
            return CommandResult(
                reply=(
                    "🗑️ **برای حذف پیام، روی همان پیام ریپلای کن و بنویس «حذف پیام».**"
                ),
                intent=intent,
                applied=False,
            )
        _log_moderation(
            db,
            group,
            "delete",
            target_user=parsed.target_user,
            target_message_id=target_mid,
            reason=text,
            metadata={"target_message_id": target_mid},
        )
        await db.commit()
        action = {"action": "delete_message", "message_ids": [target_mid]}
        return CommandResult(
            reply=(
                "🗑️ **درخواست حذف پیام ثبت شد.**\n"
                f"{_BRIDGE_NOTE} 🙏"
            ),
            intent=intent,
            applied=True,
            detail={
                "queued": True,
                "action": "delete_message",
                "message_id": target_mid,
                "message_ids": [target_mid],
                "target_user": parsed.target_user,
            },
            actions=[action],
        )

    if intent == "purge_messages":
        amount = int(parsed.amount or 0)
        if amount < 1:
            return CommandResult(
                reply="🧹 تعداد پیام برای حذف باید حداقل ۱ باشد؛ مثلاً «پاک‌سازی 10».",
                intent=intent,
                applied=False,
                detail={"error": "invalid_amount"},
            )
        bridge_context = bool(isinstance(context, dict) and context.get("bridge"))
        _log_moderation(
            db,
            group,
            "purge",
            target_user=parsed.target_user,
            reason=text,
            metadata={"amount": amount},
        )
        await db.commit()
        action: Dict[str, Any] = {"action": "purge_messages", "amount": amount}
        reply_to_mid = _context_mid(context, "reply_to_mid")
        if reply_to_mid is not None:
            action["up_to_mid"] = reply_to_mid
        if bridge_context:
            # Bridge executes synchronously and announces the confirmed count.
            return CommandResult(
                reply="",
                intent=intent,
                applied=True,
                detail={
                    "status": "bridge_action",
                    "queued": True,
                    "action": "purge_messages",
                    "amount": amount,
                },
                actions=[action],
            )
        return CommandResult(
            reply=(
                f"🧹 **درخواست حذف دقیق {fa_digits(amount)} پیام ثبت شد.**\n"
                f"{_BRIDGE_NOTE} 🙏"
            ),
            intent=intent,
            applied=True,
            detail={
                "queued": True,
                "action": "purge_messages",
                "amount": amount,
            },
            actions=[action],
        )

    if intent == "purge_spam":
        _log_moderation(db, group, "purge_spam", reason=text)
        await db.commit()
        action = {"action": "purge_spam"}
        reply_to_mid = _context_mid(context, "reply_to_mid")
        if reply_to_mid is not None:
            action["up_to_mid"] = reply_to_mid
        return CommandResult(
            reply=(
                "🧹 **درخواست پاک‌سازی اسپم ثبت شد.**\n"
                f"{_BRIDGE_NOTE} 🙏"
            ),
            intent=intent,
            applied=True,
            detail={"queued": True, "action": "purge_spam"},
            actions=[action],
        )

    # --- Reputation (+ / -) ---------------------------------------------
    if intent in {"rep_plus", "rep_minus"}:
        if not config.reputation_enabled:
            return CommandResult(
                reply="⭐️ امتیازدهی در این گروه غیرفعال است. در داشبورد می‌توانی فعالش کنی.",
                intent=intent,
            )
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("امتیاز")
        member = await _get_or_create_member(db, group.id, target)
        delta = 1 if intent == "rep_plus" else -1
        member.reputation_score = int(member.reputation_score or 0) + delta
        await db.commit()
        emoji = "👍" if delta > 0 else "👎"
        title = "امتیاز مثبت ثبت شد" if delta > 0 else "امتیاز منفی ثبت شد"
        return CommandResult(
            reply=(
                f"{emoji} **{title} برای {_display_member(member)}.**\n"
                f"⭐️ امتیاز فعلی: {fa_digits(member.reputation_score)}"
            ),
            intent=intent,
            applied=True,
            detail={"target_user": member.user_id, "score": member.reputation_score},
        )

    if intent == "rep_top":
        rows = (
            await db.execute(
                select(Member)
                .where(
                    Member.group_id == group.id,
                    Member.reputation_score != 0,
                )
                .order_by(Member.reputation_score.desc(), Member.user_id.asc())
                .limit(10)
            )
        ).scalars().all()
        if not rows:
            reply = (
                "⭐️ **جدول امتیازها هنوز خالی است.**\n"
                "با «+ @user» یا «- @user» به اعضا امتیاز بده. 🏆"
            )
        else:
            lines = [
                "🏆 **جدول امتیاز کاربران (لیدربورد)**",
                "",
                "| رتبه | 👤 کاربر | ⭐️ امتیاز |",
                "| --- | --- | --- |",
            ]
            for idx, member in enumerate(rows, start=1):
                medal = _MEDALS[idx - 1] if idx <= len(_MEDALS) else fa_digits(idx)
                lines.append(
                    f"| {medal} | {_display_member(member)} | {fa_digits(member.reputation_score)} |"
                )
            reply = "\n".join(lines)
        return CommandResult(
            reply=reply,
            intent=intent,
            detail={
                "leaderboard": [
                    {"user_id": m.user_id, "score": m.reputation_score} for m in rows
                ]
            },
        )

    # --- Clear all lists -------------------------------------------------
    if intent == "clear_lists":
        bans = (
            await db.execute(select(Ban).where(Ban.group_id == group.id))
        ).scalars().all()
        restrictions = (
            await db.execute(
                select(Restriction).where(Restriction.group_id == group.id)
            )
        ).scalars().all()
        members = (
            await db.execute(select(Member).where(Member.group_id == group.id))
        ).scalars().all()
        for row in bans:
            await db.delete(row)
        for row in restrictions:
            await db.delete(row)
        for member in members:
            member.warning_count = 0
        await db.commit()
        return CommandResult(
            reply=(
                "🧹 **همهٔ لیست‌های هربی پاک‌سازی شد.** ✅\n"
                f"⛔️ بن‌ها: {fa_number(len(bans))} • 🔇 سکوت‌ها: {fa_number(len(restrictions))} "
                f"• ⚠️ اخطارها صفر شد"
            ),
            intent=intent,
            applied=True,
            detail={
                "bans_removed": len(bans),
                "mutes_removed": len(restrictions),
            },
        )

    if intent == "summarize":
        return CommandResult(
            reply=(
                "📝 **برای خلاصه‌سازی، متن گفتگو را همین‌جا بفرست** تا Ollama "
                "آن را خلاصه کند. 🤖"
            ),
            intent=intent,
        )

    # --- Fallback: AI agent (tools + persistent memory) ------------------
    from app.bot.services.herby_agent import _execute_tool, run_agent

    agent_result = await run_agent(
        db,
        group,
        config,
        ollama,
        text,
        history=history,
        reply_to=clean_reply_to,
        actor=actor,
        context=context,
    )
    reply = agent_result.reply
    applied = agent_result.applied
    detail = dict(agent_result.detail or {})
    actions = list(agent_result.actions or [])

    # Deterministic safety net for «قوانین گروه رو بنویس»: if the AI provider
    # is down (or did not call the tool for an explicit write request), still
    # save a complete Persian rules list and queue it as separate normal
    # messages.  Never edit group bio/about and never pin a message.
    tool_calls = detail.get("tool_calls") or []
    if (
        group is not None
        and config is not None
        and _is_rules_write_request(text)
        and "write_group_rules" not in tool_calls
        and (not applied or not detail.get("provider"))
    ):
        allowed = True
        if isinstance(context, dict) and "is_admin" in context:
            allowed = bool(context.get("is_admin"))
        if not allowed:
            reply = "⛔️ فقط مدیران گروه اجازه نوشتن و ذخیره قوانین را دارند."
            detail["error"] = "permission_denied"
        else:
            rules = _default_rules_text(group)
            outcome = await _execute_tool(
                db,
                group,
                config,
                "write_group_rules",
                {"rules": rules},
                allow_management=True,
            )
            if outcome.get("ok"):
                reply = (
                    f"📜 **قوانین گروه ذخیره شد.** ✅\n\n{rules}\n\n"
                    "📨 قوانین به‌صورت پیام‌های معمولیِ جداگانه در صف پل ایتا قرار گرفت؛ "
                    "تحویل پس از تأیید نتیجه پل مشخص می‌شود. توضیحات گروه تغییر نکرد و پیام سنجاق نشد."
                )
                applied = True
                detail["fallback"] = "rules_template"
                detail["tool_calls"] = list(tool_calls) + ["write_group_rules"]
                outcome_detail = outcome.get("detail") or {}
                detail["rules_delivery"] = {
                    "queued": outcome_detail.get("queued"),
                    "failed": outcome_detail.get("failed"),
                    "parts": outcome_detail.get("parts"),
                    "delivery_verified": False,
                }

    return CommandResult(
        reply=reply,
        intent="chat",
        applied=applied,
        detail=detail,
        actions=actions,
    )
