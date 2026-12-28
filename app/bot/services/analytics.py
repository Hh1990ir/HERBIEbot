"""Time-zone aware group analytics (Part 04).

Ranges are computed in the group's configured timezone (default Asia/Tehran)
and converted to UTC for database comparisons.  All metrics come from real
rows in ``message_stats``, ``members``, ``member_events``,
``security_violations`` and ``moderation_logs`` — no synthetic numbers.
"""

from __future__ import annotations

import copy
import csv
import io
import json
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services import calendar_service
from app.bot.services.feature_settings import get_feature_settings, update_feature_settings
from app.models.features import ActivityLog, MemberEvent
from app.models.group import Group, GroupConfig
from app.models.member import Member
from app.models.message import MessageStat
from app.models.moderation import ModerationLog, Restriction
from app.models.part10 import SecurityViolation

RANGE_ALIASES = {
    "24h": "24h", "24": "24h", "day": "24h", "۱روز": "24h", "یکروز": "24h",
    "امروز": "today", "today": "today",
    "هفته": "week", "اینهفته": "week", "week": "week", "7d": "week",
    "ماه": "month", "اینماه": "month", "month": "month", "30d": "month",
    "سال": "year", "امسال": "year", "year": "year", "365d": "year",
    "دلخواه": "custom", "سفارشی": "custom", "custom": "custom",
}


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _zone(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo(str(name or "Asia/Tehran"))
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Asia/Tehran")


def analytics_timezone(config: Optional[GroupConfig]) -> str:
    prefs = getattr(config, "stats_prefs", None) if config is not None else None
    tz_name = ""
    if isinstance(prefs, dict):
        tz_name = str(prefs.get("timezone") or (prefs.get("settings") or {}).get("timezone") or "")
    if not tz_name:
        tz_name = str(get_feature_settings(config, "analytics").get("timezone") or "Asia/Tehran")
    return tz_name


def resolve_range(
    range_key: str = "24h",
    *,
    timezone_name: str = "Asia/Tehran",
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    zone = _zone(timezone_name)
    moment = _as_utc(now) or datetime.now(timezone.utc)
    key = RANGE_ALIASES.get(str(range_key or "24h").strip().casefold(), "24h")
    local_now = moment.astimezone(zone)
    if key == "custom" or start is not None or end is not None:
        s = _as_utc(start) if start is not None else moment - timedelta(hours=24)
        e = _as_utc(end) if end is not None else moment
        if isinstance(start, datetime) and start.tzinfo is None:
            s = start.replace(tzinfo=zone).astimezone(timezone.utc)
        if isinstance(end, datetime) and end.tzinfo is None:
            e = end.replace(tzinfo=zone).astimezone(timezone.utc)
        if s is None or e is None:
            s, e = moment - timedelta(hours=24), moment
        if e < s:
            s, e = e, s
        key = "custom"
    elif key == "24h":
        e = moment
        s = moment - timedelta(hours=24)
    elif key == "today":
        start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        s = start_local.astimezone(timezone.utc)
        e = moment
    elif key == "week":
        # Iranian week starts Saturday.
        days_since_saturday = (local_now.weekday() - 5) % 7
        start_local = (local_now - timedelta(days=days_since_saturday)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        s = start_local.astimezone(timezone.utc)
        e = moment
    elif key == "month":
        start_local = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        s = start_local.astimezone(timezone.utc)
        e = moment
    elif key == "year":
        jy = calendar_service.gregorian_to_jalali(
            local_now.year, local_now.month, local_now.day
        )[0]
        gy, gm, gd = calendar_service.jalali_to_gregorian(jy, 1, 1)
        start_local = datetime(gy, gm, gd, 0, 0, tzinfo=zone)
        s = start_local.astimezone(timezone.utc)
        e = moment
    else:
        e = moment
        s = moment - timedelta(hours=24)
    span = max(e - s, timedelta(seconds=1))
    prev_end = s
    prev_start = s - span
    return {
        "key": key,
        "timezone": timezone_name,
        "start": s,
        "end": e,
        "prev_start": prev_start,
        "prev_end": prev_end,
        "days": max(span.total_seconds() / 86400.0, 1 / 86400.0),
        "hours": max(span.total_seconds() / 3600.0, 1 / 3600.0),
    }


def _in_range(value: Optional[datetime], start: datetime, end: datetime) -> bool:
    moment = _as_utc(value)
    return moment is not None and start <= moment <= end


def _change(current: float, previous: float) -> Optional[float]:
    if previous == 0:
        if current == 0:
            return 0.0
        return None
    return round(((current - previous) / previous) * 100.0, 1)


def _member_display(member: Optional[Member], fallback: str = "") -> str:
    if member is None:
        return fallback or "نامشخص"
    name = " ".join(filter(None, [member.first_name, member.last_name])).strip()
    username = f"@{member.username.lstrip('@')}" if member.username else ""
    if name and username:
        return f"{name} ({username})"
    return name or username or member.user_id or fallback or "نامشخص"


def _bucket_labels(start: datetime, end: datetime, zone: ZoneInfo) -> Tuple[List[str], List[str]]:
    labels: List[str] = []
    keys: List[str] = []
    local_start = start.astimezone(zone)
    local_end = end.astimezone(zone)
    if (end - start).total_seconds() <= 2 * 86400:
        cursor = local_start.replace(minute=0, second=0, microsecond=0)
        while cursor <= local_end and len(labels) < 72:
            keys.append(cursor.strftime("%Y-%m-%d %H"))
            labels.append(cursor.strftime("%m-%d %H:00"))
            cursor += timedelta(hours=1)
    else:
        cursor = local_start.replace(hour=0, minute=0, second=0, microsecond=0)
        while cursor <= local_end and len(labels) < 400:
            keys.append(cursor.strftime("%Y-%m-%d"))
            labels.append(cursor.strftime("%m-%d"))
            cursor += timedelta(days=1)
    return keys, labels


async def collect_analytics(
    db: AsyncSession,
    group: Group,
    config: Optional[GroupConfig] = None,
    *,
    range_key: str = "24h",
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    tz_name = analytics_timezone(config)
    zone = _zone(tz_name)
    period = resolve_range(
        range_key, timezone_name=tz_name, start=start, end=end, now=now
    )
    s, e = period["start"], period["end"]
    ps, pe = period["prev_start"], period["prev_end"]

    stats = list(
        (
            await db.execute(select(MessageStat).where(MessageStat.group_id == group.id))
        )
        .scalars()
        .all()
    )
    cur_stats = [row for row in stats if _in_range(row.date, s, e)]
    prev_stats = [row for row in stats if _in_range(row.date, ps, pe)]
    human_cur = [row for row in cur_stats if not getattr(row, "is_ai_response", False) and row.user_id != "herby"]
    human_prev = [row for row in prev_stats if not getattr(row, "is_ai_response", False) and row.user_id != "herby"]
    cur_users = {row.user_id for row in human_cur if row.user_id}
    prev_users = {row.user_id for row in human_prev if row.user_id}

    members = list(
        (await db.execute(select(Member).where(Member.group_id == group.id)))
        .scalars()
        .all()
    )
    member_by_id = {str(m.user_id): m for m in members}
    active_members = [m for m in members if (m.status or "member") not in {"left", "banned"}]
    total_members = len(active_members) if active_members else len(members)

    events = list(
        (await db.execute(select(MemberEvent).where(MemberEvent.group_id == group.id)))
        .scalars()
        .all()
    )
    joins_cur = {
        str(ev.user_id)
        for ev in events
        if (ev.event or "").casefold() in {"member_join", "join", "new_member"}
        and _in_range(ev.occurred_at or ev.created_at, s, e)
    } | {
        str(m.user_id)
        for m in members
        if _in_range(m.joined_at, s, e)
    }
    joins_prev = {
        str(ev.user_id)
        for ev in events
        if (ev.event or "").casefold() in {"member_join", "join", "new_member"}
        and _in_range(ev.occurred_at or ev.created_at, ps, pe)
    } | {
        str(m.user_id)
        for m in members
        if _in_range(m.joined_at, ps, pe)
    }
    leaves_cur = {
        str(ev.user_id)
        for ev in events
        if (ev.event or "").casefold() in {"member_leave", "leave", "left"}
        and _in_range(ev.occurred_at or ev.created_at, s, e)
    } | {
        str(m.user_id)
        for m in members
        if _in_range(m.left_at, s, e)
    }
    leaves_prev = {
        str(ev.user_id)
        for ev in events
        if (ev.event or "").casefold() in {"member_leave", "leave", "left"}
        and _in_range(ev.occurred_at or ev.created_at, ps, pe)
    } | {
        str(m.user_id)
        for m in members
        if _in_range(m.left_at, ps, pe)
    }

    violations = list(
        (
            await db.execute(
                select(SecurityViolation).where(SecurityViolation.group_id == group.id)
            )
        )
        .scalars()
        .all()
    )
    violations_cur = [v for v in violations if _in_range(v.occurred_at, s, e)]
    violations_prev = [v for v in violations if _in_range(v.occurred_at, ps, pe)]

    mod_logs = list(
        (
            await db.execute(
                select(ModerationLog).where(ModerationLog.group_id == group.id)
            )
        )
        .scalars()
        .all()
    )
    mods_cur = [m for m in mod_logs if _in_range(m.created_at, s, e)]
    mods_prev = [m for m in mod_logs if _in_range(m.created_at, ps, pe)]
    restrictions_cur = [
        m for m in mods_cur if (m.action or "").casefold() in {"mute", "ban", "restrict", "kick"}
    ]
    restrictions_prev = [
        m for m in mods_prev if (m.action or "").casefold() in {"mute", "ban", "restrict", "kick"}
    ]

    deleted_cur = sum(1 for row in cur_stats if row.is_deleted) + sum(
        1 for m in mods_cur if (m.action or "").casefold() in {"delete", "cleanup", "purge"}
    )
    deleted_prev = sum(1 for row in prev_stats if row.is_deleted) + sum(
        1 for m in mods_prev if (m.action or "").casefold() in {"delete", "cleanup", "purge"}
    )

    # Hour/day buckets in local timezone.
    hour_counts: Counter[int] = Counter()
    day_counts: Counter[int] = Counter()
    bucket_map: Dict[str, int] = defaultdict(int)
    bucket_users: Dict[str, set] = defaultdict(set)
    day_join_counts: Dict[str, int] = defaultdict(int)
    day_leave_counts: Dict[str, int] = defaultdict(int)
    type_counts: Counter[str] = Counter()
    bucket_keys, bucket_labels = _bucket_labels(s, e, zone)
    is_hourly = len(bucket_keys) > 0 and len(bucket_keys[0]) == 13

    for row in cur_stats:
        local_dt = _as_utc(row.date).astimezone(zone)
        hour_counts[local_dt.hour] += 1
        day_counts[local_dt.weekday()] += 1
        key = local_dt.strftime("%Y-%m-%d %H") if is_hourly else local_dt.strftime("%Y-%m-%d")
        bucket_map[key] += 1
        if row.user_id:
            bucket_users[key].add(row.user_id)
        type_counts[row.message_type or "text"] += 1

    # Member activity table.
    per_user_msgs: Counter[str] = Counter()
    per_user_deleted: Counter[str] = Counter()
    per_user_last: Dict[str, datetime] = {}
    per_user_days: Dict[str, set] = defaultdict(set)
    for row in human_cur:
        uid = str(row.user_id)
        per_user_msgs[uid] += 1
        if row.is_deleted:
            per_user_deleted[uid] += 1
        moment = _as_utc(row.date)
        if moment is not None:
            if uid not in per_user_last or moment > per_user_last[uid]:
                per_user_last[uid] = moment
            per_user_days[uid].add(moment.astimezone(zone).strftime("%Y-%m-%d"))
    per_user_warns: Counter[str] = Counter()
    for ev in violations_cur:
        if ev.user_id:
            per_user_warns[str(ev.user_id)] += 1
    member_activity: List[Dict[str, Any]] = []
    activity_users = set(per_user_msgs) | cur_users | set(per_user_warns)
    for uid in activity_users:
        m = member_by_id.get(uid)
        member_activity.append(
            {
                "user_id": uid,
                "name": _member_display(m, uid),
                "username": (m.username if m else None),
                "messages": per_user_msgs.get(uid, 0),
                "deleted": per_user_deleted.get(uid, 0),
                "active_days": len(per_user_days.get(uid, set())),
                "violations": per_user_warns.get(uid, 0),
                "warnings": int(m.warning_count or 0) if m else 0,
                "reputation": int(m.reputation_score or 0) if m else 0,
                "role": m.herby_role if m else "REGULAR_MEMBER",
                "last_seen": (
                    per_user_last.get(uid).isoformat() if uid in per_user_last else None
                ),
            }
        )

    total_messages = len(cur_stats)
    total_human = len(human_cur)
    total_prev = len(prev_stats)
    peak_hour = max(hour_counts.items(), key=lambda item: item[1])[0] if hour_counts else None
    peak_day = max(day_counts.items(), key=lambda item: item[1])[0] if day_counts else None
    weekday_names = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه", "شنبه", "یک‌شنبه"]
    days_in_range = max(1.0, period["days"])
    avg_per_day = round(total_messages / days_in_range, 1)
    active_count = len(cur_users)
    msgs_per_member = round(total_human / max(active_count or 1, 1), 1)
    inactive_members = max(0, total_members - active_count)

    current_metrics = {
        "messages": total_messages,
        "human_messages": total_human,
        "ai_responses": sum(1 for row in cur_stats if getattr(row, "is_ai_response", False)),
        "active_users": active_count,
        "new_members": len(joins_cur),
        "left_members": len(leaves_cur),
        "deleted_messages": deleted_cur,
        "violations": len(violations_cur),
        "restrictions": len(restrictions_cur),
        "msgs_per_member": msgs_per_member,
        "inactive_members": inactive_members,
        "total_members": total_members,
        "avg_per_day": avg_per_day,
    }
    previous_metrics = {
        "messages": total_prev,
        "human_messages": len(human_prev),
        "active_users": len(prev_users),
        "new_members": len(joins_prev),
        "left_members": len(leaves_prev),
        "deleted_messages": deleted_prev,
        "violations": len(violations_prev),
        "restrictions": len(restrictions_prev),
    }
    changes = {
        key: _change(float(current_metrics.get(key, 0)), float(previous_metrics.get(key, 0)))
        for key in previous_metrics
    }

    # Eight chart datasets.
    hour_labels = [f"{h:02d}" for h in range(24)]
    hour_data = [hour_counts.get(h, 0) for h in range(24)]
    day_labels = ["شنبه", "یک‌شنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه"]
    day_data = [day_counts.get((i + 5) % 7, 0) for i in range(7)]
    violation_types = Counter((v.violation_type or "other") for v in violations_cur)
    action_types = Counter((m.action or "other") for m in mods_cur)

    join_bucket: Dict[str, int] = defaultdict(int)
    leave_bucket: Dict[str, int] = defaultdict(int)
    for ev in events:
        event_name = (ev.event or "").casefold()
        moment = _as_utc(ev.occurred_at or ev.created_at)
        if moment is None or not (s <= moment <= e):
            continue
        key = moment.astimezone(zone).strftime("%Y-%m-%d %H") if is_hourly else moment.astimezone(zone).strftime("%Y-%m-%d")
        if event_name in {"member_join", "join", "new_member"}:
            join_bucket[key] += 1
        elif event_name in {"member_leave", "leave", "left"}:
            leave_bucket[key] += 1

    charts = {
        "messages_over_time": {
            "type": "line",
            "labels": bucket_labels,
            "datasets": [{"label": "پیام‌ها", "data": [bucket_map.get(k, 0) for k in bucket_keys]}],
        },
        "active_users_over_time": {
            "type": "line",
            "labels": bucket_labels,
            "datasets": [{"label": "کاربران فعال", "data": [len(bucket_users.get(k, set())) for k in bucket_keys]}],
        },
        "message_types": {
            "type": "doughnut",
            "labels": list(type_counts.keys()) or ["بدون داده"],
            "datasets": [{"label": "نوع پیام", "data": list(type_counts.values()) or [0]}],
        },
        "peak_hours": {
            "type": "bar",
            "labels": hour_labels,
            "datasets": [{"label": "پیام در ساعت", "data": hour_data}],
        },
        "peak_days": {
            "type": "bar",
            "labels": day_labels,
            "datasets": [{"label": "پیام در روز هفته", "data": day_data}],
        },
        "violations_by_type": {
            "type": "bar",
            "labels": list(violation_types.keys()) or ["بدون تخلف"],
            "datasets": [{"label": "تخلفات", "data": list(violation_types.values()) or [0]}],
        },
        "joins_leaves": {
            "type": "bar",
            "labels": bucket_labels,
            "datasets": [
                {"label": "ورود", "data": [join_bucket.get(k, 0) for k in bucket_keys]},
                {"label": "خروج", "data": [leave_bucket.get(k, 0) for k in bucket_keys]},
            ],
        },
        "moderation_actions": {
            "type": "doughnut",
            "labels": list(action_types.keys()) or ["بدون اقدام"],
            "datasets": [{"label": "اقدامات مدیریتی", "data": list(action_types.values()) or [0]}],
        },
    }

    return {
        "group_id": group.id,
        "group_title": group.title,
        "range": {
            "key": period["key"],
            "start": s.isoformat(),
            "end": e.isoformat(),
            "prev_start": ps.isoformat(),
            "prev_end": pe.isoformat(),
            "timezone": tz_name,
        },
        "metrics": current_metrics,
        "previous": previous_metrics,
        "changes": changes,
        "messages": total_messages,
        "active_users": active_count,
        "new_members": len(joins_cur),
        "left_members": len(leaves_cur),
        "deleted": deleted_cur,
        "violations": len(violations_cur),
        "restrictions": len(restrictions_cur),
        "msgs_per_member": msgs_per_member,
        "inactive_members": inactive_members,
        "peak_hour": peak_hour,
        "peak_hour_label": f"{peak_hour:02d}:00" if peak_hour is not None else None,
        "peak_day": peak_day,
        "peak_day_label": weekday_names[peak_day] if peak_day is not None else None,
        "avg_per_day": avg_per_day,
        "hourly": hour_data,
        "weekday": day_data,
        "member_activity": member_activity,
        "charts": charts,
    }


async def member_activity_report(
    db: AsyncSession,
    group: Group,
    config: Optional[GroupConfig] = None,
    *,
    range_key: str = "24h",
    sort_by: str = "messages",
    order: str = "desc",
    limit: int = 20,
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    data = await collect_analytics(
        db, group, config, range_key=range_key, start=start, end=end
    )
    rows = list(data["member_activity"])
    sort_key = sort_by if sort_by in {
        "messages", "active_days", "violations", "warnings", "reputation", "name", "last_seen"
    } else "messages"
    reverse = str(order).casefold() != "asc"
    if sort_key == "name":
        rows.sort(key=lambda row: str(row.get("name") or ""), reverse=reverse)
    elif sort_key == "last_seen":
        rows.sort(key=lambda row: str(row.get("last_seen") or ""), reverse=reverse)
    else:
        rows.sort(key=lambda row: float(row.get(sort_key) or 0), reverse=reverse)
    return rows[: max(1, min(int(limit or 20), 100))]


def format_text_report(data: Dict[str, Any]) -> str:
    m = data.get("metrics") or {}
    c = data.get("changes") or {}
    r = data.get("range") or {}

    def chg(key: str) -> str:
        value = c.get(key)
        if value is None:
            return "جدید"
        sign = "+" if value > 0 else ""
        return f"{sign}{value}٪"

    lines = [
        f"📊 **گزارش آماری «{data.get('group_title') or 'گروه'}»**",
        f"🗓 بازه: {r.get('key')} ({r.get('start', '')[:10]} تا {r.get('end', '')[:10]}، {r.get('timezone')})",
        "",
        f"💬 کل پیام‌ها: {m.get('messages', 0)} (تغییر: {chg('messages')})",
        f"👥 کاربران فعال: {m.get('active_users', 0)} (تغییر: {chg('active_users')})",
        f"🆕 اعضای جدید: {m.get('new_members', 0)} (تغییر: {chg('new_members')})",
        f"🚪 خروجی‌ها: {m.get('left_members', 0)} (تغییر: {chg('left_members')})",
        f"🗑 حذف‌شده‌ها: {m.get('deleted_messages', 0)}",
        f"🚨 تخلفات: {m.get('violations', 0)} (تغییر: {chg('violations')})",
        f"⛔️ محدودیت‌ها: {m.get('restrictions', 0)}",
        f"📈 میانگین پیام روزانه: {m.get('avg_per_day', 0)}",
        f"🧮 پیام به ازای هر عضو فعال: {m.get('msgs_per_member', 0)}",
        f"😴 اعضای غیرفعال: {m.get('inactive_members', 0)} از {m.get('total_members', 0)}",
        f"⏰ ساعت اوج: {data.get('peak_hour_label') or '—'}",
        f"📅 روز اوج: {data.get('peak_day_label') or '—'}",
    ]
    return "\n".join(lines)


def build_csv_report(data: Dict[str, Any]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["بخش", "شاخص", "مقدار"])
    for key, value in (data.get("metrics") or {}).items():
        writer.writerow(["خلاصه", key, value])
    writer.writerow([])
    writer.writerow(["user_id", "name", "messages", "deleted", "active_days", "violations", "warnings", "reputation", "last_seen"])
    for row in data.get("member_activity") or []:
        writer.writerow([
            row.get("user_id"), row.get("name"), row.get("messages"), row.get("deleted"),
            row.get("active_days"), row.get("violations"), row.get("warnings"),
            row.get("reputation"), row.get("last_seen"),
        ])
    writer.writerow([])
    writer.writerow(["chart", "label", "value"])
    for chart_name, chart in (data.get("charts") or {}).items():
        labels = chart.get("labels") or []
        for dataset in chart.get("datasets") or []:
            values = dataset.get("data") or []
            for idx, label in enumerate(labels):
                writer.writerow([chart_name, label, values[idx] if idx < len(values) else ""])
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


def _xml_escape(value: Any) -> str:
    text = str(value if value is not None else "")
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        .replace('"', "&quot;").replace("'", "&apos;")
    )


def _sheet_xml(rows: List[List[Any]]) -> str:
    xml_rows = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, value in enumerate(row):
            col_letter = ""
            n = c_idx + 1
            while n:
                n, rem = divmod(n - 1, 26)
                col_letter = chr(65 + rem) + col_letter
            ref = f"{col_letter}{r_idx}"
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                cells.append(
                    f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{_xml_escape(value)}</t></is></c>'
                )
        xml_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_rows)}</sheetData></worksheet>'
    )


def build_xlsx_report(data: Dict[str, Any]) -> bytes:
    """Build a minimal standards-compliant .xlsx using only stdlib zipfile."""

    summary_rows: List[List[Any]] = [["شاخص", "مقدار"]]
    for key, value in (data.get("metrics") or {}).items():
        summary_rows.append([key, value])
    summary_rows.append([])
    summary_rows.append(["range_key", (data.get("range") or {}).get("key")])
    summary_rows.append(["start", (data.get("range") or {}).get("start")])
    summary_rows.append(["end", (data.get("range") or {}).get("end")])

    member_rows: List[List[Any]] = [[
        "user_id", "name", "messages", "deleted", "active_days",
        "violations", "warnings", "reputation", "role", "last_seen",
    ]]
    for row in data.get("member_activity") or []:
        member_rows.append([
            row.get("user_id"), row.get("name"), row.get("messages"),
            row.get("deleted"), row.get("active_days"), row.get("violations"),
            row.get("warnings"), row.get("reputation"), row.get("role"),
            row.get("last_seen"),
        ])

    chart_rows: List[List[Any]] = [["chart", "label", "series", "value"]]
    for chart_name, chart in (data.get("charts") or {}).items():
        labels = chart.get("labels") or []
        for dataset in chart.get("datasets") or []:
            series = dataset.get("label") or ""
            values = dataset.get("data") or []
            for idx, label in enumerate(labels):
                chart_rows.append([chart_name, label, series, values[idx] if idx < len(values) else ""])

    sheets = [("Summary", summary_rows), ("Members", member_rows), ("Charts", chart_rows)]
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        + "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        + "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
        + "".join(
            f'<sheet name="{_xml_escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
            for i, (name, _rows) in enumerate(sheets, start=1)
        )
        + "</sheets></workbook>"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        + "</Relationships>"
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        for i, (_name, rows) in enumerate(sheets, start=1):
            archive.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(rows))
    return output.getvalue()


