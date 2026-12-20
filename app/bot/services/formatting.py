"""Formatting helpers for Herby's bold, emoji-rich Persian messages.

Messages sent through the Eitaa Web bridge go out as plain text (markdown
markers are stripped first), while the dashboard renders markdown-lite text
as rich HTML.  :func:`to_eitaa_html` is kept for legacy formatting callers.
"""

from __future__ import annotations

import html
import re
from typing import Union

_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_BOLD_MD = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")

# Eitaa / Eitaayar text limit is 4096 characters; keep a safety margin.
MAX_EITAA_LENGTH = 3900
MAX_EITAA_HTML_LENGTH = 4000


def fa_digits(value: object) -> str:
    """Convert ASCII digits in ``value`` to Persian digits."""

    return str(value).translate(_FA_DIGITS)


def fa_number(value: Union[int, float], decimals: int = 0) -> str:
    """Format a number with thousands separators and Persian digits."""

    if isinstance(value, float) and decimals == 0 and not value.is_integer():
        return fa_digits(f"{value:,.1f}")
    return fa_digits(f"{value:,.{decimals}f}")


def strip_markdown(text: str) -> str:
    """Turn markdown-lite text into clean plain text.

    Removes ``**bold**`` markers and markdown table separator rows so the text
    reads well inside an Eitaa message.
    """

    cleaned = _BOLD_MD.sub(r"\1", text or "")
    cleaned = cleaned.replace("**", "")
    lines = [
        line
        for line in cleaned.splitlines()
        if not _TABLE_SEP_RE.match(line) and not re.match(r"^\s*```", line)
    ]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"`([^`\n]+)`", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _wrap_bold_lines(raw: str) -> str:
    escaped = html.escape(raw, quote=False)
    # Wrapping each line separately keeps blank lines intact and avoids
    # multiline <b> tags that some older parsers mishandle.
    return "\n".join(
        f"<b>{line}</b>" if line.strip() else "" for line in escaped.split("\n")
    )


def to_eitaa_html(text: str, *, bold: bool = True) -> str:
    """Escape ``text`` and make every line bold for Eitaa's HTML parse mode."""

    raw = strip_markdown(text)
    if not bold:
        if len(raw) > MAX_EITAA_LENGTH:
            raw = raw[: MAX_EITAA_LENGTH - 1].rstrip() + "…"
        return html.escape(raw, quote=False)

    # Eitaa counts the <b> tags toward its 4096-character limit.  Trim the raw
    # text until the final formatted message fits safely.
    while raw and len(_wrap_bold_lines(raw)) > MAX_EITAA_HTML_LENGTH:
        current = len(_wrap_bold_lines(raw))
        excess = current - MAX_EITAA_HTML_LENGTH
        raw = raw[: max(0, len(raw) - max(excess, 50) - 1)].rstrip() + "…"
    return _wrap_bold_lines(raw)


def bold_markdown(text: str) -> str:
    """Ensure a line of plain text is wrapped in markdown bold markers."""

    text = (text or "").strip()
    if not text:
        return "**—**"
    return f"**{text}**"
