"""Saved download presets + per-user default profile ("ready list").

The user asked for a ready-made list so they do not have to re-select
quality/count/part-size/language/tag every time.  This module is the single
source of truth for those recipes:

* a **named preset** (``source_ref`` set) is triggered by its name/number in the
  PV chat and runs the whole download with the saved settings;
* a **default profile** (``is_default`` true, per user) is applied automatically
  to a plain link so no menu is shown;
* a **link queue** simply reuses the same settings for many links at once.

Nothing here talks to the network; it only reads/writes the
``pv_download_presets`` table and serialises recipes for the dashboard/chat.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.private_chat import PvDownloadPreset

logger = logging.getLogger("herby.pv_presets")


# Only these keys are stored in a preset's ``settings`` JSON.
_SETTINGS_KEYS = (
    "quality",
    "caption_lang",
    "part_mode",
    "part_minutes",
    "part_mb",
    "header",
    "destination",
    "tag",
    "send_strategy",
)


def _normalize(text: Any) -> str:
    value = str(text or "").replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ")
    value = " ".join(value.split()).strip().casefold()
    return value


def clean_settings(raw: Any) -> Dict[str, Any]:
    """Keep only recognised settings keys with sane value types."""

    data = raw if isinstance(raw, dict) else {}
    out: Dict[str, Any] = {}
    for key in _SETTINGS_KEYS:
        if key not in data:
            continue
        value = data.get(key)
        if key in {"part_minutes", "part_mb"}:
            try:
                out[key] = int(value) if value not in (None, "", "0") else None
            except (TypeError, ValueError):
                continue
        elif key == "header":
            out[key] = bool(value)
        elif key == "destination":
            if isinstance(value, dict) and value.get("peer_id"):
                out[key] = {
                    "peer_id": str(value.get("peer_id")),
                    "title": value.get("title"),
                    "type": value.get("type"),
                    "username": value.get("username"),
                }
        else:
            if value not in (None, ""):
                out[key] = str(value).strip()
    return out


def preset_dict(preset: PvDownloadPreset) -> Dict[str, Any]:
    return {
        "id": preset.id,
        "name": preset.name,
        "owner_user_id": preset.owner_user_id,
        "global": preset.owner_user_id in (None, ""),
        "source_ref": preset.source_ref,
        "count_spec": preset.count_spec,
        "kind": preset.kind,
        "settings": dict(preset.settings or {}),
        "is_default": bool(preset.is_default),
        "enabled": bool(preset.enabled),
        "created_by": preset.created_by,
        "run_count": int(preset.run_count or 0),
        "last_run_at": preset.last_run_at.isoformat() if preset.last_run_at else None,
        "note": preset.note,
        "created_at": preset.created_at.isoformat() if preset.created_at else None,
    }


async def list_presets(
    db: AsyncSession, user_id: Optional[str] = None, *, include_global: bool = True
) -> List[PvDownloadPreset]:
    conditions = []
    uid = str(user_id or "").strip()
    if uid and include_global:
        conditions = [PvDownloadPreset.owner_user_id == uid, PvDownloadPreset.owner_user_id.is_(None)]
    elif uid:
        conditions = [PvDownloadPreset.owner_user_id == uid]
    elif include_global:
        conditions = [PvDownloadPreset.owner_user_id.is_(None)]
    stmt = select(PvDownloadPreset)
    if conditions:
        from sqlalchemy import or_

        stmt = stmt.where(or_(*conditions))
    stmt = stmt.order_by(PvDownloadPreset.is_default.desc(), PvDownloadPreset.name.asc())
    return list((await db.execute(stmt)).scalars().all())


async def get_preset(db: AsyncSession, preset_id: str) -> Optional[PvDownloadPreset]:
    if not preset_id:
        return None
    try:
        return await db.get(PvDownloadPreset, preset_id)
    except Exception:  # pragma: no cover - defensive
        return None


async def default_preset_for(db: AsyncSession, user_id: str) -> Optional[PvDownloadPreset]:
    """The user's own default profile, else the global default (if enabled)."""

    uid = str(user_id or "").strip()
    for owner in ([uid, None] if uid else [None]):
        stmt = (
            select(PvDownloadPreset)
            .where(
                PvDownloadPreset.is_default.is_(True),
                PvDownloadPreset.enabled.is_(True),
                PvDownloadPreset.owner_user_id.is_(None)
                if owner is None
                else PvDownloadPreset.owner_user_id == owner,
            )
            .order_by(PvDownloadPreset.updated_at.desc())
        )
        row = (await db.execute(stmt)).scalars().first()
        if row is not None:
            return row
    return None


