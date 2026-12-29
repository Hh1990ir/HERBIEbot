"""Shared "answer, don't refuse" style guidance for every Herby AI surface.

The user asked Herby (local Gemma 4) to stop giving dead-end answers such as
«نمی‌توانم»/«نمی‌دانم»/«نمی‌خواهم»/«نشد» and instead to search, look things up,
analyse and then answer.  This module provides the appended system prompt, a
conservative detector for *knowledge* refusals (never management/permission
refusals) and a one-shot "go search" nudge used to retry a dead-end reply.

Honesty is preserved: the guidance asks the model to try hard and to synthesise
an answer, but never to fabricate facts or claim a real action was performed.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Optional

# Appended to every system prompt (group agent, group chat, dashboard chat,
# simulator and PV).  Kept in Persian so it blends with the other prompts.
ANTI_REFUSAL_PROMPT = (
    "سبک پاسخ‌گویی (مهم):\n"
    "- هرگز با جمله‌های بسته و ناامیدکننده مثل «نمی‌توانم»، «نمی‌دانم»، «نمی‌خواهم»، "
    "«نشد»، «امکان ندارد» یا مشابهش پاسخ را تمام نکن. تو باید تا حد ممکن تلاش کنی و "
    "کاربر را با جواب مفید تنها بگذاری.\n"
    "- اگر موضوع روز، خبر، قیمت، تاریخ، شخصیت، رویداد یا هر چیز نامطمئنی است، اول با "
    "ابزار web_search جست‌وجو کن؛ اگر نتیجه نداد، کوئری را با کلمات و زبان دیگر "
    "(فارسی و انگلیسی) دو-سه بار بازنویسی کن و باز بگرد.\n"
    "- بعد از جمع‌آوری اطلاعات، خودت تحلیل کن، جمع‌بندی کن و پاسخ روشن و مفید بده. "
    "اگر داده‌ها ناقص بود، فرض‌ها/گزینه‌ها را بیان کن و «بهترین پاسخ ممکن» را بده، نه اینکه از جواب دادن فرار کنی.\n"
    "- فقط زمانی که واقعاً ابزار/دسترسی لازم را نداری (مثلاً این کار فقط در گروه و توسط مدیر انجام می‌شود) "
    "کوتاه توضیح بده که چرا، و بلافاصله نزدیک‌ترین کارِ مفیدی که می‌توانی انجام دهی را پیشنهاد بده.\n"
    "- صادق باش: جواب ساختگی نساز و ادعا نکن کار واقعی انجام شده؛ اما هرگز به بهانهٔ صداقت از تلاش و جست‌وجو دست نکش.\n"
)

# A short user-turn nudge appended when the model produced a dead-end reply.
SEARCH_RETRY_NUDGE = (
    "پاسخ قبلی ناامیدکننده بود. دوباره تلاش کن: لازم است حتماً با جست‌وجوی وب "
    "(web_search) موضوع را بررسی کنی، کوئری را خودت دقیق و چندباره بازنویسی کنی "
    "(فارسی و انگلیسی)، اطلاعات را تحلیل کنی و یک پاسخ کامل و مفید بدهی. "
    "از جمله‌هایی مثل «نمی‌توانم/نمی‌دانم/نشد» استفاده نکن."
)

_REFUSAL_REPLY = (
    "این موضوع را نمی‌توانم نادیده بگیرم؛ بگذار تلاش کنم و هر چه در توان دارم انجام دهم. 🙌"
)

# Compact Persian/Latin refusal fragments (ZWNJ/space/diacritics stripped).
_REFUSAL_FRAGMENTS = (
    "نمیتوانم",
    "نمیتونم",
    "نمیتوان",
    "نمیخواهم",
    "نمیخوام",
    "نمیدانم",
    "نمیدونم",
    "قادرنیستم",
    "نمیتونمکمک",
    "اطلاعیندارم",
    "اطلاعندارم",
    "اطلاعدقیقیندارم",
    "نمیتوانمکمککنم",
    "امکانپذیرنیست",
    "امکانندارد",
    "غیرممکن",
    "متاسفانهنمیدانم",
    "icannot",
    "icant",
    "idontknow",
    "iamunable",
    "unabletohelp",
    "iwont",
)

_PUNCT = re.compile(r"[.,؛;:!؟?«»\"'\-–—…\(\)\[\]]+")


def _compact(text: Optional[str]) -> str:
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", str(text))
    for zw in ("\u200c", "\u200d", "\u200e", "\u200f", "\ufeff"):
        value = value.replace(zw, "")
    value = re.sub("[\u064b-\u0652\u0640]", "", value)
    value = value.replace("ي", "ی").replace("ك", "ک").replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    value = _PUNCT.sub("", value)
    value = re.sub(r"\s+", "", value)
    return value.lower()


def looks_like_knowledge_refusal(text: Optional[str]) -> bool:
    """Heuristic: True when a reply is a dead-end *knowledge* refusal.

    Deliberately conservative: it only matches the classic give-up phrases so a
    legitimate permission/management explanation («این کار فقط در گروه…») does
    **not** trigger a search retry.
    """

    compact = _compact(text)
    if not compact:
        return False
    # A bare "نشد" is a refusal only in a very short reply.
    if compact == "نشد" or (len(compact) <= 24 and "نشد" in compact):
        return True
    return any(fragment in compact for fragment in _REFUSAL_FRAGMENTS)


def graceful_retry_fallback() -> str:
    """A non-refusing fallback used only if the retry itself fails."""

    return _REFUSAL_REPLY
