"""Log of messages Herby sends to Eitaa.

The Eitaa Web bridge reads this log (``logs/eitaa_sent.jsonl``) to recognise
messages that were sent by Herby itself (direct replies, welcome messages,
broadcasts, test sends, watchdog notifications) and skip their echoes in the
group history.  That is what prevents a reply loop when the Eitaa account used
for the bridge is the same account that Eitaayar sends with (or when a
different sender account is not identifiable from the history alone).

Only stdlib is used here so the bridge script can import it cheaply.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger("herby.sent_log")

_LOCK = threading.Lock()
_TAG_RE = re.compile(r"<[^>]+>")
# Normalise common Arabic/Persian letter variants so both sides compare equal.
_PERSIAN_MAP = str.maketrans(
    {
        "ي": "ی",
        "ك": "ک",
        "ۀ": "ه",
        "ة": "ه",
        "أ": "ا",
        "إ": "ا",
        "ؤ": "و",
        "ئ": "ی",
        "ى": "ی",
        "٫": ".",
    }
)
_NON_WORD_RE = re.compile(r"[^\w\u0600-\u06FF]+")
_MAX_LOG_BYTES = 2_000_000
_KEEP_LINES_ON_ROTATE = 400


def project_root() -> Path:
    """Return the Herby project root (the folder containing ``app/``)."""

    return Path(__file__).resolve().parents[3]


def sent_log_path() -> Path:
    override = (os.getenv("HERBY_SENT_LOG") or "").strip()
    if override:
        return Path(override)
    return project_root() / "logs" / "eitaa_sent.jsonl"


def normalize_text(text: Any) -> str:
    """Normalise a message text for robust echo matching.

    Removes HTML tags, markdown markers, punctuation, whitespace and zero-width
    characters, unifies Persian/Arabic letters and lowercases Latin text.
    """

    raw = html.unescape(str(text or ""))
    raw = _TAG_RE.sub(" ", raw)
    for token in ("**", "__", "`", "~~"):
        raw = raw.replace(token, "")
    raw = raw.translate(_PERSIAN_MAP).casefold()
    raw = _NON_WORD_RE.sub("", raw)
    return raw.replace("_", "")


def extract_message_id(response: Optional[Dict[str, Any]]) -> Optional[int]:
    """Best-effort extraction of a message id from an Eitaayar response."""

    if not isinstance(response, dict):
        return None
    result = response.get("result")
    candidates = [
        response.get("message_id"),
        result.get("message_id") if isinstance(result, dict) else None,
        (
            (result.get("message") or {}).get("message_id")
            if isinstance(result, dict) and isinstance(result.get("message"), dict)
            else None
        ),
    ]
    for value in candidates:
        try:
            if value is not None:
                return int(value)
        except (TypeError, ValueError):
            continue
    return None


def record_sent(
    chat_id: str, text: str, response: Optional[Dict[str, Any]] = None
) -> None:
    """Append one sent message to the sent-log. Never raises."""

    try:
        norm = normalize_text(text)
        if not norm:
            return
        entry = {
            "at": time.time(),
            "chat_id": str(chat_id or ""),
            "norm": norm[:400],
            "prefix": norm[:100],
            "message_id": extract_message_id(response),
            "text_preview": str(text or "")[:160],
        }
        path = sent_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False)
        with _LOCK:
            if path.exists() and path.stat().st_size > _MAX_LOG_BYTES:
                lines = path.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()[-_KEEP_LINES_ON_ROTATE:]
                path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception as exc:  # pragma: no cover - logging must never break sends
        logger.warning("Could not record sent message: %s", exc)
