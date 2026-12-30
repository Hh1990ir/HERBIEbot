"""«محرک» triggers (Section 4.4).

A trigger maps a word/phrase in an inbound group message to a bound capability.
The first working capability is an immediate reply (optionally a mention).  The
list is stored in the group's ``feature_settings["triggers"]`` JSON so no new
table is needed and it is edited from the dashboard.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

MAX_TRIGGERS = 100

ACTIONS = [
    ("reply", "↩️ پاسخ با همین متن (به‌صورت ریپلای)"),
    ("mention", "🔔 پاسخ + منشن کردن مخاطب (با ذکر @یوزرنیم)"),
    ("send", "📨 ارسال همین متن به گروه (بدون ریپلای)"),
]

_ACTION_CODES = {code for code, _ in ACTIONS}

# Persian/Arabic normalization: unify ی/ك, drop diacritics, fold ZWNJ & spaces.
_DIACRITICS = re.compile(r"[\u064B-\u0652\u0640]")


def _normalize(text: str) -> str:
    out = (text or "").strip()
    out = out.replace("ي", "ی").replace("ك", "ک").replace("ۀ", "ه")
    out = _DIACRITICS.sub("", out)
    out = out.replace("\u200c", " ")
    out = re.sub(r"\s+", " ", out)
    return out.casefold()


def _clean_item(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    word = str(raw.get("word") or "").strip()
    if not word:
        return None
    action = str(raw.get("action") or "reply").strip().lower()
    if action not in _ACTION_CODES:
        action = "reply"
    text = str(raw.get("text") or "").strip()
    if len(text) > 1500:
        text = text[:1500]
    if len(word) > 200:
        word = word[:200]
    return {
        "word": word,
        "action": action,
        "text": text,
        "enabled": bool(raw.get("enabled", True)),
    }


def normalize_triggers(raw: Any) -> Dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    items_raw = data.get("items") if isinstance(data.get("items"), list) else []
    items: List[Dict[str, Any]] = []
    for entry in items_raw[:MAX_TRIGGERS]:
        cleaned = _clean_item(entry)
        if cleaned is not None:
            items.append(cleaned)
    return {"enabled": bool(data.get("enabled", True)), "items": items}


def _matches(word: str, text: str) -> bool:
    norm_word = _normalize(word)
    norm_text = _normalize(text)
    if not norm_word or not norm_text:
        return False
    # Latin/digit words get a token boundary check to avoid matching inside a
    # bigger word; Persian words match as a substring (Persian has no spaces
    # inside most words, and the operator picks the trigger explicitly).
    if re.fullmatch(r"[a-z0-9 _-]+", norm_word):
        return re.search(rf"(?<![a-z0-9_]){re.escape(norm_word)}(?![a-z0-9_])", norm_text) is not None
    return norm_word in norm_text


def match_trigger(raw: Any, text: str) -> Optional[Dict[str, Any]]:
    """Return the first enabled trigger whose word appears in ``text``."""

    data = normalize_triggers(raw)
    if not data["enabled"]:
        return None
    for item in data["items"]:
        if item["enabled"] and _matches(item["word"], text):
            return item
    return None


def triggers_payload(raw: Any) -> Dict[str, Any]:
    data = normalize_triggers(raw)
    data["actions"] = [{"code": c, "label": l} for c, l in ACTIONS]
    return data


def clean_triggers_update(updates: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a partial update, returning only the keys actually supplied."""

    updates = updates if isinstance(updates, dict) else {}
    data = normalize_triggers(updates)
    out: Dict[str, Any] = {}
    if "enabled" in updates:
        out["enabled"] = data["enabled"]
    if "items" in updates:
        out["items"] = data["items"]
    return out
