"""Word filter engine with Persian/Arabic normalization."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

_PERSIAN_MAP = str.maketrans(
    {
        "ك": "ک",
        "ي": "ی",
        "ئ": "ی",
        "ؤ": "و",
        "ة": "ه",
    }
)


def normalize_persian(text: str) -> str:
    text = text.translate(_PERSIAN_MAP)
    text = re.sub(r"\s+", " ", text).strip()
    return text


class FilterEngine:
    def __init__(self, filters: List[Dict[str, Any]]):
        self.filters = filters

    def check(self, message_text: str) -> Optional[Dict[str, Any]]:
        if not message_text:
            return None
        normalized = normalize_persian(message_text)
        lowered = normalized.casefold()

        for flt in self.filters:
            if not flt.get("is_enabled", True):
                continue
            pattern = flt.get("pattern", "")
            if not pattern:
                continue
            pattern_norm = (
                normalize_persian(pattern) if flt.get("persian_normalized") else pattern
            )
            ptype = flt.get("pattern_type", "word")
            try:
                if ptype == "regex":
                    match = re.search(pattern_norm, lowered, re.IGNORECASE)
                else:
                    needle = pattern_norm.casefold()
                    match = needle in lowered
            except re.error:
                continue
            if match:
                return {
                    "detected": True,
                    "pattern": pattern,
                    "action": flt.get("action", "warn"),
                }
        return None