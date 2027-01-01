"""Subscription plans for HERBIE (group management + PV/downloader families).

Two independent plan families are defined here:

* **Group management** — assigned *per group/channel* (``GROUP_PLAN_CODES``),
  stored in ``group_configs.subscription_plan``.
* **Downloader & chatbot** — assigned *per PV user* (``PV_PLAN_CODES``),
  stored in ``private_chat_contacts.subscription_plan``.

This module is the single source of truth for the plan catalog and the
feature/limit lookups used across the app.  It contains no DB access of its
own (except quota counters) so it can be imported anywhere without side
effects.

Honesty notes
-------------
* Lock gating: the implemented lock engine exposes the seven Eitaa permission
  locks (``locks.LOCK_KEYS``); every paid group plan includes them.  The
  richer "36 content locks" wording in the price list is shown in the catalog
  as descriptive metadata, but the *enforced* capability is the seven real
  locks.
* A group/PV subject with no assigned plan resolves to the configured default
  (``SUBSCRIPTION_DEFAULT_GROUP_PLAN`` / ``SUBSCRIPTION_DEFAULT_PV_PLAN``).
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.bot.services.locks import LOCK_KEYS

# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------

GROUP_PLAN_CODES: List[str] = ["bronze", "silver", "gold"]
PV_PLAN_CODES: List[str] = ["free", "bronze", "silver", "gold"]

# The real, enforced lock keys (all group plans include the base lock engine).
_ALL_LOCKS: List[str] = list(LOCK_KEYS)

GROUP_PLANS: Dict[str, Dict[str, Any]] = {
    "bronze": {
        "code": "bronze",
        "emoji": "🥉",
        "name_fa": "برنزی",
        "title_fa": "نگهبان",
        "tagline": "امنیت و نظم اولیه برای گروه/کانال تازه‌کار.",
        "summary": "قفل‌های پایه + مدیریت فحاشی + پاک‌سازی، بدون ابزارهای پیشرفته.",
        "features": {
            "locks": True,
            "curse_management": True,
            "cleanup": True,
            "cleanup_max": 100,
            "ai_assistant": False,
            "scheduled_locks": False,
            "rules_history": False,
            "reports": False,
            "multi_group": False,
            "dashboard_roles": False,
            "login_security": False,
            "connection_verification": False,
            "archive": False,
            "games": False,
            "image_gen": False,
        },
        "catalog": [
            "قفل‌های محتوایی پایه: لینک، عکس، رسانه، ویدیو، ویس، فایل، استیکر، گیف، فوروارد، یوزرنیم و هشتگ",
            "مدیریت فحاشی: فهرست کلمات ممنوعه + حذف خودکار",
            "پاک‌سازی ساده: «پاک‌سازی n» و «پاک‌سازی کلمه»",
        ],
    },
    "silver": {
        "code": "silver",
        "emoji": "🥈",
        "name_fa": "نقره‌ای",
        "title_fa": "مدیر",
        "tagline": "کنترل کامل گروه + دستیار هوشمند + گزارش‌گیری.",
        "summary": "همهٔ برنزی + قفل کامل، زمان‌بندی، دستیار هوشمند، قوانین نسخه‌دار و گزارش‌ها.",
        "features": {
            "locks": True,
            "curse_management": True,
            "cleanup": True,
            "cleanup_max": 0,  # 0 = unlimited
            "ai_assistant": True,
            "scheduled_locks": True,
            "rules_history": True,
            "reports": True,
            "multi_group": False,
            "dashboard_roles": False,
            "login_security": False,
            "connection_verification": False,
            "archive": False,
            "games": True,
            "image_gen": True,
        },
        "catalog": [
            "همهٔ امکانات پلن برنزی",
            "هفت مجوز گروه (قفل/بازکردن یکپارچه و ماندگار)",
            "۳۶ قفل محتوایی کامل (متن، انگلیسی، فارسی، منشن/همگانی، ریپلای، پیام طولانی، تبچی، پیام سیستمی، ویرایش، ویدیومسیج، دکمهٔ شیشه‌ای، بولد، ایتالیک، کد متن، هایپرلینک، بازی، ایموجی، شماره، لوکیشن، نظرسنجی، اپلیکیشن، اسلش و ...)",
            "قفل و بازکردن زمان‌بندی‌شده",
            "دستیار هوشمند گروه (Gemma 4) با حالت‌ها و کنترل ادمین",
            "تاریخچه و نسخه‌بندی قوانین + ارسال دوباره",
            "گزارش‌ها و آمار گروه + گزارش تخلفات و اقدامات",
            "بازی‌های گروهی خلاقانه (تاس، شیر یا خط، سنگ‑کاغذ‑قیچی، حدس عدد، …)",
            "ساخت تصویر با هوش مصنوعی از پرامپت کاربر",
        ],
    },
    "gold": {
        "code": "gold",
        "emoji": "🥇",
        "name_fa": "طلایی",
        "title_fa": "مدیر ارشد",
        "tagline": "برای مجموعه‌های بزرگ و چندگروهی با چند سطح دسترسی.",
        "summary": "همهٔ نقر‌ه‌ای + چندگروهی، نقش‌ها و سطوح دسترسی، امنیت ورود و آرشیو.",
        "features": {
            "locks": True,
            "curse_management": True,
            "cleanup": True,
            "cleanup_max": 0,
            "ai_assistant": True,
            "scheduled_locks": True,
            "rules_history": True,
            "reports": True,
            "multi_group": True,
            "dashboard_roles": True,
            "login_security": True,
            "connection_verification": True,
            "archive": True,
            "games": True,
            "image_gen": True,
        },
        "catalog": [
            "همهٔ امکانات پلن نقره‌ای",
            "مدیریت چندگروهی از یک داشبورد (هر گروه با تنظیمات مستقل)",
            "کاربران داشبورد با نقش و سطح دسترسی (مالک/مدیر کل/محدود به گروه)",
            "امنیت ورود (نشست امن، تغییر رمز، فهرست/خروج نشست‌ها)",
            "بررسی و تأیید اتصال واقعی گروه",
            "آرشیو و نگهداری محدود گزارش‌ها/لاگ‌های امن",
            "مقیاس‌پذیری برای گروه‌های پرجمعیت",
            "بازی‌های گروهی خلاقانه + ساخت تصویر با هوش مصنوعی",
        ],
    },
}

PV_PLANS: Dict[str, Dict[str, Any]] = {
    "free": {
        "code": "free",
        "emoji": "❤️‍🩹",
        "name_fa": "رایگان",
        "title_fa": "آشنایی",
        "tagline": "فقط برای آشنایی؛ دانلود تستی و محدود.",
        "summary": "چت محدود، دانلود تستی ۵ پست ۲۴۰p، بدون جست‌وجوی وب/مقصد/پارت/کپشن.",
        "features": {
            "real_download": True,
            "max_height": 240,
            "monthly_posts": 5,
            "monthly_tokens": 5.0,
            "web_search": False,
            "part_split": False,
            "destination": False,
            "posting_ranges": False,
            "header_tag": False,
            "smart_caption": "none",
            "rate_retry": False,
            "canned": False,
            "feature_locks": False,
            "download_gate": False,
            "instagram": False,
            "ai_chat": True,
            "image_gen": False,
            "chat_quota_daily": 10,
            "web_quota_daily": 0,
            "nontext_reply": True,
            "addon_topic_search": True,
            "addon_repo_post": False,
            "addon_caption": False,
            "addon_repo_target": False,
        },
        "catalog": [
            "چت پیوی محدود: پاسخ کوتاه هوش مصنوعی با سقف روزانه کم",
            "بدون جست‌وجوی وب",
            "دانلودر: ۵ هرباکس تستی با کیفیت ۲۴۰p",
            "بدون ارسال به گروه/کانال مقصد",
            "بدون تقسیم پارت و بدون کپشن",
            "بدون پیام آماده",
            "بدون ساخت تصویر («عکس بساز»)",
            "پاسخ به پیام غیرمتنی: «پشتیبانی نمی‌شود»",
        ],
    },
    "bronze": {
        "code": "bronze",
        "emoji": "🥉",
        "name_fa": "برنزی",
        "title_fa": "کاربر",
        "tagline": "کاربر عادی که هرازگاهی از پیوی دانلود می‌کند.",
        "summary": "چت + جست‌وجوی وب با سقف، دانلود تا ۳۶۰p و ۵۰ پست در ماه.",
        "features": {
            "real_download": True,
            "max_height": 360,
            "monthly_posts": 50,
            "monthly_tokens": 50.0,
            "web_search": True,
            "part_split": False,
            "destination": False,
            "posting_ranges": False,
            "header_tag": False,
            "smart_caption": "simple",
            "rate_retry": False,
            "canned": False,
            "feature_locks": False,
            "download_gate": False,
            "instagram": False,
            "ai_chat": True,
            "image_gen": True,
            "chat_quota_daily": 50,
            "web_quota_daily": 20,
            "nontext_reply": True,
            "addon_topic_search": True,
            "addon_repo_post": False,
            "addon_caption": True,
            "addon_repo_target": False,
        },
        "catalog": [
            "چت پیوی با هوش مصنوعی محلی (Gemma 4) با سقف روزانه متعارف",
            "ساخت تصویر در پیوی («عکس بساز») با پرامپت انگلیسی + پیام تقدیم",
            "دانلود تا کیفیت ۳۶۰p",
            "محدودیت ۵۰ هرباکس در ماه",
            "جست‌وجوی وب در چت پیوی (با سقف)",
            "دانلودر واقعی: لینک → فهرست → تعداد کم → کیفیت → کپشن ساده",
            "پشتیبانی یوتیوب و سایر سایت‌های yt-dlp (با لینک)",
            "ارسال فایل واقعی در همان پیوی",
            "بدون تقسیم پارت (فایل >۲۰ مگ ارسال نمی‌شود)",
            "بدون ارسال به گروه/کانال مقصد",
        ],
    },
    "silver": {
        "code": "silver",
        "emoji": "🥈",
        "name_fa": "نقره‌ای",
        "title_fa": "سازنده محتوا",
        "tagline": "برای کسی که مرتب محتوا جمع و در کانال خود بازنشر می‌کند.",
        "summary": "دانلود ۴۸۰p و ۱۵۰ پست/ماه + مقصد + پارت + کپشن هوشمند + بازه.",
        "features": {
            "real_download": True,
            "max_height": 480,
            "monthly_posts": 150,
            "monthly_tokens": 150.0,
            "web_search": True,
            "part_split": True,
            "destination": True,
            "posting_ranges": True,
            "header_tag": True,
            "smart_caption": "smart",
            "rate_retry": True,
            "canned": False,
            "feature_locks": False,
            "download_gate": False,
            "instagram": False,
            "ai_chat": True,
            "image_gen": True,
            "chat_quota_daily": 150,
            "web_quota_daily": 60,
            "nontext_reply": True,
            "addon_topic_search": True,
            "addon_repo_post": True,
            "addon_caption": True,
            "addon_repo_target": True,
        },
        "catalog": [
            "همهٔ امکانات پلن برنزی",
            "دانلود تا کیفیت ۴۸۰p",
            "محدودیت ۱۵۰ هرباکس در ماه",
            "تعداد بیشتر + انتخاب بازه («۲۰ تا ۵۰») و «همه»",
            "فرم کامل: نوع → تعداد → کیفیت → کپشن → پیام هدر → تگ",
            "ارسال به گروه/کانال مقصد",
            "انتخاب اندازهٔ پارت برای محتوای بلند (خودکار/دقیقه/مگ)",
            "کپشن هوشمند با ایموجی + تگ (ارسال بولد)",
            "تحمل «Too Many Requests» (صبر و تلاش دوباره)",
            "آرشیو دانلودها",
        ],
    },
    "gold": {
        "code": "gold",
        "emoji": "🥇",
        "name_fa": "طلایی",
        "title_fa": "مدیر کانال",
        "tagline": "برای ادمین‌های بزرگ با کنترل کامل روی دسترسی و دانلود.",
        "summary": "دانلود ۱۰۸۰p و ۳۰۰ پست/ماه + پیام آماده + ۵ قفل + دروازهٔ دانلود.",
        "features": {
            "real_download": True,
            "max_height": 1080,
            "monthly_posts": 300,
            "monthly_tokens": 300.0,
            "web_search": True,
            "part_split": True,
            "destination": True,
            "posting_ranges": True,
            "header_tag": True,
            "smart_caption": "smart",
            "rate_retry": True,
            "canned": True,
            "feature_locks": True,
            "download_gate": True,
            "instagram": False,
            "ai_chat": True,
            "image_gen": True,
            "chat_quota_daily": 500,
            "web_quota_daily": 200,
            "nontext_reply": True,
            "addon_topic_search": True,
            "addon_repo_post": True,
            "addon_caption": True,
            "addon_repo_target": True,
        },
        "catalog": [
            "همهٔ امکانات پلن نقره‌ای",
            "دانلود تا کیفیت ۱۰۸۰p/best",
            "محدودیت ۳۰۰ هرباکس در ماه",
            "پیام‌های آمادهٔ زمان‌بندی‌شده (هر پیام بازهٔ خودش)",
            "پنج قفل مستقل قابلیت (AI/وب/دانلودر/آماده/غیرمتنی)",
            "سقف‌های بالاتر و پشتیبانی از حجم بالا",
            "داشبورد اختصاصی پیوی + آرشیو کامل",
            "کنترل دروازهٔ دانلود (شرط + تأیید دستی)",
        ],
    },
}


# ---------------------------------------------------------------------------
# Resolution helpers
# ---------------------------------------------------------------------------


def _clean(value: Any) -> Optional[str]:
    raw = str(value or "").strip().lower()
    return raw or None


def default_group_plan() -> str:
    code = _clean(getattr(settings, "SUBSCRIPTION_DEFAULT_GROUP_PLAN", ""))
    return code if code in GROUP_PLANS else "gold"


def default_pv_plan() -> str:
    code = _clean(getattr(settings, "SUBSCRIPTION_DEFAULT_PV_PLAN", ""))
    return code if code in PV_PLANS else "free"


def normalize_group_plan(value: Any) -> str:
    code = _clean(value)
    return code if code in GROUP_PLANS else default_group_plan()


def normalize_pv_plan(value: Any) -> str:
    code = _clean(value)
    return code if code in PV_PLANS else default_pv_plan()


def group_plan_code(config: Any) -> str:
    """Resolve the effective group plan code from a ``GroupConfig`` (or dict)."""

    value = None
    if config is not None:
        if isinstance(config, dict):
            value = config.get("subscription_plan")
        else:
            value = getattr(config, "subscription_plan", None)
    return normalize_group_plan(value)


def pv_plan_code(contact: Any) -> str:
    """Resolve the effective PV plan code from a ``PrivateChatContact``."""

    value = None
    if contact is not None:
        if isinstance(contact, dict):
            value = contact.get("subscription_plan")
        else:
            value = getattr(contact, "subscription_plan", None)
    return normalize_pv_plan(value)


def group_features(plan: Any) -> Dict[str, Any]:
    code = normalize_group_plan(plan)
    return GROUP_PLANS[code]["features"]


def pv_features(plan: Any) -> Dict[str, Any]:
    code = normalize_pv_plan(plan)
    return PV_PLANS[code]["features"]


def group_plan(config: Any) -> Dict[str, Any]:
    return GROUP_PLANS[group_plan_code(config)]


def pv_plan(contact: Any) -> Dict[str, Any]:
    return PV_PLANS[pv_plan_code(contact)]


def enforcement_on() -> bool:
    return bool(getattr(settings, "SUBSCRIPTION_ENFORCED", True))


def group_feature(config: Any, name: str, *, default: bool = False) -> bool:
    """Feature flag for a group plan (honours ``SUBSCRIPTION_ENFORCED``)."""

    if not enforcement_on():
        return True
    return bool(group_features(group_plan_code(config)).get(name, default))


def pv_feature(contact: Any, name: str, *, default: bool = False) -> Any:
    if not enforcement_on():
        # When enforcement is off, behave as the top plan.
        return PV_PLANS["gold"]["features"].get(name, default)
    return pv_features(pv_plan_code(contact)).get(name, default)


# ---------------------------------------------------------------------------
# Per-user add-ons (Section 2)
# ---------------------------------------------------------------------------
# Four downloader features were detached from the plan into standalone per-user
# add-ons: topic search, posting to a repository, caption creation and posting
# to a *specific* repository target.  Each add-on is a nullable per-user toggle
# (``addon_<name>`` on ``private_chat_contacts``); NULL inherits the plan default
# (``addon_<name>`` in the plan features).  This preserves the current behaviour
# by default while letting an admin grant/revoke one add-on per user.
PV_ADDONS: Dict[str, str] = {
    "topic_search": "جست‌وجوی موضوعی",
    "repo_post": "ارسال به مخزن",
    "caption": "ایجاد کپشن",
    "repo_target": "ارسال به مخزن مورد نظر",
}


def _contact_attr(contact: Any, name: str) -> Any:
    if contact is None:
        return None
    if isinstance(contact, dict):
        return contact.get(name)
    return getattr(contact, name, None)


def plan_addon_default(contact: Any, name: str) -> bool:
    key = f"addon_{name}"
    if not enforcement_on():
        return True
    return bool(pv_features(pv_plan_code(contact)).get(key, False))


def effective_pv_addon(contact: Any, name: str) -> bool:
    """Resolve one add-on for a contact (per-user toggle wins over plan)."""

    if not enforcement_on():
        return True
    toggle = _contact_attr(contact, f"addon_{name}")
    if toggle is not None:
        return bool(toggle)
    return plan_addon_default(contact, name)


def effective_pv_addons(contact: Any) -> Dict[str, bool]:
    return {name: effective_pv_addon(contact, name) for name in PV_ADDONS}


def normalize_billing_mode(value: Any) -> Optional[str]:
    raw = _clean(value)
    return raw if raw in ("plan", "tokens") else None


_default_billing_mode_override: Optional[str] = None


def set_default_billing_mode(value: Any) -> None:
    global _default_billing_mode_override
    _default_billing_mode_override = normalize_billing_mode(value)


def effective_billing_mode(contact: Any) -> str:
    """Usage mode for a contact: ``plan`` (subscription/presets) or ``tokens``.

    A per-user ``billing_mode`` wins; otherwise the admin-edited system default
    (loaded from ``subscription_settings``) applies; finally the config default.
    """

    mode = normalize_billing_mode(_contact_attr(contact, "billing_mode"))
    if mode:
        return mode
    if _default_billing_mode_override:
        return _default_billing_mode_override
    return normalize_billing_mode(getattr(settings, "SUBSCRIPTION_DEFAULT_BILLING_MODE", "")) or "plan"


# ---------------------------------------------------------------------------
# Quality menu helpers (PV downloader)
# ---------------------------------------------------------------------------


def pv_max_height(contact: Any) -> int:
    if not enforcement_on():
        return int(settings.PV_DOWNLOAD_MAX_HEIGHT or 1080)
    try:
        value = int(pv_features(pv_plan_code(contact)).get("max_height") or 1080)
    except (TypeError, ValueError):
        value = 1080
    ceiling = int(settings.PV_DOWNLOAD_MAX_HEIGHT or 1080)
    return min(value, ceiling)


def quality_options_for(max_height: int):
    """Filter ``pv_downloader.QUALITY_OPTIONS`` by a plan height ceiling.

    Imported lazily to avoid a circular import (``pv_downloader`` imports this
    module).  ``best`` and ``audio`` are always kept; numeric options above the
    ceiling are dropped.
    """

    from app.bot.services import pv_downloader

    height_map = {"1080": 1080, "720": 720, "480": 480, "360": 360}
    out = []
    for key, label in pv_downloader.QUALITY_OPTIONS:
        if key == "audio":
            out.append((key, label))
            continue
        if key == "best":
            out.append((key, f"بهترین کیفیت موجود (حداکثر {int(max_height)}p)"))
            continue
        h = height_map.get(key, 0)
        if h <= int(max_height or 1080):
            out.append((key, label))
    return out or [("best", f"بهترین کیفیت موجود (حداکثر {int(max_height)}p)")]


# ---------------------------------------------------------------------------
# PV monthly post quota
# ---------------------------------------------------------------------------


def month_start(now: Optional[datetime] = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def pv_monthly_limit(contact: Any) -> int:
    if not enforcement_on():
        return 1_000_000
    try:
        return int(pv_features(pv_plan_code(contact)).get("monthly_posts") or 0)
    except (TypeError, ValueError):
        return 0


def effective_pv_monthly_limit(contact: Any) -> int:
    """Per-user monthly download cap actually enforced (0 = unlimited).

    A dashboard override (``download_limit_override``) wins over the plan
    limit; ``None`` means "use the plan".  When enforcement is globally off the
    cap is unlimited.
    """

    override = None
    if contact is not None:
        if isinstance(contact, dict):
            override = contact.get("download_limit_override")
        else:
            override = getattr(contact, "download_limit_override", None)
    if override is not None:
        try:
            return int(override)
        except (TypeError, ValueError):
            pass
    return pv_monthly_limit(contact)


def download_quota_reset_at(contact: Any) -> Optional[datetime]:
    if contact is None:
        return None
    if isinstance(contact, dict):
        return contact.get("download_quota_reset_at")
    return getattr(contact, "download_quota_reset_at", None)


def pv_chat_daily_limit(contact: Any) -> int:
    if not enforcement_on():
        return 1_000_000
    try:
        return int(pv_features(pv_plan_code(contact)).get("chat_quota_daily") or 0)
    except (TypeError, ValueError):
        return 0


PV_CHAT_INTENT = "chat"

# Exact message sent when a PV user's token/credit or subscription quota is
# exhausted (token balance zero, insufficient balance or monthly cap reached).
QUOTA_EXHAUSTED_MESSAGE = (
    "شما به سقف مصرف هرباکس/اشتراک خود رسیدید برای شارژ کردن یا خرید دوباره ی "
    "هرباکس به پیوی مالک من یعنی @HoseinChaman مراجعه کنی"
)


async def pv_chat_used_today(db: Any, user_id: str) -> int:
    """Count AI chat replies Herby sent to ``user_id`` today (UTC)."""

    from datetime import datetime, time, timezone

    from sqlalchemy import func, select

    from app.models.private_chat import PrivateChatMessage

    try:
        now = datetime.now(timezone.utc)
        start = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
        stmt = select(func.count(PrivateChatMessage.id)).where(
            PrivateChatMessage.user_id == str(user_id),
            PrivateChatMessage.direction == "out",
            PrivateChatMessage.intent == PV_CHAT_INTENT,
            PrivateChatMessage.created_at >= start,
        )
        value = (await db.execute(stmt)).scalar_one_or_none()
        return int(value or 0)
    except Exception:  # pragma: no cover - defensive
        return 0


async def pv_posts_used_this_month(
    db: Any, user_id: str, *, since: Optional[datetime] = None
) -> int:
    """Count downloaded posts created for ``user_id`` in the current month.

    Only real download items count; cancelled items are excluded.  When
    ``since`` (a per-user quota reset timestamp) is later than the month start,
    counting restarts from it so an admin "reset" truly frees the quota.  A
    missing ``pv_download_items`` table (older DB) yields 0 rather than an error.
    """

    from sqlalchemy import func, select

    from app.models.private_chat import PvDownloadItem

    try:
        start = month_start()
        if isinstance(since, datetime):
            moment = since if since.tzinfo is not None else since.replace(tzinfo=timezone.utc)
            if moment > start:
                start = moment
        stmt = select(func.count(PvDownloadItem.id)).where(
            PvDownloadItem.user_id == str(user_id),
            PvDownloadItem.created_at >= start,
            PvDownloadItem.status != "cancelled",
        )
        value = (await db.execute(stmt)).scalar_one_or_none()
        return int(value or 0)
    except Exception:  # pragma: no cover - defensive (schema not migrated)
        return 0


# ---------------------------------------------------------------------------
# PV token/credit system (item 6)
# ---------------------------------------------------------------------------
# Each downloader operation costs tokens per a fixed price list.  A *short* is
# charged once; a *long* video is charged **per part** actually sent to Eitaa.
# Tokens are deducted only after a real bridge ``ok=true`` result confirms the
# send (see ``pv_downloader.reconcile_download_items``), so failed/cancelled
# downloads are free.  The balance comes from the plan and an admin can charge or
# reset it from the dashboard (next to the subscriptions).
TOKEN_PRICES: Dict[str, Dict[str, float]] = {
    "short": {"best": 2.5, "1080": 2.5, "720": 2.0, "480": 1.5, "360": 1.0, "240": 1.0, "audio": 1.0},
    "long": {"best": 3.0, "1080": 3.0, "720": 2.0, "480": 1.5, "360": 1.0, "240": 1.0, "audio": 1.0},
}
_TOKEN_TIERS = ("1080", "720", "480", "360", "240", "audio", "best")

# The dashboard can edit every rate (Section 2).  ``TOKEN_PRICES`` stays as the
# built-in default; an admin override is loaded from ``subscription_settings``
# and kept in memory here so the (sync) ``download_cost`` always charges the
# current, real rate.
_DEFAULT_TOKEN_PRICES: Dict[str, Dict[str, float]] = copy.deepcopy(TOKEN_PRICES)
_pricing_override: Optional[Dict[str, Dict[str, float]]] = None


def normalize_token_prices(raw: Any) -> Dict[str, Dict[str, float]]:
    """Validate/normalise an admin-edited price map (unknown keys ignored)."""

    base = copy.deepcopy(_DEFAULT_TOKEN_PRICES)
    if not isinstance(raw, dict):
        return base
    for kind in ("short", "long"):
        table = raw.get(kind)
        if not isinstance(table, dict):
            continue
        for tier in list(base[kind].keys()):
            if tier in table:
                try:
                    value = float(table[tier])
                except (TypeError, ValueError):
                    continue
                if value >= 0:
                    base[kind][tier] = round(value, 2)
    return base


def set_token_prices(raw: Any) -> None:
    """Apply an in-memory pricing override (``None``/empty restores defaults)."""

    global _pricing_override
    _pricing_override = normalize_token_prices(raw) if raw else None


def current_token_prices() -> Dict[str, Dict[str, float]]:
    return _pricing_override or TOKEN_PRICES


def token_tier(quality: Any) -> str:
    """Normalise a quality key to a price tier (``360`` is the floor tier)."""

    key = str(quality or "best").strip().lower()
    if key in TOKEN_PRICES["short"]:
        return key
    if key.isdigit():
        return "360" if int(key) <= 360 else "best"
    return "best"


def download_cost(
    kind: str,
    quality: Any,
    *,
    parts: int = 1,
    duration: Optional[float] = None,
    size: Optional[int] = None,
) -> float:
    """Token cost for one delivered download (item 6).

    ``kind`` is ``"short"`` or ``"long"`` (anything else is treated as short).
    A short is charged once; a long video is charged **per part**.  The top
    quality (``best``/``1080``) costs 2.5 for a short and 2.5–3 for a long part
    (3.0 when the part is long/large), matching the size/time rule in the price
    list.
    """

    is_long = str(kind or "").strip().lower() == "long"
    table = current_token_prices()["long" if is_long else "short"]
    tier = token_tier(quality)
    base = float(table.get(tier, table["360"]))
    if is_long and tier in {"best", "1080"}:
        big = (duration is not None and float(duration or 0) >= 600) or (
            size is not None and int(size or 0) >= 15 * 1024 * 1024
        )
        base = 3.0 if big else 2.5
    return round(base * max(1, int(parts or 1)), 2)


def estimate_request_cost(kind: str, quality: Any, count: int) -> float:
    """A conservative pre-flight token estimate for ``count`` chosen posts.

    Shorts are estimated one short each; long posts are estimated one part each
    (a split into more parts costs more, which is settled per real part at
    reconcile time).  Used only to refuse a request that clearly cannot afford
    its selection.
    """

    n = max(0, int(count or 0))
    return round(float(download_cost(kind, quality)) * n, 2)


def token_grant(contact: Any) -> float:
    """The plan's monthly token grant (0 = no grant / unlimited when off)."""

    if not enforcement_on():
        return 1_000_000.0
    try:
        return float(pv_features(pv_plan_code(contact)).get("monthly_tokens") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def token_reset_at(contact: Any) -> Optional[datetime]:
    if contact is None:
        return None
    if isinstance(contact, dict):
        return contact.get("token_reset_at")
    return getattr(contact, "token_reset_at", None)


def effective_token_balance(
    contact: Any, *, now: Optional[datetime] = None
) -> Optional[float]:
    """The token balance actually enforced (``None`` = unlimited).

    An explicit per-user ``token_balance`` (set by an admin or a deduction) wins
    over the plan grant; ``0`` really means "no tokens left".  When a new month
    began after the last charge/reset (``token_reset_at``), the plan grant is
    restored.  When enforcement is globally off the balance is effectively
    unlimited.
    """

    grant = token_grant(contact)
    reset = token_reset_at(contact)
    if reset is not None:
        moment = reset if reset.tzinfo is not None else reset.replace(tzinfo=timezone.utc)
        if month_start(now or datetime.now(timezone.utc)) > moment:
            return None if grant <= 0 else grant
    raw = None
    if contact is not None:
        raw = contact.get("token_balance") if isinstance(contact, dict) else getattr(contact, "token_balance", None)
    if raw is None:
        return None if grant <= 0 else grant
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None if grant <= 0 else grant
    return max(0.0, value)


def token_price_list() -> List[Dict[str, Any]]:
    """Ready-to-render price list for the dashboard (item 6).

    Values come from ``current_token_prices()`` so the dashboard shows the real,
    admin-edited rate (Section 2), not a hardcoded copy.
    """

    prices = current_token_prices()
    short = prices["short"]
    long_ = prices["long"]
    return [
        {
            "kind": "short",
            "label": "کلیپ کوتاه (Short / Reel)",
            "rows": [
                {"quality": "۱۰۸۰p / بهترین", "cost": short.get("best", 2.5)},
                {"quality": "۷۲۰p", "cost": short.get("720", 2.0)},
                {"quality": "۴۸۰p", "cost": short.get("480", 1.5)},
                {"quality": "۳۶۰p و پایین‌تر", "cost": short.get("360", 1.0)},
            ],
        },
        {
            "kind": "long",
            "label": "ویدیوی بلند (به‌ازای هر پارت ارسالی)",
            "rows": [
                {"quality": "۱۰۸۰p / بهترین (۲.۵ تا ۳ بر اساس حجم/زمان)", "cost": long_.get("best", 3.0)},
                {"quality": "۷۲۰p", "cost": long_.get("720", 2.0)},
                {"quality": "۴۸۰p", "cost": long_.get("480", 1.5)},
                {"quality": "۳۶۰p و پایین‌تر", "cost": long_.get("360", 1.0)},
            ],
        },
    ]



# ---------------------------------------------------------------------------
# Pricing settings persistence (dashboard-editable rates — Section 2)
# ---------------------------------------------------------------------------


async def get_subscription_settings(db: Any) -> Any:
    """Return (creating if needed) the singleton pricing-settings row."""

    from sqlalchemy import select

    from app.models.private_chat import SubscriptionSetting

    row = (
        await db.execute(
            select(SubscriptionSetting).where(SubscriptionSetting.id == "global")
        )
    ).scalar_one_or_none()
    if row is None:
        row = SubscriptionSetting(
            id="global",
            token_prices={},
            addon_prices={},
            default_billing_mode=normalize_billing_mode(
                getattr(settings, "SUBSCRIPTION_DEFAULT_BILLING_MODE", "")
            )
            or "plan",
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
    return row


async def load_pricing(db: Any) -> Any:
    """Load the persisted rates into memory (called at startup / on read)."""

    row = await get_subscription_settings(db)
    set_token_prices(row.token_prices if row.token_prices else None)
    set_default_billing_mode(row.default_billing_mode)
    return row


async def update_pricing(
    db: Any,
    *,
    token_prices: Optional[Dict[str, Any]] = None,
    addon_prices: Optional[Dict[str, Any]] = None,
    default_billing_mode: Optional[str] = None,
    actor: Optional[str] = None,
) -> Any:
    """Persist edited rates and refresh the in-memory override."""

    row = await get_subscription_settings(db)
    if token_prices is not None:
        normalised = normalize_token_prices(token_prices)
        row.token_prices = normalised
        set_token_prices(normalised)
    if addon_prices is not None:
        row.addon_prices = dict(addon_prices or {})
    if default_billing_mode is not None:
        mode = normalize_billing_mode(default_billing_mode)
        if mode:
            row.default_billing_mode = mode
            set_default_billing_mode(mode)
    row.updated_by = (str(actor)[:100] if actor else None)
    await db.commit()
    await db.refresh(row)
    return row


def pricing_payload() -> Dict[str, Any]:
    """Editable-rate payload for the dashboard (current + defaults)."""

    return {
        "token_prices": current_token_prices(),
        "default_token_prices": _DEFAULT_TOKEN_PRICES,
        "token_tiers": list(_TOKEN_TIERS),
        "price_rows": token_price_list(),
    }


# ---------------------------------------------------------------------------
# Catalog serialization for the dashboard/API
# ---------------------------------------------------------------------------


def group_plan_catalog() -> List[Dict[str, Any]]:
    return [GROUP_PLANS[code] for code in GROUP_PLAN_CODES]


def pv_plan_catalog() -> List[Dict[str, Any]]:
    return [PV_PLANS[code] for code in PV_PLAN_CODES]


def catalog_payload() -> Dict[str, Any]:
    return {
        "group_plans": group_plan_catalog(),
        "pv_plans": pv_plan_catalog(),
        "token_prices": token_price_list(),
        "pricing": pricing_payload(),
        "addons": [{"key": k, "label": v} for k, v in PV_ADDONS.items()],
        "billing_modes": [
            {"key": "plan", "label": "پلن اشتراک / پریست‌های آماده"},
            {"key": "tokens", "label": "خرید هرباکس (پرداخت به‌ازای مصرف)"},
        ],
        "default_group_plan": default_group_plan(),
        "default_pv_plan": default_pv_plan(),
        "enforced": enforcement_on(),
        "note": (
            "پلن هر گروه/کاربر به‌صورت مستقل قابل انتخاب است؛ نبود پلن یعنی پلن "
            "پیش‌فرض سامانه. قفل‌ها در همهٔ پلن‌های گروهی فعال‌اند (موتور قفل "
            "واقعی هفت مجوز ایتا را پوشش می‌دهد). هر عملیات دانلود به‌اندازهٔ "
            "فهرست قیمت هرباکس کم می‌کند و هرباکس فقط پس از ارسال واقعی کسر می‌شود."
        ),
    }
