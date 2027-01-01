"""Strict natural-language command parser (Persian / English / Finglish).

Herby distinguishes **standalone direct commands** from normal conversation:

* A direct command such as ``قفل گروه``، ``Ghofl Group``، ``Group ro ghofl
  kon``، ``Group Baz``، ``Amar`` or ``قوانین گروه را بگو`` is matched as a
  whole sentence and executes deterministically.
* Anything with extra explanation or a different meaning (for example
  ``Amar Bazi Manchester United`` or a long paragraph mentioning «قوانین») is
  **not** treated as a command and is left to the AI agent instead.

The parser is dependency-free and preserves ``ParsedCommand`` fields used by
the rest of Herby.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from app.bot.services.fonts import FONT_ALIASES, resolve_font_style
from app.bot.services.locks import match_lock

_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


@dataclass
class ParsedCommand:
    intent: str
    target_user: Optional[str] = None
    target_message: Optional[int] = None
    action: Optional[str] = None
    duration: Optional[str] = None
    duration_minutes: Optional[int] = None
    content_type: Optional[str] = None
    group: Optional[str] = None
    amount: Optional[int] = None
    text_arg: Optional[str] = None
    text_arg2: Optional[str] = None
    font: Optional[str] = None
    raw: str = ""


def _normalize(text: str) -> str:
    text = (text or "").translate(_PERSIAN_DIGITS)
    text = text.replace("ي", "ی").replace("ك", "ک")
    text = text.replace("\u200c", "").replace("\u200e", "").replace("\u200f", "")
    text = re.sub(r"[!؟?.,،؛;:]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _answer_normalize(text: str) -> str:
    """Normalisation with more punctuation kept (used for key=value commands)."""

    text = (text or "").translate(_PERSIAN_DIGITS)
    text = text.replace("ي", "ی").replace("ك", "ک")
    return re.sub(r"\s+", " ", text).strip()


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


# Whole-token Finglish/English aliases used only for command detection.  They
# are deliberately limited to standalone command words so names/topics such as
# «Manchester United» remain untouched.
_COMMAND_TOKENS: Dict[str, str] = {
    "group": "گروه",
    "groups": "گروه",
    "gorooh": "گروه",
    "goruh": "گروه",
    "channel": "کانال",
    "channels": "کانال",
    "ro": "رو",
    "ra": "را",
    "ghofl": "قفل",
    "ghof": "قفل",
    "ghfl": "قفل",
    "qofl": "قفل",
    "lock": "قفل",
    "locked": "قفل",
    "close": "قفل",
    "baz": "باز",
    "open": "باز",
    "unlock": "باز",
    "unlocked": "باز",
    "kon": "کن",
    "konid": "کنید",
    "bokon": "بکن",
    "beband": "ببند",
    "amar": "آمار",
    "stats": "آمار",
    "groupstats": "آمار",
    "hame": "همه",
    "hameh": "همه",
    "all": "همه",
    "ghavanin": "قوانین",
    "ghavaneen": "قوانین",
    "ghanoon": "قانون",
    "rules": "قوانین",
    "mute": "سکوت",
    "silence": "سکوت",
    "unmute": "لغو سکوت",
    "ban": "بن",
    "block": "مسدود",
    "unban": "رفع بن",
    "unblock": "رفع مسدودیت",
    "kick": "اخراج",
    "remove": "اخراج",
    "promote": "ارتقا به مدیر",
    "demote": "عزل مدیر",
    "admin": "ادمین",
    "admins": "ادمین",
    "moderator": "مدیر",
    "user": "کاربر",
    "users": "کاربران",
    "member": "عضو",
    "members": "اعضا",
    "message": "پیام",
    "messages": "پیام‌ها",
    "warn": "اخطار",
    "pin": "پین",
    "unpin": "آنپین",
    "help": "راهنما",
    "reload": "لود",
    "joke": "جوک",
    "jokes": "جوک",
    "lotife": "لطیفه",
    "latife": "لطیفه",
    "fact": "فکت",
    "facts": "فکت",
    "fuck": "فکت",
    "danestani": "دانستنی",
    "quote": "عبارت",
    "quotes": "عبارت",
    "daily": "روزانه",
    "weather": "هوا",
    "forecast": "هوا",
    "ghoflkon": "قفل کن",
}


def _canonical_command(low: str) -> str:
    tokens = [t for t in re.split(r"\s+", low.strip()) if t]
    out: List[str] = []
    for token in tokens:
        # Peel simple Persian suffixes from Finglish verbs (ghofl kon / ghoflkon).
        replacement = _COMMAND_TOKENS.get(token)
        if replacement is None and token.endswith("kon") and len(token) > 3:
            base = token[:-3]
            mapped = _COMMAND_TOKENS.get(base)
            if mapped in {"قفل", "باز"}:
                out.extend([mapped, "کن"])
                continue
        out.append(replacement or token)
    return " ".join(out).strip()


_BOT_ADDRESSES = ("هربی", "هربى", "herby", "herbi", "herbee")


def _strip_bot_address(text: str) -> str:
    """Remove a leading «هربی» / «Herbi» address from a short command."""

    cleaned = (text or "").strip()
    for name in _BOT_ADDRESSES:
        pattern = rf"^\s*{re.escape(name)}\s*[،,:؛;.!؟\-]*\s*"
        updated = re.sub(pattern, "", cleaned, count=1, flags=re.IGNORECASE)
        if updated != cleaned:
            return updated.strip()
    return cleaned


def _word_in(text: str, *words: str) -> bool:
    for word in words:
        if re.search(rf"(?:^|\s){re.escape(word)}(?=\s|$)", text):
            return True
    return False


def _clean_arg(value: str) -> str:
    value = (value or "").strip().strip("«»\"'“”`")
    value = re.sub(r"\s+(?:را|رو)$", "", value).strip()
    return value


_WORD_NUMBERS = {
    "یک": 1,
    "یه": 1,
    "دو": 2,
    "سه": 3,
    "چهار": 4,
    "پنج": 5,
    "شش": 6,
    "هفت": 7,
    "هشت": 8,
    "نه": 9,
    "ده": 10,
    "پانزده": 15,
    "بیست": 20,
    "سی": 30,
    "چهل": 40,
    "پنجاه": 50,
    "شصت": 60,
}


def _parse_duration(text: str) -> Optional[int]:
    """Return minutes for phrases such as «یک ساعت», «30 دقیقه», «2 روز»."""

    text = _normalize(text)
    match = re.search(
        r"(\d+)\s*(دقیقه|دقيقه|ساعت|روز|هفته|ماه|minute|minutes|hour|hours|day|days|week|month)",
        text.casefold(),
    )
    if match:
        amount = int(match.group(1))
        unit = match.group(2)
    else:
        words = "|".join(_WORD_NUMBERS.keys())
        word_match = re.search(
            rf"({words})\s*(دقیقه|ساعت|روز|هفته|ماه)",
            text,
        )
        if not word_match:
            return None
        amount = _WORD_NUMBERS[word_match.group(1)]
        unit = word_match.group(2)

    if unit in ("دقیقه", "دقيقه", "minute", "minutes"):
        return amount
    if unit in ("ساعت", "hour", "hours"):
        return amount * 60
    if unit in ("روز", "day", "days"):
        return amount * 24 * 60
    if unit in ("هفته", "week"):
        return amount * 7 * 24 * 60
    if unit in ("ماه", "month"):
        return amount * 30 * 24 * 60
    return None


def _extract_duration(normalized: str, intent: str) -> Tuple[Optional[int], Optional[str]]:
    match = re.search(
        r"(?:\d+|یک|یه|دو|سه|چهار|پنج|شش|هفت|هشت|نه|ده)\s*"
        r"(?:دقیقه|دقيقه|ساعت|روز|هفته|ماه|minute|hour|day|week|month)",
        normalized,
        re.IGNORECASE,
    )
    minutes = _parse_duration(normalized)
    if minutes is not None:
        return minutes, (match.group(0) if match else None)
    # DIGI ANTI style: a bare number in a mute command means minutes (e.g.
    # «سکوت 26» = 26 minutes).  Long numbers such as «سکوت 9999999» are also a
    # duration in minutes — never a user id — so ids can't collide with a
    # timing value.  To target a user, use their @username or reply to them.
    if intent == "mute_user":
        bare = re.search(r"(?<!\d)(\d{1,8})(?!\d)", normalized)
        if bare:
            amount = int(bare.group(1))
            if 0 < amount <= 100_000_000:
                return amount, f"{amount} دقیقه"
    return None, (match.group(0) if match else None)


_STOPWORDS = {
    "بن", "ban", "مسدود", "مسدودیت", "سکوت", "میوت", "mute", "اخطار", "هشدار",
    "warn", "کسر", "رفع", "لغو", "پایان", "حذف", "پاک", "پاکسازی", "پاککردن",
    "اخراج", "کیک", "بیرون", "kick", "پین", "سنجاق", "pin", "کاربر", "عضو",
    "را", "رو", "کن", "کنید", "بده", "بدهید", "مدیر", "ادمین", "admin",
    "ویژه", "special", "افزودن", "اضافه", "عزل", "غزل", "برکنار", "ارتقا",
    "ارتقاء", "لیست", "نمایش", "اسپم", "اسپمها", "پیام", "پیامها", "دیلیت",
    "دقیقه", "ساعت", "روز", "هفته", "ماه", "مدت", "به", "از", "با", "و", "در",
    "برای", "خودکار", "پاسخ", "جواب", "فیلتر", "فیلترها", "کلمه", "عبارت",
    "تست", "گروه", "همه", "تمام", "لینک", "دعوت", "قوانین", "ممنوع", "قفل",
    "باز", "بازکردن", "بازکن", "ببند", "بسته", "کنش", "شود", "بشه", "این",
    "آن", "یک", "یه", "میخواهم", "میخوام", "لطفا", "لطفاً", "بکن",
    "مثلا", "مثلاً", "تعداد", "سقف", "کاربران", "کاربرهای",
    "مدیران", "مدیرهای", "ویژهها", "ویژههای", "تا", "توسط", "دادن",
    "شده", "شد", "است", "هست", "باشه",
    "امتیاز", "مثبت", "منفی", "امتیازدهی", "لود", "آمار", "گزارش", "درود", "سلام",
}


def _extract_target(text: str) -> Optional[str]:
    """Extract an @username, numeric id, or a simple name from a target arg."""

    normalized = _normalize(text)
    match = re.search(r"@([A-Za-z0-9_.]{2,64})", normalized)
    if match:
        return "@" + match.group(1).rstrip(".")
    match = re.search(
        r"(?:کاربر|عضو|آیدی|ایدی|یوزر)\s+([A-Za-z0-9_@.\-آ-ی]{2,64})",
        normalized,
    )
    if match:
        candidate = _clean_arg(match.group(1))
        if candidate and candidate.casefold() not in _STOPWORDS:
            return candidate
    match = re.search(r"(?<!\d)(\d{5,15})(?!\d)", normalized)
    if match:
        return match.group(1)
    # Strip duration tokens before falling back to a bare name/username.
    cleaned = re.sub(
        r"\b(?:\d+|یک|یه|دو|سه|چهار|پنج|شش|هفت|هشت|نه|ده)\s*"
        r"(?:دقیقه|ساعت|روز|هفته|ماه)\b",
        " ",
        normalized,
    )
    cleaned = re.sub(r"(?<!\d)\d{1,4}(?!\d)", " ", cleaned)
    for token in cleaned.split():
        candidate = _clean_arg(token)
        lowered = candidate.casefold()
        if not candidate or lowered in _STOPWORDS or lowered.isdigit():
            continue
        if re.fullmatch(r"\d+(?:دقیقه|ساعت|روز|هفته|ماه)", lowered):
            continue
        if re.search(r"[آ-یA-Za-z]", candidate):
            return candidate
    return None


def _lock_action_word(word: str) -> Optional[str]:
    if word in {"باز", "بازکن", "بازکردن", "آزاد", "آزادسازی", "رفع", "unlock", "free"}:
        return "unlock"
    if word in {"قفل", "ببند", "بسته", "ممنوع", "مسدود", "lock"}:
        return "lock"
    return None


_ALL_LOCK_DESCRIPTORS = {
    "گروه", "همه", "تمام", "کل", "کامل", "گروهکامل", "گروهاصلی", "بسته",
    "باز", "قفل", "گروهوکانال", "کانال", "گروهکانال",
}
_LOCK_FILLERS = {
    "را", "رو", "کن", "کنید", "بکن", "کردن", "فرستادن", "ارسال", "گذاشتن",
    "دادن", "برای", "در", "روی", "از", "به", "و", "های", "ها", "یک", "همه",
    "نوع", "دستور", "لطفا", "لطفاً", "ببند", "باز", "قفل", "ممنوع", "مسدود",
}
_MAX_LOCK_DESC_WORDS = 5


def _extract_lock_descriptor(desc: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Return ``(kind, key)`` where kind is ``all`` or a lock key."""

    raw_desc = (desc or "").strip()
    tokens = raw_desc.split()
    # Remove trailing command words / object markers in any order.
    changed = True
    while tokens and changed:
        changed = False
        while tokens and tokens[-1] in {"را", "رو", "کن", "کنید", "بکن", "ببند"}:
            tokens.pop()
            changed = True
        if tokens and tokens[0] in {"را", "رو", "کردن"}:
            tokens.pop(0)
            changed = True
    if not tokens:
        return "all", None
    if len(tokens) > _MAX_LOCK_DESC_WORDS:
        return None, None
    compact = _compact(" ".join(tokens))
    if compact in _ALL_LOCK_DESCRIPTORS:
        return "all", None
    # Any extra description beyond lock words means this is conversational
    # text, not a direct lock command.
    key = match_lock(" ".join(tokens))
    if not key:
        return None, None
    # Make sure every token is either part of a lock alias or a harmless filler.
    from app.bot.services.locks import _ALIAS_INDEX  # local, read-only index

    remaining = " ".join(tokens)
    aliases = [alias for alias, k in _ALIAS_INDEX if k == key and alias]
    # Greedily strip the longest matching alias then check leftover tokens.
    stripped = remaining
    for alias in aliases:
        stripped = re.sub(
            rf"(?:^|\s){re.escape(alias)}(?=\s|$)", " ", stripped, count=1
        )
        if stripped != remaining:
            break
    leftover = [t for t in stripped.split() if t and t not in _LOCK_FILLERS]
    if leftover:
        return None, None
    return "key", key


