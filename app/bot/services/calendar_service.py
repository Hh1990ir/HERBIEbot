"""Calendar service: Jalali (Solar Hijri), Gregorian and estimated Hijri.

Accuracy notes:
* Jalali conversion uses the well-tested arithmetic algorithm already used by
  Herby's welcome renderer; inverse conversion is resolved against the same
  calendar so round-trips are exact for 1900-2200.
* Hijri dates are **estimated** using the tabular (Kuwaiti) arithmetic
  algorithm; sighting can differ by ±1 day.  Every output is labelled
  ``estimated=True`` so nobody mistakes it for an official announcement.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.bot.services.formatting import fa_digits

PERSIAN_MONTHS = [
    "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
]
HIJRI_MONTHS = [
    "محرم", "صفر", "ربیع‌الاول", "ربیع‌الثانی", "جمادی‌الاول", "جمادی‌الثانی",
    "رجب", "شعبان", "رمضان", "شوال", "ذی‌القعده", "ذی‌الحجه",
]
GREGORIAN_MONTHS_FA = [
    "ژانویه", "فوریه", "مارس", "آوریل", "مه", "ژوئن",
    "ژوئیه", "اوت", "سپتامبر", "اکتبر", "نوامبر", "دسامبر",
]
WEEKDAYS_FA = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه", "شنبه", "یک‌شنبه"]

_G_DAYS_IN_MONTH = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
_J_DAYS_IN_MONTH = [31, 31, 31, 31, 31, 31, 30, 30, 30, 30, 30, 29]
_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

JALALI_OCCASIONS: List[Tuple[int, int, str]] = [
    (1, 1, "نوروز و آغاز سال نو"),
    (1, 12, "روز جمهوری اسلامی"),
    (1, 13, "روز طبیعت (سیزده‌بدر)"),
    (3, 14, "رحلت امام خمینی"),
    (3, 15, "قیام ۱۵ خرداد"),
    (11, 22, "پیروزی انقلاب اسلامی"),
    (12, 29, "ملی شدن صنعت نفت"),
]

HIJRI_OCCASIONS: List[Tuple[int, int, str]] = [
    (1, 1, "آغاز سال محرم"),
    (1, 9, "تاسوعا"),
    (1, 10, "عاشورا"),
    (3, 17, "میلاد پیامبر (تخمینی)"),
    (7, 27, "بعثت پیامبر (تخمینی)"),
    (8, 15, "نیمه شعبان (تخمینی)"),
    (9, 1, "آغاز ماه رمضان (تخمینی)"),
    (9, 21, "شهادت امام علی (تخمینی)"),
    (10, 1, "عید فطر (تخمینی)"),
    (12, 10, "عید قربان (تخمینی)"),
    (12, 18, "عید غدیر (تخمینی)"),
]


def _zone(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo(str(name or "Asia/Tehran"))
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Asia/Tehran")


def now_in_timezone(timezone_name: Optional[str] = "Asia/Tehran", now: Optional[datetime] = None) -> datetime:
    zone = _zone(timezone_name)
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(zone)


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> Tuple[int, int, int]:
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


@lru_cache(maxsize=2048)
def jalali_to_gregorian(jy: int, jm: int, jd: int) -> Tuple[int, int, int]:
    """Exact inverse of :func:`gregorian_to_jalali` via monotonic search."""

    low = date(max(1, jy + 619), 1, 1).toordinal()
    high = date(min(9999, jy + 623), 12, 31).toordinal()
    target = (int(jy), int(jm), int(jd))
    while low <= high:
        mid = (low + high) // 2
        d = date.fromordinal(mid)
        cur = gregorian_to_jalali(d.year, d.month, d.day)
        if cur == target:
            return d.year, d.month, d.day
        if cur < target:
            low = mid + 1
        else:
            high = mid - 1
    # Fall back to an approximate Nowruz (should never happen for valid input).
    approx = date(max(1, jy + 620), 3, 21)
    return approx.year, approx.month, approx.day


@lru_cache(maxsize=512)
def is_jalali_leap(jy: int) -> bool:
    start = date(*jalali_to_gregorian(jy, 1, 1))
    nxt = date(*jalali_to_gregorian(jy + 1, 1, 1))
    return (nxt - start).days == 366


def is_gregorian_leap(gy: int) -> bool:
    return (gy % 4 == 0 and gy % 100 != 0) or gy % 400 == 0


def jalali_month_length(jy: int, jm: int) -> int:
    if jm <= 6:
        return 31
    if jm <= 11:
        return 30
    return 30 if is_jalali_leap(jy) else 29


def gregorian_month_length(gy: int, gm: int) -> int:
    if gm == 2 and is_gregorian_leap(gy):
        return 29
    return _G_DAYS_IN_MONTH[gm - 1]


def _gregorian_to_jd(y: int, m: int, d: int) -> int:
    a = (14 - m) // 12
    y2 = y + 4800 - a
    m2 = m + 12 * a - 3
    return d + (153 * m2 + 2) // 5 + 365 * y2 + y2 // 4 - y2 // 100 + y2 // 400 - 32045


def _jd_to_gregorian(jd: int) -> Tuple[int, int, int]:
    a = jd + 32044
    b = (4 * a + 3) // 146097
    c = a - (146097 * b) // 4
    d = (4 * c + 3) // 1461
    e = c - (1461 * d) // 4
    m = (5 * e + 2) // 153
    day = e - (153 * m + 2) // 5 + 1
    month = m + 3 - 12 * (m // 10)
    year = 100 * b + d - 4800 + (m // 10)
    return year, month, day


def gregorian_to_hijri(gy: int, gm: int, gd: int) -> Tuple[int, int, int]:
    """Estimated Hijri date (tabular arithmetic calendar, ±1 day)."""

    jd = _gregorian_to_jd(gy, gm, gd)
    l = jd - 1948440 + 10632
    n = (l - 1) // 10631
    l = l - 10631 * n + 354
    j = ((10985 - l) // 5316) * ((50 * l) // 17719) + (l // 5670) * ((43 * l) // 15238)
    l = (
        l
        - ((30 - j) // 15) * ((17719 * j) // 50)
        - (j // 16) * ((15238 * j) // 43)
        + 29
    )
    m = (24 * l) // 709
    d = l - (709 * m) // 24
    y = 30 * n + j - 30
    return y, max(1, min(12, m)), max(1, min(30, d))


def hijri_to_gregorian(hy: int, hm: int, hd: int) -> Tuple[int, int, int]:
    jd = (
        hd
        + (29 * (hm - 1) + (hm // 2))  # ceil(29.5*(hm-1)) approximation
        + (hy - 1) * 354
        + (3 + 11 * hy) // 30
        + 1948440
        - 385
    )
    # More accurate ceiling for the month offset.
    jd += (hm - 1) // 2
    return _jd_to_gregorian(jd)


def weekday_name_gregorian(d: date) -> str:
    return WEEKDAYS_FA[d.weekday()]


def weekday_name_jalali(jy: int, jm: int, jd: int) -> str:
    return weekday_name_gregorian(date(*jalali_to_gregorian(jy, jm, jd)))


def format_jalali(d: date, *, with_weekday: bool = False, latin: bool = False) -> str:
    jy, jm, jd = gregorian_to_jalali(d.year, d.month, d.day)
    text = f"{jd} {PERSIAN_MONTHS[jm - 1]} {jy}"
    if not latin:
        text = fa_digits(text)
    if with_weekday:
        text = f"{weekday_name_gregorian(d)}، {text}"
    return text


def format_gregorian(d: date, *, with_weekday: bool = False) -> str:
    text = f"{d.day} {GREGORIAN_MONTHS_FA[d.month - 1]} {d.year}"
    if with_weekday:
        text = f"{weekday_name_gregorian(d)}، {text}"
    return text


def format_hijri(d: date, *, with_weekday: bool = False) -> str:
    hy, hm, hd = gregorian_to_hijri(d.year, d.month, d.day)
    text = f"{hd} {HIJRI_MONTHS[hm - 1]} {hy} (تخمینی)"
    if with_weekday:
        text = f"{weekday_name_gregorian(d)}، {text}"
    return text


def convert_date(
    value: str,
    *,
    source: str = "auto",
    timezone_name: str = "Asia/Tehran",
) -> Dict[str, Any]:
    """Convert a date string between Jalali, Gregorian and estimated Hijri."""

    text = str(value or "").translate(_PERSIAN_DIGITS).strip()
    parts = [p for p in text.replace("-", "/").replace(".", "/").split("/") if p.strip()]
    if len(parts) != 3:
        raise ValueError("تاریخ را به شکل ۱۴۰۵/۱۰/۰۵ یا 2026-12-26 بنویس.")
    try:
        y, m, d = (int(p) for p in parts)
    except ValueError as exc:
        raise ValueError("تاریخ نامعتبر است.") from exc
    if y < 100:
        y += 1400 if y < 50 else 1300
    kinds: List[str] = []
    if source in {"auto", "jalali"} and 1200 <= y <= 1600:
        kinds = ["jalali"]
    elif source in {"auto", "gregorian"} and 1900 <= y <= 2200:
        kinds = ["gregorian"]
    elif source in {"auto", "hijri"} and 1300 <= y <= 1500 and y < 1500:
        kinds = ["hijri"]
    if not kinds:
        raise ValueError("سال ورودی در بازه پشتیبانی‌شده نیست.")

    result: Dict[str, Any] = {"input": text, "timezone": timezone_name}
    if kinds[0] == "jalali":
        jy, jm, jd = y, m, d
        if not (1 <= jm <= 12 and 1 <= jd <= jalali_month_length(jy, jm)):
            raise ValueError("تاریخ شمسی نامعتبر است.")
        gy, gm, gd = jalali_to_gregorian(jy, jm, jd)
    elif kinds[0] == "gregorian":
        gy, gm, gd = y, m, d
        try:
            date(gy, gm, gd)
        except ValueError as exc:
            raise ValueError("تاریخ میلادی نامعتبر است.") from exc
        jy, jm, jd = gregorian_to_jalali(gy, gm, gd)
    else:
        hy, hm, hd = y, m, d
        if not (1 <= hm <= 12 and 1 <= hd <= 30):
            raise ValueError("تاریخ هجری تخمینی نامعتبر است.")
        gy, gm, gd = hijri_to_gregorian(hy, hm, hd)
    hy, hm, hd = gregorian_to_hijri(gy, gm, gd)
    gdate = date(gy, gm, gd)
    result.update(
        {
            "gregorian": {"year": gy, "month": gm, "day": gd, "text": format_gregorian(gdate)},
            "jalali": {
                "year": jy, "month": jm, "day": jd, "month_name": PERSIAN_MONTHS[jm - 1],
                "text": format_jalali(gdate), "leap_year": is_jalali_leap(jy),
                "month_length": jalali_month_length(jy, jm),
            },
            "hijri": {
                "year": hy, "month": hm, "day": hd, "month_name": HIJRI_MONTHS[hm - 1],
                "text": format_hijri(gdate), "estimated": True,
            },
            "weekday": weekday_name_gregorian(gdate),
            "gregorian_leap": is_gregorian_leap(gy),
        }
    )
    return result


def occasions_on(d: date) -> List[Dict[str, Any]]:
    jy, jm, jd = gregorian_to_jalali(d.year, d.month, d.day)
    hy, hm, hd = gregorian_to_hijri(d.year, d.month, d.day)
    found: List[Dict[str, Any]] = []
    for m, day, name in JALALI_OCCASIONS:
        if (jm, jd) == (m, day):
            found.append({"name": name, "calendar": "jalali", "estimated": False})
    for m, day, name in HIJRI_OCCASIONS:
        if (hm, hd) == (m, day):
            found.append({"name": name, "calendar": "hijri", "estimated": True})
    return found


def upcoming_occasions(
    timezone_name: str = "Asia/Tehran",
    *,
    now: Optional[datetime] = None,
    horizon_days: int = 365,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    today = now_in_timezone(timezone_name, now).date()
    jy, _, _ = gregorian_to_jalali(today.year, today.month, today.day)
    hy, _, _ = gregorian_to_hijri(today.year, today.month, today.day)
    candidates: List[Tuple[date, str, str, bool]] = []
    for year_j in (jy, jy + 1):
        for m, day, name in JALALI_OCCASIONS:
            if day > jalali_month_length(year_j, m):
                continue
            g = date(*jalali_to_gregorian(year_j, m, day))
            if today <= g <= today + timedelta(days=horizon_days):
                candidates.append((g, name, "jalali", False))
    for year_h in (hy, hy + 1):
        for m, day, name in HIJRI_OCCASIONS:
            try:
                g = date(*hijri_to_gregorian(year_h, m, day))
            except ValueError:
                continue
            if today <= g <= today + timedelta(days=horizon_days):
                candidates.append((g, name, "hijri", True))
    # Deduplicate same date/name.
    seen = set()
    rows: List[Dict[str, Any]] = []
    for g, name, cal, est in sorted(candidates, key=lambda item: item[0]):
        key = (g.isoformat(), name)
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            {
                "date": g.isoformat(),
                "days_left": (g - today).days,
                "name": name,
                "calendar": cal,
                "estimated": est,
                "jalali": format_jalali(g),
                "weekday": weekday_name_gregorian(g),
            }
        )
    return rows[: max(1, min(limit, 50))]


def get_today_info(
    timezone_name: str = "Asia/Tehran", *, now: Optional[datetime] = None
) -> Dict[str, Any]:
    moment = now_in_timezone(timezone_name, now)
    d = moment.date()
    jy, jm, jd = gregorian_to_jalali(d.year, d.month, d.day)
    hy, hm, hd = gregorian_to_hijri(d.year, d.month, d.day)
    return {
        "timezone": timezone_name,
        "moment": moment.isoformat(),
        "weekday": weekday_name_gregorian(d),
        "gregorian": {"year": d.year, "month": d.month, "day": d.day, "text": format_gregorian(d)},
        "jalali": {
            "year": jy, "month": jm, "day": jd,
            "month_name": PERSIAN_MONTHS[jm - 1],
            "text": format_jalali(d),
            "leap_year": is_jalali_leap(jy),
        },
        "hijri": {
            "year": hy, "month": hm, "day": hd,
            "month_name": HIJRI_MONTHS[hm - 1],
            "text": format_hijri(d), "estimated": True,
        },
        "occasions": occasions_on(d),
        "upcoming": upcoming_occasions(timezone_name, now=now, limit=5),
    }


def format_calendar_reply(
    timezone_name: str = "Asia/Tehran", *, now: Optional[datetime] = None
) -> str:
    info = get_today_info(timezone_name, now=now)
    lines = [
        "📅 **تاریخ امروز**",
        f"☀️ شمسی: {info['weekday']}، {info['jalali']['text']} (سال {'کبیسه' if info['jalali']['leap_year'] else 'عادی'})",
        f"🌍 میلادی: {info['gregorian']['text']}",
        f"🌙 هجری قمری (تخمینی): {info['hijri']['text']}",
    ]
    if info["occasions"]:
        lines.append("🎉 مناسبت امروز: " + "، ".join(item["name"] for item in info["occasions"]))
    upcoming = info.get("upcoming") or []
    if upcoming:
        lines.append("")
        lines.append("⏳ **مناسبت‌های پیش‌رو:**")
        for item in upcoming[:5]:
            label = " (تخمینی)" if item.get("estimated") else ""
            lines.append(f"• {item['name']}{label}: {fa_digits(item['days_left'])} روز دیگر — {item['jalali']} ({item['weekday']})")
    return "\n".join(lines)


def format_date_conversion(value: str, *, source: str = "auto") -> str:
    res = convert_date(value, source=source)
    return "\n".join(
        [
            "📅 **تبدیل تاریخ**",
            f"☀️ شمسی: {res['weekday']}، {res['jalali']['text']}",
            f"🌍 میلادی: {res['gregorian']['text']}",
            f"🌙 هجری قمری (تخمینی): {res['hijri']['text']}",
            f"📆 طول ماه شمسی: {fa_digits(res['jalali']['month_length'])} روز",
        ]
    )
