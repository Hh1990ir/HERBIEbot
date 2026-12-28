"""Simple, creative group-chat games for Herby (no external calls).

These are pure, deterministic-to-detect helpers: :func:`play` recognises a game
request in a user message and returns a ready Persian reply (or ``None`` when
the message is not a game).  All randomness uses the local ``random`` module;
nothing here performs a network/DB call, and the caller gates the whole feature
by the group's subscription plan.
"""

from __future__ import annotations

import random
import re
from typing import List, Optional, Tuple

# (key, title, example) shown in the games menu.
AVAILABLE_GAMES: List[Tuple[str, str, str]] = [
    ("dice", "🎲 تاس", "«تاس»"),
    ("coin", "🪙 شیر یا خط", "«شیر یا خط»"),
    ("rps", "✊✋✌️ سنگ کاغذ قیچی", "«سنگ کاغذ قیچی»"),
    ("number", "🔢 عدد تصادفی", "«عدد تصادفی بین 1 و 100»"),
    ("lottery", "🎯 قرعه‌کشی", "«قرعه‌کشی بین علی، رضا، سارا»"),
    ("riddle", "🧩 معما", "«معما»"),
]

_DICE_FACES = {1: "⚀", 2: "⚁", 3: "⚂", 4: "⚃", 5: "⚄", 6: "⚅"}

_RIDDLES: List[Tuple[str, str]] = [
    ("آن چیست که هرچه از آن بگیری بزرگ‌تر می‌شود؟", "چاله (گودال)"),
    ("آن چیست که هرچه بیشتر بدوی، کمتر می‌شود؟", "زمان"),
    ("چه چیزی صبح چهار پا، ظهر دو پا و شب سه پا دارد؟", "انسان (چهارپا در کودکی، دوپا در بزرگسالی، عصا در پیری)"),
    ("آن چیست که مال توست اما دیگران بیشتر از تو از آن استفاده می‌کنند؟", "نام تو"),
    ("آن چیست که پر از سوراخ است ولی آب را نگه می‌دارد؟", "اسفنج"),
    ("آن چیست که هر روز می‌آید اما هیچ‌وقت نمی‌ماند؟", "فردا"),
]

_RPS = [("✊", "سنگ"), ("✋", "کاغذ"), ("✌️", "قیچی")]
_COIN = ["🪙 شیر", "✂️ خط"]

_SINGLE_WORDS = {"بازی", "بازی‌ها", "بازیها", "بازی ها", "بازی بکن", "بازی کن", "games", "game"}


def _norm(text: str) -> str:
    value = str(text or "").replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ")
    value = re.sub(r"\s+", " ", value).strip()
    value = re.sub(r"[.!؟?،,؛;:]+$", "", value).strip()
    return value


def _has(text: str, *needles: str) -> bool:
    return any(n in text for n in needles)


def menu_text() -> str:
    lines = ["🎮 بازی‌های هربی", "یکی از این بازی‌ها را از من بخواه:"]
    for _key, title, example in AVAILABLE_GAMES:
        lines.append(f"• {title} — {example}")
    lines.append("مثال‌های دیگر: «عدد تصادفی بین 1 و 100».")
    return "\n".join(lines)


def _parse_range(text: str) -> Optional[Tuple[int, int]]:
    numbers = [int(n) for n in re.findall(r"\d+", text)]
    if len(numbers) >= 2:
        low, high = numbers[0], numbers[1]
        if low > high:
            low, high = high, low
        return low, high
    if len(numbers) == 1:
        return 1, max(1, numbers[0])
    return None


def _lottery_options(text: str) -> List[str]:
    raw = text
    match = re.search(r"(?:بین|از میان|از|among)(.+)$", raw)
    tail = match.group(1) if match else raw
    parts = re.split(r"[,،/]| و ", tail)
    options = [p.strip(" .،,:") for p in parts if p.strip(" .،,:")]
    return [o for o in options if o]


def _dice_reply() -> str:
    value = random.randint(1, 6)
    return f"🎲 تاس انداختم: {_DICE_FACES[value]} ({value})"


def _coin_reply() -> str:
    return f"🪙 انداختم: {random.choice(_COIN)}"


def _rps_reply() -> str:
    emoji, name = random.choice(_RPS)
    return f"✊✋✌️ من {emoji} {name} را انتخاب کردم؛ تو چی؟"


def _number_reply(text: str) -> str:
    bounds = _parse_range(text)
    if not bounds:
        low, high = 1, 100
    else:
        low, high = bounds
    if high - low > 10_000_000:
        high = low + 10_000_000
    value = random.randint(low, high)
    return f"🔢 عدد تصادفی بین {low} و {high}: {value}"


def _lottery_reply(text: str) -> str:
    options = _lottery_options(text)
    if len(options) < 2:
        return "🎯 برای قرعه‌کشی گزینه‌ها را با «،» جدا کن؛ مثال: «قرعه‌کشی بین علی، رضا، سارا»."
    winner = random.choice(options)
    return f"🎯 قرعه‌کشی انجام شد!\nبرنده: {winner}\n(از میان {len(options)} گزینه)"


def _riddle_reply() -> str:
    riddle, answer = random.choice(_RIDDLES)
    return f"🧩 معما:\n{riddle}\n\nبرای دیدن جواب «جواب» را بفرست.\n(پاسخ: {answer})"


def play(text: str) -> Optional[str]:
    """Return a game reply for ``text`` or ``None`` if it is not a game."""

    raw = _norm(text)
    if not raw:
        return None
    low = raw.casefold()
    if len(raw) > 140:
        return None
    if low in _SINGLE_WORDS:
        return menu_text()
    if _has(low, "تاس"):
        return _dice_reply()
    if _has(low, "شیر یا خط", "شیر و خط", "شیرخط", "coin", "flip coin", "سکه"):
        return _coin_reply()
    if _has(low, "سنگ کاغذ قیچی", "سنگ-کاغذ-قیچی", "rock paper", "rps"):
        return _rps_reply()
    if _has(low, "قرعه", "lottery", "قرعه‌کشی") and ("بین" in low or "," in raw or "،" in raw or " و " in raw):
        return _lottery_reply(raw)
    if _has(low, "عدد تصادفی", "random number", "عدد شانسی"):
        return _number_reply(raw)
    if _has(low, "معما", "riddle"):
        return _riddle_reply()
    return None
