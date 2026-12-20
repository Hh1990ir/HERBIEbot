"""Lock catalog shared by the command parser, the engine and the dashboard.

The list is inspired by the DIGI ANTI Telegram bot lock menu, adapted to
Herby's Persian command console.  Content/send-related locks are mapped to
Eitaa's native ``chatBannedRights`` flags (see :data:`LOCK_RIGHTS_MAP`) and
applied to bound groups through the signed-in Eitaa Web account by the bridge;
locks without an Eitaa equivalent stay Herby-side policy flags.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _norm(text: str) -> str:
    text = (text or "").translate(_DIGITS)
    text = text.replace("ي", "ی").replace("ك", "ک").replace("\u200c", "")
    text = re.sub(r"\s+", " ", text).strip().casefold()
    return text


# ``key`` values are stored inside ``group_configs.locks`` (JSON).
# ``links``, ``photos`` and ``media`` keep their original names for backwards
# compatibility with data saved by earlier Herby versions.
LOCK_DEFINITIONS: List[Dict[str, object]] = [
    {"key": "links", "label": "لینک‌ها", "emoji": "🔗", "aliases": ["لینک", "لینکها", "لینک ها", "لینکدونی", "link", "links", "url"]},
    {"key": "photos", "label": "عکس‌ها", "emoji": "🖼️", "aliases": ["عکس", "عکسها", "عکس ها", "تصویر", "تصاویر", "photo", "photos", "picture"]},
    {"key": "media", "label": "رسانه", "emoji": "🎬", "aliases": ["رسانه", "رسانه ها", "media"]},
    {"key": "videos", "label": "ویدیو و فیلم", "emoji": "📹", "aliases": ["ویدیو", "ویدئو", "فیلم", "کلیپ", "video", "videos", "movie"]},
    {"key": "voice", "label": "ویس", "emoji": "🎙️", "aliases": ["ویس", "صدا", "voice"]},
    {"key": "music", "label": "موزیک", "emoji": "🎵", "aliases": ["موزیک", "آهنگ", "music", "audio"]},
    {"key": "files", "label": "فایل", "emoji": "📎", "aliases": ["فایل", "فایلها", "file", "files", "document"]},
    {"key": "stickers", "label": "استیکر", "emoji": "🧸", "aliases": ["استیکر", "استیکرها", "sticker", "stickers"]},
    {"key": "gifs", "label": "گیف", "emoji": "🎞️", "aliases": ["گیف", "gif", "gifs"]},
    {"key": "forwards", "label": "فوروارد", "emoji": "📤", "aliases": ["فروارد", "فوروارد", "forward", "forwards"]},
    {"key": "usernames", "label": "یوزرنیم", "emoji": "🆔", "aliases": ["یوزرنیم", "نام کاربری", "username", "usernames"]},
    {"key": "hashtags", "label": "هشتگ", "emoji": "#️⃣", "aliases": ["هشتگ", "hashtag", "hashtags"]},
    {"key": "bots", "label": "ربات", "emoji": "🤖", "aliases": ["ربات", "بات", "bot", "bots"]},
    {"key": "emoji", "label": "ایموجی", "emoji": "😀", "aliases": ["ایموجی", "شکلک", "emoji", "emojis"]},
    {"key": "phone", "label": "شماره", "emoji": "📱", "aliases": ["شماره", "شماره تلفن", "phone", "phone number"]},
    {"key": "location", "label": "لوکیشن", "emoji": "📍", "aliases": ["لوکیشن", "موقعیت", "مکان", "location"]},
    {"key": "polls", "label": "نظرسنجی", "emoji": "📊", "aliases": ["نظرسنجی", "poll", "polls"]},
    {"key": "apps", "label": "اپلیکیشن", "emoji": "📲", "aliases": ["اپلیکیشن", "برنامه", "اپ", "app", "apps"]},
    {"key": "text", "label": "متن", "emoji": "📝", "aliases": ["متن", "text"]},
    {"key": "english", "label": "انگلیسی", "emoji": "🔤", "aliases": ["انگلیسی", "english"]},
    {"key": "persian", "label": "فارسی", "emoji": "🔠", "aliases": ["فارسی", "persian"]},
    {"key": "mention", "label": "منشن", "emoji": "🔔", "aliases": ["منشن", "همگانی", "منشن همگانی", "تگ همه", "mention", "mentions"]},
    {"key": "reply", "label": "ریپلی", "emoji": "↩️", "aliases": ["ریپلی", "ریپلای", "reply"]},
    {"key": "long_message", "label": "پیام طولانی", "emoji": "📜", "aliases": ["پیام طولانی", "long message"]},
    {"key": "profanity", "label": "فحاشی", "emoji": "🤬", "aliases": ["فحاشی", "فحش", "profanity"]},
    {"key": "tabchi", "label": "تبچی", "emoji": "🚸", "aliases": ["تبچی", "تب چی", "tabchi"]},
    {"key": "system", "label": "پیام سیستمی", "emoji": "⚙️", "aliases": ["پیام سیستمی", "system"]},
    {"key": "edit", "label": "ویرایش پیام", "emoji": "✏️", "aliases": ["ویرایش", "edit", "edited"]},
    {"key": "video_message", "label": "ویدیو مسیج", "emoji": "🎥", "aliases": ["ویدیو مسیج", "ویدئو مسیج", "ویدیومسیج", "ویدئومسیج", "video message"]},
    {"key": "inline_buttons", "label": "دکمه شیشه‌ای", "emoji": "🔘", "aliases": ["دکمه شیشه ای", "دکمه شیشه‌ای", "inline button", "buttons"]},
    {"key": "bold", "label": "بولد", "emoji": "🅱️", "aliases": ["بولد", "bold"]},
    {"key": "italic", "label": "ایتالیک", "emoji": "ℹ️", "aliases": ["ایتالیک", "italic"]},
    {"key": "code", "label": "کد متن", "emoji": "💻", "aliases": ["کد متن", "code"]},
    {"key": "hyperlink", "label": "هایپرلینک", "emoji": "🔗", "aliases": ["هایپر", "هایپرلینک", "لینک هایپر", "hyperlink", "hyperlink"]},
    {"key": "games", "label": "بازی", "emoji": "🎮", "aliases": ["بازی تلگرامی", "بازی", "game", "games"]},
    {"key": "slash", "label": "اسلش", "emoji": "➗", "aliases": ["اسلش", "slash"]},
]

LOCK_BY_KEY: Dict[str, Dict[str, object]] = {str(item["key"]): item for item in LOCK_DEFINITIONS}
LOCK_KEYS: List[str] = [str(item["key"]) for item in LOCK_DEFINITIONS]

# Longest aliases first so «پیام طولانی» wins over shorter aliases.
_ALIAS_INDEX: List[tuple[str, str]] = sorted(
    (
        (_norm(alias), str(item["key"]))
        for item in LOCK_DEFINITIONS
        for alias in item["aliases"]  # type: ignore[union-attr]
    ),
    key=lambda pair: len(pair[0]),
    reverse=True,
)


def match_lock(text: str) -> Optional[str]:
    """Return the lock key mentioned in ``text`` (normalized internally)."""

    normalized = _norm(text)
    for alias, key in _ALIAS_INDEX:
        if alias and alias in normalized:
            return key
    return None


def lock_label(key: str) -> str:
    item = LOCK_BY_KEY.get(key)
    if not item:
        return key
    return f"{item['emoji']} {item['label']}"


def lock_meta(key: str) -> Dict[str, object]:
    return LOCK_BY_KEY.get(key, {"key": key, "label": key, "emoji": "🔐", "aliases": []})


# ---------------------------------------------------------------------------
# Herby locks -> Eitaa chatBannedRights flags
# ---------------------------------------------------------------------------
#
# Eitaa Web checks the granular flag matching the media type being sent (e.g.
# photos need ``send_photos``), so each lock maps to the exact flags that block
# it.  ``send_messages`` is intentionally NOT used: muting everything at once
# would make partial unlocks impossible.  Locks without an Eitaa right stay
# Herby-side policy flags and are not sent to the bridge.
LOCK_RIGHTS_MAP: Dict[str, tuple[str, ...]] = {
    "links": ("embed_links",),
    "photos": ("send_photos",),
    "media": ("send_media",),
    "videos": ("send_videos", "send_roundvideos"),
    "voice": ("send_voices",),
    "music": ("send_audios",),
    "files": ("send_docs",),
    "stickers": ("send_stickers",),
    "gifs": ("send_gifs",),
    "forwards": ("send_forwarded_messages",),
    "polls": ("send_polls",),
    "games": ("send_games",),
    "inline_buttons": ("send_inline",),
    "text": ("send_plain",),
}

# Every chatBannedRights flag managed by Herby's per-content locks.
MANAGED_RIGHTS: frozenset[str] = frozenset(
    flag for flags in LOCK_RIGHTS_MAP.values() for flag in flags
)

# The seven normal-member checkboxes in Eitaa Web's group permissions dialog
# (``f_000020``) plus the labels shown in Eitaa itself.  Checked = allowed,
# unchecked = banned (stored as ``True`` in ``chatBannedRights.pFlags``).
GROUP_MEMBER_RIGHTS: tuple[str, ...] = (
    "send_messages",
    "send_forwarded_messages",
    "send_media",
    "send_stickers",
    "invite_users",
    "view_participants",
    "embed_links",
)

GROUP_MEMBER_RIGHT_LABELS: Dict[str, str] = {
    "send_messages": "ارسال پیام",
    "send_forwarded_messages": "ارسال پیام فوروارد شده",
    "send_media": "ارسال رسانه",
    "send_stickers": "ارسال استیکر و گیف",
    "invite_users": "افزودن کاربران",
    "view_participants": "مشاهده اعضا",
    "embed_links": "درج لینک",
}

# ``باز گروه`` / Group Baz restores Eitaa's normal open-group profile: exactly
# four member permissions stay open (send text, forwarded messages, media and
# stickers/GIFs) while invite-users, view-participants and embed-links remain
# admin-only.  This matches the live bound Eitaa group's default rights.
GROUP_OPEN_BANNED_RIGHTS: frozenset[str] = frozenset(
    {"invite_users", "view_participants", "embed_links"}
)

# ``قفل گروه`` / Ghofl Group closes all seven normal-member permissions.
GROUP_LOCK_BANNED_RIGHTS: frozenset[str] = frozenset(GROUP_MEMBER_RIGHTS)

PERMISSION_PROFILES = ("locked", "open")

# Stored inside ``group_configs.locks`` (JSON) for full-group lock/open.  All
# other entries in that dict remain the normal per-content lock booleans.
GROUP_PROFILE_KEY = "_group_profile"


def group_permission_flags(
    profile: str,
    baseline: Optional[Mapping[str, Any]] = None,
) -> Dict[str, bool]:
    """Return complete ``chatBannedRights.pFlags`` for a full lock/open.

    Unlike :func:`locks_to_rights` (which preserves the live baseline for
    managed flags), this explicitly sets all seven member permissions so the
    result never depends on what the group's rights happened to be before.
    Non-member flags from the baseline (for example ``change_info``) are kept
    so changing group info remains admin-only as Eitaa had it.

    ``locked`` → all 7 banned (0 permissions open).
    ``open``   → 3 banned, 4 open (send text/forward/media/stickers allowed).
    """

    mode = (profile or "").strip().lower()
    if mode not in PERMISSION_PROFILES:
        raise ValueError(f"Unknown permission profile: {profile!r}")
    flags: Dict[str, bool] = {}
    for key, value in (baseline or {}).items():
        if value and str(key) not in GROUP_MEMBER_RIGHTS:
            flags[str(key)] = True
    banned = (
        GROUP_LOCK_BANNED_RIGHTS
        if mode == "locked"
        else GROUP_OPEN_BANNED_RIGHTS
    )
    for flag in GROUP_MEMBER_RIGHTS:
        if flag in banned:
            flags[flag] = True
    return flags


def apply_group_lock_state(
    locks: Optional[Mapping[str, Any]],
    keys: List[str],
    enabled: bool,
    *,
    full: bool = False,
) -> Dict[str, Any]:
    """Return a new locks dict after locking/unlocking ``keys``.

    Full-group lock/open stores the explicit permission profile so the bridge
    applies Eitaa's 7-permission locked profile (0 open) or open profile
    (exactly 4 open) instead of merging individual content flags into the
    live baseline.
    """

    updated: Dict[str, Any] = dict(locks or {})
    for key in keys:
        updated[key] = bool(enabled)
    if full:
        updated[GROUP_PROFILE_KEY] = "locked" if enabled else "open"
    else:
        updated.pop(GROUP_PROFILE_KEY, None)
    return updated


def group_profile_from_locks(
    locks: Optional[Mapping[str, Any]],
) -> Optional[str]:
    value = (locks or {}).get(GROUP_PROFILE_KEY)
    if isinstance(value, str) and value in PERMISSION_PROFILES:
        return value
    return None


def open_member_rights(
    flags: Optional[Mapping[str, Any]],
) -> List[str]:
    """Return the member-right keys that are open in ``flags``."""

    return [flag for flag in GROUP_MEMBER_RIGHTS if not (flags or {}).get(flag)]


def locks_to_rights(
    locks: Optional[Mapping[str, Any]],
    baseline: Optional[Mapping[str, Any]] = None,
) -> Dict[str, bool]:
    """Merge Herby ``locks`` into Eitaa ``chatBannedRights.pFlags``.

    ``baseline`` is the group's current ``default_banned_rights.pFlags``.  All
    flags managed by Herby's locks are removed from the baseline and re-added
    only for enabled locks, so unlocking really opens the group while unrelated
    baseline rights (e.g. ``change_info``, ``invite_users``) are preserved.
    Returns a ``{flag: True}`` dict suitable for ``syncLocks``.
    """

    flags: Dict[str, bool] = {}
    baseline = baseline or {}
    for key, value in baseline.items():
        if value and key not in MANAGED_RIGHTS:
            flags[str(key)] = True
    locks = locks or {}
    for lock_key, rights in LOCK_RIGHTS_MAP.items():
        if locks.get(lock_key) is True:
            for right in rights:
                flags[right] = True
    return flags


def managed_lock_keys() -> List[str]:
    """Lock keys that have a native Eitaa equivalent (for labels/help)."""

    return [key for key in LOCK_KEYS if key in LOCK_RIGHTS_MAP]
