"""Background scheduler, timed restrictions, recurrence, retention cleanup.

Honest delivery semantics: queueing a bridge action is recorded as ``pending``;
the scheduler never marks queueing as delivered.  Only reconciled bridge result
files move operation rows to ``success``/``failed``.
"""

from __future__ import annotations

import asyncio
import calendar as _calendar
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services.feature_settings import get_feature_settings
from app.bot.services.locks import LOCK_KEYS, apply_group_lock_state
from app.core.config import settings
from app.core.operations import reconcile_outbox_results
from app.models.features import ActivityLog, ErrorLog, ImageGeneration, AudioGeneration, ScheduledAction
from app.models.group import Group, GroupConfig
from app.models.member import Member
from app.models.moderation import Restriction
from app.models.part10 import ProcessedEvent, ServiceCache

logger = logging.getLogger("herby.scheduler")

_TASK: Optional[asyncio.Task] = None
_STOP = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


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


async def schedule_action(
    db: AsyncSession,
    group_id: str,
    action: str,
    *,
    run_at: datetime,
    payload: Optional[Dict[str, Any]] = None,
    timezone_name: Optional[str] = None,
    created_by: Optional[str] = None,
    recurrence: str = "once",
    days_of_week: Optional[List[int]] = None,
    name: Optional[str] = None,
    description: Optional[str] = None,
    enabled: bool = True,
    commit: bool = False,
) -> ScheduledAction:
    zone = _zone(timezone_name)
    when = _as_utc(run_at)
    if when is None:
        when = _now()
    if run_at.tzinfo is None and timezone_name:
        # Treat naive run_at as local time in the supplied zone.
        when = run_at.replace(tzinfo=zone).astimezone(timezone.utc)
    row = ScheduledAction(
        group_id=group_id,
        action=str(action)[:80],
        payload=dict(payload or {}),
        run_at=when,
        timezone=str(timezone_name or "Asia/Tehran")[:64],
        status="pending",
        created_by=str(created_by)[:100] if created_by else None,
        recurrence=str(recurrence or "once")[:30],
        days_of_week=list(days_of_week or []),
        enabled=bool(enabled),
        name=str(name)[:120] if name else None,
        description=str(description)[:500] if description else None,
        result={},
        attempts=0,
    )
    db.add(row)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return row


async def list_actions(
    db: AsyncSession, group_id: Optional[str] = None, *, limit: int = 100
) -> List[ScheduledAction]:
    stmt = select(ScheduledAction)
    if group_id:
        stmt = stmt.where(ScheduledAction.group_id == group_id)
    stmt = stmt.order_by(ScheduledAction.run_at.asc()).limit(max(1, min(limit, 500)))
    return list((await db.execute(stmt)).scalars().all())


async def cancel_action(db: AsyncSession, action_id: str, *, commit: bool = True) -> bool:
    row = (
        await db.execute(select(ScheduledAction).where(ScheduledAction.id == action_id))
    ).scalar_one_or_none()
    if row is None:
        return False
    row.status = "cancelled"
    row.enabled = False
    row.lease_until = None
    if commit:
        await db.commit()
    else:
        await db.flush()
    return True


def _compute_next_run(row: ScheduledAction, executed_at: datetime) -> Optional[datetime]:
    recurrence = (row.recurrence or "once").strip().casefold()
    if recurrence in {"", "once", "none"}:
        return None
    zone = _zone(row.timezone)
    local = executed_at.astimezone(zone)
    if recurrence in {"interval", "interval_minutes"}:
        minutes = int((row.payload or {}).get("interval_minutes") or 60)
        minutes = max(1, minutes)
        return executed_at + timedelta(minutes=minutes)
    if recurrence == "hourly":
        return executed_at + timedelta(hours=1)
    if recurrence == "weekly" or recurrence == "weekdays":
        days = row.days_of_week or ([local.weekday()] if recurrence == "weekly" else [0, 1, 2, 3, 4, 5, 6])
        allowed = {int(d) % 7 for d in days}
        candidate = local + timedelta(days=1)
        for _ in range(8):
            if candidate.weekday() in allowed:
                break
            candidate += timedelta(days=1)
        return candidate.astimezone(timezone.utc)
    if recurrence == "monthly":
        year, month = local.year, local.month + 1
        if month > 12:
            year, month = year + 1, 1
        day = min(local.day, _calendar.monthrange(year, month)[1])
        nxt = local.replace(year=year, month=month, day=day)
        return nxt.astimezone(timezone.utc)
    # Default: daily at the same local wall-clock time.
    candidate = local + timedelta(days=1)
    return candidate.astimezone(timezone.utc)


