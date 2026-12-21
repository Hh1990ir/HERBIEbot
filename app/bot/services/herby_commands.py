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

from app.bot.handlers.natural import HELP_TEXT, parse_natural
from app.bot.services import fun as fun_service
from app.bot.services import image_gen as image_service
from app.bot.services.formatting import fa_digits, fa_number
from app.bot.services.locks import (
    GROUP_MEMBER_RIGHTS,
    GROUP_OPEN_BANNED_RIGHTS,
    LOCK_KEYS,
    apply_group_lock_state,
    group_profile_from_locks,
    lock_label,
)
from app.bot.services.ollama_service import OllamaService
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


def _warn_limit(config: GroupConfig) -> int:
    anti_spam = config.anti_spam or {}
    try:
        value = int(anti_spam.get("warn_limit", settings.DEFAULT_WARN_THRESHOLD))
    except (TypeError, ValueError):
        value = settings.DEFAULT_WARN_THRESHOLD
    return max(1, value)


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
)


async def _ai_reply(
    ollama: OllamaService,
    group: Optional[Group],
    text: str,
    history: Optional[List[Dict[str, str]]] = None,
    reply_to: Optional[str] = None,
) -> str:
    system = _AI_RULES
    if group is not None:
        system += f"\nنام گروه فعلی: «{group.title}»."

    messages: List[Dict[str, str]] = [{"role": "system", "content": system}]
    for item in (history or [])[-12:]:
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content})
    if reply_to and reply_to.strip():
        # The dashboard's reply button quotes a previous bot message. Passing
        # it as an assistant turn teaches the model what the user replied to,
        # which works far better than describing the quote in the system prompt.
        messages.append({"role": "assistant", "content": reply_to.strip()})
    messages.append({"role": "user", "content": text})
    return await ollama.chat(messages)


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
# Main dispatcher
# ---------------------------------------------------------------------------


