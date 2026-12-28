"""Unicode text styles ("fonts") for Eitaa group titles and messages.

Eitaa/Telegram group titles are plain text: there is no CSS/HTML font picker.
The practical way to have a "font" in a title is Unicode mathematical
alphanumeric characters (for example bold, monospace or script).  Those
characters only exist for Latin letters and digits; Persian/Arabic letters
have no joining, styled Unicode equivalents, so they are kept unchanged and
the result is reported honestly as partial when a mixed title is styled.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# Unicode alphabet builders
# ---------------------------------------------------------------------------

_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_LOWER = "abcdefghijklmnopqrstuvwxyz"
_DIGITS = "0123456789"


def _build_table(
    upper_start: Optional[int] = None,
    lower_start: Optional[int] = None,
    digit_start: Optional[int] = None,
    *,
    upper: Optional[Dict[str, str]] = None,
    lower: Optional[Dict[str, str]] = None,
    digits: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    table: Dict[str, str] = {}
    if upper_start is not None:
        for index, ch in enumerate(_UPPER):
            table[ch] = chr(upper_start + index)
    if lower_start is not None:
        for index, ch in enumerate(_LOWER):
            table[ch] = chr(lower_start + index)
    if digit_start is not None:
        for index, ch in enumerate(_DIGITS):
            table[ch] = chr(digit_start + index)
    for key, value in (upper or {}).items():
        table[key] = value
    for key, value in (lower or {}).items():
        table[key] = value
    for key, value in (digits or {}).items():
        table[key] = value
    return table


def _circled_digits() -> Dict[str, str]:
    mapping = {"0": "\u24ea"}
    for index, ch in enumerate("123456789"):
        mapping[ch] = chr(0x2460 + index)
    return mapping


_STYLE_TABLES: Dict[str, Dict[str, str]] = {
    "bold": _build_table(0x1D400, 0x1D41A, 0x1D7CE),
    "italic": _build_table(
        0x1D434,
        0x1D44E,
        None,
        lower={"h": "\u210e"},
    ),
    "bold_italic": _build_table(0x1D468, 0x1D482, None),
    "sans": _build_table(0x1D5A0, 0x1D5BA, 0x1D7E2),
    "sans_bold": _build_table(0x1D5D4, 0x1D5EE, 0x1D7EC),
    "sans_italic": _build_table(0x1D608, 0x1D622, None),
    "sans_bold_italic": _build_table(0x1D63C, 0x1D656, None),
    "monospace": _build_table(0x1D670, 0x1D68A, 0x1D7F6),
    "double_struck": _build_table(
        0x1D538,
        0x1D552,
        0x1D7D8,
        upper={
            "C": "\u2102",
            "H": "\u210d",
            "N": "\u2115",
            "P": "\u2119",
            "Q": "\u211a",
            "R": "\u211d",
            "Z": "\u2124",
        },
    ),
    "fraktur": _build_table(
        0x1D504,
        0x1D51E,
        None,
        upper={
            "C": "\u212d",
            "H": "\u210c",
            "I": "\u2111",
            "R": "\u211c",
            "Z": "\u2128",
        },
    ),
    "bold_fraktur": _build_table(0x1D56C, 0x1D586, None),
    "script": _build_table(
        0x1D49C,
        0x1D4B6,
        None,
        upper={
            "B": "\u212c",
            "E": "\u2130",
            "F": "\u2131",
            "H": "\u210b",
            "I": "\u2110",
            "L": "\u2112",
            "M": "\u2133",
            "R": "\u211b",
        },
        lower={
            "e": "\u212f",
            "g": "\u210a",
            "o": "\u2134",
        },
    ),
    "bold_script": _build_table(0x1D4D0, 0x1D4EA, None),
    "circled": _build_table(
        0x24B6,
        0x24D0,
        None,
        digits=_circled_digits(),
    ),
    "fullwidth": _build_table(0xFF21, 0xFF41, 0xFF10),
}

SUPPORTED_STYLES: List[str] = list(_STYLE_TABLES)

# Canonical English/Persian/Finglish aliases.  Matching is done after the
# same light normalization as the natural-language parser (ZWNJ removed,
# Arabic yeh/kaf folded, lowercase, whitespace collapsed).
_RAW_ALIASES: Dict[str, str] = {
    # bold
    "bold": "bold",
    "b": "bold",
    "bolder": "bold",
    "بولد": "bold",
    "بولدتر": "bold",
    "ضخیم": "bold",
    "ضخيم": "bold",
    "پررنگ": "bold",
    "توپر": "bold",
    "سیاه": "bold",
    # italic
    "italic": "italic",
    "italics": "italic",
    "ایتالیک": "italic",
    "ایتالیک": "italic",
    "کج": "italic",
    "مایل": "italic",
    # bold italic
    "bold italic": "bold_italic",
    "bolditalic": "bold_italic",
    "bold_italic": "bold_italic",
    "bold-italic": "bold_italic",
    "ایتالیک ضخیم": "bold_italic",
    "ضخیم کج": "bold_italic",
    "بولد ایتالیک": "bold_italic",
    "کج ضخیم": "bold_italic",
    # monospace
    "mono": "monospace",
    "monospace": "monospace",
    "mono space": "monospace",
    "مونو": "monospace",
    "مونواسپیس": "monospace",
    "تک فاصله": "monospace",
    "تکفاصله": "monospace",
    # sans
    "sans": "sans",
    "sans serif": "sans",
    "sansserif": "sans",
    "sans_serif": "sans",
    "سنس": "sans",
    "ساده": "sans",
    "بدون دندانه": "sans",
    "sans bold": "sans_bold",
    "sansbold": "sans_bold",
    "sans_bold": "sans_bold",
    "سنس ضخیم": "sans_bold",
    "سنس بولد": "sans_bold",
    "sans italic": "sans_italic",
    "sansitalic": "sans_italic",
    "sans_italic": "sans_italic",
    "سنس کج": "sans_italic",
    "سنس ایتالیک": "sans_italic",
    "sans bold italic": "sans_bold_italic",
    "sansbolditalic": "sans_bold_italic",
    "sans_bold_italic": "sans_bold_italic",
    "سنس ضخیم کج": "sans_bold_italic",
    # double struck
    "double": "double_struck",
    "double struck": "double_struck",
    "doublestruck": "double_struck",
    "double_struck": "double_struck",
    "outline": "double_struck",
    "دوبل": "double_struck",
    "تودرتو": "double_struck",
    "تو در تو": "double_struck",
    "دوخط": "double_struck",
    "فانتزی": "double_struck",
    # fraktur
    "fraktur": "fraktur",
    "gothic": "fraktur",
    "گوتیک": "fraktur",
    "شکسته": "fraktur",
    "فراکتور": "fraktur",
    "bold fraktur": "bold_fraktur",
    "boldfraktur": "bold_fraktur",
    "bold_fraktur": "bold_fraktur",
    "گوتیک ضخیم": "bold_fraktur",
    "شکسته ضخیم": "bold_fraktur",
    # script
    "script": "script",
    "cursive": "script",
    "handwriting": "script",
    "hand writing": "script",
    "اسکریپت": "script",
    "دست نویس": "script",
    "دستنویس": "script",
    "bold script": "bold_script",
    "boldscript": "bold_script",
    "bold_script": "bold_script",
    "اسکریپت ضخیم": "bold_script",
    "دست نویس ضخیم": "bold_script",
    # circled
    "circle": "circled",
    "circled": "circled",
    "circular": "circled",
    "دایره": "circled",
    "دایره ای": "circled",
    "دایره‌ای": "circled",
    "گرد": "circled",
    # fullwidth
    "wide": "fullwidth",
    "full width": "fullwidth",
    "fullwidth": "fullwidth",
    "full_width": "fullwidth",
    "پهن": "fullwidth",
    "عریض": "fullwidth",
    "تمام عرض": "fullwidth",
    "تمام‌عرض": "fullwidth",
    "plain": "plain",
    "normal": "plain",
    "none": "plain",
    "ساده معمولی": "plain",
    "بدون فونت": "plain",
}


def _normalize_alias(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = text.replace("ي", "ی").replace("ك", "ک")
    text = text.replace("\u200c", "").replace("\u200d", "").replace("\u200e", "").replace("\u200f", "")
    text = text.replace("ـ", "").replace("ِ", "")
    text = re.sub(r"\s+", " ", text)
    return text.strip(" \"'«»`[]()")


def resolve_font_style(name: Any) -> Optional[str]:
    """Return the canonical style key for a font name/alias, or ``None``."""

    normalized = _normalize_alias(name)
    if not normalized:
        return None
    if normalized in FONT_ALIASES:
        return FONT_ALIASES[normalized]
    compact = re.sub(r"[\s_\-]+", "", normalized)
    return FONT_ALIASES_COMPACT.get(compact)


def supported_font_names() -> List[str]:
    return [style for style in SUPPORTED_STYLES] + ["plain"]


def apply_font(text: Any, font: Any) -> Dict[str, Any]:
    """Apply a Unicode text style to the characters that support it.

    Returns a structured result; never claims success when no character could
    be styled (for example a pure Persian title with a Latin-only style).
    """

    original = str(text or "")
    style = resolve_font_style(font)
    if style is None:
        return {
            "ok": False,
            "error": "unknown_font",
            "font": str(font or ""),
            "text": original,
            "converted": 0,
            "unsupported_chars": len(original),
            "partial": False,
            "supported": supported_font_names(),
            "message": (
                "فونت «" + str(font or "") + "» شناخته نشد. فونت‌های پشتیبانی‌شده: "
                + "، ".join(supported_font_names())
            ),
        }
    if style == "plain":
        return {
            "ok": True,
            "font": "plain",
            "text": original,
            "converted": 0,
            "unsupported_chars": 0,
            "partial": False,
            "message": "متن بدون تغییر فونت باقی ماند.",
        }
    table = _STYLE_TABLES[style]
    out: List[str] = []
    converted = 0
    remaining = 0
    for ch in original:
        mapped = table.get(ch)
        if mapped is not None:
            out.append(mapped)
            converted += 1
        else:
            out.append(ch)
            if ch.isalpha() or ch.isdigit() or "\u0600" <= ch <= "\u06ff":
                remaining += 1
    styled = "".join(out)
    if converted == 0:
        return {
            "ok": False,
            "error": "font_unsupported_chars",
            "font": style,
            "text": original,
            "converted": 0,
            "unsupported_chars": remaining,
            "partial": False,
            "supported": supported_font_names(),
            "message": (
                "در ایتا عنوان گروه متن ساده است و فونت CSS ندارد؛ فونت‌های یونیکد "
                "فقط روی حروف لاتین و اعداد قابل اعمال‌اند و این عنوان حرف قابل "
                "تغییری ندارد. حروف فارسی در ایتا فونت جداگانه ندارند."
            ),
        }
    return {
        "ok": True,
        "font": style,
        "text": styled,
        "converted": converted,
        "unsupported_chars": remaining,
        "partial": remaining > 0,
        "message": (
            "فونت روی بخش لاتین/اعداد اعمال شد؛ حروف فارسی در ایتا فونت جداگانه ندارند و بدون تغییر ماندند."
            if remaining > 0
            else "فونت به‌طور کامل اعمال شد."
        ),
    }


def _norm_alias_key(alias: str) -> str:
    return _normalize_alias(alias)


FONT_ALIASES: Dict[str, str] = {
    _norm_alias_key(alias): canonical
    for alias, canonical in _RAW_ALIASES.items()
    if _norm_alias_key(alias)
}
FONT_ALIASES_COMPACT: Dict[str, str] = {
    re.sub(r"[\s_\-]+", "", alias): canonical
    for alias, canonical in FONT_ALIASES.items()
}
