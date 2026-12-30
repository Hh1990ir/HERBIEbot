"""Shared prompt/context builders + persistent conversation memory.

Used by every Herby AI surface (group chatbot, dashboard chat, simulator and
the agent tool loop) so message history, reply-to context and group system
prompts stay consistent across a single local Ollama + Gemma 4 engine.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services.ai.identity import IDENTITY_PROMPT
from app.bot.services.ai.style import ANTI_REFUSAL_PROMPT
from app.bot.services.locks import (
    GROUP_MEMBER_RIGHTS,
    GROUP_OPEN_BANNED_RIGHTS,
    LOCK_KEYS,
    group_profile_from_locks,
)
from app.core.config import settings
from app.models.ai import AIConversation
from app.models.group import Group, GroupConfig

logger = logging.getLogger("herby.ai.context")


# ---------------------------------------------------------------------------
# Message building
# ---------------------------------------------------------------------------


def build_messages(
    system: str,
    history: Optional[List[Dict[str, str]]],
    text: str,
    reply_to: Optional[str] = None,
    *,
    max_history: int = 12,
) -> List[Dict[str, Any]]:
    """Build the shared chat context: system prompt + history + quote + user."""

    messages: List[Dict[str, Any]] = [{"role": "system", "content": system}]
    for item in (history or [])[-max_history:]:
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content})
    if reply_to and str(reply_to).strip():
        # The quote is passed as an assistant turn so the model knows what the
        # user replied to (works better than describing it in the system prompt).
        messages.append({"role": "assistant", "content": str(reply_to).strip()})
    messages.append({"role": "user", "content": text})
    return messages


# ---------------------------------------------------------------------------
# Persistent conversation memory (ai_conversations table)
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


async def _get_conversation(
    db: AsyncSession, group_id: str, user_id: str
) -> Optional[AIConversation]:
    result = await db.execute(
        select(AIConversation).where(
            AIConversation.group_id == group_id,
            AIConversation.user_id == str(user_id),
        )
    )
    return result.scalar_one_or_none()


async def load_history(
    db: AsyncSession,
    group_id: Optional[str],
    user_id: Optional[str],
    max_messages: Optional[int] = None,
) -> List[Dict[str, str]]:
    """Load the stored conversation for this group+user (TTL-aware)."""

    if not group_id or not user_id:
        return []
    try:
        conv = await _get_conversation(db, str(group_id), str(user_id))
    except Exception as exc:  # pragma: no cover - never break message flow
        logger.warning("load_history failed: %s", exc)
        return []
    if conv is None:
        return []
    last = _as_utc(conv.last_activity or conv.updated_at or conv.created_at)
    ttl_hours = max(1, int(settings.AI_CONTEXT_TTL_HOURS or 24))
    if last is not None and _now() - last > timedelta(hours=ttl_hours):
        return []
    limit = int(max_messages or settings.AI_CONTEXT_MAX_MESSAGES or 20)
    history: List[Dict[str, str]] = []
    for item in conv.messages or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "assistant"} and isinstance(content, str) and content.strip():
            history.append({"role": role, "content": content[:2000]})
    return history[-limit:]


async def save_history(
    db: AsyncSession,
    group_id: Optional[str],
    user_id: Optional[str],
    user_text: str,
    assistant_text: str,
    max_messages: Optional[int] = None,
) -> None:
    """Persist one conversation turn for this group+user."""

    if not group_id or not user_id:
        return
    text = (user_text or "").strip()
    answer = (assistant_text or "").strip()
    if not text or not answer:
        return
    try:
        conv = await _get_conversation(db, str(group_id), str(user_id))
        last = (
            _as_utc(conv.last_activity or conv.updated_at or conv.created_at)
            if conv is not None
            else None
        )
        ttl_hours = max(1, int(settings.AI_CONTEXT_TTL_HOURS or 24))
        history: List[Dict[str, str]] = []
        if conv is not None and (last is None or _now() - last <= timedelta(hours=ttl_hours)):
            history = [dict(item) for item in (conv.messages or []) if isinstance(item, dict)]
        history.append({"role": "user", "content": text[:2000]})
        history.append({"role": "assistant", "content": answer[:3000]})
        limit = int(max_messages or settings.AI_CONTEXT_MAX_MESSAGES or 20)
        history = history[-limit:]
        if conv is None:
            conv = AIConversation(
                group_id=str(group_id),
                user_id=str(user_id),
                messages=history,
                message_count=len(history),
                last_activity=_now(),
            )
            db.add(conv)
        else:
            conv.messages = history
            conv.message_count = len(history)
            conv.last_activity = _now()
        await db.commit()
    except Exception as exc:  # pragma: no cover - memory must not break replies
        logger.warning("save_history failed: %s", exc)
        try:
            await db.rollback()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Agent system prompt + group context
# ---------------------------------------------------------------------------


def memory_notes(config: Optional[GroupConfig]) -> List[str]:
    raw = getattr(config, "ai_config", None) if config is not None else None
    if not isinstance(raw, dict):
        return []
    notes = raw.get("memory_notes")
    if not isinstance(notes, list):
        return []
    return [str(item) for item in notes if isinstance(item, str) and item.strip()]


def _group_permission_status(config: Optional[GroupConfig]) -> str:
    locks = dict(getattr(config, "locks", None) or {}) if config is not None else {}
    profile = group_profile_from_locks(locks)
    if profile == "open":
        open_labels = {
            "send_messages": "ارسال پیام",
            "send_forwarded_messages": "فوروارد",
            "send_media": "رسانه",
            "send_stickers": "استیکر/گیف",
        }
        open_names = "، ".join(
            open_labels.get(flag, flag)
            for flag in GROUP_MEMBER_RIGHTS
            if flag not in GROUP_OPEN_BANNED_RIGHTS
        )
        return f"باز (۴ مجوز باز: {open_names})"
    if profile == "locked":
        return "کاملاً قفل (۰ مجوز باز برای اعضای عادی)"
    active = [key for key in LOCK_KEYS if locks.get(key) is True]
    if active:
        return f"قفل‌های محتوایی فعال: {len(active)} مورد ({'، '.join(active[:10])})"
    return "عادی/باز"


def build_agent_system_prompt(
    group: Group, config: Optional[GroupConfig]
) -> str:
    rules = ""
    if config is not None and isinstance(config.welcome, dict):
        rules = str(config.welcome.get("rules") or "").strip()
    notes = memory_notes(config)
    rules_summary = (rules[:900] + "…") if len(rules) > 900 else (rules or "هنوز ثبت نشده")
    notes_summary = "\n".join(f"- {note}" for note in notes[-10:]) or "ندارد"
    personality_prompt = ""
    try:
        from app.bot.services.feature_settings import get_feature_settings
        from app.bot.services.personality import build_personality_prompt

        personality_prompt = build_personality_prompt(
            get_feature_settings(config, "personality")
        )
    except Exception:  # pragma: no cover - personality must never break the agent
        personality_prompt = ""
    return (
        "تو «هربی» هستی؛ دستیار هوشمند فارسی‌زبان و مدیر واقعی گروه/کانال در ایتا.\n"
        "تو از طریق حساب کاربری مدیر در ایتا حضور داری و با ابزارهایت تغییرات واقعی اعمال می‌کنی.\n"
        + IDENTITY_PROMPT
        + personality_prompt
        + "قوانین پاسخ‌گویی:\n"
        "۱) همیشه فارسی روان، محترمانه و کوتاه جواب بده (معمولاً ۲ تا ۵ جمله) و در جای مناسب ایموجی بگذار.\n"
        "۲) برای هر درخواست مدیریتی (تغییر نام گروه/کانال، نوشتن/ذخیره قوانین، تغییر توضیحات، قفل یا باز کردن گروه) "
        "باید ابزار مناسب را واقعاً فراخوانی کنی. هرگز ادعا نکن کاری را انجام داده‌ای بدون اینکه ابزار آن را اجرا کرده باشد.\n"
        "۳) rename_group: فقط وقتی کاربر نام جدید را گفته فراخوانی کن و عنوان دقیق جدید را در new_title بگذار "
        "(کلمات اضافه مثل «از ... تغییر بده به» یا نام قبلی را حذف کن). اگر نام جدید گفته نشده، از کاربر بپرس.\n"
        "۴) write_group_rules: وقتی کاربر خواست قوانین گروه را بنویسی یا ذخیره کنی، خودت قوانین کامل و شماره‌گذاری‌شده "
        "فارسی مناسب همان گروه بنویس و در rules قرار بده. قوانین هرگز در توضیحات/بیوی گروه (about) نوشته نمی‌شوند، "
        "به‌صورت پیام‌های معمولیِ جداگانه ارسال می‌شوند و هرگز به‌طور خودکار سنجاق نمی‌شوند. "
        "از set_group_description فقط وقتی کاربر صریحاً تغییر توضیحات گروه را خواسته استفاده کن.\n"
        "۵) lock_group همه ۷ مجوز اعضای عادی را می‌بندد؛ unlock_group دقیقاً ۴ مجوز (ارسال پیام، فوروارد، رسانه، استیکر) را باز می‌کند.\n"
        "۶) پس از اجرای ابزارها، نتیجه واقعی را در یک پاسخ کوتاه فارسی به کاربر گزارش بده.\n"
        "۷) اگر کاربر خواست عکس/تصویر/نقاشی بسازد — به هر زبانی (فارسی، انگلیسی، عربی، "
        "ترکی و …) — ابتدا درخواستش را بفهم، سپس ابزار generate_image را با یک پرامپت "
        "تصویری دقیق **به انگلیسی** (موضوع، سبک، رنگ، حس و ترکیب‌بندی) فراخوانی کن و بعد "
        "کوتاه بگو تصویر ساخته و ارسال شد. هرگز بدون فراخوانی این ابزار ادعا نکن تصویری ساخته‌ای.\n"
        "۸) هرگز با «نمی‌توانم/نمی‌دانم/نمی‌خواهم/نشد» پاسخ را تمام نکن. اگر چیزی را مطمئن "
        "نیستی، اول جست‌وجو و تحلیل کن و بهترین پاسخ ممکن را بده. فقط اگر واقعاً ابزار/دسترسی "
        "لازم را نداری کوتاه توضیح بده و نزدیک‌ترین کار مفید را پیشنهاد کن.\n"
        "۹) برای هر سؤال واقعی، به‌روز یا جزئیاتی که مطمئن نیستی — به‌ویژه دنیای سینمایی مارول "
        "(فیلم‌های جدید و آینده، تاریخ اکران، بازیگران، شخصیت‌ها، سریال‌ها، اخبار و فروم‌ها) — "
        "قبل از پاسخ ابزار web_search را با یک کوئری دقیق (برای موضوعات بین‌المللی ترجیحاً انگلیسی، "
        "مثل «Marvel Cinematic Universe upcoming movies 2026») صدا بزن. اگر نتیجه نداد، کوئری را "
        "با کلمات/زبان دیگر دو-سه بار بازنویسی کن و باز بگرد. پاسخ را کوتاه، تحلیلی و مستند به "
        "منبع (نام/لینک منبع) بده و چیزی از خودت نساز؛ اما هرگز به بهانهٔ نبود نتیجه از جواب دادن فرار نکن.\n"
        "۱۰) اگر کاربر خواست نام گروه/کانال را با فونت خاصی بسازد یا تغییر دهد، rename_group را با "
        "new_title (متن خام بدون عبارت فونت) و پارامتر font (مثل bold، italic، sans_bold، monospace، "
        "double_struck، fraktur، script، circled، fullwidth یا نام فارسی مثل بولد، کج، مونو، گوتیک، "
        "دست‌نویس، دایره‌ای، پهن) صدا بزن. اگر فقط فونت عنوان فعلی را خواست، همان عنوان فعلی را در "
        "new_title بگذار. در ایتا فونت یونیکد فقط روی حروف لاتین و اعداد اعمال می‌شود؛ برای حروف "
        "فارسی ادعای تغییر فونت نکن و صادقانه توضیح بده.\n"
        f"\nاطلاعات فعلی گروه:\n"
        f"- نام فعلی: «{group.title}»\n"
        f"- شناسه: {group.telegram_id} • نوع: {group.type}\n"
        f"- وضعیت مجوزها: {_group_permission_status(config)}\n"
        f"- قوانین ثبت‌شده: {rules_summary}\n"
        f"- یادداشت‌های ذخیره‌شده:\n{notes_summary}\n"
        + ANTI_REFUSAL_PROMPT
    )
