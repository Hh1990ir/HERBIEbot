"""Safe structured operations, audit logging and Eitaa bridge reconciliation.

All persisted operation rows reuse the existing ``activity_logs`` table and
sanitized failures reuse ``error_logs``.  Secrets, message bodies, quoted text,
API keys, cookies and tokens are never stored in log rows.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services import eitaa_bridge as bridge_service
from app.models.features import ActivityLog, ErrorLog
from app.models.rules import GroupRule, GroupRuleVersion

logger = logging.getLogger("herby.operations")

PENDING_STATUSES = ("pending", "queued", "sent_to_bridge")
TERMINAL_STATUSES = ("success", "failed", "unsupported", "blocked")

_SENSITIVE_KEY_RE = re.compile(
    r"(secret|password|passwd|token|api[_-]?key|authorization|cookie|session|credential|private[_-]?key)",
    re.IGNORECASE,
)
_SECRET_VALUE_PATTERNS = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+"),
    re.compile(r"(?i)((?:api[_-]?key|token|secret|password)\s*[=:]\s*)[^\s,;]+"),
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_\-]{20,}\b"),  # Telegram-style bot token
    re.compile(r"(?i)(https?://[^\s?]+)[?&](?:secret|token|key)=[^\s&]+"),
)


def scrub_text(value: Any, *, limit: int = 500) -> str:
    """Return a short string with common secrets removed."""

    text = str(value or "")
    for pattern in _SECRET_VALUE_PATTERNS:
        if pattern.groups:
            text = pattern.sub(r"\1[REDACTED]", text)
        else:
            text = pattern.sub("[REDACTED]", text)
    text = text.replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


def sanitize_detail(value: Any, *, depth: int = 0) -> Any:
    """Recursively drop sensitive keys and short-circuit message bodies."""

    if depth > 4:
        return None
    if isinstance(value, dict):
        cleaned: Dict[str, Any] = {}
        for key, item in value.items():
            key_s = str(key)
            if _SENSITIVE_KEY_RE.search(key_s):
                continue
            if key_s.lower() in {"text", "message", "content", "reply", "about", "rules", "prompt", "body"}:
                # Never persist user/supplied message text in operation logs.
                continue
            cleaned[key_s[:80]] = sanitize_detail(item, depth=depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [sanitize_detail(item, depth=depth + 1) for item in list(value)[:20]]
    if isinstance(value, str):
        return scrub_text(value, limit=300)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return scrub_text(value, limit=300)


def operation_row(
    *,
    action: str,
    group_id: Optional[str] = None,
    user_id: Optional[str] = None,
    source: str = "system",
    platform: str = "eitaa",
    feature: str = "system",
    operation: Optional[str] = None,
    status: str = "pending",
    correlation_id: Optional[str] = None,
    provider: Optional[str] = None,
    duration_ms: Optional[int] = None,
    error_code: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
) -> ActivityLog:
    return ActivityLog(
        group_id=group_id,
        user_id=str(user_id) if user_id is not None else None,
        action=str(action)[:100],
        source=str(source)[:40],
        platform=str(platform)[:30],
        feature=str(feature)[:60],
        operation=str(operation)[:80] if operation else None,
        status=str(status)[:24],
        correlation_id=str(correlation_id)[:100] if correlation_id else None,
        provider=str(provider)[:60] if provider else None,
        duration_ms=int(duration_ms) if duration_ms is not None else None,
        error_code=str(error_code)[:80] if error_code else None,
        detail=sanitize_detail(detail or {}) or {},
    )


async def record_operation(
    db: AsyncSession,
    *,
    action: str,
    group_id: Optional[str] = None,
    user_id: Optional[str] = None,
    source: str = "system",
    platform: str = "eitaa",
    feature: str = "system",
    operation: Optional[str] = None,
    status: str = "success",
    correlation_id: Optional[str] = None,
    provider: Optional[str] = None,
    duration_ms: Optional[int] = None,
    error_code: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
    commit: bool = False,
) -> ActivityLog:
    row = operation_row(
        action=action,
        group_id=group_id,
        user_id=user_id,
        source=source,
        platform=platform,
        feature=feature,
        operation=operation,
        status=status,
        correlation_id=correlation_id,
        provider=provider,
        duration_ms=duration_ms,
        error_code=error_code,
        detail=detail,
    )
    db.add(row)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return row


async def update_operation(
    db: AsyncSession,
    row: ActivityLog,
    *,
    status: str,
    error_code: Optional[str] = None,
    detail_updates: Optional[Dict[str, Any]] = None,
    duration_ms: Optional[int] = None,
    commit: bool = False,
) -> ActivityLog:
    row.status = status
    if error_code is not None:
        row.error_code = error_code[:80]
    if duration_ms is not None:
        row.duration_ms = int(duration_ms)
    if detail_updates:
        merged = dict(row.detail or {})
        merged.update(sanitize_detail(detail_updates) or {})
        row.detail = merged
    row.updated_at = datetime.now(timezone.utc)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return row


async def record_error(
    db: AsyncSession,
    *,
    source: str,
    message: Any,
    group_id: Optional[str] = None,
    context: Optional[Dict[str, Any]] = None,
    commit: bool = False,
) -> ErrorLog:
    row = ErrorLog(
        group_id=group_id,
        source=str(source)[:80],
        message=scrub_text(message, limit=800),
        context=sanitize_detail(context or {}) or {},
    )
    db.add(row)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return row


async def record_audit(
    db: AsyncSession,
    *,
    action: str,
    actor: Optional[str] = None,
    group_id: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
    source: str = "dashboard",
    status: str = "success",
    commit: bool = False,
) -> ActivityLog:
    return await record_operation(
        db,
        action=str(action)[:100],
        group_id=group_id,
        user_id=actor,
        source=source,
        feature="audit",
        operation=action,
        status=status,
        detail=detail,
        commit=commit,
    )


def _result_files(limit: int = 200) -> Iterable[Any]:
    directory = bridge_service.bridge_outbox_results_dir()
    if not directory.exists():
        return []
    try:
        return sorted(
            (path for path in directory.glob("*.json") if path.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[:limit]
    except Exception:
        return []


async def reconcile_outbox_results(
    db: AsyncSession,
    *,
    limit: int = 200,
    commit: bool = True,
) -> Dict[str, int]:
    """Apply bridge result files to pending operation rows.

    Queued Eitaa items are never treated as delivered.  Only an ``ok`` result
    file from the signed-in bridge moves an operation to ``success``.  Result
    files are kept for a bounded retention cleanup job (never deleted before
    their outcome is persisted).
    """

    stats = {"checked": 0, "success": 0, "failed": 0, "pending": 0, "unmatched": 0}
    for path in _result_files(limit=limit):
        result = bridge_service.read_json(path, None)
        if not isinstance(result, dict):
            continue
        item_id = bridge_service._safe_outbox_id(result.get("id") or path.stem)
        if not item_id:
            continue
        stats["checked"] += 1
        log = (
            await db.execute(
                select(ActivityLog)
                .where(ActivityLog.correlation_id == item_id)
                .order_by(ActivityLog.created_at.desc())
            )
        ).scalars().first()
        if log is None:
            stats["unmatched"] += 1
            continue
        if log.status in TERMINAL_STATUSES:
            stats["pending"] += 1
            continue
        ok = bool(result.get("ok"))
        error_text = scrub_text(result.get("error") or "", limit=300)
        message_id = (
            result.get("message_id")
            if result.get("message_id") is not None
            else result.get("mid")
        )
        updates: Dict[str, Any] = {
            "reconciled_at": datetime.now(timezone.utc).isoformat(),
            "result_kind": str(result.get("kind") or "")[:30],
        }
        if message_id is not None:
            updates["message_id"] = str(message_id)[:100]
        message_link = str(result.get("message_link") or "").strip()
        if message_link.startswith(("http://", "https://")) and len(message_link) <= 500:
            updates["message_link"] = message_link
        if not ok and error_text:
            updates["failure_reason"] = error_text

        if ok:
            await update_operation(db, log, status="success", detail_updates=updates)
            stats["success"] += 1
        else:
            await update_operation(
                db,
                log,
                status="failed",
                error_code=str(result.get("error_code") or "bridge_failed")[:80],
                detail_updates=updates,
            )
            await record_error(
                db,
                source="eitaa_bridge",
                message=error_text or "bridge operation failed",
                group_id=log.group_id,
                context={"operation_id": log.id, "outbox_id": item_id, "action": log.action},
            )
            stats["failed"] += 1

        # Update rule delivery state (message reference is only trusted when
        # the bridge reports a real message id).
        detail = log.detail if isinstance(log.detail, dict) else {}
        if detail.get("rules_send") and log.group_id:
            rule = (
                await db.execute(select(GroupRule).where(GroupRule.group_id == log.group_id))
            ).scalar_one_or_none()
            if rule is not None:
                if ok:
                    if message_id is not None:
                        rule.message_id = str(message_id)[:100]
                    if message_link.startswith(("http://", "https://")) and len(message_link) <= 500:
                        rule.message_link = message_link
                    rule.sent_at = datetime.now(timezone.utc)
                    # Do not override a pending/failed state while another
                    # rules part is still awaiting its bridge result.
                    other_pending = (
                        await db.execute(
                            select(ActivityLog).where(
                                ActivityLog.group_id == log.group_id,
                                ActivityLog.action == "rules.send",
                                ActivityLog.status.in_(PENDING_STATUSES),
                                ActivityLog.id != log.id,
                            )
                        )
                    ).scalars().all()
                    rule.status = "pending" if other_pending else "sent"
                else:
                    rule.status = "failed"
                db.add(
                    GroupRuleVersion(
                        group_id=rule.group_id,
                        version=rule.version,
                        content=rule.content,
                        change="delivered" if ok else "delivery_failed",
                        actor="eitaa_bridge",
                        reason=None if ok else (error_text or "bridge failed"),
                        message_id=str(message_id)[:100] if message_id is not None else None,
                    )
                )

    if commit:
        await db.commit()
    else:
        await db.flush()
    return stats


def parse_log_filters(
    *,
    group_id: Optional[str] = None,
    platform: Optional[str] = None,
    feature: Optional[str] = None,
    status: Optional[str] = None,
    operation: Optional[str] = None,
    limit: int = 100,
) -> Dict[str, Any]:
    return {
        "group_id": group_id,
        "platform": platform,
        "feature": feature,
        "status": status,
        "operation": operation,
        "limit": max(1, min(int(limit or 100), 500)),
    }