def _parse_lock_command(low_cmd: str) -> Optional[Tuple[str, Optional[str]]]:
    """Parse strict group/content lock commands.  Returns (intent, lock key)."""

    # «گروه باز» / «Group Baz» / «گروه قفل» (noun before state word)
    match = re.fullmatch(r"(?:گروه|کانال|همه|تمام|کل)\s+(قفل|بسته|باز|بازکردن)", low_cmd)
    if match:
        action = _lock_action_word(match.group(1))
        if action:
            return f"{action}_all", None

    # Prefix form: «قفل گروه»، «باز کردن لینک»، «قفل همگانی»، «باز»
    match = re.match(r"^(قفل|باز|ببند|بازکن|بازکردن|ممنوع|مسدود)(?:\s+(.*))?$", low_cmd)
    if match:
        action = _lock_action_word(match.group(1))
        if action:
            desc = (match.group(2) or "").strip()
            if desc == "کردن":
                desc = ""
            elif desc.startswith("کردن "):
                desc = desc[len("کردن "):].strip()
            kind, key = _extract_lock_descriptor(desc)
            if kind == "all":
                return f"{action}_all", None
            if kind == "key" and key:
                return f"{action}_{key}", key
            # Prefix text that did not resolve to a lock type is not a command.
            return None

    # Verb-final form: «لینک‌ها را قفل کن»، «عکس فرستادن را ممنوع کن»،
    # «گروه رو قفل کن»، «Group ro ghofl kon»
    match = re.fullmatch(
        r"(.+?)\s+(?:(?:را|رو)\s+)?(قفل|باز|ببند|بسته|ممنوع|آزاد)(?:\s*(?:کن|کنید|بکن))?",
        low_cmd,
    )
    if match:
        action = _lock_action_word(match.group(2))
        if action:
            kind, key = _extract_lock_descriptor(match.group(1))
            if kind == "all":
                return f"{action}_all", None
            if kind == "key" and key:
                return f"{action}_{key}", key
    return None


