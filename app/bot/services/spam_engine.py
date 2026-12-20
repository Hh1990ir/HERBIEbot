"""Anti-spam and anti-flood detection engine."""

from __future__ import annotations

import re
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.models.group import Group


class SpamEngine:
    def __init__(self) -> None:
        self._message_times: Dict[str, list[float]] = defaultdict(list)
        self._recent_texts: Dict[str, list[str]] = defaultdict(list)

    def check_flood(
        self, group_id: str, user_id: str, message_text: str
    ) -> Optional[Dict[str, Any]]:
        key = f"{group_id}:{user_id}"
        now = time.time()
        interval = settings.SPAM_FLOOD_INTERVAL_SECONDS
        max_msgs = settings.SPAM_FLOOD_MAX_MESSAGES

        times = [t for t in self._message_times[key] if now - t < interval]
        times.append(now)
        self._message_times[key] = times

        if len(times) > max_msgs:
            return {
                "detected": True,
                "type": "flood",
                "reason": f"Too many messages ({len(times)} in {interval}s)",
                "action": "warn",
            }

        texts = self._recent_texts[key][-5:]
        texts.append(message_text or "")
        self._recent_texts[key] = texts
        if texts.count(message_text or "") >= 3 and message_text:
            return {
                "detected": True,
                "type": "repeat",
                "reason": "Repeated identical messages",
                "action": "warn",
            }

        links = re.findall(r"https?://\S+", message_text or "")
        if len(links) > 3:
            return {
                "detected": True,
                "type": "excessive_links",
                "reason": f"{len(links)} links in one message",
                "action": "delete",
            }

        return None

    async def is_link_allowed(self, group: Group, url: str) -> bool:
        config = group.config
        if not config:
            return True
        anti_link = config.anti_link or {}
        if not anti_link.get("enabled", False):
            return True
        whitelist = anti_link.get("whitelist", [])
        blacklist = anti_link.get("blacklist", [])
        for domain in whitelist:
            if domain in url:
                return True
        for domain in blacklist:
            if domain in url:
                return False
        return not anti_link.get("block_all", False)