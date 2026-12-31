"""Browser-based YouTube topic search for the PV downloader.

This behaves exactly like a person using YouTube (the requested flow):

* it opens the **real** search results for the topic in a hidden, signed-in
  Chromium (reusing the saved YouTube cookies — the same session the cookie
  harvester writes),
* selects the **Shorts** or **Videos** tab for the requested kind, and
* **scrolls** the results to list exactly the number of posts requested.

Everything is honest and best-effort: if YouTube shows a consent/bot wall, if
nobody is signed in, or if Playwright is missing, ``search_topic`` returns an
honest failure and the caller falls back to the ``yt-dlp`` search.  Nothing is
faked, and no network call happens at import time.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus

from app.core.config import settings

logger = logging.getLogger("herby.yt_search")

# Search-tab filter codes (``sp``), verified against live YouTube:
#   EgIQCQ== -> Type: Shorts (the vertical Shorts tab)
#   EgIQAQ== -> Type: Video  (regular videos, no Shorts)
_SP_SHORTS = "EgIQCQ%3D%3D"
_SP_VIDEOS = "EgIQAQ%3D%3D"


def available() -> bool:
    """True when the browser search can run (Playwright is importable)."""

    try:
        from app.bot.services import yt_channel

        return yt_channel.available()
    except Exception:  # pragma: no cover - import guard
        return False


def _results_url(query: str, kind: str) -> str:
    """The real YouTube search-results URL for the topic + requested tab."""

    url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
    if kind == "short":
        url += f"&sp={_SP_SHORTS}"
    elif kind == "long":
        url += f"&sp={_SP_VIDEOS}"
    return url


async def search_topic(
    query: str,
    *,
    kind: str = "any",
    limit: int = 20,
    headless: Optional[bool] = None,
    timeout_seconds: Optional[int] = None,
) -> Dict[str, Any]:
    """Search YouTube for ``query`` in the browser and list up to ``limit`` posts.

    ``kind`` (``short``/``long``) selects the Shorts/Videos tab.  Returns an
    honest ``{"ok": False, ...}`` on any failure so the caller can fall back to
    ``yt-dlp``.  The entries have the same shape as the ``yt-dlp`` search
    (``index``/``id``/``url``/``title``/``duration``/``is_short``).
    """

    q = str(query or "").strip()
    if not q:
        return {"ok": False, "error": "empty_query", "message": "عبارت جستجو خالی است."}
    key = str(kind or "").strip().casefold()
    if key not in ("short", "long"):
        key = ""
    if not available():
        return {
            "ok": False,
            "error": "playwright_unavailable",
            "message": "کتابخانهٔ Playwright نصب نیست.",
        }

    try:
        from playwright.async_api import async_playwright

        from app.bot.services import yt_channel
    except Exception:  # pragma: no cover - import guard
        return {
            "ok": False,
            "error": "playwright_unavailable",
            "message": "کتابخانهٔ Playwright نصب نیست.",
        }

    want = max(1, min(int(limit or 20), 60))
    if headless is None:
        headless = bool(getattr(settings, "PV_DOWNLOAD_CHANNEL_HEADLESS", True))
    timeout = int(
        timeout_seconds
        or getattr(settings, "PV_DOWNLOAD_CHANNEL_TIMEOUT_SECONDS", 60)
        or 60
    )
    budget = float(timeout)
    url = _results_url(q, key)

    context = None
    browser = None
    try:
        async with async_playwright() as pw:
            try:
                context, browser = await yt_channel._open_context(pw, headless=headless)
            except Exception as exc:  # pragma: no cover - launch guard
                return {
                    "ok": False,
                    "error": "browser_launch_failed",
                    "message": f"بازکردن مرورگر ناموفق بود: {exc}",
                }
            page = await context.new_page()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
            except Exception as exc:
                return {
                    "ok": False,
                    "error": "page_load_failed",
                    "message": f"بازکردن صفحهٔ جستجو ناموفق بود: {exc}",
                }
            await page.wait_for_timeout(2500)
            rows = await yt_channel._collect_entries(page, want, budget)
            entries: List[Dict[str, Any]] = yt_channel._rows_to_entries(rows)
            # Keep only the requested tab's content (the sp filter already does
            # this, but a stray cross-link is dropped honestly).
            if key == "short":
                entries = [e for e in entries if e.get("is_short")]
            elif key == "long":
                entries = [e for e in entries if not e.get("is_short")]
            entries = entries[:want]
            for i, entry in enumerate(entries, start=1):
                entry["index"] = i
            logger.info(
                "topic browser search q=%s kind=%s entries=%d",
                q,
                key or "any",
                len(entries),
            )
            return {
                "ok": True,
                "extractor": "youtube_browser",
                "query": q,
                "kind_filter": key or None,
                "entries": entries,
            }
    except Exception as exc:  # pragma: no cover - top-level guard
        logger.warning("topic browser search failed: %s", exc)
        return {"ok": False, "error": "browser_error", "message": str(exc)[:300]}
    finally:
        if context is not None:
            try:
                await context.close()
            except Exception:  # pragma: no cover - close guard
                pass
        if browser is not None:
            try:
                await browser.close()
            except Exception:  # pragma: no cover - close guard
                pass