_RENAME_TARGET = r"(?:گروه|گپ|کانال|چنل|channel|group|gap|kanal)"
_RENAME_VERB = (
    r"(?:تغییر\s*(?:بده(?:ید|ین|د)?|بدین|بدهید)"
    r"|عوض\s*(?:کن(?:ید|ین|د)?|کنین)"
    r"|taghir\s*(?:bede(?:h|d|id|in)?|kon(?:id|in|ad)?)"
    r"|taghyir\s*(?:bede(?:h|d|id|in)?|kon(?:id|in|ad)?)"
    r"|avaz\s*(?:kon(?:id|in|ad)?|bede(?:h|d|id|in)?)"
    r"|(?:بساز(?:ید|ین|د)?|بذار(?:ید|ین)?|بگذار(?:ید|ین)?))"
)
_RENAME_SUBJECT = (
    r"(?:اسم|نام|عنوان|esm|esme|name)\s+"
    r"(?:"
    r"(?:این\s+)?"
    + _RENAME_TARGET
    + r"(?:\s+(?:یا|و|ya|or)\s+"
    + _RENAME_TARGET
    + r")?"
    r")"
)
_RENAME_BAD_TITLES = {
    "چی", "چیه", "چیست", "چند", "کدوم", "کدام", "عوض", "تغییر", "قفل", "باز",
    "what", "which", "change", "rename",
}


def _clean_rename_title(value: str) -> Optional[str]:
    title = " ".join((value or "").split()).strip()
    title = title.strip("«»\"'“”`[]()")
    title = re.sub(r"\s+(?:رو|را|ro|ra)$", "", title).strip("«»\"'“”`")
    if not title or title.casefold() in _RENAME_BAD_TITLES:
        return None
    if len(title) > 128:
        return None
    return title


def _font_alias_regex(alias: str) -> str:
    return r"\s+".join(re.escape(part) for part in alias.split())


_FONT_ALIAS_PATTERN = "|".join(
    sorted((_font_alias_regex(alias) for alias in FONT_ALIASES), key=len, reverse=True)
)
_FONT_KNOWN_RE = re.compile(
    r"(?:(?:با\s+)?فونتِ?\s+|(?:ba\s+)?font\s+|(?:with|using|in)\s+(?:the\s+)?font\s+)"
    r"[\"'«]?(?P<font>" + _FONT_ALIAS_PATTERN + r")[\"'»]?(?=\s|$)",
    re.IGNORECASE,
)
_FONT_GENERIC_RE = re.compile(
    r"(?:با\s+فونتِ?|(?:ba\s+)?font|with\s+(?:the\s+)?font|using\s+font)\s+"
    r"[\"'«]?(?P<font>[A-Za-z\u0600-\u06FF0-9_-]{2,30})[\"'»]?",
    re.IGNORECASE,
)


def _extract_font_clause(text: str) -> Tuple[str, Optional[str]]:
    """Split a font phrase such as «با فونت بولد» from a rename request."""

    font: Optional[str] = None

    def _replace_known(match: re.Match[str]) -> str:
        nonlocal font
        if font is None:
            raw = match.group("font")
            font = resolve_font_style(raw) or raw.strip()
        return " "

    cleaned = _FONT_KNOWN_RE.sub(_replace_known, text, count=1)
    if font is None:
        match = _FONT_GENERIC_RE.search(cleaned)
        if match:
            raw = match.group("font")
            font = resolve_font_style(raw) or raw.strip()
            cleaned = cleaned[: match.start()] + " " + cleaned[match.end() :]
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned, font


