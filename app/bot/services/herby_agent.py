"""Agentic tool planner + persistent conversation memory for Herby.

The deterministic command parser only handles short standalone commands.
Longer addressed natural-language requests reach :func:`run_agent`, which
lets a tool-capable cloud model (NVIDIA NIM / OpenCode / OpenAI-compatible,
Ollama as fallback) plan and execute real Eitaa management actions such as
renaming the group/channel, writing and saving rules, and locking/opening the
group.  Conversation turns are persisted in ``ai_conversations``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services.locks import (
    GROUP_MEMBER_RIGHTS,
    GROUP_OPEN_BANNED_RIGHTS,
    LOCK_KEYS,
    apply_group_lock_state,
    group_profile_from_locks,
)
from app.core.config import settings
from app.models.ai import AIConversation
from app.models.group import Group, GroupConfig

logger = logging.getLogger("herby.agent")

_MAX_ABOUT_CHARS = 250
_MAX_RULES_CHARS = 3500
_MAX_NOTE_CHARS = 500
_MAX_NOTES = 25


@dataclass
class AgentResult:
    reply: str
    applied: bool = False
    actions: List[Dict[str, Any]] = field(default_factory=list)
    detail: Dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Persistent memory (ai_conversations table)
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
# Tool schemas
# ---------------------------------------------------------------------------


TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "rename_group",
            "description": (
                "Rename the actual Eitaa group/channel title. Only call this when "
                "the user explicitly provided the new title; extract just the new "
                "title (without old title or extra words)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "new_title": {
                        "type": "string",
                        "description": "The exact new title for the group/channel.",
                    }
                },
                "required": ["new_title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_group_rules",
            "description": (
                "Write and save the group's rules in Persian (numbered list) and "
                "publish them as the Eitaa group description."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "rules": {
                        "type": "string",
                        "description": "Complete Persian rules text, numbered lines.",
                    },
                    "apply_to_about": {
                        "type": "boolean",
                        "description": "Also set the Eitaa group description (about) to these rules. Defaults to true.",
                    },
                },
                "required": ["rules"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_group_description",
            "description": "Change the actual Eitaa group/channel description (about/bio).",
            "parameters": {
                "type": "object",
                "properties": {
                    "about": {
                        "type": "string",
                        "description": "New description text (max 250 characters).",
                    }
                },
                "required": ["about"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lock_group",
            "description": (
                "Fully close the group: ban all 7 normal-member permissions "
                "(send messages, forwards, media, stickers/GIFs, invite users, "
                "view participants, embed links)."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "unlock_group",
            "description": (
                "Open the group with Eitaa's normal open profile: exactly 4 member "
                "permissions open (send messages, forwards, media, stickers/GIFs)."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember_note",
            "description": "Save a long-term group note/preference in Herby's persistent memory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "note": {
                        "type": "string",
                        "description": "Short note to remember for future requests (Persian).",
                    }
                },
                "required": ["note"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": (
                "Create a brand-new image from a text prompt with NVIDIA NIM "
                "(FLUX.2 Klein) and send it to the group as a photo. Call this "
                "whenever the user asks to draw, make, create or generate a "
                "picture/image/photo. Write a clear visual prompt (English "
                "works best: subject, setting, style, lighting). Never use "
                "sexual, violent or otherwise unsafe subjects."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Detailed visual description of the image to generate.",
                    },
                    "caption": {
                        "type": "string",
                        "description": "Optional short Persian caption shown under the photo.",
                    },
                },
                "required": ["prompt"],
            },
        },
    },
]

_MANAGEMENT_TOOLS = {
    "rename_group",
    "write_group_rules",
    "set_group_description",
    "lock_group",
    "unlock_group",
}


# ---------------------------------------------------------------------------
# Group context + system prompt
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
    return (
        "تو «هربی» هستی؛ دستیار هوشمند فارسی‌زبان و مدیر واقعی گروه/کانال در ایتا.\n"
        "تو از طریق حساب کاربری مدیر در ایتا حضور داری و با ابزارهایت تغییرات واقعی اعمال می‌کنی.\n"
        "قوانین پاسخ‌گویی:\n"
        "۱) همیشه فارسی روان، محترمانه و کوتاه جواب بده (معمولاً ۲ تا ۵ جمله) و در جای مناسب ایموجی بگذار.\n"
        "۲) برای هر درخواست مدیریتی (تغییر نام گروه/کانال، نوشتن/ذخیره قوانین، تغییر توضیحات، قفل یا باز کردن گروه) "
        "باید ابزار مناسب را واقعاً فراخوانی کنی. هرگز ادعا نکن کاری را انجام داده‌ای بدون اینکه ابزار آن را اجرا کرده باشد.\n"
        "۳) rename_group: فقط وقتی کاربر نام جدید را گفته فراخوانی کن و عنوان دقیق جدید را در new_title بگذار "
        "(کلمات اضافه مثل «از ... تغییر بده به» یا نام قبلی را حذف کن). اگر نام جدید گفته نشده، از کاربر بپرس.\n"
        "۴) write_group_rules: وقتی کاربر خواست قوانین گروه را بنویسی یا ذخیره کنی، خودت قوانین کامل و شماره‌گذاری‌شده "
        "فارسی مناسب همان گروه بنویس و در rules قرار بده.\n"
        "۵) lock_group همه ۷ مجوز اعضای عادی را می‌بندد؛ unlock_group دقیقاً ۴ مجوز (ارسال پیام، فوروارد، رسانه، استیکر) را باز می‌کند.\n"
        "۶) پس از اجرای ابزارها، نتیجه واقعی را در یک پاسخ کوتاه فارسی به کاربر گزارش بده.\n"
        "۷) اگر کاربر خواست عکس/تصویر/نقاشی بسازد، ابزار generate_image را با یک پرامپت "
        "تصویری دقیق (ترجیحاً انگلیسی) فراخوانی کن و بعد کوتاه بگو تصویر ساخته و ارسال شد.\n"
        "۸) اگر پاسخ عمومی را نمی‌دانی صادقانه بگو «اطلاع دقیقی ندارم» و حدس نزن.\n"
        f"\nاطلاعات فعلی گروه:\n"
        f"- نام فعلی: «{group.title}»\n"
        f"- شناسه: {group.telegram_id} • نوع: {group.type}\n"
        f"- وضعیت مجوزها: {_group_permission_status(config)}\n"
        f"- قوانین ثبت‌شده: {rules_summary}\n"
        f"- یادداشت‌های ذخیره‌شده:\n{notes_summary}\n"
    )


# ---------------------------------------------------------------------------
# Tool execution
# ---------------------------------------------------------------------------


def _clean_title(value: Any) -> str:
    text = " ".join(str(value or "").split()).strip().strip("«»\"'“”`")
    return text


def _clean_rules(value: Any) -> str:
    if isinstance(value, list):
        lines = [str(item).strip() for item in value if str(item).strip()]
        text = "\n".join(
            line if line[:2].strip().rstrip(".").isdigit() or line.startswith(("۱", "۲", "۳", "۴", "۵", "۶", "۷", "۸", "۹", "•", "-", "*"))
            else f"{index}. {line}"
            for index, line in enumerate(lines, start=1)
        )
    elif isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False, indent=2)
    else:
        text = str(value or "")
    return text.strip()


async def _execute_tool(
    db: AsyncSession,
    group: Group,
    config: Optional[GroupConfig],
    name: str,
    args: Dict[str, Any],
    *,
    allow_management: bool,
) -> Dict[str, Any]:
    tool = str(name or "").strip()
    args = args if isinstance(args, dict) else {}

    if tool in _MANAGEMENT_TOOLS and not allow_management:
        return {
            "ok": False,
            "message": "⛔️ فقط مدیران گروه اجازه اجرای این درخواست مدیریتی را دارند.",
            "detail": {"error": "permission_denied", "tool": tool},
            "actions": [],
        }

    if tool == "rename_group":
        new_title = _clean_title(args.get("new_title") or args.get("title"))
        if not new_title:
            return {
                "ok": False,
                "message": "نام جدید گروه مشخص نشده است؛ از کاربر بپرس.",
                "detail": {"error": "missing_new_title"},
                "actions": [],
            }
        if len(new_title) > 128:
            return {
                "ok": False,
                "message": "نام جدید بیش از ۱۲۸ کاراکتر است؛ نام کوتاه‌تری انتخاب کن.",
                "detail": {"error": "title_too_long"},
                "actions": [],
            }
        old_title = group.title
        group.title = new_title
        await db.commit()
        action = {"action": "edit_title", "title": new_title}
        return {
            "ok": True,
            "message": f"نام گروه از «{old_title}» به «{new_title}» تغییر کرد و در ایتا اعمال می‌شود.",
            "detail": {"old_title": old_title, "new_title": new_title},
            "actions": [action],
        }

    if tool == "write_group_rules":
        rules = _clean_rules(args.get("rules"))
        if not rules:
            return {
                "ok": False,
                "message": "متن قوانین خالی است؛ قوانین کامل فارسی بنویس.",
                "detail": {"error": "empty_rules"},
                "actions": [],
            }
        rules = rules[:_MAX_RULES_CHARS]
        if config is None:
            return {
                "ok": False,
                "message": "تنظیمات گروه پیدا نشد.",
                "detail": {"error": "config_missing"},
                "actions": [],
            }
        welcome = dict(config.welcome or {})
        welcome["rules"] = rules
        welcome["rules_updated_at"] = _now().isoformat()
        config.welcome = welcome
        await db.commit()
        apply_to_about = args.get("apply_to_about", True)
        if isinstance(apply_to_about, str):
            apply_to_about = apply_to_about.strip().lower() not in {"false", "0", "no", "خیر"}
        actions: List[Dict[str, Any]] = []
        published = False
        if apply_to_about:
            about = _clean_rules(args.get("about")) or rules
            about = about[:_MAX_ABOUT_CHARS]
            actions.append({"action": "edit_about", "about": about})
            published = True
        return {
            "ok": True,
            "message": (
                "قوانین گروه نوشته و در هربی ذخیره شد"
                + (" و برای توضیحات گروه در ایتا هم فرستاده می‌شود." if published else ".")
            ),
            "detail": {
                "rules_chars": len(rules),
                "published_to_about": published,
                "rules": rules,
            },
            "actions": actions,
        }

    if tool == "set_group_description":
        about = _clean_rules(args.get("about") or args.get("description") or args.get("text"))
        if not about:
            return {
                "ok": False,
                "message": "متن توضیحات گروه خالی است.",
                "detail": {"error": "empty_about"},
                "actions": [],
            }
        about = " ".join(about.split())[:_MAX_ABOUT_CHARS]
        return {
            "ok": True,
            "message": f"توضیحات گروه به «{about}» تغییر می‌کند.",
            "detail": {"about": about},
            "actions": [{"action": "edit_about", "about": about}],
        }

    if tool in {"lock_group", "unlock_group"}:
        locked = tool == "lock_group"
        if config is None:
            return {
                "ok": False,
                "message": "تنظیمات گروه پیدا نشد.",
                "detail": {"error": "config_missing"},
                "actions": [],
            }
        locks = apply_group_lock_state(
            config.locks, list(LOCK_KEYS), locked, full=True
        )
        config.locks = locks
        await db.commit()
        profile = "locked" if locked else "open"
        if locked:
            message = (
                "گروه کاملاً قفل شد؛ هر ۷ مجوز اعضای عادی (ارسال پیام، فوروارد، رسانه، "
                "استیکر/گیف، افزودن کاربر، مشاهده اعضا و درج لینک) بسته شد."
            )
        else:
            message = (
                "گروه باز شد؛ ۴ مجوز ارسال پیام، فوروارد، رسانه و استیکر/گیف باز شد و "
                "افزودن کاربر، مشاهده اعضا و درج لینک بسته ماند."
            )
        return {
            "ok": True,
            "message": message,
            "detail": {"profile": profile, "locks": locks},
            "actions": [
                {"action": "sync_locks", "locks": locks, "profile": profile}
            ],
        }

    if tool == "remember_note":
        note = " ".join(str(args.get("note") or args.get("text") or "").split()).strip()
        if not note:
            return {
                "ok": False,
                "message": "متن یادداشت خالی است.",
                "detail": {"error": "empty_note"},
                "actions": [],
            }
        note = note[:_MAX_NOTE_CHARS]
        if config is not None:
            ai_config = dict(config.ai_config or {})
            notes = [str(item) for item in (ai_config.get("memory_notes") or []) if isinstance(item, str)]
            if note not in notes:
                notes.append(note)
            ai_config["memory_notes"] = notes[-_MAX_NOTES:]
            config.ai_config = ai_config
            await db.commit()
        return {
            "ok": True,
            "message": "یادداشت در حافظه پایدار گروه ذخیره شد.",
            "detail": {"note": note},
            "actions": [],
        }

    if tool == "generate_image":
        from app.bot.services.image_gen import generate_image_for_command

        prompt = " ".join(
            str(args.get("prompt") or args.get("description") or args.get("text") or "").split()
        ).strip()
        caption = " ".join(str(args.get("caption") or "").split()).strip() or None
        if not prompt:
            return {
                "ok": False,
                "message": "توضیح تصویر خالی است؛ یک پرامپت تصویری دقیق بنویس.",
                "detail": {"error": "empty_image_prompt"},
                "actions": [],
            }
        outcome = await generate_image_for_command(
            prompt, caption=caption, from_reply=False
        )
        if not outcome.ok or not outcome.action:
            return {
                "ok": False,
                "message": outcome.caption,
                "detail": {"error": "image_generation_failed", "prompt": prompt},
                "actions": [],
            }
        detail = dict(outcome.detail or {})
        return {
            "ok": True,
            "message": "تصویر ساخته شد و برای ارسال به گروه آماده است.",
            "detail": detail,
            "actions": [outcome.action],
        }

    return {
        "ok": False,
        "message": f"ابزار ناشناخته: {tool}",
        "detail": {"error": "unknown_tool", "tool": tool},
        "actions": [],
    }


# ---------------------------------------------------------------------------
# Agent loop
# ---------------------------------------------------------------------------


def _plain_messages(
    system: str,
    history: Optional[List[Dict[str, str]]],
    text: str,
    reply_to: Optional[str],
) -> List[Dict[str, Any]]:
    messages: List[Dict[str, Any]] = [{"role": "system", "content": system}]
    for item in (history or [])[-12:]:
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content})
    if reply_to and reply_to.strip():
        messages.append({"role": "assistant", "content": reply_to.strip()})
    messages.append({"role": "user", "content": text})
    return messages


async def run_agent(
    db: AsyncSession,
    group: Optional[Group],
    config: Optional[GroupConfig],
    gateway: Any,
    text: str,
    *,
    history: Optional[List[Dict[str, str]]] = None,
    reply_to: Optional[str] = None,
    actor: Optional[Dict[str, Any]] = None,
    context: Optional[Dict[str, Any]] = None,
) -> AgentResult:
    """Plan and execute a natural-language request with tools + memory."""

    allow_management = True
    if isinstance(context, dict) and "is_admin" in context:
        allow_management = bool(context.get("is_admin"))

    if group is None:
        system = (
            "تو «هربی» هستی؛ دستیار فارسی‌زبان، خوش‌اخلاق و دقیق. "
            "همیشه فارسی روان و کوتاه جواب بده."
        )
    else:
        system = build_agent_system_prompt(group, config)

    messages = _plain_messages(system, history, text, reply_to)

    async def _plain_fallback(reason: str = "tools_unavailable") -> AgentResult:
        if hasattr(gateway, "chat"):
            reply = await gateway.chat(messages)
        else:  # pragma: no cover - defensive
            reply = "هوش مصنوعی در دسترس نیست."
        return AgentResult(
            reply=str(reply or "").strip(),
            applied=False,
            actions=[],
            detail={
                "agent": False,
                "fallback_reason": reason,
                "reply_to_used": bool(reply_to and reply_to.strip()),
                "provider": getattr(gateway, "last_provider", None),
                "model": getattr(gateway, "last_model", None),
            },
        )

    can_tools = (
        group is not None
        and config is not None
        and bool(getattr(settings, "AI_AGENT_ENABLED", True))
        and callable(getattr(gateway, "chat_with_tools", None))
        and bool(getattr(gateway, "has_providers", True))
    )
    if not can_tools:
        return await _plain_fallback()

    collected_actions: List[Dict[str, Any]] = []
    seen_actions: set[str] = set()
    executed_tools: Dict[str, Dict[str, Any]] = {}
    tool_trace: List[Dict[str, Any]] = []
    applied = False
    final_resp: Any = None
    deterministic_lines: List[str] = []
    provider: Optional[str] = None
    model: Optional[str] = None
    max_rounds = max(1, int(settings.AI_AGENT_MAX_TOOL_ROUNDS or 3))

    for round_index in range(max_rounds):
        try:
            resp = await gateway.chat_with_tools(
                messages,
                TOOL_DEFINITIONS,
                temperature=0.1,
            )
        except Exception as exc:
            logger.warning("Agent planning failed (%s): %s", round_index, exc)
            if round_index == 0:
                return AgentResult(
                    reply=(
                        "متأسفانه در حال حاضر ارتباط با سرویس هوش مصنوعی برقرار نشد. "
                        "لطفاً چند لحظه بعد دوباره تلاش کن. 🙏"
                    ),
                    applied=False,
                    actions=[],
                    detail={
                        "agent": True,
                        "error": str(exc)[:300],
                        "reply_to_used": bool(reply_to and reply_to.strip()),
                        "provider": None,
                    },
                )
            break
        provider = resp.provider or provider
        model = resp.model or model
        if not resp.tool_calls:
            final_resp = resp
            break

        # Persist the assistant's tool-call turn, then append tool results.
        assistant_msg: Dict[str, Any] = {
            "role": "assistant",
            "content": resp.text or "",
            "tool_calls": [
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": json.dumps(
                            call.get("arguments") or {}, ensure_ascii=False
                        ),
                    },
                }
                for call in resp.tool_calls
            ],
        }
        messages.append(assistant_msg)
        for call in resp.tool_calls:
            tool_name = call.get("name") or ""
            tool_args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
            call_key = tool_name + ":" + json.dumps(
                tool_args, sort_keys=True, ensure_ascii=False, default=str
            )
            cached = executed_tools.get(call_key)
            was_cached = bool(cached and cached.get("ok"))
            if was_cached:
                # Some models occasionally repeat the exact same tool call in
                # the next round; never execute a real Eitaa action twice.
                outcome = {
                    "ok": True,
                    "message": "این ابزار قبلاً با همین ورودی با موفقیت اجرا شده است.",
                    "detail": cached.get("detail") or {"duplicate_skipped": True},
                    "actions": [],
                }
            else:
                try:
                    outcome = await _execute_tool(
                        db,
                        group,
                        config,
                        tool_name,
                        tool_args,
                        allow_management=allow_management,
                    )
                except Exception as exc:
                    logger.exception("Tool %s failed", tool_name)
                    try:
                        await db.rollback()
                    except Exception:
                        pass
                    outcome = {
                        "ok": False,
                        "message": f"اجرای ابزار ناموفق بود: {exc}",
                        "detail": {"error": str(exc)[:200]},
                        "actions": [],
                    }
                if outcome.get("ok"):
                    executed_tools[call_key] = outcome
            if outcome.get("ok") and not was_cached:
                applied = True
                for action in outcome.get("actions") or []:
                    marker = json.dumps(action, sort_keys=True, ensure_ascii=False, default=str)
                    if marker not in seen_actions:
                        seen_actions.add(marker)
                        collected_actions.append(action)
                deterministic_lines.append(str(outcome.get("message") or ""))
            tool_trace.append(
                {
                    "name": tool_name,
                    "arguments": tool_args,
                    "ok": bool(outcome.get("ok")),
                    "message": outcome.get("message"),
                    "duplicate_skipped": was_cached,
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
            # No rounds left for another tool call: produce the final text.
            final_resp = None
            break

    reply = ""
    if final_resp is not None and getattr(final_resp, "text", None):
        reply = str(final_resp.text).strip()
    elif deterministic_lines:
        reply = "\n".join(line for line in deterministic_lines if line).strip()
    if not reply:
        if tool_trace:
            reply = "درخواست اجرا شد. ✅"
        else:
            reply = "متأسفانه پاسخی دریافت نشد. لطفاً دوباره تلاش کن. 🙏"

    return AgentResult(
        reply=reply,
        applied=applied,
        actions=collected_actions,
        detail={
            "agent": True,
            "provider": provider,
            "model": model,
            "tool_calls": [item["name"] for item in tool_trace],
            "tool_results": tool_trace,
            "reply_to_used": bool(reply_to and reply_to.strip()),
        },
    )