async def save_preset(
    db: AsyncSession,
    *,
    preset_id: Optional[str] = None,
    name: Optional[str] = None,
    owner_user_id: Optional[str] = None,
    source_ref: Optional[str] = None,
    count_spec: Optional[str] = None,
    kind: Optional[str] = None,
    settings: Optional[Dict[str, Any]] = None,
    is_default: Optional[bool] = None,
    enabled: Optional[bool] = None,
    created_by: Optional[str] = None,
    note: Optional[str] = None,
    commit: bool = True,
) -> Dict[str, Any]:
    row: Optional[PvDownloadPreset] = None
    if preset_id:
        row = await db.get(PvDownloadPreset, preset_id)
        if row is None:
            return {"ok": False, "message": "این پریست پیدا نشد."}
    if row is None:
        label = (name or "").strip()
        if not label:
            return {"ok": False, "message": "نام پریست لازم است."}
        row = PvDownloadPreset(name=label[:200])
        db.add(row)

    if name is not None:
        label = str(name).strip()
        if not label:
            return {"ok": False, "message": "نام پریست نمی‌تواند خالی باشد."}
        row.name = label[:200]
    if owner_user_id is not None:
        row.owner_user_id = str(owner_user_id).strip() or None
    if source_ref is not None:
        row.source_ref = str(source_ref).strip()[:2000] or None
    if count_spec is not None:
        row.count_spec = str(count_spec).strip()[:40] or None
    if kind is not None:
        row.kind = str(kind).strip()[:20] or None
    if settings is not None:
        row.settings = clean_settings(settings)
    if enabled is not None:
        row.enabled = bool(enabled)
    if is_default is not None:
        row.is_default = bool(is_default)
        if row.is_default:
            # Flush first so a brand-new row has its id before we exclude it
            # from the "clear every other default" query.
            await db.flush()
            # Only one default per owner: clear the others.
            others = (
                await db.execute(
                    select(PvDownloadPreset).where(
                        PvDownloadPreset.is_default.is_(True),
                        PvDownloadPreset.id != row.id,
                        PvDownloadPreset.owner_user_id.is_(None)
                        if row.owner_user_id is None
                        else PvDownloadPreset.owner_user_id == row.owner_user_id,
                    )
                )
            ).scalars().all()
            for other in others:
                other.is_default = False
    if created_by is not None and row.created_by is None:
        row.created_by = str(created_by)[:100]
    if note is not None:
        row.note = str(note)[:2000] or None

    if commit:
        await db.commit()
        await db.refresh(row)
    else:
        await db.flush()
    return {"ok": True, "preset": preset_dict(row)}


async def delete_preset(db: AsyncSession, preset_id: str, commit: bool = True) -> Dict[str, Any]:
    row = await db.get(PvDownloadPreset, preset_id)
    if row is None:
        return {"ok": False, "message": "این پریست پیدا نشد."}
    await db.delete(row)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return {"ok": True, "preset_id": preset_id}


async def match_preset(
    db: AsyncSession, user_id: str, text: str
) -> Optional[PvDownloadPreset]:
    """Return a preset the user triggered by name or «پریست N»/«دانلود N».

    Matching is deliberately conservative: the whole message must be the preset
    name or a numbered reference, so ordinary chat is never hijacked.
    """

    raw = _normalize(text)
    if not raw or len(raw) > 120:
        return None
    rows = [p for p in await list_presets(db, user_id) if p.enabled]
    if not rows:
        return None
    import re

    numbered = re.match(r"^(?:پریست|دانلود|اماده|آماده|preset|run)\s*#?\s*(\d{1,3})$", raw)
    if numbered:
        idx = int(numbered.group(1))
        if 1 <= idx <= len(rows):
            return rows[idx - 1]
        return None
    for preset in rows:
        if _normalize(preset.name) == raw:
            return preset
    return None
