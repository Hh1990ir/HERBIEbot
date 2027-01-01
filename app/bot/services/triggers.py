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


def normalized_word(word: Any) -> str:
    """Public helper: the canonical form of a trigger word (for de-duplication)."""

    return _normalize(str(word or ""))


# ---------------------------------------------------------------------------
# In-chat trigger management (admins add/list/remove «محرک» from within Eitaa)
# ---------------------------------------------------------------------------

# Word/response separators for an add command.  ``=``/``→`` are unambiguous and
# are tried first; a colon is a fallback (only used when it yields a real word).
_TRIGGER_EQ_RE = re.compile(r"\s*(?:=>|=|→)\s*")
_TRIGGER_COLON_RE = re.compile(r"\s*[:：]\s*")
# Add-verbs (multi-word first so «اضافه کن» is consumed as one unit, not «اضافه»).
_ADD_VERBS_RE = re.compile(
    r"^(?:"
    r"اضافه\s*(?:کردن|کن|بکن)"
    r"|تعریف\s*(?:کردن|کن|بکن)"
    r"|قرار\s*(?:بده|بده|دادن)?"
    r"|اضافه|تعریف|بگذار|بذار|بزن|ذخیره|بنویس|وارد|ثبت|کن|بکن"
    r")\s*(?:را|رو)?\s*"
)


def _cmd_norm(text: str) -> str:
    """Fold Persian variants/case for command keyword matching (keeps values)."""

    out = (text or "").strip()
    out = out.replace("ي", "ی").replace("ك", "ک").replace("ۀ", "ه")
    out = _DIACRITICS.sub("", out)
    out = out.replace("\u200c", " ").replace("\u200e", "").replace("\u200f", "")
    out = re.sub(r"\s+", " ", out)
    return out.casefold()


def _extract_trigger_word(spec: str) -> str:
    """Pull the trigger word out of the left side of an add command."""

    low = _cmd_norm(spec)
    low = re.sub(r"^محرک(?:ها)?\s*(?:را|رو)?\s*", "", low)
    low = _ADD_VERBS_RE.sub("", low)
    # A trailing add-verb («محرک رو X بذار») is stripped too.
    low = re.sub(r"\s+(?:بذار|بگذار|بزن|کن|بکن|قرار\s*بده)$", "", low)
    low = re.sub(r"\s*(?:را|رو)$", "", low).strip()
    low = low.strip(":：«»\"'").strip()
    return low[:200]


def parse_trigger_command(text: str) -> Optional[Dict[str, Any]]:
    """Parse an in-chat trigger-management command written by a group admin.

    Returns ``{"op": "add"|"remove"|"list"|"clear", ...}`` or ``None`` when the
    text is not a trigger command.  The caller enforces admin permission.
    Recognised forms::

        محرک‌ها / لیست محرک‌ها                    -> {"op": "list"}
        محرک <word> = <response>                 -> {"op": "add", "word", "text"}
        محرک <word> → <response> / محرک <word>: <response>
        حذف محرک <word>                          -> {"op": "remove", "word"}
        حذف همه محرک‌ها / پاکسازی محرک‌ها        -> {"op": "clear"}
    """

    raw = (text or "").strip()
    if not raw:
        return None
    low = _cmd_norm(raw)
    if "محرک" not in low and "trigger" not in low:
        return None

    # --- clear all -------------------------------------------------------
    # «همه/تمام» is optional so both «حذف همه محرک‌ها» and «پاکسازی محرک‌ها»
    # work; a following word (e.g. «حذف محرک ادپست») makes fullmatch fail and
    # fall through to the remove branch.
    if re.fullmatch(
        r"(?:حذف|پاکسازی|پاک|برداشتن|پاک کردن|حذف کردن)\s+(?:همه|تمام)?\s*محرک\s*(?:ها)?", low
    ) or re.fullmatch(
        r"محرک\s*(?:ها)?\s*(?:را|رو)?\s*(?:همه\s+)?(?:حذف|پاکسازی|پاک|برداشتن)\s*(?:همه|تمام)?", low
    ):
        return {"op": "clear"}

    # --- list -------------------------------------------------------------
    if low in {"محرک ها"} or re.fullmatch(
        r"(?:لیست|نمایش|فهرست|دیدن)\s*(?:ی?\s*)?محرک\s*(?:ها)?", low
    ):
        return {"op": "list"}

    # --- remove one -------------------------------------------------------
    m = re.fullmatch(r"(?:حذف|برداشتن|لغو|غیرفعال)\s+محرک\s+(.+)", low)
    if m:
        word = re.sub(r"\s+(?:را|رو)$", "", m.group(1).strip()).strip()
        if word and word not in {"همه", "تمام"}:
            return {"op": "remove", "word": word}

    # --- add (word <separator> response) ----------------------------------
    # Try the unambiguous ``=``/``→`` separators first, then a colon; the first
    # split that yields a real word AND a response wins.
    for sep_re in (_TRIGGER_EQ_RE, _TRIGGER_COLON_RE):
        parts = sep_re.split(raw, maxsplit=1)
        if len(parts) != 2:
            continue
        spec, response = parts[0].strip(), parts[1].strip().strip("«»\"'").strip()
        if "محرک" not in _cmd_norm(spec):
            continue
        word = _extract_trigger_word(spec)
        if word and response:
            return {"op": "add", "word": word, "text": response[:1500], "action": "reply"}
    return None
