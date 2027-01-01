"""Schemas for Herby's in-group chatbot.

Herby works through the user's normal Eitaa Web account: inbound group events
reach the inbound webhook from the local Eitaa Web bridge (or from the dashboard
simulator), and the bridge sends replies and executes account actions through
the same signed-in account.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field


TriggerMode = Literal["all", "addressed", "prefix", "commands_only"]


class ChatbotConfigUpdate(BaseModel):
    """Partial update for ``GroupConfig.ai_config``."""

    enabled: Optional[bool] = None
    commands_enabled: Optional[bool] = None
    ai_enabled: Optional[bool] = None
    trigger: Optional[TriggerMode] = None
    prefix: Optional[str] = Field(default=None, max_length=30)
    admin_only_commands: Optional[bool] = None
    self_protect: Optional[bool] = None


class InboundReplyTo(BaseModel):
    """The message this inbound event replies to (optional)."""

    message_id: Optional[int] = None
    text: Optional[str] = Field(default=None, max_length=4000)
    from_bot: bool = False
    is_bot: bool = False
    user_id: Optional[str] = Field(default=None, max_length=100)

    @property
    def bot(self) -> bool:
        return bool(self.from_bot or self.is_bot)


class InboundUser(BaseModel):
    """Telegram-like sender object accepted by the webhook."""

    id: Optional[str] = Field(default=None, max_length=100)
    user_id: Optional[str] = Field(default=None, max_length=100)
    first_name: Optional[str] = Field(default=None, max_length=120)
    last_name: Optional[str] = Field(default=None, max_length=120)
    username: Optional[str] = Field(default=None, max_length=120)
    is_admin: bool = False


class ChatbotEventRequest(BaseModel):
    """A group event accepted by the inbound webhook.

    ``event`` is ``message`` for a normal group message, ``member_join`` for a
    new member (welcome) or ``member_leave`` for a member who left (goodbye).
    A bridge can send flat user fields or a Telegram-like ``user`` object.
    """

    event: Literal["message", "member_join", "member_leave"] = "message"
    group_id: Optional[str] = Field(default=None, max_length=100)
    chat_id: Optional[str] = Field(default=None, max_length=512)

    text: str = Field(default="", max_length=4000)
    message_id: Optional[int] = None
    message_type: str = Field(default="text", max_length=30)
    date: Optional[datetime] = None

    user_id: Optional[str] = Field(default=None, max_length=100)
    first_name: Optional[str] = Field(default=None, max_length=120)
    last_name: Optional[str] = Field(default=None, max_length=120)
    username: Optional[str] = Field(default=None, max_length=120)
    is_admin: bool = False
    user: Optional[InboundUser] = None

    reply_to: Optional[InboundReplyTo] = None
    member_count: Optional[int] = Field(default=None, ge=0)

    # Bridges normally want the bot to answer in the group.  Dry-run callers
    # (tests/dashboard preview) can turn this off.
    send_to_group: bool = True
    save_stats: bool = True

    # True when this event came from the local Eitaa Web bridge.  In that mode
    # the bridge sends the engine's reply itself as a real MTProto reply to the
    # triggering message and executes the returned admin actions.
    bridge: bool = False

    # Set this to true when forwarding a message sent by the bot itself; it
    # prevents an accidental reply loop.
    is_bot: bool = False

    # ---- Private chats (Eitaa PV / DM) via the signed-in Web bridge --------
    # Only the local bridge posts payloads with ``private_chat=true``.  PV
    # events are routed to the private-chat service, never to group
    # commands/management.
    private_chat: bool = False
    peer_id: Optional[str] = Field(default=None, max_length=100)
    bridge_mid: Optional[str] = Field(default=None, max_length=128)
    media: Optional[Dict[str, Any]] = None
    media_meta: Optional[Dict[str, Any]] = None


class PrivateChatSettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    ai_enabled: Optional[bool] = None
    open_access: Optional[bool] = None
    downloader_enabled: Optional[bool] = None
    web_search_enabled: Optional[bool] = None
    canned_enabled: Optional[bool] = None
    nontext_reply_enabled: Optional[bool] = None
    download_gate_enabled: Optional[bool] = None
    download_gate_text: Optional[str] = Field(default=None, max_length=4000)


class PvCannedMessageCreate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    text: str = Field(..., min_length=1, max_length=4000)
    interval_minutes: int = Field(default=60, ge=1, le=43200)
    enabled: bool = True


class PvCannedMessageUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    text: Optional[str] = Field(default=None, max_length=4000)
    interval_minutes: Optional[int] = Field(default=None, ge=1, le=43200)
    enabled: Optional[bool] = None


class PrivateChatGateDecision(BaseModel):
    approve: bool
    note: Optional[str] = Field(default=None, max_length=1000)


class PrivateChatContactCreate(BaseModel):
    user_id: Optional[str] = Field(default=None, max_length=100)
    username: Optional[str] = Field(default=None, max_length=120)
    first_name: Optional[str] = Field(default=None, max_length=120)
    last_name: Optional[str] = Field(default=None, max_length=120)
    note: Optional[str] = Field(default=None, max_length=500)


class PrivateChatContactUpdate(BaseModel):
    enabled: Optional[bool] = None
    blocked: Optional[bool] = None
    note: Optional[str] = Field(default=None, max_length=500)
    first_name: Optional[str] = Field(default=None, max_length=120)
    last_name: Optional[str] = Field(default=None, max_length=120)
    username: Optional[str] = Field(default=None, max_length=120)


class PvDownloadLimitUpdate(BaseModel):
    """Dashboard «کم/زیاد/ریست» control for one PV user's monthly cap.

    ``action`` is ``increase``/``decrease`` (move the override by ``step``),
    ``reset`` (drop the override so the plan limit applies again),
    ``reset_usage`` (restart this month's counter from now) or ``set`` (an
    explicit ``value``; ``0`` = unlimited).
    """

    action: Literal["increase", "decrease", "reset", "reset_usage", "set"] = "set"
    value: Optional[int] = Field(default=None, ge=0, le=1_000_000)
    step: int = Field(default=5, ge=1, le=1000)


class PvTokenUpdate(BaseModel):
    """Dashboard control for one PV user's token balance (item 6).

    ``action`` is ``increase``/``decrease`` (move the balance by ``step``),
    ``reset`` (drop an explicit balance so the plan grant applies), 
    ``reset_to_grant`` (set it to the plan's monthly grant) or ``set`` (an
    explicit decimal ``value``; ``0`` = no tokens left).
    """

    action: Literal["increase", "decrease", "reset", "reset_to_grant", "set"] = "set"
    value: Optional[float] = Field(default=None, ge=0, le=10_000_000)
    step: float = Field(default=5.0, ge=0.1, le=100_000)


class PvDownloadPresetCreate(BaseModel):
    """A saved "ready" download recipe or a user's default profile."""

    name: str = Field(..., min_length=1, max_length=200)
    owner_user_id: Optional[str] = Field(default=None, max_length=100)
    source_ref: Optional[str] = Field(default=None, max_length=2000)
    count_spec: Optional[str] = Field(default=None, max_length=40)
    kind: Optional[str] = Field(default=None, max_length=20)
    settings: Dict[str, Any] = Field(default_factory=dict)
    is_default: bool = False
    enabled: bool = True
    note: Optional[str] = Field(default=None, max_length=2000)