async def claim_due_actions(
    db: AsyncSession, *, now: Optional[datetime] = None, limit: int = 20
) -> List[ScheduledAction]:
    moment = _as_utc(now) or _now()
    rows = list(
        (
            await db.execute(
                select(ScheduledAction)
                .where(
                    ScheduledAction.enabled == True,  # noqa: E712
                    ScheduledAction.status == "pending",
                    ScheduledAction.run_at <= moment,
                )
                .order_by(ScheduledAction.run_at.asc())
                .limit(max(1, min(limit, 100)))
            )
        )
        .scalars()
        .all()
    )
    claimed: List[ScheduledAction] = []
    lease_until = moment + timedelta(seconds=int(settings.SCHEDULER_LEASE_SECONDS))
    for row in rows:
        existing_lease = _as_utc(row.lease_until)
        if existing_lease is not None and existing_lease > moment:
            continue
        row.lease_until = lease_until
        row.attempts = int(row.attempts or 0) + 1
        claimed.append(row)
    if claimed:
        await db.flush()
    return claimed


def _sync_locks_for_group(db: AsyncSession, group: Group, config: GroupConfig, action: Dict[str, Any]) -> None:
    # Queue for the Eitaa bridge; queued is not delivery.
    action.setdefault("action", "sync_locks")
    action["locks"] = dict(config.locks or {})
    db.add(
        ActivityLog(
            group_id=group.id,
            user_id="scheduler",
            action="locks.schedule",
            source="scheduler",
            feature="locks",
            operation="sync_locks",
            status="pending",
            platform="eitaa",
            detail={"keys": list(action.get("keys") or []), "profile": action.get("profile")},
        )
    )
    try:
        queued = bridge_service.enqueue_action(group.id, action, chat_id=group.telegram_id)
        return queued.get("id")
    except Exception:
        return None


async def _execute_action(
    db: AsyncSession, row: ScheduledAction, now: datetime
) -> Dict[str, Any]:
    group = (
        await db.execute(select(Group).where(Group.id == row.group_id))
    ).scalar_one_or_none()
    if group is None:
        return {"ok": False, "status": "failed", "error": "group_not_found"}
    payload = dict(row.payload or {})
    action = (row.action or "").strip()
    config = (
        await db.execute(select(GroupConfig).where(GroupConfig.group_id == group.id))
    ).scalar_one_or_none()
    if config is None:
        config = GroupConfig(group_id=group.id, locks={}, feature_settings={})
        db.add(config)
        await db.flush()

    if action in {"lock_all", "unlock_all", "lock_keys", "unlock_keys"}:
        full = action.endswith("_all")
        locked = action.startswith("lock")
        if full:
            keys = list(LOCK_KEYS)
        else:
            requested = payload.get("keys") or []
            keys = [key for key in requested if key in LOCK_KEYS]
        if not keys:
            return {"ok": False, "status": "failed", "error": "missing_lock_keys"}
        config.locks = apply_group_lock_state(config.locks or {}, keys, locked, full=full)
        sync_action: Dict[str, Any] = {"action": "sync_locks", "keys": keys, "enabled": locked}
        outbox_id = _sync_locks_for_group(db, group, config, sync_action)
        return {
            "ok": True,
            "status": "pending",
            "detail": {
                "locks": config.locks,
                "keys": keys,
                "action": "sync_locks",
                "queued": bool(outbox_id),
                "outbox_id": outbox_id,
            },
        }

    if action == "send_message":
        text = str(payload.get("text") or "").strip()
        if not text:
            return {"ok": False, "status": "failed", "error": "empty_message"}
        try:
            queued = bridge_service.enqueue_send(
                group.id, text, chat_id=group.telegram_id, reply_to_mid=payload.get("reply_to_mid")
            )
            ok = bool(queued.get("queued"))
            return {
                "ok": ok,
                "status": "pending" if ok else "failed",
                "detail": {"outbox_id": queued.get("id"), "queued": ok},
                **({} if ok else {"error": queued.get("error") or "outbox_failed"}),
            }
        except Exception as exc:  # pragma: no cover
            return {"ok": False, "status": "failed", "error": str(exc)}

    if action == "unpin":
        mid = payload.get("message_id")
        try:
            queued = bridge_service.enqueue_action(
                group.id,
                {"action": "unpin", "message_id": mid},
                chat_id=group.telegram_id,
            )
            return {
                "ok": bool(queued.get("queued")),
                "status": "pending" if queued.get("queued") else "failed",
                "detail": {"outbox_id": queued.get("id"), "message_id": mid},
            }
        except Exception as exc:  # pragma: no cover
            return {"ok": False, "status": "failed", "error": str(exc)}

    if action == "lift_restrictions":
        lifted = await lift_expired_restrictions(db, group_id=group.id, now=now, commit=False)
        return {"ok": True, "status": "success", "detail": {"lifted": lifted}}

    if action == "clear_cache":
        namespace = payload.get("namespace")
        stmt = delete(ServiceCache)
        if namespace:
            stmt = stmt.where(ServiceCache.namespace == str(namespace))
        result = await db.execute(stmt)
        return {"ok": True, "status": "success", "detail": {"deleted": int(result.rowcount or 0)}}

    return {"ok": False, "status": "failed", "error": f"unsupported_action:{action}"}


