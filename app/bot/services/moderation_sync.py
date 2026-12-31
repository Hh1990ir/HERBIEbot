"""Match Herby's ban/restriction lists to the platform's.

Whenever Herby's own Eitaa account is an admin of a group, the Eitaa bridge
reads the platform's **banned** (kicked) and **restricted** (limited)
participant lists and writes them into the bridge state file.  This service
reconciles those platform lists into Herby's own ``bans`` / ``restrictions``
tables so the two lists agree:

* a user banned on the platform but missing from Herby's list is added;
* a user Herby added from the platform but who is no longer banned there is
  marked unbanned (``banned_by="eitaa-sync"`` rows only, so manual bans stay).

Everything here is best-effort and honest: it only trusts a bridge list that was
actually read (``moderation_lists.ok``); a failed read never clears a list.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services import eitaa_bridge as bridge_service
from app.models.group import Group
from app.models.member import Member
from app.models.moderation import Ban, ModerationLog, Restriction

logger = logging.getLogger("herby.moderation_sync")

SYNC_ACTOR = "eitaa-sync"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ids(specs: Any) -> List[str]:
    out: List[str] = []
    for spec in specs or []:
        if isinstance(spec, dict):
            value = spec.get("id")
            if value is not None:
                out.append(str(value))
        elif spec is not None:
            out.append(str(spec))
    return out


async def _get_member(db: AsyncSession, group_id: str, user_id: str) -> Member:
    row = (
        await db.execute(
            select(Member).where(Member.group_id == group_id, Member.user_id == str(user_id))
        )
    ).scalars().first()
    if row is None:
        row = Member(group_id=group_id, user_id=str(user_id), status="member")
        db.add(row)
        await db.flush()
    return row


async def sync_group_moderation_lists(db: AsyncSession, group_id: str, gstate: Dict[str, Any]) -> Dict[str, int]:
    """Reconcile one group's platform lists into Herby's ban/restriction tables."""

    lists = gstate.get("moderation_lists")
    if not isinstance(lists, dict) or not lists.get("ok"):
        # A failed/absent read must never clear Herby's list.
        return {"added_bans": 0, "added_restrictions": 0, "lifted_bans": 0, "lifted_restrictions": 0}

    group = await db.get(Group, group_id)
    if group is None:
        return {"added_bans": 0, "added_restrictions": 0, "lifted_bans": 0, "lifted_restrictions": 0}

    moment = _now()
    platform_banned = set(_ids(lists.get("banned")))
    platform_restricted = set(_ids(lists.get("restricted")))

    stats = {"added_bans": 0, "added_restrictions": 0, "lifted_bans": 0, "lifted_restrictions": 0}

    # --- bans -------------------------------------------------------------
    active_bans = (
        await db.execute(
            select(Ban).where(Ban.group_id == group.id, Ban.unbanned_at.is_(None))
        )
    ).scalars().all()
    active_by_user = {str(b.user_id): b for b in active_bans}
    for user_id in platform_banned:
        if user_id in active_by_user:
            continue
        db.add(
            Ban(
                group_id=group.id,
                user_id=user_id,
                banned_by=SYNC_ACTOR,
                reason="همگام‌سازی با لیست بن گروه",
                banned_at=moment,
            )
        )
        member = await _get_member(db, group.id, user_id)
        member.status = "banned"
        db.add(
            ModerationLog(
                group_id=group.id,
                actor_user_id=SYNC_ACTOR,
                target_user_id=user_id,
                action="ban",
                reason="همگام‌سازی با لیست بن گروه",
                status="success",
                result={"source": SYNC_ACTOR},
                platform="eitaa",
            )
        )
        stats["added_bans"] += 1
    for user_id, ban in active_by_user.items():
        if str(ban.banned_by) == SYNC_ACTOR and user_id not in platform_banned:
            ban.unbanned_at = moment
            stats["lifted_bans"] += 1

    # --- restrictions -----------------------------------------------------
    active_restrictions = (
        await db.execute(
            select(Restriction).where(
                Restriction.group_id == group.id, Restriction.lifted_at.is_(None)
            )
        )
    ).scalars().all()
    active_res_by_user = {str(r.user_id): r for r in active_restrictions}
    for user_id in platform_restricted:
        if user_id in active_res_by_user:
            continue
        db.add(
            Restriction(
                group_id=group.id,
                user_id=user_id,
                restriction_type="restrict",
                created_by=SYNC_ACTOR,
                reason="همگام‌سازی با لیست محدودشده‌های گروه",
            )
        )
        member = await _get_member(db, group.id, user_id)
        member.is_restricted = True
        stats["added_restrictions"] += 1
    for user_id, restriction in active_res_by_user.items():
        if (
            str(restriction.created_by) == SYNC_ACTOR
            and restriction.restriction_type == "restrict"
            and user_id not in platform_restricted
        ):
            restriction.lifted_at = moment
            restriction.lift_reason = "همگام‌سازی با لیست گروه"
            stats["lifted_restrictions"] += 1

    return stats


# Herby admin roles (mirrors ``herby_commands._ADMIN_ROLES``); a member whose
# ``herby_role`` is one of these is on Herby's admin list.
_HERBY_ADMIN_ROLES = ("OWNER", "SUPER_ADMIN", "ADMIN", "MODERATOR")


async def sync_group_admins(
    db: AsyncSession, group_id: str, gstate: Dict[str, Any]
) -> Dict[str, int]:
    """Match Herby's admin list to the group's real platform admins (full match).

    The bridge persists the group's actual administrator list (read via
    ``getAdmins`` from the group info); this makes Herby's own admin list agree
    with it exactly: every platform admin is confirmed/promoted (creator ->
    ``OWNER``, admin -> ``ADMIN``) and a Herby admin who is no longer an admin on
    the platform is demoted.  An empty/failed read never wipes the list.
    """

    stats = {"added_admins": 0, "demoted_admins": 0}
    admins = gstate.get("admins")
    if not isinstance(admins, dict) or not admins.get("ok"):
        return stats
    platform = set(_ids(admins.get("ids")))
    if not platform:
        # An empty/failed read must never wipe Herby's admin list.
        return stats
    group = await db.get(Group, group_id)
    if group is None:
        return stats
    roles = admins.get("roles") if isinstance(admins.get("roles"), dict) else {}

    # Confirm/promote every platform administrator.
    for user_id in platform:
        member = await _get_member(db, group.id, user_id)
        role = str(roles.get(user_id) or roles.get(str(user_id)) or "admin").lower()
        if member.herby_role not in _HERBY_ADMIN_ROLES:
            stats["added_admins"] += 1
        member.herby_role = "OWNER" if role == "creator" else "ADMIN"
        member.is_telegram_admin = True

    # Demote Herby admins who are no longer administrators on the platform.
    members = (
        await db.execute(
            select(Member).where(
                Member.group_id == group.id,
                Member.herby_role.in_(_HERBY_ADMIN_ROLES),
            )
        )
    ).scalars().all()
    for member in members:
        if str(member.user_id) not in platform:
            member.herby_role = "REGULAR_MEMBER"
            member.is_telegram_admin = False
            stats["demoted_admins"] += 1
    return stats


def _empty_sync_totals() -> Dict[str, int]:
    return {
        "groups": 0,
        "added_bans": 0,
        "added_restrictions": 0,
        "lifted_bans": 0,
        "lifted_restrictions": 0,
        "added_admins": 0,
        "demoted_admins": 0,
    }


async def sync_bridge_moderation_lists(db: AsyncSession, *, commit: bool = True) -> Dict[str, Any]:
    """Reconcile every admin group's platform ban/restriction/admin lists.

    Reads the bridge state (which the bridge fills from the group info) and makes
    Herby's ban, restriction (mute) and admin lists match the group's real
    platform lists.  Only groups where Herby's own account is an admin are synced.
    """

    try:
        state = bridge_service.read_bridge_state()
    except Exception as exc:  # pragma: no cover - state read guard
        logger.debug("read_bridge_state failed: %s", exc)
        return _empty_sync_totals()

    groups = state.get("groups") if isinstance(state, dict) else None
    if not isinstance(groups, dict):
        return _empty_sync_totals()

    totals = _empty_sync_totals()
    for group_id, gstate in groups.items():
        if not isinstance(gstate, dict) or not gstate.get("self_is_admin"):
            continue
        totals["groups"] += 1
        result = await sync_group_moderation_lists(db, str(group_id), gstate)
        admin_result = await sync_group_admins(db, str(group_id), gstate)
        for key in ("added_bans", "added_restrictions", "lifted_bans", "lifted_restrictions"):
            totals[key] += int(result.get(key) or 0)
        totals["added_admins"] += int(admin_result.get("added_admins") or 0)
        totals["demoted_admins"] += int(admin_result.get("demoted_admins") or 0)
    if commit and any(
        totals[k]
        for k in (
            "added_bans",
            "added_restrictions",
            "lifted_bans",
            "lifted_restrictions",
            "added_admins",
            "demoted_admins",
        )
    ):
        await db.commit()
    return totals
