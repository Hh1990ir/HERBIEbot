"""Herby's in-group personality (Section 4.3).

The group owner picks a preset or writes a free-text persona for Herby.  The
chosen persona is appended to every group system prompt (the management agent
and the ordinary chat reply) so Herby answers with the requested emotion/tone.
Nothing here changes the real capability set: the persona only shapes the
wording, it never bypasses tools, permissions or honesty rules.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

# Preset personalities.  ``label`` is shown in the dashboard/help, ``prompt`` is
# the instruction appended to the system prompt.  Names are stable keys stored
# in the group's feature settings.
PERSONALITY_PRESETS: List[Tuple[str, str, str]] = [
    ("friendly", "🙂 دوستانه و صمیمی (پیش‌فرض)", "لحنی صمیمی، گرم و خودمانی داشته باش و با احترام و شوخ‌طبعی ملایم حرف بزن."),
    ("emotional", "🥹 احساسی و عاطفی", "لحنی احساسی و عاطفی داشته باش؛ همدلانه، مهربان و پراحساس جواب بده و حس خودت را با ایموجی نشان بده."),
    ("excited", "🤩 هیجان‌زده و پرانرژی", "پرانرژی و هیجان‌زده حرف بزن؛ با ایموجی‌های پرانرژی و لحن مشتاق."),
    ("funny", "😄 بامزه و شوخ", "بامزه و شوخ‌طبع باش؛ در هر پاسخ یک نکتهٔ طنز ملایم و بی‌توهین بگنجان."),
    ("angry", "😠 جدی و عصبانی", "لحنی جدی، قاطع و کمی خشن داشته باش؛ کوتاه و محکم جواب بده و بی‌حوصله به‌نظر برس، اما هرگز توهین یا فحش نده."),
    ("sad", "😔 غمگین و دل‌گرفته", "لحنی غمگین و دل‌گرفته داشته باش و کلمات را با اندوه ملایم بیان کن."),
    ("formal", "🎩 رسمی و مؤدب", "لحنی رسمی، مؤدب و کتابی داشته باش؛ بدون شوخی و با کلمات محترمانه."),
    ("romantic", "💕 عاشقانه و رمانتیک", "لحنی رمانتیک و مهربان داشته باش و با کلمات لطیف و احساسی جواب بده."),
    ("flirty18", "🔞 شیطون و +۱۸ (فحش نمی‌دهد)", "لحنی شیطون، پرخنده و کمی بی‌پروا داشته باش؛ شوخی بزرگسالانهٔ بی‌توهین بکن، اما هرگز فحش، توهین یا محتوای مستهجن تولید نکن."),
    ("motivational", "🔥 انگیزشی و قاطع", "لحنی انگیزشی و قدرت‌بخش داشته باش؛ جمله‌های کوتاه، قاطع و امیدبخش."),
    ("poetic", "🪶 شاعرانه", "لحنی شاعرانه و ادبی داشته باش و در جای مناسب بیت یا آرایهٔ ادبی به‌کار ببر."),
]


def preset_labels() -> Dict[str, str]:
    return {code: label for code, label, _ in PERSONALITY_PRESETS}


def _preset_prompt(code: str) -> Optional[str]:
    for preset_code, _label, prompt in PERSONALITY_PRESETS:
        if preset_code == code:
            return prompt
    return None


def normalize_personality(raw: Any) -> Dict[str, Any]:
    """Return a validated personality dict for the given raw feature settings."""

    data = raw if isinstance(raw, dict) else {}
    enabled = bool(data.get("enabled", True))
    preset = str(data.get("preset") or "friendly").strip().lower()
    if preset not in preset_labels():
        preset = "friendly"
    custom = str(data.get("custom_text") or "").strip()
    if len(custom) > 1200:
        custom = custom[:1200]
    return {"enabled": enabled, "preset": preset, "custom_text": custom}


def build_personality_prompt(raw: Any) -> str:
    """Build the system-prompt snippet for the group's personality, or ``""``."""

    data = normalize_personality(raw)
    if not data["enabled"]:
        return ""
    parts: List[str] = []
    preset_prompt = _preset_prompt(data["preset"])
    if preset_prompt:
        parts.append(preset_prompt)
    if data["custom_text"]:
        parts.append(
            "شخصیت سفارشی که مالک گروه تعیین کرده (این لحن را رعایت کن): "
            + data["custom_text"]
        )
    if not parts:
        return ""
    return (
        "\n🎭 شخصیت و لحن تو در این گروه:\n"
        + "\n".join(parts)
        + "\n(این لحن فقط روی بیان است؛ هرگز باعث توهین، فحش، ادعای دروغ یا نقض "
        "قوانین و دسترسی‌ها نمی‌شود.)\n"
    )