class PvDownloadPresetUpdate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=200)
    owner_user_id: Optional[str] = Field(default=None, max_length=100)
    source_ref: Optional[str] = Field(default=None, max_length=2000)
    count_spec: Optional[str] = Field(default=None, max_length=40)
    kind: Optional[str] = Field(default=None, max_length=20)
    settings: Optional[Dict[str, Any]] = None
    is_default: Optional[bool] = None
    enabled: Optional[bool] = None
    note: Optional[str] = Field(default=None, max_length=2000)


class PvCookiesUpload(BaseModel):
    """Admin-submitted Netscape cookies.txt content (fixes YouTube bot-checks)."""

    content: str = Field(..., min_length=1, max_length=2_000_000)


class PvDownloaderSettingsUpdate(BaseModel):
    """Dashboard-set downloader default send strategy.

    ``send_strategy`` is either ``all_first`` (download every post first, then
    upload one by one) or ``stream`` (upload each post the moment its own
    download finishes).  Split posts always behave like ``all_first``.
    """

    send_strategy: Optional[str] = Field(default=None, max_length=40)


class PvPotProviderUpdate(BaseModel):
    """Set the bgutil PO-token provider URL and/or script path (plugin config).

    Empty strings clear the corresponding override so the env value (if any)
    applies again.
    """

    url: Optional[str] = Field(default=None, max_length=500)
    script: Optional[str] = Field(default=None, max_length=1000)


class SubscriptionAssign(BaseModel):
    """Assign a subscription plan to groups (per group) or PV users (per user).

    ``ids`` empty means "all subjects" (select-all).  ``plan`` must be a valid
    code of the matching family; the endpoint validates it.
    """

    plan: str = Field(..., min_length=1, max_length=20)
    ids: List[str] = Field(default_factory=list)


class PvAddonUpdate(BaseModel):
    """Per-user downloader add-ons + usage mode (Section 2).

    ``addons`` maps an add-on name (``topic_search``/``repo_post``/``caption``/
    ``repo_target``) to ``True``/``False`` (grant/revoke for this user) or
    ``"default"``/``None`` (clear the override so the plan default applies).
    ``billing_mode`` is ``plan``/``tokens`` or ``"default"``/``None`` to clear.
    ``ids`` empty means "all PV users" (select-all).
    """

    ids: List[str] = Field(default_factory=list)
    addons: Optional[Dict[str, Any]] = None
    billing_mode: Optional[str] = Field(default=None, max_length=20)


