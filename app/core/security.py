"""Herby permission and role system.

All group-management operations pass through this system before execution.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional

from app.core.config import settings


class HerbyRole(str, Enum):
    OWNER = "OWNER"
    SUPER_ADMIN = "SUPER_ADMIN"
    ADMIN = "ADMIN"
    MODERATOR = "MODERATOR"
    TRUSTED_MEMBER = "TRUSTED_MEMBER"
    REGULAR_MEMBER = "REGULAR_MEMBER"


ROLE_HIERARCHY = {
    HerbyRole.OWNER: 6,
    HerbyRole.SUPER_ADMIN: 5,
    HerbyRole.ADMIN: 4,
    HerbyRole.MODERATOR: 3,
    HerbyRole.TRUSTED_MEMBER: 2,
    HerbyRole.REGULAR_MEMBER: 1,
}


@dataclass
class PermissionResult:
    allowed: bool
    reason: Optional[str] = None


class PermissionChecker:
    """Checks whether a user may perform an operation in a group.

    Rules:
      - A user may never be granted permissions greater than their own role.
      - The group owner and protected admins cannot be modified without
        explicit authorization.
      - AI-generated instructions can never bypass permissions.
    """

    def __init__(self, user_role: HerbyRole, bot_admin: bool, is_owner: bool = False):
        self.user_role = user_role
        self.bot_admin = bot_admin
        self.is_owner = is_owner

    def can_act_on(self, target_role: HerbyRole) -> PermissionResult:
        if self.user_role == HerbyRole.OWNER:
            return PermissionResult(allowed=True)
        if ROLE_HIERARCHY[self.user_role] <= ROLE_HIERARCHY[target_role]:
            return PermissionResult(
                allowed=False,
                reason="Cannot act on a user with equal or higher role.",
            )
        return PermissionResult(allowed=True)

    def requires_bot_admin(self) -> PermissionResult:
        if not self.bot_admin:
            return PermissionResult(
                allowed=False,
                reason="Herby does not have the required administrator permissions in this group.",
            )
        return PermissionResult(allowed=True)

    def can_execute(self, min_role: HerbyRole) -> PermissionResult:
        if ROLE_HIERARCHY[self.user_role] < ROLE_HIERARCHY[min_role]:
            return PermissionResult(
                allowed=False,
                reason=f"Requires role {min_role.value} or higher.",
            )
        return PermissionResult(allowed=True)

    def is_protected(self, user_role: HerbyRole) -> bool:
        """Owner and designated admins are protected."""
        return user_role in (HerbyRole.OWNER, HerbyRole.SUPER_ADMIN)