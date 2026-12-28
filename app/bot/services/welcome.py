"""Beautiful welcome-message renderer inspired by DIGI ANTI's welcome panel.

Supported tags (case-insensitive, in ``{TAG}``, ``[TAG]`` or ``%TAG%`` form):

DIGI ANTI: TIME, DATE, YEAR, MONTH, DAY, USERID, CHATID, GAP_NAME, BOTUSER,
USERNAME, FIRST_NAME, LAST_NAME, PERSON
Herby extras: WEEKDAY, GROUP_NAME, GROUP_ID, USER_ID, MEMBER_COUNT, BOT_NAME
Part 03 lowercase aliases: ``{name}``, ``{username}``, ``{user_id}``,
``{group_name}``, ``{join_date}``, ``{leave_date}`` (case-insensitive).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.bot.services.formatting import fa_digits
from app.core.config import settings

TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))

DEFAULT_WELCOME_TEMPLATE = (
    "🌟✨ خوش آمدی {FIRST_NAME} عزیز! ✨🌟\n"
    "🌿 به گروه «{GROUP_NAME}» خوش آمدی؛ از حضورت خوشحالیم! 🎉\n"
    "👤 نام: {PERSON}\n"
    "🆔 شناسه: {USERID}\n"
    "🕒 زمان ورود: {TIME} — 📅 {DATE}\n"
    "📜 لطفاً قوانین گروه را بخوان و رعایت کن. 🙏\n"
    "💬 امیدواریم لحظه‌های خوبی در کنار ما داشته باشی! 🌸"
)

DEFAULT_GOODBYE_TEMPLATE = (
    "👋🌿 {PERSON} عزیز از گروه «{GROUP_NAME}» خارج شد.\n"
    "🕒 زمان خروج: {TIME} — 📅 {DATE}\n"
    "🍀 هر جا هستی موفق و سلامت باشی! 🙏"
)

WELCOME_TAGS: List[Dict[str, str]] = [
    {"tag": "name", "desc": "نام کامل عضو (lowercase)"},
    {"tag": "username", "desc": "یوزرنیم عضو (lowercase)"},
    {"tag": "user_id", "desc": "شناسه کاربر (lowercase)"},
    {"tag": "group_name", "desc": "نام گروه (lowercase)"},
    {"tag": "join_date", "desc": "تاریخ شمسی ورود"},
    {"tag": "leave_date", "desc": "تاریخ شمسی خروج"},
    {"tag": "FIRST_NAME", "desc": "نام کوچک"},
    {"tag": "LAST_NAME", "desc": "نام خانوادگی"},
    {"tag": "PERSON", "desc": "نام کامل"},
    {"tag": "USERNAME", "desc": "یوزرنیم / نام"},
    {"tag": "USERID", "desc": "آیدی عددی کاربر"},
    {"tag": "CHATID", "desc": "شناسه گروه"},
    {"tag": "GROUP_NAME", "desc": "نام گروه"},
    {"tag": "GAP_NAME", "desc": "نام گروه (DIGI ANTI)"},
    {"tag": "MEMBER_COUNT", "desc": "تعداد اعضا"},
    {"tag": "BOT_NAME", "desc": "نام ربات"},
    {"tag": "BOTUSER", "desc": "یوزرنیم ربات"},
    {"tag": "TIME", "desc": "ساعت ورود"},
    {"tag": "DATE", "desc": "تاریخ شمسی کامل"},
    {"tag": "YEAR", "desc": "سال شمسی"},
    {"tag": "MONTH", "desc": "ماه شمسی"},
    {"tag": "DAY", "desc": "روز ماه"},
    {"tag": "WEEKDAY", "desc": "روز هفته"},
]

_JALALI_MONTHS = [
    "فروردین",
    "اردیبهشت",
    "خرداد",
    "تیر",
    "مرداد",
    "شهریور",
    "مهر",
    "آبان",
    "آذر",
    "دی",
    "بهمن",
    "اسفند",
]
_WEEKDAYS = ["شنبه", "یک‌شنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه"]

_BRACE_TAG_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass
class WelcomePreview:
    text: str
    template: str
    context: Dict[str, str]


_G_DAYS_IN_MONTH = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
_J_DAYS_IN_MONTH = [31, 31, 31, 31, 31, 31, 30, 30, 30, 30, 30, 29]


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    """Convert a Gregorian date to the Solar Hijri (Jalali) calendar."""

    gy_local = gy - 1600
    gm_index = gm - 1
    day_no = (
        365 * gy_local
        + (gy_local + 3) // 4
        - (gy_local + 99) // 100
        + (gy_local + 399) // 400
        + gd
        - 80
    )
    for i in range(gm_index):
        day_no += _G_DAYS_IN_MONTH[i]
    if gm_index > 1 and (
        (gy_local % 4 == 0 and gy_local % 100 != 0) or gy_local % 400 == 0
    ):
        day_no += 1

    j_np = day_no // 12053
    day_no %= 12053
    jy = 979 + 33 * j_np + 4 * (day_no // 1461)
    day_no %= 1461
    if day_no >= 366:
        day_no -= 1
        jy += day_no // 365
        day_no %= 365

    jm_index = 0
    for i in range(11):
        if day_no < _J_DAYS_IN_MONTH[i]:
            jm_index = i
            break
        day_no -= _J_DAYS_IN_MONTH[i]
        jm_index = i + 1
    return jy, jm_index + 1, day_no + 1


def _jalali_parts(moment: datetime) -> Dict[str, str]:
    jy, jm, jd = gregorian_to_jalali(moment.year, moment.month, moment.day)
    month_name = _JALALI_MONTHS[jm - 1]
    weekday = _WEEKDAYS[(moment.weekday() + 2) % 7]
    time_text = fa_digits(f"{moment.hour:02d}:{moment.minute:02d}")
    date_text = f"{fa_digits(jd)} {month_name} {fa_digits(jy)}"
    return {
        "TIME": time_text,
        "DATE": date_text,
        "YEAR": fa_digits(jy),
        "MONTH": month_name,
        "DAY": fa_digits(jd),
        "WEEKDAY": weekday,
    }


def build_welcome_context(
    group: Any = None,
    *,
    name: Optional[str] = None,
    username: Optional[str] = None,
    user_id: Optional[str] = None,
    member_count: Optional[int] = None,
    now: Optional[datetime] = None,
    join_date: Optional[Any] = None,
    leave_date: Optional[Any] = None,
) -> Dict[str, str]:
    """Build the tag → value map used by :func:`render_welcome`."""

    moment = now or datetime.now(TEHRAN_TZ)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TEHRAN_TZ)
    else:
        moment = moment.astimezone(TEHRAN_TZ)

    clean_name = (name or "").strip()
    clean_username = (username or "").strip().lstrip("@")
    display_name = clean_name or clean_username or "عضو جدید"
    parts = display_name.split()
    first_name = parts[0] if parts else display_name
    last_name = " ".join(parts[1:]) if len(parts) > 1 else ""

    bot_username = (settings.BOT_USERNAME or "").strip().lstrip("@")
    count_value = member_count
    if count_value is None and group is not None:
        count_value = getattr(group, "member_count", None)

    chat_id = getattr(group, "telegram_id", None) if group is not None else None
    group_title = getattr(group, "title", None) if group is not None else None

    context: Dict[str, str] = {
        "FIRST_NAME": first_name,
        "LAST_NAME": last_name,
        "PERSON": display_name,
        "NAME": display_name,
        "USERNAME": f"@{clean_username}" if clean_username else first_name,
        "USERID": str(user_id).strip() if user_id not in (None, "") else "—",
        "USER_ID": str(user_id).strip() if user_id not in (None, "") else "—",
        "CHATID": str(chat_id) if chat_id not in (None, "") else "—",
        "GROUP_ID": str(chat_id) if chat_id not in (None, "") else "—",
        "GROUP_NAME": str(group_title) if group_title else "گروه هربی",
        "GAP_NAME": str(group_title) if group_title else "گروه هربی",
        "MEMBER_COUNT": fa_digits(count_value) if count_value is not None else "—",
        "BOT_NAME": "هربی",
        "BOTUSER": f"@{bot_username}" if bot_username else "@herby_eitaa_bot",
    }
    context.update(_jalali_parts(moment))

    def _date_text(value: Any) -> str:
        if value in (None, ""):
            return "—"
        target: Optional[datetime] = None
        if isinstance(value, datetime):
            target = value
        elif isinstance(value, str):
            try:
                target = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return value
        if target is None:
            return str(value)
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        target = target.astimezone(TEHRAN_TZ)
        jy, jm, jd = gregorian_to_jalali(target.year, target.month, target.day)
        return f"{fa_digits(jd)} {_JALALI_MONTHS[jm - 1]} {fa_digits(jy)}"

    context["JOIN_DATE"] = _date_text(join_date if join_date is not None else moment)
    context["LEAVE_DATE"] = _date_text(leave_date)
    # Lowercase aliases are kept in the context for clarity; rendering is
    # case-insensitive via ``_brace_replace``.
    context["name"] = context["NAME"]
    context["username"] = context["USERNAME"]
    context["user_id"] = context["USER_ID"]
    context["group_name"] = context["GROUP_NAME"]
    context["join_date"] = context["JOIN_DATE"]
    context["leave_date"] = context["LEAVE_DATE"]
    return context


def render_welcome(template: str, context: Dict[str, str]) -> str:
    """Replace ``{TAG}``, ``[TAG]`` and ``%TAG%`` placeholders."""

    text = template or ""

    def _brace_replace(match: re.Match[str]) -> str:
        key = match.group(1).upper()
        if key in context and context[key] is not None:
            return str(context[key])
        return match.group(0)

    text = _BRACE_TAG_RE.sub(_brace_replace, text)
    for key, value in context.items():
        if value is None:
            continue
        rendered = str(value)
        for pattern in (rf"\[{re.escape(key)}\]", rf"%{re.escape(key)}%"):
            text = re.sub(
                pattern, lambda _m, v=rendered: v, text, flags=re.IGNORECASE
            )
    return text.strip()


def welcome_enabled(config: Any) -> bool:
    welcome = getattr(config, "welcome", None) or {}
    return bool(welcome.get("enabled", True))


def welcome_template(config: Any) -> str:
    welcome = getattr(config, "welcome", None) or {}
    template = (welcome.get("text") or "").strip()
    return template or DEFAULT_WELCOME_TEMPLATE


def goodbye_enabled(config: Any) -> bool:
    """Goodbye messages are on by default; only an explicit False disables them."""

    goodbye = getattr(config, "goodbye", None) or {}
    return bool(goodbye.get("enabled", True))


def goodbye_template(config: Any) -> str:
    goodbye = getattr(config, "goodbye", None) or {}
    template = (goodbye.get("text") or "").strip()
    return template or DEFAULT_GOODBYE_TEMPLATE


def welcome_send_mode(config: Any) -> str:
    """Delivery mode for welcome messages: ``normal`` or ``reply``."""

    welcome = getattr(config, "welcome", None) or {}
    return "reply" if str(welcome.get("send_mode") or "").lower() == "reply" else "normal"


def goodbye_send_mode(config: Any) -> str:
    goodbye = getattr(config, "goodbye", None) or {}
    return "reply" if str(goodbye.get("send_mode") or "").lower() == "reply" else "normal"


def preview_welcome(
    group: Any = None,
    *,
    template: Optional[str] = None,
    name: Optional[str] = None,
    username: Optional[str] = None,
    user_id: Optional[str] = None,
    member_count: Optional[int] = None,
    now: Optional[datetime] = None,
    join_date: Optional[Any] = None,
    leave_date: Optional[Any] = None,
) -> WelcomePreview:
    tpl = (template or "").strip() or DEFAULT_WELCOME_TEMPLATE
    context = build_welcome_context(
        group,
        name=name or "علی رضایی",
        username=username,
        user_id=user_id,
        member_count=member_count,
        now=now,
        join_date=join_date,
        leave_date=leave_date,
    )
    return WelcomePreview(template=tpl, context=context, text=render_welcome(tpl, context))
