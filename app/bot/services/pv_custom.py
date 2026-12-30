"""A small, dependency-light YouTube extractor used as an honest *fallback*.

The user asked for a hand-made downloader instead of relying on yt-dlp.  This
module is a real, in-repo YouTube path that does **not** use yt-dlp:

* it fetches the watch page, reads the embedded ``ytInitialPlayerResponse`` and
  picks a *progressive* (muxed video+audio) format that carries a direct URL;
* it streams that URL to disk.

It is deliberately honest about its limits: YouTube's "confirm you're not a
bot" wall and adaptive (separate video/audio) streams are **not** bypassed here
— that is a server-side restriction, not a yt-dlp limitation.  So this fallback
works for the subset of videos that expose a progressive URL without a
signature/PO-token, and otherwise reports an honest error for yt-dlp to handle
with cookies/JS-runtime.  Nothing here runs at import time and no network call
happens unless :func:`try_download` is invoked.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger("herby.pv_custom")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

_YT_HOSTS = ("youtube.com/watch", "youtu.be/", "youtube.com/shorts/", "m.youtube.com/watch")


def is_supported(url: str) -> bool:
    low = str(url or "").strip().lower()
    return any(host in low for host in _YT_HOSTS)


def _match_json_object(text: str, start: int) -> Optional[str]:
    """Return the balanced ``{...}`` substring starting at ``start`` (quote-aware)."""

    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def parse_player_response(html: str) -> Optional[Dict[str, Any]]:
    """Extract ``ytInitialPlayerResponse`` from a watch-page HTML string."""

    if not html:
        return None
    marker = "ytInitialPlayerResponse"
    idx = html.find(marker)
    if idx < 0:
        return None
    brace = html.find("{", idx)
    if brace < 0:
        return None
    blob = _match_json_object(html, brace)
    if not blob:
        return None
    try:
        data = json.loads(blob)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _height_of(fmt: Dict[str, Any]) -> int:
    try:
        return int(fmt.get("height") or 0)
    except (TypeError, ValueError):
        return 0


def pick_progressive_format(
    player: Dict[str, Any], *, max_height: Optional[int] = None, quality: str = "best"
) -> Optional[Dict[str, Any]]:
    """Choose the best progressive (muxed, direct-URL) format.

    Progressive formats carry both audio and video in one file and need no
    signature deciphering, which is exactly what this dependency-light path can
    download.  Adaptive-only videos return ``None``.
    """

    streaming = player.get("streamingData") if isinstance(player, dict) else None
    if not isinstance(streaming, dict):
        return None
    formats: List[Dict[str, Any]] = []
    for key in ("formats", "adaptiveFormats"):
        items = streaming.get(key)
        if isinstance(items, list):
            formats.extend(item for item in items if isinstance(item, dict))
    cap = int(max_height or 0) or 10_000
    progressive = []
    for fmt in formats:
        url = fmt.get("url")
        if not url:
            continue
        mime = str(fmt.get("mimeType") or "")
        # Progressive = has both video and audio.  yt-dlp flags it via
        # audioQuality/audioChannels; the mimeType also usually says "mp4".
        is_muxed = bool(fmt.get("audioQuality")) or "audio" in mime and "video" in mime
        if "video" not in mime or not is_muxed:
            continue
        progressive.append(fmt)
    if not progressive:
        return None
    key = str(quality or "best").strip().lower()
    heights = {"1080": 1080, "720": 720, "480": 480, "360": 360}
    target = heights.get(key)
    ceiling = min(int(target), cap) if target else cap

    def sort_key(fmt: Dict[str, Any]) -> int:
        return _height_of(fmt)

    if target:
        pool = [f for f in progressive if _height_of(f) <= ceiling]
        if not pool:
            return None
        exact = [f for f in pool if _height_of(f) == ceiling]
        within = exact or pool
    else:
        within = [f for f in progressive if _height_of(f) <= ceiling] or progressive
    return max(within, key=sort_key)


def extract_info(html: str, *, max_height: Optional[int] = None, quality: str = "best") -> Dict[str, Any]:
    """Parse a watch page into a download descriptor (no network)."""

    player = parse_player_response(html)
    if not player:
        return {"ok": False, "error": "player_response_missing", "message": "پاسخ ویدیو در صفحه پیدا نشد."}
    details = player.get("videoDetails") if isinstance(player.get("videoDetails"), dict) else {}
    title = str(details.get("title") or "").strip()
    status = str(player.get("playabilityStatus", {}).get("status") or "").strip()
    if status and status not in {"OK", ""}:
        reason = str(player.get("playabilityStatus", {}).get("reason") or "").strip()
        return {
            "ok": False,
            "error": "unplayable",
            "message": reason or "این ویدیو با مسیر دستساز قابل دریافت نیست.",
        }
    fmt = pick_progressive_format(player, max_height=max_height, quality=quality)
    if not fmt:
        return {
            "ok": False,
            "error": "no_progressive",
            "message": "فرمت مستقیم (بدون امضا) برای این ویدیو پیدا نشد.",
        }
    return {
        "ok": True,
        "title": title,
        "url": str(fmt.get("url")),
        "height": _height_of(fmt),
        "ext": "mp4",
    }


async def try_download(
    url: str,
    folder: Path,
    *,
    quality: str = "best",
    max_height: Optional[int] = None,
    timeout: int = 900,
    token: Optional[str] = None,
) -> Dict[str, Any]:
    """Best-effort yt-dlp-free download of a YouTube URL (honest on failure)."""

    from app.bot.services.pv_downloader import is_cancel_token  # local import: avoid cycle

    if not is_supported(url):
        return {"ok": False, "error": "unsupported", "message": "این لینک در مسیر دستساز پشتیبانی نمی‌شود."}
    if token and is_cancel_token(token):
        return {"ok": False, "error": "cancelled", "message": "دانلود لغو شد."}
    folder.mkdir(parents=True, exist_ok=True)
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(60.0, read=60.0),
            headers={
                "User-Agent": _UA,
                "Accept-Language": "en-US,en;q=0.9",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
        ) as client:
            page = await client.get(url)
            if page.status_code >= 400:
                return {
                    "ok": False,
                    "error": "http_error",
                    "message": f"دریافت صفحهٔ ویدیو ناموفق بود (HTTP {page.status_code}).",
                }
            info = extract_info(page.text, max_height=max_height, quality=quality)
            if not info.get("ok"):
                return info
            target = folder / f"{abs(hash(url)) % (10**12)}.mp4"
            async with client.stream("GET", info["url"], headers={"User-Agent": _UA}) as resp:
                if resp.status_code >= 400:
                    return {
                        "ok": False,
                        "error": "stream_error",
                        "message": f"دریافت فایل ویدیو ناموفق بود (HTTP {resp.status_code}).",
                    }
                with open(target, "wb") as handle:
                    async for chunk in resp.aiter_bytes():
                        if token and is_cancel_token(token):
                            try:
                                handle.close()
                                target.unlink(missing_ok=True)
                            except OSError:
                                pass
                            return {"ok": False, "error": "cancelled", "message": "دانلود لغو شد."}
                        handle.write(chunk)
    except Exception as exc:  # pragma: no cover - network guard
        logger.warning("custom YouTube download failed: %s", exc)
        return {"ok": False, "error": "custom_failed", "message": f"مسیر دستساز ناموفق بود: {str(exc)[:200]}"}
    if not target.is_file() or target.stat().st_size == 0:
        return {"ok": False, "error": "empty_file", "message": "فایل دستساز خالی بود."}
    return {"ok": True, "path": str(target), "title": info.get("title"), "height": info.get("height")}