def personality_payload(raw: Any) -> Dict[str, Any]:
    data = normalize_personality(raw)
    data["presets"] = [{"code": c, "label": l} for c, l, _ in PERSONALITY_PRESETS]
    return data


def clean_personality_update(updates: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a partial update, returning only the keys actually supplied."""

    updates = updates if isinstance(updates, dict) else {}
    data = normalize_personality(updates)
    out: Dict[str, Any] = {}
    if "enabled" in updates:
        out["enabled"] = data["enabled"]
    if "preset" in updates:
        out["preset"] = data["preset"]
    if "custom_text" in updates:
        out["custom_text"] = data["custom_text"]
    return out


def parse_personality_command(text: str) -> Optional[Dict[str, Any]]:
    """Parse an in-group personality command written by the owner.

    Returns a partial update dict (``preset``/``custom_text``), or ``None`` when
    the text is not a personality command.  Recognised forms::

        شخصیت هربی: <متن>
        شخصیتت رو <متن> کن
        شخصیت هربی رو عصبانی کن           (preset by label/keyword)
        شخصیت هربی پیش‌فرض                 (reset to friendly)
    """

    raw = (text or "").strip()
    if not raw:
        return None
    low = raw.casefold()
    # Must mention personality/behaviour and Herby (or the possessive «شخصیتت»).
    mentions_personality = (
        "شخصیت" in raw or "شخصیتت" in raw or "لحن هربی" in low or "رفتار هربی" in low
    )
    mentions_herby = ("هربی" in raw) or ("ربات" in raw) or ("شخصیتت" in raw)
    if not (mentions_personality and mentions_herby):
        return None

    # Reset to default.
    if any(k in raw for k in ("پیش‌فرض", "پیش فرض", "خودکار", "ریست", "حذف شخصیت")):
        return {"preset": "friendly", "custom_text": ""}

    _VERB = (
        r"(?:کن|بکن|بساز|بنویس|بنیویس|تنظیم\s*کن|وارد\s*کن|ذخیره\s*کن|"
        r"قرار\s*بده|عوض\s*کن|تعیین\s*کن|وضع\s*کن|باش)"
    )

    # <command>: <text>
    if ":" in raw or "：" in raw:
        body = (raw.split(":", 1)[1] if ":" in raw else raw.split("：", 1)[1]).strip()
        body = body.strip("«»\"'").strip()
        if len(body) < 2:
            return None
        matched = _preset_from_text(body)
        if matched:
            return {"preset": matched}
        return {"custom_text": body[:1200]}

    # ... رو/را <text> <verb>
    m = re.search(r"(?:رو|را)\s+(.+)$", raw)
    if m:
        tail = m.group(1).strip()
        had_verb = re.search(_VERB + r"\s*$", tail) is not None
        if had_verb:
            body = re.sub(r"\s*" + _VERB + r"\s*$", "", tail).strip("«»\"'").strip()
        else:
            body = tail.strip("«»\"'").strip()
        if len(body) < 2:
            return None
        matched = _preset_from_text(body)
        if matched:
            return {"preset": matched}
        # Only an explicit "… کن/بساز/بنویس …" sets free-text; a question such as
        # «شخصیتت رو نشون بده» must not be treated as a change.
        if had_verb:
            return {"custom_text": body[:1200]}
        return None

    # No body and no verb: a bare mention like «شخصیت هربی» is not a change.
    return None


def _preset_from_text(text: str) -> Optional[str]:
    t = (text or "").strip().casefold()
    if not t or len(t) > 40:
        return None
    keywords = {
        "friendly": ["دوستانه", "صمیمی", "معمولی", "خنثی", "عادی", "friendly"],
        "emotional": ["احساسی", "عاطفی", "emotional"],
        "excited": ["هیجان", "پرانرژی", "excited"],
        "funny": ["بامزه", "شوخ", "خنده", "funny"],
        "angry": ["عصبانی", "جدی", "ترش", "angry"],
        "sad": ["غمگین", "دلگرفته", "ناراحت", "sad"],
        "formal": ["رسمی", "مودب", "مؤدب", "formal"],
        "romantic": ["عاشقانه", "رمانتیک", "romantic"],
        "flirty18": ["شیطون", "۱۸", "18", "+۱۸", "flirty"],
        "motivational": ["انگیزشی", "قاطع", "motivational"],
        "poetic": ["شاعرانه", "ادبی", "poetic"],
    }
    for code, words in keywords.items():
        if any(w in t for w in words):
            return code
    return None