async def process_due_actions(
    db: AsyncSession, *, now: Optional[datetime] = None, limit: int = 20
) -> Dict[str, Any]:
    moment = _as_utc(now) or _now()
    claimed = await claim_due_actions(db, now=moment, limit=limit)
    stats = {"claimed": len(claimed), "success": 0, "pending": 0, "failed": 0, "scheduled_next": 0}
    for row in claimed:
        try:
            outcome = await _execute_action(db, row, moment)
        except Exception as exc:
            logger.warning("Scheduled action %s failed: %s", row.id, exc)
            outcome = {"ok": False, "status": "failed", "error": str(exc)}
        row.last_run_at = moment
        row.lease_until = None
        row.result = dict(outcome.get("detail") or {})
        if outcome.get("ok"):
            stats["success"] += 1
            row.last_error = None
            row.status = "done"
            next_run = _compute_next_run(row, moment) if row.enabled else None
            if next_run is not None:
                row.run_at = next_run
                row.status = "pending"
                row.attempts = 0
                stats["scheduled_next"] += 1
        else:
            row.last_error = str(outcome.get("error") or "failed")[:500]
            stats["failed"] += 1
            if int(row.attempts or 0) >= int(settings.SCHEDULER_MAX_ATTEMPTS):
                row.status = "failed"
            else:
                row.status = "pending"
                # Retry after a short delay to avoid a tight loop.
                row.run_at = moment + timedelta(seconds=30 * int(row.attempts or 1))
        if outcome.get("status") == "pending":
            stats["pending"] += 1
    await db.flush()
    return stats


async def lift_expired_restrictions(
    db: AsyncSession,
    *,
    group_id: Optional[str] = None,
    now: Optional[datetime] = None,
    commit: bool = False,
) -> int:
    moment = _as_utc(now) or _now()
    stmt = select(Restriction).where(
        Restriction.lifted_at.is_(None),
        Restriction.until_date.is_not(None),
        Restriction.until_date <= moment,
    )
    if group_id:
        stmt = stmt.where(Restriction.group_id == group_id)
    lifted = 0
    for restriction in (await db.execute(stmt.limit(500))).scalars().all():
        restriction.lifted_at = moment
        restriction.lift_reason = restriction.lift_reason or "expired"
        member = (
            await db.execute(
                select(Member).where(
                    Member.group_id == restriction.group_id,
                    Member.user_id == restriction.user_id,
                )
            )
        ).scalar_one_or_none()
        if member is not None:
            member.is_restricted = False
            member.restriction_until = None
        lifted += 1
    # Members with an expired mute timestamp but no Restriction row.
    member_stmt = select(Member).where(
        Member.is_restricted == True,  # noqa: E712
        Member.restriction_until.is_not(None),
        Member.restriction_until <= moment,
    )
    if group_id:
        member_stmt = member_stmt.where(Member.group_id == group_id)
    for member in (await db.execute(member_stmt.limit(500))).scalars().all():
        member.is_restricted = False
        member.restriction_until = None
    if commit:
        await db.commit()
    else:
        await db.flush()
    return lifted