async def handle_text_command(
    db: AsyncSession,
    group: Optional[Group],
    text: str,
    ollama: OllamaService,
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

    if intent == "help":
        return CommandResult(reply=HELP_TEXT, intent=intent, applied=False)

    # --- Fun & status commands work even without a selected group ---------
    if intent == "fun_joke":
        return CommandResult(reply=fun_service.get_joke(), intent=intent)
    if intent == "fun_fact":
        return CommandResult(reply=fun_service.get_fact(), intent=intent)
    if intent == "fun_hafez":
        return CommandResult(reply=fun_service.get_hafez(), intent=intent)
    if intent == "fun_quote":
        return CommandResult(reply=fun_service.get_daily_quote(), intent=intent)
    if intent == "fun_weather":
        return CommandResult(
            reply=await fun_service.get_weather(parsed.text_arg or ""), intent=intent
        )
    if intent == "fun_math":
        return CommandResult(
            reply=fun_service.get_math(parsed.text_arg or ""), intent=intent
        )
    if intent == "fun_image":
        image_prompt = (parsed.text_arg or "").strip()
        if not image_prompt:
            return CommandResult(reply=image_service.IMAGE_USAGE, intent=intent)
        outcome = await image_service.generate_image_for_command(
            image_prompt, gateway=ollama, from_reply=True
        )
        return CommandResult(
            reply=outcome.caption,
            intent=intent,
            applied=outcome.ok,
            actions=[outcome.action] if outcome.action else [],
            detail=dict(outcome.detail or {}),
        )
    if intent == "fun_currency":
        return CommandResult(reply=await fun_service.get_currency(), intent=intent)
    if intent == "fun_bourse":
        return CommandResult(reply=await fun_service.get_bourse(), intent=intent)
    if intent == "fun_news":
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
        new_title = " ".join((parsed.text_arg or "").split()).strip().strip("«»\"'“”`")
        if not new_title:
            return CommandResult(
                reply=(
                    "✏️ **اسم جدید گروه یا کانال را بگو.**\n"
                    "مثلاً: «اسم گروه رو به Havadaran Manchester United تغییر بده» یا "
                    "«اسم گروه رو از Marvel Group تغییر بده به Havadaran Manchester United»."
                ),
                intent=intent,
                applied=False,
                detail={"needs_title": True},
            )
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
        return CommandResult(
            reply=(
                f"✏️ **نام گروه تغییر کرد.** ✅\n"
                f"از «{old_title}» به «{new_title}»\n\n"
                "⚙️ این تغییر از طریق حساب ایتای شما روی عنوان واقعی گروه/کانال اعمال می‌شود. 🙏"
            ),
            intent=intent,
            applied=True,
            detail={
                "queued": True,
                "action": "edit_title",
                "old_title": old_title,
                "new_title": new_title,
            },
            actions=[action],
        )

    # --- Rules / invite / welcome ---------------------------------------
    if intent == "set_rules":
        if not parsed.text_arg:
            return CommandResult(
                reply="📜 متن قوانین را بعد از «تنظیم قوانین :» بنویس. 🙏",
                intent=intent,
            )
        welcome = dict(config.welcome or {})
        rules_text = parsed.text_arg.strip()
        welcome["rules"] = rules_text
        welcome["rules_updated_at"] = _now().isoformat()
        config.welcome = welcome
        await db.commit()
        action = {"action": "edit_about", "about": rules_text[:250]}
        return CommandResult(
            reply=(
                "📜 **قوانین گروه ذخیره شد.** ✅\n"
                "از این به بعد با دستور «قوانین» نمایش داده می‌شود و برای توضیحات گروه در ایتا هم اعمال می‌شود."
            ),
            intent=intent,
            applied=True,
            detail={"queued": True, "action": "edit_about", "rules": rules_text},
            actions=[action],
        )

    if intent == "show_rules":
        rules = (config.welcome or {}).get("rules") or (
            "قوانین گروه هنوز ثبت نشده است. 📝\n"
            "از داشبورد یا با دستور «تنظیم قوانین : …» آن را وارد کن."
        )
        return CommandResult(reply=f"📜 **قوانین گروه «{group.title}»**\n\n{rules}", intent=intent)

    if intent == "invite_link":
        link = (config.welcome or {}).get("invite_link")
        if not link and group.telegram_id and (
            "eitaa.com" in group.telegram_id or group.telegram_id.startswith("@")
        ):
            link = group.telegram_id
        reply = (
            f"🔗 **لینک دعوت گروه:**\n{link}"
            if link
            else "🔗 لینک دعوت ثبت نشده است. آن را در تنظیمات گروه وارد کن. 🙏"
        )
        return CommandResult(reply=reply, intent=intent)

    if intent == "set_welcome":
        new_text = (parsed.text_arg or "").strip()
        if not new_text:
            return CommandResult(
                reply="👋 متن خوشامد را بعد از «متن خوشامد :» بنویس. 🙏",
                intent=intent,
            )
        welcome = dict(config.welcome or {})
        welcome["text"] = new_text
        welcome["enabled"] = True
        config.welcome = welcome
        await db.commit()
        preview = preview_welcome(
            group,
            template=new_text,
            name="علی رضایی",
            member_count=group.member_count,
        )
        reply = (
            "👋 **متن خوشامد ذخیره و فعال شد.** ✅\n\n"
            f"🔎 **پیش‌نمایش:**\n{preview.text}\n\n"
            "💡 با «خوشامد روشن» / «خوشامد خاموش» آن را کنترل کن."
        )
        return CommandResult(
            reply=reply,
            intent=intent,
            applied=True,
            detail={"rendered": preview.text, "welcome": welcome},
        )

    if intent == "welcome_on":
        welcome = dict(config.welcome or {})
        welcome["enabled"] = True
        config.welcome = welcome
        await db.commit()
        return CommandResult(
            reply=(
                "👋 **پیام خوشامد فعال شد.** ✅\n"
                "با دستور «خوشامد علی» یا دکمهٔ «ارسال تست خوشامد» در داشبورد "
                "پیش‌نمایش و ارسالش را ببین. ✨"
            ),
            intent=intent,
            applied=True,
        )

    if intent == "welcome_off":
        welcome = dict(config.welcome or {})
        welcome["enabled"] = False
        config.welcome = welcome
        await db.commit()
        return CommandResult(
            reply=(
                "🔕 **پیام خوشامد غیرفعال شد.**\n"
                "هر وقت خواستی با «خوشامد روشن» دوباره فعالش کن. 🙂"
            ),
            intent=intent,
            applied=True,
        )

    if intent == "welcome_test":
        template = welcome_template(config)
        preview = preview_welcome(
            group,
            template=template,
            name=parsed.text_arg or "علی رضایی",
            member_count=group.member_count,
        )
        state = "✅ فعال" if welcome_enabled(config) else "🔕 غیرفعال"
        reply = (
            f"👋 **پیش‌نمایش پیام خوشامد** (وضعیت: {state})\n\n"
            f"{preview.text}\n\n"
            "💡 «متن خوشامد : …» برای تغییر • «خوشامد روشن/خاموش» برای فعال‌سازی • "
            "برای ارسال واقعی به گروه، در داشبورد دکمهٔ «ارسال تست خوشامد» را بزن."
        )
        return CommandResult(
            reply=reply,
            intent=intent,
            applied=False,
            detail={
                "rendered": preview.text,
                "welcome_enabled": welcome_enabled(config),
                "name": parsed.text_arg or "علی رضایی",
            },
        )

    # --- Filters / auto-replies / admins / specials ----------------------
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

    if intent == "add_autoreply":
        trigger = (parsed.text_arg or "").strip()
        response = (parsed.text_arg2 or "").strip()
        if not trigger or not response:
            return CommandResult(
                reply="💬 نمونهٔ درست: «پاسخ سلام = سلام و علیکم عزیز! 🌹»",
                intent=intent,
            )
        existing = (
            await db.execute(
                select(AutoReply).where(
                    AutoReply.group_id == group.id,
                    func.lower(AutoReply.trigger) == trigger.casefold(),
                )
            )
        ).scalar_one_or_none()
        if existing:
            existing.response = response
            existing.is_enabled = True
            await db.commit()
            return CommandResult(
                reply=f"♻️ **پاسخ خودکار «{trigger}» به‌روزرسانی شد.** ✅\n💬 پاسخ: {response}",
                intent=intent,
                applied=True,
            )
        reply_row = AutoReply(
            group_id=group.id,
            trigger=trigger,
            trigger_type="exact",
            response=response,
            case_insensitive=True,
            cooldown_seconds=30,
            min_role="REGULAR_MEMBER",
            is_enabled=True,
        )
        db.add(reply_row)
        await db.commit()
        return CommandResult(
            reply=f"💬 **پاسخ خودکار جدید ثبت شد.** ✅\n🔔 محرک: «{trigger}»\n🗨️ پاسخ: {response}",
            intent=intent,
            applied=True,
        )

    if intent == "remove_autoreply":
        trigger = (parsed.text_arg or "").strip()
        row = (
            await db.execute(
                select(AutoReply).where(
                    AutoReply.group_id == group.id,
                    func.lower(AutoReply.trigger) == trigger.casefold(),
                )
            )
        ).scalar_one_or_none()
        if not row:
            return CommandResult(
                reply=f"🤷 پاسخ خودکاری برای «{trigger}» پیدا نشد.\nبا «لیست پاسخ‌ها» همه را ببین. 📋",
                intent=intent,
            )
        await db.delete(row)
        await db.commit()
        return CommandResult(
            reply=f"🗑️ **پاسخ خودکار «{trigger}» حذف شد.** ✅",
            intent=intent,
            applied=True,
        )

    if intent == "list_autoreplies":
        rows = (
            await db.execute(
                select(AutoReply)
                .where(AutoReply.group_id == group.id)
                .order_by(AutoReply.created_at.asc())
            )
        ).scalars().all()
        if not rows:
            return CommandResult(
                reply=(
                    "📋 **لیست پاسخ‌های خودکار خالی است.**\n"
                    "با دستور «پاسخ سلام = علیکم» یکی اضافه کن. 💬"
                ),
                intent=intent,
                detail={"autoreplies": []},
            )
        lines = ["💬 **لیست پاسخ‌های خودکار:**", ""]
        for idx, row in enumerate(rows, start=1):
            enabled = "✅" if row.is_enabled else "⛔️"
            lines.append(f"{fa_digits(idx)}. {enabled} **{row.trigger}** ← {row.response}")
        return CommandResult(
            reply="\n".join(lines),
            intent=intent,
            detail={"autoreplies": [row.trigger for row in rows]},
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
        header = "👑 **لیست مدیران ثبت‌شده در هربی:**\n"
        if not rows:
            body = (
                "هنوز مدیری در هربی ثبت نشده است. 🤷\n"
                "با «افزودن مدیر @user» اضافه‌اش کن."
            )
        else:
            body = "\n".join(
                f"{fa_digits(idx)}. 👤 {_display_member(row)} — `{row.herby_role}`"
                for idx, row in enumerate(rows, start=1)
            )
        return CommandResult(
            reply=(
                f"{header}{body}\n\n"
                "ℹ️ این فهرست، مدیران ثبت‌شده در هربی است؛ برای دیدن مدیران اصلی گروه "
                "در خود ایتا وارد اطلاعات گروه شو."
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
        anti_spam = dict(config.anti_spam or {})
        anti_spam["warn_limit"] = limit
        config.anti_spam = anti_spam
        await db.commit()
        return CommandResult(
            reply=(
                f"⚙️ **سقف اخطار روی {fa_digits(limit)} تنظیم شد.** ✅\n"
                "وقتی تعداد اخطار کاربر به این عدد برسد، هربی هشدار می‌دهد. ⚠️"
            ),
            intent=intent,
            applied=True,
            detail={"warn_limit": limit},
        )

    if intent == "warn_user":
        target = _resolve_target(parsed, context)
        if not target:
            return _target_missing("اخطار")
        member = await _get_or_create_member(db, group.id, target)
        member.warning_count = int(member.warning_count or 0) + 1
        limit = _warn_limit(config)
        _log_moderation(
            db,
            group,
            "warn",
            target_user=target,
            reason=text,
            metadata={"warning_count": member.warning_count, "warn_limit": limit},
        )
        await db.commit()
        reached = member.warning_count >= limit
        reply = (
            f"⚠️ **اخطار ثبت شد برای {_display_member(member)}.**\n"
            f"🔢 تعداد اخطار: {fa_digits(member.warning_count)} از {fa_digits(limit)}"
        )
        if reached:
            reply += (
                "\n🚨 **به سقف اخطار رسید!** پیشنهاد می‌شود کاربر را سکوت یا بن کنی."
            )
        reply += "\n💡 «کسر اخطار @user» برای کاهش تعداد اخطار."
        return CommandResult(
            reply=reply,
            intent=intent,
            applied=True,
            detail={
                "target_user": member.user_id,
                "warning_count": member.warning_count,
                "warn_limit": limit,
            },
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
        return CommandResult(
            reply=(
                f"🧹 **درخواست حذف {fa_digits(amount)} پیام ثبت شد.**\n"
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
    # write, save and publish a complete Persian rules list.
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
                {"rules": rules, "apply_to_about": True},
                allow_management=True,
            )
            if outcome.get("ok"):
                reply = (
                    f"📜 **قوانین گروه نوشته و ذخیره شد.** ✅\n\n{rules}\n\n"
                    "⚙️ متن قوانین برای توضیحات گروه در ایتا هم ارسال می‌شود و از این به بعد "
                    "با دستور «قوانین» نمایش داده می‌شود."
                )
                applied = True
                actions.extend(outcome.get("actions") or [])
                detail["fallback"] = "rules_template"
                detail["tool_calls"] = list(tool_calls) + ["write_group_rules"]

    return CommandResult(
        reply=reply,
        intent="chat",
        applied=applied,
        detail=detail,
        actions=actions,
    )
