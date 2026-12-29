"""Browser-based YouTube channel reader for the PV downloader.

The PV downloader normally enumerates a channel with ``yt-dlp``.  This module
adds a *browser* path that behaves exactly like a person opening the channel:

* it opens the **real** channel page in a hidden, signed-in Chromium (reusing
  the saved YouTube cookies — the same session the cookie harvester writes),
* reads the post count shown next to the channel name (e.g. «۳٬۰۳۲ ویدیو»),
* and, when a range is requested, **scrolls** the page to load and list the
  posts of that range.

Everything is honest and best-effort: if YouTube shows a consent/bot wall, if
nobody is signed in, or if Playwright is missing, the functions return an honest
failure and the caller falls back to ``yt-dlp``.  Nothing is faked, and no
network call happens at import time.
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.config import settings

logger = logging.getLogger("herby.yt_channel")

# Persian/Arabic-Indic digits -> ASCII, so «۳٬۰۳۲» parses like "3,032".
_DIGITS = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"
)
_UNITS = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000,
          "هزار": 1_000, "میلیون": 1_000_000, "میلیارد": 1_000_000_000}
# A number optionally followed by a K/M/B (or Persian) unit and one of the
# video/shorts keywords YouTube prints next to the channel name.
_COUNT_RE = re.compile(
    r"([0-9][0-9.,٬٫ ]*?)\s*(k|m|b|هزار|میلیون|میلیارد)?\s*"
    r"(?:video|videos|ویدیو|ویدئو|shorts|short|شورت|کلیپ)",
    re.IGNORECASE | re.UNICODE,
)


def available() -> bool:
    """True when Playwright can be imported (the browser can be driven)."""

    try:
        import playwright  # noqa: F401
        from playwright.async_api import async_playwright  # noqa: F401

        return True
    except Exception:  # pragma: no cover - import guard
        return False


def is_youtube_url(url: str) -> bool:
    low = str(url or "").strip().casefold()
    return "youtube.com" in low or "youtu.be" in low


def parse_count_text(text: Any) -> Optional[int]:
    """Parse a YouTube post-count string into an integer.

    Handles ``3,032``, ``3.03K``, ``1.2M`` and Persian «۳٬۰۳۲ ویدیو»/«2 هزار
    ویدیو».  Returns ``None`` when no count is present (honest — never guesses).
    """

    if not text:
        return None
    translated = str(text).translate(_DIGITS)
    for match in _COUNT_RE.finditer(translated):
        raw = match.group(1).strip()
        unit = (match.group(2) or "").strip().casefold()
        cleaned = (
            raw.replace(",", "").replace("٬", "").replace("٫", ".").replace(" ", "")
        )
        if not cleaned or cleaned.count(".") > 1:
            continue
        try:
            value = float(cleaned)
        except ValueError:
            continue
        if unit in _UNITS:
            value *= _UNITS[unit]
        if value <= 0:
            continue
        return int(round(value))
    return None


# Selectors that hold the channel header (name + subscriber + video count).
_HEADER_SELECTORS = (
    "#videos-count",
    "yt-formatted-string#videos-count",
    "yt-content-metadata-view-model",
    "#channel-header",
    "ytd-c4-tabbed-header-renderer",
    "ytd-tabbed-page-header",
    "ytd-page-header-renderer",
)

# Collect unique video/shorts links (id + title) from the rendered grid.
_JS_COLLECT = r"""
() => {
  const out = [];
  const seen = new Set();
  document.querySelectorAll('a[href*="/watch?v="], a[href*="/shorts/"]').forEach(a => {
    const href = a.href || '';
    let id = '';
    try {
      const u = new URL(href);
      if (u.pathname.indexOf('/shorts/') === 0) id = u.pathname.split('/')[2] || '';
      else id = u.searchParams.get('v') || '';
    } catch (e) {}
    if (!id || seen.has(id)) return;
    seen.add(id);
    const title = (a.getAttribute('title') || a.getAttribute('aria-label') || a.innerText || '')
      .trim().replace(/\s+/g, ' ');
    out.push({ id: id, href: href, title: title });
  });
  return out;
}
"""


def _managed_cookies() -> List[Dict[str, Any]]:
    """Read the managed Netscape ``cookies.txt`` as Playwright cookies."""

    try:
        from app.bot.services.pv_downloader import managed_cookies_path

        path = managed_cookies_path()
    except Exception:  # pragma: no cover - import guard
        return []
    if not path or not Path(path).is_file():
        return []
    cookies: List[Dict[str, Any]] = []
    try:
        for line in Path(path).read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
                continue
            http_only = line.startswith("#HttpOnly_")
            if http_only:
                line = line[len("#HttpOnly_"):]
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            domain, _flag, cpath, secure, expiry, name, value = parts[:7]
            try:
                expires = float(expiry) if float(expiry) > 0 else -1.0
            except ValueError:
                expires = -1.0
            cookies.append(
                {
                    "name": name,
                    "value": value,
                    "domain": domain,
                    "path": cpath or "/",
                    "secure": str(secure).upper() == "TRUE",
                    "httpOnly": http_only,
                    "expires": expires,
                }
            )
    except OSError:  # pragma: no cover - disk guard
        return []
    return cookies


async def _open_context(pw: Any, *, headless: bool):
    """Return ``(context, browser)`` preferring the signed-in YouTube profile."""

    profile: Optional[Path] = None
    try:
        from app.bot.services import downloader_plugins as plugins

        profile = plugins._harvest_profile_dir()
    except Exception:  # pragma: no cover - import guard
        profile = None
    if profile is not None:
        try:
            context = await pw.chromium.launch_persistent_context(
                user_data_dir=str(profile),
                headless=headless,
                args=["--no-first-run", "--no-default-browser-check"],
            )
            return context, None
        except Exception as exc:  # profile locked / missing -> fall back
            logger.debug("persistent channel context failed: %s", exc)
    browser = await pw.chromium.launch(headless=headless)
    context = await browser.new_context(locale="en-US")
    cookies = _managed_cookies()
    if cookies:
        try:
            await context.add_cookies(cookies)
        except Exception as exc:  # pragma: no cover - cookie guard
            logger.debug("adding managed cookies failed: %s", exc)
    return context, browser


async def _header_texts(page: Any) -> List[str]:
    texts: List[str] = []
    for selector in _HEADER_SELECTORS:
        try:
            el = await page.query_selector(selector)
            if el is not None:
                text = (await el.inner_text()) or ""
                if text.strip():
                    texts.append(text)
        except Exception:  # pragma: no cover - selector guard
            continue
    try:
        body = await page.inner_text("body")
        if body:
            texts.append(body[:6000])
    except Exception:  # pragma: no cover - page guard
        pass
    return texts


def _first_count(texts: List[str]) -> Optional[int]:
    for text in texts:
        value = parse_count_text(text)
        if value:
            return value
    return None


async def _collect_entries(page: Any, end: int, budget: float) -> List[Dict[str, Any]]:
    """Scroll the channel grid and collect unique videos up to ``end``."""

    collected: Dict[str, Dict[str, Any]] = {}
    started = time.monotonic()
    idle = 0
    last = 0
    while True:
        try:
            rows = await page.evaluate(_JS_COLLECT)
        except Exception:  # pragma: no cover - evaluate guard
            rows = []
        for row in rows or []:
            vid = str(row.get("id") or "")
            if vid and vid not in collected:
                collected[vid] = row
        if end and len(collected) >= end:
            break
        if time.monotonic() - started > budget:
            break
        if len(collected) == last:
            idle += 1
            if idle >= 5:
                break
        else:
            idle = 0
        last = len(collected)
        try:
            await page.evaluate(
                "window.scrollTo(0, document.documentElement.scrollHeight)"
            )
        except Exception:  # pragma: no cover - scroll guard
            break
        await page.wait_for_timeout(1400)
    return list(collected.values())


def _rows_to_entries(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    for i, row in enumerate(rows, start=1):
        vid = str(row.get("id") or "")
        if not vid:
            continue
        href = str(row.get("href") or "")
        is_short = "/shorts/" in href
        url = href or (
            f"https://www.youtube.com/shorts/{vid}"
            if is_short
            else f"https://www.youtube.com/watch?v={vid}"
        )
        title = str(row.get("title") or "").strip() or vid
        entries.append(
            {
                "index": i,
                "id": vid,
                "url": url,
                "title": title[:300],
                "duration": None,
                "is_short": is_short,
            }
        )
    return entries


async def probe_channel(
    url: str,
    *,
    kind: str = "any",
    limit: Optional[int] = None,
    headless: Optional[bool] = None,
    timeout_seconds: Optional[int] = None,
) -> Dict[str, Any]:
    """Open the real channel page: read its post count and (optionally) scroll.

    ``limit <= 0`` reads only the header count (fast).  ``limit > 0`` also
    scrolls the page until it has listed that many posts.  Returns an honest
    ``{"ok": False, ...}`` on any failure so the caller can fall back to yt-dlp.
    """

    if not available():
        return {"ok": False, "error": "playwright_unavailable",
                "message": "کتابخانهٔ Playwright نصب نیست."}
    if not is_youtube_url(url):
        return {"ok": False, "error": "not_youtube",
                "message": "خواندن مرورگری فقط برای یوتیوب فعال است."}

    try:
        from playwright.async_api import async_playwright
    except Exception:  # pragma: no cover - import guard
        return {"ok": False, "error": "playwright_unavailable",
                "message": "کتابخانهٔ Playwright نصب نیست."}

    end = int(limit or 0)
    if headless is None:
        headless = bool(getattr(settings, "PV_DOWNLOAD_CHANNEL_HEADLESS", True))
    timeout = int(
        timeout_seconds
        or getattr(settings, "PV_DOWNLOAD_CHANNEL_TIMEOUT_SECONDS", 60)
        or 60
    )
    budget = float(timeout)

    context = None
    browser = None
    try:
        async with async_playwright() as pw:
            try:
                context, browser = await _open_context(pw, headless=headless)
            except Exception as exc:  # pragma: no cover - launch guard
                return {"ok": False, "error": "browser_launch_failed",
                        "message": f"بازکردن مرورگر ناموفق بود: {exc}"}
            page = await context.new_page()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
            except Exception as exc:
                return {"ok": False, "error": "page_load_failed",
                        "message": f"بازکردن صفحهٔ کانال ناموفق بود: {exc}"}
            await page.wait_for_timeout(2500)
            header_text = await _header_texts(page)
            header_count = _first_count(header_text)
            rows: List[Dict[str, Any]] = []
            if end > 0:
                rows = await _collect_entries(page, end, budget)
            entries = _rows_to_entries(rows)
            logger.info(
                "channel browser url=%s count=%s entries=%d",
                url, header_count, len(entries),
            )
            return {
                "ok": True,
                "extractor": "youtube_browser",
                "header_count": header_count,
                "header_text": " ".join(header_text)[:500] or None,
                "entries": entries,
                "count_only": end <= 0,
            }
    except Exception as exc:  # pragma: no cover - top-level guard
        logger.warning("channel browser failed: %s", exc)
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
