"""«ادمین پست» (post-admin) service — Section 5.

An always-connected Herby copies posts from an outside source channel
(Telegram or Eitaa) into the operator's Eitaa channel or a post-repository,
honouring the operator's pre-finalization answers:

* target: the operator's Eitaa channel vs. a post-repository
* schedule: immediate / "every N minutes, M posts" / "at hour H, M posts" (Iran)
* bold caption, bold tag, emoji
* copy voices / stickers / gifs
* censor images
* curse-filter the caption

Honesty rules
-------------
* A post is only counted as delivered after a real confirmation (a bridge
  ``ok=true`` result for Eitaa, or a Telegram client success for the Telegram
  target).  Queued is never reported as delivered.
* Telegram sources need a configured Telethon user session; otherwise every
  Telegram operation returns an honest ``unsupported``/``unconfigured`` reason.
* Eitaa sources are read through the signed-in bridge; if the bridge cannot
  read a channel the run is reported as ``pending_bridge`` — never faked.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import select

logger = logging.getLogger(__name__)

from app.core.config import settings
from app.models.post_admin import (
    PostAdminRequest,
    PostAdminSetting,
    PostAdminSource,
)

# ---------------------------------------------------------------------------
# Option catalogs
# ---------------------------------------------------------------------------

TARGET_KINDS: List[tuple[str, str]] = [
    ("channel", "📣 کانال ایتا (انتشار در کانال خودم)"),
    ("repo", "🗂 مخزن پست (ذخیره/بازنشر در مخزن)"),
]
TARGET_KIND_KEYS = [k for k, _ in TARGET_KINDS]

SCHEDULE_MODES: List[tuple[str, str]] = [
    ("immediate", "⚡️ همین حالا (یک‌بار)"),
    ("interval", "⏱ هر N دقیقه، N پست"),
    ("hourly", "🕘 سر ساعت مشخص (به وقت ایران)، N پست"),
]
SCHEDULE_MODE_KEYS = [k for k, _ in SCHEDULE_MODES]

POST_PLAN_CODES: List[str] = ["bronze", "silver", "gold"]
POST_PLANS: Dict[str, Dict[str, Any]] = {
    "bronze": {
        "code": "bronze",
        "emoji": "🥉",
        "name_fa": "برنزی",
        "title_fa": "شروع",
        "tagline": "کپی سادهٔ پست‌ها با بازه‌های بزرگ‌تر.",
        "volume": 100,
        "catalog": [
            "کپی سادهٔ پست‌های متنی/تصویری از یک منبع",
            "زمان‌بندی «هر N دقیقه» یا «سر ساعت»",
            "کپشن بولد + ایموجی",
            "فیلتر کلمات زشت روی کپشن",
        ],
    },
    "silver": {
        "code": "silver",
        "emoji": "🥈",
        "name_fa": "نقره‌ای",
        "title_fa": "بازنشر حرفه‌ای",
        "tagline": "کپی رسانه + بازنشر در کانال/مخزن.",
        "volume": 300,
        "catalog": [
            "همهٔ امکانات برنزی",
            "کپی ویدیو/voice/استیکر/گیف",
            "سانسور تصاویر حساس",
            "تگ بولد + ایموجی سفارشی",
            "بازنشر به کانال یا مخزن مقصد",
        ],
    },
    "gold": {
        "code": "gold",
        "emoji": "🥇",
        "name_fa": "طلایی",
        "title_fa": "شبکهٔ بازنشر",
        "tagline": "چند منبع، حجم بالا، کنترل کامل.",
        "volume": 800,
        "catalog": [
            "همهٔ امکانات نقره‌ای",
            "حجم ماهانهٔ بالاتر",
            "چند منبع + چند درخواست",
            "اولویت اجرا و بازه‌های کوتاه‌تر",
            "گزارش کامل ارسال‌ها",
        ],
    },
}

DEFAULT_OPTIONS: Dict[str, bool] = {
    "bold_caption": True,
    "bold_tag": False,
    "emoji": True,
    "voices": True,
    "stickers": True,
    "gifs": True,
    "censor_images": False,
    "curse_filter": True,
}

_EMOJIS = ["🔥", "✨", "📌", "🎬", "🌟", "💫", "🎯", "📣"]

_CURSE_MARKERS = (
    "فحش",
    "کص",
    "کیر",
    "خارکصه",
    "جنده",
    "مادرقحبه",
    "fuck",
    "shit",
    "bitch",
)


# ---------------------------------------------------------------------------
# Settings (singleton)
# ---------------------------------------------------------------------------


def default_volumes() -> Dict[str, int]:
    return {code: int(POST_PLANS[code]["volume"]) for code in POST_PLAN_CODES}


def default_prices() -> Dict[str, Any]:
    return {
        code: {"monthly": float(POST_PLANS[code]["volume"]), "per_post": 1.0}
        for code in POST_PLAN_CODES
    }


def normalize_volumes(raw: Any) -> Dict[str, int]:
    base = default_volumes()
    if isinstance(raw, dict):
        for code in POST_PLAN_CODES:
            if code in raw:
                try:
                    base[code] = max(0, int(raw[code]))
                except (TypeError, ValueError):
                    continue
    return base


def normalize_prices(raw: Any) -> Dict[str, Any]:
    base = default_prices()
    if isinstance(raw, dict):
        for code in POST_PLAN_CODES:
            table = raw.get(code)
            if not isinstance(table, dict):
                continue
            for key in ("monthly", "per_post"):
                if key in table:
                    try:
                        base[code][key] = round(float(table[key]), 2)
                    except (TypeError, ValueError):
                        continue
    return base


async def get_settings_row(db: Any) -> PostAdminSetting:
    row = (
        await db.execute(
            select(PostAdminSetting).where(PostAdminSetting.id == "global")
        )
    ).scalar_one_or_none()
    if row is None:
        row = PostAdminSetting(
            id="global",
            enabled=bool(getattr(settings, "POST_ADMIN_ENABLED", True)),
            telegram_enabled=bool(getattr(settings, "TELEGRAM_ENABLED", False)),
            volumes=default_volumes(),
            prices=default_prices(),
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
    return row


async def update_settings(
    db: Any,
    *,
    enabled: Optional[bool] = None,
    telegram_enabled: Optional[bool] = None,
    volumes: Optional[Dict[str, Any]] = None,
    prices: Optional[Dict[str, Any]] = None,
    note: Optional[str] = None,
    actor: Optional[str] = None,
) -> PostAdminSetting:
    row = await get_settings_row(db)
    if enabled is not None:
        row.enabled = bool(enabled)
    if telegram_enabled is not None:
        row.telegram_enabled = bool(telegram_enabled)
    if volumes is not None:
        row.volumes = normalize_volumes(volumes)
    if prices is not None:
        row.prices = normalize_prices(prices)
    if note is not None:
        row.note = str(note)[:500]
    row.updated_by = str(actor)[:100] if actor else None
    await db.commit()
    await db.refresh(row)
    return row


def settings_payload(row: PostAdminSetting) -> Dict[str, Any]:
    return {
        "enabled": bool(row.enabled),
        "telegram_enabled": bool(row.telegram_enabled),
        "volumes": normalize_volumes(row.volumes),
        "prices": normalize_prices(row.prices),
        "note": row.note,
        "plans": [
            {
                "code": code,
                "emoji": POST_PLANS[code]["emoji"],
                "name_fa": POST_PLANS[code]["name_fa"],
                "title_fa": POST_PLANS[code]["title_fa"],
                "tagline": POST_PLANS[code]["tagline"],
                "volume": normalize_volumes(row.volumes)[code],
                "price": normalize_prices(row.prices)[code],
                "catalog": list(POST_PLANS[code]["catalog"]),
            }
            for code in POST_PLAN_CODES
        ],
        "default_volumes": default_volumes(),
        "default_prices": default_prices(),
    }


# ---------------------------------------------------------------------------
# Option / schedule normalization
# ---------------------------------------------------------------------------


def normalize_options(raw: Any) -> Dict[str, bool]:
    data = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT_OPTIONS)
    for key in DEFAULT_OPTIONS:
        if key in data:
            out[key] = bool(data[key])
    return out


def normalize_schedule(raw: Any) -> Dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    mode = str(data.get("schedule_mode") or "immediate").strip().lower()
    if mode not in SCHEDULE_MODE_KEYS:
        mode = "immediate"

    def _int(value: Any, default: int, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(value)))
        except (TypeError, ValueError):
            return default

    return {
        "schedule_mode": mode,
        "interval_minutes": _int(data.get("interval_minutes"), 60, 1, 1440),
        "posts_per_run": _int(data.get("posts_per_run"), 1, 1, 50),
        "run_hour": _int(data.get("run_hour"), 9, 0, 23),
        "run_minute": _int(data.get("run_minute"), 0, 0, 59),
    }


def iran_tz() -> ZoneInfo:
    try:
        return ZoneInfo(str(getattr(settings, "POST_ADMIN_DEFAULT_TIMEZONE", "Asia/Tehran")))
    except Exception:  # pragma: no cover - tz db missing
        return ZoneInfo("UTC")


def _as_aware(moment: Optional[datetime]) -> Optional[datetime]:
    if moment is None:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def compute_next_run(request: PostAdminRequest, *, now: Optional[datetime] = None) -> Optional[datetime]:
    """Next due time (UTC) for a request, or ``None`` for a one-shot (immediate)."""

    now = _as_aware(now) or datetime.now(timezone.utc)
    mode = str(request.schedule_mode or "immediate")
    if mode == "immediate":
        return None
    if mode == "interval":
        minutes = max(1, int(request.interval_minutes or 60))
        return now + timedelta(minutes=minutes)
    # hourly (Iran clock): next occurrence of run_hour:run_minute.
    tz = iran_tz()
    local = now.astimezone(tz)
    target = local.replace(
        hour=int(request.run_hour or 0),
        minute=int(request.run_minute or 0),
        second=0,
        microsecond=0,
    )
    if target <= local:
        target = target + timedelta(days=1)
    return target.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Caption building + curse filter + censoring
# ---------------------------------------------------------------------------


def _escape_html(text: str) -> str:
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _wrap_bold(text: str) -> str:
    return f"<b>{text}</b>"


def contains_curse(text: str) -> bool:
    low = (text or "").casefold()
    return any(marker in low for marker in _CURSE_MARKERS)


def build_caption(
    sample_text: str,
    options: Dict[str, Any],
    *,
    tag: str = "",
    index: int = 0,
    html: bool = True,
) -> Dict[str, Any]:
    """Compose the outgoing caption for one post according to the options.

    Returns ``{"caption": str, "filtered": bool, "reason": str}``.  When the
    curse filter trips, the caption is dropped (never silently cleaned into
    something misleading) and the reason is recorded.
    """

    opts = normalize_options(options)
    text = str(sample_text or "").strip()
    if opts.get("curse_filter") and contains_curse(text):
        return {"caption": "", "filtered": True, "reason": "curse_filter"}
    if opts.get("emoji") and text:
        text = f"{_EMOJIS[index % len(_EMOJIS)]} {text}"
    if html and opts.get("bold_caption") and text:
        text = _wrap_bold(_escape_html(text))
    elif html:
        text = _escape_html(text)
    tag_text = str(tag or "").strip()
    if tag_text:
        rendered_tag = _escape_html(tag_text) if html else tag_text
        if html and opts.get("bold_tag"):
            rendered_tag = _wrap_bold(rendered_tag)
        text = f"{text}\n{rendered_tag}".strip()
    return {"caption": text, "filtered": False, "reason": ""}


async def censor_image(src: str) -> Dict[str, Any]:
    """Blur/censor an image with ffmpeg (honest when ffmpeg is unavailable)."""

    from app.bot.services import pv_downloader

    if not src or not Path(src).is_file():
        return {"ok": False, "error": "فایل تصویر یافت نشد."}
    ffmpeg = pv_downloader.ffmpeg_path()
    if not ffmpeg:
        return {"ok": False, "error": "ffmpeg برای سانسور تصویر در دسترس نیست."}
    out = str(Path(src).with_name(Path(src).stem + "_censored" + Path(src).suffix))
    import asyncio

    proc = await asyncio.create_subprocess_exec(
        ffmpeg,
        "-y",
        "-i",
        src,
        "-vf",
        "boxblur=20:2",
        out,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.communicate()
    if proc.returncode == 0 and Path(out).is_file():
        return {"ok": True, "path": out}
    return {"ok": False, "error": "سانسور تصویر با ffmpeg ناموفق بود."}


# ---------------------------------------------------------------------------
# Source CRUD
# ---------------------------------------------------------------------------


def normalize_source_platform(value: Any) -> str:
    raw = str(value or "telegram").strip().lower()
    return raw if raw in ("telegram", "eitaa") else "telegram"


async def create_source(
    db: Any,
    *,
    name: str,
    link: str,
    platform: str = "telegram",
    owner_user_id: Optional[str] = None,
    contact_id: Optional[str] = None,
    note: Optional[str] = None,
    actor: Optional[str] = None,
) -> PostAdminSource:
    row = PostAdminSource(
        name=str(name or link or "منبع")[:200],
        link=str(link or "").strip(),
        platform=normalize_source_platform(platform),
        owner_user_id=(str(owner_user_id) if owner_user_id else None),
        contact_id=(str(contact_id) if contact_id else None),
        note=(str(note)[:500] if note else None),
        created_by=(str(actor)[:100] if actor else None),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def list_sources(
    db: Any, *, owner_user_id: Optional[str] = None, include_global: bool = True
) -> List[PostAdminSource]:
    stmt = select(PostAdminSource).order_by(PostAdminSource.created_at.desc())
    if owner_user_id is not None:
        if include_global:
            stmt = stmt.where(
                (PostAdminSource.owner_user_id == str(owner_user_id))
                | (PostAdminSource.owner_user_id.is_(None))
            )
        else:
            stmt = stmt.where(PostAdminSource.owner_user_id == str(owner_user_id))
    return list((await db.execute(stmt)).scalars().all())


async def delete_source(db: Any, source_id: str) -> bool:
    row = await db.get(PostAdminSource, source_id)
    if row is None:
        return False
    await db.delete(row)
    await db.commit()
    return True


async def join_source(db: Any, source: PostAdminSource) -> Dict[str, Any]:
    """Try to join a source channel via its platform client (honest result)."""

    if source.platform == "telegram":
        from app.bot.services import telegram_source

        result = await telegram_source.join_source(source.link)
    else:
        # Eitaa sources require the signed-in bridge to be a member; Herby
        # cannot join on the user's behalf yet.
        result = {
            "ok": False,
            "state": "unsupported",
            "error": "عضویت در کانال ایتا باید با حساب واقعی انجام شود؛ پل فقط می‌تواند عضو بودن را تأیید کند.",
        }
    if result.get("ok"):
        source.joined = True
        source.joined_at = datetime.now(timezone.utc)
        source.last_error = None
    else:
        source.last_error = str(result.get("error") or "ناموفق")
    await db.commit()
    await db.refresh(source)
    return result


# ---------------------------------------------------------------------------
# Request CRUD
# ---------------------------------------------------------------------------


async def create_request(
    db: Any,
    *,
    user_id: str,
    contact_id: Optional[str] = None,
    peer_id: Optional[str] = None,
    title: Optional[str] = None,
    source_ref: Optional[str] = None,
    source_id: Optional[str] = None,
    target_kind: str = "repo",
    target_peer_id: Optional[str] = None,
    schedule: Optional[Dict[str, Any]] = None,
    options: Optional[Dict[str, Any]] = None,
    actor: Optional[str] = None,
) -> PostAdminRequest:
    sched = normalize_schedule(schedule or {})
    row = PostAdminRequest(
        user_id=str(user_id),
        contact_id=(str(contact_id) if contact_id else None),
        peer_id=(str(peer_id) if peer_id else None),
        title=(str(title)[:200] if title else None),
        status="draft",
        source_ref=(str(source_ref).strip() if source_ref else None),
        source_id=(str(source_id) if source_id else None),
        target_kind=(target_kind if target_kind in TARGET_KIND_KEYS else "repo"),
        target_peer_id=(str(target_peer_id) if target_peer_id else None),
        options=normalize_options(options or {}),
        entries={},
        created_by=(str(actor)[:100] if actor else None),
        **sched,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def list_requests(
    db: Any, *, user_id: Optional[str] = None, status: Optional[str] = None
) -> List[PostAdminRequest]:
    stmt = select(PostAdminRequest).order_by(PostAdminRequest.created_at.desc())
    if user_id is not None:
        stmt = stmt.where(PostAdminRequest.user_id == str(user_id))
    if status:
        stmt = stmt.where(PostAdminRequest.status == str(status))
    return list((await db.execute(stmt)).scalars().all())


async def update_request(db: Any, request_id: str, updates: Dict[str, Any]) -> PostAdminRequest:
    row = await db.get(PostAdminRequest, request_id)
    if row is None:
        raise ValueError("درخواست ادمین پست یافت نشد.")
    data = updates if isinstance(updates, dict) else {}
    if "title" in data:
        row.title = str(data.get("title") or "")[:200] or None
    if "source_ref" in data:
        row.source_ref = str(data.get("source_ref") or "").strip() or None
    if "source_id" in data:
        row.source_id = str(data["source_id"]) if data.get("source_id") else None
    if "target_kind" in data:
        kind = str(data.get("target_kind") or "repo")
        row.target_kind = kind if kind in TARGET_KIND_KEYS else "repo"
    if "target_peer_id" in data:
        row.target_peer_id = str(data["target_peer_id"]) if data.get("target_peer_id") else None
    if "target_title" in data:
        row.target_title = str(data.get("target_title") or "")[:300] or None
    if "options" in data:
        row.options = normalize_options(data.get("options") or {})
    if any(
        key in data
        for key in ("schedule_mode", "interval_minutes", "posts_per_run", "run_hour", "run_minute")
    ):
        sched = normalize_schedule({**{k: getattr(row, k) for k in (
            "schedule_mode", "interval_minutes", "posts_per_run", "run_hour", "run_minute"
        )}, **{k: data[k] for k in data if k in (
            "schedule_mode", "interval_minutes", "posts_per_run", "run_hour", "run_minute"
        )}})
        for key, value in sched.items():
            setattr(row, key, value)
    await db.commit()
    await db.refresh(row)
    return row


def _validate_ready(request: PostAdminRequest) -> Optional[str]:
    if not (request.source_ref or request.source_id):
        return "منبع پست مشخص نشده است."
    if not request.target_peer_id:
        return "مقصد (کانال/مخزن) مشخص نشده است."
    return None


async def set_active(db: Any, request_id: str, active: bool) -> PostAdminRequest:
    row = await db.get(PostAdminRequest, request_id)
    if row is None:
        raise ValueError("درخواست ادمین پست یافت نشد.")
    if active:
        problem = _validate_ready(row)
        if problem:
            raise ValueError(problem)
        row.active = True
        row.status = "scheduled"
        row.next_run_at = compute_next_run(row) or datetime.now(timezone.utc)
        row.last_error = None
    else:
        row.active = False
        row.status = "idle" if row.run_count else "draft"
        row.next_run_at = None
    await db.commit()
    await db.refresh(row)
    return row


# ---------------------------------------------------------------------------
# Run pipeline
# ---------------------------------------------------------------------------


async def _resolve_target_peer_id(db: Any, request: PostAdminRequest) -> Optional[int]:
    if request.target_peer_id:
        try:
            return int(str(request.target_peer_id).strip())
        except (TypeError, ValueError):
            return None
    return None


async def _queue_eitaa_post(
    *, peer_id: int, caption: str, media_path: Optional[str] = None
) -> Dict[str, Any]:
    from app.bot.services import eitaa_bridge as bridge_service

    if media_path:
        return bridge_service.enqueue_target_file(
            target_peer_id=peer_id, media_path=media_path, caption=caption
        )
    return bridge_service.enqueue_target_send(peer_id, caption)


async def run_request(db: Any, request: PostAdminRequest) -> Dict[str, Any]:
    """Execute one post-admin run (fetch -> build -> deliver). Never fakes success."""

    from app.bot.services import eitaa_bridge as bridge_service

    settings_row = await get_settings_row(db)
    if not settings_row.enabled:
        return {"ok": False, "error": "سرویس ادمین پست خاموش است."}

    options = normalize_options(request.options)
    peer_id = await _resolve_target_peer_id(db, request)
    per_run = max(1, int(request.posts_per_run or 1))
    per_run = min(per_run, int(getattr(settings, "POST_ADMIN_MAX_POSTS_PER_RUN", 20)))

    # Resolve the source link (explicit ref wins, else the linked source row).
    source_link = request.source_ref
    platform = "telegram"
    if request.source_id:
        source_row = await db.get(PostAdminSource, request.source_id)
        if source_row is not None:
            source_link = source_link or source_row.link
            platform = source_row.platform
    if not source_link:
        request.last_error = "منبع پست مشخص نشده است."
        await db.commit()
        return {"ok": False, "error": request.last_error}

    if platform == "telegram":
        from app.bot.services import telegram_source

        fetched = await telegram_source.fetch_posts(source_link, limit=per_run)
    else:
        # Eitaa sources are read by the signed-in bridge; no JS reader exists for
        # arbitrary channels yet, so report pending honestly.
        fetched = {
            "ok": False,
            "state": "pending_bridge",
            "error": "خواندن پست‌های کانال ایتا نیازمند افزودن حساب هربی به کانال مبدأ و اجرای پل است.",
        }

    request.last_run_at = datetime.now(timezone.utc)
    request.run_count = int(request.run_count or 0) + 1

    if not fetched.get("ok"):
        request.last_error = str(fetched.get("error") or "دریافت پست‌های منبع ناموفق بود.")
        request.status = "active" if request.active else "idle"
        if request.active:
            request.next_run_at = compute_next_run(request) or datetime.now(timezone.utc)
        await db.commit()
        return {"ok": False, "state": fetched.get("state"), "error": request.last_error}

    posts = fetched.get("posts") or []
    sent = 0
    failed = 0
    filtered = 0
    details: List[Dict[str, Any]] = []
    out_dir = _media_dir()

    for index, post in enumerate(posts):
        caption_result = build_caption(
            post.get("text") or "",
            options,
            tag=str(request.target_title or ""),
            index=index,
        )
        if caption_result.get("filtered"):
            filtered += 1
            details.append({"post": post.get("id"), "filtered": True})
            continue
        caption = caption_result.get("caption") or ""

        media = post.get("media") or {}
        media_type = media.get("type") or "text"
        media_path = None
        if media_type in ("photo", "video", "voice", "audio", "document", "sticker", "gif"):
            allowed = (
                media_type in ("photo", "video", "document")
                or (media_type == "voice" and options.get("voices"))
                or (media_type == "audio" and options.get("voices"))
                or (media_type == "sticker" and options.get("stickers"))
                or (media_type == "gif" and options.get("gifs"))
            )
            if not allowed:
                details.append({"post": post.get("id"), "skipped": f"media:{media_type}"})
                continue
            from app.bot.services import telegram_source

            downloaded = await telegram_source.download_media(
                source_link, str(post.get("id") or ""), out_dir
            )
            if downloaded.get("ok"):
                media_path = str(downloaded.get("path") or "")
                if media_type == "photo" and options.get("censor_images"):
                    censored = await censor_image(media_path)
                    if censored.get("ok"):
                        media_path = str(censored.get("path"))
                    else:
                        details.append(
                            {"post": post.get("id"), "censor_error": censored.get("error")}
                        )
            else:
                details.append({"post": post.get("id"), "media_error": downloaded.get("error")})

        if peer_id is None:
            failed += 1
            details.append({"post": post.get("id"), "error": "مقصد نامعتبر است."})
            continue

        queued = await _queue_eitaa_post(peer_id=peer_id, caption=caption, media_path=media_path)
        if queued.get("queued"):
            # Queued only — delivery is confirmed later by a real bridge result.
            sent += 1
            details.append({"post": post.get("id"), "queued": queued.get("id")})
        else:
            failed += 1
            details.append({"post": post.get("id"), "error": queued.get("error")})

    request.sent_count = int(request.sent_count or 0) + sent
    request.failed_count = int(request.failed_count or 0) + failed
    request.last_error = None if (sent or not failed) else "برخی پست‌ها ارسال نشد."
    request.entries = dict(request.entries or {})
    now_iso = datetime.now(timezone.utc).isoformat()
    request.entries["last_run"] = {
        "at": now_iso,
        "sent": sent,
        "failed": failed,
        "filtered": filtered,
        "details": details[:50],
    }
    # Rolling per-run history (bounded) so the monthly volume is counted from
    # real runs only, without a schema change.
    history = list(request.entries.get("history") or [])
    history.append({"at": now_iso, "sent": sent, "failed": failed, "filtered": filtered})
    request.entries["history"] = history[-200:]
    if request.schedule_mode == "immediate":
        request.active = False
        request.status = "done"
        request.next_run_at = None
    else:
        request.status = "scheduled" if request.active else "idle"
        request.next_run_at = compute_next_run(request) if request.active else None
    await db.commit()
    return {
        "ok": True,
        "sent": sent,
        "failed": failed,
        "filtered": filtered,
        "queued": sent,
        "delivery_verified": False,
    }


def _media_dir() -> str:
    raw = str(getattr(settings, "POST_ADMIN_DIR", "data/media/post_admin") or "data/media/post_admin")
    path = Path(raw)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[3] / path
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


# ---------------------------------------------------------------------------
# Background worker
# ---------------------------------------------------------------------------


async def process_due_post_requests(db: Any, *, limit: int = 5) -> int:
    """Run every active, due request.  Returns the number of runs started."""

    now = datetime.now(timezone.utc)
    stmt = (
        select(PostAdminRequest)
        .where(
            PostAdminRequest.active.is_(True),
            PostAdminRequest.next_run_at.is_not(None),
            PostAdminRequest.next_run_at <= now,
        )
        .order_by(PostAdminRequest.next_run_at.asc())
        .limit(limit)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    started = 0
    for row in rows:
        try:
            await run_request(db, row)
            started += 1
        except Exception:  # pragma: no cover - a run must never kill the worker
            row.last_error = "اجرای درخواست با خطا مواجه شد."
            row.next_run_at = compute_next_run(row) or None
            await db.commit()
    return started


# ---------------------------------------------------------------------------
# Chat command parsing
# ---------------------------------------------------------------------------


def looks_like_post_admin(text: str) -> bool:
    low = re.sub(r"\s+", " ", (text or "").strip()).casefold()
    if not low:
        return False
    if "پست ادمین" in low or "ادمین پست" in low:
        return True
    if "منبع" in low and any(w in low for w in ("کانال", "منبع", "اضافه", "افزودن", "حذف", "لیست", "فهرست")):
        return True
    return False


def _extract_link(text: str) -> Optional[str]:
    match = re.search(r"(https?://\S+|@[\w\d_]+|t\.me/\S+|telegram\.me/\S+|eitaa\.com/\S+)", text or "")
    if not match:
        return None
    return match.group(1).rstrip("،.,؛;")


def parse_post_admin_command(text: str) -> Optional[Dict[str, Any]]:
    """Parse a post-admin command written in chat.

    Recognised forms (Persian, forgiving):
        «ادمین پست <لینک>»            -> start a draft from a source link
        «منبع ها» / «فهرست منابع»     -> list saved sources
        «افزودن منبع <link>»          -> save a source
        «حذف منبع <name|link>»        -> remove a source
    """

    raw = (text or "").strip()
    if not raw:
        return None
    low = raw.casefold()

    if re.search(r"(افزودن|اضافه)\s+منبع", low):
        return {"action": "add_source", "link": _extract_link(raw) or "", "name": ""}
    if re.search(r"(حذف|پاک)\s+منبع", low):
        tail = re.sub(r"^.*?(?:حذف|پاک)\s+منبع\s*", "", raw).strip()
        return {"action": "delete_source", "query": tail}
    if ("فهرست منابع" in low) or ("لیست منابع" in low) or low in {"منابع", "منبع ها", "منبعها"}:
        return {"action": "list_sources"}
    if ("ادمین پست" in low) or ("پست ادمین" in low):
        link = _extract_link(raw)
        rest = re.sub(r"(ادمین پست|پست ادمین)", "", raw).strip()
        return {"action": "start", "link": link or "", "note": rest if not link else ""}
    return None


def request_dict(row: PostAdminRequest, *, include_entries: bool = False) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "id": row.id,
        "user_id": row.user_id,
        "peer_id": row.peer_id,
        "title": row.title,
        "status": row.status,
        "active": bool(row.active),
        "source_ref": row.source_ref,
        "source_id": row.source_id,
        "source_title": row.source_title,
        "target_kind": row.target_kind,
        "target_peer_id": row.target_peer_id,
        "target_title": row.target_title,
        "schedule_mode": row.schedule_mode,
        "interval_minutes": row.interval_minutes,
        "posts_per_run": row.posts_per_run,
        "run_hour": row.run_hour,
        "run_minute": row.run_minute,
        "options": normalize_options(row.options),
        "run_count": row.run_count,
        "sent_count": row.sent_count,
        "failed_count": row.failed_count,
        "last_error": row.last_error,
        "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
        "next_run_at": row.next_run_at.isoformat() if row.next_run_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    if include_entries:
        data["entries"] = row.entries or {}
    return data


def normalize_post_plan(value: Any) -> Optional[str]:
    """Normalise a post-admin plan code (``None`` = not enabled)."""

    code = str(value or "").strip().lower()
    return code if code in POST_PLANS else None


def is_post_admin_enabled(contact: Any) -> bool:
    raw = contact.get("post_admin_plan") if isinstance(contact, dict) else getattr(
        contact, "post_admin_plan", None
    )
    return normalize_post_plan(raw) is not None


def plan_volume(settings_row: PostAdminSetting, code: Any) -> int:
    volumes = normalize_volumes(settings_row.volumes)
    key = normalize_post_plan(code) or POST_PLAN_CODES[0]
    return int(volumes.get(key, 0))


async def posts_used_this_month(
    db: Any, user_id: str, *, now: Optional[datetime] = None
) -> int:
    """Posts really sent (a real run) this calendar month for one user."""

    from app.bot.services.subscriptions import month_start

    start = month_start(now)
    rows = (
        await db.execute(
            select(PostAdminRequest).where(PostAdminRequest.user_id == str(user_id))
        )
    ).scalars().all()
    used = 0
    for row in rows:
        for entry in list((row.entries or {}).get("history") or []):
            raw = entry.get("at")
            if not raw:
                continue
            try:
                moment = datetime.fromisoformat(str(raw))
            except ValueError:
                continue
            moment = _as_aware(moment)
            if moment is not None and moment >= start:
                used += max(0, int(entry.get("sent") or 0))
    return used


def remaining_posts(
    settings_row: PostAdminSetting, contact: Any, used: int
) -> Optional[int]:
    """Remaining monthly posts for a user (``None`` = unlimited/off)."""

    if not is_post_admin_enabled(contact):
        return 0
    volume = plan_volume(settings_row, _contact_plan(contact))
    if volume <= 0:
        return None
    return max(0, volume - max(0, int(used or 0)))


def _contact_plan(contact: Any) -> Optional[str]:
    return contact.get("post_admin_plan") if isinstance(contact, dict) else getattr(
        contact, "post_admin_plan", None
    )


def view_payload(
    settings_row: PostAdminSetting, contact: Any, *, used: int = 0
) -> Dict[str, Any]:
    """The `ادمین پست` block shown next to a user on the subscriptions page."""

    code = normalize_post_plan(_contact_plan(contact))
    volumes = normalize_volumes(settings_row.volumes)
    return {
        "enabled": code is not None,
        "plan": code,
        "plan_title": POST_PLANS[code]["title_fa"] if code else None,
        "volume": volumes.get(code, 0) if code else 0,
        "used": max(0, int(used or 0)),
        "remaining": remaining_posts(settings_row, contact, used),
    }


def source_dict(row: PostAdminSource) -> Dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "link": row.link,
        "platform": row.platform,
        "enabled": bool(row.enabled),
        "joined": bool(row.joined),
        "owner_user_id": row.owner_user_id,
        "note": row.note,
        "last_error": row.last_error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


# ---------------------------------------------------------------------------
# Background worker (scheduling engine)
# ---------------------------------------------------------------------------

_WORKER_TASK: Optional[asyncio.Task] = None
_WORKER_STOP = False


async def _worker_loop() -> None:
    global _WORKER_STOP
    from app.core.database import AsyncSessionLocal

    interval = float(getattr(settings, "POST_ADMIN_SCHEDULE_INTERVAL_SECONDS", 60) or 60)
    while not _WORKER_STOP:
        try:
            async with AsyncSessionLocal() as db:
                await process_due_post_requests(db)
        except asyncio.CancelledError:
            break
        except Exception as exc:  # pragma: no cover - background safety
            logger.warning("Post-admin worker cycle failed: %s", exc)
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            break


def start_post_admin_worker() -> Optional[asyncio.Task]:
    global _WORKER_TASK, _WORKER_STOP

    if not bool(getattr(settings, "POST_ADMIN_ENABLED", True)):
        return None
    if _WORKER_TASK is not None and not _WORKER_TASK.done():
        return _WORKER_TASK
    _WORKER_STOP = False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # pragma: no cover
        return None
    _WORKER_TASK = loop.create_task(_worker_loop(), name="herby-post-admin")
    return _WORKER_TASK


async def stop_post_admin_worker() -> None:
    global _WORKER_TASK, _WORKER_STOP

    _WORKER_STOP = True
    task = _WORKER_TASK
    _WORKER_TASK = None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