def _parse_rename_command(
    text_norm: str,
) -> Optional[Tuple[bool, Optional[str], Optional[str]]]:
    """Parse explicit rename requests.

    Returns ``None`` when the sentence is not a rename command, ``(True, None,
    font)`` when the user asked to rename/restyle without giving a new title
    (Herby should ask for it or restyle the current title), and ``(True,
    new_title, font)`` when the new title is known.
    """

    text = _strip_bot_address(text_norm)
    if not text:
        return None
    text, font = _extract_font_clause(text)
    if not text:
        return (True, None, font) if font else None
    az = r"(?:(?:از|az)\s+.+?\s+)?"
    ro = r"(?:(?:رو|را|ro|ra)\s*)?"
    prefix = rf"^(?:{_RENAME_SUBJECT})\s*{ro}"

    # «اسم گروه رو از X تغییر بده به Y» / «esme group ro az X taghir bede be Y»
    match = re.fullmatch(
        rf"{prefix}{az}{_RENAME_VERB}\s+(?:به|be)\s+(?P<title>.+?)",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        return True, _clean_rename_title(match.group("title")), font

    # «اسم گروه رو (از X) به Y تغییر بده» / «esme group ro (az X) be Y taghir bede»
    match = re.fullmatch(
        rf"{prefix}{az}(?:به|be)\s+(?P<title>.+?)\s+{_RENAME_VERB}",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        return True, _clean_rename_title(match.group("title")), font

    # «اسم گروه رو عوض کن» / «esme channel ya group ro avaz kon» (no title yet)
    match = re.fullmatch(rf"{prefix}{_RENAME_VERB}", text, flags=re.IGNORECASE)
    if match:
        return True, None, font

    # «اسم گپ رو Marvel بساز» (new title + بساز without «به»)
    match = re.fullmatch(
        rf"{prefix}(?P<title>.+?)\s+(?:بساز(?:ید|ین|د)?|بذار(?:ید|ین)?|بگذار(?:ید|ین)?)\s*",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        title = _clean_rename_title(match.group("title"))
        if title:
            return True, title, font

    # «گروه رو به Y تغییر بده» / «channel ro be Y taghir bede» (subject omitted)
    bare = rf"^{_RENAME_TARGET}\s*{ro}{az}"
    match = re.fullmatch(
        rf"{bare}{_RENAME_VERB}\s+(?:به|be)\s+(?P<title>.+?)",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        return True, _clean_rename_title(match.group("title")), font
    match = re.fullmatch(
        rf"{bare}(?:به|be)\s+(?P<title>.+?)\s+{_RENAME_VERB}",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        return True, _clean_rename_title(match.group("title")), font
    # Font-only request such as «اسم گروه رو با فونت بولد کن/بساز»:
    # remove-font-clause leaves a rename subject with no title, so restyle the
    # current group title with the requested font.
    if font is not None and (
        re.match(rf"^{_RENAME_SUBJECT}\b", text)
        or re.match(rf"^{_RENAME_TARGET}\b", text)
        or re.match(r"^(?:اسم|نام|عنوان|esm|name)\b", text, flags=re.IGNORECASE)
    ):
        return True, None, font
    return None


def _intent_result(intent: str, **kwargs) -> ParsedCommand:
    return ParsedCommand(intent=intent, **kwargs)


def _extract_warn_limit(low: str) -> Optional[int]:
    match = re.fullmatch(r"(?:تعداد|سقف)\s+(?:اخطار|اخطارها|هشدار|هشدارها)\s+(\d{1,3})", low)
    if match:
        return int(match.group(1))
    return None


_STATS_WORDS = r"(?:آمار|امار|گزارش|وضعیت)"
_STATS_TAIL = r"(?:\s+(?:را|رو))?(?:\s+(?:بده|بدهید|بگو|بگید|نشان بده|بفرست))?"


def _is_group_stats(low: str) -> bool:
    if low in {"آمار", "امار", "گزارش", "وضعیت", "آمار گروه", "امار گروه", "group stats"}:
        return True
    if re.fullmatch(rf"{_STATS_WORDS}\s+(?:گروه|گروهی|کل){_STATS_TAIL}", low):
        return True
    if re.fullmatch(rf"{_STATS_WORDS}\s+(?:را|رو)\s+(?:بده|بدهید|بگو|نشان بده)", low):
        return True
    return False


def _is_show_rules(low: str) -> bool:
    return bool(
        re.fullmatch(
            r"(?:قوانین|قانون|rules)(?:\s+گروه)?(?:\s+(?:را|رو))?"
            r"(?:\s+(?:بگو|بگید|بده|بدهید|نشان بده|چیه|چیست|چی هست))?",
            low,
        )
    )


# ---------------------------------------------------------------------------
# Daily quote / joke / fact helpers
# ---------------------------------------------------------------------------

_QUOTE_FILL = r"(?:یه|یک|برام|برایم|برای|من|لطفا|لطفاً|بگو|بگید|بده|بدهید|بفرست|نشان\s+بده|را|رو|امروز|الان)"
_QUOTE_HEAD = r"(?:عبارت|عرض|جمله|سخن|نقل\s*قول|نقلقول)"
_QUOTE_DAY = r"(?:روزانه|روزمره|روز|امروز|حکیمانه|زیبا|قشنگ|کوتاه|تازه|انگیزشی|امیدبخش)"


def _is_quote_command(low_cmd: str) -> bool:
    return bool(
        re.fullmatch(
            rf"(?:{_QUOTE_FILL}\s+)*(?:{_QUOTE_HEAD}(?:\s+{_QUOTE_DAY})*|روزمره|روزانه)"
            rf"(?:\s+{_QUOTE_FILL})*",
            low_cmd,
        )
    )


_BASE_FILLERS = {
    "یه", "یک", "برام", "برایم", "برای", "من", "واسه", "لطفا", "لطفاً",
    "بگو", "بگید", "بگویید", "بده", "بدهید", "بفرست", "بفرستید", "نشان",
    "را", "رو", "از", "این", "اینو", "اون", "اونو", "دیگه", "کن", "کنید",
}
_JOKE_FILLERS = _BASE_FILLERS | {
    "کوتاه", "قشنگ", "بامزه", "خنده", "دار", "خندهدار", "خنده‌دار",
    "جالب", "باحال", "جدید", "امروز", "الان", "واقعی", "قربون", "شیرین",
}
_FACT_FILLERS = _BASE_FILLERS | {
    "کوتاه", "قشنگ", "جالب", "باحال", "جدید", "علمی", "واقعی", "جدی",
    "امروز", "الان", "قابل", "توجه", "شگفت", "انگیز", "شگفتانگیز",
}


def _strip_command_fillers(text: str, fillers: set[str]) -> str:
    tokens = [t for t in text.split() if t]
    while tokens and tokens[0] in fillers:
        tokens.pop(0)
    while tokens and tokens[-1] in fillers:
        tokens.pop()
    return " ".join(tokens)


def _is_joke_command(low_cmd: str) -> bool:
    core = _strip_command_fillers(low_cmd, _JOKE_FILLERS)
    return core in {"جوک", "لطیفه", "جوک خنده دار", "جوک خنده‌دار"}


def _is_fact_command(low_cmd: str) -> bool:
    core = _strip_command_fillers(low_cmd, _FACT_FILLERS)
    return core in {
        "فکت", "دانستنی", "ایا میدانستید", "ایا میدانید", "میدانستید",
        "فکت علمی", "فکت جالب",
    }


# ---------------------------------------------------------------------------
# Weather command helper
# ---------------------------------------------------------------------------

_WEATHER_PREFIX = (
    r"(?:آب\s*و\s*هوای|آب\s*و\s*هوا|وضعیت\s+هوای|وضعیت\s+هوا|"
    r"اوضاع\s+هوای|اوضاع\s+هوا|دمای\s+هوای|دمای\s+هوا|دمای|هوای|هوا)"
)
_WEATHER_TAILS = (
    "چطوره", "چطور است", "چگونه است", "چطوری", "چیه", "چیست", "چی هست",
    "چند است", "چنده", "چقدره", "بگو", "بگید", "بده", "بدهید", "بفرست",
    "نشان بده", "را بگو", "رو بگو", "امروز", "الان", "فردا", "این هفته",
    "لطفا", "لطفاً", "را", "رو",
)
_WEATHER_BAD_WORDS = {
    "سرد", "سرده", "گرم", "گرمه", "شده", "هست", "است", "بود", "میشه",
    "میشود", "می‌شود", "بارونی", "بارانی", "بارون", "بارونیه", "باران",
    "بارونه", "آفتابی", "آفتابیه", "برفی", "برفیه", "برف", "ابری", "ابریه",
    "مه", "خنک", "داغ", "شرجی", "خیلی", "چقدر", "چطور", "چطوری", "چرا",
    "که", "ولی", "اما", "میاد", "می‌آید", "میباره", "می‌بارد", "داره",
    "دارد", "عوض", "تغییر", "بدن", "اتاق", "خونه", "خانه", "بیرون",
}


def _parse_weather_command(low_cmd: str) -> Tuple[bool, Optional[str]]:
    match = re.fullmatch(rf"(?:(?:امروز|الان|فردا)\s+)?{_WEATHER_PREFIX}(?:\s+(.*))?", low_cmd)
    if not match:
        return False, None
    arg = (match.group(1) or "").strip()
    arg = re.sub(r"^(?:در|از|برای|تو|توی|in|for)\s+", "", arg).strip()
    changed = True
    while changed and arg:
        changed = False
        for tail in _WEATHER_TAILS:
            if arg == tail or arg.endswith(" " + tail):
                arg = "" if arg == tail else arg[: -(len(tail) + 1)].strip()
                changed = True
                break
    if not arg:
        return True, None
    tokens = arg.split()
    if len(tokens) > 6 or len(arg) > 60:
        return False, None
    if any(token.casefold() in _WEATHER_BAD_WORDS for token in tokens):
        return False, None
    return True, arg


# ---------------------------------------------------------------------------
# Math command helper
# ---------------------------------------------------------------------------

_ALLOWED_MATH_IDS = {
    "sqrt", "abs", "round", "floor", "ceil", "sin", "cos", "tan", "asin",
    "acos", "atan", "log", "ln", "log10", "log2", "exp", "factorial",
    "pi", "e", "tau",
}


def _parse_math_request(raw: str) -> Optional[str]:
    text = _strip_bot_address((raw or "").strip())
    if not text:
        return None
    text = text.translate(_PERSIAN_DIGITS).strip()
    match = re.match(
        r"^(?:حساب\s*کن(?:ید)?|محاسبه\s*کن(?:ید)?|محاسبه|حساب|کالک|"
        r"calc|calculate|compute|math)\s*[:=]?\s*(.+)$",
        text,
        flags=re.IGNORECASE,
    )
    explicit = False
    if match:
        candidate = match.group(1).strip()
        explicit = True
    else:
        candidate = text

    candidate = re.sub(r"[?؟!.\s]+$", "", candidate).strip()
    previous = None
    while candidate and candidate != previous:
        previous = candidate
        candidate = re.sub(
            r"\s*(?:چند\s*(?:می\s*شود|می‌شود|میشه|میشود|است|هست|بود)|"
            r"چقدر\s*(?:می\s*شود|می‌شود|میشه|میشود|هست|است)|"
            r"برابر\s*چند(?:\s*(?:است|میشه|میشود))?|چنده|چقدره|چیه|چیست|"
            r"چی\s*هست|هست|است)\s*$",
            "",
            candidate,
            flags=re.IGNORECASE,
        ).strip()
        candidate = re.sub(r"\s*=\s*$", "", candidate).strip()
        candidate = re.sub(r"[?؟!]+\s*$", "", candidate).strip()
    if not candidate:
        return None

    probe = candidate
    for pattern, repl in (
        (r"به\s*علاوه|بعلاوه", "+"),
        (r"ضرب\s*در|ضربدر", "*"),
        (r"تقسیم\s*بر|تقسیم", "/"),
        (r"منهای|منها", "-"),
        (r"ریشه\s*دوم|ریشه|جذر", "sqrt"),
        (r"فاکتوریل", "factorial"),
        (r"سینوس", "sin"),
        (r"کسینوس", "cos"),
        (r"تانژانت", "tan"),
        (r"لگاریتم", "log"),
        (r"قدر\s*مطلق", "abs"),
        (r"π", "pi"),
        (r"√\s*(?:\d+(?:\.\d+)?|\([^()]*\))", "sqrt"),
    ):
        probe = re.sub(pattern, repl, probe, flags=re.IGNORECASE)

    looks_arith = bool(re.search(r"[+\-*/^%×÷−!]", probe))
    identifiers = re.findall(r"[A-Za-z_]+", probe)
    if any(ident.casefold() not in _ALLOWED_MATH_IDS for ident in identifiers):
        return None
    if not re.fullmatch(r"[0-9A-Za-z_+\-*/%^().,\s]+", probe):
        return None
    if not looks_arith and not identifiers:
        return None
    if not explicit:
        if len(candidate) > 40:
            return None
        # Do not treat dates like 2026-12-21 or 1402/05/12 as calculations.
        if re.fullmatch(r"\d{2,4}[-/]\d{1,2}[-/]\d{1,2}", probe.replace(" ", "")):
            return None
    if explicit:
        # Explicit trigger with a non-math sentence is left to the AI.
        if not looks_arith and not identifiers and not re.fullmatch(r"\d+(?:\.\d+)?", probe.strip()):
            return None
    return candidate


# ---------------------------------------------------------------------------
# Image generation command helper
# ---------------------------------------------------------------------------

_IMAGE_NOUN = (
    r"(?:عکس|تصویر|نقاشی|طرح|aks|ax|tasvir|naghashi|"
    r"images?|pictures?|photos?|pics?|drawings?|paintings?|artwork|art)"
)
_IMAGE_VERB = (
    r"(?:بساز(?:ید|ین|د)?|درست\s*کن(?:ید|ین)?|بکش(?:ید|ین)?|"
    r"تولید\s*کن(?:ید|ین)?|رندر\s*کن(?:ید|ین)?|"
    r"besaz(?:id|in|ad)?|bekesh(?:id|in)?|bekash(?:id|in)?|"
    r"draw|create|generate|make)"
)
_IMAGE_FILL = (
    r"(?:یه|یک|برام|برایم|برای|من|لطفا|لطفاً|بگو|بگید|yek|ye|baram|please)"
)
_IMAGE_FROM = r"(?:از|az|of|from)"
_IMAGE_BAD_PROMPTS = {
    "این", "اون", "اینو", "اونو", "همین", "قبلی", "چیه", "چیست", "چی",
    "رو", "را", "عکس", "تصویر", "نقاشی", "طرح", "this", "that", "it",
}


def _clean_image_prompt(value: Optional[str]) -> Optional[str]:
    prompt = " ".join(str(value or "").split()).strip()
    prompt = prompt.strip("«»\"'“”`")
    prompt = re.sub(r"^[:：\-—]+\s*", "", prompt).strip()
    prompt = re.sub(
        r"\s+(?:رو|را|لطفا|لطفاً|please)\s*$", "", prompt, flags=re.IGNORECASE
    ).strip()
    prompt = prompt.strip("«»\"'“”`.,،؛;:!؟?")
    if len(prompt) < 2:
        return None
    if prompt.casefold() in _IMAGE_BAD_PROMPTS:
        return None
    return prompt[:500]


def _parse_image_command(raw: str) -> Tuple[bool, Optional[str]]:
    """Detect explicit «عکس ... بساز» / "draw an image of ..." requests.

    Returns ``(True, prompt)`` for a valid image command, ``(True, None)`` when
    the user asked for an image without describing it, and ``(False, None)``
    for ordinary conversation mentioning photos.
    """

    text = _strip_bot_address(_answer_normalize(raw or "").strip())
    text = text.replace("ي", "ی").replace("ك", "ک").translate(_PERSIAN_DIGITS)
    text = re.sub(r"\s+", " ", text).strip().strip("،؛;.!؟?")
    if not text:
        return False, None
    fill = rf"(?:{_IMAGE_FILL}\s+)*"

    # «عکس بساز» / «یه نقاشی بکش»
    if re.fullmatch(
        rf"{fill}{_IMAGE_NOUN}\s+{_IMAGE_VERB}", text, flags=re.IGNORECASE
    ):
        return True, None

    # «عکس بساز از یک گربه فضانورد»
    match = re.fullmatch(
        rf"{fill}{_IMAGE_NOUN}\s+{_IMAGE_VERB}\s+(?:{_IMAGE_FROM}\s+)?(.+)",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        return True, _clean_image_prompt(match.group(1))

    # «یه عکس از یک گربه فضانورد بساز» / «عکس گربه بکش»
    match = re.fullmatch(
        rf"{fill}{_IMAGE_NOUN}\s+(?:{_IMAGE_FROM}\s+)?(.+?)\s+"
        rf"(?:رو\s+|را\s+)?{_IMAGE_VERB}",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        return True, _clean_image_prompt(match.group(1))

    # «از یک گربه فضانورد عکس بساز»
    match = re.fullmatch(
        rf"{fill}{_IMAGE_FROM}\s+(.+?)\s+(?:رو\s+|را\s+)?{_IMAGE_NOUN}\s+{_IMAGE_VERB}",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        return True, _clean_image_prompt(match.group(1))

    # «بساز یه عکس» / «draw an image» / «generate a picture» (no prompt yet)
    if re.fullmatch(
        rf"{fill}{_IMAGE_VERB}\s+(?:(?:یه|یک|an?|the)\s+)?{_IMAGE_NOUN}",
        text,
        flags=re.IGNORECASE,
    ):
        return True, None

    # «بساز یه عکس از گربه» / «draw an image of a cat» / «create a picture of ...»
    match = re.fullmatch(
        rf"{fill}{_IMAGE_VERB}\s+(?:(?:یه|یک|an?|the)\s+)?{_IMAGE_NOUN}\s+"
        rf"(?:{_IMAGE_FROM}\s+)?(.+)",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        return True, _clean_image_prompt(match.group(1))

    # «draw me a cat» / «draw a sunset over the sea»
    match = re.fullmatch(
        r"(?:please\s+)?(?:draw|generate|create)\s+(?:me\s+)?(.+)",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        prompt = _clean_image_prompt(match.group(1))
        if prompt:
            return True, prompt
    return False, None


def _preprocess_phrases(text: str) -> str:
    """Rewrite common multi-word Finglish/English phrases to Persian."""

    text = re.sub(r"\bquote\s+of\s+the\s+day\b", "عبارت روزانه", text, flags=re.IGNORECASE)
    text = re.sub(r"\bdaily\s+quote\b", "عبارت روزانه", text, flags=re.IGNORECASE)
    text = re.sub(r"\bab\s*o\s+havaye\b", "هوای", text, flags=re.IGNORECASE)
    text = re.sub(r"\bab\s*o\s+hava\b", "هوا", text, flags=re.IGNORECASE)
    text = re.sub(r"\babo\s*havaye\b", "هوای", text, flags=re.IGNORECASE)
    text = re.sub(r"\babo\s*hava\b", "هوا", text, flags=re.IGNORECASE)
    text = re.sub(r"\bhavaye\b", "هوای", text, flags=re.IGNORECASE)
    text = re.sub(r"\bhava\b", "هوا", text, flags=re.IGNORECASE)
    return text


def parse_natural(text: str, chat_id: Optional[str] = None) -> ParsedCommand:
    raw = (text or "").strip()
    raw_answer = _answer_normalize(raw)
    normalized = _normalize(raw)
    low = normalized.casefold()
    stripped_low = _strip_bot_address(low)
    low_cmd = _canonical_command(_preprocess_phrases(stripped_low))
    compact = _compact(low_cmd)
    base = {"group": chat_id, "raw": raw}

    # ------------------------------------------------------------------
    # 1b) Explicit group/channel rename commands
    # ------------------------------------------------------------------
    rename = _parse_rename_command(normalized)
    if rename is not None:
        _, new_title, font = rename
        return _intent_result("rename_group", text_arg=new_title, font=font, **base)

    # ------------------------------------------------------------------
    # 2) Short utility commands (whole-sentence matches only)
    # ------------------------------------------------------------------
    math_expr = _parse_math_request(raw)
    if math_expr is not None:
        return _intent_result("fun_math", text_arg=math_expr, **base)

    if low_cmd in {"راهنما", "کمک", "دستورات", "دستورها", "منو", "پنل", "panel", "?"} or re.fullmatch(
        r"(?:راهنما|کمک|دستورات)\s+(?:هربی|ربات)", low_cmd
    ):
        return _intent_result("help", **base)

    if _is_group_stats(low_cmd):
        return _intent_result("group_stats", **base)

    is_weather, weather_city = _parse_weather_command(low_cmd)
    if is_weather:
        return _intent_result("fun_weather", text_arg=weather_city, **base)

    if _is_quote_command(low_cmd):
        return _intent_result("fun_quote", **base)
    if _is_joke_command(low_cmd):
        return _intent_result("fun_joke", **base)
    if low_cmd in {"فال", "فال حافظ", "حافظ", "فال بگو", "یک فال", "یه فال"}:
        return _intent_result("fun_hafez", **base)
    if _is_fact_command(low_cmd):
        return _intent_result("fun_fact", **base)
    if low_cmd in {"بورس", "بورسی", "قیمت بورس", "بورس چطوره", "بورس چطور است"}:
        return _intent_result("fun_bourse", **base)
    if re.fullmatch(r"(?:اخبار|خبر)(?:\s+(?:ایران|جهان|روز|ورزشی|فوری|سیاسی|اقتصادی))?", low_cmd):
        return _intent_result("fun_news", **base)
    if low_cmd in {
        "ارز", "دلار", "یورو", "طلا", "سکه", "قیمت", "قیمت ارز", "قیمت دلار",
        "قیمت یورو", "قیمت طلا", "قیمت سکه", "نرخ ارز", "نرخ دلار",
    }:
        return _intent_result("fun_currency", **base)
    if low_cmd in {"لود", "reload", "ریلود"}:
        return _intent_result("reload", **base)

    if re.fullmatch(
        r"(?:لینک\s+دعوت|لینک\s+گروه|لینک\s+دعوت\s+گروه|دعوت)"
        r"(?:\s+(?:گروه|را|رو))*\s*(?:بده|بفرست|نشان\s+بده|بگو)?",
        low_cmd,
    ):
        return _intent_result("invite_link", **base)

    if _is_show_rules(low_cmd):
        return _intent_result("show_rules", **base)

    # ------------------------------------------------------------------
    # 3) Filter list / cleanup and auto-reply list
    # ------------------------------------------------------------------
    if re.fullmatch(
        r"(?:لیست|نمایش|همه|فهرست)\s+(?:فیلترها|فیلترهای\s+کلمات|فیلتر)",
        low_cmd,
    ) or low_cmd in {"فیلترها", "فیلترهای کلمات"}:
        return _intent_result("list_filters", **base)
    if re.fullmatch(
        r"(?:پاکسازی|حذف\s+همه|پاک\s*کردن\s+همه|حذف\s+تمام|پاکسازی\s+همه)\s+فیلتر(?:ها)?",
        low_cmd,
    ):
        return _intent_result("clear_filters", **base)

    if re.fullmatch(r"(?:لیست|نمایش|همه|فهرست)\s+(?:پاسخها|جوابها|پاسخ\s*های\s+خودکار|پاسخهای\s+خودکار)", low_cmd):
        return _intent_result("list_autoreplies", **base)

    # ------------------------------------------------------------------
    # 4) DIGI ANTI style admin / special users
    # ------------------------------------------------------------------
    if re.fullmatch(r"(?:لیست|نمایش|فهرست)\s+(?:مدیران|مدیرها|ادمینها|ادمین\s+ها|ادمین)", low_cmd):
        return _intent_result("list_admins", **base)
    if re.fullmatch(r"(?:لیست|نمایش|فهرست)\s+(?:کاربران\s+)?ویژه(?:ها)?", low_cmd):
        return _intent_result("list_specials", **base)

    match = re.fullmatch(r"(?:عزل|غزل|حذف|برکنار)\s+(?:مدیر|ادمین)\s+(.+)", normalized)
    if match:
        return _intent_result("remove_admin", target_user=_extract_target(match.group(1)), **base)
    match = re.fullmatch(
        r"(?:افزودن|اضافه\s+کردن|ارتقا|ارتقاء)\s+(?:به\s+)?(?:مدیر|ادمین)\s+(.+)",
        normalized,
    )
    if match:
        return _intent_result("add_admin", target_user=_extract_target(match.group(1)), **base)
    match = re.fullmatch(r"(.+?)\s+(?:را|رو)\s+(?:مدیر|ادمین)\s+کن(?:ید)?", normalized)
    if match:
        return _intent_result("add_admin", target_user=_extract_target(match.group(1)), **base)

    match = re.fullmatch(r"(?:عزل|حذف|لغو|برداشتن)\s+(?:کاربر\s+)?ویژه\s+(.+)", normalized)
    if match:
        return _intent_result("remove_special", target_user=_extract_target(match.group(1)), **base)
    match = re.fullmatch(r"(?:افزودن|اضافه\s+کردن)\s+(?:کاربر\s+)?ویژه\s+(.+)", normalized)
    if match:
        return _intent_result("add_special", target_user=_extract_target(match.group(1)), **base)
    match = re.fullmatch(r"(.+?)\s+(?:را|رو)\s+ویژه\s+کن(?:ید)?", normalized)
    if match:
        return _intent_result("add_special", target_user=_extract_target(match.group(1)), **base)

    # ------------------------------------------------------------------
    # 5) User control: ban / mute / warn / kick / pin / delete
    # ------------------------------------------------------------------
    if re.fullmatch(
        r"(?:لیست|نمایش|فهرست)\s+(?:بنها|بن\s*ها|مسدودها|مسدود\s*ها|بن)|بنها",
        low_cmd,
    ):
        return _intent_result("list_bans", **base)
    if re.fullmatch(
        r"(?:پاکسازی|حذف\s+همه|پاک\s*کردن\s+همه|پاک\s*کردن|حذف\s+تمام)\s+(?:بنها|بن\s*ها|مسدودها)",
        low_cmd,
    ):
        return _intent_result("clear_bans", **base)
    match = re.fullmatch(r"(?:رفع\s+بن|رفع\s+مسدودیت|حذف\s+بن|آزادسازی|آنبن|انبن|رفع\s+مسدودی)(?:\s+(.+))?", normalized)
    if match:
        return _intent_result(
            "unban_user", target_user=_extract_target(match.group(1) or ""), **base
        )
    match = re.fullmatch(r"(?:بن|مسدود)(?:\s+(.+))?", normalized) or re.fullmatch(
        r"(.+?)\s+(?:را|رو)\s+بن\s+کن(?:ید)?", normalized
    )
    if match:
        return _intent_result(
            "ban_user", target_user=_extract_target(match.group(1) or ""), **base
        )

    if re.fullmatch(
        r"(?:لیست|نمایش|فهرست)\s+(?:سکوتها|سکوت\s*ها|میوتها|سکوت)|سکوتها",
        low_cmd,
    ):
        return _intent_result("list_mutes", **base)
    if re.fullmatch(
        r"(?:پاکسازی|حذف\s+همه|پاک\s*کردن\s+همه|حذف\s+تمام)\s+(?:سکوتها|سکوت\s*ها|میوتها|سکوت)",
        low_cmd,
    ):
        return _intent_result("clear_mutes", **base)
    match = re.fullmatch(
        r"(?:لغو|رفع|پایان|حذف)\s+(?:سکوت|میوت)(?:\s+(.+))?", normalized
    )
    if match:
        return _intent_result(
            "unmute_user", target_user=_extract_target(match.group(1) or ""), **base
        )
    if low_cmd in {"unmute", "رفع سکوت"}:
        return _intent_result("unmute_user", **base)

    mute_target: Optional[str] = None
    mute_text: Optional[str] = None
    match = re.fullmatch(r"(?:سکوت|میوت)(?:\s+(.+))?", normalized)
    if match:
        mute_text = match.group(1) or ""
        mute_target = _extract_target(mute_text)
    else:
        match = re.fullmatch(
            r"(.+?)\s+(?:را|رو)\s+(.+?)\s+(?:سکوت|میوت)\s+کن(?:ید)?", normalized
        )
        if match:
            mute_target = _extract_target(match.group(1)) or _extract_target(match.group(2))
            mute_text = f"{match.group(1)} {match.group(2)}"
        else:
            match = re.fullmatch(r"(.+?)\s+(?:سکوت|میوت)\s+کن(?:ید)?", normalized)
            if match:
                mute_text = match.group(1)
                mute_target = _extract_target(mute_text)
    if mute_text is not None:
        duration_minutes, duration_label = _extract_duration(mute_text, "mute_user")
        # A bare number in a mute command always means minutes; to mute a user
        # use their @username (or reply to their message), never a bare numeric
        # id that would be confused with the duration.
        if mute_target and mute_target.isdigit():
            mute_target = None
        return _intent_result(
            "mute_user",
            target_user=mute_target,
            duration=duration_label,
            duration_minutes=duration_minutes,
            **base,
        )

    warn_limit = _extract_warn_limit(low_cmd)
    if warn_limit is not None:
        return _intent_result("set_warn_limit", amount=warn_limit, **base)
    match = re.fullmatch(r"(?:کسر|کم\s+کردن|حذف|رفع)\s+(?:اخطار|هشدار)\s+(.+)", normalized)
    if not match:
        match = re.fullmatch(r"(.+?)\s+(?:اخطار|هشدار)\s+(?:را|رو)?\s*(?:کسر|کم)\s+کن(?:ید)?", normalized)
    if match:
        return _intent_result("unwarn_user", target_user=_extract_target(match.group(1)), **base)
    match = re.fullmatch(r"(?:اخطار|هشدار)(?:\s+(.+))?", normalized)
    if match:
        return _intent_result(
            "warn_user", target_user=_extract_target(match.group(1) or ""), **base
        )

    match = re.fullmatch(r"(?:اخراج|کیک)(?:\s+(.+))?", normalized) or re.fullmatch(
        r"(.+?)\s+(?:را|رو)\s+(?:اخراج|کیک)\s+کن(?:ید)?", normalized
    )
    if match:
        return _intent_result(
            "kick_user", target_user=_extract_target(match.group(1) or ""), **base
        )

    if low_cmd in {"پین", "سنجاق", "پین کن", "سنجاق کن", "پین کردن"}:
        return _intent_result("pin_message", **base)

    purge = re.fullmatch(
        r"(?:حذف|پاکسازی|پاک\s*کردن|دیلیت)\s+(\d{1,7})(?:\s+(?:پیام|پیام‌ها|پیامها))?",
        low_cmd,
    )
    if purge:
        return _intent_result("purge_messages", amount=int(purge.group(1)), **base)
    if low_cmd in {"پاکسازی اسپم", "حذف اسپم", "پاک کردن اسپم", "پاک کردن اسپمها"}:
        return _intent_result("purge_spam", **base)
    if low_cmd in {"حذف پیام", "دیلیت پیام", "پاک کردن پیام", "حذف پیامها", "حذف پیام ها"}:
        return _intent_result("delete_message", **base)

    # ------------------------------------------------------------------
    # 6) Reputation (+ / -) inspired by DIGI ANTI
    # ------------------------------------------------------------------
    if low_cmd in {"لیست امتیاز", "لیست امتیازها", "لیدربورد امتیاز", "جدول امتیاز", "جدول امتیازها"}:
        return _intent_result("rep_top", **base)
    match = re.match(r"^\s*\+\s*(\S+)\s*$", normalized)
    if match:
        return _intent_result("rep_plus", target_user=match.group(1), **base)
    match = re.match(r"^\s*[-−]\s*(\S+)\s*$", normalized)
    if match:
        return _intent_result("rep_minus", target_user=match.group(1), **base)
    match = re.fullmatch(r"امتیاز\s+(?:مثبت|پلاس)\s+(.+)", normalized)
    if match:
        return _intent_result("rep_plus", target_user=_extract_target(match.group(1)), **base)
    match = re.fullmatch(r"امتیاز\s+منفی\s+(.+)", normalized)
    if match:
        return _intent_result("rep_minus", target_user=_extract_target(match.group(1)), **base)

    # ------------------------------------------------------------------
    # 6b) Clear all lists (DIGI ANTI: پاکسازی لیست‌ها)
    # ------------------------------------------------------------------
    if re.fullmatch(
        r"(?:پاکسازی|حذف)\s+(?:همه\s+)?لیست(?:ها|ها\s+هربی|های\s+هربی)?", low_cmd
    ):
        return _intent_result("clear_lists", **base)

    # ------------------------------------------------------------------
    # 7) Locks (strict standalone commands including Finglish)
    # ------------------------------------------------------------------
    lock = _parse_lock_command(low_cmd)
    if lock:
        intent, key = lock
        return _intent_result(
            intent, content_type=(key or ("all" if intent.endswith("_all") else None)), **base
        )

    # ------------------------------------------------------------------
    # 7b) Explicit image generation («عکس بساز: ...» / «draw an image of ...»)
    # ------------------------------------------------------------------
    is_image, image_prompt = _parse_image_command(raw)
    if is_image:
        return _intent_result("fun_image", text_arg=image_prompt, **base)

    # ------------------------------------------------------------------
    # 8) Extended feature commands (Parts 01-10)
    # ------------------------------------------------------------------
    try:
        from app.bot.handlers.extended_natural import parse_extended

        extended = parse_extended(raw, base)
        if extended is not None:
            return extended
    except Exception:  # pragma: no cover - parser must never crash chat
        pass

    return ParsedCommand(intent="unknown", **base)


router = None


HELP_SECTIONS: List[Dict[str, object]] = [
    {
        "title": "⚡ دستورهای کوتاه (توصیه‌شده)",
        "commands": [
            "«قفل» / «قفل گروه» / «Ghofl Group» / «گروه رو قفل کن» → بستن هر ۷ مجوز اعضای عادی (۰ مجوز باز)",
            "«باز» / «باز گروه» / «Group Baz» → بازگرداندن حالت باز ایتا (۴ مجوز باز: ارسال پیام، فوروارد، رسانه، استیکر)",
            "«آمار» → جدول آمار ۲۴ ساعت اخیر + لیدربورد کاربران",
            "«راهنما» / «دستورات» / «منو» → نمایش همین فهرست دستورها (همیشه به‌روز، شامل جدیدترین قابلیت‌ها)",
            "دستور فقط وقتی اجرا می‌شود که پیام مستقیماً همان دستور باشد؛ توضیح اضافه به هوش مصنوعی می‌رود.",
        ],
    },
    {
        "title": "🔐 مجوزهای گروه (۷ مجوز اصلی ایتا)",
        "commands": [
            "«قفل گروه» / «باز کردن گروه» → قفل/باز کردن هر ۷ مجوز اعضا",
            "«قفل ارسال پیام» / «باز کردن ارسال پیام»",
            "«قفل فوروارد» / «باز کردن فوروارد»",
            "«قفل رسانه» / «باز کردن رسانه»",
            "«قفل استیکر» / «باز کردن استیکر»",
            "«قفل افزودن کاربر» / «باز کردن افزودن کاربر»",
            "«قفل مشاهده اعضا» / «باز کردن مشاهده اعضا»",
            "«قفل درج لینک» / «باز کردن درج لینک»",
        ],
    },
    {
        "title": "👮 کنترل کاربران",
        "commands": [
            "«بن @user» / «رفع بن @user» / «لیست بن» / «پاکسازی بن‌ها»",
            "«سکوت @user 10» (دقیقه) / «لغو سکوت @user» / «لیست سکوت» / «پاکسازی سکوت‌ها»",
            "«اخطار @user» / «کسر اخطار @user» / «تعداد اخطار 3»",
            "«اخراج @user» / «پین» / «حذف پیام» / «حذف 100»",
        ],
    },
    {
        "title": "🛡 مدیران و کاربران ویژه",
        "commands": [
            "«افزودن مدیر @user» / «عزل مدیر @user» / «لیست مدیران»",
            "«افزودن ویژه @user» / «عزل ویژه @user» / «لیست ویژه»",
            "لیست مدیران/بن/سکوت هربی با لیست واقعی پلتفرم ایتا هم‌گام می‌شود (وقتی هربی مدیر گروه باشد).",
            "سقف اخطار و اقدام خودکار آن (بن/اخراج/سکوت) از داشبورد › صفحهٔ گروه قابل تنظیم است.",
        ],
    },
    {
        "title": "📤 ادمین پست و انتشار خودکار (جدید)",
        "commands": [
            "«منبع ها» → نمایش منبع‌های کانال ثبت‌شده برای تو",
            "«افزودن منبع <لینک کانال>» / «حذف منبع <لینک یا شماره>» → مدیریت منبع‌ها از داخل ایتا",
            "«ادمین پست <لینک منبع>» → ساخت درخواست انتشار خودکار از منبع به کانال/مخزن مقصد",
            "زمان‌بندی (فوری / هر N دقیقه N پست / ساعت H)، بولد کپشن و تگ، ایموجی و سانسور تصویر و حجم ماهانه از داشبورد هربی › تب «📤 ادمین پست» و «🏆 اشتراک‌ها» تنظیم می‌شود.",
        ],
    },
    {
        "title": "📜 قوانین گروه",
        "commands": [
            "«قوانین» / «تنظیم قوانین : ۱. احترام...»",
            "«هربی، برای گروه قوانین بنویس» → هوش مصنوعی قوانین را می‌نویسد و ذخیره می‌کند.",
        ],
    },
    {
        "title": "🗑 پاک‌سازی پیام‌ها (کلمات 델ت)",
        "commands": [
            "«پاک‌سازی کلمه» → بررسی کل تاریخچه گروه از ابتدا توسط پل ایتا، حذف همه پیام‌های حاوی کلمات زشت/مستهجن لیست داشبورد + اعلام تعداد حذف‌شده",
            "«پاک‌سازی 100» / «حذف 100» → حذف دقیق ۱۰۰ پیام اخیر گروه از طریق پل ایتا + اعلام تعداد حذف‌شده",
            "«پاک‌سازی تبلیغات تایید» / «پاک‌سازی اسپم تایید» / «پاک‌سازی تکراری‌ها تایید»",
            "«پاک‌سازی گیف‌ها تایید» / «پاک‌سازی لینک‌ها تایید» / «پاک‌سازی همه پیام‌ها تایید»",
            "«کلمه فیلتر <کلمه>» / «کلمه فیلتر تبلیغات» → افزودن کلمه به لیست فیلتر/پاکسازی از داخل ایتا (فقط مدیر).",
            "«لیست کلمات فیلتر» → نمایش لیست کلمات فیلتر/پاکسازی • «حذف کلمه فیلتر <کلمه>» → حذف یک کلمه (فقط مدیر).",
            "کلمات فیلتر/پاکسازی هم از داشبورد و هم از داخل چت قابل افزودن‌اند؛ هنگام ارسال پیام جدید خودکار اعمال و با «پاک‌سازی کلمه» حذف می‌شوند.",
        ],
    },
    {
        "title": "🎲 سرگرمی، آب‌وهوا و محاسبه",
        "commands": [
            "«جوک» / «یه جوک بگو» / «فکت» / «یه فکت بگو» / «فال حافظ»",
            "«عبارت روزانه» / «عرض روزانه» / «جمله روزمره» → نقل‌قول روز",
            "«هوا تهران» / «آب و هوای استانبول» / «weather London» → وضعیت هوا و پیش‌بینی ۳ روزه",
            "«۲+۲» / «حساب کن (۱۲+۳)*۴» / «جذر ۱۶» / «فاکتوریل ۵» → محاسبه دقیق و امن",
            "«ارز» / «بورس» / «اخبار»",
            "«+ @user» / «- @user» / «لیست امتیاز»",
            "«لود» → بررسی آماده‌بودن هربی",
        ],
    },
    {
        "title": "🎮 بازی و تصویر هوش مصنوعی",
        "feature": "games",
        "commands": [
            "«تاس» / «شیر یا خط» / «سنگ کاغذ قیچی» / «عدد تصادفی بین 1 و 100» / «قرعه‌کشی بین علی، رضا، سارا» / «معما» → بازی‌های گروهی خلاقانه (فقط پلن نقره‌ای و طلایی).",
            "«عکس بساز: یک گربه فضانورد» / «یه عکس از غروب دریا بساز» / «draw an image of a cat» → ساخت و ارسال تصویر با هوش مصنوعی از پرامپت کاربر (فقط پلن نقره‌ای و طلایی؛ نیازمند کلید سرویس تصویر).",
        ],
    },
    {
        "title": "🎭 شخصیت هربی و محرک‌ها (جدید)",
        "commands": [
            "«شخصیت هربی: تو یک مدیر شجاع، مهربان و کمی شوخ هستی» → تعیین متن شخصیت هربی در همین گروه (فقط مدیر).",
            "«شخصیت هربی رو عصبانی کن» / «شخصیت هربی رو احساسی کن» / «شخصیت هربی پیش‌فرض» → انتخاب لحن/احساس از پیش‌فرض‌ها (دوستانه، احساسی، عصبانی، بامزه، رسمی، عاشقانه، شیطون، انگیزشی، شاعرانه و...).",
            "«محرک» → در داشبورد هربی › صفحهٔ همین گروه › «محرک‌ها» یک کلمه تعریف کنید؛ هر بار آن کلمه در پیام اعضا بیاید، هربی فوراً پاسخ/منشن/ارسال انجام می‌دهد (مثال: «ادپست» → ارسال @HoseinChaman).",
            "«محرک <کلمه> = <پاسخ هربی>» / «محرک ادپست = سلام @HoseinChaman» → افزودن محرک از داخل ایتا (فقط مدیر).",
            "«لیست محرک‌ها» → نمایش محرک‌های گروه • «حذف محرک <کلمه>» → حذف یک محرک • «حذف همه محرک‌ها» → پاک کردن همه (فقط مدیر).",
            "این دو بخش از داشبورد هم قابل تنظیم‌اند و روی لحن پاسخ اثر دارند؛ هیچ‌وقت باعث توهین، فحش یا تغییر دسترسی‌ها نمی‌شوند.",
        ],
    },
    {
        "title": "🤖 دستیار هوشمند و مدیر گروه",
        "feature": "ai_assistant",
        "commands": [
            "«هربی، اسم گروه رو به Havadaran Manchester United تغییر بده» → تغییر واقعی نام گروه/کانال در ایتا",
            "«اسم گپ رو با فونت بولد بساز» / «اسم گروه رو به Marvel با فونت مونو تغییر بده» → تغییر نام با فونت یونیکد (بولد، کج، مونو، اسکریپت، گوتیک، دوبل، دایره‌ای، پهن و...). عنوان ایتا متن ساده است؛ فونت یونیکد فقط روی حروف لاتین/اعداد اعمال می‌شود و حروف فارسی بدون تغییر می‌مانند (صادقانه اعلام می‌شود).",
            "«هربی، فیلم‌های جدید مارول رو از اینترنت بگو» → جستجوی وب زنده با ابزار web_search و ارائهٔ منبع/لینک (نیازمند اینترنت سرور؛ موتورهای بدون کلید DuckDuckGo/ویکی‌پدیا به‌صورت پیش‌فرض فعال‌اند و Brave/Tavily/Serper با کلید محیطی پشتیبانی می‌شوند).",
            "«هربی، برای من قوانین گروه رو بنویس» → نوشتن و ذخیره قوانین گروه",
            "«هربی، گروه رو قفل کن» / «هربی، گروه رو باز کن» → اعمال مستقیم مجوزهای گروه",
            "هوش مصنوعی با حافظه پایدار گفتگو و گروه کار می‌کند و درخواست‌های مدیریتی را با ابزارها اجرا می‌کند.",
            "پیام‌های گروه از طریق پل ایتا وب (حساب کاربری خودتان) دریافت و پاسخ‌ها با ریپلای واقعی روی همان پیام ارسال می‌شوند.",
        ],
    },
    {
        "title": "🤖 چت هوش مصنوعی",
        "feature": "ai_assistant",
        "commands": [
            "هر سؤال آزاد دیگر با هوش مصنوعی محلی Ollama (مدل Gemma 4) پاسخ داده می‌شود.",
            "برای موضوعات به‌روز/نامطمئن (مثل فیلم‌های جدید مارول) عامل وب را جستجو می‌کند و منابع را ذکر می‌کند؛ اگر جستجو غیرفعال یا ناموفق باشد صادقانه اعلام می‌کند.",
            "روی پیام‌های هربی در داشبورد «↩️ پاسخ» بزنید تا چت‌بات با در نظر گرفتن همان پیام جواب بدهد.",
        ],
    },
]

HELP_TEXT = "\n\n".join(
    f"**{section['title']}**\n" + "\n".join(f"• {cmd}" for cmd in section["commands"])  # type: ignore[index]
    for section in HELP_SECTIONS
)


def plan_help_text(features: Optional[Dict[str, Any]] = None) -> str:
    """Help text filtered by the group's subscription features.

    Sections tagged with a ``feature`` key are shown only when the plan grants
    that feature, so a bronze group never sees a gold feature in its command
    list.  Sections without a tag are always shown.
    """

    if not features:
        return HELP_TEXT
    sections = [
        section
        for section in HELP_SECTIONS
        if not section.get("feature") or bool(features.get(str(section["feature"])))
    ]
    return "\n\n".join(
        f"**{section['title']}**\n" + "\n".join(f"• {cmd}" for cmd in section["commands"])  # type: ignore[index]
        for section in sections
    )


def natural_help() -> str:
    return HELP_TEXT
