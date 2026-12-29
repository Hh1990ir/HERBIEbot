"""Shared tool registry for the Herby agent (single local Ollama engine).

Management tools (rename, rules, description, lock/unlock) stay permission
gated; rules never touch the group bio/about and are never auto-pinned.
Image generation is delegated to the isolated media image service.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services.fonts import apply_font, supported_font_names
from app.bot.services.locks import (
    LOCK_KEYS,
    apply_group_lock_state,
)
from app.models.group import Group, GroupConfig

logger = logging.getLogger("herby.ai.tools")

_MAX_ABOUT_CHARS = 250
_MAX_RULES_CHARS = 3500
_MAX_NOTE_CHARS = 500
_MAX_NOTES = 25


TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "rename_group",
            "description": (
                "Rename the actual Eitaa group/channel title. Only call this when "
                "the user explicitly provided the new title or asked to restyle the "
                "current title with a font. Extract just the new title (without old "
                "title, extra words or the font phrase). If the user asks for a "
                "specific font/style, pass its name in font; if only restyling the "
                "current title, put the current title in new_title."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "new_title": {
                        "type": "string",
                        "description": "The exact new title for the group/channel (without font styling).",
                    },
                    "font": {
                        "type": "string",
                        "description": (
                            "Optional Unicode font/style requested by the user, e.g. "
                            "bold, italic, bold_italic, sans, sans_bold, monospace, "
                            "double_struck, fraktur, bold_fraktur, script, bold_script, "
                            "circled, fullwidth, plain (or Persian aliases like بولد، کج، "
                            "مونو، گوتیک، دست‌نویس، دایره‌ای، پهن)."
                        ),
                    },
                },
                "required": ["new_title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the live web for current or factual information: new movies, "
                "Marvel Cinematic Universe news/cast/release dates, forums, sports, "
                "or anything you are not certain about. Returns titles, snippets and "
                "source URLs to cite in the reply. Prefer an English query for "
                "international topics like Marvel."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "A concise web search query (Persian or English).",
                    },
                    "max_results": {
                        "type": "integer",
                        "description": "How many results to fetch (1-10, default 5).",
                        "minimum": 1,
                        "maximum": 10,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": (
                "Create an image from a text description and send it to the group. "
                "Call this whenever the user asks you to create/make/draw/generate an "
                "image, picture, photo, painting, drawing, illustration, poster or "
                "artwork — in Persian, English or ANY other language. First understand "
                "the request, then write ONE clear, detailed ENGLISH image prompt "
                "(subject, characters, style, colours, mood, lighting, composition); put "
                "it in prompt. Never say an image was created without calling this tool."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": (
                            "A single detailed ENGLISH description of the image to draw "
                            "(what it shows, its style, colours, mood and composition)."
                        ),
                    },
                    "caption": {
                        "type": "string",
                        "description": (
                            "Optional short Persian caption to attach to the image. "
                            "Leave empty to use the default caption."
                        ),
                    },
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_group_rules",
            "description": (
                "Write and save the group's rules in Persian (numbered list) and "
                "queue them as separate ordinary group messages. Never edits the "
                "group bio/about/description and never pins anything."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "rules": {
                        "type": "string",
                        "description": "Complete Persian rules text, numbered lines.",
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
            "description": (
                "Change the actual Eitaa group/channel description (about/bio) ONLY "
                "when the user explicitly asks for the description itself. Never "
                "use for group rules."
            ),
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
]

_MANAGEMENT_TOOLS = {
    "rename_group",
    "write_group_rules",
    "set_group_description",
    "lock_group",
    "unlock_group",
}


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


async def execute_tool(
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
        font_name = args.get("font") or args.get("font_style") or args.get("style")
        raw_title = _clean_title(args.get("new_title") or args.get("title"))
        if not raw_title and font_name:
            raw_title = _clean_title(group.title)
        if not raw_title:
            return {
                "ok": False,
                "message": "نام جدید گروه مشخص نشده است؛ از کاربر بپرس.",
                "detail": {"error": "missing_new_title"},
                "actions": [],
            }
        font_result: Optional[Dict[str, Any]] = None
        new_title = raw_title
        if font_name:
            font_result = apply_font(raw_title, font_name)
            if not font_result.get("ok"):
                return {
                    "ok": False,
                    "message": str(font_result.get("message") or "اعمال فونت ممکن نشد."),
                    "detail": {
                        "error": font_result.get("error"),
                        "font": font_result.get("font"),
                        "supported_fonts": supported_font_names(),
                    },
                    "actions": [],
                }
            new_title = str(font_result.get("text") or raw_title)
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
        message = f"نام گروه از «{old_title}» به «{new_title}» تغییر کرد و در ایتا اعمال می‌شود."
        if font_result is not None and font_result.get("partial"):
            message += (
                " فونت روی حروف لاتین/اعداد اعمال شد؛ حروف فارسی در ایتا فونت جداگانه ندارند."
            )
        detail: Dict[str, Any] = {"old_title": old_title, "new_title": new_title}
        if font_result is not None:
            detail.update(
                {
                    "font": font_result.get("font"),
                    "font_converted": font_result.get("converted"),
                    "font_partial": font_result.get("partial"),
                    "font_unsupported_chars": font_result.get("unsupported_chars"),
                }
            )
        return {
            "ok": True,
            "message": message,
            "detail": detail,
            "actions": [action],
        }

    if tool == "web_search":
        query = " ".join(str(args.get("query") or args.get("q") or "").split()).strip()
        if not query:
            return {
                "ok": False,
                "message": "عبارت جستجو خالی است.",
                "detail": {"error": "empty_query"},
                "actions": [],
            }
        max_results: Optional[int] = None
        try:
            if args.get("max_results") is not None:
                max_results = max(1, min(10, int(args.get("max_results"))))
        except (TypeError, ValueError):
            max_results = None
        try:
            from app.bot.services import web_services

            result = await web_services.search_web(
                db,
                query[:300],
                group=group,
                config=config,
                max_results=max_results,
                commit=True,
            )
        except Exception as exc:
            logger.warning("web_search tool failed: %s", exc)
            return {
                "ok": False,
                "message": f"جستجوی وب ناموفق بود: {str(exc)[:200]}",
                "detail": {"error": "search_failed", "query": query[:300]},
                "actions": [],
            }
        if not result.get("ok"):
            return {
                "ok": False,
                "message": "جستجوی وب ناموفق بود: "
                + str(result.get("message") or result.get("error") or "خطای نامشخص"),
                "detail": {
                    "error": result.get("error"),
                    "query": query[:300],
                    "provider_status": result.get("provider_status"),
                },
                "actions": [],
            }
        items = [item for item in (result.get("results") or []) if isinstance(item, dict)]
        lines = [
            f"نتیجه جستجوی وب برای «{query[:300]}» (منبع: {result.get('provider') or 'web'}"
            + ("، نتیجه کش‌شده" if result.get("cached") else "")
            + ("، نتیجه کهنه" if result.get("stale") else "")
            + "):"
        ]
        for index, item in enumerate(items[: max_results or 5], start=1):
            title = str(item.get("title") or "بدون عنوان").strip()
            snippet = str(item.get("snippet") or "").strip()[:350]
            url = str(item.get("url") or "").strip()
            lines.append(f"{index}. {title}")
            if snippet:
                lines.append(f"   {snippet}")
            if url:
                lines.append(f"   منبع: {url}")
        return {
            "ok": True,
            "message": "\n".join(lines),
            "detail": {
                "query": query[:300],
                "provider": result.get("provider"),
                "results": items[: max_results or 5],
                "urls": result.get("urls") or [],
                "fetched_at": result.get("fetched_at"),
                "cached": bool(result.get("cached")),
                "stale": bool(result.get("stale")),
                "count": len(items),
            },
            "actions": [],
        }

    if tool == "generate_image":
        prompt = " ".join(
            str(args.get("prompt") or args.get("description") or "").split()
        ).strip()
        if not prompt:
            return {
                "ok": False,
                "message": "برای ساخت تصویر یک توضیح مشخص لازم است؛ از کاربر بپرس چه تصویری می‌خواهد.",
                "detail": {"error": "empty_prompt"},
                "actions": [],
            }
        from app.bot.services import subscriptions as subscriptions_service

        if not subscriptions_service.group_feature(config, "image_gen"):
            return {
                "ok": False,
                "message": (
                    "🔒 ساخت تصویر با هوش مصنوعی از پرامپت کاربر در پلن نقره‌ای و "
                    "طلایی فعال است."
                ),
                "detail": {"error": "image_gen_locked"},
                "actions": [],
            }
        from app.bot.services import media as media_service

        caption = str(args.get("caption") or "").strip() or None
        result = await media_service.generate_image(
            db,
            group,
            config,
            prompt,
            caption=caption,
            from_reply=False,
            commit=True,
        )
        action = result.get("action")
        if not result.get("ok") or not action:
            return {
                "ok": False,
                "message": str(result.get("caption") or "🎨 ساخت تصویر ناموفق بود."),
                "detail": dict(result.get("detail") or {}),
                "actions": [],
            }
        return {
            "ok": True,
            "message": str(
                result.get("caption") or "🎨 تصویر ساخته شد و برای ارسال آماده است."
            ),
            "detail": dict(result.get("detail") or {}),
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
        from app.bot.services import rules as rules_service

        saved = await rules_service.save_rule(
            db,
            group,
            rules,
            actor="herby_agent",
            config=config,
            source="agent",
            commit=True,
        )
        if not saved.get("ok"):
            return {
                "ok": False,
                "message": "ذخیره قوانین ناموفق بود.",
                "detail": {"error": saved.get("error") or "save_failed"},
                "actions": [],
            }
        sent = await rules_service.send_rules(
            db,
            group,
            actor="herby_agent",
            resend=False,
            config=config,
            source="agent",
            commit=True,
        )
        queued = int(sent.get("queued") or 0)
        failed = int(sent.get("failed") or 0)
        parts = len(sent.get("parts") or [])
        return {
            "ok": True,
            "message": (
                f"قوانین گروه در هربی ذخیره شد و {queued} پیام معمولیِ جداگانه "
                f"({parts} بخش) در صف پل ایتا قرار گرفت؛ تحویل پس از نتیجه پل تأیید می‌شود. "
                "توضیحات گروه تغییر نکرد و پیام سنجاق نشد."
                if queued
                else "قوانین گروه در هربی ذخیره شد، اما صف ارسال پل ناموفق بود."
            ),
            "detail": {
                "rules_chars": len(rules),
                "version": (saved.get("rule") or {}).get("version"),
                "queued": queued,
                "failed": failed,
                "parts": parts,
                "delivery_verified": False,
                "bio_modified": False,
                "auto_pinned": False,
            },
            "actions": [],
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

    return {
        "ok": False,
        "message": f"ابزار ناشناخته: {tool}",
        "detail": {"error": "unknown_tool", "tool": tool},
        "actions": [],
    }


# Backward-compatible alias for internal/test imports.
_execute_tool = execute_tool
