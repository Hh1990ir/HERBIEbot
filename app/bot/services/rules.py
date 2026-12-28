"""Canonical per-group rules service.

Rules are stored in ``group_rules`` + ``group_rule_versions`` and sent as
separate ordinary group messages through the Eitaa bridge.  This module never
touches group bio/about and never pins a message.  Legacy rule text stored in
``group_configs.welcome`` JSON is read as a fallback and backfilled lazily
without deleting the old data.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services import eitaa_bridge as bridge_service
from app.core.operations import record_operation, sanitize_detail, scrub_text
from app.models.group import Group, GroupConfig
from app.models.rules import GroupRule, GroupRuleVersion

DEFAULT_SPLIT_LIMIT = 3500
MIN_SPLIT_LIMIT = 300
MAX_RULES_CHARS = 8000
_STATUS_LABELS = {
    "saved": "ذخیره‌شده (ارسال نشده)",
    "pending": "در صف ارسال (تأییدنشده)",
    "sent": "ارسال‌شده با تأیید پل",
    "failed": "ارسال ناموفق",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _clean_content(value: Any) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    # Preserve paragraphs/line breaks; only trim trailing spaces per line.
    lines = [line.rstrip() for line in text.split("\n")]
    result = "\n".join(lines).strip()
    if len(result) > MAX_RULES_CHARS:
        result = result[:MAX_RULES_CHARS].rstrip()
    return result


def _legacy_content(config: Optional[GroupConfig]) -> str:
    if config is None or not isinstance(config.welcome, dict):
        return ""
    return _clean_content(config.welcome.get("rules") or "")


def split_rules_text(text: str, limit: int = DEFAULT_SPLIT_LIMIT) -> List[str]:
    """Split rules into ordered parts without dropping content.

    Splits prefer paragraph/line/space boundaries.  When more than one part is
    required, each part carries a short ``(i/n)`` marker so group members can
    follow the order.  If a single token is longer than the limit it is split
    hard; no characters are silently truncated.
    """

    content = _clean_content(text)
    if not content:
        return []
    limit = max(MIN_SPLIT_LIMIT, int(limit or DEFAULT_SPLIT_LIMIT))
    # We cannot know the number of parts before splitting, so first split by a
    # slightly smaller budget that leaves room for the part marker.
    budget = max(100, limit - 20)
    raw_parts: List[str] = []
    remaining = content
    while remaining:
        if len(remaining) <= budget:
            raw_parts.append(remaining)
            break
        window = remaining[:budget]
        cut = window.rfind("\n\n")
        if cut < budget // 2:
            cut = window.rfind("\n")
        if cut < budget // 2:
            cut = window.rfind(" ")
        if cut < budget // 2:
            cut = budget
        piece = remaining[:cut].rstrip()
        if not piece:
            piece = remaining[:budget]
            cut = len(piece)
        raw_parts.append(piece)
        remaining = remaining[cut:].lstrip("\n ")
    total = len(raw_parts)
    if total <= 1:
        return raw_parts
    return [f"({index}/{total})\n{part}" for index, part in enumerate(raw_parts, start=1)]


def _snapshot(rule: Optional[GroupRule], *, legacy_content: str = "", source: str = "table") -> Dict[str, Any]:
    if rule is None:
        content = legacy_content
        return {
            "exists": bool(content),
            "content": content,
            "version": 0 if not content else 1,
            "message_id": None,
            "message_link": None,
            "status": "saved" if content else "empty",
            "status_label": _STATUS_LABELS["saved"] if content else "بدون قوانین",
            "sent_at": None,
            "updated_by": None,
            "updated_at": None,
            "source": "legacy_welcome" if content else "none",
        }
    return {
        "exists": True,
        "content": rule.content or "",
        "version": int(rule.version or 1),
        "message_id": rule.message_id,
        "message_link": rule.message_link,
        "status": rule.status,
        "status_label": _STATUS_LABELS.get(rule.status, rule.status),
        "sent_at": rule.sent_at.isoformat() if rule.sent_at else None,
        "updated_by": rule.updated_by,
        "updated_at": rule.updated_at.isoformat() if rule.updated_at else None,
        "source": source,
    }


async def get_rule_row(db: AsyncSession, group_id: str) -> Optional[GroupRule]:
    return (
        await db.execute(select(GroupRule).where(GroupRule.group_id == str(group_id)))
    ).scalar_one_or_none()


async def get_rule(
    db: AsyncSession, group: Group, config: Optional[GroupConfig] = None
) -> Dict[str, Any]:
    rule = await get_rule_row(db, group.id)
    legacy = _legacy_content(config)
    return _snapshot(rule, legacy_content=legacy, source="table" if rule is not None else ("legacy_welcome" if legacy else "none"))


async def _add_version(
    db: AsyncSession,
    group_id: str,
    version: int,
    content: str,
    change: str,
    *,
    actor: Optional[str] = None,
    reason: Optional[str] = None,
    message_id: Optional[str] = None,
) -> GroupRuleVersion:
    row = GroupRuleVersion(
        group_id=str(group_id),
        version=int(version),
        content=content,
        change=str(change)[:30],
        actor=str(actor)[:100] if actor else None,
        reason=scrub_text(reason, limit=300) if reason else None,
        message_id=str(message_id)[:100] if message_id else None,
        created_at=_now(),
    )
    db.add(row)
    return row


async def backfill_legacy_rule(
    db: AsyncSession,
    group_id: str,
    config: Optional[GroupConfig],
    *,
    actor: str = "legacy_backfill",
) -> Optional[GroupRule]:
    """Create a canonical row for legacy ``welcome.rules`` once (idempotent)."""

    existing = await get_rule_row(db, group_id)
    if existing is not None:
        return existing
    legacy = _legacy_content(config)
    if not legacy:
        return None
    rule = GroupRule(
        group_id=str(group_id),
        content=legacy,
        version=1,
        status="saved",
        updated_by=actor,
    )
    db.add(rule)
    await db.flush()
    await _add_version(
        db,
        group_id,
        1,
        legacy,
        "backfill",
        actor=actor,
        reason="legacy welcome.rules backfill",
    )
    return rule


async def save_rule(
    db: AsyncSession,
    group: Group,
    content: Any,
    *,
    actor: Optional[str] = None,
    reason: Optional[str] = None,
    config: Optional[GroupConfig] = None,
    source: str = "dashboard",
    commit: bool = True,
) -> Dict[str, Any]:
    """Save/edit rules without touching group bio/about or pins."""

    cleaned = _clean_content(content)
    if not cleaned:
        return {"ok": False, "error": "empty_rules", "message": "متن قوانین خالی است."}
    rule = await get_rule_row(db, group.id)
    if rule is None:
        rule = await backfill_legacy_rule(db, group.id, config)
    if rule is None:
        rule = GroupRule(
            group_id=str(group.id),
            content="",
            version=0,
            status="saved",
            updated_by=actor,
        )
        db.add(rule)
        await db.flush()
    changed = f"{(rule.content or '').strip()}" != cleaned
    if changed:
        rule.content = cleaned
        rule.version = int(rule.version or 0) + 1
        rule.status = "saved"
        rule.message_id = None
        rule.message_link = None
        rule.sent_at = None
    rule.updated_by = str(actor or "system")[:100]
    rule.updated_at = _now()
    # Keep the legacy JSON copy readable for older code paths / prompts, but
    # the canonical source of truth is ``group_rules`` and the Eitaa bio/about
    # field is never touched here.
    if config is not None:
        welcome = dict(config.welcome or {})
        welcome["rules"] = cleaned
        welcome["rules_updated_at"] = rule.updated_at.isoformat()
        config.welcome = welcome
    await _add_version(
        db,
        group.id,
        rule.version,
        cleaned,
        "save" if changed else "save_unchanged",
        actor=actor,
        reason=reason,
    )
    await record_operation(
        db,
        action="rules.save",
        group_id=str(group.id),
        user_id=actor,
        source=source,
        feature="rules",
        operation="save",
        status="success",
        detail={
            "version": rule.version,
            "changed": changed,
            "characters": len(cleaned),
            "bio_modified": False,
            "auto_pinned": False,
        },
    )
    if commit:
        await db.commit()
        await db.refresh(rule)
    else:
        await db.flush()
    return {"ok": True, "rule": _snapshot(rule)}


async def send_rules(
    db: AsyncSession,
    group: Group,
    *,
    actor: Optional[str] = None,
    resend: bool = False,
    config: Optional[GroupConfig] = None,
    split_limit: int = DEFAULT_SPLIT_LIMIT,
    source: str = "dashboard",
    commit: bool = True,
) -> Dict[str, Any]:
    """Queue the saved rules as one or more separate normal group messages.

    Returns ``ok=True`` only when every part was written to the outbox.  The
    resulting operation rows are ``pending`` until the bridge result files
    confirm delivery; queued is never reported as delivered.
    """

    rule = await get_rule_row(db, group.id)
    if rule is None:
        rule = await backfill_legacy_rule(db, group.id, config)
    content = (rule.content if rule is not None else "") or _legacy_content(config)
    content = _clean_content(content)
    if not content:
        return {"ok": False, "error": "no_rules", "message": "ابتدا قوانین گروه را ذخیره کنید.", "parts": []}
    if rule is None:
        # Legacy-only content: create canonical row on first send.
        rule = await backfill_legacy_rule(db, group.id, config)

    parts = split_rules_text(content, limit=split_limit)
    operations: List[Dict[str, Any]] = []
    queued_count = 0
    failed_count = 0
    for part in parts:
        item = bridge_service.enqueue_send(
            str(group.id), part, chat_id=group.telegram_id or None
        )
        queued = bool(item.get("queued"))
        outbox_id = str(item.get("id") or "")
        if queued:
            queued_count += 1
        else:
            failed_count += 1
        log = await record_operation(
            db,
            action="rules.send",
            group_id=str(group.id),
            user_id=actor,
            source=source,
            feature="rules",
            operation="resend" if resend else "send",
            status="pending" if queued else "failed",
            correlation_id=outbox_id or None,
            error_code=None if queued else "outbox_write_failed",
            detail={
                "rules_send": True,
                "resend": bool(resend),
                "part": len(operations) + 1,
                "parts": len(parts),
                "queued": queued,
                "outbox_id": outbox_id,
                "characters": len(part),
                "bio_modified": False,
                "auto_pinned": False,
            },
        )
        operations.append(
            {
                "action": "send_rules_message",
                "text": part,
                "outbox_id": outbox_id,
                "queued": queued,
                "operation_id": log.id,
            }
        )

    rule.status = "pending" if queued_count else "failed"
    await _add_version(
        db,
        group.id,
        rule.version,
        content,
        "resend" if resend else "send",
        actor=actor,
        message_id=rule.message_id,
    )
    await record_operation(
        db,
        action="rules.send_summary",
        group_id=str(group.id),
        user_id=actor,
        source=source,
        feature="rules",
        operation="resend" if resend else "send",
        status="pending" if queued_count else "failed",
        detail={
            "parts": len(parts),
            "queued": queued_count,
            "failed": failed_count,
            "delivery_verified": False,
        },
    )
    if commit:
        await db.commit()
        await db.refresh(rule)
    else:
        await db.flush()
    return {
        "ok": queued_count > 0 and failed_count == 0,
        "queued": queued_count,
        "failed": failed_count,
        "parts": operations,
        "rule": _snapshot(rule),
        "delivery_verified": False,
        "note": "در صف پل ثبت شد؛ تحویل فقط پس از نتیجه موفق پل تأیید می‌شود.",
    }


async def register_rule_reference(
    db: AsyncSession,
    group: Group,
    *,
    message_id: Optional[str] = None,
    message_link: Optional[str] = None,
    actor: Optional[str] = None,
    config: Optional[GroupConfig] = None,
    source: str = "dashboard",
    commit: bool = True,
) -> Dict[str, Any]:
    """Register a real message id/link for saved rules (manual reference)."""

    mid = str(message_id or "").strip()
    link = str(message_link or "").strip()
    if not mid and not link:
        return {"ok": False, "error": "empty_reference", "message": "شناسه پیام یا لینک پیام را وارد کنید."}
    if mid and (len(mid) > 100 or not re.fullmatch(r"[A-Za-z0-9:_.\-]+", mid)):
        return {"ok": False, "error": "invalid_message_id", "message": "شناسه پیام معتبر نیست."}
    if link:
        if len(link) > 500 or not re.match(r"^https?://", link, flags=re.IGNORECASE):
            return {"ok": False, "error": "invalid_link", "message": "لینک باید با http:// یا https:// شروع شود."}
        link = link.strip()
    rule = await get_rule_row(db, group.id)
    if rule is None:
        rule = await backfill_legacy_rule(db, group.id, config)
    if rule is None:
        return {"ok": False, "error": "no_rules", "message": "ابتدا قوانین گروه را ذخیره کنید."}
    if mid:
        rule.message_id = mid
    if link:
        rule.message_link = link
    rule.updated_at = _now()
    await _add_version(
        db,
        group.id,
        rule.version,
        rule.content,
        "reference",
        actor=actor,
        reason="manual message reference registration",
        message_id=rule.message_id,
    )
    await record_operation(
        db,
        action="rules.reference",
        group_id=str(group.id),
        user_id=actor,
        source=source,
        feature="rules",
        operation="register_reference",
        status="success",
        detail={"message_id_registered": bool(mid), "link_registered": bool(link)},
    )
    if commit:
        await db.commit()
        await db.refresh(rule)
    else:
        await db.flush()
    return {"ok": True, "rule": _snapshot(rule)}


async def rule_history(
    db: AsyncSession, group_id: str, *, limit: int = 30
) -> List[Dict[str, Any]]:
    rows = (
        await db.execute(
            select(GroupRuleVersion)
            .where(GroupRuleVersion.group_id == str(group_id))
            .order_by(GroupRuleVersion.created_at.desc(), GroupRuleVersion.version.desc())
            .limit(max(1, min(int(limit or 30), 200)))
        )
    ).scalars().all()
    return [
        {
            "id": row.id,
            "version": row.version,
            "change": row.change,
            "actor": row.actor,
            "reason": row.reason,
            "message_id": row.message_id,
            "characters": len(row.content or ""),
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "preview": scrub_text((row.content or "").splitlines()[0] if row.content else "", limit=120),
        }
        for row in rows
    ]


async def rule_exists(db: AsyncSession, group_id: str) -> bool:
    rule = await get_rule_row(db, group_id)
    return bool(rule and (rule.content or "").strip())