async def cleanup_retention(
    db: AsyncSession, *, now: Optional[datetime] = None
) -> Dict[str, int]:
    """Bounded retention cleanup for logs/cache/processed events/old files."""

    moment = _as_utc(now) or _now()
    stats: Dict[str, int] = {}

    def _cutoff(days: int) -> datetime:
        return moment - timedelta(days=max(1, int(days)))

    result = await db.execute(
        delete(ActivityLog).where(ActivityLog.created_at < _cutoff(settings.OPS_LOG_RETENTION_DAYS))
    )
    stats["activity_logs"] = int(result.rowcount or 0)
    result = await db.execute(
        delete(ErrorLog).where(ErrorLog.created_at < _cutoff(settings.ERROR_LOG_RETENTION_DAYS))
    )
    stats["error_logs"] = int(result.rowcount or 0)
    result = await db.execute(
        delete(ServiceCache).where(ServiceCache.expires_at < moment - timedelta(days=1))
    )
    stats["service_cache"] = int(result.rowcount or 0)
    result = await db.execute(
        delete(ProcessedEvent).where(ProcessedEvent.occurred_at < _cutoff(settings.OPS_LOG_RETENTION_DAYS))
    )
    stats["processed_events"] = int(result.rowcount or 0)

    # Remove old bridge result files (operations already reconciled).
    removed_files = 0
    results_dir = bridge_service.bridge_outbox_results_dir()
    cutoff_ts = _cutoff(settings.OUTBOX_RESULT_RETENTION_DAYS).timestamp()
    if results_dir.exists():
        try:
            for path in results_dir.glob("*.json"):
                try:
                    if path.stat().st_mtime < cutoff_ts:
                        path.unlink(missing_ok=True)
                        removed_files += 1
                except OSError:
                    continue
        except OSError:
            pass
    stats["outbox_result_files"] = removed_files

    # Remove old generated media files and reflect status honestly.
    removed_media = 0
    media_root = Path(settings.MEDIA_DIR).expanduser()
    try:
        media_root = media_root.resolve()
    except Exception:
        pass
    if media_root.exists() and media_root.is_dir():
        cutoff = _cutoff(settings.MEDIA_RETENTION_DAYS).timestamp()
        for sub in ("images", "audio"):
            folder = media_root / sub
            if not folder.exists():
                continue
            for path in folder.glob("*"):
                try:
                    if path.is_file() and path.stat().st_mtime < cutoff:
                        path.unlink(missing_ok=True)
                        removed_media += 1
                except OSError:
                    continue
    stats["media_files"] = removed_media

    # Audit logs (feature="audit") inserted before retention window.
    result = await db.execute(
        delete(ActivityLog).where(
            ActivityLog.feature == "audit",
            ActivityLog.created_at < _cutoff(settings.AUDIT_LOG_RETENTION_DAYS),
        )
    )
    stats["audit_logs"] = int(result.rowcount or 0)
    await db.flush()
    return stats


async def run_scheduler_cycle(db: AsyncSession, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    moment = _as_utc(now) or _now()
    lifted = await lift_expired_restrictions(db, now=moment, commit=False)
    actions = await process_due_actions(db, now=moment)
    reconciled = await reconcile_outbox_results(db, commit=False)
    moderation = {"groups": 0, "added_bans": 0, "added_restrictions": 0, "lifted_bans": 0, "lifted_restrictions": 0}
    try:
        from app.bot.services import moderation_sync

        moderation = await moderation_sync.sync_bridge_moderation_lists(db, commit=False)
    except Exception as exc:  # pragma: no cover - background safety
        logger.warning("Moderation list sync failed: %s", exc)
    retention = await cleanup_retention(db, now=moment)
    await db.commit()
    return {
        "lifted_restrictions": lifted,
        "actions": actions,
        "reconciled": reconciled,
        "moderation": moderation,
        "retention": retention,
    }


async def _scheduler_loop() -> None:
    global _STOP
    from app.core.database import AsyncSessionLocal

    while not _STOP:
        try:
            async with AsyncSessionLocal() as db:
                await run_scheduler_cycle(db)
        except asyncio.CancelledError:
            break
        except Exception as exc:  # pragma: no cover - background safety
            logger.warning("Scheduler cycle failed: %s", exc)
        try:
            await asyncio.sleep(max(0.2, float(settings.SCHEDULER_INTERVAL_SECONDS)))
        except asyncio.CancelledError:
            break


def start_scheduler() -> Optional[asyncio.Task]:
    global _TASK, _STOP
    if not settings.SCHEDULER_ENABLED:
        return None
    if _TASK is not None and not _TASK.done():
        return _TASK
    _STOP = False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    _TASK = loop.create_task(_scheduler_loop(), name="herby-scheduler")
    return _TASK


async def stop_scheduler() -> None:
    global _TASK, _STOP
    _STOP = True
    task = _TASK
    _TASK = None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
