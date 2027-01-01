"""Dashboard HTML pages and JSON API for Herby (Eitaa + Ollama)."""

from __future__ import annotations

import asyncio
import json
import platform as py_platform
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    COOKIE_NAME,
    CSRF_COOKIE_NAME,
    get_db,
    optional_principal,
    require_owner,
    verify_dashboard_secret,
)
from app.core.auth import (
    Principal,
    audit_event,
    authenticate_user,
    change_password,
    create_session,
    create_user,
    list_user_sessions,
    list_users,
    revoke_all_user_sessions,
    revoke_token,
    update_user,
    user_scopes,
)
from app.core.rate_limit import enforce_rate_limit
from app.bot.handlers.natural import HELP_SECTIONS, HELP_TEXT
from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services import private_chat as private_chat_service
from app.bot.services import pv_downloader
from app.bot.services import pv_presets as pv_presets_service
from app.bot.services import downloader_plugins as downloader_plugins_service
from app.bot.services import rules as rules_service
from app.bot.services import subscriptions as subscriptions_service
from app.bot.services import post_admin as post_admin_service
from app.bot.services import telegram_source as telegram_source_service
from app.core.operations import reconcile_outbox_results, scrub_text
from app.bot.services.group_chat import (
    CHATBOT_DEFAULTS,
    TRIGGER_LABELS,
    chatbot_config,
    process_group_event,
    recent_events,
)
from app.bot.services.ai import OllamaEngine
from app.bot.services.herby_agent import load_history, save_history
from app.bot.services.herby_commands import handle_text_command
from app.bot.services.locks import (
    LOCK_DEFINITIONS,
    LOCK_KEYS,
    apply_group_lock_state,
    group_profile_from_locks,
    lock_meta,
)
from app.core.config import settings
from app.models.ai import AIConversation
from app.models.command import AutoReply, CustomCommand
from app.models.features import ActivityLog, ErrorLog
from app.models.group import Group, GroupConfig
from app.models.invite import InviteLink
from app.models.member import Member
from app.models.message import DeletedMessage, MessageStat
from app.models.moderation import Ban, ModerationLog, Restriction
from app.models.private_chat import (
    PrivateChatContact,
    PvDownloadItem,
    PvDownloadPreset,
    PvDownloadRequest,
)
from app.models.post_admin import (
    PostAdminRequest,
    PostAdminSetting,
    PostAdminSource,
)
from app.models.stats import GroupStat
from app.models.wordfilter import WordFilter
from app.schemas.base import MessageResponse
from app.schemas.chatbot import (
    BridgeBindRequest,
    BridgeRestartRequest,
    BridgeStartRequest,
    ChatbotConfigUpdate,
    ChatbotEventRequest,
    ChatbotSimulateRequest,
    InboundReplyTo,
    PrivateChatContactCreate,
    PrivateChatContactUpdate,
    PrivateChatGateDecision,
    PrivateChatSettingsUpdate,
    PvCannedMessageCreate,
    PvCannedMessageUpdate,
    PvCookiesUpload,
    PvDownloaderSettingsUpdate,
    PvDownloadLimitUpdate,
    PvDownloadPresetCreate,
    PvDownloadPresetUpdate,
    PvPotProviderUpdate,
    PvTokenUpdate,
    PvAddonUpdate,
    SubscriptionAssign,
    SubscriptionPricingUpdate,
    PostAdminSettingsUpdate,
    PostAdminSourceCreate,
    PostAdminRequestCreate,
    PostAdminRequestUpdate,
    PostAdminPlanAssign,
)
from app.schemas.dashboard import (
    AiConfigUpdateRequest,
    ChangePasswordRequest,
    CurseWordAddRequest,
    BroadcastRequest,
    ChatRequest,
    ChatResponse,
    CleanupDashboardRequest,
    FeatureSettingsUpdate,
    GroupCreateRequest,
    MemoryCreateDashboardRequest,
    PlatformTestRequest,
    RulesReferenceRequest,
    RulesSaveRequest,
    RulesSendRequest,
    SavedReportCreateRequest,
    ScheduleCreateDashboardRequest,
    TestSendRequest,
    UserCreateRequest,
    UserUpdateRequest,
    WelcomePreviewRequest,
    WelcomeSendRequest,
)
from app.schemas.group import (
    GroupConfigRead,
    GroupConfigUpdate,
    GroupRead,
    GroupUpdate,
    LockToggle,
)
from app.schemas.wordfilter import WordFilterCreate, WordFilterRead

# --- مرجع کامل دستورات هربی (دسته‌بندی شده، مرتب و با توضیحات) ---
COMMAND_SECTIONS: List[Dict[str, Any]] = [
    {
        "title": "⚡ دستورهای کوتاه",
        "badge_class": "on",
        "description": "دستورهای سریع و مرسوم برای مدیریت/group و اطلاعات پایه.",
        "count": 6,
        "commands": [
            {
                "name": "قفل گروه / قفل",
                "description": "بستن هر ۷ مجوز اعضای عادی (۰ مجوز باز) – گروه کاملاً قفل می‌شود.",
                "usage": "«قفل گروه» یا «قفل»",
            },
            {
                "name": "باز گروه / باز",
                "description": "بازگرداندن حالت باز ایتا (۴ مجوز باز: پیام، فوروارد، رسانه، استیکر).",
                "usage": "«باز گروه» یا «باز»",
            },
            {
                "name": "آمار",
                "description": "جدول آمار ۲۴ ساعت اخیر + لیدربورد کاربران فعال.",
                "usage": "«آمار»",
            },
            {
                "name": "راهنما",
                "description": "نمایش کامل فهرست دستورهای هربی.",
                "usage": "«راهنما»",
            },
            {
                "name": "لود",
                "description": "بررسی آماده‌بودن هruby و اتصال Ollama.",
                "usage": "«لود»",
            },
            {
                "name": "لینک دعوت",
                "description": "نمایش لینک دعوت ثبت‌شده گروه.",
                "usage": "«لینک دعوت»",
            },
        ],
    },
    {
        "title": "🔐 مجوزهای گروه (۷ مجوز ایتا)",
        "badge_class": "warn",
        "description": "قفل/باز کردن هر یک از ۷ مجوز اصلی اعضا در ایتا.",
        "count": 7,
        "commands": [
            {
                "name": "ارسال پیام",
                "description": "مجاز/ممنوع بودن ارسال پیام متنی توسط اعضا.",
                "usage": "«قفل ارسال پیام» / «باز کردن ارسال پیام»",
            },
            {
                "name": "ارسال فوروارد",
                "description": "مجاز/ممنوع بودن ارسال پیام‌های فوروارد شده.",
                "usage": "«قفل فوروارد» / «باز کردن فوروارد»",
            },
            {
                "name": "ارسال رسانه",
                "description": "مجاز/ممنوع بودن ارسال فایل، عکس، ویدیو.",
                "usage": "«قفل رسانه» / «باز کردن رسانه»",
            },
            {
                "name": "ارسال استیکر و گیف",
                "description": "مجاز/ممنوع بودن ارسال استیکر و گیف.",
                "usage": "«قفل استیکر» / «باز کردن استیکر»",
            },
            {
                "name": "افزودن کاربران",
                "description": "مجاز/ممنوع بودن افزودن عضو جدید به گروه.",
                "usage": "«قفل افزودن کاربر» / «باز کردن افزودن کاربر»",
            },
            {
                "name": "مشاهده اعضا",
                "description": "مجاز/ممنوع بودن مشاهده لیست اعضا.",
                "usage": "«قفل مشاهده اعضا» / «باز کردن مشاهده اعضا»",
            },
            {
                "name": "درج لینک",
                "description": "مجاز/ممنوع بودن ارسال لینک در گروه.",
                "usage": "«قفل درج لینک» / «باز کردن درج لینک»",
            },
        ],
    },
    {
        "title": "👮 کنترل کاربران و مدیران",
        "badge_class": "warn",
        "description": "مدیریت بن، سکوت، اخطار، اخراج، مدیر و کاربران ویژه.",
        "count": 14,
        "commands": [
            {
                "name": "بن / رفع بن",
                "description": "اضافه کردن یا حذف کاربر از لیست بن گروه.",
                "usage": "«بن @user» / «رفع بن @user» / «لیست بن» / «پاکسازی بن‌ها»",
            },
            {
                "name": "سکوت / لغو سکوت",
                "description": "سکوت موقت کاربر با مشخص کردن دقیقه.",
                "usage": "«سکوت @user 26» / «لغو سکوت @user» / «لیست سکوت»",
            },
            {
                "name": "اخطار / کسر اخطار",
                "description": "ارسال اخطار به کاربر و نمایش تعداد اخطارها.",
                "usage": "«اخطار @user» / «کسر اخطار @user» / «تعداد اخطار 4»",
            },
            {
                "name": "اخراج",
                "description": "حذف کاربر از گروه.",
                "usage": "«اخراج @user»",
            },
            {
                "name": "پین / آنپین",
                "description": "سنجاق یا باز کردن سنجاق یک پیام.",
                "usage": "«پین» / «آنپین»",
            },
            {
                "name": "حذف پیام",
                "description": "حذف یک پیام خاص یا تعداد مشخص پیام.",
                "usage": "«حذف پیام» / «حذف 100»",
            },
            {
                "name": "افزودن مدیر / عزل مدیر",
                "description": "مدیریت لیست مدیران هruby در گروه.",
                "usage": "«افزودن مدیر @user» / «عزل مدیر @user» / «لیست مدیران»",
            },
            {
                "name": "افزودن ویژه / عزل ویژه",
                "description": "مدیریت لیست کاربران ویژه گروه.",
                "usage": "«افزودن ویژه @user» / «عزل ویژه @user» / «لیست ویژه»",
            },
        ],
    },
    {
        "title": "📜 قوانین و لینک دعوت",
        "badge_class": "info",
        "description": "ذخیره، پیش‌نمایش، ارسال و نسخه‌بندی قوانین گروه.",
        "count": 5,
        "commands": [
            {
                "name": "تنظیم قوانین",
                "description": "ذخیره قوانین گروه (پیام عادی جداگانه، بدون تغییر بیوی/درباره، بدون پین خودکار).",
                "usage": "«تنظیم قوانین : ۱. احترام...»",
            },
            {
                "name": "قوانین",
                "description": "نمایش قوانین فعلی گروه.",
                "usage": "«قوانین»",
            },
            {
                "name": "تاریخچه قوانین",
                "description": "نمایش نسخه‌های قبلی قوانین.",
                "usage": "«تاریخچه قوانین»",
            },
            {
                "name": "ارسال قوانین",
                "description": "ارسال قوانین به صف پل ایتا برای گروه.",
                "usage": "دکمهٔ «ارسال قوانین به گروه» در داشبورد",
            },
            {
                "name": "لینک دعوت",
                "description": "نمایش لینک دعوت ثبت‌شده گروه.",
                "usage": "«لینک دعوت»",
            },
        ],
    },
    {
        "title": "🗑 پاک‌سازی پیام‌ها",
        "badge_class": "warn",
        "description": "پاک‌سازی دسته‌ای پیام‌ها با دسته‌بندی و تأیید صریح.",
        "count": 7,
        "commands": [
            {
                "name": "پاک‌سازی کلمه",
                "description": "پاک‌سازی پیام‌های اخیر حاوی کلمات زشت/مستهجنِ لیست داشبورد و گزارش تعداد.",
                "usage": "«پاک‌سازی کلمه»",
            },
            {
                "name": "پاک‌سازی تبلیغات",
                "description": "پاک‌سازی پیام‌های تبلیغاتی با تایید.",
                "usage": "«پاک‌سازی تبلیغات تایید»",
            },
            {
                "name": "پاک‌سازی اسپم",
                "description": "پاک‌سازی پیام‌های اسپم با تایید.",
                "usage": "«پاک‌سازی اسپم تایید»",
            },
            {
                "name": "پاک‌سازی تکراری‌ها",
                "description": "پاک‌سازی پیام‌های تکراری با تایید.",
                "usage": "«پاک‌سازی تکراری‌ها تایید»",
            },
            {
                "name": "پاک‌سازی گیف‌ها",
                "description": "پاک‌سازی پیام‌های گیف با تایید.",
                "usage": "«پاک‌سازی گیف‌ها تایید»",
            },
            {
                "name": "پاک‌سازی لینک‌ها",
                "description": "پاک‌سازی پیام‌های حاوی لینک با تایید.",
                "usage": "«پاک‌سازی لینک‌ها تایید»",
            },
            {
                "name": "پاک‌سازی همه پیام‌ها",
                "description": "پاک‌سازی کلیه پیام‌ها با تایید قطعی.",
                "usage": "«پاک‌سازی همه پیام‌ها تایید»",
            },
        ],
    },
    {
        "title": "🎲 سرگرمی، آب‌وهوا و اطلاعات",
        "badge_class": "info",
        "description": "جوک، فکت، فال حافظ، قرآن، نقل‌قول، هوا، نرخ ارز، خبر و جستجو.",
        "count": 13,
        "commands": [
            {
                "name": "جوک / فکت",
                "description": "جوک یا دانستنی جالب متنوع بدون تکرار.",
                "usage": "«جوک» / «فکت»",
            },
            {
                "name": "فال حافظ",
                "description": "فال تصادفی با شعر اصیل و تعبیر.",
                "usage": "«فال حافظ»",
            },
            {
                "name": "قرآن",
                "description": "خواندن آیه قرآن.",
                "usage": "«آیه قرآن»",
            },
            {
                "name": "نقل‌قول روز",
                "description": "عبارت/عرض روزانه.",
                "usage": "«عبارت روزانه»",
            },
            {
                "name": "هوا",
                "description": "وضعیت هوای فعلی و پیش‌بینی ۳ روزه.",
                "usage": "«هوا تهران»",
            },
            {
                "name": "محاسبه",
                "description": "محاسبه ریاضی امن (جمع، تفریق، ضرب، تقسیم، جذر، فاکتوریل).",
                "usage": "«۲+۲» / «جذر ۱۶»",
            },
            {
                "name": "ارز / طلا / بورس",
                "description": "نرخ ارز، طلا و سکه با منبع و زمان.",
                "usage": "«ارز» / «قیمت طلا» / «بورس»",
            },
            {
                "name": "اخبار",
                "description": "آخرین اخبار با منبع و لینک.",
                "usage": "«اخبار ایران»",
            },
            {
                "name": "جستجو وب",
                "description": "جستجوی اینترنتی با منبع و خلاصه.",
                "usage": "«جستجو کن هوش مصنوعی»",
            },
        ],
    },
    {
        "title": "🤖 هوش مصنوعی و chات",
        "badge_class": "on",
        "description": "گفتگوی آزاد با Ollama (Gemma 4) و دستورهای управления هوشمند.",
        "count": 8,
        "commands": [
            {
                "name": "سوال آزاد",
                "description": "هر سؤال عمومی با مدل Gemma 4 پاسخ داده می‌شود.",
                "usage": "هر سوال متنی",
            },
            {
                "name": "تغییر نام گروه",
                "description": "تغییر واقعی نام گروه/کانال در ایتا.",
                "usage": "«هربی، اسم گروه رو به X تغییر بده»",
            },
            {
                "name": "نوشتن قوانین",
                "description": "تولید و ذخیره قوانین گروه توسط AI.",
                "usage": "«هربی، برای گروه قوانین بنویس»",
            },
            {
                "name": "قفل/باز گروه",
                "description": "اعمال مستقیم مجوزهای گروه توسط AI.",
                "usage": "«هربی، گروه رو قفل کن» / «باز کن»",
            },
            {
                "name": "تغییر توضیحات",
                "description": "تغییر توضیحات/بیوی گروه (ابزار صریح، جدا از قوانین).",
                "usage": "«هربی، توضیحات گروه رو به ... تغییر بده»",
            },
            {
                "name": "یادت باشه",
                "description": "ذخیره یادداشت در حافظه گروه.",
                "usage": "«هرمی، یادت باشه ...»",
            },
            {
                "name": "ریپلای به AI",
                "description": "پاسخ با در نظر گرفتن پیام قبلی AI.",
                "usage": "ریپلای روی پیام هruby + متن جدید",
            },
        ],
    },
    {
        "title": "📊 گزارشها، امنیت و زمان‌بندی",
        "badge_class": "info",
        "description": "گزارش آماری،रीابمدیریت، پاسخ خودکار و زمان‌بندی اقدامات.",
        "count": 12,
        "commands": [
            {
                "name": "گزارش آماری",
                "description": "گزارش تحلیلی گروه در بازه‌های مختلف.",
                "usage": "«گزارش آماری این هفته» / «آمار این ماه»",
            },
            {
                "name": "فعالیت اعضا",
                "description": "نمایش اعضا فعال و آمارMessages.",
                "usage": "«گزارش اعضا» / «فعال‌ترین اعضا»",
            },
            {
                "name": "گزارش‌های ذخیره‌شده",
                "description": "ساخت، نمایش و حذف گزارش‌های ذخیره‌شده.",
                "usage": "«ذخیره گزارش با نام ...» / «لیست گزارش‌ها»",
            },
            {
                "name": "تخلفات / امنیت",
                "description": "نمایش تاریخچه تخلفات و وضعیت امنیت.",
                "usage": "«تخلفات» / «وضعیت امنیت»",
            },
            {
                "name": "زمان‌بندی",
                "description": "برنامه‌ریزی اقدامات (قفل/باز/پیام/آنپین) با تکرار.",
                "usage": "«زمان‌بندی قفل ساعت 23 روزانه»",
            },
        ],
    },
    {
        "title": "🌐 سرویس‌های ابری و توسعه",
        "badge_class": "info",
        "description": "ترجمه، تقویم، ارز/طلا، جستجو، خبر، آب‌وهوا و محتوای سرگرمی.",
        "count": 8,
        "commands": [
            {
                "name": "ترجمه",
                "description": "ترجمه چندزبانه با تشخیص خودکار زبان.",
                "usage": "«ترجمه به انگلیسی: سلام دنیا»",
            },
            {
                "name": "تقویم",
                "description": "تقویم شمسی/میلادی/قمری و تبدیل تاریخ.",
                "usage": "«امروز چندمه» / «تبدیل تاریخ»",
            },
            {
                "name": "جستجو / خبر / هوا",
                "description": "خدمات اینترنتی با منبع و کش.",
                "usage": "«جستجو ...» / «اخبار ...» / «هوا ...»",
            },
            {
                "name": "ارز / طلا / نرخ‌ها",
                "description": "نرخ‌های لحظه‌ای با تفکیک بازار.",
                "usage": "«قیمت دلار» / «نرخ طلا»",
            },
        ],
    },
]

router = APIRouter()
templates = Jinja2Templates(directory="app/templates/dashboard")
COOKIE_MAX_AGE = 60 * 60 * 24 * 30


def _valid_secret(value: Optional[str]) -> bool:
    from app.api.deps import is_valid_secret

    return is_valid_secret(value)


def _set_auth_cookie(response, secret: str) -> None:
    """Legacy shared-secret cookie (transition only)."""

    response.set_cookie(
        COOKIE_NAME,
        secret,
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        path="/",
    )


def _client_ip(request: Request) -> str:
    # Trust only the socket peer; arbitrary X-Forwarded-For is not trusted.
    return request.client.host if request.client else "unknown"


def _set_session_cookies(
    response,
    request: Request,
    token: str,
    csrf_token: str,
    max_age: int,
) -> None:
    secure = bool(settings.DASHBOARD_COOKIE_SECURE) or request.url.scheme == "https"
    response.set_cookie(
        settings.DASHBOARD_SESSION_COOKIE,
        token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
    # Readable by the dashboard JS only to echo back in X-CSRF-Token.
    response.set_cookie(
        CSRF_COOKIE_NAME,
        csrf_token,
        max_age=max_age,
        httponly=False,
        samesite="lax",
        secure=secure,
        path="/",
    )


def _clear_session_cookies(response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")
    response.delete_cookie(settings.DASHBOARD_SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")


def _login_page(request: Request, error: Optional[str] = None, status_code: int = 200):
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "error": error,
            "title": "ورود به هربی",
            "legacy_enabled": bool(settings.DASHBOARD_LEGACY_AUTH_ENABLED),
        },
        status_code=status_code,
    )


_BRIDGE_QUEUED_HINT = (
    "اگر پل ایتا وب فعال نیست، از کارت «پل دریافت واقعی از ایتا وب» در صفحهٔ گروه "
    "آن را شروع کنید و گفتگوی گروه را به هربی متصل کنید تا پیام‌ها از حساب ایتای "
    "شما ارسال شوند."
)


def _queue_group_send(group: Group, text: str) -> Dict[str, Any]:
    """Queue a message for the signed-in Eitaa Web account (outbox)."""

    item = bridge_service.enqueue_send(
        group.id, text, chat_id=group.telegram_id or None
    )
    queued = bool(item.get("queued"))
    result: Dict[str, Any] = {
        "ok": queued,
        "queued": queued,
        "outbox_id": item.get("id"),
        "via": "eitaa_web_bridge",
        "description": (
            "پیام در صف ارسال پل ایتا وب قرار گرفت."
            if queued
            else (item.get("error") or "نوشتن پیام در صف ارسال پل ناموفق بود.")
        ),
    }
    return result


def _queue_group_action(group: Group, action: Dict[str, Any]) -> Dict[str, Any]:
    """Queue a native account action (sync_locks, ban, …) for the bridge."""

    item = bridge_service.enqueue_action(
        group.id, action, chat_id=group.telegram_id or None
    )
    queued = bool(item.get("queued"))
    return {
        "ok": queued,
        "queued": queued,
        "outbox_id": item.get("id"),
        "action": action.get("action"),
        "error": None if queued else (item.get("error") or "صف ارسال پل ناموفق بود."),
    }


# ---------------------------------------------------------------------------
# HTML pages
# ---------------------------------------------------------------------------


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard_home(
    request: Request,
    secret: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    if secret and settings.DASHBOARD_LEGACY_AUTH_ENABLED and _valid_secret(secret):
        response = RedirectResponse("/dashboard", status_code=303)
        _set_auth_cookie(response, secret)
        return response

    principal = await optional_principal(request, db)
    if principal is None:
        return _login_page(request)

    result = await db.execute(select(Group).order_by(Group.created_at.desc()))
    groups = [
        group for group in result.scalars().all()
        if principal.can_access_group(group.id)
    ]
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "title": "داشبورد هربی",
            "groups": groups,
            "ollama_model": settings.OLLAMA_MODEL,
            "help_sections": HELP_SECTIONS,
            "command_sections": COMMAND_SECTIONS,
            "principal": principal,
        },
    )


