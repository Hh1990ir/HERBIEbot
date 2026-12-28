"""Extended command parser for Parts 01-10 (Persian / English / Finglish).

This module is called by :func:`app.bot.handlers.natural.parse_natural` only
after every legacy command branch failed, so existing commands keep their
exact behavior.  It recognises the newer management/feature commands while
staying strict: free-form chat prose is never treated as a command.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from app.bot.handlers.natural import (
    ParsedCommand,
    _answer_normalize,
    _normalize,
    _strip_bot_address,
)

_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _clean_raw(text: str) -> str:
    value = (text or "").replace("ي", "ی").replace("ك", "ک")
    value = value.translate(_PERSIAN_DIGITS)
    value = re.sub(r"[ \t]+", " ", value)
    return value.strip().strip("«»\"'“”`").strip()


def _after_colon(raw: str) -> Optional[str]:
    parts = re.split(r"[:：]", raw, maxsplit=1)
    if len(parts) != 2:
        return None
    value = parts[1].strip()
    return value or None


def _result(intent: str, base: Dict[str, Any], **kwargs: Any) -> ParsedCommand:
    return ParsedCommand(intent=intent, **base, **kwargs)


def _match_range(text: str) -> Optional[str]:
    low = _normalize(text)
    low = _strip_bot_address(low)
    if re.search(r"(?:^|\s)(?:24\s*ساعت|بیست\s+و\s+چهار\s+ساعت)(?:\s|$)", low):
        return "24h"
    if "دیروز" in low:
        return "yesterday"
    if "امروز" in low:
        return "today"
    if re.search(r"(?:^|\s)(?:این\s+)?هفته(?:\s|$)", low) or "هفتگی" in low:
        return "week"
    if re.search(r"(?:^|\s)هفته\s+گذشته(?:\s|$)", low):
        return "last_week"
    if re.search(r"(?:^|\s)(?:این\s+)?ماه(?:\s|$)", low) or "ماهانه" in low:
        return "month"
    if re.search(r"(?:^|\s)ماه\s+گذشته(?:\s|$)", low):
        return "last_month"
    if "امسال" in low or re.search(r"(?:^|\s)(?:این\s+)?سال(?:\s|$)", low) or "سالانه" in low:
        return "year"
    if re.search(r"(?:^|\s)سال\s+گذشته(?:\s|$)", low):
        return "last_year"
    match = re.search(r"(\d{1,3})\s*روز(?:\s+اخیر|\s+گذشته)?", low)
    if match:
        return f"{int(match.group(1))}d"
    match = re.search(
        r"(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s*(?:تا|الی|-|—)\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2})",
        low,
    )
    if match:
        return f"custom:{match.group(1)}:{match.group(2)}"
    if low.strip() in {"24h", "today", "week", "month", "year", "yesterday"}:
        return low.strip()
    return None


def _parse_economy_category(normalized: str) -> Optional[str]:
    if any(word in normalized for word in ("دلار", "یورو", "درهم", "ارز", "پوند", "لیر")):
        return "currency"
    if any(word in normalized for word in ("طلا", "طلای", "سکه", "سکه‌ها")):
        if "سکه" in normalized and "طلا" not in normalized:
            return "coin"
        if "طلا" in normalized and "سکه" not in normalized:
            return "gold"
        return "gold"
    if "بورس" in normalized:
        return "bourse"
    return None


def parse_extended(raw: str, base: Dict[str, Any]) -> Optional[ParsedCommand]:
    """Return a :class:`ParsedCommand` for newer features, else ``None``."""

    original = (raw or "").strip()
    if not original:
        return None
    answer = _answer_normalize(original)
    normalized = _normalize(original)
    low = _strip_bot_address(normalized.casefold())
    compact = re.sub(r"\s+", "", low)

    # ------------------------------------------------------------------
    # Calendar: today / conversion
    # ------------------------------------------------------------------
    if re.fullmatch(
        r"(?:امروز\s+(?:چه\s+)?تاریخی(?:\s+است|\s+هست)?|تاریخ\s+امروز(?:\s+چیست|\s+چیه|\s+چند\s+است)?|"
        r"امروز\s+چند\s+(?:شمسی|مه|میلادی|مه\s+است|شنبه|یکشنبه)?(?:\s+است)?|تقویم|"
        r"تاریخ\s+شمسی\s+امروز|امروز\s+چندمه)",
        low,
    ):
        return _result("calendar_today", base)

    match = re.match(
        r"^\s*(?:تبدیل\s+تاریخ|تبدیل\s+به\s+شمسی|تبدیل\s+شمسی\s+به\s+میلادی|"
        r"تبدیل\s+میلادی\s+به\s+شمسی|شمسی\s+به\s+میلادی|میلادی\s+به\s+شمسی|"
        r"تاریخ\s+شمسی\s+(\d{4}[-/]\d{1,2}[-/]\d{1,2}))\s*[:：]?\s*(.+)$",
        answer,
    )
    if match:
        value = _clean_raw(match.group(2))
        if value:
            source = "auto"
            if "شمسی به میلادی" in low:
                source = "jalali"
            elif "میلادی به شمسی" in low:
                source = "gregorian"
            return _result("date_convert", base, text_arg=value, action=source)
    match = re.fullmatch(
        r"(?:تاریخ\s+شمسی\s+)?(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s+(?:را\s+)?تبدیل\s+کن",
        answer,
    )
    if match:
        return _result("date_convert", base, text_arg=match.group(1), action="auto")

    # ------------------------------------------------------------------
    # Translation (free text or reply-based)
    # ------------------------------------------------------------------
    match = re.match(
        r"^\s*(?:ترجمه|translate)(?:\s+(?:کن|کنید|بکن))?\s*(?:به|to)\s+"
        r"([A-Za-z\u0600-\u06FF]+)\s*[:：\-]?\s*([\s\S]+)$",
        answer,
        re.IGNORECASE,
    )
    if match:
        target = match.group(1).strip()
        text = match.group(2).strip()
        if text:
            return _result("translate_text", base, text_arg=text, text_arg2=target)
    match = re.match(
        r"^\s*(?:ترجمه|translate)(?:\s+(?:کن|کنید|بکن))?\s*[:：]\s*([\s\S]+)$",
        answer,
        re.IGNORECASE,
    )
    if match:
        text = match.group(1).strip()
        if text:
            return _result("translate_text", base, text_arg=text, text_arg2=None)
    match = re.match(
        r"^\s*(?:ترجمه|translate)(?:\s+(?:کن|کنید|بکن))?\s+([\s\S]+?)\s+"
        r"(?:به|to)\s+([A-Za-z\u0600-\u06FF]+)\s*$",
        answer,
        re.IGNORECASE,
    )
    if match:
        return _result(
            "translate_text", base, text_arg=match.group(1).strip(), text_arg2=match.group(2).strip()
        )
    if re.fullmatch(r"(?:ترجمه|translate)(?:\s+(?:کن|کنید|بکن))?", low):
        return _result("translate_text", base, text_arg=None, text_arg2=None)

    # ------------------------------------------------------------------
    # Colon image prompt («عکس بساز: ...») as a safety net
    # ------------------------------------------------------------------
    match = re.match(
        r"^\s*(?:(?:یه|یک)\s+)?(?:عکس|تصویر|نقاشی)\s*(?:از\s+)?(?:بساز|بکش|درست\s+کن)\s*[:：]\s*(.+)$",
        answer,
    )
    if match and match.group(1).strip():
        return _result("fun_image", base, text_arg=_clean_raw(match.group(1))[:500])
    match = re.match(
        r"^\s*(?:draw|generate|create)\s+(?:an?\s+)?(?:image|picture|photo)\s*[:：]\s*(.+)$",
        answer,
        re.IGNORECASE,
    )
    if match and match.group(1).strip():
        return _result("fun_image", base, text_arg=_clean_raw(match.group(1))[:500])

    # ------------------------------------------------------------------
    # Web search / news / weather with explicit topic / economy
    # ------------------------------------------------------------------
    match = re.match(
        r"^\s*(?:جستجو|جست‌وجو|سرچ|search|جستجوی\s+اینترنتی|جستجوی\s+وب|"
        r"در\s+اینترنت\s+(?:جستجو|جست‌وجو)\s+کن|جستجو\s+کن|جستجو\s+کنید)"
        r"(?:\s+(?:برای|درباره|در\s+مورد|کن|کنید|بکن))?\s*[:：]?\s*(.+)$",
        answer,
        re.IGNORECASE,
    )
    if match and match.group(1).strip():
        query = _clean_raw(match.group(1))
        if query not in {"کن", "کنید", "بکن", "برای", "درباره"}:
            return _result("web_search", base, text_arg=query)
    if re.fullmatch(r"(?:جستجو|جست‌وجو|سرچ|search)(?:\s+کن)?", low, re.IGNORECASE):
        return _result("web_search", base, text_arg=None)

    match = re.match(
        r"^\s*(?:اخبار|خبرهای|آخرین\s+اخبار|خبر)\s+(?:درباره|از|در\s+مورد|در)\s+(.+)$",
        answer,
    )
    if match and match.group(1).strip():
        return _result("fun_news", base, text_arg=_clean_raw(match.group(1)))

    match = re.match(
        r"^\s*(?:آخرین\s+اخبار|خبرهای)\s+(.+)$",
        answer,
    )
    if match and match.group(1).strip():
        return _result("fun_news", base, text_arg=_clean_raw(match.group(1)))

    # Economy rates (currency / gold / coin / bourse) with real provider labels.
    if re.fullmatch(
        r"(?:قیمت|نرخ)\s+(?:دلار|یورو|درهم|طلا|سکه|ارز|بورس|ارز\s+و\s+طلا|طلا\s+و\s+سکه|طلا\s+و\s+ارز)"
        r"(?:\s+امروز|\s+چند\s+است|\s+چقدر\s+است|\s+چنده)?",
        low,
    ) or re.fullmatch(
        r"(?:دلار|یورو|طلا|سکه|بورس)\s+(?:چند|چقدر|چنده)(?:\s+است)?",
        low,
    ):
        category = _parse_economy_category(low) or "all"
        return _result("economy_rates", base, text_arg=category)

    # ------------------------------------------------------------------
    # Entertainment: Quran, AI poem, content history
    # ------------------------------------------------------------------
    if re.fullmatch(
        r"(?:آیه\s+قرآن|قرآن|یک\s+آیه(?:\s+قرآن)?|آیه(?:\s+قرآن)?\s+بخوان|از\s+قرآن\s+بگو)(?:\s+بگو|\s+بخوان)?",
        low,
    ):
        return _result("fun_quran", base)

    match = re.match(
        r"^\s*(?:یه\s+|یک\s+)?(?:شعر|غزل|دوبیتی)\s*(?:بگو|بساز|بنویس|تولید\s+کن)?"
        r"(?:\s*(?:درباره|در\s+مورد|با\s+موضوع|با\s+سبک|به\s+سبک))\s*([:,،]?\s*)?(.+)$",
        answer,
    )
    if match and match.group(2).strip():
        return _result(
            "ai_poem", base, text_arg=_clean_raw(match.group(2)), text_arg2=None
        )
    match = re.match(
        r"^\s*(?:یه\s+|یک\s+)?(?:شعر|غزل|دوبیتی)\s*(?:بگو|بساز|بنویس|تولید\s+کن)?\s*[:：]\s*(.+)$",
        answer,
    )
    if match and match.group(1).strip():
        return _result("ai_poem", base, text_arg=_clean_raw(match.group(1)), text_arg2=None)
    if re.fullmatch(
        r"(?:یه\s+|یک\s+)?(?:شعر|غزل|دوبیتی)(?:\s+(?:بگو|بساز|بنویس|تولید\s+کن))?",
        low,
    ):
        return _result("ai_poem", base, text_arg=None, text_arg2=None)

    if re.fullmatch(
        r"(?:تاریخچه\s+(?:سرگرمی|محتوا|جوک|فال|شعر|قرآن)|آخرین\s+(?:جوک‌ها|فال‌ها|محتواها|شعرها))",
        low,
    ):
        return _result("content_history", base)

    # ------------------------------------------------------------------
    # Analytics reports / saved reports / member activity
    # ------------------------------------------------------------------
    match = re.match(r"^\s*(?:گزارش\s+آماری|گزارش\s+آمار|آمار\s+تفصیلی|گزارش\s+تحلیلی)(?:\s+(.+))?$", answer)
    if match:
        range_key = _match_range(match.group(1) or "24h") or "24h"
        return _result("analytics_report", base, text_arg=range_key)
    match = re.match(r"^\s*آمار\s+(.+)$", answer)
    if match and _match_range(match.group(1)):
        return _result("analytics_report", base, text_arg=_match_range(match.group(1)))
    match = re.match(
        r"^\s*(?:گزارش\s+(?:اعضا|فعالیت\s+اعضا|کاربران)|آمار\s+اعضا|فعال‌ترین\s+اعضا|اعضای\s+فعال)(?:\s+(.+))?$",
        answer,
    )
    if match:
        rest = match.group(1) or ""
        sort_by = "messages"
        if "اخطار" in rest or "تخلف" in rest:
            sort_by = "violations"
        elif "روز" in rest or "فعال" in rest:
            sort_by = "active_days"
        elif "امتیاز" in rest:
            sort_by = "reputation"
        range_key = _match_range(rest) or "week"
        return _result("member_report", base, text_arg=range_key, action=sort_by)
    if re.fullmatch(r"(?:لیست\s+)?گزارش(?:‌|های)?\s+ذخیره\s*شده", low):
        return _result("saved_reports_list", base)
    match = re.match(r"^\s*ذخیره\s+گزارش(?:\s+آماری)?\s*(?:با\s+نام|به\s+نام)?\s*[:：]?\s*(.+)$", answer)
    if match and match.group(1).strip():
        rest = _clean_raw(match.group(1))
        range_key = _match_range(rest) or "24h"
        name = re.sub(
            r"(?:بازه\s+)?(?:24\s*ساعت|امروز|این\s+هفته|هفته|این\s+ماه|ماه|امسال|سال|\d+\s*روز(?:\s+اخیر)?)",
            "",
            rest,
        ).strip(" :：-") or "گزارش"
        return _result("saved_report_save", base, text_arg=name, text_arg2=range_key)
    match = re.match(r"^\s*(?:نمایش|انتخاب|بازکردن)\s+گزارش\s+ذخیره\s*(?:شده)?\s*[:：]?\s*(.+)$", answer)
    if match and match.group(1).strip():
        return _result("saved_report_select", base, text_arg=_clean_raw(match.group(1)))
    match = re.match(r"^\s*حذف\s+گزارش\s+ذخیره\s*(?:شده)?\s*[:：]?\s*(.+)$", answer)
    if match and match.group(1).strip():
        return _result("saved_report_delete", base, text_arg=_clean_raw(match.group(1)))

    # ------------------------------------------------------------------
    # Curse-word cleanup (dashboard-managed word list)
    # ------------------------------------------------------------------
    if re.fullmatch(
        r"(?:پاک\s*سازی|پاکسازی|پاک\s*کردن|پاک\s*سازی\s*کلمات|حذف)"
        r"\s+(?:کلمه|کلمات|واژه|واژه\s*ها|واژه‌ها|کلمه\s*ها|کلمه‌ها|"
        r"فحش\s*ها|فحش‌ها|فحش|حرف\s*های\s*زشت|حرف‌های\s*زشت|کلمات\s*زشت)"
        r"(?:\s+(?:را|رو))?(?:\s+(?:کن|کنید|بکن|پاک\s*کن|حذف\s*کن))?",
        low,
    ):
        return _result("cleanup_curse_words", base)

    # ------------------------------------------------------------------
    # Security cleanup, violations history
    # ------------------------------------------------------------------
    match = re.match(
        r"^\s*(?:پاک‌سازی|پاکسازی|حذف|دیلیت)\s+(?:پیام‌های\s+|پیام\s+های\s+)?"
        r"(تبلیغات|تبلیغاتی|اسپم|تکراری‌ها|تکراری|گیف‌ها|گیف|لینک‌ها|لینک|"
        r"پیام‌های\s+همه|همه\s+پیام‌ها|همه)"
        r"(?:\s+از\s+(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s+تا\s+(\d{4}[-/]\d{1,2}[-/]\d{1,2}))?"
        r"(?:\s+(تایید|تأیید|تایید\s+می‌کنم|قطعی|تاییدشده))?\s*$",
        answer,
    )
    if match:
        raw_cat = match.group(1)
        category = {
            "تبلیغات": "ads", "تبلیغاتی": "ads", "اسپم": "spam",
            "تکراری‌ها": "repeat", "تکراری": "repeat",
            "گیف‌ها": "gif", "گیف": "gif",
            "لینک‌ها": "link", "لینک": "link",
        }.get(raw_cat, "all")
        range_text = ""
        if match.group(2) and match.group(3):
            range_text = f"{match.group(2)}|{match.group(3)}"
        confirm = "1" if match.group(4) else "0"
        return _result(
            "cleanup_messages",
            base,
            text_arg=category,
            text_arg2=f"{range_text}|{confirm}",
        )
    if re.fullmatch(
        r"(?:تخلفات|سابقه\s+تخلفات|تاریخچه\s+تخلفات|لیست\s+تخلفات|گزارش\s+امنیتی|وضعیت\s+امنیت)",
        low,
    ):
        return _result(
            "violation_history", base, action="security_status" if "امنیت" in low else "list"
        )

    # ------------------------------------------------------------------
    # Rules history
    # ------------------------------------------------------------------
    if re.fullmatch(
        r"(?:تاریخچه\s+قوانین|نسخه‌های\s+قوانین|سابقه\s+قوانین)", low
    ):
        return _result("rules_history", base)

    # ------------------------------------------------------------------
    # Scheduled actions (lock/unlock/unpin/message)
    # ------------------------------------------------------------------
    if re.fullmatch(r"(?:لیست\s+)?زمان[\u200c\s]*بندی(?:\s*ها)?(?:\s+شده)?", low):
        return _result("schedule_list", base)
    match = re.match(
        r"^\s*لغو\s+زمان[\u200c\s]*بندی\s*[:：]?\s*([A-Za-z0-9_-]+)\s*$", answer
    )
    if match:
        return _result("schedule_cancel", base, text_arg=match.group(1))
    match = re.match(
        r"^\s*(?:زمان[\u200c\s]*بندی|زمان\s+بندی)\s+(قفل|باز\s+کردن|باز|آن[\u200c\s]*پین|ارسال\s+پیام)"
        r"\s*(?:ساعت\s+|در\s+ساعت\s+|راس\s+ساعت\s+)?(\d{1,2}(?::\d{2})?)"
        r"(?:\s*(تکرار\s+)?(روزانه|هفتگی|ساعتی|یک‌بار|یکبار))?"
        r"(?:\s*[:：]\s*(.+))?$",
        answer,
    )
    if match:
        kind = match.group(1)
        action_map = {
            "قفل": "lock_all",
            "باز کردن": "unlock_all",
            "باز": "unlock_all",
            "آن‌پین": "unpin",
            "آنپین": "unpin",
            "ارسال پیام": "send_message",
        }
        hour_text = match.group(2)
        if ":" not in hour_text:
            hour_text = f"{int(hour_text):02d}:00"
        rec_map = {
            "روزانه": "daily", "هفتگی": "weekly", "ساعتی": "hourly", "یک‌بار": "once", "یکبار": "once",
        }
        recurrence = rec_map.get(match.group(4) or "", "once")
        payload_text = _clean_raw(match.group(5) or "") or None
        return _result(
            "schedule_action",
            base,
            action=action_map.get(kind, "lock_all"),
            duration=recurrence,
            text_arg=hour_text,
            text_arg2=payload_text,
        )

    return None