class SubscriptionPricingUpdate(BaseModel):
    """Admin-edited subscription rates (Section 2/6).

    ``token_prices`` mirrors ``subscriptions.TOKEN_PRICES`` (``{"short": {...},
    "long": {...}}``); values are validated and clamped by the service.
    ``default_billing_mode`` is ``plan`` or ``tokens``.
    """

    token_prices: Optional[Dict[str, Any]] = None
    addon_prices: Optional[Dict[str, Any]] = None
    default_billing_mode: Optional[str] = Field(default=None, max_length=20)


class PostAdminSettingsUpdate(BaseModel):
    """Master switches + editable rates/volumes for «ادمین پست» (Section 5/6)."""

    enabled: Optional[bool] = None
    telegram_enabled: Optional[bool] = None
    volumes: Optional[Dict[str, Any]] = None
    prices: Optional[Dict[str, Any]] = None
    note: Optional[str] = Field(default=None, max_length=500)


class PostAdminSourceCreate(BaseModel):
    """Save a source channel to copy posts from."""

    name: str = Field(..., min_length=1, max_length=200)
    link: str = Field(..., min_length=1, max_length=500)
    platform: str = Field(default="telegram", max_length=20)
    owner_user_id: Optional[str] = Field(default=None, max_length=100)
    contact_id: Optional[str] = Field(default=None, max_length=64)
    note: Optional[str] = Field(default=None, max_length=500)


class PostAdminRequestCreate(BaseModel):
    """Create/edit one «ادمین پست» job with its saved pre-finalization answers."""

    user_id: str = Field(..., min_length=1, max_length=100)
    contact_id: Optional[str] = Field(default=None, max_length=64)
    peer_id: Optional[str] = Field(default=None, max_length=100)
    title: Optional[str] = Field(default=None, max_length=200)
    source_ref: Optional[str] = Field(default=None, max_length=500)
    source_id: Optional[str] = Field(default=None, max_length=64)
    target_kind: str = Field(default="repo", max_length=20)
    target_peer_id: Optional[str] = Field(default=None, max_length=100)
    target_title: Optional[str] = Field(default=None, max_length=300)
    schedule_mode: str = Field(default="immediate", max_length=20)
    interval_minutes: int = 60
    posts_per_run: int = 1
    run_hour: int = 9
    run_minute: int = 0
    options: Optional[Dict[str, Any]] = None


class PostAdminRequestUpdate(BaseModel):
    """Partial edit of an existing request (same fields, all optional)."""

    title: Optional[str] = Field(default=None, max_length=200)
    source_ref: Optional[str] = Field(default=None, max_length=500)
    source_id: Optional[str] = Field(default=None, max_length=64)
    target_kind: Optional[str] = Field(default=None, max_length=20)
    target_peer_id: Optional[str] = Field(default=None, max_length=100)
    target_title: Optional[str] = Field(default=None, max_length=300)
    schedule_mode: Optional[str] = Field(default=None, max_length=20)
    interval_minutes: Optional[int] = None
    posts_per_run: Optional[int] = None
    run_hour: Optional[int] = None
    run_minute: Optional[int] = None
    options: Optional[Dict[str, Any]] = None


class PostAdminPlanAssign(BaseModel):
    """Assign a post-admin plan to PV users (``plan`` empty = disable)."""

    plan: str = Field(default="", max_length=20)
    ids: List[str] = Field(default_factory=list)


class ChatbotSimulateRequest(BaseModel):
    """A fake group message typed in the dashboard simulator."""

    text: str = Field(min_length=1, max_length=4000)
    name: str = Field(default="علی رضایی", max_length=120)
    username: Optional[str] = Field(default=None, max_length=120)
    user_id: str = Field(default="1001", max_length=100)
    is_admin: bool = True
    reply_to_bot: bool = False
    reply_to_text: Optional[str] = Field(default=None, max_length=4000)
    send_to_group: bool = False
    save_stats: bool = True


class BridgeStartRequest(BaseModel):
    """Start the local Eitaa Web bridge (login window or background runner)."""

    login: bool = False
    headed: bool = False
    # When true, stop a running bridge first and create a fresh one. Used by
    # the "open Eitaa Web login window" action so an existing headless bridge
    # does not silently answer "already running".
    restart: bool = False


class BridgeRestartRequest(BaseModel):
    """Recreate the shared Eitaa Web bridge (defaults to the login window)."""

    login: bool = True
    headed: bool = True


class BridgeBindRequest(BaseModel):
    """Bind a Herby group to a dialog found in the signed-in Eitaa Web account."""

    peer_id: str = Field(min_length=1, max_length=64)