@router.post("/dashboard/login")
async def dashboard_login(
    request: Request,
    secret: Optional[str] = Form(None),
    username: Optional[str] = Form(None),
    password: Optional[str] = Form(None),
    remember: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
):
    ip = _client_ip(request)
    await enforce_rate_limit(
        f"login:{ip}", settings.RATE_LIMIT_LOGIN_PER_MINUTE, 60, db=db
    )

    if username or password:
        result = await authenticate_user(db, username or "", password or "")
        if not result.get("ok"):
            error_code = result.get("error")
            await audit_event(
                db,
                "auth.login_failed",
                status="blocked",
                detail={
                    "username": (username or "")[:64],
                    "reason": error_code,
                    "ip": ip,
                },
                source="dashboard_login",
            )
            await db.commit()
            locked_message = "حساب به‌دلیل تلاش‌های ناموفق موقتاً قفل شده است."
            if error_code == "locked" and result.get("locked_until"):
                try:
                    locked_until = datetime.fromisoformat(str(result["locked_until"]))
                    remaining = int(
                        (locked_until - datetime.now(timezone.utc)).total_seconds() // 60
                    )
                    if remaining >= 1:
                        locked_message += (
                            f" حدود {remaining} دقیقه دیگر دوباره تلاش کنید."
                        )
                except ValueError:
                    pass
            messages = {
                "locked": locked_message,
                "inactive": "این حساب غیرفعال است.",
                "invalid_credentials": "نام کاربری یا رمز عبور اشتباه است.",
            }
            return _login_page(
                request,
                error=messages.get(str(error_code), "ورود ناموفق بود."),
                status_code=401,
            )
        user = result["user"]
        # "Remember me" extends the session lifetime (bounded by settings).
        ttl_hours = (
            settings.DASHBOARD_SESSION_REMEMBER_TTL_HOURS
            if remember in ("1", "on", "true", "yes")
            else None
        )
        created = await create_session(
            db,
            user,
            ip=ip,
            user_agent=request.headers.get("user-agent"),
            ttl_hours=ttl_hours,
        )
        scopes = None if user.role in ("owner", "admin") else await user_scopes(db, user.id)
        principal = Principal(
            user_id=user.id,
            username=user.username,
            role=user.role,
            group_ids=scopes,
            csrf_token_hash=created["csrf_token_hash"],
            auth_method="session",
        )
        await audit_event(
            db,
            "auth.login_success",
            actor=principal,
            detail={
                "role": user.role,
                "method": "password",
                "ip": ip,
                "remember": bool(ttl_hours),
            },
            source="dashboard_login",
        )
        await db.commit()
        response = RedirectResponse("/dashboard", status_code=303)
        _set_session_cookies(
            response, request, created["token"], created["csrf_token"], created["max_age"]
        )
        return response

    if secret is not None:
        if not settings.DASHBOARD_LEGACY_AUTH_ENABLED:
            return _login_page(
                request,
                error="ورود با رمز مشترک قدیمی غیرفعال است؛ با نام کاربری و رمز عبور وارد شو.",
                status_code=401,
            )
        if _valid_secret(secret):
            principal = Principal(
                user_id=None,
                username="legacy-secret",
                role="owner",
                group_ids=None,
                legacy=True,
                auth_method="legacy_secret",
            )
            await audit_event(
                db,
                "auth.legacy_login",
                actor=principal,
                detail={"method": "legacy_secret", "ip": ip},
                source="dashboard_login",
            )
            await db.commit()
            response = RedirectResponse("/dashboard", status_code=303)
            _set_auth_cookie(response, secret)
            return response
        await audit_event(
            db,
            "auth.login_failed",
            status="blocked",
            detail={"method": "legacy_secret", "reason": "invalid_secret", "ip": ip},
            source="dashboard_login",
        )
        await db.commit()
        return _login_page(request, error="رمز داشبورد اشتباه است.", status_code=401)

    return _login_page(request, error="نام کاربری و رمز عبور را وارد کن.", status_code=400)


@router.get("/dashboard/logout")
async def dashboard_logout(request: Request, db: AsyncSession = Depends(get_db)):
    principal = await optional_principal(request, db)
    token = request.cookies.get(settings.DASHBOARD_SESSION_COOKIE)
    if token:
        await revoke_token(db, token)
    if principal is not None:
        await audit_event(
            db,
            "auth.logout",
            actor=principal,
            detail={"method": principal.auth_method},
            source="dashboard_logout",
        )
        await db.commit()
    response = RedirectResponse("/dashboard", status_code=303)
    _clear_session_cookies(response)
    return response


@router.get("/dashboard/account", response_class=HTMLResponse)
async def dashboard_account(request: Request, db: AsyncSession = Depends(get_db)):
    """Self-service account page (password change + active sessions)."""

    principal = await optional_principal(request, db)
    if principal is None:
        return RedirectResponse("/dashboard", status_code=303)

    from app.models.auth import DashboardUser

    user = None
    sessions: List[Dict[str, Any]] = []
    last_login_fa: Optional[str] = None
    if principal.user_id and not principal.legacy:
        user = await db.get(DashboardUser, principal.user_id)
        if user is not None:
            sessions = await list_user_sessions(
                db, user.id, current_session_id=principal.session_id
            )
            if user.last_login_at is not None:
                last_login_fa = user.last_login_at.strftime("%Y-%m-%d %H:%M")
    role_labels = {
        "owner": "مالک سامانه",
        "admin": "مدیر",
        "operator": "اپراتور",
        "viewer": "بازدیدکننده",
    }
    return templates.TemplateResponse(
        request,
        "account.html",
        {
            "title": "حساب من — داشبورد هربی",
            "principal": principal,
            "user": user,
            "sessions": sessions,
            "last_login_fa": last_login_fa,
            "role_labels": role_labels,
            "ollama_model": settings.OLLAMA_MODEL,
        },
    )


@router.get("/dashboard/groups/{group_id}", response_class=HTMLResponse)
async def dashboard_group(
    request: Request,
    group_id: str,
    db: AsyncSession = Depends(get_db),
):
    principal = await optional_principal(request, db)
    if principal is None:
        return RedirectResponse("/dashboard", status_code=303)
    if not principal.can_access_group(group_id):
        raise HTTPException(status_code=403, detail="دسترسی شما به این گروه محدود شده است.")

    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")

    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    filters = (
        await db.execute(
            select(WordFilter)
            .where(WordFilter.group_id == group_id)
            .order_by(WordFilter.created_at.desc())
        )
    ).scalars().all()

    bridge_initial = bridge_service.bridge_status_for_group(group.id)
    lock_definitions = [
        {"key": item["key"], "label": item["label"], "emoji": item["emoji"]}
        for item in LOCK_DEFINITIONS
    ]
    chatbot = chatbot_config(config)
    base_url = str(request.base_url).rstrip("/")
    chatbot_sample_json = json.dumps(
        {
            "event": "message",
            "text": "هربی سلام، امروز چه خبر؟",
            "message_id": 12345,
            "user_id": "1001",
            "first_name": "علی",
            "username": "ali",
            "is_admin": False,
            "reply_to": {
                "text": "سلام! من هربی هستم؛ چطور کمکت کنم؟",
                "from_bot": True,
                "message_id": 12344,
            },
            "send_to_group": True,
            "save_stats": True,
        },
        ensure_ascii=False,
        indent=2,
    )

    webhook_url = f"{base_url}/api/v1/webhook/eitaa/{group_id}"
    secret_var = (
        "EITAA_WEBHOOK_SECRET"
        if settings.EITAA_WEBHOOK_SECRET
        else "DASHBOARD_SECRET"
    )
    curl_payload = json.dumps(
        {
            "event": "message",
            "text": "هربی سلام، امروز چه خبر؟",
            "message_id": 12345,
            "user_id": "1001",
            "first_name": "علی",
            "username": "ali",
            "is_admin": False,
            "reply_to": {
                "text": "سلام! من هربی هستم؛ چطور کمکت کنم؟",
                "from_bot": True,
                "message_id": 12344,
            },
            "send_to_group": True,
            "save_stats": True,
        },
        ensure_ascii=False,
    )
    chatbot_curl_example = (
        f'curl -X POST "{webhook_url}" ^\n'
        '  -H "Content-Type: application/json" ^\n'
        f'  -H "X-Herby-Secret: <مقدار {secret_var}>" ^\n'
        f"  -d '{curl_payload}'"
    )

    return templates.TemplateResponse(
        request,
        "group.html",
        {
            "title": f"مدیریت گروه {group.title}",
            "group": group,
            "config": config,
            "filters": filters,
            "group_id": group_id,
            "ollama_model": settings.OLLAMA_MODEL,
            "lock_definitions": lock_definitions,
            "bridge_initial": bridge_initial,
            "chatbot": chatbot,
            "chatbot_trigger_labels": TRIGGER_LABELS,
            "chatbot_webhook_url": webhook_url,
            "chatbot_sample_json": chatbot_sample_json,
            "chatbot_curl_example": chatbot_curl_example,
            "chatbot_events": recent_events(group.id),
            "chatbot_secret_var": secret_var,
            "principal": principal,
        },
    )


# ---------------------------------------------------------------------------
# Auth / users / RBAC API
# ---------------------------------------------------------------------------


