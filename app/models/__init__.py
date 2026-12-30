"""Herby data models.

Importing this package registers every model on the shared SQLAlchemy
``Base`` metadata, which is required for relationship resolution and for
Alembic autogeneration.
"""

from app.models.base import Base, TimestampMixin
from app.models.group import Group, GroupConfig
from app.models.member import Member
from app.models.moderation import Ban, ModerationLog, Restriction
from app.models.message import DeletedMessage, MessageStat
from app.models.command import AutoReply, CustomCommand
from app.models.wordfilter import WordFilter
from app.models.ai import AIConversation
from app.models.invite import InviteLink
from app.models.stats import GroupStat
from app.models.features import (
    ActivityLog,
    ApiSetting,
    AudioGeneration,
    ErrorLog,
    GroupMemory,
    ImageGeneration,
    MemberEvent,
    ScheduledAction,
)
from app.models.auth import (
    DashboardSession,
    DashboardUser,
    DashboardUserGroup,
    RateLimitWindow,
)
from app.models.rules import GroupRule, GroupRuleVersion
from app.models.part10 import (
    CleanupReport,
    ContentItem,
    ContentUsage,
    ProcessedEvent,
    SecurityViolation,
    ServiceCache,
)
from app.models.private_chat import (
    PrivateChatContact,
    PrivateChatMessage,
    PrivateChatSetting,
    PvCannedMessage,
    SubscriptionSetting,
)
from app.models.post_admin import (
    PostAdminRequest,
    PostAdminSetting,
    PostAdminSource,
)

__all__ = [
    "Base",
    "TimestampMixin",
    "Group",
    "GroupConfig",
    "Member",
    "ModerationLog",
    "Ban",
    "Restriction",
    "MessageStat",
    "DeletedMessage",
    "CustomCommand",
    "AutoReply",
    "WordFilter",
    "AIConversation",
    "InviteLink",
    "GroupStat",
    "GroupMemory",
    "ScheduledAction",
    "ImageGeneration",
    "AudioGeneration",
    "ApiSetting",
    "ErrorLog",
    "ActivityLog",
    "MemberEvent",
    "GroupRule",
    "GroupRuleVersion",
    "DashboardUser",
    "DashboardSession",
    "DashboardUserGroup",
    "RateLimitWindow",
    "ProcessedEvent",
    "SecurityViolation",
    "CleanupReport",
    "ContentItem",
    "ContentUsage",
    "ServiceCache",
    "PrivateChatSetting",
    "PrivateChatContact",
    "PrivateChatMessage",
    "PvCannedMessage",
    "SubscriptionSetting",
    "PostAdminSetting",
    "PostAdminSource",
    "PostAdminRequest",
]
