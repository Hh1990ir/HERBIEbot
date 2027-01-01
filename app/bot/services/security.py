"""Security: persistent anti-spam, word/phrase/regex filters, cleanup reports.

Detection state is persisted (``MessageStat`` + ``ProcessedEvent``) so rules
survive restarts.  Enforced actions are queued for the Eitaa Web bridge and
recorded as pending until a bridge result confirms them; nothing is marked
delivered merely because it was queued.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services.feature_settings import get_feature_settings, update_feature_settings
from app.bot.services.filter_engine import normalize_persian
from app.core.config import settings
from app.models.group import Group, GroupConfig
from app.models.member import Member
from app.models.message import MessageStat
from app.models.moderation import Ban, ModerationLog, Restriction
from app.models.part10 import CleanupReport, ProcessedEvent, SecurityViolation, ServiceCache
from app.models.wordfilter import WordFilter

CATEGORY_ALIASES: Dict[str, str] = {
    "تبلیغات": "ads", "تبلیغ": "ads", "تبلیغاتی": "ads", "ad": "ads", "ads": "ads",
    "فحش": "insult", "فحاشی": "insult", "توهین": "insult", "insult": "insult",
    "لینک": "link", "لینک‌ها": "link", "links": "link", "link": "link",
    "گیف": "gif", "gif": "gif", "گیف‌ها": "gif",
    "اسپم": "spam", "spam": "spam", "تکرار": "repeat", "repeat": "repeat",
    "سیل": "flood", "فلود": "flood", "flood": "flood",
    "تبلیغات و لینک": "ads", "سایر": "other", "other": "other",
}

_LINK_RE = re.compile(
    r"(?:https?://[^\s<>\"']+|www\.[^\s<>\"']+|t\.me/[^\s<>\"']+|eitaa\.com/[^\s<>\"']+|joinchat/[^\s<>\"']+)",
    re.IGNORECASE,
)
_GIF_RE = re.compile(r"(?:\.gif\b|\bgif\b|گیف)", re.IGNORECASE)
_AD_RE = re.compile(
    r"(?:تبلیغات|تبلیغ\s+ما|کانال\s+ما|عضویت\s+در\s+کانال|فالو\s+کن|فالو\s+بدید|"
    r"کافیست\s+کلیک|کلیک\s+کنید|درآمد\s+از\s+اینترنت|کد\s+تخفیف|"
    r"\b(?:promo|promotion|subscribe\s+to|join\s+(?:our|my)\s+channel|buy\s+now|discount\s+code)\b)",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?98|0)?9\d{9}(?!\d)|(?<!\d)0\d{2,3}\d{7,8}(?!\d)")


def normalize_category(value: Any) -> str:
    text = str(value or "other").strip()
    return CATEGORY_ALIASES.get(text, CATEGORY_ALIASES.get(text.casefold(), text.casefold() or "other"))[:30]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


async def get_config(db: AsyncSession, group: Group) -> GroupConfig:
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group.id))
    ).scalar_one_or_none()
    if config is None:
        config = GroupConfig(group_id=group.id, locks={}, feature_settings={})
        db.add(config)
        await db.flush()
    return config


# ---------------------------------------------------------------------------
# Filters CRUD
# ---------------------------------------------------------------------------


def _validate_filter(pattern: str, pattern_type: str, action: str) -> None:
    if not pattern or not pattern.strip():
        raise ValueError("filter pattern is empty")
    if len(pattern) > 300:
        raise ValueError("filter pattern is too long")
    if pattern_type not in {"word", "phrase", "regex"}:
        raise ValueError("invalid pattern_type")
    if action not in {"warn", "delete", "mute"}:
        raise ValueError("invalid action")
    if pattern_type == "regex":
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"invalid regex: {exc}") from exc


async def create_filter(
    db: AsyncSession,
    group: Group,
    pattern: str,
    *,
    action: str = "warn",
    pattern_type: str = "word",
    category: str = "other",
    phrases: Optional[List[str]] = None,
    mute_minutes: Optional[int] = None,
    case_insensitive: bool = True,
    persian_normalized: bool = True,
    enabled: bool = True,
    commit: bool = True,
) -> WordFilter:
    clean_pattern = " ".join(str(pattern or "").split()).strip()
    clean_phrases = [" ".join(str(p).split()).strip() for p in (phrases or []) if str(p).strip()]
    pattern_type = pattern_type if pattern_type in {"word", "phrase", "regex"} else "word"
    action = action if action in {"warn", "delete", "mute"} else "warn"
    _validate_filter(clean_pattern, pattern_type, action)
    if action == "mute" and mute_minutes is None:
        mute_minutes = int(settings.DEFAULT_MUTE_DURATION_MINUTES)
    if mute_minutes is not None and (int(mute_minutes) < 1 or int(mute_minutes) > 43200):
        raise ValueError("mute_minutes out of range")
    row = WordFilter(
        group_id=group.id,
        pattern=clean_pattern,
        pattern_type=pattern_type,
        action=action,
        case_insensitive=bool(case_insensitive),
        persian_normalized=bool(persian_normalized),
        is_enabled=bool(enabled),
        category=normalize_category(category),
        phrases=clean_phrases,
        mute_minutes=int(mute_minutes) if mute_minutes is not None else None,
    )
    db.add(row)
    if commit:
        await db.commit()
        await db.refresh(row)
    else:
        await db.flush()
    return row


async def list_filters(db: AsyncSession, group_id: str) -> List[WordFilter]:
    return list(
        (
            await db.execute(
                select(WordFilter)
                .where(WordFilter.group_id == group_id)
                .order_by(WordFilter.created_at.asc())
            )
        )
        .scalars()
        .all()
    )


async def delete_filter(
    db: AsyncSession, group_id: str, *, filter_id: Optional[str] = None, pattern: Optional[str] = None, commit: bool = True
) -> bool:
    stmt = select(WordFilter).where(WordFilter.group_id == group_id)
    if filter_id:
        stmt = stmt.where(WordFilter.id == filter_id)
    elif pattern:
        stmt = stmt.where(func.lower(WordFilter.pattern) == str(pattern).strip().casefold())
    else:
        return False
    row = (await db.execute(stmt)).scalars().first()
    if row is None:
        return False
    await db.delete(row)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return True


async def clear_filters(db: AsyncSession, group_id: str, *, commit: bool = True) -> int:
    result = await db.execute(delete(WordFilter).where(WordFilter.group_id == group_id))
    if commit:
        await db.commit()
    else:
        await db.flush()
    return int(result.rowcount or 0)


CURSE_FILTER_CATEGORY = "insult"
_INBOUND_INDEX_NAMESPACE = "inbound_message_index"
_INBOUND_INDEX_LIMIT = 500
_INBOUND_INDEX_TTL_DAYS = 7


def _match_filter_rows(
    filters: List[WordFilter], text: str
) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    normalized_text = normalize_persian(text)
    lowered = normalized_text.casefold()
    for flt in filters:
        if not flt.is_enabled:
            continue
        candidates = [flt.pattern] + [str(p) for p in (flt.phrases or []) if str(p).strip()]
        ptype = (flt.pattern_type or "word").casefold()
        for candidate in candidates:
            needle = normalize_persian(candidate) if flt.persian_normalized else candidate
            if not flt.case_insensitive:
                hay, pat = normalized_text, needle
            else:
                hay, pat = lowered, needle.casefold()
            try:
                if ptype == "regex":
                    matched = re.search(pat, hay, flags=0 if not flt.case_insensitive else re.IGNORECASE)
                elif ptype == "phrase":
                    matched = pat in hay
                else:
                    # Word boundaries that also work for Persian letters.
                    if re.fullmatch(r"[\w\u0600-\u06FF]+", pat):
                        matched = re.search(
                            rf"(?<![\w\u0600-\u06FF]){re.escape(pat)}(?![\w\u0600-\u06FF])",
                            hay,
                        )
                    else:
                        matched = pat in hay
            except re.error:
                continue
            if matched:
                return {
                    "detected": True,
                    "type": "filter",
                    "category": flt.category or "other",
                    "pattern": flt.pattern,
                    "matched": candidate,
                    "action": flt.action or "warn",
                    "mute_minutes": flt.mute_minutes,
                    "filter_id": flt.id,
                }
    return None


async def match_filters(
    db: AsyncSession,
    group_id: str,
    text: str,
    *,
    category: Optional[str] = None,
    action: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    filters = await list_filters(db, group_id)
    if category:
        wanted = normalize_category(category)
        filters = [f for f in filters if normalize_category(f.category) == wanted]
    if action:
        filters = [f for f in filters if str(f.action or "").casefold() == action.casefold()]
    return _match_filter_rows(filters, text)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def _security_settings(config: Optional[GroupConfig]) -> Dict[str, Any]:
    data = dict(get_feature_settings(config, "security"))
    legacy = getattr(config, "anti_spam", None) if config is not None else None
    if isinstance(legacy, dict) and legacy:
        if legacy.get("enabled"):
            data["anti_spam_enabled"] = True
            data["flood_enabled"] = True
        for key in ("flood_max_messages", "flood_interval_seconds", "action", "mute_minutes"):
            if key in legacy:
                data[key] = legacy[key]
        data["_legacy"] = legacy
    anti_link = getattr(config, "anti_link", None) if config is not None else None
    if isinstance(anti_link, dict):
        data["_anti_link"] = anti_link
    return data


async def detect_violations(
    db: AsyncSession,
    group: Group,
    config: Optional[GroupConfig],
    text: str,
    *,
    user_id: str,
    username: Optional[str] = None,
    message_id: Optional[int] = None,
    message_type: str = "text",
    now: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    moment = _as_utc(now) or _now()
    sec = _security_settings(config)

    match = await match_filters(db, group.id, text or "")
    if match:
        return match

    raw_text = text or ""
    # GIF detection
    if sec.get("gif_enabled") or sec.get("anti_spam_enabled"):
        gif_count = len(_GIF_RE.findall(raw_text)) + (1 if str(message_type).casefold() in {"gif", "animation"} else 0)
        if gif_count >= max(1, int(sec.get("gif_max") or 3)):
            return {
                "detected": True, "type": "gif", "category": "gif",
                "reason": "excessive_gifs", "action": sec.get("action") or "warn",
                "mute_minutes": sec.get("mute_minutes"),
            }

    # Link detection (respecting legacy anti_link whitelist/blacklist)
    urls = _LINK_RE.findall(raw_text)
    anti_link = sec.get("_anti_link") if isinstance(sec.get("_anti_link"), dict) else {}
    link_block_all = bool(anti_link.get("block_all")) and bool(anti_link.get("enabled"))
    if sec.get("link_enabled") or link_block_all:
        whitelist = [str(x).casefold() for x in (anti_link.get("whitelist") or [])]
        blacklist = [str(x).casefold() for x in (anti_link.get("blacklist") or [])]
        suspicious = []
        for url in urls:
            low = url.casefold()
            if any(domain in low for domain in whitelist):
                continue
            if link_block_all or any(domain in low for domain in blacklist) or len(urls) > int(sec.get("link_max") or 3):
                suspicious.append(url)
        if suspicious:
            return {
                "detected": True, "type": "link", "category": "link",
                "reason": "link_policy", "action": sec.get("action") or "delete",
                "mute_minutes": sec.get("mute_minutes"), "urls": suspicious[:10],
            }

    # Ad detection
    if sec.get("ads_enabled"):
        ads_hits = _AD_RE.findall(raw_text)
        phone_hits = _PHONE_RE.findall(raw_text)
        if len(ads_hits) >= 1 and (len(urls) >= 1 or len(phone_hits) >= 1 or len(ads_hits) >= 2):
            return {
                "detected": True, "type": "ads", "category": "ads",
                "reason": "advertisement", "action": sec.get("action") or "delete",
                "mute_minutes": sec.get("mute_minutes"),
            }

    anti_spam_on = bool(sec.get("anti_spam_enabled"))
    if anti_spam_on and user_id:
        # Flood: DB-persisted message timestamps.
        if sec.get("flood_enabled", True):
            window = max(1, int(sec.get("flood_interval_seconds") or settings.SPAM_FLOOD_INTERVAL_SECONDS))
            max_msgs = max(1, int(sec.get("flood_max_messages") or settings.SPAM_FLOOD_MAX_MESSAGES))
            since = moment - timedelta(seconds=window)
            count = (
                await db.execute(
                    select(func.count())
                    .select_from(MessageStat)
                    .where(
                        MessageStat.group_id == group.id,
                        MessageStat.user_id == user_id,
                        MessageStat.date >= since,
                        MessageStat.date <= moment,
                        MessageStat.is_ai_response == False,  # noqa: E712
                    )
                )
            ).scalar() or 0
            if int(count) > max_msgs:
                return {
                    "detected": True, "type": "flood", "category": "flood",
                    "reason": f"flood:{count}/{window}s", "action": sec.get("action") or "warn",
                    "mute_minutes": sec.get("mute_minutes"),
                }
        # Repeat: persisted normalized text fingerprints within a rolling window.
        if sec.get("repeat_enabled", True) and raw_text.strip():
            norm = " ".join(normalize_persian(raw_text).casefold().split())
            digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:40]
            event_key = f"repeat:{group.id}:{user_id}:{digest}"
            window = max(10, int(sec.get("repeat_window_seconds") or 120))
            threshold = max(2, int(sec.get("repeat_threshold") or 3))
            since = moment - timedelta(seconds=window)
            prior = (
                await db.execute(
                    select(func.count())
                    .select_from(ProcessedEvent)
                    .where(
                        ProcessedEvent.event_key == event_key,
                        ProcessedEvent.occurred_at >= since,
                    )
                )
            ).scalar() or 0
            db.add(
                ProcessedEvent(
                    group_id=group.id,
                    event_key=event_key,
                    event_type="repeat_detection",
                    result={"message_id": message_id},
                    occurred_at=moment,
                )
            )
            if int(prior) + 1 >= threshold:
                return {
                    "detected": True, "type": "repeat", "category": "repeat",
                    "reason": f"repeat:{int(prior) + 1}x", "action": sec.get("action") or "warn",
                    "mute_minutes": sec.get("mute_minutes"),
                }
    return None


# ---------------------------------------------------------------------------
# Enforcement
# ---------------------------------------------------------------------------


async def _get_member(db: AsyncSession, group_id: str, user_id: str, username: Optional[str] = None) -> Member:
    member = (
        await db.execute(
            select(Member).where(Member.group_id == group_id, Member.user_id == user_id)
        )
    ).scalar_one_or_none()
    if member is None:
        member = Member(
            group_id=group_id,
            user_id=user_id,
            username=(username or "").lstrip("@") or None,
            status="member",
            herby_role="REGULAR_MEMBER",
            joined_at=_now(),
        )
        db.add(member)
        await db.flush()
    return member


def _enqueue(group: Group, action: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    try:
        queued = bridge_service.enqueue_action(group.id, action, chat_id=group.telegram_id)
        return bool(queued.get("queued")), queued.get("id")
    except Exception:
        return False, None


async def enforce_violation(
    db: AsyncSession,
    group: Group,
    config: Optional[GroupConfig],
    match: Dict[str, Any],
    *,
    text: str = "",
    user_id: str,
    username: Optional[str] = None,
    message_id: Optional[int] = None,
    actor: str = "security",
    now: Optional[datetime] = None,
    commit: bool = False,
) -> Dict[str, Any]:
    moment = _as_utc(now) or _now()
    sec = _security_settings(config)
    violation_type = str(match.get("type") or "filter")[:60]
    category = normalize_category(match.get("category") or violation_type)
    action = str(match.get("action") or sec.get("action") or "warn").casefold()
    if action not in {"warn", "delete", "mute"}:
        action = "warn"
    mute_minutes = match.get("mute_minutes") or sec.get("mute_minutes") or settings.DEFAULT_MUTE_DURATION_MINUTES
    mute_minutes = int(mute_minutes) if str(action) == "mute" else None

    queued_actions: List[Dict[str, Any]] = []
    result_status = "pending"
    detail: Dict[str, Any] = {
        "reason": match.get("reason") or match.get("pattern") or violation_type,
        "category": category,
    }
    if match.get("filter_id"):
        detail["filter_id"] = match.get("filter_id")

    # Warn count always increments.
    member = await _get_member(db, group.id, user_id, username)
    if action == "warn":
        member.warning_count = int(member.warning_count or 0) + 1
        detail["warning_count"] = member.warning_count
        limit = int(sec.get("warn_limit") or settings.DEFAULT_WARN_THRESHOLD)
        warn_action = str(sec.get("warn_action") or "ban").casefold()
        if warn_action not in {"ban", "kick", "mute", "none"}:
            warn_action = "ban"
        if member.warning_count >= limit and warn_action != "none":
            # Reaching the warning ceiling removes (or restricts) the user per
            # the group policy instead of only suggesting it.
            if warn_action == "kick":
                auto_action = {"action": "kick_user", "user_id": user_id}
            elif warn_action == "mute":
                minutes = int(sec.get("mute_minutes") or settings.DEFAULT_MUTE_DURATION_MINUTES)
                until = moment + timedelta(minutes=minutes)
                member.is_restricted = True
                member.restriction_until = until
                auto_action = {
                    "action": "mute_user",
                    "user_id": user_id,
                    "minutes": minutes,
                    "until_date": int(until.timestamp()),
                }
            else:
                auto_action = {"action": "ban_user", "user_id": user_id}
                member.status = "banned"
                db.add(
                    Ban(
                        group_id=group.id,
                        user_id=user_id,
                        banned_by=actor,
                        reason="رسیدن به سقف اخطار",
                        banned_at=moment,
                    )
                )
            ok, outbox_id = _enqueue(group, auto_action)
            queued_actions.append({**auto_action, "queued": ok, "outbox_id": outbox_id})
            detail["auto_removed"] = warn_action
            detail["auto_action"] = auto_action["action"]
            member.warning_count = 0
    if action in {"delete", "mute"} and message_id is not None:
        delete_action = {"action": "delete_message", "message_id": int(message_id)}
        ok, outbox_id = _enqueue(group, delete_action)
        queued_actions.append({**delete_action, "queued": ok, "outbox_id": outbox_id})
        if ok:
            detail["delete_outbox_id"] = outbox_id
        # Mark local stat row deleted/spam.
        stat = (
            await db.execute(
                select(MessageStat).where(
                    MessageStat.group_id == group.id,
                    MessageStat.message_id == int(message_id),
                )
            )
        ).scalars().first()
        if stat is not None:
            stat.is_spam = True
            if action == "delete":
                stat.is_deleted = True

    if action == "mute":
        until = moment + timedelta(minutes=int(mute_minutes or settings.DEFAULT_MUTE_DURATION_MINUTES))
        member.is_restricted = True
        member.restriction_until = until
        db.add(
            Restriction(
                group_id=group.id,
                user_id=user_id,
                restriction_type="mute",
                until_date=until,
                created_by=actor,
                reason=str(detail.get("reason") or "violation")[:300],
            )
        )
        mute_action = {
            "action": "mute_user",
            "user_id": user_id,
            "minutes": int(mute_minutes or settings.DEFAULT_MUTE_DURATION_MINUTES),
            "until_date": int(until.timestamp()),
        }
        ok, outbox_id = _enqueue(group, mute_action)
        queued_actions.append({**mute_action, "queued": ok, "outbox_id": outbox_id})
        if ok:
            detail["mute_outbox_id"] = outbox_id
        detail["mute_until"] = until.isoformat()

    # Moderation log (honest pending status until bridge result).
    log = ModerationLog(
        group_id=group.id,
        actor_user_id=str(actor)[:100],
        target_user_id=user_id,
        target_message_id=message_id,
        action=action if action != "warn" else "warn",
        reason=str(detail.get("reason") or violation_type)[:300],
        duration_minutes=mute_minutes,
        expires_at=member.restriction_until if action == "mute" else None,
        status=result_status if queued_actions else "success",
        result={"queued_actions": queued_actions},
        platform="eitaa",
        username=username,
        log_metadata={"violation_type": violation_type, "category": category, "source": "security"},
    )
    db.add(log)

    violation = SecurityViolation(
        group_id=group.id,
        user_id=user_id,
        username=username,
        violation_type=violation_type,
        message_id=message_id,
        action=action,
        duration_minutes=mute_minutes,
        result="pending" if queued_actions else "success",
        detail={**detail, "category": category, "queued_actions": queued_actions},
        occurred_at=moment,
    )
    db.add(violation)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return {
        "detected": True,
        "type": violation_type,
        "category": category,
        "action": action,
        "mute_minutes": mute_minutes,
        "violation_id": violation.id,
        "status": violation.result,
        "detail": detail,
        "actions": queued_actions,
    }


async def evaluate_and_enforce(
    db: AsyncSession,
    group: Group,
    config: Optional[GroupConfig],
    text: str,
    *,
    user_id: str,
    username: Optional[str] = None,
    message_id: Optional[int] = None,
    message_type: str = "text",
    now: Optional[datetime] = None,
    commit: bool = False,
) -> Optional[Dict[str, Any]]:
    cfg = config or await get_config(db, group)
    match = await detect_violations(
        db,
        group,
        cfg,
        text,
        user_id=user_id,
        username=username,
        message_id=message_id,
        message_type=message_type,
        now=now,
    )
    if not match:
        return None
    return await enforce_violation(
        db,
        group,
        cfg,
        match,
        text=text,
        user_id=user_id,
        username=username,
        message_id=message_id,
        now=now,
        commit=commit,
    )


async def violation_history(
    db: AsyncSession,
    group_id: str,
    *,
    violation_type: Optional[str] = None,
    user_id: Optional[str] = None,
    limit: int = 100,
) -> List[SecurityViolation]:
    stmt = select(SecurityViolation).where(SecurityViolation.group_id == group_id)
    if violation_type:
        stmt = stmt.where(SecurityViolation.violation_type == normalize_category(violation_type))
    if user_id:
        stmt = stmt.where(SecurityViolation.user_id == user_id)
    stmt = stmt.order_by(SecurityViolation.occurred_at.desc()).limit(max(1, min(limit, 500)))
    return list((await db.execute(stmt)).scalars().all())


# ---------------------------------------------------------------------------
# Bounded inbound text index (no schema change; stored in ServiceCache)
# ---------------------------------------------------------------------------


async def _get_inbound_index_row(
    db: AsyncSession, group_id: str
) -> Optional[ServiceCache]:
    return (
        await db.execute(
            select(ServiceCache).where(
                ServiceCache.namespace == _INBOUND_INDEX_NAMESPACE,
                ServiceCache.cache_key == str(group_id),
            )
        )
    ).scalar_one_or_none()


async def record_inbound_message(
    db: AsyncSession,
    group_id: str,
    *,
    message_id: Optional[int],
    text: str,
    user_id: Optional[str] = None,
    occurred_at: Optional[datetime] = None,
    commit: bool = False,
) -> bool:
    """Remember recent inbound group text for later word cleanup.

    Only the latest ``_INBOUND_INDEX_LIMIT`` messages per group are kept for
    ``_INBOUND_INDEX_TTL_DAYS`` days in the existing ``service_cache`` table.
    Message text is never logged.
    """

    clean_text = (text or "").strip()
    if message_id is None or not clean_text:
        return False
    moment = _as_utc(occurred_at) or _now()
    row = await _get_inbound_index_row(db, group_id)
    existing = list((row.payload or {}).get("messages") or []) if row is not None else []
    cutoff = moment - timedelta(days=_INBOUND_INDEX_TTL_DAYS)
    kept: List[Dict[str, Any]] = []
    for item in existing:
        if not isinstance(item, dict):
            continue
        try:
            at = datetime.fromisoformat(str(item.get("at")))
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
        except Exception:
            at = moment
        if at < cutoff:
            continue
        if str(item.get("message_id")) == str(int(message_id)):
            continue
        kept.append(item)
    kept.append(
        {
            "message_id": int(message_id),
            "text": clean_text[:4000],
            "user_id": str(user_id)[:100] if user_id else None,
            "at": moment.isoformat(),
            "deleted": False,
        }
    )
    payload = {"messages": kept[-_INBOUND_INDEX_LIMIT:], "updated_at": moment.isoformat()}
    expires = moment + timedelta(days=_INBOUND_INDEX_TTL_DAYS)
    if row is None:
        row = ServiceCache(
            namespace=_INBOUND_INDEX_NAMESPACE,
            cache_key=str(group_id),
            payload=payload,
            provider="herby_index",
            expires_at=expires,
            fetched_at=moment,
        )
        db.add(row)
    else:
        row.payload = payload
        row.expires_at = expires
        row.fetched_at = moment
    if commit:
        await db.commit()
    else:
        await db.flush()
    return True


async def list_inbound_messages(
    db: AsyncSession, group_id: str, *, limit: int = _INBOUND_INDEX_LIMIT
) -> List[Dict[str, Any]]:
    row = await _get_inbound_index_row(db, group_id)
    if row is None:
        return []
    items = [
        item
        for item in list((row.payload or {}).get("messages") or [])
        if isinstance(item, dict) and item.get("message_id") is not None
    ]
    return items[-max(1, min(int(limit), _INBOUND_INDEX_LIMIT)):]


async def get_curse_filters(db: AsyncSession, group_id: str) -> List[WordFilter]:
    """Enabled dashboard-managed curse/obscenity filters for one group."""

    return [
        f
        for f in await list_filters(db, group_id)
        if f.is_enabled
        and normalize_category(f.category) == CURSE_FILTER_CATEGORY
        and (f.action or "").casefold() == "delete"
    ]


async def list_cleanup_words(db: AsyncSession, group_id: str) -> List[WordFilter]:
    """All filter/cleanup words (dashboard curse list) for one group, any state."""

    return [
        f
        for f in await list_filters(db, group_id)
        if normalize_category(f.category) == CURSE_FILTER_CATEGORY
    ]


def _word_cmd_norm(text: str) -> str:
    """Fold Persian variants/case for command keyword matching."""

    out = (text or "").strip()
    out = out.replace("ي", "ی").replace("ك", "ک").replace("ۀ", "ه")
    out = re.sub(r"[\u064B-\u0652\u0640]", "", out)
    out = out.replace("\u200c", " ").replace("\u200e", "").replace("\u200f", "")
    out = re.sub(r"\s+", " ", out)
    return out.casefold()


def parse_cleanup_word_command(text: str) -> Optional[Dict[str, Any]]:
    """Parse an in-chat command for the filter/cleanup word list (admin only).

    Returns ``{"op": "add"|"remove"|"list", "word": ...}`` or ``None``.  These
    manage the same list as the dashboard curse-words feature and the
    «پاک‌سازی کلمه» command (``word_filters`` with category ``insult`` and
    action ``delete``).  Recognised forms::

        لیست کلمات فیلتر / کلمات فیلتر / لیست کلمات پاکسازی     -> list
        کلمه فیلتر <w> / کلمه پاکسازی <w> / اضافه کردن کلمه فیلتر <w> -> add
        حذف کلمه فیلتر <w> / حذف کلمه پاکسازی <w>                -> remove
    """

    raw = (text or "").strip()
    if not raw:
        return None
    low = _word_cmd_norm(raw)
    if not (("کلمه" in low or "کلمات" in low) and ("فیلتر" in low or "پاکسازی" in low)):
        return None

    # --- remove one ---
    m = re.fullmatch(
        r"(?:حذف|برداشتن|لغو|پاک کردن)\s+(?:کلمه|کلمات)\s*(?:فیلتر|پاکسازی)(?:\s+شده)?\s+(.+)",
        low,
    )
    if m:
        word = re.sub(r"\s+(?:را|رو)$", "", m.group(1).strip()).strip()
        if word:
            return {"op": "remove", "word": word}

    # --- list ---
    if (
        re.fullmatch(
            r"(?:لیست|نمایش|فهرست|همه)\s*(?:ی?\s*)?(?:کلمات|کلمه)\s*(?:فیلتر|پاکسازی)(?:\s+شده)?",
            low,
        )
        or re.fullmatch(r"کلمات\s*(?:فیلتر|پاکسازی)(?:\s+شده)?", low)
        or re.fullmatch(r"لیست\s*(?:فیلتر\s+و\s+پاکسازی|کلمات\s+فیلتر\s+شده)", low)
    ):
        return {"op": "list"}

    # --- add one ---
    m = re.fullmatch(
        r"(?:اضافه کردن|اضافه|افزودن|بگذار|بذار)?\s*(?:کلمه)\s*(?:فیلتر|پاکسازی)(?:\s+شده)?\s+(.+)",
        low,
    )
    if m:
        word = re.sub(r"\s+(?:را|رو)$", "", m.group(1).strip()).strip()
        if word:
            return {"op": "add", "word": word}
    return None


def curse_word_action(filters: List[WordFilter]) -> Dict[str, Any]:
    """Build the bridge action that scans the whole chat for curse words."""

    specs: List[Dict[str, Any]] = []
    words: List[str] = []
    for flt in filters:
        pattern = str(flt.pattern or "").strip()
        if not pattern:
            continue
        if pattern not in words:
            words.append(pattern)
        specs.append(
            {
                "pattern": pattern,
                "phrases": [str(p) for p in (flt.phrases or []) if str(p).strip()],
                "pattern_type": str(flt.pattern_type or "word"),
                "case_insensitive": bool(flt.case_insensitive),
                "persian_normalized": bool(flt.persian_normalized),
            }
        )
    return {"action": "cleanup_curse_words", "words": words, "filters": specs}


async def cleanup_curse_messages(
    db: AsyncSession,
    group: Group,
    *,
    actor_user_id: Optional[str] = None,
    commit: bool = False,
) -> CleanupReport:
    """Queue full-chat curse-word cleanup through the Eitaa Web bridge.

    The dashboard-maintained list is stored in ``word_filters`` with category
    ``insult`` and action ``delete``.  The bridge scans the entire group
    history from the beginning and deletes every matching message; real
    deletion is only confirmed by the bridge result, never by this queue row.
    """

    filters = await get_curse_filters(db, group.id)
    indexed = await list_inbound_messages(db, group.id)
    action = curse_word_action(filters)
    queued_detail: Dict[str, Any] = {}
    if not filters:
        status = "no_filters"
    elif not action.get("words"):
        status = "no_filters"
    else:
        try:
            item = bridge_service.enqueue_action(
                group.id, action, chat_id=group.telegram_id
            )
            ok = bool(item.get("queued"))
            queued_detail = {
                "queued": ok,
                "outbox_id": item.get("id"),
                "queued_not_delivered": ok,
                "error": item.get("error"),
            }
            status = "pending_bridge" if ok else "queue_failed"
        except Exception as exc:
            queued_detail = {"queued": False, "queued_not_delivered": False, "error": str(exc)}
            status = "queue_failed"

    report = CleanupReport(
        group_id=group.id,
        category="curse_words",
        scanned=0,
        deleted=0,
        failed=0,
        status=status,
        actor_user_id=str(actor_user_id)[:100] if actor_user_id else None,
        detail={
            "full_history": True,
            "action": action if filters else None,
            "filters_count": len(filters),
            "words_count": len(action.get("words") or []),
            "indexed_count": len(indexed),
            "candidate_count": 0,
            "matched_count": 0,
            "queued_message_count": 0,
            "queued_not_delivered": bool(queued_detail.get("queued")),
            "queued": queued_detail,
            "note": (
                "کل تاریخچه گروه از ابتدا توسط پل ایتا بررسی می‌شود؛ "
                "حذف قطعی فقط با نتیجه موفق پل تأیید می‌شود."
            ),
        },
    )
    db.add(
        ModerationLog(
            group_id=group.id,
            actor_user_id=str(actor_user_id or "system")[:100],
            action="cleanup",
            target_message_id=None,
            reason="cleanup:curse_words",
            status=(
                "pending"
                if status == "pending_bridge"
                else "failed"
                if status == "queue_failed"
                else "success"
            ),
            result={
                "queued": queued_detail,
                "category": "curse_words",
                "full_history": True,
                "filters_count": len(filters),
                "words_count": len(action.get("words") or []),
            },
            platform="eitaa",
        )
    )
    db.add(report)
    if commit:
        await db.commit()
        await db.refresh(report)
    else:
        await db.flush()
    return report


# ---------------------------------------------------------------------------
# Cleanup reports (confirmation required)
# ---------------------------------------------------------------------------


async def cleanup_messages(
    db: AsyncSession,
    group: Group,
    *,
    category: str = "all",
    range_start: Optional[datetime] = None,
    range_end: Optional[datetime] = None,
    confirm: bool = False,
    actor_user_id: Optional[str] = None,
    message_ids: Optional[List[int]] = None,
    amount: Optional[int] = None,
    commit: bool = False,
) -> CleanupReport:
    cat = normalize_category(category)
    start = _as_utc(range_start)
    end = _as_utc(range_end)
    if start and end and start > end:
        raise ValueError("range_start must be before range_end")

    stmt = select(MessageStat).where(MessageStat.group_id == group.id)
    if start is not None:
        stmt = stmt.where(MessageStat.date >= start)
    if end is not None:
        stmt = stmt.where(MessageStat.date <= end)
    if cat in {"spam", "ads"}:
        stmt = stmt.where(MessageStat.is_spam == True)  # noqa: E712
    elif cat == "repeat":
        stmt = stmt.where(MessageStat.message_type == "repeat")
    elif cat == "gif":
        stmt = stmt.where(MessageStat.message_type == "gif")
    elif cat == "link":
        stmt = stmt.where(MessageStat.is_spam == True)  # noqa: E712
    rows = list((await db.execute(stmt.limit(5000))).scalars().all())
    scanned = len(rows)
    ids = list(message_ids or [row.message_id for row in rows if row.message_id is not None])
    ids = list(dict.fromkeys(int(x) for x in ids))[:500]

    report = CleanupReport(
        group_id=group.id,
        category=cat,
        range_start=start,
        range_end=end,
        scanned=scanned,
        deleted=0,
        failed=0,
        status="awaiting_confirmation",
        actor_user_id=str(actor_user_id)[:100] if actor_user_id else None,
        detail={"candidate_message_ids": ids[:100], "candidate_count": len(ids), "confirmed": bool(confirm)},
    )
    if not confirm:
        db.add(report)
        if commit:
            await db.commit()
            await db.refresh(report)
        else:
            await db.flush()
        return report

    queued: List[Dict[str, Any]] = []
    if ids:
        # Queue targeted deletion in bounded batches for the bridge.
        for chunk_start in range(0, len(ids), 100):
            chunk = ids[chunk_start:chunk_start + 100]
            action = {"action": "delete_message", "message_ids": chunk}
            try:
                item = bridge_service.enqueue_action(group.id, action, chat_id=group.telegram_id)
                queued.append({"ids": chunk, "queued": bool(item.get("queued")), "outbox_id": item.get("id")})
            except Exception as exc:
                queued.append({"ids": chunk, "queued": False, "error": str(exc)})
    elif amount:
        action = {"action": "purge_messages", "amount": max(1, min(100000, int(amount)))}
        try:
            item = bridge_service.enqueue_action(group.id, action, chat_id=group.telegram_id)
            queued.append({"amount": action["amount"], "queued": bool(item.get("queued")), "outbox_id": item.get("id")})
        except Exception as exc:
            queued.append({"amount": action["amount"], "queued": False, "error": str(exc)})

    ok = bool(queued) and all(item.get("queued") for item in queued)
    report.status = "pending_bridge" if ok else ("no_candidates" if not queued else "queue_failed")
    report.detail = {
        "candidate_count": len(ids),
        "confirmed": True,
        "queued": queued,
        "queued_not_delivered": bool(ok),
    }
    if ok:
        for stat in rows:
            if stat.message_id in set(ids):
                stat.is_deleted = True
    db.add(
        ModerationLog(
            group_id=group.id,
            actor_user_id=str(actor_user_id or "system")[:100],
            action="cleanup",
            target_message_id=None,
            reason=f"cleanup:{cat}",
            status="pending" if ok else "failed",
            result={"queued": queued, "category": cat, "candidate_count": len(ids)},
            platform="eitaa",
        )
    )
    db.add(report)
    if commit:
        await db.commit()
        await db.refresh(report)
    else:
        await db.flush()
    return report


async def update_security_settings(
    db: AsyncSession, group: Group, config: GroupConfig, updates: Dict[str, Any], *, commit: bool = True
) -> Dict[str, Any]:
    clean = {k: v for k, v in (updates or {}).items() if k in get_feature_settings(config, "security") or k in {
        "anti_spam_enabled", "flood_enabled", "flood_max_messages", "flood_interval_seconds",
        "repeat_enabled", "repeat_threshold", "repeat_window_seconds", "gif_enabled", "gif_max",
        "ads_enabled", "link_enabled", "link_max", "action", "mute_minutes", "warn_limit",
        "warn_action", "delete_violation", "categories",
    }}
    result = update_feature_settings(config, "security", clean)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return result