@router.get(
    "/api/auth/me",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_auth_me(request: Request):
    principal: Principal = request.state.principal
    return {"user": principal.public_dict()}


@router.post(
    "/api/auth/change-password",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_change_password(
    request: Request,
    payload: ChangePasswordRequest,
    db: AsyncSession = Depends(get_db),
):
    """Self-service password change (current session kept, others revoked)."""

    from app.models.auth import DashboardUser

    principal: Principal = request.state.principal
    if not principal.user_id or principal.legacy:
        raise HTTPException(
            status_code=403,
            detail="ورود با رمز مشترک قدیمی حساب کاربری مستقل ندارد؛ ابتدا یک کاربر بسازید و با آن وارد شوید.",
        )
    user = await db.get(DashboardUser, principal.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد.")
    result = await change_password(
        db,
        user,
        payload.current_password,
        payload.new_password,
        keep_session_id=principal.session_id,
        commit=False,
    )
    if not result.get("ok"):
        code = result.get("error")
        status_code = 400 if code == "weak_password" else 401
        raise HTTPException(status_code=status_code, detail=result.get("message"))
    await audit_event(
        db,
        "auth.password_change",
        actor=principal,
        detail={"revoked_sessions": result.get("revoked_sessions", 0)},
    )
    await db.commit()
    return {"ok": True, "message": result.get("message"), "revoked_sessions": result.get("revoked_sessions", 0)}


@router.get(
    "/api/auth/sessions",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_list_sessions(request: Request, db: AsyncSession = Depends(get_db)):
    """Active sessions of the current dashboard user (hash-only metadata)."""

    from app.models.auth import DashboardUser

    principal: Principal = request.state.principal
    if not principal.user_id or principal.legacy:
        return {"sessions": [], "note": "ورود با رمز مشترک قدیمی نشست دیتابیسی ندارد."}
    user = await db.get(DashboardUser, principal.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد.")
    sessions = await list_user_sessions(
        db, user.id, current_session_id=principal.session_id
    )
    return {"sessions": sessions, "count": len(sessions)}


@router.post(
    "/api/auth/sessions/revoke-all",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_revoke_all_sessions(
    request: Request, db: AsyncSession = Depends(get_db)
):
    """Revoke every active session of the current user except this one."""

    from app.models.auth import DashboardUser

    principal: Principal = request.state.principal
    if not principal.user_id or principal.legacy:
        raise HTTPException(
            status_code=403,
            detail="این عملیات فقط برای حساب‌های کاربری دیتابیسی مجاز است.",
        )
    user = await db.get(DashboardUser, principal.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد.")
    revoked = await revoke_all_user_sessions(
        db, user.id, except_session_id=principal.session_id, commit=False
    )
    await audit_event(
        db,
        "auth.sessions_revoked_all",
        actor=principal,
        detail={"revoked": revoked},
    )
    await db.commit()
    return {
        "ok": True,
        "revoked": revoked,
        "message": f"{revoked} نشست دیگر باطل شد؛ فقط همین دستگاه باقی ماند.",
    }


@router.get(
    "/api/users",
    dependencies=[Depends(verify_dashboard_secret), Depends(require_owner)],
)
async def api_list_users(db: AsyncSession = Depends(get_db)):
    return {"users": await list_users(db)}


@router.post(
    "/api/users",
    dependencies=[Depends(verify_dashboard_secret), Depends(require_owner)],
)
async def api_create_user(
    request: Request,
    payload: UserCreateRequest,
    db: AsyncSession = Depends(get_db),
):
    principal: Principal = request.state.principal
    result = await create_user(
        db,
        username=payload.username,
        password=payload.password,
        role=payload.role,
        email=payload.email,
        group_ids=payload.group_ids,
        commit=False,
    )
    if not result.get("ok"):
        code = result.get("error")
        status_code = 409 if code == "username_exists" else 400
        raise HTTPException(status_code=status_code, detail=result.get("message"))
    await audit_event(
        db,
        "users.create",
        actor=principal,
        detail={"target": result["user"]["username"], "role": payload.role, "groups": payload.group_ids},
    )
    await db.commit()
    return result


@router.patch(
    "/api/users/{user_id}",
    dependencies=[Depends(verify_dashboard_secret), Depends(require_owner)],
)
async def api_update_user(
    request: Request,
    user_id: str,
    payload: UserUpdateRequest,
    db: AsyncSession = Depends(get_db),
):
    from app.models.auth import DashboardUser
    from sqlalchemy import func

    principal: Principal = request.state.principal
    target = await db.get(DashboardUser, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد.")

    data = payload.model_dump(exclude_unset=True)
    # Never allow removing the last active owner.
    if target.role == "owner" and (
        data.get("role") not in (None, "owner") or data.get("is_active") is False
    ):
        owners = (
            await db.execute(
                select(func.count(DashboardUser.id)).where(
                    DashboardUser.role == "owner", DashboardUser.is_active == True  # noqa: E712
                )
            )
        ).scalar_one()
        if int(owners) <= 1:
            raise HTTPException(status_code=400, detail="آخرین مالک فعال سامانه را نمی‌توان غیرفعال یا تغییر نقش کرد.")

    result = await update_user(
        db,
        user_id,
        role=data.get("role"),
        is_active=data.get("is_active"),
        password=data.get("password"),
        email=data.get("email"),
        group_ids=data.get("group_ids"),
        commit=False,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message"))
    await audit_event(
        db,
        "users.update",
        actor=principal,
        detail={
            "target": result["user"]["username"],
            "role": result["user"]["role"],
            "is_active": result["user"]["is_active"],
            "password_changed": "password" in data and data.get("password") is not None,
            "group_ids": result["user"].get("group_ids"),
        },
    )
    await db.commit()
    return result


@router.delete(
    "/api/users/{user_id}",
    dependencies=[Depends(verify_dashboard_secret), Depends(require_owner)],
)
async def api_delete_user(
    request: Request,
    user_id: str,
    db: AsyncSession = Depends(get_db),
):
    from sqlalchemy import func

    from app.models.auth import DashboardUser

    principal: Principal = request.state.principal
    target = await db.get(DashboardUser, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="کاربر پیدا نشد.")
    if principal.user_id and target.id == principal.user_id:
        raise HTTPException(status_code=400, detail="نمی‌توانی حساب خودت را حذف کنی.")
    if target.role == "owner":
        owners = (
            await db.execute(
                select(func.count(DashboardUser.id)).where(
                    DashboardUser.role == "owner", DashboardUser.is_active == True  # noqa: E712
                )
            )
        ).scalar_one()
        if int(owners) <= 1:
            raise HTTPException(status_code=400, detail="آخرین مالک فعال سامانه را نمی‌توان حذف کرد.")
    result = await update_user(db, user_id, is_active=False, commit=False)
    await audit_event(
        db, "users.deactivate", actor=principal, detail={"target": target.username}
    )
    await db.commit()
    return {"ok": True, "user": result.get("user")}


# ---------------------------------------------------------------------------
# Groups API
# ---------------------------------------------------------------------------


@router.get(
    "/api/groups",
    response_model=List[GroupRead],
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_list_groups(request: Request, db: AsyncSession = Depends(get_db)):
    principal: Principal = request.state.principal
    result = await db.execute(select(Group).order_by(Group.created_at.desc()))
    return [
        group for group in result.scalars().all()
        if principal.can_access_group(group.id)
    ]


@router.post(
    "/api/groups",
    response_model=GroupRead,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_create_group(
    payload: GroupCreateRequest,
    db: AsyncSession = Depends(get_db),
):
    chat_id = payload.chat_id.strip()
    if chat_id.startswith("eitaa.com/"):
        chat_id = "https://" + chat_id
    if chat_id.startswith("www.eitaa.com/"):
        chat_id = "https://" + chat_id

    existing = (
        await db.execute(select(Group).where(Group.telegram_id == chat_id))
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=409,
            detail="این گروه قبلاً ثبت شده است.",
        )

    group = Group(
        telegram_id=chat_id,
        title=payload.title.strip(),
        username=(payload.username or "").strip() or None,
        type="supergroup",
        member_count=payload.member_count,
        bot_is_admin=payload.bot_is_admin,
        is_active=True,
    )
    db.add(group)
    await db.flush()

    config = GroupConfig(
        group_id=group.id,
        locks={key: False for key in LOCK_KEYS},
        anti_spam={"enabled": True},
        anti_link={"enabled": True},
        ai_config=dict(CHATBOT_DEFAULTS),
        stats_prefs={},
        reputation_enabled=True,
    )
    db.add(config)
    await db.commit()
    await db.refresh(group)
    return group


@router.patch(
    "/api/groups/{group_id}",
    response_model=GroupRead,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_update_group(
    group_id: str,
    payload: GroupUpdate,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")

    data = payload.model_dump(exclude_unset=True)
    if "telegram_id" in data and data["telegram_id"] is not None:
        chat_id = str(data["telegram_id"]).strip()
        if chat_id.startswith("eitaa.com/"):
            chat_id = "https://" + chat_id
        if chat_id.startswith("www.eitaa.com/"):
            chat_id = "https://" + chat_id
        if not chat_id:
            raise HTTPException(status_code=400, detail="شناسه گروه/کانال خالی است.")
        duplicate = (
            await db.execute(
                select(Group).where(
                    Group.telegram_id == chat_id, Group.id != group_id
                )
            )
        ).scalar_one_or_none()
        if duplicate:
            raise HTTPException(
                status_code=409,
                detail="این شناسه قبلاً برای گروه/کانال دیگری ثبت شده است.",
            )
        group.telegram_id = chat_id

    if "title" in data and data["title"] is not None:
        title = str(data["title"]).strip()
        if not title:
            raise HTTPException(status_code=400, detail="نام گروه/کانال خالی است.")
        group.title = title

    if "username" in data:
        group.username = (data["username"] or "").strip() or None

    if "is_active" in data and data["is_active"] is not None:
        group.is_active = bool(data["is_active"])

    await db.commit()
    await db.refresh(group)
    return group


@router.delete(
    "/api/groups/{group_id}",
    response_model=MessageResponse,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_delete_group(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    # Remove every child row explicitly (the models declare FKs to groups.id
    # without ON DELETE CASCADE, and bulk delete bypasses ORM cascades).
    for model in (
        GroupConfig,
        Member,
        ModerationLog,
        Ban,
        Restriction,
        CustomCommand,
        AutoReply,
        WordFilter,
        AIConversation,
        GroupStat,
        InviteLink,
        MessageStat,
        DeletedMessage,
    ):
        await db.execute(delete(model).where(model.group_id == group_id))
    await db.execute(delete(Group).where(Group.id == group_id))
    await db.commit()
    return MessageResponse(message="گروه از هربی حذف شد.")


@router.post(
    "/api/groups/{group_id}/test",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_test_group(
    group_id: str,
    payload: Optional[TestSendRequest] = None,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")

    body = payload or TestSendRequest()
    res = _queue_group_send(group, body.text)

    ok = bool(res.get("ok"))
    if ok:
        group.bot_is_admin = True
        await db.commit()

    description = res.get("description") or res.get("error") or "خطای نامشخص"
    hint = None if ok else _BRIDGE_QUEUED_HINT

    return {
        "ok": ok,
        "queued": bool(res.get("queued")),
        "description": description,
        "hint": hint,
        "response": res,
    }


# ---------------------------------------------------------------------------
# Group configuration API
# ---------------------------------------------------------------------------


@router.get(
    "/api/groups/{group_id}/config",
    response_model=GroupConfigRead,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_get_config(group_id: str, db: AsyncSession = Depends(get_db)):
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    if not config:
        raise HTTPException(status_code=404, detail="Config not found")
    return config


@router.patch(
    "/api/groups/{group_id}/config",
    response_model=GroupConfigRead,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_update_config(
    group_id: str,
    payload: GroupConfigUpdate,
    db: AsyncSession = Depends(get_db),
):
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    if not config:
        raise HTTPException(status_code=404, detail="Config not found")

    data = payload.model_dump(exclude_unset=True)
    for key, value in data.items():
        if key in {"locks", "anti_spam", "anti_link", "ai_config"} and isinstance(value, dict):
            merged = dict(getattr(config, key) or {})
            merged.update(value)
            setattr(config, key, merged)
        else:
            setattr(config, key, value)
    await db.commit()
    await db.refresh(config)
    return config


@router.post(
    "/api/groups/{group_id}/lock",
    response_model=MessageResponse,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_toggle_lock(
    group_id: str,
    payload: LockToggle,
    db: AsyncSession = Depends(get_db),
):
    if payload.lock not in LOCK_KEYS and payload.lock != "all":
        raise HTTPException(status_code=400, detail="قفل نامعتبر است.")
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    if not config:
        raise HTTPException(status_code=404, detail="Config not found")
    locks = dict(config.locks or {})
    action: Dict[str, Any] = {"action": "sync_locks", "locks": locks}
    if payload.lock == "all":
        locks = apply_group_lock_state(
            config.locks, list(LOCK_KEYS), payload.enabled, full=True
        )
        profile = group_profile_from_locks(locks)
        action = {"action": "sync_locks", "locks": locks}
        if profile:
            action["profile"] = profile
    else:
        locks = apply_group_lock_state(
            config.locks, [payload.lock], payload.enabled, full=False
        )
        action = {"action": "sync_locks", "locks": locks}
    config.locks = locks
    await db.commit()
    queued = _queue_group_action(group, action)
    state = "قفل" if payload.enabled else "باز"
    emoji = "🔐" if payload.enabled else "🔓"
    detail = {"queued": queued["queued"], "outbox_id": queued.get("outbox_id"), "action": "sync_locks"}
    if payload.lock == "all":
        extra = (
            "هر ۷ مجوز اعضای عادی بسته شد."
            if payload.enabled
            else "حالت باز ایتا با دقیقاً ۴ مجوز باز اعمال شد."
        )
        return MessageResponse(
            message=f"{emoji} همه قفل‌ها روی «{state}» ذخیره شد و برای اعمال در ایتا به پل سپرده شد. {extra}",
            detail=detail,
        )
    meta = lock_meta(payload.lock)
    return MessageResponse(
        message=(
            f"{emoji} قفل «{meta.get('emoji')} {meta.get('label')}» روی «{state}» ذخیره شد "
            "و برای اعمال در ایتا به پل سپرده شد."
        ),
        detail=detail,
    )


# ---------------------------------------------------------------------------
# Rules management API (canonical, never bio/about, never auto-pin)
# ---------------------------------------------------------------------------


async def _ensure_config(db: AsyncSession, group: Group) -> GroupConfig:
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group.id))
    ).scalar_one_or_none()
    if config is None:
        config = GroupConfig(
            group_id=group.id,
            locks={},
            anti_spam={},
            anti_link={},
            ai_config={},
        )
        db.add(config)
        await db.flush()
    return config


def _require_group_feature(config: Any, feature: str, label: str) -> None:
    """Raise 403 when the group's subscription plan lacks ``feature``."""

    if not subscriptions_service.enforcement_on():
        return
    if not subscriptions_service.group_feature(config, feature, default=False):
        plan = subscriptions_service.group_plan_code(config)
        title = subscriptions_service.GROUP_PLANS[plan]["title_fa"]
        raise HTTPException(
            status_code=403,
            detail=(
                f"قابلیت «{label}» در پلن گروهی «{title}» فعال نیست؛ "
                "برای استفاده از آن پلن گروه را در صفحهٔ اشتراک‌ها ارتقا بده."
            ),
        )


@router.get(
    "/api/groups/{group_id}/rules",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_get_rules(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    config = await _ensure_config(db, group)
    snapshot = await rules_service.get_rule(db, group, config)
    history = await rules_service.rule_history(db, group.id, limit=30)
    return {"rule": snapshot, "history": history}


@router.put(
    "/api/groups/{group_id}/rules",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_save_rules(
    group_id: str,
    payload: RulesSaveRequest,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    config = await _ensure_config(db, group)
    result = await rules_service.save_rule(
        db,
        group,
        payload.content,
        actor="dashboard",
        config=config,
        source="dashboard",
        commit=True,
    )
    if not result.get("ok"):
        raise HTTPException(
            status_code=400,
            detail=result.get("message") or result.get("error") or "save_failed",
        )
    return {"rule": result["rule"], "bio_modified": False, "auto_pinned": False}


@router.post(
    "/api/groups/{group_id}/rules/send",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_send_rules(
    group_id: str,
    payload: Optional[RulesSendRequest] = None,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    config = await _ensure_config(db, group)
    body = payload or RulesSendRequest()
    kwargs: Dict[str, Any] = {
        "resend": body.resend,
        "actor": "dashboard",
        "config": config,
        "source": "dashboard",
        "commit": True,
    }
    if body.split_limit:
        kwargs["split_limit"] = body.split_limit
    result = await rules_service.send_rules(db, group, **kwargs)
    if not result.get("ok") and result.get("error") == "no_rules":
        raise HTTPException(status_code=400, detail=result.get("message") or "no_rules")
    return result


@router.post(
    "/api/groups/{group_id}/rules/reference",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_rules_reference(
    group_id: str,
    payload: RulesReferenceRequest,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    config = await _ensure_config(db, group)
    result = await rules_service.register_rule_reference(
        db,
        group,
        message_id=payload.message_id,
        message_link=payload.message_link,
        actor="dashboard",
        config=config,
        source="dashboard",
        commit=True,
    )
    if not result.get("ok"):
        raise HTTPException(
            status_code=400,
            detail=result.get("message") or result.get("error") or "invalid_reference",
        )
    return result


@router.get(
    "/api/groups/{group_id}/rules/history",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_rules_history(
    group_id: str,
    limit: int = Query(30, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    return {"history": await rules_service.rule_history(db, group_id, limit=limit)}


# ---------------------------------------------------------------------------
# Operation history / errors / bridge reconciliation API
# ---------------------------------------------------------------------------


@router.get(
    "/api/operations",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_list_operations(
    request: Request,
    group_id: Optional[str] = None,
    feature: Optional[str] = None,
    status: Optional[str] = None,
    operation: Optional[str] = None,
    platform: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    principal: Principal = request.state.principal
    stmt = select(ActivityLog).order_by(ActivityLog.created_at.desc()).limit(limit)
    if group_id:
        if not principal.can_access_group(group_id):
            raise HTTPException(status_code=403, detail="دسترسی شما به این گروه محدود شده است.")
        stmt = stmt.where(ActivityLog.group_id == group_id)
    if not principal.has_role("admin"):
        allowed = principal.group_ids or set()
        if not allowed:
            return {"operations": []}
        stmt = stmt.where(ActivityLog.group_id.in_(allowed))
    if feature:
        stmt = stmt.where(ActivityLog.feature == feature)
    if status:
        stmt = stmt.where(ActivityLog.status == status)
    if operation:
        stmt = stmt.where(ActivityLog.operation == operation)
    if platform:
        stmt = stmt.where(ActivityLog.platform == platform)
    rows = (await db.execute(stmt)).scalars().all()
    return {
        "operations": [
            {
                "id": row.id,
                "group_id": row.group_id,
                "user_id": row.user_id,
                "platform": row.platform,
                "feature": row.feature,
                "action": row.action,
                "operation": row.operation,
                "status": row.status,
                "source": row.source,
                "provider": row.provider,
                "correlation_id": row.correlation_id,
                "duration_ms": row.duration_ms,
                "error_code": row.error_code,
                "detail": row.detail or {},
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
            for row in rows
        ]
    }


@router.post(
    "/api/operations/reconcile",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_reconcile_operations(db: AsyncSession = Depends(get_db)):
    stats = await reconcile_outbox_results(db, commit=True)
    return {"ok": True, "reconciled": stats}


@router.get(
    "/api/errors",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_list_errors(
    request: Request,
    group_id: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    principal: Principal = request.state.principal
    stmt = select(ErrorLog).order_by(ErrorLog.created_at.desc()).limit(limit)
    if group_id:
        if not principal.can_access_group(group_id):
            raise HTTPException(status_code=403, detail="دسترسی شما به این گروه محدود شده است.")
        stmt = stmt.where(ErrorLog.group_id == group_id)
    if not principal.has_role("admin"):
        allowed = principal.group_ids or set()
        if not allowed:
            return {"errors": []}
        stmt = stmt.where(ErrorLog.group_id.in_(allowed))
    rows = (await db.execute(stmt)).scalars().all()
    return {
        "errors": [
            {
                "id": row.id,
                "group_id": row.group_id,
                "source": row.source,
                "message": scrub_text(row.message, limit=500),
                "context": row.context or {},
                "resolved": row.resolved,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ]
    }


# ---------------------------------------------------------------------------
# In-group chatbot config, simulator and recent events API
# ---------------------------------------------------------------------------


@router.patch(
    "/api/groups/{group_id}/chatbot/config",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_update_chatbot_config(
    group_id: str,
    payload: ChatbotConfigUpdate,
    db: AsyncSession = Depends(get_db),
):
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group_id))
    ).scalar_one_or_none()
    if not config:
        raise HTTPException(status_code=404, detail="Config not found")

    data = payload.model_dump(exclude_unset=True, exclude_none=True)
    if "prefix" in data:
        data["prefix"] = (data["prefix"] or "").strip() or "هربی"
    merged = dict(config.ai_config or {})
    merged.update(data)
    config.ai_config = merged
    await db.commit()
    await db.refresh(config)
    return {"ok": True, "chatbot": chatbot_config(config)}


@router.get(
    "/api/groups/{group_id}/chatbot/events",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_chatbot_events(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    return {
        "events": recent_events(group.id),
        "trigger_labels": TRIGGER_LABELS,
    }


@router.post(
    "/api/groups/{group_id}/chatbot/simulate",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_chatbot_simulate(
    group_id: str,
    payload: ChatbotSimulateRequest,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")

    display_name = (payload.name or "").strip() or "علی رضایی"
    parts = display_name.split()
    first_name = parts[0] if parts else display_name
    last_name = " ".join(parts[1:]) if len(parts) > 1 else None

    reply_to = None
    if payload.reply_to_bot or payload.reply_to_text:
        reply_to = InboundReplyTo(
            text=payload.reply_to_text,
            from_bot=payload.reply_to_bot,
            is_bot=payload.reply_to_bot,
        )

    event = ChatbotEventRequest(
        event="message",
        text=payload.text,
        user_id=payload.user_id,
        first_name=first_name,
        last_name=last_name,
        username=payload.username,
        is_admin=payload.is_admin,
        reply_to=reply_to,
        send_to_group=payload.send_to_group,
        save_stats=payload.save_stats,
    )

    ollama = OllamaEngine()
    try:
        result = await process_group_event(
            db, group, event, ollama, source="simulator"
        )
    finally:
        await ollama.close()

    return {
        "ok": True,
        "handled": result.handled,
        "event": result.event,
        "intent": result.intent,
        "reply": result.reply,
        "actions": result.actions or [],
        "sent_to_group": result.sent,
        "send_result": result.send_result or None,
        "detail": result.detail,
    }


# ---------------------------------------------------------------------------
# Real Eitaa Web bridge API (login window, background runner, dialog binding)
# ---------------------------------------------------------------------------


def _bridge_group_or_404(group: Group) -> str:
    return str(group.id)


@router.get(
    "/api/bridge/dialogs",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_dialogs(request: Request):
    """List group/channel dialogs of the signed-in Eitaa Web account.

    Used by the "add group" form so an admin can pick a real Eitaa group
    instead of typing an invite link. Private user chats are never returned,
    and linking the new Herby group to the picked dialog happens through the
    normal group-scoped ``/bridge/bind`` endpoint.
    """

    principal = getattr(request.state, "principal", None)
    if principal is not None and not principal.can_manage_global:
        raise HTTPException(
            status_code=403,
            detail="افزودن و اتصال گروه جدید فقط برای مدیر/مالک سامانه مجاز است.",
        )
    status = bridge_service.bridge_status_for_group("__overview__")
    dialogs = [
        {
            "peer_id": str(d.get("peer_id")),
            "title": d.get("title"),
            "username": d.get("username"),
            "type": d.get("type") or "group",
            "member_count": d.get("member_count"),
        }
        for d in (status.get("dialogs") or [])
        if isinstance(d, dict)
        and d.get("peer_id") is not None
        and str(d.get("type") or "group") != "user"
    ]
    return {
        "running": bool(status.get("running")),
        "status": status.get("status"),
        "status_label": status.get("status_label"),
        "message": status.get("message"),
        "logged_in": bool(status.get("logged_in")),
        "self": status.get("self"),
        "dialogs_updated_at": status.get("dialogs_updated_at"),
        "dialogs": dialogs,
    }


@router.get(
    "/api/bridge/status",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_overview_status():
    """Shared bridge status for the main dashboard (no group binding)."""

    return bridge_service.bridge_status_for_group("__overview__")


@router.post(
    "/api/bridge/restart",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_restart(
    request: Request,
    payload: Optional[BridgeRestartRequest] = None,
):
    """Recreate the shared bridge and open the Eitaa Web login window.

    Stops any running bridge first (a headless runner would otherwise answer
    "already running" without ever opening Eitaa Web), then starts a fresh
    ``--login`` bridge with a visible Chrome window. Real browser opening is
    confirmed through the bridge state file, never claimed from spawn alone.
    """

    principal = getattr(request.state, "principal", None)
    if principal is not None and not principal.can_manage_global:
        raise HTTPException(
            status_code=403,
            detail="ایجاد دوباره پل و باز کردن ایتا وب فقط برای مدیر/مالک سامانه مجاز است.",
        )
    body = payload or BridgeRestartRequest()
    try:
        result = await asyncio.to_thread(
            bridge_service.restart_bridge, login=body.login, headed=body.headed
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"ایجاد دوباره پل ناموفق بود: {exc}"
        )
    # Give the new process a moment to write its initial state file.
    await asyncio.sleep(0.8)
    status = bridge_service.bridge_status_for_group("__overview__")
    status["restart"] = result
    return status


@router.get(
    "/api/groups/{group_id}/bridge/status",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_status(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    return bridge_service.bridge_status_for_group(_bridge_group_or_404(group))


@router.post(
    "/api/groups/{group_id}/bridge/start",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_start(
    group_id: str,
    payload: Optional[BridgeStartRequest] = None,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    body = payload or BridgeStartRequest()
    try:
        if body.restart:
            result = await asyncio.to_thread(
                bridge_service.restart_bridge, login=body.login, headed=body.headed
            )
            started = {
                "started": result.get("started"),
                "already_running": result.get("already_running"),
                "pid": result.get("pid"),
            }
        else:
            result = None
            started = bridge_service.spawn_bridge(
                login=body.login, headed=body.headed
            )
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"راه‌اندازی پل ناموفق بود: {exc}"
        )
    # Give the process a moment to write its initial state file.
    await asyncio.sleep(0.8)
    status = bridge_service.bridge_status_for_group(_bridge_group_or_404(group))
    status["start"] = started
    if result is not None:
        status["restart"] = result
    return status


@router.post(
    "/api/groups/{group_id}/bridge/stop",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_stop(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    stopped = bridge_service.stop_bridge()
    status = bridge_service.bridge_status_for_group(_bridge_group_or_404(group))
    status["stop"] = stopped
    return status


@router.post(
    "/api/groups/{group_id}/bridge/bind",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_bind(
    group_id: str,
    payload: BridgeBindRequest,
    db: AsyncSession = Depends(get_db),
):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    gid = _bridge_group_or_404(group)
    status = bridge_service.bridge_status_for_group(gid)
    wanted = str(payload.peer_id).strip()
    dialog = next(
        (
            d
            for d in (status.get("dialogs") or [])
            if str(d.get("peer_id")) == wanted
        ),
        None,
    )
    if dialog is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "این گفتگو در لیست گفتگوهای ایتا وب پیدا نشد. ابتدا «پنجره ورود ایتا وب» را باز کنید، "
                "وارد شوید و چند لحظه صبر کنید تا لیست گفتگوها بارگذاری شود."
            ),
        )
    if str(dialog.get("type")) == "user":
        raise HTTPException(status_code=400, detail="فقط گروه یا کانال قابل اتصال است.")
    binding = bridge_service.bind_group(gid, dialog)
    out = bridge_service.bridge_status_for_group(gid)
    out["binding_saved"] = binding
    return out


@router.post(
    "/api/groups/{group_id}/bridge/unbind",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_bridge_unbind(group_id: str, db: AsyncSession = Depends(get_db)):
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    gid = _bridge_group_or_404(group)
    removed = bridge_service.unbind_group(gid)
    out = bridge_service.bridge_status_for_group(gid)
    out["unbound"] = removed
    return out


# ---------------------------------------------------------------------------
# Word filters API
# ---------------------------------------------------------------------------


@router.get(
    "/api/groups/{group_id}/filters",
    response_model=List[WordFilterRead],
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_list_filters(group_id: str, db: AsyncSession = Depends(get_db)):
    from app.bot.services import security as security_service

    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    rows = await security_service.list_filters(db, group_id)
    return list(reversed(rows))


@router.post(
    "/api/groups/{group_id}/filters",
    response_model=WordFilterRead,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_add_filter(
    group_id: str,
    payload: WordFilterCreate,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import security as security_service

    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    try:
        flt = await security_service.create_filter(
            db,
            group,
            payload.pattern,
            action=payload.action,
            pattern_type=payload.pattern_type,
            category=payload.category,
            phrases=payload.phrases,
            mute_minutes=payload.mute_minutes,
            case_insensitive=payload.case_insensitive,
            persian_normalized=payload.persian_normalized,
            enabled=payload.is_enabled,
            commit=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return flt


@router.delete(
    "/api/groups/{group_id}/filters/{filter_id}",
    response_model=MessageResponse,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_delete_filter(
    group_id: str, filter_id: str, db: AsyncSession = Depends(get_db)
):
    from app.bot.services import security as security_service

    removed = await security_service.delete_filter(
        db, group_id, filter_id=filter_id, commit=True
    )
    if not removed:
        raise HTTPException(status_code=404, detail="فیلتر پیدا نشد.")
    return MessageResponse(message="فیلتر حذف شد.")


# ---------------------------------------------------------------------------
# Dashboard-managed curse / obscene word list (backed by word_filters)
# ---------------------------------------------------------------------------


def _curse_word_payload(flt: WordFilter) -> Dict[str, Any]:
    return {
        "id": flt.id,
        "pattern": flt.pattern,
        "action": flt.action,
        "category": flt.category,
        "enabled": bool(flt.is_enabled),
        "created_at": _iso_dt(flt.created_at),
    }


@router.get(
    "/api/groups/{group_id}/curse-words",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_list_curse_words(group_id: str, db: AsyncSession = Depends(get_db)):
    from app.bot.services import security as security_service

    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    filters = [
        f
        for f in await security_service.list_filters(db, group.id)
        if security_service.normalize_category(f.category) == security_service.CURSE_FILTER_CATEGORY
    ]
    indexed = await security_service.list_inbound_messages(db, group.id)
    return {
        "words": [_curse_word_payload(f) for f in reversed(filters)],
        "count": len(filters),
        "indexed_messages": len(indexed),
        "note": (
            "این کلمات هنگام ارسال پیام جدید به‌صورت خودکار اعمال می‌شوند و با دستور "
            "«پاک‌سازی کلمه» پیام‌های اخیر حاوی آن‌ها برای حذف به صف پل ایتا می‌روند."
        ),
    }


@router.post(
    "/api/groups/{group_id}/curse-words",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_add_curse_words(
    group_id: str,
    payload: CurseWordAddRequest,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import security as security_service
    from app.bot.services.filter_engine import normalize_persian

    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")

    raw_words: List[str] = []
    if payload.pattern:
        raw_words.append(payload.pattern)
    for item in payload.words:
        for part in str(item or "").replace("\r", "\n").split("\n"):
            if part.strip():
                raw_words.append(part)
    cleaned: List[str] = []
    for value in raw_words:
        word = " ".join(str(value).split()).strip()
        if word and len(word) <= 300:
            cleaned.append(word)
    if not cleaned:
        raise HTTPException(status_code=400, detail="حداقل یک کلمه وارد کن.")

    existing = [
        f
        for f in await security_service.list_filters(db, group.id)
        if security_service.normalize_category(f.category) == security_service.CURSE_FILTER_CATEGORY
    ]
    seen = {normalize_persian(f.pattern).casefold() for f in existing}
    added: List[Dict[str, Any]] = []
    skipped: List[str] = []
    try:
        for word in cleaned[:100]:
            key = normalize_persian(word).casefold()
            if key in seen:
                skipped.append(word)
                continue
            seen.add(key)
            try:
                flt = await security_service.create_filter(
                    db,
                    group,
                    word,
                    action="delete",
                    pattern_type="phrase" if " " in word else "word",
                    category=security_service.CURSE_FILTER_CATEGORY,
                    case_insensitive=True,
                    persian_normalized=True,
                    enabled=True,
                    commit=False,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            added.append(_curse_word_payload(flt))
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except SQLAlchemyError as exc:
        # A concurrent writer (bridge/scheduler) can briefly hold the SQLite
        # write lock; report it clearly instead of a bare HTTP 500.
        await db.rollback()
        raise HTTPException(
            status_code=503,
            detail=(
                "دیتابیس مشغول است و کلمات ذخیره نشدند؛ چند لحظه بعد دوباره تلاش کن. "
                f"جزئیات: {scrub_text(str(exc), limit=160)}"
            ),
        )
    filters = [
        f
        for f in await security_service.list_filters(db, group.id)
        if security_service.normalize_category(f.category) == security_service.CURSE_FILTER_CATEGORY
    ]
    return {
        "added": added,
        "skipped": skipped,
        "words": [_curse_word_payload(f) for f in reversed(filters)],
        "count": len(filters),
    }


@router.delete(
    "/api/groups/{group_id}/curse-words/{filter_id}",
    response_model=MessageResponse,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_delete_curse_word(
    group_id: str, filter_id: str, db: AsyncSession = Depends(get_db)
):
    from app.bot.services import security as security_service

    flt = (
        await db.execute(
            select(WordFilter).where(
                WordFilter.id == filter_id, WordFilter.group_id == group_id
            )
        )
    ).scalar_one_or_none()
    if flt is None:
        raise HTTPException(status_code=404, detail="کلمه پیدا نشد.")
    if security_service.normalize_category(flt.category) != security_service.CURSE_FILTER_CATEGORY:
        raise HTTPException(status_code=400, detail="این مورد در لیست کلمات زشت نیست.")
    await security_service.delete_filter(db, group_id, filter_id=filter_id, commit=True)
    return MessageResponse(message="کلمه از لیست حذف شد.")


@router.post(
    "/api/groups/{group_id}/curse-words/cleanup",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_cleanup_curse_words(
    request: Request,
    group_id: str,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import security as security_service

    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    principal: Principal = request.state.principal
    report = await security_service.cleanup_curse_messages(
        db,
        group,
        actor_user_id=principal.user_id or principal.username,
        commit=True,
    )
    return {
        "report": {
            "id": report.id,
            "status": report.status,
            "category": report.category,
            "scanned": report.scanned,
            "deleted": report.deleted,
            "failed": report.failed,
            "detail": report.detail or {},
        },
        "note": (
            "پاک‌سازی کلمه با دستور «cleanup_curse_words» در صف پل ایتا قرار گرفت؛ "
            "پل کل تاریخچه گروه را از ابتدا بررسی و پیام‌های حاوی کلمات زشت را حذف می‌کند. "
            "حذف واقعی تا رسیدن نتیجه موفق پل تأیید نشده است."
            if report.status == "pending_bridge"
            else None
        ),
    }


# ---------------------------------------------------------------------------
# Broadcast, chat and Ollama API
# ---------------------------------------------------------------------------


@router.post(
    "/api/broadcast",
    response_model=MessageResponse,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_broadcast(
    payload: BroadcastRequest,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Group).where(Group.is_active == True)  # noqa: E712
    )
    groups = list(result.scalars().all())
    active = [g for g in groups if (g.telegram_id or "").strip() or g.id]
    if not active:
        return MessageResponse(
            message="هیچ گروه فعالی ثبت نشده است. ابتدا از داشبورد گروه اضافه کنید.",
            detail={"sent": [], "failed": []},
        )

    sent: List[str] = []
    failed: List[Dict[str, str]] = []
    for group in active:
        res = _queue_group_send(group, payload.text)
        if res.get("ok"):
            sent.append(group.telegram_id or str(group.id))
        else:
            failed.append(
                {
                    "id": group.telegram_id or str(group.id),
                    "description": res.get("description") or "خطای نامشخص",
                }
            )

    return MessageResponse(
        message=(
            f"ارسال همگانی: {len(sent)} پیام در صف پل ایتا وب قرار گرفت، "
            f"{len(failed)} ناموفق"
        ),
        detail={"sent": sent, "failed": failed},
    )


@router.post(
    "/api/chat",
    response_model=ChatResponse,
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_chat(
    request: Request,
    payload: ChatRequest,
    db: AsyncSession = Depends(get_db),
):
    principal: Principal = request.state.principal
    await enforce_rate_limit(
        f"chat:{principal.user_id or principal.username}",
        settings.RATE_LIMIT_CHAT_PER_MINUTE,
        60,
        db=db,
    )
    group: Optional[Group] = None
    if payload.group_id:
        if not principal.can_access_group(payload.group_id):
            raise HTTPException(status_code=403, detail="دسترسی شما به این گروه محدود شده است.")
        group = await db.get(Group, payload.group_id)
        if not group:
            raise HTTPException(status_code=404, detail="Group not found")

    ollama = OllamaEngine()
    try:
        memory_user = "dashboard"
        if payload.history:
            history = [m.model_dump() for m in payload.history]
        elif group is not None:
            history = await load_history(db, group.id, memory_user)
        else:
            history = []
        result = await handle_text_command(
            db,
            group,
            payload.message,
            ollama,
            history=history,
            reply_to=payload.reply_to,
        )

        sent_to_group = False
        detail = dict(result.detail or {})
        if group is not None and result.intent == "chat" and detail.get("provider"):
            await save_history(
                db, group.id, memory_user, payload.message, result.reply or ""
            )
        actions = [
            dict(item)
            for item in (result.actions or [])
            if isinstance(item, dict) and item.get("action")
        ]
        from app.bot.services.image_gen import public_action

        public_actions = [public_action(item) for item in actions]
        if actions:
            detail["actions"] = public_actions
        queued_actions: List[Dict[str, Any]] = []
        if group is not None and actions:
            for action in actions:
                qa = _queue_group_action(group, action)
                queued_actions.append(
                    {
                        "action": action.get("action"),
                        "queued": qa["queued"],
                        "outbox_id": qa.get("outbox_id"),
                        "error": qa.get("error"),
                    }
                )
            detail["queued_actions"] = queued_actions
        photo_caption_queued = any(
            action.get("action") == "send_photo"
            and action.get("caption_from_reply")
            and qa.get("queued")
            for action, qa in zip(actions, queued_actions)
        )
        if payload.send_to_group and group is not None:
            if photo_caption_queued:
                sent_to_group = True
                detail["queued_to_group"] = True
                detail["queued_photo_caption"] = True
            else:
                send_res = _queue_group_send(group, result.reply)
                sent_to_group = bool(send_res.get("ok"))
                detail["send_result"] = send_res
                detail["queued_to_group"] = sent_to_group
        elif payload.send_to_group and group is None:
            detail["send_error"] = "برای ارسال به گروه، ابتدا یک گروه انتخاب کنید."

        return ChatResponse(
            reply=result.reply,
            intent=result.intent,
            applied=result.applied,
            sent_to_group=sent_to_group,
            actions=public_actions,
            detail=detail,
        )
    finally:
        await ollama.close()


@router.get(
    "/api/ollama/status",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_ollama_status():
    ollama = OllamaEngine()
    try:
        return await ollama.health()
    finally:
        await ollama.close()


@router.get(
    "/api/help",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_help():
    return {"help": HELP_TEXT, "sections": HELP_SECTIONS}


# ---------------------------------------------------------------------------
# Eitaa private chats (PV / DM) — allowlist-only dashboard API + page
# ---------------------------------------------------------------------------


def _require_global_pv(request: Request) -> Optional[Principal]:
    """PV settings/allowlist are global: only owner/admin may view or change."""

    principal = getattr(request.state, "principal", None)
    if principal is not None and not principal.can_manage_global:
        raise HTTPException(
            status_code=403,
            detail="مدیریت پیوی‌ها فقط برای مدیر/مالک سامانه مجاز است.",
        )
    return principal


@router.get("/dashboard/private", response_class=HTMLResponse)
async def dashboard_private(request: Request, db: AsyncSession = Depends(get_db)):
    """Private-chat (PV) control page: settings, allowlist, jobs, history."""

    principal = await optional_principal(request, db)
    if principal is None:
        return RedirectResponse("/dashboard", status_code=303)
    if not principal.can_manage_global:
        raise HTTPException(
            status_code=403,
            detail="مدیریت پیوی‌ها فقط برای مدیر/مالک سامانه مجاز است.",
        )
    overview = await private_chat_service.build_overview(
        db, message_limit=40, job_limit=30
    )
    return templates.TemplateResponse(
        request,
        "private.html",
        {
            "title": "پیوی‌ها — داشبورد هربی",
            "principal": principal,
            "overview": overview,
            "ollama_model": settings.OLLAMA_MODEL,
        },
    )


@router.get("/dashboard/groups", response_class=HTMLResponse)
async def dashboard_groups(request: Request, db: AsyncSession = Depends(get_db)):
    """Group management page: add/connect/list every Eitaa group + broadcast."""

    principal = await optional_principal(request, db)
    if principal is None:
        return RedirectResponse("/dashboard", status_code=303)
    result = await db.execute(select(Group).order_by(Group.created_at.desc()))
    groups = [
        group for group in result.scalars().all()
        if principal.can_access_group(group.id)
    ]
    return templates.TemplateResponse(
        request,
        "groups.html",
        {
            "title": "مدیریت گروه — داشبورد هربی",
            "groups": groups,
            "principal": principal,
            "ollama_model": settings.OLLAMA_MODEL,
        },
    )


@router.get("/dashboard/downloader", response_class=HTMLResponse)
async def dashboard_downloader(request: Request, db: AsyncSession = Depends(get_db)):
    """Dedicated downloader tab: queue, presets, cookies, plugins, tool status."""

    principal = await optional_principal(request, db)
    if principal is None:
        return RedirectResponse("/dashboard", status_code=303)
    if not principal.can_manage_global:
        raise HTTPException(
            status_code=403,
            detail="تب دانلودر فقط برای مدیر/مالک سامانه مجاز است.",
        )
    overview = await private_chat_service.build_overview(
        db, message_limit=1, job_limit=1
    )
    return templates.TemplateResponse(
        request,
        "downloader.html",
        {
            "title": "دانلودر — داشبورد هربی",
            "principal": principal,
            "overview": overview,
            "ollama_model": settings.OLLAMA_MODEL,
        },
    )


@router.get(
    "/api/private",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_overview(request: Request, db: AsyncSession = Depends(get_db)):
    """Settings + allowlist + downloads + history for the PV page."""

    _require_global_pv(request)
    return await private_chat_service.build_overview(db)


@router.get(
    "/api/private/bridge/status",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_bridge_status(request: Request):
    _require_global_pv(request)
    return bridge_service.bridge_status_for_private_chat()


@router.get(
    "/api/private/dialogs",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_dialogs(request: Request):
    """Private dialogs discovered by the signed-in bridge session only."""

    _require_global_pv(request)
    status = bridge_service.bridge_status_for_private_chat()
    return {
        "running": bool(status.get("running")),
        "logged_in": bool(status.get("logged_in")),
        "pv_dialogs": status.get("pv_dialogs") or [],
        "pv_dialogs_updated_at": status.get("pv_dialogs_updated_at"),
        "note": (
            "این فهرست فقط از نشست واردشدهٔ ایتا وب خوانده می‌شود و شامل گفتگوهای "
            "خصوصی است؛ تا وقتی پل روشن و وارد حساب نباشد خالی می‌ماند."
        ),
    }


@router.patch(
    "/api/private/settings",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_update_settings(
    request: Request,
    payload: PrivateChatSettingsUpdate,
    db: AsyncSession = Depends(get_db),
):
    principal = _require_global_pv(request)
    result = await private_chat_service.update_settings(
        db,
        enabled=payload.enabled,
        ai_enabled=payload.ai_enabled,
        open_access=payload.open_access,
        downloader_enabled=payload.downloader_enabled,
        web_search_enabled=payload.web_search_enabled,
        canned_enabled=payload.canned_enabled,
        nontext_reply_enabled=payload.nontext_reply_enabled,
        download_gate_enabled=payload.download_gate_enabled,
        download_gate_text=payload.download_gate_text,
        updated_by=(principal.username if principal else None),
    )
    await audit_event(
        db,
        "private.settings_updated",
        actor=principal,
        detail={
            "enabled": result.get("enabled"),
            "ai_enabled": result.get("ai_enabled"),
            "open_access": result.get("open_access"),
            "downloader_enabled": result.get("downloader_enabled"),
            "web_search_enabled": result.get("web_search_enabled"),
            "canned_enabled": result.get("canned_enabled"),
            "nontext_reply_enabled": result.get("nontext_reply_enabled"),
            "download_gate_enabled": result.get("download_gate_enabled"),
        },
        source="dashboard_private",
    )
    await db.commit()
    result["contacts"] = [
        private_chat_service.contact_dict(c)
        for c in (
            await db.execute(
                select(PrivateChatContact).order_by(PrivateChatContact.created_at.desc())
            )
        ).scalars().all()
    ]
    return result


@router.get(
    "/api/private/contacts",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_contacts(request: Request, db: AsyncSession = Depends(get_db)):
    _require_global_pv(request)
    rows = (
        await db.execute(
            select(PrivateChatContact).order_by(PrivateChatContact.created_at.desc())
        )
    ).scalars().all()
    contacts = [private_chat_service.contact_dict(c) for c in rows]
    for contact, row in zip(contacts, rows):
        contact["used_this_month"] = await subscriptions_service.pv_posts_used_this_month(
            db, row.user_id, since=subscriptions_service.download_quota_reset_at(row)
        )
    return {
        "contacts": contacts,
        "count": len(rows),
        "enabled": sum(1 for c in rows if c.enabled),
    }


@router.post(
    "/api/private/contacts",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_add_contact(
    request: Request,
    payload: PrivateChatContactCreate,
    db: AsyncSession = Depends(get_db),
):
    principal = _require_global_pv(request)
    result = await private_chat_service.add_contact(
        db,
        user_id=payload.user_id,
        username=payload.username,
        first_name=payload.first_name,
        last_name=payload.last_name,
        note=payload.note,
        added_by=(principal.username if principal else None),
        commit=True,
    )
    if not result.get("ok"):
        raise HTTPException(
            status_code=400,
            detail=result.get("message") or "افزودن کاربر پیوی ناموفق بود.",
        )
    contact = result.get("contact") or {}
    await audit_event(
        db,
        "private.contact_added",
        actor=principal,
        detail={"user_id": contact.get("user_id")},
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, "contact": contact}


@router.patch(
    "/api/private/contacts/{contact_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_update_contact(
    request: Request,
    contact_id: str,
    payload: PrivateChatContactUpdate,
    db: AsyncSession = Depends(get_db),
):
    principal = _require_global_pv(request)
    result = await private_chat_service.update_contact(
        db,
        contact_id,
        enabled=payload.enabled,
        blocked=payload.blocked,
        note=payload.note,
        first_name=payload.first_name,
        last_name=payload.last_name,
        username=payload.username,
        commit=True,
    )
    if not result.get("ok"):
        raise HTTPException(
            status_code=404,
            detail=result.get("message") or "کاربر لیست پیوی پیدا نشد.",
        )
    contact = result.get("contact") or {}
    await audit_event(
        db,
        "private.contact_updated",
        actor=principal,
        detail={
            "user_id": contact.get("user_id"),
            "enabled": contact.get("enabled"),
            "blocked": contact.get("blocked"),
        },
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, "contact": contact}


@router.delete(
    "/api/private/contacts/{contact_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_delete_contact(
    request: Request,
    contact_id: str,
    db: AsyncSession = Depends(get_db),
):
    principal = _require_global_pv(request)
    result = await private_chat_service.delete_contact(db, contact_id, commit=True)
    if not result.get("ok"):
        raise HTTPException(
            status_code=404,
            detail=result.get("message") or "کاربر لیست پیوی پیدا نشد.",
        )
    await audit_event(
        db,
        "private.contact_removed",
        actor=principal,
        detail={"contact_id": contact_id},
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, "contact_id": contact_id}


@router.post(
    "/api/private/contacts/{contact_id}/clear-history",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_clear_contact_history(
    request: Request,
    contact_id: str,
    db: AsyncSession = Depends(get_db),
):
    """Delete one PV user's recorded messages and reset their live chat flow."""

    principal = _require_global_pv(request)
    result = await private_chat_service.clear_contact_history(db, contact_id, commit=True)
    if not result.get("ok"):
        raise HTTPException(
            status_code=404,
            detail=result.get("message") or "کاربر لیست پیوی پیدا نشد.",
        )
    await audit_event(
        db,
        "private.history_cleared",
        actor=principal,
        detail={
            "contact_id": contact_id,
            "deleted": result.get("deleted"),
            "flow_cancelled": result.get("flow_cancelled"),
        },
        source="dashboard_private",
    )
    await db.commit()
    return {
        "ok": True,
        "contact_id": contact_id,
        "deleted": result.get("deleted"),
        "flow_cancelled": result.get("flow_cancelled"),
    }


@router.post(
    "/api/private/contacts/{contact_id}/gate",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_gate_decision(
    request: Request,
    contact_id: str,
    payload: PrivateChatGateDecision,
    db: AsyncSession = Depends(get_db),
):
    """Approve/reject a user's download-condition (gate) request."""

    principal = _require_global_pv(request)
    result = await private_chat_service.decide_download_gate(
        db,
        contact_id,
        approve=bool(payload.approve),
        decided_by=(principal.username if principal else None),
        note=payload.note,
        commit=True,
    )
    if not result.get("ok"):
        raise HTTPException(
            status_code=404,
            detail=result.get("message") or "کاربر پیوی پیدا نشد.",
        )
    contact = result.get("contact") or {}
    await audit_event(
        db,
        "private.gate_decided",
        actor=principal,
        detail={
            "user_id": contact.get("user_id"),
            "approve": bool(payload.approve),
            "status": contact.get("download_gate_status"),
        },
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, "contact": contact}


@router.get(
    "/api/private/canned",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_canned(request: Request, db: AsyncSession = Depends(get_db)):
    """Dashboard-authored ready messages broadcast to all PV users."""

    _require_global_pv(request)
    rows = await private_chat_service.list_canned_messages(db)
    return {
        "messages": [private_chat_service.canned_dict(r) for r in rows],
        "count": len(rows),
    }


@router.post(
    "/api/private/canned",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_canned_create(
    request: Request,
    payload: PvCannedMessageCreate,
    db: AsyncSession = Depends(get_db),
):
    principal = _require_global_pv(request)
    result = await private_chat_service.save_canned_message(
        db,
        title=payload.title,
        text=payload.text,
        interval_minutes=payload.interval_minutes,
        enabled=payload.enabled,
        created_by=(principal.username if principal else None),
        commit=True,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message") or "ثبت پیام آماده ناموفق بود.")
    await audit_event(
        db,
        "private.canned_saved",
        actor=principal,
        detail={"message_id": (result.get("message") or {}).get("id"), "created": True},
        source="dashboard_private",
    )
    await db.commit()
    return result


@router.patch(
    "/api/private/canned/{message_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_canned_update(
    request: Request,
    message_id: str,
    payload: PvCannedMessageUpdate,
    db: AsyncSession = Depends(get_db),
):
    principal = _require_global_pv(request)
    result = await private_chat_service.save_canned_message(
        db,
        message_id=message_id,
        title=payload.title,
        text=payload.text,
        interval_minutes=payload.interval_minutes,
        enabled=payload.enabled,
        commit=True,
    )
    if not result.get("ok"):
        raise HTTPException(
            status_code=404,
            detail=result.get("message") or "پیام آماده پیدا نشد.",
        )
    await audit_event(
        db,
        "private.canned_saved",
        actor=principal,
        detail={"message_id": message_id},
        source="dashboard_private",
    )
    await db.commit()
    return result


@router.delete(
    "/api/private/canned/{message_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_canned_delete(
    request: Request, message_id: str, db: AsyncSession = Depends(get_db)
):
    principal = _require_global_pv(request)
    result = await private_chat_service.delete_canned_message(db, message_id, commit=True)
    if not result.get("ok"):
        raise HTTPException(
            status_code=404,
            detail=result.get("message") or "پیام آماده پیدا نشد.",
        )
    await audit_event(
        db,
        "private.canned_deleted",
        actor=principal,
        detail={"message_id": message_id},
        source="dashboard_private",
    )
    await db.commit()
    return result


@router.post(
    "/api/private/reconcile",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_reconcile(request: Request, db: AsyncSession = Depends(get_db)):
    """Apply real bridge outbox result files to queued/failed sends."""

    _require_global_pv(request)
    changed = await pv_downloader.reconcile_download_items(db, commit=True)
    return {
        "ok": True,
        "updated": int(changed),
        "note": (
            "فقط فایل نتیجهٔ واقعی پل، وضعیت ارسال ویدیو/فایل را «ارسال‌شده» می‌کند؛ "
            "نبود نتیجه یعنی هنوز در صف است."
        ),
    }


@router.get(
    "/api/private/downloads",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_downloads(
    request: Request,
    rstatus: Optional[str] = None,
    istatus: Optional[str] = None,
    user: Optional[str] = None,
    limit: int = 300,
    db: AsyncSession = Depends(get_db),
):
    """Download-queue manager: full request + item lists with real statuses.

    ``rstatus`` filters requests (``active`` = awaiting-* or downloading),
    ``istatus`` filters items (``active`` = any non-terminal item), and ``user``
    matches by ``user_id`` substring.  Everything reported is the real DB state;
    "sent" only ever comes from a real bridge result file.
    """

    _require_global_pv(request)
    await pv_downloader.reconcile_download_items(db, commit=True)
    limit = max(1, min(int(limit or 300), 1000))
    user_filter = str(user or "").strip().lower()
    req_status = str(rstatus or "").strip()
    item_status = str(istatus or "").strip()

    req_stmt = (
        select(PvDownloadRequest)
        .order_by(PvDownloadRequest.created_at.desc())
        .limit(limit)
    )
    if user_filter:
        req_stmt = req_stmt.where(
            func.lower(PvDownloadRequest.user_id).contains(user_filter)
        )
    if req_status == "active":
        req_stmt = req_stmt.where(
            PvDownloadRequest.status.like("awaiting%")
            | (PvDownloadRequest.status == "downloading")
        )
    elif req_status:
        req_stmt = req_stmt.where(PvDownloadRequest.status == req_status)
    requests = (await db.execute(req_stmt)).scalars().all()

    item_stmt = (
        select(PvDownloadItem).order_by(PvDownloadItem.created_at.desc()).limit(limit)
    )
    if user_filter:
        item_stmt = item_stmt.where(
            func.lower(PvDownloadItem.user_id).contains(user_filter)
        )
    if item_status == "active":
        item_stmt = item_stmt.where(
            PvDownloadItem.status.in_(pv_downloader.CANCELLABLE_ITEM_STATUSES)
        )
    elif item_status:
        item_stmt = item_stmt.where(PvDownloadItem.status == item_status)
    items = (await db.execute(item_stmt)).scalars().all()

    # Per-request progress from real item statuses (over ALL items of the row,
    # not just the filtered set) so the progress figure is never misleading.
    status_counts: Dict[str, Dict[str, int]] = {}
    req_ids = [r.id for r in requests]
    if req_ids:
        rows = await db.execute(
            select(
                PvDownloadItem.request_id,
                PvDownloadItem.status,
                func.count(PvDownloadItem.id),
            )
            .where(PvDownloadItem.request_id.in_(req_ids))
            .group_by(PvDownloadItem.request_id, PvDownloadItem.status)
        )
        for req_id, st, n in rows:
            status_counts.setdefault(str(req_id), {})[str(st or "")] = int(n)

    request_payload: List[Dict[str, Any]] = []
    for r in requests:
        payload = private_chat_service.download_request_dict(r)
        bucket = status_counts.get(str(r.id), {})
        total = sum(bucket.values())
        sent_n = int(bucket.get("sent", 0))
        failed_n = int(bucket.get("failed", 0))
        cancelled_n = int(bucket.get("cancelled", 0))
        active_n = sum(
            int(bucket.get(k, 0)) for k in pv_downloader.CANCELLABLE_ITEM_STATUSES
        )
        payload["item_counts"] = {
            "total": total,
            "sent": sent_n,
            "failed": failed_n,
            "cancelled": cancelled_n,
            "active": active_n,
        }
        st = str(r.status or "")
        payload["cancellable"] = bool(active_n) or st == "downloading" or st.startswith(
            "awaiting"
        )
        payload["retryable"] = failed_n > 0
        payload["complete"] = bool(total) and sent_n == total
        request_payload.append(payload)

    total_requests = (
        await db.execute(select(func.count(PvDownloadRequest.id)))
    ).scalar_one() or 0
    total_items = (
        await db.execute(select(func.count(PvDownloadItem.id)))
    ).scalar_one() or 0

    return {
        "downloader": pv_downloader.tool_status(),
        "requests": request_payload,
        "items": [private_chat_service.download_item_dict(i) for i in items],
        "counts": {
            "total_requests": int(total_requests),
            "total_items": int(total_items),
            "shown_requests": len(request_payload),
            "shown_items": len(items),
        },
        "note": "وضعیت «ارسال‌شده» فقط با فایل نتیجهٔ واقعی پل تأیید می‌شود.",
    }


@router.post(
    "/api/private/downloads/{request_id}/cancel",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_cancel_download(
    request: Request, request_id: str, db: AsyncSession = Depends(get_db)
):
    """Cancel a whole download request (stops the running download too)."""

    principal = _require_global_pv(request)
    row = await db.get(PvDownloadRequest, request_id)
    if row is None:
        raise HTTPException(status_code=404, detail="درخواست دانلود پیدا نشد.")
    outcome = await pv_downloader.cancel_download_request(
        db, row, reason="توسط مدیر از داشبورد لغو شد."
    )
    await db.commit()
    await audit_event(
        db,
        "private.download_cancelled",
        actor=principal,
        detail={"request_id": request_id, "cancelled_items": outcome.get("cancelled_items")},
        source="dashboard_private",
    )
    await db.commit()
    return {
        "ok": True,
        "status": "cancelled",
        "cancelled_items": int(outcome.get("cancelled_items") or 0),
    }


@router.post(
    "/api/private/downloads/items/{item_id}/cancel",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_cancel_download_item(
    request: Request, item_id: str, db: AsyncSession = Depends(get_db)
):
    """Cancel one post/item of a download (stops it mid-flight if running)."""

    principal = _require_global_pv(request)
    item = await db.get(PvDownloadItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="این مورد دانلود پیدا نشد.")
    outcome = await pv_downloader.cancel_download_item(
        db, item, reason="توسط مدیر از داشبورد لغو شد."
    )
    await db.commit()
    if not outcome.get("ok"):
        return {
            "ok": False,
            "status": outcome.get("status"),
            "note": outcome.get("message") or "این مورد دیگر فعال نیست.",
        }
    await audit_event(
        db,
        "private.download_item_cancelled",
        actor=principal,
        detail={
            "item_id": item_id,
            "request_id": item.request_id,
            "removed_outbox": outcome.get("removed_outbox"),
            "was_downloading": outcome.get("was_downloading"),
        },
        source="dashboard_private",
    )
    await db.commit()
    return {
        "ok": True,
        "status": "cancelled",
        "item_id": item_id,
        "removed_outbox": int(outcome.get("removed_outbox") or 0),
        "was_downloading": bool(outcome.get("was_downloading")),
    }


@router.post(
    "/api/private/downloads/{request_id}/retry",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_retry_download(
    request: Request, request_id: str, db: AsyncSession = Depends(get_db)
):
    """Re-queue every failed post of a download request (real re-download)."""

    principal = _require_global_pv(request)
    row = await db.get(PvDownloadRequest, request_id)
    if row is None:
        raise HTTPException(status_code=404, detail="درخواست دانلود پیدا نشد.")
    outcome = await pv_downloader.retry_download_request(
        db, row, reason="تلاش دوباره از داشبورد."
    )
    await db.commit()
    if not outcome.get("ok"):
        raise HTTPException(
            status_code=400,
            detail=outcome.get("message") or "مورد ناموفقی برای تلاش دوباره نیست.",
        )
    await audit_event(
        db,
        "private.download_retried",
        actor=principal,
        detail={"request_id": request_id, "requeued": outcome.get("requeued")},
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, "requeued": int(outcome.get("requeued") or 0)}


@router.post(
    "/api/private/downloads/items/{item_id}/retry",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_retry_download_item(
    request: Request, item_id: str, db: AsyncSession = Depends(get_db)
):
    """Re-queue one failed post so the worker downloads it again (never faked)."""

    principal = _require_global_pv(request)
    item = await db.get(PvDownloadItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="این مورد دانلود پیدا نشد.")
    outcome = await pv_downloader.retry_download_item(
        db, item, reason="تلاش دوباره از داشبورد."
    )
    await db.commit()
    if not outcome.get("ok"):
        raise HTTPException(
            status_code=400,
            detail=outcome.get("message") or "این مورد قابل تلاش دوباره نیست.",
        )
    await audit_event(
        db,
        "private.download_item_retried",
        actor=principal,
        detail={"item_id": item_id, "request_id": item.request_id},
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, "status": "pending", "item_id": item_id}


@router.post(
    "/api/private/downloads/{request_id}/verify",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_verify_download(
    request: Request, request_id: str, db: AsyncSession = Depends(get_db)
):
    """«تست تکمیل» a whole download queue against the real bridge results.

    Re-reads the bridge outbox result files, counts the posts and reports an
    honest verdict: completed (all sent) or deficient / not-sent.
    """

    principal = _require_global_pv(request)
    row = await db.get(PvDownloadRequest, request_id)
    if row is None:
        raise HTTPException(status_code=404, detail="درخواست دانلود پیدا نشد.")
    verdict = await pv_downloader.verify_download_completion(db, row)
    await db.commit()
    await audit_event(
        db,
        "private.download_completion_checked",
        actor=principal,
        detail={
            "request_id": request_id,
            "complete": verdict["complete"],
            "sent": verdict["sent"],
            "total": verdict["total"],
        },
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, **verdict}


@router.post(
    "/api/private/downloads/{request_id}/confirm",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_confirm_download(
    request: Request, request_id: str, db: AsyncSession = Depends(get_db)
):
    """تأیید دستی ارسال برای کل صف وقتی «تست تکمیل» خودکار ناموفق است."""

    principal = _require_global_pv(request)
    row = await db.get(PvDownloadRequest, request_id)
    if row is None:
        raise HTTPException(status_code=404, detail="درخواست دانلود پیدا نشد.")
    actor = getattr(principal, "email", None) or getattr(principal, "username", "") or "dashboard"
    verdict = await pv_downloader.confirm_download_completion(
        db, row, actor=str(actor)
    )
    await db.commit()
    await audit_event(
        db,
        "private.download_manually_confirmed",
        actor=principal,
        detail={
            "request_id": request_id,
            "confirmed": verdict.get("confirmed"),
            "skipped": verdict.get("skipped"),
            "total": verdict.get("total"),
        },
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, **verdict}


@router.post(
    "/api/private/downloads/items/{item_id}/confirm",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_confirm_download_item(
    request: Request, item_id: str, db: AsyncSession = Depends(get_db)
):
    """تأیید دستی ارسال یک پست وقتی «تست تکمیل» خودکار ناموفق است."""

    principal = _require_global_pv(request)
    item = await db.get(PvDownloadItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="این مورد دانلود پیدا نشد.")
    req = await db.get(PvDownloadRequest, item.request_id)
    if req is None:
        raise HTTPException(status_code=404, detail="درخواست دانلود پیدا نشد.")
    actor = getattr(principal, "email", None) or getattr(principal, "username", "") or "dashboard"
    verdict = await pv_downloader.confirm_download_completion(
        db, req, item=item, actor=str(actor)
    )
    await db.commit()
    await audit_event(
        db,
        "private.download_item_manually_confirmed",
        actor=principal,
        detail={
            "item_id": item_id,
            "request_id": item.request_id,
            "confirmed": verdict.get("confirmed"),
        },
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, **verdict}


@router.patch(
    "/api/private/downloads/items/{item_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_edit_download_item(
    request: Request, item_id: str, db: AsyncSession = Depends(get_db)
):
    """ویرایش عنوان/کپشن یک پست دانلود از صفحهٔ جزئیات صف."""

    principal = _require_global_pv(request)
    item = await db.get(PvDownloadItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="این مورد دانلود پیدا نشد.")
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    if "title" in body and body.get("title") is not None:
        item.title = str(body.get("title") or "")[:500]
    if "caption" in body and body.get("caption") is not None:
        item.caption = str(body.get("caption") or "")[:4000]
    await db.commit()
    await audit_event(
        db,
        "private.download_item_edited",
        actor=principal,
        detail={"item_id": item_id, "request_id": item.request_id},
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, "item": private_chat_service.download_item_dict(item)}


@router.get("/dashboard/downloader/queue/{request_id}", response_class=HTMLResponse)
async def dashboard_downloader_queue_detail(
    request: Request, request_id: str, db: AsyncSession = Depends(get_db)
):
    """صفحهٔ جزئیات یک صف دانلود: فهرست پست‌ها، آمار، ویرایش و تأیید دستی."""

    principal = await optional_principal(request, db)
    if principal is None:
        return RedirectResponse("/dashboard", status_code=303)
    if not principal.can_manage_global:
        raise HTTPException(
            status_code=403,
            detail="تب دانلودر فقط برای مدیر/مالک سامانه مجاز است.",
        )
    row = await db.get(PvDownloadRequest, request_id)
    if row is None:
        raise HTTPException(status_code=404, detail="درخواست دانلود پیدا نشد.")
    items = (
        await db.execute(
            select(PvDownloadItem)
            .where(PvDownloadItem.request_id == request_id)
            .order_by(PvDownloadItem.position.asc())
        )
    ).scalars().all()
    counts: Dict[str, int] = {"total": len(items)}
    for it in items:
        key = str(it.status or "pending")
        counts[key] = counts.get(key, 0) + 1
    counts["active"] = sum(
        int(counts.get(k, 0)) for k in pv_downloader.CANCELLABLE_ITEM_STATUSES
    )
    return templates.TemplateResponse(
        request,
        "downloader_queue.html",
        {
            "title": "جزئیات صف دانلود — داشبورد هربی",
            "principal": principal,
            "queue_request": private_chat_service.download_request_dict(row),
            "items": [private_chat_service.download_item_dict(i) for i in items],
            "counts": counts,
            "ollama_model": settings.OLLAMA_MODEL,
        },
    )


@router.post(
    "/api/private/downloads/items/{item_id}/verify",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_verify_download_item(
    request: Request, item_id: str, db: AsyncSession = Depends(get_db)
):
    """«تست تکمیل» one post/item against the real bridge results."""

    principal = _require_global_pv(request)
    item = await db.get(PvDownloadItem, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="این مورد دانلود پیدا نشد.")
    req = await db.get(PvDownloadRequest, item.request_id)
    verdict = await pv_downloader.verify_download_completion(
        db, req, item=item if req is not None else None
    )
    await db.commit()
    await audit_event(
        db,
        "private.download_item_completion_checked",
        actor=principal,
        detail={
            "item_id": item_id,
            "request_id": item.request_id,
            "complete": verdict["complete"],
            "sent": verdict["sent"],
        },
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, **verdict}


@router.post(
    "/api/private/contacts/{contact_id}/limit",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_set_download_limit(
    request: Request,
    contact_id: str,
    payload: PvDownloadLimitUpdate,
    db: AsyncSession = Depends(get_db),
):
    """«کم/زیاد/ریست» a PV user's monthly download cap (per-user override)."""

    principal = _require_global_pv(request)
    result = await private_chat_service.set_download_limit(
        db,
        contact_id,
        action=payload.action,
        value=payload.value,
        step=payload.step,
        commit=True,
    )
    if not result.get("ok"):
        raise HTTPException(
            status_code=404 if result.get("error") == "not_found" else 400,
            detail=result.get("message") or "تنظیم سقف دانلود ناموفق بود.",
        )
    contact = result.get("contact") or {}
    await audit_event(
        db,
        "private.download_limit_updated",
        actor=principal,
        detail={
            "user_id": contact.get("user_id"),
            "action": payload.action,
            "override": contact.get("download_limit_override"),
            "effective": contact.get("effective_download_limit"),
        },
        source="dashboard_private",
    )
    await db.commit()
    return result


@router.post(
    "/api/private/contacts/{contact_id}/tokens",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_set_tokens(
    request: Request,
    contact_id: str,
    payload: PvTokenUpdate,
    db: AsyncSession = Depends(get_db),
):
    """«کم/زیاد/ریست/شارژ» a PV user's download token balance (item 6)."""

    principal = _require_global_pv(request)
    result = await private_chat_service.set_token_balance(
        db,
        contact_id,
        action=payload.action,
        value=payload.value,
        step=payload.step,
        commit=True,
    )
    if not result.get("ok"):
        raise HTTPException(
            status_code=404 if result.get("error") == "not_found" else 400,
            detail=result.get("message") or "تنظیم هرباکس ناموفق بود.",
        )
    contact = result.get("contact") or {}
    await audit_event(
        db,
        "private.tokens_updated",
        actor=principal,
        detail={
            "user_id": contact.get("user_id"),
            "action": payload.action,
            "balance": contact.get("token_balance"),
        },
        source="dashboard_private",
    )
    await db.commit()
    return result


@router.get(
    "/api/private/presets",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_presets(
    request: Request, user_id: Optional[str] = None, db: AsyncSession = Depends(get_db)
):
    """Saved download recipes / default profiles (the "ready list")."""

    _require_global_pv(request)
    if user_id is not None:
        rows = await pv_presets_service.list_presets(db, user_id, include_global=True)
    else:
        rows = (
            await db.execute(
                select(PvDownloadPreset).order_by(
                    PvDownloadPreset.is_default.desc(), PvDownloadPreset.created_at.desc()
                )
            )
        ).scalars().all()
    return {
        "presets": [pv_presets_service.preset_dict(r) for r in rows],
        "count": len(rows),
    }


@router.post(
    "/api/private/presets",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_preset_create(
    request: Request,
    payload: PvDownloadPresetCreate,
    db: AsyncSession = Depends(get_db),
):
    principal = _require_global_pv(request)
    result = await pv_presets_service.save_preset(
        db,
        name=payload.name,
        owner_user_id=payload.owner_user_id,
        source_ref=payload.source_ref,
        count_spec=payload.count_spec,
        kind=payload.kind,
        settings=payload.settings,
        is_default=payload.is_default,
        enabled=payload.enabled,
        created_by=(principal.username if principal else None),
        note=payload.note,
        commit=True,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message") or "ثبت پریست ناموفق بود.")
    await audit_event(
        db,
        "private.preset_saved",
        actor=principal,
        detail={"preset_id": (result.get("preset") or {}).get("id"), "created": True},
        source="dashboard_private",
    )
    await db.commit()
    return result


@router.patch(
    "/api/private/presets/{preset_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_preset_update(
    request: Request,
    preset_id: str,
    payload: PvDownloadPresetUpdate,
    db: AsyncSession = Depends(get_db),
):
    principal = _require_global_pv(request)
    result = await pv_presets_service.save_preset(
        db,
        preset_id=preset_id,
        name=payload.name,
        owner_user_id=payload.owner_user_id,
        source_ref=payload.source_ref,
        count_spec=payload.count_spec,
        kind=payload.kind,
        settings=payload.settings,
        is_default=payload.is_default,
        enabled=payload.enabled,
        note=payload.note,
        commit=True,
    )
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("message") or "این پریست پیدا نشد.")
    await audit_event(
        db,
        "private.preset_updated",
        actor=principal,
        detail={"preset_id": preset_id},
        source="dashboard_private",
    )
    await db.commit()
    return result


@router.delete(
    "/api/private/presets/{preset_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_preset_delete(
    request: Request, preset_id: str, db: AsyncSession = Depends(get_db)
):
    principal = _require_global_pv(request)
    result = await pv_presets_service.delete_preset(db, preset_id, commit=True)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("message") or "این پریست پیدا نشد.")
    await audit_event(
        db,
        "private.preset_removed",
        actor=principal,
        detail={"preset_id": preset_id},
        source="dashboard_private",
    )
    await db.commit()
    return result


@router.get(
    "/api/private/cookies",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_cookies_status(request: Request):
    """Show which real cookies source the downloader currently uses."""

    _require_global_pv(request)
    status = pv_downloader.tool_status()
    return {
        "ok": True,
        "source": status.get("cookies_source"),
        "configured": bool(status.get("cookies_configured")),
        "browser": status.get("cookies_browser"),
        "auto_browser": bool(status.get("cookies_auto_browser")),
        "managed_file": status.get("cookies_file"),
        "logged_in": bool(status.get("cookies_logged_in")),
        "auth_keys": status.get("cookies_auth_keys") or [],
        "note": "کوکی واقعی یوتیوب، خطای «تأیید ربات»/۴۰۳ را حل می‌کند.",
    }


@router.post(
    "/api/private/cookies",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_cookies_upload(
    request: Request,
    payload: PvCookiesUpload,
    db: AsyncSession = Depends(get_db),
):
    """Persist an admin-submitted cookies.txt (real file, no secret echoed)."""

    principal = _require_global_pv(request)
    result = pv_downloader.write_managed_cookies(payload.content)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message") or "ثبت کوکی ناموفق بود.")
    await audit_event(
        db,
        "private.cookies_updated",
        actor=principal,
        detail={"path": result.get("path"), "lines": result.get("lines"), "sha": result.get("sha")},
        source="dashboard_private",
    )
    await db.commit()
    return {
        "ok": True,
        "path": result.get("path"),
        "lines": result.get("lines"),
        "sha": result.get("sha"),
    }


# ---------------------------------------------------------------------------
# Downloader send strategy (dashboard-set default)
# ---------------------------------------------------------------------------


@router.get(
    "/api/private/downloader/settings",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_downloader_settings(request: Request):
    """The downloader's default send strategy + the two available modes."""

    _require_global_pv(request)
    return {
        "ok": True,
        "send_strategy": pv_downloader.send_strategy_default(),
        "options": [
            {"key": key, "label": label}
            for key, label in pv_downloader.SEND_STRATEGY_OPTIONS
        ],
        "note": (
            "پیش‌فرض برای درخواست‌های جدید؛ در چت، هربی در پایان فرم دانلود این را از "
            "کاربر می‌پرسد. پست‌های پارت‌بندی‌شده همیشه «همه یک‌جا» می‌مانند."
        ),
    }


@router.post(
    "/api/private/downloader/settings",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_downloader_settings_update(
    request: Request,
    payload: PvDownloaderSettingsUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Persist the dashboard-chosen default send strategy (real file write)."""

    principal = _require_global_pv(request)
    result = pv_downloader.set_send_strategy_default(payload.send_strategy or "")
    if not result.get("ok"):
        raise HTTPException(
            status_code=400, detail=result.get("message") or "ثبت استراتژی ارسال ناموفق بود."
        )
    await audit_event(
        db,
        "private.downloader_settings_updated",
        actor=principal,
        detail={"send_strategy": result.get("send_strategy")},
        source="dashboard_private",
    )
    await db.commit()
    return {"ok": True, "send_strategy": result.get("send_strategy")}


# ---------------------------------------------------------------------------
# Downloader plugins (backends + YouTube auth)
# ---------------------------------------------------------------------------


@router.get(
    "/api/private/plugins",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_plugins(request: Request):
    """Status of every downloader plugin + the interactive cookie harvester."""

    _require_global_pv(request)
    return {
        "ok": True,
        "plugins": downloader_plugins_service.plugin_status(),
        "priority": downloader_plugins_service.plugin_keys(),
        "harvest": downloader_plugins_service.harvest_status(),
        "cookies": downloader_plugins_service.managed_cookies_verified(),
        "pot_server": downloader_plugins_service.pot_server_status(),
        "note": "افزونه‌ها به ترتیب اولویت اجرا می‌شوند؛ خطای «ربات» با کوکیِ ورود یا provider توکن PO رفع می‌شود.",
    }


@router.post(
    "/api/private/plugins/install-pot",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_install_pot(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Install the bgutil PO-token yt-dlp plugin (real pip install)."""

    principal = _require_global_pv(request)
    result = await downloader_plugins_service.install_pot_plugin()
    if result.get("ok"):
        await audit_event(
            db,
            "private.pot_plugin_installed",
            actor=principal,
            detail={"already": bool(result.get("already"))},
            source="dashboard_private",
        )
        await db.commit()
    return result


@router.post(
    "/api/private/plugins/pot-provider",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_set_pot_provider(
    request: Request,
    payload: PvPotProviderUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Set (or clear) the bgutil provider URL/script used by the POT plugin."""

    principal = _require_global_pv(request)
    result = downloader_plugins_service.set_pot_provider(url=payload.url, script=payload.script)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message") or "ذخیرهٔ provider ناموفق بود.")
    await audit_event(
        db,
        "private.pot_provider_updated",
        actor=principal,
        detail={
            "url": downloader_plugins_service.pot_provider_url() or None,
            "script": downloader_plugins_service.pot_provider_script() or None,
        },
        source="dashboard_private",
    )
    await db.commit()
    return {
        "ok": True,
        "provider_url": downloader_plugins_service.pot_provider_url() or None,
        "provider_script": downloader_plugins_service.pot_provider_script() or None,
    }


@router.post(
    "/api/private/cookies/harvest",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_harvest_cookies(request: Request):
    """Open a browser so the operator can sign in to YouTube and save cookies."""

    _require_global_pv(request)
    result = downloader_plugins_service.start_harvest()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("message") or "برداشت کوکی ناموفق بود.")
    return result


@router.get(
    "/api/private/cookies/harvest",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_harvest_status(request: Request):
    _require_global_pv(request)
    return {"ok": True, "harvest": downloader_plugins_service.harvest_status()}


@router.post(
    "/api/private/plugins/pot-server/start",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_pot_server_start(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Start the bundled bgutil PO-token provider server (real Node process)."""

    principal = _require_global_pv(request)
    result = await downloader_plugins_service.start_pot_server()
    if result.get("ok"):
        await audit_event(
            db,
            "private.pot_server_started",
            actor=principal,
            detail={"already": bool(result.get("already")), "port": downloader_plugins_service.pot_server_port()},
            source="dashboard_private",
        )
        await db.commit()
    return {**result, "server": downloader_plugins_service.pot_server_status()}


@router.post(
    "/api/private/plugins/pot-server/stop",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_private_pot_server_stop(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Stop the managed bgutil PO-token provider server."""

    principal = _require_global_pv(request)
    result = downloader_plugins_service.stop_pot_server()
    await audit_event(
        db,
        "private.pot_server_stopped",
        actor=principal,
        detail={"running": bool(result.get("running"))},
        source="dashboard_private",
    )
    await db.commit()
    return {**result, "server": downloader_plugins_service.pot_server_status()}


# ---------------------------------------------------------------------------
# Subscription plans — per group (management) and per PV user (downloader/chat)
# ---------------------------------------------------------------------------


async def _subscriptions_overview(db: AsyncSession) -> Dict[str, Any]:
    """Catalog + per-subject plan assignment for the subscriptions page/API."""

    from sqlalchemy import func

    groups = (
        await db.execute(select(Group).order_by(Group.title.asc()))
    ).scalars().all()
    configs = (
        await db.execute(select(GroupConfig))
    ).scalars().all()
    plan_by_group: Dict[str, str] = {}
    sub_dates_by_group: Dict[str, Dict[str, Any]] = {}
    for cfg in configs:
        stored = getattr(cfg, "subscription_plan", None)
        if stored:
            plan_by_group[cfg.group_id] = str(stored)
        feat = getattr(cfg, "feature_settings", None) or {}
        if isinstance(feat, dict) and isinstance(feat.get("subscription"), dict):
            sub_dates_by_group[cfg.group_id] = dict(feat["subscription"])
    group_rows = []
    for g in groups:
        explicit = plan_by_group.get(g.id)
        code = subscriptions_service.normalize_group_plan(explicit)
        dates = sub_dates_by_group.get(g.id) or {}
        group_rows.append(
            {
                "id": g.id,
                "title": g.title,
                "telegram_id": g.telegram_id,
                "username": g.username,
                "type": g.type,
                "member_count": g.member_count,
                "is_active": bool(g.is_active),
                "plan": code,
                "plan_explicit": bool(explicit),
                "plan_title": subscriptions_service.GROUP_PLANS[code]["title_fa"],
                "subscription_start": dates.get("start_date") or "",
                "subscription_end": dates.get("end_date") or "",
            }
        )

    contacts = (
        await db.execute(
            select(PrivateChatContact).order_by(PrivateChatContact.created_at.desc())
        )
    ).scalars().all()
    usage: Dict[str, int] = {}
    try:
        start = subscriptions_service.month_start()
        rows = (
            await db.execute(
                select(PvDownloadItem.user_id, func.count(PvDownloadItem.id))
                .where(
                    PvDownloadItem.created_at >= start,
                    PvDownloadItem.status != "cancelled",
                )
                .group_by(PvDownloadItem.user_id)
            )
        ).all()
        usage = {str(uid): int(count or 0) for uid, count in rows}
    except Exception:  # pragma: no cover - defensive (schema not migrated)
        usage = {}
    token_spent_by_user: Dict[str, float] = {}
    try:
        spent_rows = (
            await db.execute(
                select(PvDownloadItem.user_id, func.sum(PvDownloadItem.token_cost))
                .where(
                    PvDownloadItem.created_at >= subscriptions_service.month_start(),
                    PvDownloadItem.tokens_charged == True,  # noqa: E712
                )
                .group_by(PvDownloadItem.user_id)
            )
        ).all()
        token_spent_by_user = {str(uid): float(total or 0) for uid, total in spent_rows}
    except Exception:  # pragma: no cover - defensive (schema not migrated)
        token_spent_by_user = {}
    contact_rows = []
    for c in contacts:
        code = subscriptions_service.normalize_pv_plan(getattr(c, "subscription_plan", None))
        limit = subscriptions_service.pv_monthly_limit(c)
        used = int(usage.get(str(c.user_id), 0))
        _token_balance = subscriptions_service.effective_token_balance(c)
        _token_spent = round(float(token_spent_by_user.get(str(c.user_id), 0.0)), 2)
        _token_total = (
            None
            if _token_balance is None
            else round(float(_token_balance) + _token_spent, 2)
        )
        # A per-user quota reset must be honoured here too (same as the PV page)
        # so the remaining-token figure never disagrees with enforcement.
        reset_at = subscriptions_service.download_quota_reset_at(c)
        if reset_at is not None:
            used = await subscriptions_service.pv_posts_used_this_month(
                db, c.user_id, since=reset_at
            )
        effective = subscriptions_service.effective_pv_monthly_limit(c)
        remaining = None if not effective else max(0, int(effective) - used)
        contact_rows.append(
            {
                "id": c.id,
                "user_id": c.user_id,
                "peer_id": c.peer_id,
                "full_name": " ".join(
                    part for part in [c.first_name, c.last_name] if part
                ).strip(),
                "first_name": c.first_name,
                "username": c.username,
                "enabled": bool(c.enabled),
                "blocked": bool(c.blocked),
                "plan": code,
                "plan_explicit": bool(getattr(c, "subscription_plan", None)),
                "plan_title": subscriptions_service.PV_PLANS[code]["title_fa"],
                "posts_used": used,
                "posts_limit": limit,
                "effective_limit": effective,
                "download_limit_override": getattr(c, "download_limit_override", None),
                "token_remaining": remaining,
                "token_balance": _token_balance,
                "token_grant": subscriptions_service.token_grant(c),
                "token_spent": _token_spent,
                "token_total": _token_total,
                "billing_mode": subscriptions_service.effective_billing_mode(c),
                "billing_mode_explicit": getattr(c, "billing_mode", None),
                "addons": subscriptions_service.effective_pv_addons(c),
                "addon_overrides": {
                    name: getattr(c, f"addon_{name}", None)
                    for name in subscriptions_service.PV_ADDONS
                },
            }
        )

    payload = subscriptions_service.catalog_payload()
    payload["groups"] = group_rows
    payload["contacts"] = contact_rows
    payload["group_count"] = len(group_rows)
    payload["contact_count"] = len(contact_rows)
    return payload


@router.get("/dashboard/subscriptions", response_class=HTMLResponse)
async def dashboard_subscriptions(request: Request, db: AsyncSession = Depends(get_db)):
    """Subscription page: assign a plan per group and per PV user."""

    principal = await optional_principal(request, db)
    if principal is None:
        return RedirectResponse("/dashboard", status_code=303)
    if not principal.can_manage_global:
        raise HTTPException(
            status_code=403,
            detail="مدیریت اشتراک‌ها فقط برای مدیر/مالک سامانه مجاز است.",
        )
    overview = await _subscriptions_overview(db)
    await db.commit()
    return templates.TemplateResponse(
        request,
        "subscriptions.html",
        {
            "title": "اشتراک‌ها — داشبورد هربی",
            "principal": principal,
            "overview": overview,
            "ollama_model": settings.OLLAMA_MODEL,
        },
    )


@router.get(
    "/api/subscriptions",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_subscriptions(request: Request, db: AsyncSession = Depends(get_db)):
    """Catalog + every group/user with its current plan and usage."""

    _require_global_pv(request)
    result = await _subscriptions_overview(db)
    await db.commit()
    return result


@router.post(
    "/api/subscriptions/groups",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_subscriptions_assign_groups(
    request: Request,
    payload: SubscriptionAssign,
    db: AsyncSession = Depends(get_db),
):
    """Assign a group plan to selected groups (or all groups when ids empty)."""

    principal = _require_global_pv(request)
    plan = str(payload.plan or "").strip().lower()
    if plan not in subscriptions_service.GROUP_PLANS:
        raise HTTPException(status_code=400, detail="پلن گروهی نامعتبر است.")
    groups = (await db.execute(select(Group))).scalars().all()
    if payload.ids:
        wanted = {str(i) for i in payload.ids}
        groups = [g for g in groups if g.id in wanted]
    changed = 0
    for group in groups:
        config = await _ensure_config(db, group)
        if getattr(config, "subscription_plan", None) != plan:
            config.subscription_plan = plan
            changed += 1
    await audit_event(
        db,
        "subscriptions.group_assigned",
        actor=principal,
        detail={"plan": plan, "targets": len(groups), "changed": changed},
        source="dashboard_subscriptions",
    )
    await db.commit()
    return {
        "ok": True,
        "plan": plan,
        "plan_title": subscriptions_service.GROUP_PLANS[plan]["title_fa"],
        "assigned": len(groups),
        "changed": changed,
        "message": f"پلن «{subscriptions_service.GROUP_PLANS[plan]['title_fa']}» برای {changed} گروه ثبت شد.",
    }


@router.post(
    "/api/subscriptions/groups/dates",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_subscriptions_group_dates(
    request: Request,
    payload: Dict[str, Any],
    db: AsyncSession = Depends(get_db),
):
    """Set subscription start/end dates for one group (stored in feature_settings)."""

    principal = _require_global_pv(request)
    group_id = str(payload.get("id") or "").strip()
    if not group_id:
        raise HTTPException(status_code=400, detail="شناسهٔ گروه لازم است.")
    group = await db.get(Group, group_id)
    if group is None:
        raise HTTPException(status_code=404, detail="گروه پیدا نشد.")
    config = await _ensure_config(db, group)
    feat = dict(getattr(config, "feature_settings", None) or {})
    sub = dict(feat.get("subscription") or {}) if isinstance(feat.get("subscription"), dict) else {}
    if "start_date" in payload:
        sub["start_date"] = str(payload.get("start_date") or "").strip()[:10]
    if "end_date" in payload:
        sub["end_date"] = str(payload.get("end_date") or "").strip()[:10]
    feat["subscription"] = sub
    config.feature_settings = feat
    from sqlalchemy.orm.attributes import flag_modified

    flag_modified(config, "feature_settings")
    await audit_event(
        db,
        "subscriptions.group_dates",
        actor=principal,
        detail={"group_id": group_id, **sub},
        source="dashboard_subscriptions",
    )
    await db.commit()
    return {"ok": True, "id": group_id, "subscription_start": sub.get("start_date") or "", "subscription_end": sub.get("end_date") or ""}


@router.post(
    "/api/subscriptions/pv",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_subscriptions_assign_pv(
    request: Request,
    payload: SubscriptionAssign,
    db: AsyncSession = Depends(get_db),
):
    """Assign a PV plan to selected users (or all users when ids empty)."""

    principal = _require_global_pv(request)
    plan = str(payload.plan or "").strip().lower()
    if plan not in subscriptions_service.PV_PLANS:
        raise HTTPException(status_code=400, detail="پلن پیوی نامعتبر است.")
    contacts = (
        await db.execute(select(PrivateChatContact))
    ).scalars().all()
    if payload.ids:
        wanted = {str(i) for i in payload.ids}
        contacts = [c for c in contacts if c.id in wanted or str(c.user_id) in wanted]
    changed = 0
    for contact in contacts:
        if getattr(contact, "subscription_plan", None) != plan:
            contact.subscription_plan = plan
            changed += 1
    await audit_event(
        db,
        "subscriptions.pv_assigned",
        actor=principal,
        detail={"plan": plan, "targets": len(contacts), "changed": changed},
        source="dashboard_subscriptions",
    )
    await db.commit()
    return {
        "ok": True,
        "plan": plan,
        "plan_title": subscriptions_service.PV_PLANS[plan]["title_fa"],
        "assigned": len(contacts),
        "changed": changed,
        "message": f"پلن «{subscriptions_service.PV_PLANS[plan]['title_fa']}» برای {changed} کاربر پیوی ثبت شد.",
    }


@router.post(
    "/api/subscriptions/pv/addons",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_subscriptions_pv_addons(
    request: Request,
    payload: PvAddonUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Grant/revoke per-user downloader add-ons + set the usage mode (Section 2).

    The four features detached from the downloader core (topic search, posting
    to a repository, caption creation and posting to a specific repository target)
    are stored per user; an admin can enable/disable each one after a fee without
    changing the whole plan.  ``billing_mode`` picks the pay model (``plan`` =
    ready presets/subscription, ``tokens`` = buy tokens).  Nothing else changes.
    """

    principal = _require_global_pv(request)
    contacts = (await db.execute(select(PrivateChatContact))).scalars().all()
    if payload.ids:
        wanted = {str(i) for i in payload.ids}
        contacts = [c for c in contacts if c.id in wanted or str(c.user_id) in wanted]
    addons = payload.addons or {}
    billing = payload.billing_mode
    changed = 0
    for contact in contacts:
        result = await private_chat_service.set_contact_addons(
            db,
            contact.id,
            addons=addons,
            billing_mode=billing,
            commit=False,
        )
        if result.get("ok"):
            changed += 1
    await audit_event(
        db,
        "subscriptions.pv_addons_updated",
        actor=principal,
        detail={
            "targets": len(contacts),
            "changed": changed,
            "addons": {k: v for k, v in addons.items()},
            "billing_mode": billing,
        },
        source="dashboard_subscriptions",
    )
    await db.commit()
    return {
        "ok": True,
        "assigned": len(contacts),
        "changed": changed,
        "message": f"تنظیمات افزودنی/حالت مصرف برای {changed} کاربر پیوی ثبت شد.",
    }


@router.get(
    "/api/subscriptions/pricing",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_subscriptions_pricing(request: Request, db: AsyncSession = Depends(get_db)):
    """The current admin-editable rates (tokens per quality, add-on prices)."""

    _require_global_pv(request)
    row = await subscriptions_service.load_pricing(db)
    payload = subscriptions_service.pricing_payload()
    payload["addon_prices"] = getattr(row, "addon_prices", {}) or {}
    payload["default_billing_mode"] = getattr(row, "default_billing_mode", "plan")
    payload["updated_by"] = getattr(row, "updated_by", None)
    await db.commit()
    return payload


@router.post(
    "/api/subscriptions/pricing",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_subscriptions_pricing_update(
    request: Request,
    payload: SubscriptionPricingUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Persist admin-edited rates so the bot charges exactly what is shown.

    Every rate the downloader uses (e.g. "each 1080 short costs 3 tokens") is
    editable here.  Prices are validated/normalised by the service and applied
    to the live in-memory pricing immediately.
    """

    principal = _require_global_pv(request)
    row = await subscriptions_service.update_pricing(
        db,
        token_prices=payload.token_prices,
        addon_prices=payload.addon_prices,
        default_billing_mode=payload.default_billing_mode,
        actor=principal,
    )
    await audit_event(
        db,
        "subscriptions.pricing_updated",
        actor=principal,
        detail={
            "token_prices": payload.token_prices is not None,
            "addon_prices": payload.addon_prices is not None,
            "default_billing_mode": payload.default_billing_mode,
        },
        source="dashboard_subscriptions",
    )
    await db.commit()
    result = subscriptions_service.pricing_payload()
    result["addon_prices"] = getattr(row, "addon_prices", {}) or {}
    result["default_billing_mode"] = getattr(row, "default_billing_mode", "plan")
    result["updated_by"] = getattr(row, "updated_by", None)
    result["message"] = "نرخ‌ها به‌روزرسانی شد."
    return result


# ---------------------------------------------------------------------------
# «ادمین پست» (post-admin) — Section 5/6
# ---------------------------------------------------------------------------


async def _post_admin_overview(db: AsyncSession) -> Dict[str, Any]:
    """Everything the «ادمین پست» tab/subscriptions section needs (real data)."""

    settings_row = await post_admin_service.get_settings_row(db)
    await db.commit()
    sources = await post_admin_service.list_sources(db)
    requests = await post_admin_service.list_requests(db)

    contacts = (
        await db.execute(
            select(PrivateChatContact).order_by(PrivateChatContact.created_at.desc())
        )
    ).scalars().all()

    users: List[Dict[str, Any]] = []
    for contact in contacts:
        if not post_admin_service.is_post_admin_enabled(contact):
            continue
        used = await post_admin_service.posts_used_this_month(db, contact.user_id)
        users.append(
            {
                "id": contact.id,
                "user_id": contact.user_id,
                "peer_id": contact.peer_id,
                "full_name": " ".join(
                    part for part in [contact.first_name, contact.last_name] if part
                ).strip(),
                "username": contact.username,
                "blocked": bool(contact.blocked),
                "token_balance": subscriptions_service.effective_token_balance(contact),
                "post_admin": post_admin_service.view_payload(
                    settings_row, contact, used=used
                ),
            }
        )
    await db.commit()

    return {
        "settings": post_admin_service.settings_payload(settings_row),
        "sources": [post_admin_service.source_dict(row) for row in sources],
        "requests": [
            post_admin_service.request_dict(row, include_entries=True)
            for row in requests
        ],
        "users": users,
        "telegram": telegram_source_service.telegram_status(),
        "target_kinds": [
            {"key": key, "label": label}
            for key, label in post_admin_service.TARGET_KINDS
        ],
        "schedule_modes": [
            {"key": key, "label": label}
            for key, label in post_admin_service.SCHEDULE_MODES
        ],
        "options": post_admin_service.DEFAULT_OPTIONS,
        "counts": {
            "sources": len(sources),
            "requests": len(requests),
            "active": sum(1 for row in requests if row.active),
            "users": len(users),
        },
    }


@router.get("/dashboard/post-admin", response_class=HTMLResponse)
async def dashboard_post_admin(request: Request, db: AsyncSession = Depends(get_db)):
    """Dedicated «ادمین پست» tab: sources, requests and per-user plans."""

    principal = await optional_principal(request, db)
    if principal is None:
        return RedirectResponse("/dashboard", status_code=303)
    if not principal.can_manage_global:
        raise HTTPException(
            status_code=403,
            detail="تب ادمین پست فقط برای مدیر/مالک سامانه مجاز است.",
        )
    overview = await _post_admin_overview(db)
    return templates.TemplateResponse(
        request,
        "post_admin.html",
        {
            "title": "ادمین پست — داشبورد هربی",
            "principal": principal,
            "overview": overview,
            "ollama_model": settings.OLLAMA_MODEL,
        },
    )


@router.get(
    "/api/post-admin",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_post_admin_overview(request: Request, db: AsyncSession = Depends(get_db)):
    """Live overview for the «ادمین پست» tab and its subscriptions section."""

    _require_global_pv(request)
    return await _post_admin_overview(db)


@router.post(
    "/api/post-admin/settings",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_post_admin_settings(
    request: Request,
    payload: PostAdminSettingsUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Update the master switches and the editable post-admin volumes/rates."""

    principal = _require_global_pv(request)
    row = await post_admin_service.update_settings(
        db,
        enabled=payload.enabled,
        telegram_enabled=payload.telegram_enabled,
        volumes=payload.volumes,
        prices=payload.prices,
        note=payload.note,
        actor=getattr(principal, "username", None) or getattr(principal, "id", None),
    )
    await audit_event(
        db,
        "post_admin.settings_updated",
        actor=principal,
        detail={
            "enabled": payload.enabled,
            "telegram_enabled": payload.telegram_enabled,
            "volumes": payload.volumes is not None,
            "prices": payload.prices is not None,
        },
        source="dashboard_post_admin",
    )
    await db.commit()
    return {"ok": True, "settings": post_admin_service.settings_payload(row)}


@router.post(
    "/api/post-admin/sources",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_post_admin_source_create(
    request: Request,
    payload: PostAdminSourceCreate,
    db: AsyncSession = Depends(get_db),
):
    """Save a source channel (Telegram/Eitaa) to copy posts from."""

    principal = _require_global_pv(request)
    row = await post_admin_service.create_source(
        db,
        name=payload.name,
        link=payload.link,
        platform=payload.platform,
        owner_user_id=payload.owner_user_id,
        contact_id=payload.contact_id,
        note=payload.note,
        actor=getattr(principal, "username", None) or getattr(principal, "id", None),
    )
    await audit_event(
        db,
        "post_admin.source_created",
        actor=principal,
        detail={"id": row.id, "platform": row.platform},
        source="dashboard_post_admin",
    )
    await db.commit()
    return {"ok": True, "source": post_admin_service.source_dict(row)}


@router.post(
    "/api/post-admin/sources/{source_id}/join",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_post_admin_source_join(
    request: Request, source_id: str, db: AsyncSession = Depends(get_db)
):
    """Join a source via its platform client (honest result, never faked)."""

    principal = _require_global_pv(request)
    row = await db.get(PostAdminSource, source_id)
    if row is None:
        raise HTTPException(status_code=404, detail="منبع یافت نشد.")
    result = await post_admin_service.join_source(db, row)
    await audit_event(
        db,
        "post_admin.source_join",
        actor=principal,
        status="success" if result.get("ok") else "failed",
        detail={"id": source_id, "platform": row.platform},
        source="dashboard_post_admin",
    )
    await db.commit()
    return {"ok": bool(result.get("ok")), "result": result,
            "source": post_admin_service.source_dict(row)}


@router.delete(
    "/api/post-admin/sources/{source_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_post_admin_source_delete(
    request: Request, source_id: str, db: AsyncSession = Depends(get_db)
):
    principal = _require_global_pv(request)
    removed = await post_admin_service.delete_source(db, source_id)
    if not removed:
        raise HTTPException(status_code=404, detail="منبع یافت نشد.")
    await audit_event(
        db, "post_admin.source_deleted", actor=principal,
        detail={"id": source_id}, source="dashboard_post_admin",
    )
    await db.commit()
    return {"ok": True}


@router.post(
    "/api/post-admin/requests",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_post_admin_request_create(
    request: Request,
    payload: PostAdminRequestCreate,
    db: AsyncSession = Depends(get_db),
):
    """Create a post-admin job for a user with its saved answers."""

    principal = _require_global_pv(request)
    row = await post_admin_service.create_request(
        db,
        user_id=payload.user_id,
        contact_id=payload.contact_id,
        peer_id=payload.peer_id,
        title=payload.title,
        source_ref=payload.source_ref,
        source_id=payload.source_id,
        target_kind=payload.target_kind,
        target_peer_id=payload.target_peer_id,
        schedule={
            "schedule_mode": payload.schedule_mode,
            "interval_minutes": payload.interval_minutes,
            "posts_per_run": payload.posts_per_run,
            "run_hour": payload.run_hour,
            "run_minute": payload.run_minute,
        },
        options=payload.options,
        actor=getattr(principal, "username", None) or getattr(principal, "id", None),
    )
    if payload.target_title:
        row.target_title = payload.target_title[:300]
        await db.commit()
        await db.refresh(row)
    await audit_event(
        db, "post_admin.request_created", actor=principal,
        detail={"id": row.id, "user_id": row.user_id}, source="dashboard_post_admin",
    )
    await db.commit()
    return {"ok": True, "request": post_admin_service.request_dict(row, include_entries=True)}


@router.patch(
    "/api/post-admin/requests/{request_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_post_admin_request_update(
    request: Request,
    request_id: str,
    payload: PostAdminRequestUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Partial edit of a saved job (answers, target, schedule)."""

    principal = _require_global_pv(request)
    updates = payload.model_dump(exclude_unset=True)
    try:
        row = await post_admin_service.update_request(db, request_id, updates)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    await audit_event(
        db, "post_admin.request_updated", actor=principal,
        detail={"id": request_id, "fields": sorted(updates)}, source="dashboard_post_admin",
    )
    await db.commit()
    return {"ok": True, "request": post_admin_service.request_dict(row, include_entries=True)}


@router.post(
    "/api/post-admin/requests/{request_id}/activate",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_post_admin_request_activate(
    request: Request,
    request_id: str,
    db: AsyncSession = Depends(get_db),
    active: bool = True,
):
    """Start/stop the always-connected copy loop for one job."""

    principal = _require_global_pv(request)
    try:
        row = await post_admin_service.set_active(db, request_id, active)
    except ValueError as exc:
        detail = str(exc)
        status = 404 if "یافت نشد" in detail else 400
        raise HTTPException(status_code=status, detail=detail)
    await audit_event(
        db, "post_admin.request_activate", actor=principal,
        detail={"id": request_id, "active": active}, source="dashboard_post_admin",
    )
    await db.commit()
    return {"ok": True, "request": post_admin_service.request_dict(row, include_entries=True)}


@router.post(
    "/api/post-admin/requests/{request_id}/run",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_post_admin_request_run(
    request: Request, request_id: str, db: AsyncSession = Depends(get_db)
):
    """Run a job now (real fetch/copy; delivery stays pending until confirmed)."""

    principal = _require_global_pv(request)
    row = await db.get(PostAdminRequest, request_id)
    if row is None:
        raise HTTPException(status_code=404, detail="درخواست یافت نشد.")
    result = await post_admin_service.run_request(db, row)
    await audit_event(
        db, "post_admin.request_run", actor=principal,
        status="success" if result.get("ok") else "failed",
        detail={"id": request_id, "sent": result.get("sent"), "failed": result.get("failed")},
        source="dashboard_post_admin",
    )
    await db.commit()
    return {"ok": bool(result.get("ok")), "result": result,
            "request": post_admin_service.request_dict(row, include_entries=True)}


@router.delete(
    "/api/post-admin/requests/{request_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_post_admin_request_delete(
    request: Request, request_id: str, db: AsyncSession = Depends(get_db)
):
    principal = _require_global_pv(request)
    row = await db.get(PostAdminRequest, request_id)
    if row is None:
        raise HTTPException(status_code=404, detail="درخواست یافت نشد.")
    await db.delete(row)
    await audit_event(
        db, "post_admin.request_deleted", actor=principal,
        detail={"id": request_id}, source="dashboard_post_admin",
    )
    await db.commit()
    return {"ok": True}


@router.post(
    "/api/subscriptions/post-admin",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_subscriptions_post_admin_assign(
    request: Request,
    payload: PostAdminPlanAssign,
    db: AsyncSession = Depends(get_db),
):
    """Enable/disable «ادمین پست» for PV users and assign a plan tier.

    ``plan`` empty (or ``off``/``none``) disables post-admin for the selected
    users (sets ``post_admin_plan`` NULL); otherwise it must be bronze/silver/
    gold.
    """

    principal = _require_global_pv(request)
    plan_raw = str(payload.plan or "").strip().lower()
    disable = plan_raw in ("", "off", "none", "disable", "خاموش")
    plan = None if disable else post_admin_service.normalize_post_plan(plan_raw)
    if not disable and plan is None:
        raise HTTPException(status_code=400, detail="پلن ادمین پست نامعتبر است.")

    if payload.ids:
        stmt = select(PrivateChatContact).where(PrivateChatContact.id.in_(payload.ids))
    else:
        stmt = select(PrivateChatContact)
    contacts = (await db.execute(stmt)).scalars().all()
    changed = 0
    for contact in contacts:
        contact.post_admin_plan = plan
        changed += 1
    await audit_event(
        db, "subscriptions.post_admin_assigned", actor=principal,
        detail={"plan": plan or "off", "targets": len(contacts), "changed": changed},
        source="dashboard_subscriptions",
    )
    await db.commit()
    return {
        "ok": True,
        "plan": plan,
        "changed": changed,
        "message": (
            f"«ادمین پست» برای {changed} کاربر خاموش شد."
            if disable
            else f"پلن ادمین پست «{post_admin_service.POST_PLANS[plan]['title_fa']}» برای {changed} کاربر ثبت شد."
        ),
    }


# ---------------------------------------------------------------------------
# Part 10 dashboard sections A-J (real DB-backed APIs, no secrets returned)
# ---------------------------------------------------------------------------


def _iso_dt(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def _parse_dt_param(value: Optional[str]) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("/", "-").replace("Z", "+00:00"))
    except ValueError:
        try:
            from datetime import date as _date

            d = _date.fromisoformat(raw)
            parsed = datetime(d.year, d.month, d.day)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


async def _group_and_config(
    db: AsyncSession, group_id: str
) -> tuple[Group, GroupConfig]:
    group = await db.get(Group, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="Group not found")
    config = await _ensure_config(db, group)
    return group, config


def _feature_allowed_keys(section: str) -> set[str]:
    from app.bot.services.feature_settings import DEFAULTS

    return set(DEFAULTS.get(section, {}).keys())


# --- A. General system status ---------------------------------------------


@router.get(
    "/api/system/status",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_system_status(request: Request, db: AsyncSession = Depends(get_db)):
    from app.core.capabilities import capabilities_snapshot

    db_ok = True
    db_error = None
    counts: Dict[str, int] = {}
    try:
        await db.execute(text("SELECT 1"))
        for label, model in (
            ("groups", Group),
            ("group_configs", GroupConfig),
            ("members", Member),
            ("message_stats", MessageStat),
            ("activity_logs", ActivityLog),
            ("error_logs", ErrorLog),
        ):
            counts[label] = int(
                (await db.execute(select(func.count()).select_from(model))).scalar()
                or 0
            )
    except Exception as exc:  # pragma: no cover - safe DB error reporting
        db_ok = False
        db_error = type(exc).__name__

    recent_errors = list(
        (
            await db.execute(
                select(ErrorLog).order_by(ErrorLog.created_at.desc()).limit(5)
            )
        )
        .scalars()
        .all()
    ) if db_ok else []

    bridge_state = bridge_service.read_bridge_state()
    snap = capabilities_snapshot()

    # Honest per-group bridge connection summary for the dashboard home page:
    # the bridge state file is shared by every group, while each group only
    # counts as connected once it has a real dialog binding in the bridge map.
    principal = getattr(request.state, "principal", None)
    bridge_overview = bridge_service.bridge_status_for_group("__overview__")
    bridge_groups: List[Dict[str, Any]] = []
    if db_ok:
        all_groups = list(
            (await db.execute(select(Group).order_by(Group.created_at.desc()))).scalars().all()
        )
        for group in all_groups:
            if principal is not None and not principal.can_access_group(group.id):
                continue
            status = bridge_service.bridge_status_for_group(group.id)
            binding = status.get("binding") or None
            bound_dialog = status.get("bound_dialog") or None
            bridge_groups.append(
                {
                    "group_id": str(group.id),
                    "title": group.title,
                    "bot_is_admin": bool(group.bot_is_admin),
                    "running": bool(status.get("running")),
                    "status": status.get("status"),
                    "status_label": status.get("status_label"),
                    "logged_in": bool(status.get("logged_in")),
                    "binding": binding,
                    "bound_title": (binding or {}).get("title")
                    or (bound_dialog or {}).get("title"),
                    "group": status.get("group") or {},
                }
            )
    return {
        "bridge": {
            "running": bool(bridge_overview.get("running")),
            "status": bridge_overview.get("status"),
            "status_label": bridge_overview.get("status_label"),
            "message": bridge_overview.get("message"),
            "self": bridge_overview.get("self"),
            "logged_in": bool(bridge_overview.get("logged_in")),
            "mode": bridge_overview.get("mode"),
            "outbox": bridge_service.outbox_counts(),
            "groups": bridge_groups,
        },
        "service": {
            "name": "herby",
            "status": "ok" if db_ok else "degraded",
            "version": str(getattr(settings, "APP_VERSION", None) or "2.1.0"),
            "runtime": {
                "python": sys.version.split()[0],
                "platform": py_platform.platform(),
                "pid": __import__("os").getpid(),
                "deployment_mode": str(getattr(settings, "DEPLOYMENT_MODE", "local")),
                "messaging_platform": str(settings.MESSAGING_PLATFORM),
            },
        },
        "database": {
            "ok": db_ok,
            "error": db_error,
            "dialect": db.bind.dialect.name if db.bind is not None else None,
            "counts": counts,
        },
        "scheduler": {
            "enabled": bool(settings.SCHEDULER_ENABLED),
            "interval_seconds": float(settings.SCHEDULER_INTERVAL_SECONDS),
        },
        "platforms": {
            "configured": str(settings.MESSAGING_PLATFORM),
            "eitaa_bridge_status": bridge_state.get("status") or "unknown",
            "telegram": "unsupported_503_stub",
        },
        "providers": {
            "total": len(snap.get("providers") or []),
            "configured": len(
                [p for p in (snap.get("providers") or []) if p.get("configured")]
            ),
            "details_endpoint": "/api/platforms/status",
        },
        "recent_errors": [
            {
                "id": row.id,
                "group_id": row.group_id,
                "source": row.source,
                "message": scrub_text(row.message, limit=300),
                "resolved": bool(row.resolved),
                "created_at": _iso_dt(row.created_at),
            }
            for row in recent_errors
        ],
    }


# --- B. Platform status / capabilities / honest tests ---------------------


@router.get(
    "/api/platforms/status",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_platforms_status(db: AsyncSession = Depends(get_db)):
    from app.core.capabilities import capabilities_snapshot

    snap = capabilities_snapshot()
    groups = list((await db.execute(select(Group))).scalars().all())
    bridge_groups = []
    for group in groups:
        status = bridge_service.bridge_status_for_group(group.id)
        bridge_groups.append(
            {
                "group_id": group.id,
                "title": group.title,
                "running": bool(status.get("running")),
                "status": status.get("status"),
                "binding": status.get("binding"),
                "self": status.get("self"),
            }
        )
    return {
        **snap,
        "bridge": {
            "state": bridge_service.read_bridge_state(),
            "outbox": bridge_service.outbox_counts(),
            "groups": bridge_groups,
        },
        "telegram": {
            "functional": False,
            "endpoint": "/api/v1/webhook/telegram",
            "http_status": 503,
            "message": (
                "تلگرام در این استقرار فقط یک استاب 503 است و ربات/دریافت واقعی ندارد؛ "
                "هیچ قابلیتی برای آن جعل نمی‌شود."
            ),
        },
    }


@router.post(
    "/api/platforms/{platform_name}/test",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_platform_test(
    platform_name: str,
    payload: Optional[PlatformTestRequest] = None,
    db: AsyncSession = Depends(get_db),
):
    name = str(platform_name or "").strip().casefold()
    if name == "telegram":
        return {
            "platform": "telegram",
            "ok": False,
            "supported": False,
            "live_verified": False,
            "status": "unsupported",
            "message": "webhook تلگرام در این نسخه 503 و غیرفعال است؛ اتصال واقعی وجود ندارد.",
        }
    if name != "eitaa":
        raise HTTPException(status_code=404, detail="Platform not found")

    state = bridge_service.read_bridge_state()
    outbox = bridge_service.outbox_counts()
    group_id = payload.group_id if payload else None
    if group_id:
        group = await db.get(Group, group_id)
        if not group:
            raise HTTPException(status_code=404, detail="Group not found")
    else:
        group = None
    binding = bridge_service.read_bridge_map().get(str(group_id)) if group_id else None
    running = bool(state.get("running"))
    script_exists = bridge_service.bridge_script_path().exists()
    profile_exists = bridge_service.bridge_profile_dir().exists()
    ok = bool(running and script_exists and profile_exists)
    return {
        "platform": "eitaa",
        "ok": ok,
        "supported": True,
        "live_verified": False,
        "status": "bridge_running" if running else "bridge_not_running",
        "bridge_script_exists": script_exists,
        "profile_exists": profile_exists,
        "binding": binding,
        "outbox": outbox,
        "message": (
            "پل ایتا وب در حال اجراست و فایل‌های آن موجودند؛ این تست ساختاری است و "
            "ارسال/تحویل زنده را تأیید نمی‌کند. نتیجه واقعی فقط از outbox results می‌آید."
            if ok
            else "پل ایتا وب در حال اجرا نیست یا فایل/پروفایل آن موجود نیست؛ برای تست واقعی "
            "پل را از صفحه گروه با حساب ایتا شروع کنید."
        ),
    }


@router.get(
    "/api/logs",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_system_logs(
    request: Request,
    platform: Optional[str] = None,
    group_id: Optional[str] = None,
    feature: Optional[str] = None,
    status: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    from app.core.operations import sanitize_detail

    principal: Principal = request.state.principal
    stmt = select(ActivityLog).order_by(ActivityLog.created_at.desc()).limit(limit)
    if group_id:
        if not principal.can_access_group(group_id):
            raise HTTPException(status_code=403, detail="دسترسی شما به این گروه محدود شده است.")
        stmt = stmt.where(ActivityLog.group_id == group_id)
    if not principal.has_role("admin"):
        allowed = principal.group_ids or set()
        if not allowed:
            return {"logs": [], "count": 0}
        stmt = stmt.where(ActivityLog.group_id.in_(allowed))
    if platform:
        stmt = stmt.where(ActivityLog.platform == platform)
    if feature:
        stmt = stmt.where(ActivityLog.feature == feature)
    if status:
        stmt = stmt.where(ActivityLog.status == status)
    start_dt = _parse_dt_param(start)
    end_dt = _parse_dt_param(end)
    if start_dt:
        stmt = stmt.where(ActivityLog.created_at >= start_dt)
    if end_dt:
        stmt = stmt.where(ActivityLog.created_at <= end_dt)
    rows = list((await db.execute(stmt)).scalars().all())
    return {
        "logs": [
            {
                "id": row.id,
                "group_id": row.group_id,
                "user_id": row.user_id,
                "platform": row.platform,
                "feature": row.feature,
                "action": row.action,
                "operation": row.operation,
                "status": row.status,
                "source": row.source,
                "provider": row.provider,
                "correlation_id": row.correlation_id,
                "duration_ms": row.duration_ms,
                "error_code": row.error_code,
                "detail": sanitize_detail(row.detail or {}),
                "created_at": _iso_dt(row.created_at),
            }
            for row in rows
        ],
        "count": len(rows),
    }


@router.post(
    "/api/logs/cleanup",
    dependencies=[Depends(verify_dashboard_secret), Depends(require_owner)],
)
async def api_logs_cleanup(db: AsyncSession = Depends(get_db)):
    from app.bot.services.scheduler import cleanup_retention

    stats = await cleanup_retention(db)
    await db.commit()
    return {"ok": True, "removed": stats}


# --- Feature settings (shared by dashboard sections D/F/G/H/I) ------------


@router.get(
    "/api/groups/{group_id}/features",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_get_features(group_id: str, db: AsyncSession = Depends(get_db)):
    from app.bot.services.feature_settings import all_feature_settings

    _group, config = await _group_and_config(db, group_id)
    return {"features": all_feature_settings(config)}


@router.get(
    "/api/groups/{group_id}/features/{section}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_get_feature_section(
    group_id: str, section: str, db: AsyncSession = Depends(get_db)
):
    from app.bot.services.feature_settings import DEFAULTS, get_feature_settings

    if section not in DEFAULTS:
        raise HTTPException(status_code=404, detail="Feature section not found")
    _group, config = await _group_and_config(db, group_id)
    return {"section": section, "settings": get_feature_settings(config, section)}


@router.patch(
    "/api/groups/{group_id}/features/{section}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_update_feature_section(
    group_id: str,
    section: str,
    payload: FeatureSettingsUpdate,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services.feature_settings import DEFAULTS, update_feature_settings

    if section not in DEFAULTS:
        raise HTTPException(status_code=404, detail="Feature section not found")
    group, config = await _group_and_config(db, group_id)
    raw = dict(payload.updates or {})
    allowed = _feature_allowed_keys(section)
    unknown = sorted(set(raw.keys()) - allowed)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail="تنظیم ناشناخته برای این بخش: " + ", ".join(unknown),
        )
    updates = {key: value for key, value in raw.items() if key in allowed}

    if section == "security":
        from app.bot.services import security as security_service

        result = await security_service.update_security_settings(
            db, group, config, updates, commit=False
        )
    elif section == "memory":
        from app.bot.services import memory as memory_service

        result = await memory_service.update_memory_settings(
            db, group, config, updates, commit=False
        )
    elif section == "media":
        from app.bot.services import media as media_service

        result = await media_service.update_media_settings(
            db, group, config, updates, commit=False
        )
    elif section == "entertainment":
        from app.bot.services import entertainment as ent_service

        result = await ent_service.update_entertainment_settings(
            db, group, config, updates, commit=False
        )
    elif section in {"search", "news", "weather"}:
        from app.bot.services import web_services

        result = web_services.update_web_settings(config, section, updates)
    elif section == "translation":
        from app.bot.services import translate_service

        try:
            result = await translate_service.update_translation_settings(
                db, group, config, updates, commit=False
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    elif section == "economy":
        from app.bot.services import economy as economy_service

        result = await economy_service.update_economy_settings(
            db, group, config, updates, commit=False
        )
    elif section == "analytics":
        clean: Dict[str, Any] = {}
        if "timezone" in updates:
            try:
                from zoneinfo import ZoneInfo

                ZoneInfo(str(updates["timezone"]))
            except Exception:
                raise HTTPException(status_code=400, detail="منطقه زمانی نامعتبر است.")
            clean["timezone"] = str(updates["timezone"])
        if "default_range" in updates:
            value = str(updates["default_range"])
            if value not in {"24h", "today", "week", "month", "year"}:
                raise HTTPException(status_code=400, detail="بازه پیش‌فرض نامعتبر است.")
            clean["default_range"] = value
        result = update_feature_settings(config, "analytics", clean)
    elif section == "calendar":
        clean = {}
        if "timezone" in updates:
            try:
                from zoneinfo import ZoneInfo

                ZoneInfo(str(updates["timezone"]))
            except Exception:
                raise HTTPException(status_code=400, detail="منطقه زمانی نامعتبر است.")
            clean["timezone"] = str(updates["timezone"])
        if "enabled" in updates:
            clean["enabled"] = bool(updates["enabled"])
        result = update_feature_settings(config, "calendar", clean)
    elif section == "personality":
        from app.bot.services.personality import clean_personality_update

        result = update_feature_settings(
            config, "personality", clean_personality_update(updates)
        )
    elif section == "triggers":
        from app.bot.services.triggers import clean_triggers_update

        result = update_feature_settings(
            config, "triggers", clean_triggers_update(updates)
        )
    else:
        result = update_feature_settings(config, section, updates)

    await db.commit()
    await db.refresh(config)
    from app.bot.services.feature_settings import get_feature_settings

    return {"ok": True, "section": section, "settings": get_feature_settings(config, section), "updated": result}


# --- C. Group management: members/permissions/moderation ------------------


@router.get(
    "/api/groups/{group_id}/management",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_management(group_id: str, db: AsyncSession = Depends(get_db)):
    from app.bot.services.feature_settings import get_feature_settings
    from app.models.features import ScheduledAction

    group, config = await _group_and_config(db, group_id)
    members = list(
        (await db.execute(select(Member).where(Member.group_id == group.id))).scalars().all()
    )
    bans = list(
        (
            await db.execute(
                select(Ban).where(Ban.group_id == group.id, Ban.unbanned_at.is_(None))
            )
        )
        .scalars()
        .all()
    )
    restrictions = list(
        (
            await db.execute(
                select(Restriction).where(
                    Restriction.group_id == group.id,
                    Restriction.lifted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    schedules = list(
        (
            await db.execute(
                select(ScheduledAction)
                .where(ScheduledAction.group_id == group.id)
                .order_by(ScheduledAction.run_at.asc())
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    logs = list(
        (
            await db.execute(
                select(ModerationLog)
                .where(ModerationLog.group_id == group.id)
                .order_by(ModerationLog.created_at.desc())
                .limit(30)
            )
        )
        .scalars()
        .all()
    )
    locks = dict(config.locks or {})
    return {
        "group": {
            "id": group.id,
            "title": group.title,
            "telegram_id": group.telegram_id,
            "member_count": group.member_count,
            "bot_is_admin": bool(group.bot_is_admin),
            "is_active": bool(group.is_active),
        },
        "locks": {
            "state": locks,
            "profile": group_profile_from_locks(locks),
            "definitions": [
                {"key": item["key"], "label": item["label"], "emoji": item["emoji"]}
                for item in LOCK_DEFINITIONS
            ],
            "keys": list(LOCK_KEYS),
        },
        "members": {
            "total": len(members),
            "active": len([m for m in members if (m.status or "member") not in {"left", "banned"}]),
            "banned": len([m for m in members if (m.status or "") == "banned"]),
            "restricted": len([m for m in members if bool(m.is_restricted)]),
        },
        "bans": [
            {
                "id": row.id,
                "user_id": row.user_id,
                "banned_by": row.banned_by,
                "reason": row.reason,
                "banned_at": _iso_dt(row.banned_at),
            }
            for row in bans
        ],
        "restrictions": [
            {
                "id": row.id,
                "user_id": row.user_id,
                "type": row.restriction_type,
                "until_date": _iso_dt(row.until_date),
                "reason": row.reason,
            }
            for row in restrictions
        ],
        "schedules": [
            {
                "id": row.id,
                "action": row.action,
                "run_at": _iso_dt(row.run_at),
                "timezone": row.timezone,
                "status": row.status,
                "recurrence": row.recurrence,
                "payload": row.payload or {},
            }
            for row in schedules
        ],
        "moderation_history": [
            {
                "id": row.id,
                "actor_user_id": row.actor_user_id,
                "target_user_id": row.target_user_id,
                "target_message_id": row.target_message_id,
                "action": row.action,
                "reason": row.reason,
                "duration_minutes": row.duration_minutes,
                "status": row.status,
                "result": row.result or {},
                "created_at": _iso_dt(row.created_at),
            }
            for row in logs
        ],
        "mute_settings": {
            "action": "mute",
            "default_minutes": int(
                (get_feature_settings(config, "security") or {}).get("mute_minutes") or 60
            ),
        },
    }


@router.get(
    "/api/groups/{group_id}/members",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_members(
    group_id: str,
    query: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    group, _config = await _group_and_config(db, group_id)
    stmt = (
        select(Member)
        .where(Member.group_id == group.id)
        .order_by(Member.last_seen_at.desc().nullslast())
        .limit(limit)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    needle = str(query or "").strip().casefold()
    if needle:
        rows = [
            row
            for row in rows
            if needle
            in " ".join(
                filter(
                    None,
                    [
                        row.first_name,
                        row.last_name,
                        row.username,
                        str(row.user_id),
                    ],
                )
            ).casefold()
        ]
    return {
        "members": [
            {
                "id": row.id,
                "user_id": row.user_id,
                "username": row.username,
                "first_name": row.first_name,
                "last_name": row.last_name,
                "display": " ".join(filter(None, [row.first_name, row.last_name])).strip()
                or (f"@{row.username}" if row.username else str(row.user_id)),
                "status": row.status,
                "is_admin": bool(row.is_telegram_admin),
                "herby_role": row.herby_role,
                "warning_count": int(row.warning_count or 0),
                "reputation": int(row.reputation or 0),
                "is_restricted": bool(row.is_restricted),
                "restriction_until": _iso_dt(row.restriction_until),
                "joined_at": _iso_dt(row.joined_at),
                "left_at": _iso_dt(row.left_at),
                "last_seen_at": _iso_dt(row.last_seen_at),
                "message_count": int(row.message_count or 0),
            }
            for row in rows
        ],
        "count": len(rows),
    }


@router.post(
    "/api/groups/{group_id}/members/{user_id}/moderation",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_member_moderation(
    group_id: str,
    user_id: str,
    payload: Dict[str, Any],
    db: AsyncSession = Depends(get_db),
):
    group, _config = await _group_and_config(db, group_id)
    action = str(payload.get("action") or "").strip().casefold()
    reason = " ".join(str(payload.get("reason") or "").split())[:200]
    minutes = max(1, min(int(payload.get("minutes") or 60), 525600))
    target = str(user_id or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="user_id لازم است.")
    command_map = {
        "warn": f"اخطار {target}",
        "mute": f"سکوت {target} {minutes}",
        "unmute": f"لغو سکوت {target}",
        "ban": f"بن {target}",
        "unban": f"رفع بن {target}",
        "kick": f"اخراج {target}",
        "promote": f"ارتقا به مدیر {target}",
        "demote": f"عزل مدیر {target}",
    }
    command = command_map.get(action)
    if not command:
        raise HTTPException(status_code=400, detail="عملیات پشتیبانی نمی‌شود.")
    if reason:
        command = f"{command} {reason}"
    from app.bot.handlers.natural import parse_natural
    from app.bot.services.herby_commands import handle_text_command

    parsed = parse_natural(command, chat_id=group.telegram_id)
    ollama = OllamaEngine()
    try:
        result = await handle_text_command(
            db,
            group,
            command,
            ollama,
            actor={"user_id": "dashboard", "is_admin": True, "username": "dashboard"},
            context={"is_admin": True, "from_group": True, "actor": "dashboard"},
        )
    finally:
        await ollama.close()
    actions = [
        dict(item)
        for item in (result.actions or [])
        if isinstance(item, dict) and item.get("action")
    ]
    queued = []
    for item in actions:
        qa = _queue_group_action(group, item)
        queued.append(
            {
                "action": item.get("action"),
                "queued": qa["queued"],
                "outbox_id": qa.get("outbox_id"),
                "error": qa.get("error"),
            }
        )
    return {
        "ok": bool(result.applied),
        "intent": result.intent,
        "parsed_intent": parsed.intent,
        "reply": result.reply,
        "actions": actions,
        "queued": queued,
        "detail": result.detail or {},
    }


# --- D. Security / anti-spam / cleanup / schedules ------------------------


@router.get(
    "/api/groups/{group_id}/security",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_security(
    group_id: str,
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import security as security_service
    from app.bot.services.feature_settings import get_feature_settings
    from app.models.part10 import CleanupReport

    group, config = await _group_and_config(db, group_id)
    violations = await security_service.violation_history(db, group.id, limit=limit)
    filters = await security_service.list_filters(db, group.id)
    reports = list(
        (
            await db.execute(
                select(CleanupReport)
                .where(CleanupReport.group_id == group.id)
                .order_by(CleanupReport.created_at.desc())
                .limit(30)
            )
        )
        .scalars()
        .all()
    )
    return {
        "settings": get_feature_settings(config, "security"),
        "filters": [
            {
                "id": f.id,
                "pattern": f.pattern,
                "pattern_type": f.pattern_type,
                "action": f.action,
                "category": f.category,
                "mute_minutes": f.mute_minutes,
                "enabled": bool(f.is_enabled),
                "created_at": _iso_dt(f.created_at),
            }
            for f in filters
        ],
        "violations": [
            {
                "id": row.id,
                "user_id": row.user_id,
                "username": row.username,
                "type": row.violation_type,
                "message_id": row.message_id,
                "action": row.action,
                "duration_minutes": row.duration_minutes,
                "result": row.result,
                "error": row.error,
                "detail": row.detail or {},
                "occurred_at": _iso_dt(row.occurred_at),
            }
            for row in violations
        ],
        "cleanup_reports": [
            {
                "id": row.id,
                "category": row.category,
                "range_start": _iso_dt(row.range_start),
                "range_end": _iso_dt(row.range_end),
                "scanned": row.scanned,
                "deleted": row.deleted,
                "failed": row.failed,
                "status": row.status,
                "detail": row.detail or {},
                "created_at": _iso_dt(row.created_at),
            }
            for row in reports
        ],
    }


@router.post(
    "/api/groups/{group_id}/security/cleanup",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_security_cleanup(
    request: Request,
    group_id: str,
    payload: CleanupDashboardRequest,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import security as security_service

    group, _config = await _group_and_config(db, group_id)
    start = _parse_dt_param(payload.range_start)
    end = _parse_dt_param(payload.range_end)
    principal: Principal = request.state.principal
    try:
        report = await security_service.cleanup_messages(
            db,
            group,
            category=payload.category,
            range_start=start,
            range_end=end,
            confirm=bool(payload.confirm),
            actor_user_id=principal.user_id or principal.username,
            amount=payload.amount,
            commit=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {
        "report": {
            "id": report.id,
            "category": report.category,
            "status": report.status,
            "scanned": report.scanned,
            "deleted": report.deleted,
            "failed": report.failed,
            "detail": report.detail or {},
            "created_at": _iso_dt(report.created_at),
        },
        "note": (
            "عملیات در صف پل قرار گرفت و تا رسیدن نتیجه موفق پل، حذف واقعی تأیید نشده است."
            if report.status == "pending_bridge"
            else None
        ),
    }


@router.get(
    "/api/groups/{group_id}/schedules",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_schedules(group_id: str, db: AsyncSession = Depends(get_db)):
    from app.bot.services import scheduler as scheduler_service

    group, _config = await _group_and_config(db, group_id)
    rows = await scheduler_service.list_actions(db, group.id)
    return {
        "schedules": [
            {
                "id": row.id,
                "action": row.action,
                "payload": row.payload or {},
                "run_at": _iso_dt(row.run_at),
                "timezone": row.timezone,
                "status": row.status,
                "recurrence": row.recurrence,
                "days_of_week": row.days_of_week or [],
                "enabled": bool(row.enabled),
                "name": row.name,
                "description": row.description,
                "attempts": int(row.attempts or 0),
                "last_run_at": _iso_dt(row.last_run_at),
                "last_error": row.last_error,
                "result": row.result or {},
            }
            for row in rows
        ]
    }


@router.post(
    "/api/groups/{group_id}/schedules",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_schedule_create(
    request: Request,
    group_id: str,
    payload: ScheduleCreateDashboardRequest,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import scheduler as scheduler_service
    from app.bot.services.analytics import analytics_timezone

    group, config = await _group_and_config(db, group_id)
    _require_group_feature(config, "scheduled_locks", "زمان‌بندی قفل و پیام")
    allowed_actions = {
        "lock_all",
        "unlock_all",
        "lock_keys",
        "unlock_keys",
        "send_message",
        "unpin",
        "lift_restrictions",
        "clear_cache",
    }
    action = str(payload.action or "").strip()
    if action not in allowed_actions:
        raise HTTPException(status_code=400, detail="عملیات زمان‌بندی پشتیبانی نمی‌شود.")
    tz_name = payload.timezone or analytics_timezone(config)
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(tz_name)
    except Exception:
        raise HTTPException(status_code=400, detail="منطقه زمانی نامعتبر است.")
    raw_run = str(payload.run_at or "").strip()
    if not raw_run:
        raise HTTPException(status_code=400, detail="زمان اجرا (run_at) لازم است.")
    try:
        if len(raw_run) <= 5 and ":" in raw_run:
            hh, mm = (int(part) for part in raw_run.split(":", 1))
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                raise ValueError
            from zoneinfo import ZoneInfo

            zone = ZoneInfo(tz_name)
            now_local = datetime.now(zone)
            run_at = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if run_at <= now_local:
                run_at += timedelta(days=1)
        else:
            run_at = datetime.fromisoformat(raw_run.replace("Z", "+00:00"))
            if run_at.tzinfo is None:
                from zoneinfo import ZoneInfo

                run_at = run_at.replace(tzinfo=ZoneInfo(tz_name))
        run_at_utc = run_at.astimezone(timezone.utc)
    except Exception:
        raise HTTPException(status_code=400, detail="زمان اجرا نامعتبر است.")
    action_payload = dict(payload.payload or {})
    if action in {"send_message"} and not str(action_payload.get("text") or "").strip():
        raise HTTPException(status_code=400, detail="متن پیام زمان‌بندی‌شده لازم است.")
    if action in {"lock_keys", "unlock_keys"}:
        keys = action_payload.get("keys") or []
        if not isinstance(keys, list) or not [k for k in keys if k in LOCK_KEYS]:
            raise HTTPException(status_code=400, detail="کلید قفل معتبر لازم است.")
        action_payload["keys"] = [k for k in keys if k in LOCK_KEYS]
    if action == "unpin" and action_payload.get("message_id") is None:
        raise HTTPException(status_code=400, detail="شناسه پیام برای unpin لازم است.")
    principal: Principal = request.state.principal
    try:
        row = await scheduler_service.schedule_action(
            db,
            group.id,
            action,
            run_at=run_at_utc,
            payload=action_payload,
            timezone_name=tz_name,
            created_by=principal.user_id or principal.username,
            recurrence=payload.recurrence or "once",
            name=payload.name,
            description=payload.description,
            commit=True,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"ثبت زمان‌بندی ناموفق بود: {exc}")
    return {
        "ok": True,
        "schedule": {
            "id": row.id,
            "action": row.action,
            "payload": row.payload or {},
            "run_at": _iso_dt(row.run_at),
            "timezone": row.timezone,
            "status": row.status,
            "recurrence": row.recurrence,
        },
    }


@router.delete(
    "/api/groups/{group_id}/schedules/{action_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_schedule_delete(
    group_id: str, action_id: str, db: AsyncSession = Depends(get_db)
):
    from app.bot.services import scheduler as scheduler_service
    from app.models.features import ScheduledAction

    group, _config = await _group_and_config(db, group_id)
    row = await db.get(ScheduledAction, action_id)
    if row is None or row.group_id != group.id:
        raise HTTPException(status_code=404, detail="Scheduled action not found")
    cancelled = await scheduler_service.cancel_action(db, action_id, commit=True)
    return {"ok": bool(cancelled), "action_id": action_id}


# --- E. Members / stats / analytics / reports -----------------------------


@router.get(
    "/api/groups/{group_id}/analytics",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_analytics(
    group_id: str,
    range_key: str = Query("24h", alias="range"),
    start: Optional[str] = None,
    end: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import analytics as analytics_service

    group, config = await _group_and_config(db, group_id)
    resolved_range, resolved_start, resolved_end = _resolve_range_key(
        range_key, start, end
    )
    data = await analytics_service.collect_analytics(
        db,
        group,
        config,
        range_key=resolved_range,
        start=resolved_start,
        end=resolved_end,
    )
    return data


def _resolve_range_key(
    range_key: str, start: Optional[str], end: Optional[str]
) -> tuple[str, Optional[datetime], Optional[datetime]]:
    key = str(range_key or "24h").strip()
    start_dt = _parse_dt_param(start)
    end_dt = _parse_dt_param(end)
    if key.startswith("custom:"):
        parts = key.split(":")
        if len(parts) >= 3 and start_dt is None and end_dt is None:
            start_dt = _parse_dt_param(parts[1])
            end_dt = _parse_dt_param(parts[2])
        return "custom", start_dt, end_dt
    return key, start_dt, end_dt


@router.get(
    "/api/groups/{group_id}/analytics/members",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_member_analytics(
    group_id: str,
    range_key: str = Query("24h", alias="range"),
    sort_by: str = "messages",
    order: str = "desc",
    limit: int = Query(50, ge=1, le=500),
    start: Optional[str] = None,
    end: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import analytics as analytics_service

    group, config = await _group_and_config(db, group_id)
    resolved_range, resolved_start, resolved_end = _resolve_range_key(
        range_key, start, end
    )
    rows = await analytics_service.member_activity_report(
        db,
        group,
        config,
        range_key=resolved_range,
        sort_by=sort_by,
        order=order,
        limit=limit,
        start=resolved_start,
        end=resolved_end,
    )
    return {"members": rows, "count": len(rows)}


@router.get(
    "/api/groups/{group_id}/analytics/export",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_analytics_export(
    group_id: str,
    format: str = Query("csv"),
    range_key: str = Query("24h", alias="range"),
    start: Optional[str] = None,
    end: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import analytics as analytics_service

    fmt = str(format or "csv").casefold()
    if fmt not in {"csv", "xlsx"}:
        raise HTTPException(status_code=400, detail="فرمت خروجی فقط csv یا xlsx است.")
    group, config = await _group_and_config(db, group_id)
    resolved_range, resolved_start, resolved_end = _resolve_range_key(
        range_key, start, end
    )
    data = await analytics_service.collect_analytics(
        db,
        group,
        config,
        range_key=resolved_range,
        start=resolved_start,
        end=resolved_end,
    )
    if fmt == "csv":
        payload = analytics_service.build_csv_report(data)
        media_type = "text/csv; charset=utf-8"
        filename = f"herby-report-{group.id[:8]}.csv"
    else:
        payload = analytics_service.build_xlsx_report(data)
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = f"herby-report-{group.id[:8]}.xlsx"
    return Response(
        content=payload,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/api/groups/{group_id}/analytics/reports",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_saved_reports(group_id: str, db: AsyncSession = Depends(get_db)):
    from app.bot.services import analytics as analytics_service

    group, config = await _group_and_config(db, group_id)
    reports = await analytics_service.list_saved_reports(db, group, config)
    prefs = dict(getattr(config, "stats_prefs", None) or {})
    return {"reports": reports, "selected_report_id": prefs.get("selected_report_id")}


@router.post(
    "/api/groups/{group_id}/analytics/reports",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_saved_report_create(
    request: Request,
    group_id: str,
    payload: SavedReportCreateRequest,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import analytics as analytics_service

    group, config = await _group_and_config(db, group_id)
    resolved_range, resolved_start, resolved_end = _resolve_range_key(
        payload.range_key, None, None
    )
    if resolved_range not in {"24h", "today", "week", "month", "year", "custom"}:
        raise HTTPException(status_code=400, detail="بازه گزارش نامعتبر است.")
    principal: Principal = request.state.principal
    try:
        report = await analytics_service.save_report(
            db,
            group,
            config,
            name=payload.name,
            range_key=resolved_range,
            start=resolved_start,
            end=resolved_end,
            timezone_name=analytics_service.analytics_timezone(config),
            created_by=principal.user_id or principal.username,
            commit=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "report": report}


@router.post(
    "/api/groups/{group_id}/analytics/reports/{report_id}/select",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_saved_report_select(
    group_id: str, report_id: str, db: AsyncSession = Depends(get_db)
):
    from app.bot.services import analytics as analytics_service

    group, config = await _group_and_config(db, group_id)
    selected = await analytics_service.select_saved_report(
        db, group, config, report_id, commit=True
    )
    if selected is None:
        raise HTTPException(status_code=404, detail="Saved report not found")
    return {"ok": True, "selected": selected}


@router.delete(
    "/api/groups/{group_id}/analytics/reports/{report_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_saved_report_delete(
    group_id: str, report_id: str, db: AsyncSession = Depends(get_db)
):
    from app.bot.services import analytics as analytics_service

    group, config = await _group_and_config(db, group_id)
    deleted = await analytics_service.delete_saved_report(
        db, group, config, report_id, commit=True
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="Saved report not found")
    return {"ok": True, "deleted": report_id}


# --- F. AI / memory --------------------------------------------------------


@router.get(
    "/api/groups/{group_id}/ai",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_ai(group_id: str, db: AsyncSession = Depends(get_db)):
    from app.bot.services import memory as memory_service
    from app.bot.services.feature_settings import get_feature_settings
    from app.core.capabilities import provider_status
    from app.models.features import GroupMemory

    group, config = await _group_and_config(db, group_id)
    chatbot = chatbot_config(config)
    ai_raw = dict(config.ai_config or {}) if isinstance(config.ai_config, dict) else {}
    ai_raw.pop("memory_notes", None)
    memory_settings = get_feature_settings(config, "memory")
    memory_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(GroupMemory)
                .where(GroupMemory.group_id == group.id, GroupMemory.is_active == True)  # noqa: E712
            )
        ).scalar()
        or 0
    )
    usage_rows = list(
        (
            await db.execute(
                select(ActivityLog)
                .where(
                    ActivityLog.group_id == group.id,
                    ActivityLog.feature.in_(["ai", "chat", "agent", "memory"]),
                )
                .order_by(ActivityLog.created_at.desc())
                .limit(25)
            )
        )
        .scalars()
        .all()
    )
    return {
        "chatbot": chatbot,
        "ai_config": ai_raw,
        "providers": provider_status("ai"),
        "architecture": "local-ollama",
        "ollama": {
            "enabled": bool(settings.OLLAMA_ENABLED and settings.AI_ENABLED),
            "model": settings.OLLAMA_MODEL,
            "base_url_configured": bool(settings.OLLAMA_BASE_URL),
            "thinking": bool(settings.OLLAMA_THINK),
            "note": "سلامت زنده در /api/ollama/status بررسی می‌شود.",
        },
        "memory": {
            "settings": memory_settings,
            "count": memory_count,
            "personality_labels": memory_service.PERSONALITY_LABELS,
        },
        "usage": {
            "recent": [
                {
                    "id": row.id,
                    "feature": row.feature,
                    "action": row.action,
                    "status": row.status,
                    "provider": row.provider,
                    "duration_ms": row.duration_ms,
                    "error_code": row.error_code,
                    "created_at": _iso_dt(row.created_at),
                }
                for row in usage_rows
            ],
            "count": len(usage_rows),
        },
    }


@router.patch(
    "/api/groups/{group_id}/ai/config",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_ai_config_update(
    group_id: str,
    payload: AiConfigUpdateRequest,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import memory as memory_service
    from app.bot.services.feature_settings import get_feature_settings

    group, config = await _group_and_config(db, group_id)
    _require_group_feature(config, "ai_assistant", "دستیار هوشمند گروه")
    updates = dict(payload.updates or {})
    allowed_ai = {
        "enabled",
        "trigger",
        "prefix",
        "commands_enabled",
        "ai_enabled",
        "admin_only_commands",
        "self_protect",
    }
    unknown = sorted(set(updates) - allowed_ai - {"personality", "reply_style"})
    if unknown:
        raise HTTPException(status_code=400, detail="تنظیم ناشناخته: " + ", ".join(unknown))
    if "trigger" in updates:
        from app.bot.services.group_chat import TRIGGER_MODES

        if str(updates["trigger"]) not in TRIGGER_MODES:
            raise HTTPException(status_code=400, detail="حالت فعال‌سازی نامعتبر است.")
    merged = dict(config.ai_config or {})
    for key in allowed_ai:
        if key in updates:
            merged[key] = updates[key]
    config.ai_config = merged
    if "prefix" in merged:
        merged["prefix"] = str(merged.get("prefix") or "").strip() or "هربی"
        config.ai_config = dict(merged)
    if any(k in updates for k in ("personality", "reply_style")):
        await memory_service.update_memory_settings(
            db,
            group,
            config,
            {k: updates[k] for k in ("personality", "reply_style") if k in updates},
            commit=False,
        )
    await db.commit()
    await db.refresh(config)
    return {
        "ok": True,
        "chatbot": chatbot_config(config),
        "memory": get_feature_settings(config, "memory"),
    }


@router.get(
    "/api/groups/{group_id}/memories",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_memories(
    group_id: str,
    user_id: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import memory as memory_service

    group, config = await _group_and_config(db, group_id)
    rows = await memory_service.list_memories(
        db,
        group.id,
        user_id=user_id or None,
        include_shared=True if user_id else False,
        limit=limit,
    )
    from app.bot.services.feature_settings import get_feature_settings

    return {
        "memories": [memory_service.memory_public(row) for row in rows],
        "count": len(rows),
        "settings": get_feature_settings(config, "memory"),
    }


@router.post(
    "/api/groups/{group_id}/memories",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_memory_create(
    request: Request,
    group_id: str,
    payload: MemoryCreateDashboardRequest,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import memory as memory_service

    group, _config = await _group_and_config(db, group_id)
    principal: Principal = request.state.principal
    try:
        row = await memory_service.add_memory(
            db,
            group,
            content=payload.content,
            user_id=payload.user_id or None,
            category=payload.category or "note",
            source="dashboard",
            actor=principal.user_id or principal.username,
            commit=True,
        )
    except Exception as exc:
        code = getattr(exc, "__class__", type(exc)).__name__
        raise HTTPException(status_code=400, detail=f"ذخیره حافظه رد شد: {exc} ({code})")
    return {"ok": True, "memory": memory_service.memory_public(row)}


@router.delete(
    "/api/groups/{group_id}/memories/{memory_id}",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_memory_delete(
    group_id: str, memory_id: str, db: AsyncSession = Depends(get_db)
):
    from app.bot.services import memory as memory_service

    group, _config = await _group_and_config(db, group_id)
    row = await memory_service.get_memory(db, group.id, memory_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    deleted = await memory_service.delete_memory(
        db, group.id, memory_id=memory_id, allow_any_scope=True, commit=True
    )
    return {"ok": bool(deleted), "deleted": deleted}


@router.delete(
    "/api/groups/{group_id}/memories",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_memory_clear(
    group_id: str,
    user_id: Optional[str] = None,
    include_shared: bool = True,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import memory as memory_service

    group, _config = await _group_and_config(db, group_id)
    deleted = await memory_service.clear_memories(
        db,
        group.id,
        user_id=user_id or None,
        include_shared=include_shared,
        commit=True,
    )
    return {"ok": True, "deleted": deleted}


# --- G. Media --------------------------------------------------------------


@router.get(
    "/api/groups/{group_id}/media",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_media(
    group_id: str,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import media as media_service
    from app.bot.services.feature_settings import get_feature_settings
    from app.core.capabilities import provider_status

    group, config = await _group_and_config(db, group_id)
    images = await media_service.list_image_generations(
        db, group_id=group.id, limit=limit
    )
    audios = await media_service.list_audio_generations(
        db, group_id=group.id, limit=limit
    )
    return {
        "settings": get_feature_settings(config, "media"),
        "providers": {
            "image": provider_status("image"),
            "tts": media_service.tts_provider_status(),
        },
        "storage": media_service.media_storage_summary(),
        "images": [media_service.image_public(row) for row in images],
        "audios": [media_service.audio_public(row) for row in audios],
        "delivery_note": (
            "تولید و ذخیره فایل واقعی است؛ تحویل صوتی/فایل از طریق پل فعلی ایتا "
            "پشتیبانی نمی‌شود و صادقانه unsupported گزارش می‌شود."
        ),
    }


# --- H/I. Internet & data services ----------------------------------------


@router.get(
    "/api/groups/{group_id}/content/history",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_content_history(
    group_id: str,
    content_type: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import entertainment as ent_service
    from app.bot.services.feature_settings import get_feature_settings

    group, config = await _group_and_config(db, group_id)
    rows = await ent_service.content_history(
        db, group.id, limit=limit, content_type=content_type
    )
    return {
        "history": rows,
        "count": len(rows),
        "settings": get_feature_settings(config, "entertainment"),
        "metadata": ent_service.poem_metadata(),
    }


@router.post(
    "/api/groups/{group_id}/content/seed",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_content_seed(group_id: str, db: AsyncSession = Depends(get_db)):
    from app.bot.services import entertainment as ent_service

    group, _config = await _group_and_config(db, group_id)
    stats = await ent_service.seed_content(db, commit=True)
    return {"ok": True, "group_id": group.id, "seeded": stats}


@router.get(
    "/api/groups/{group_id}/services",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_services(
    group_id: str,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import calendar_service
    from app.bot.services import economy as economy_service
    from app.bot.services import translate_service
    from app.bot.services import web_services
    from app.bot.services.feature_settings import get_feature_settings
    from app.bot.services.analytics import analytics_timezone
    from app.core.capabilities import provider_status

    group, config = await _group_and_config(db, group_id)
    tz = analytics_timezone(config)
    calendar_settings = get_feature_settings(config, "calendar")
    cal_tz = str(calendar_settings.get("timezone") or tz)
    today = calendar_service.get_today_info(cal_tz)
    return {
        "internet": {
            "search": {
                "settings": get_feature_settings(config, "search"),
                "providers": web_services.search_provider_status(),
            },
            "news": {
                "settings": get_feature_settings(config, "news"),
                "providers": web_services.news_provider_status(),
            },
            "weather": {
                "settings": get_feature_settings(config, "weather"),
                "providers": web_services.weather_provider_status(),
            },
            "cache": {
                "service_cache_entries": int(
                    (
                        await db.execute(
                            select(func.count()).select_from(
                                __import__(
                                    "app.models.part10", fromlist=["ServiceCache"]
                                ).ServiceCache
                            )
                        )
                    ).scalar()
                    or 0
                )
            },
        },
        "calendar": {
            "settings": calendar_settings,
            "timezone": cal_tz,
            "today": today,
        },
        "translation": {
            "settings": get_feature_settings(config, "translation"),
            "providers": translate_service.translation_provider_status(),
            "targets": sorted(set(translate_service.TARGET_ALIASES.values())),
        },
        "economy": {
            "settings": get_feature_settings(config, "economy"),
            "providers": economy_service.economy_provider_status(),
            "categories": ["currency", "gold", "coin", "bourse"],
        },
        "providers_snapshot": {
            "ai": provider_status("ai"),
            "image": provider_status("image"),
            "tts": provider_status("tts"),
        },
    }


@router.post(
    "/api/groups/{group_id}/services/cache/clear",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_group_services_cache_clear(
    group_id: str,
    namespace: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    from app.bot.services import web_services

    group, _config = await _group_and_config(db, group_id)
    removed = await web_services.clear_cache(db, namespace=namespace, commit=True)
    return {"ok": True, "group_id": group.id, "removed": removed}


# --- J. Group rules editor/preview/reference ------------------------------


@router.post(
    "/api/groups/{group_id}/rules/preview",
    dependencies=[Depends(verify_dashboard_secret)],
)
async def api_rules_preview(
    group_id: str,
    payload: RulesSaveRequest,
    db: AsyncSession = Depends(get_db),
):
    group, config = await _group_and_config(db, group_id)
    content = str(payload.content or "").strip()
    parts = rules_service.split_rules_text(content)
    return {
        "group_id": group.id,
        "parts": parts,
        "part_count": len(parts),
        "char_count": len(content),
        "bio_modified": False,
        "auto_pinned": False,
        "note": "پیش‌نمایش فقط متن را برای ارسال به پیام‌های عادی جداگانه تقسیم می‌کند؛ بیو/توضیحات گروه تغییر نمی‌کند و پینی انجام نمی‌شود.",
    }
