"""Per-group feature settings stored in ``GroupConfig.feature_settings``.

Part 01-10 features are grouped into namespaced sections inside the existing
JSON column so no competing per-group table is introduced.  Every update
writes a fresh dict so SQLAlchemy detects the JSON change.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, Iterable, Optional

DEFAULTS: Dict[str, Dict[str, Any]] = {
    "security": {
        "anti_spam_enabled": False,
        "flood_enabled": False,
        "flood_max_messages": 5,
        "flood_interval_seconds": 10,
        "repeat_enabled": False,
        "repeat_threshold": 3,
        "repeat_window_seconds": 120,
        "gif_enabled": False,
        "gif_max": 3,
        "ads_enabled": False,
        "link_enabled": False,
        "link_max": 3,
        "action": "warn",
        "mute_minutes": 60,
        "warn_limit": 3,
        # What happens when a user reaches the warning ceiling: ban / kick /
        # mute / none.  The default removes the user (ban) per the group policy.
        "warn_action": "ban",
        "delete_violation": True,
        "categories": {},
    },
    "analytics": {
        "timezone": "Asia/Tehran",
        "saved_reports": [],
        "default_range": "24h",
    },
    "entertainment": {
        "enabled": True,
        "categories": ["joke", "fact", "quote", "hafez", "poem", "quran"],
        "cooldown_seconds": 0,
        "dedup_window": 20,
        "default_poet": "حافظ",
    },
    "search": {"enabled": True, "max_results": 5},
    "news": {"enabled": True, "max_items": 8, "keywords": []},
    "weather": {"enabled": True, "default_city": "تهران", "forecast_days": 5},
    "calendar": {"enabled": True, "timezone": "Asia/Tehran"},
    "translation": {"enabled": True, "default_target": "fa"},
    "economy": {"enabled": True, "categories": ["currency", "gold", "coin"]},
    "media": {
        "image_enabled": True,
        "tts_enabled": True,
        "max_prompt_chars": 800,
        "daily_image_limit": 0,
        "daily_tts_limit": 0,
        "default_voice": "",
        "default_language": "fa",
        # Image caption controls (group image generation):
        # ``caption_show_prompt`` writes the generated English prompt under the
        # photo; ``dedication_enabled`` asks the local AI for a short Persian
        # dedication line.
        "caption_show_prompt": True,
        "dedication_enabled": True,
    },
    # Per-group command switches (item 9): one master key for all commands plus a
    # separate toggle per command group, editable from the group dashboard page.
    # ``enabled`` off closes every command group at once; each group key closes
    # only its own commands.  Help and ordinary AI chat are never gated.
    "commands": {
        "enabled": True,
        "locks": True,
        "moderation": True,
        "admins": True,
        "rules": True,
        "cleanup": True,
        "filters": True,
        "fun": True,
        "points": True,
        "ai": True,
    },
    # Herby's in-group personality (Section 4.3): a preset plus an optional
    # free-text persona written by the group owner.  ``enabled`` off restores the
    # default neutral tone; the persona only changes wording, never behaviour.
    "personality": {
        "enabled": True,
        "preset": "friendly",
        "custom_text": "",
    },
    # «محرک» triggers (Section 4.4): a word in an inbound group message runs a
    # bound capability (currently: an immediate reply/mention).  Editable from
    # the dashboard; each item is {word, action, text, enabled}.
    "triggers": {
        "enabled": True,
        "items": [],
    },
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def all_feature_settings(config: Any) -> Dict[str, Dict[str, Any]]:
    raw = getattr(config, "feature_settings", None) if config is not None else None
    raw = raw if isinstance(raw, dict) else {}
    merged: Dict[str, Dict[str, Any]] = {}
    for section, defaults in DEFAULTS.items():
        section_raw = raw.get(section) if isinstance(raw.get(section), dict) else {}
        merged[section] = _deep_merge(defaults, section_raw)
    # Preserve unknown sections written by future code/tests.
    for key, value in raw.items():
        if key not in merged:
            merged[key] = copy.deepcopy(value)
    return merged


def get_feature_settings(config: Any, section: str) -> Dict[str, Any]:
    return dict(all_feature_settings(config).get(section, {}))


def update_feature_settings(config: Any, section: str, updates: Dict[str, Any]) -> Dict[str, Any]:
    raw = getattr(config, "feature_settings", None)
    raw = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    current = raw.get(section)
    current = current if isinstance(current, dict) else {}
    merged = _deep_merge(current, updates or {})
    raw[section] = merged
    # Reassign so SQLAlchemy detects the JSON column change.
    if config is not None:
        config.feature_settings = raw
    return _deep_merge(DEFAULTS.get(section, {}), merged)


def section_enabled(config: Any, section: str, key: str = "enabled") -> bool:
    return bool(get_feature_settings(config, section).get(key, DEFAULTS.get(section, {}).get(key, True)))


def parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().casefold()
    if text in {"1", "true", "yes", "on", "روشن", "فعال", "بله"}:
        return True
    if text in {"0", "false", "no", "off", "خاموش", "غیرفعال", "خیر", ""}:
        return False
    return default


def list_enabled(config: Any, section: str, key: str, values: Iterable[str]) -> list[str]:
    enabled = get_feature_settings(config, section).get(key) or []
    enabled_set = {str(item).casefold() for item in enabled if isinstance(item, (str, int))}
    return [value for value in values if value.casefold() in enabled_set]
