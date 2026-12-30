"""Private chats (Eitaa PV) models: settings, contacts, messages, jobs.

All tables are additive and independent from ``groups``: private chats are
handled strictly through the signed-in local Eitaa Web bridge.  PV can run in
``open_access`` mode (default) so any user who messages the account is treated
as a chatbot user, or in allowlist-only mode (``open_access`` off); in both
cases an explicitly ``blocked`` contact is refused.  No table modifies or
replaces existing group/chatbot data.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PrivateChatSetting(Base, TimestampMixin):
    """Singleton private-chat settings row (``id='global'``).

    Disabled by default so enabling PV is always an explicit admin decision.
    """

    __tablename__ = "private_chat_settings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default="global")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ai_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Open access: any user who messages the account is answered as a chatbot
    # (contacts are auto-discovered).  When off, only allowlisted contacts get
    # replies.  Either way a ``blocked`` contact is refused.
    open_access: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Media downloader (YouTube/Instagram etc. via yt-dlp) inside PV chat.
    downloader_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Feature locks (admin toggles): web search inside PV chat, scheduled
    # "ready" messages and honest non-text media replies.  Each is independent
    # so the admin can lock/unlock one PV capability at a time.
    web_search_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    canned_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    nontext_reply_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Optional download condition/gate: the admin writes a condition; a user
    # must satisfy it and be manually approved in the dashboard before the
    # media downloader unlocks for them.
    download_gate_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    download_gate_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)


class PrivateChatContact(Base, TimestampMixin):
    """Dashboard-managed PV allowlist entry (positive Eitaa user/peer id)."""

    __tablename__ = "private_chat_contacts"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    user_id: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    peer_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    first_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    last_name: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    username: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # In open-access mode any sender is auto-registered here; ``blocked`` lets
    # an admin permanently refuse one user even when PV is open to everyone.
    blocked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    auto_discovered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    added_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    # Download gate (condition) state for this user.  ``download_approved`` is
    # the effective unlock; ``download_gate_status`` tracks the review flow
    # (none|pending|approved|rejected) so the dashboard can list who is waiting.
    download_approved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    download_gate_status: Mapped[str] = mapped_column(String(20), default="none", nullable=False)
    download_gate_note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    download_gate_requested_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    download_gate_decided_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    download_gate_decided_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    # Subscription plan assigned to this PV user (free|bronze|silver|gold).
    # Nullable: an unset value resolves to SUBSCRIPTION_DEFAULT_PV_PLAN.
    subscription_plan: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # Optional per-user monthly-download override set from the dashboard
    # («کم/زیاد/ریست»).  NULL means "use the plan limit"; a value (including 0 =
    # unlimited) overrides it for this user only.  ``download_quota_reset_at``
    # lets an admin zero the month's usage so the counter restarts from it.
    download_limit_override: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    download_quota_reset_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Token/credit balance (item 6).  NULL = use the plan's monthly token grant;
    # a decimal value is the admin-set / remaining balance.  Tokens are deducted
    # only after a real bridge ``ok=true`` confirms a send.  ``token_reset_at``
    # marks the last charge/reset so a new month restores the plan grant.
    token_balance: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    token_reset_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Per-user add-on toggles (Section 2).  Each is a nullable boolean: NULL
    # means "inherit the plan default", so an admin can grant (or revoke) one
    # add-on for one user after a fee without changing the whole plan.  The four
    # features detached from the downloader core are topic search, posting to a
    # repository, caption creation and posting to a *specific* repository target.
    addon_topic_search: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    addon_repo_post: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    addon_caption: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    addon_repo_target: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    # Usage mode (Section 2): ``plan`` (ready presets/subscription) or ``tokens``
    # (pay-as-you-go with the token wallet).  NULL resolves to the configured
    # system default.
    billing_mode: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    # «ادمین پست» plan (Section 5/6): bronze|silver|gold.  NULL means the user is
    # *not* post-admin enabled (the subscriptions page lists only non-NULL users).
    post_admin_plan: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    last_message_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PrivateChatMessage(Base, TimestampMixin):
    """Inbound/outbound PV message history shown in the dashboard."""

    __tablename__ = "private_chat_messages"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    contact_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("private_chat_contacts.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    peer_id: Mapped[str] = mapped_column(String(100), nullable=False)
    direction: Mapped[str] = mapped_column(String(8), default="in", nullable=False)
    message_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    reply_to_message_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    message_type: Mapped[str] = mapped_column(String(30), default="text", nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    media: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="received", nullable=False)
    intent: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, index=True, nullable=False
    )


class PvDownloadRequest(Base, TimestampMixin):
    """One interactive media-download session in a PV chat.

    Holds the discovered entries and the user's menu choices (which posts,
    which quality, which caption language) until the download starts.  Status:
    ``awaiting_selection`` -> ``awaiting_quality`` -> ``awaiting_language`` ->
    ``ready`` -> ``downloading`` -> ``queued`` -> ``sent`` / ``partial`` /
    ``failed``; ``cancelled``/``expired`` end it early.
    """

    __tablename__ = "pv_download_requests"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    contact_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("private_chat_contacts.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    peer_id: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="awaiting_selection", nullable=False)
    source_kind: Mapped[str] = mapped_column(String(20), default="url", nullable=False)
    source_ref: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_title: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    extractor: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    entries: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    selected: Mapped[Dict[str, Any]] = mapped_column(JSON, default=list, nullable=False)
    quality: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    caption_lang: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    caption_mode: Mapped[str] = mapped_column(String(20), default="auto", nullable=False)
    total_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    done_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class PvDownloadItem(Base, TimestampMixin):
    """One downloaded post/entry (also the dashboard "archive" record).

    Delivery is only marked ``sent`` by a real bridge outbox result file
    (``ok=true``); queued/pending is never reported as delivered.
    """

    __tablename__ = "pv_download_items"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    request_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("pv_download_requests.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    contact_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("private_chat_contacts.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    peer_id: Mapped[str] = mapped_column(String(100), nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    source_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source_id: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    title: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    is_short: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    quality: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    caption_lang: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    caption: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    file_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    file_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    mime_type: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    size_bytes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # pending | downloading | downloaded | queued | sent | failed | cancelled
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    outbox_item_id: Mapped[Optional[str]] = mapped_column(String(80), index=True, nullable=True)
    result_detail: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Token cost of this item (item 6), computed when it is queued; deducted only
    # once, after a real bridge ``ok=true`` confirms the send.
    token_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    tokens_charged: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class PvCannedMessage(Base, TimestampMixin):
    """A dashboard-authored "ready" message broadcast to all PV users.

    Each message carries its own interval (``interval_minutes``) so HERBIE can
    send it to every active PV contact every N minutes; ``next_run_at`` is the
    due timestamp the background worker checks.  Sending is open-access aware
    and never invents delivery (queued to the bridge outbox only).
    """

    __tablename__ = "pv_canned_messages"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    title: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_sent_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_run_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), index=True, nullable=True
    )
    sent_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)


class PvDownloadPreset(Base, TimestampMixin):
    """A dashboard-managed "ready" download recipe or a per-user default.

    A preset removes the repeated quality/count/part/language/tag questions: the
    user triggers it (by name/number in the chat) and Herby runs the whole
    download with the saved settings.  ``owner_user_id`` NULL means the preset
    is global (available to everyone); otherwise it belongs to one Eitaa user.
    ``is_default`` marks a recipe as the user's automatic default profile applied
    to a plain link so no menu is shown.
    """

    __tablename__ = "pv_download_presets"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4())
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    owner_user_id: Mapped[Optional[str]] = mapped_column(
        String(100), index=True, nullable=True
    )
    source_ref: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    count_spec: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    kind: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    settings: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    run_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class SubscriptionSetting(Base, TimestampMixin):
    """Singleton subscription pricing/rate settings (``id='global'``).

    Holds the admin-editable token price list (same shape as
    ``subscriptions.TOKEN_PRICES``) plus optional per-add-on prices and the
    system default usage mode, so the dashboard can edit every rate the bot
    actually charges — e.g. "each 1080 short costs 3 tokens".  Additive and
    independent from every other table.
    """

    __tablename__ = "subscription_settings"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default="global")
    # ``{"short": {"1080": 2.5, ...}, "long": {...}}`` — mirrors TOKEN_PRICES.
    token_prices: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    # Optional per-add-on price metadata shown in the dashboard (no enforced
    # charge beyond the token wallet).
    addon_prices: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    default_billing_mode: Mapped[str] = mapped_column(
        String(20), default="plan", nullable=False
    )
    updated_by: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