def _prefs(config: Optional[GroupConfig]) -> Dict[str, Any]:
    prefs = getattr(config, "stats_prefs", None) if config is not None else None
    return copy.deepcopy(prefs) if isinstance(prefs, dict) else {}


def _write_prefs(config: Optional[GroupConfig], prefs: Dict[str, Any]) -> None:
    if config is not None:
        config.stats_prefs = prefs


async def list_saved_reports(db: AsyncSession, group: Group, config: Optional[GroupConfig]) -> List[Dict[str, Any]]:
    prefs = _prefs(config)
    reports = prefs.get("saved_reports")
    return list(reports) if isinstance(reports, list) else []


async def save_report(
    db: AsyncSession,
    group: Group,
    config: Optional[GroupConfig],
    *,
    name: str,
    range_key: str = "24h",
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
    timezone_name: Optional[str] = None,
    created_by: Optional[str] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    clean_name = " ".join(str(name or "").split()).strip()[:80]
    if not clean_name:
        raise ValueError("report name is required")
    prefs = _prefs(config)
    saved = prefs.get("saved_reports") if isinstance(prefs.get("saved_reports"), list) else []
    report = {
        "id": f"rep-{len(saved) + 1}-{int(datetime.now(timezone.utc).timestamp())}",
        "name": clean_name,
        "range_key": range_key,
        "start": start.isoformat() if isinstance(start, datetime) else None,
        "end": end.isoformat() if isinstance(end, datetime) else None,
        "timezone": timezone_name or analytics_timezone(config),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": created_by,
    }
    saved = [item for item in saved if isinstance(item, dict) and item.get("name") != clean_name]
    saved.append(report)
    prefs["saved_reports"] = saved[-50:]
    prefs["selected_report_id"] = report["id"]
    _write_prefs(config, prefs)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return report


async def select_saved_report(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], report_id: str, *, commit: bool = True
) -> Optional[Dict[str, Any]]:
    prefs = _prefs(config)
    saved = prefs.get("saved_reports") if isinstance(prefs.get("saved_reports"), list) else []
    chosen = next((item for item in saved if isinstance(item, dict) and item.get("id") == report_id), None)
    if chosen is None:
        return None
    prefs["selected_report_id"] = report_id
    _write_prefs(config, prefs)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return chosen


async def delete_saved_report(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], report_id: str, *, commit: bool = True
) -> bool:
    prefs = _prefs(config)
    saved = prefs.get("saved_reports") if isinstance(prefs.get("saved_reports"), list) else []
    filtered = [item for item in saved if isinstance(item, dict) and item.get("id") != report_id]
    if len(filtered) == len(saved):
        return False
    prefs["saved_reports"] = filtered
    if prefs.get("selected_report_id") == report_id:
        prefs["selected_report_id"] = filtered[-1]["id"] if filtered else None
    _write_prefs(config, prefs)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return True
