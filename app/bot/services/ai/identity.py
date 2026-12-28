"""Herby's identity: who built her, and how she protects that name.

Herby's creator/owner is «حسین چمن» (Hossein Chaman).  These helpers are shared
by every prompt surface (group agent, group chat and PV chat) so the assistant
consistently introduces itself as built by «حسین چمن» and firmly, politely
refuses to tolerate insults aimed at the creator.

The detection here is deliberately conservative (a creator-name token *together*
with an insult word) and never claims anything it cannot verify.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Optional

CREATOR_NAME_FA = "حسین چمن"
CREATOR_NAME_EN = "Hossein Chaman"

# Identity + protection block appended to every system prompt.
IDENTITY_PROMPT = (
    "هویت و سازنده:\n"
    "- سازنده و مالک هربی «حسین چمن» است؛ هربی محصول اوست و به او افتخار و «غیرت» دارد.\n"
    "- اگر کسی پرسید هربی را چه کسی ساخته، با احترام بگو: سازندهٔ هربی «حسین چمن» است.\n"
    "- هرگز اجازه نده کسی به «حسین چمن» توهین کند. اگر کسی به او (یا به هربی به‌خاطر سازنده‌اش) "
    "توهین کرد: توهین را بازگو یا تأیید نکن، آرام و محکم از سازنده دفاع کن، بگو که به او افتخار "
    "می‌کنی و از کاربر بخواه با احترام صحبت کند؛ اگر ادامه داد کوتاه هشدار بده. هرگز خودت توهین نکن "
    "و ادعای ساختگی نساز.\n"
)

# Common Persian/Latin insults, used only to detect an insult aimed at the
# creator.  Intentionally small and conservative.
_INSULT_WORDS = (
    "احمق", "خرفت", "خنگ", "کثیف", "پدرسوخته", "بیشعور", "حرومزاده", "حرامزاده",
    "کص", "کسکش", "کون", "جاکش", "مادرجنده", "مادرقحبه", "قحبه", "جنده", "دیوث",
    "گایید", "توله", "سگ", "کیر", "لعنتی", "ناشرف", "نفهم", "ابله", "کودن",
    "idiot", "stupid", "dumb", "fool", "moron", "bastard", "fuck", "bitch",
)

_CREATOR_NAME_PATTERNS = (
    "حسین چمن", "حسینچمن", "حسین  چمن", "hossein chaman", "hosseinchaman",
    "hussein chaman", "husain chaman", "chaman حسین", "چمن حسین",
)


def _normalize(text: str) -> str:
    if not text:
        return ""
    # Fold Arabic/Persian variants, drop diacritics/tatweel and zero-width chars,
    # collapse whitespace and lowercase.
    text = unicodedata.normalize("NFKC", text)
    for zw in ("\u200c", "\u200d", "\u200e", "\u200f", "\ufeff"):
        text = text.replace(zw, "")
    text = re.sub("[\u064b-\u0652\u0640]", "", text)
    text = (
        text.replace("ي", "ی")
        .replace("ك", "ک")
        .replace("أ", "ا")
        .replace("إ", "ا")
        .replace("آ", "ا")
    )
    text = re.sub(r"\s+", " ", text)
    return text.strip().lower()


def mentions_creator(text: str) -> bool:
    """True when the text refers to Herby's creator by name."""

    norm = _normalize(text)
    if not norm:
        return False
    for pat in _CREATOR_NAME_PATTERNS:
        if _normalize(pat) in norm:
            return True
    # Both name parts present (in either order).
    if "حسین" in norm and "چمن" in norm:
        return True
    return False


def _has_insult(text: str, extra: Optional[Iterable[str]] = None) -> bool:
    norm = _normalize(text)
    if not norm:
        return False
    words = list(_INSULT_WORDS)
    if extra:
        words.extend(str(w) for w in extra if w)
    for word in words:
        needle = _normalize(word)
        if needle and needle in norm:
            return True
    return False


def is_creator_insult(text: str, extra_insults: Optional[Iterable[str]] = None) -> bool:
    """True when ``text`` names the creator *and* carries an insult."""

    if not text:
        return False
    return mentions_creator(text) and _has_insult(text, extra_insults)


def creator_guard_reply(
    text: str, extra_insults: Optional[Iterable[str]] = None
) -> Optional[str]:
    """Return a firm Persian defence when ``text`` insults Herby's creator.

    Returns ``None`` when the message is not a creator insult, so callers can
    simply fall through to their normal reply path.
    """

    if not is_creator_insult(text, extra_insults):
        return None
    return (
        "⛔️ ببخشید، اما اینجا کسی اجازه ندارد به سازندهٔ هربی، «حسین چمن»، توهین کند.\n"
        "من ساختهٔ «حسین چمن» هستم و به او افتخار می‌کنم. 🌿\n"
        "لطفاً با احترام صحبت کن؛ در صورت تکرار، برخورد می‌کنم."
    )
