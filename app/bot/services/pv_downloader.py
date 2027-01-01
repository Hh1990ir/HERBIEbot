"""PV chatbot media downloader (YouTube and any yt-dlp-supported site).

The private-chat chatbot lets a user ask Herby to download posts from a
channel (or send a link) and then offers an interactive menu: which posts,
which quality and which caption language.  Downloads run in the web-server
process through ``yt-dlp`` (a real external tool, never faked) and are stored
under ``MEDIA_DIR``; delivery to the user's PV is queued through the bridge
outbox and is only reported as ``sent`` after a real bridge result file.

Nothing here performs a live call at import time.  When ``yt-dlp``/``ffmpeg``
are missing the functions return honest ``*_unavailable`` errors.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services import eitaa_bridge as bridge_service
from app.bot.services import subscriptions
from app.bot.services import pv_custom
from app.bot.services import downloader_plugins as plugins
from app.core.config import settings
from app.models.private_chat import (
    PrivateChatContact,
    PvDownloadItem,
    PvDownloadRequest,
)

logger = logging.getLogger("herby.pv_downloader")

# ---------------------------------------------------------------------------
# In-flight cancellation registry
# ---------------------------------------------------------------------------
# A cancel request (from the PV chat or the dashboard) must be able to stop a
# download that is already running.  The worker runs yt-dlp as a subprocess
# keyed by the download *request* id (items in one request download one after
# another), so a cancel can terminate the currently running process and the
# worker can skip the item instead of sending it.  Everything lives in the
# single web-server event loop, so a plain dict/set is safe here.
_RUNNING_PROCS: Dict[str, Any] = {}
_CANCELLED_TOKENS: set = set()

# Item statuses that can still be stopped (everything not terminal).  ``sent``,
# ``failed`` and ``cancelled`` are final and must never be re-opened.
CANCELLABLE_ITEM_STATUSES: Tuple[str, ...] = (
    "pending",
    "downloading",
    "downloaded",
    "uploading",
    "queued",
    "retrying",
)
_TERMINAL_ITEM_STATUSES: Tuple[str, ...] = ("sent", "failed", "cancelled")


def request_cancel_token(token: Optional[str]) -> None:
    """Flag ``token`` (a download request id) as cancelled and kill its process."""

    key = str(token or "").strip()
    if not key:
        return
    _CANCELLED_TOKENS.add(key)
    proc = _RUNNING_PROCS.get(key)
    if proc is not None:
        try:
            proc.kill()
        except Exception:  # pragma: no cover - kill guard
            pass


def clear_cancel_token(token: Optional[str]) -> None:
    key = str(token or "").strip()
    if key:
        _CANCELLED_TOKENS.discard(key)


def is_cancel_token(token: Optional[str]) -> bool:
    key = str(token or "").strip()
    return bool(key) and key in _CANCELLED_TOKENS


_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_WWW_RE = re.compile(r"\bwww\.[^\s<>\"']+", re.IGNORECASE)
_ATTR_RE = re.compile(r"(youtu\.be|youtube\.com|instagram\.com|twitter\.com|x\.com|tiktok\.com|aparat\.com|vimeo\.com|facebook\.com|dailymotion\.com)", re.IGNORECASE)

# Quality menu (key -> (label, selector height)).  ``audio`` is audio-only.
QUALITY_OPTIONS: List[Tuple[str, str]] = [
    ("best", "بهترین کیفیت موجود"),
    ("1080", "۱۰۸۰p (Full HD)"),
    ("720", "۷۲۰p (HD)"),
    ("480", "۴۸۰p"),
    ("360", "۳۶۰p"),
    ("audio", "فقط صدا (MP3/M4A)"),
]
QUALITY_KEYS = [key for key, _ in QUALITY_OPTIONS]

# Caption-language menu.
LANGUAGE_OPTIONS: List[Tuple[str, str]] = [
    ("fa", "کپشن فارسی"),
    ("en", "کپشن انگلیسی"),
    ("orig", "کپشن به زبان اصلی"),
    ("off", "بدون کپشن"),
]
LANGUAGE_KEYS = [key for key, _ in LANGUAGE_OPTIONS]

# Caption length choice (Section 4.1): a short one-liner or a richer caption.
CAPTION_LENGTH_OPTIONS: List[Tuple[str, str]] = [
    ("short", "✂️ کپشن کوتاه (یک جملهٔ موجز)"),
    ("long", "📝 کپشن بلند (توضیح مفصل‌تر + ایموجی)"),
]
CAPTION_LENGTH_KEYS = [key for key, _ in CAPTION_LENGTH_OPTIONS]

# Content-kind menu (shorts vs. long videos vs. everything).
KIND_OPTIONS: List[Tuple[str, str]] = [
    ("short", "فقط شورت (کوتاه)"),
    ("long", "فقط ویدیوهای بلند"),
    ("any", "هر دو (شورت و بلند)"),
]
KIND_KEYS = [key for key, _ in KIND_OPTIONS]

# Send strategy (the requested "send all at once" vs "send each post as soon as
# it is downloaded" choice).  "all_first" downloads every post/part first and
# then uploads one by one; "stream" queues each post for upload the moment its
# own download finishes (no waiting for the other posts).  Split (multi-part)
# posts always behave like "all_first": every part must exist before the post
# can be sent, so a split post is never streamed part-by-part.
SEND_STRATEGY_ALL_FIRST = "all_first"
SEND_STRATEGY_STREAM = "stream"
SEND_STRATEGY_OPTIONS: List[Tuple[str, str]] = [
    ("all_first", "📦 ارسال همه یک‌جا (اول دانلود همهٔ پست‌ها، بعد ارسال دونه‌به‌دونه)"),
    ("stream", "⚡ ارسال فوری (هر پست به‌محض دانلود شدن، برای ارسال صف شود)"),
]
SEND_STRATEGY_KEYS = [key for key, _ in SEND_STRATEGY_OPTIONS]


def normalize_send_strategy(value: Any) -> Optional[str]:
    """Map a raw value to a valid strategy key (None when unrecognised)."""

    raw = str(value or "").strip().casefold()
    if not raw:
        return None
    if raw in SEND_STRATEGY_KEYS:
        return raw
    if raw in {"1", "۱"} or "یک‌جا" in raw or "یکجا" in raw or "all" in raw or "همه" in raw:
        return SEND_STRATEGY_ALL_FIRST
    if raw in {"2", "۲"} or "فوری" in raw or "stream" in raw or "دونه" in raw:
        return SEND_STRATEGY_STREAM
    return None


def send_strategy_settings_path() -> Path:
    """Dashboard-set strategy default (stored next to the downloads folder)."""

    root = Path(str(settings.PV_DOWNLOAD_DIR or "data/media/pv_downloads")).expanduser()
    return root.parent / "pv_downloader_settings.json"


def send_strategy_default() -> str:
    """The effective default strategy: dashboard override, else env config."""

    try:
        path = send_strategy_settings_path()
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                value = normalize_send_strategy(data.get("send_strategy"))
                if value:
                    return value
    except Exception:  # pragma: no cover - corrupt file guard
        logger.warning("could not read downloader strategy settings", exc_info=True)
    env_value = normalize_send_strategy(getattr(settings, "PV_DOWNLOAD_SEND_STRATEGY", ""))
    return env_value or SEND_STRATEGY_ALL_FIRST


def set_send_strategy_default(value: Any) -> Dict[str, Any]:
    """Persist the dashboard-chosen default strategy (real file write)."""

    strategy = normalize_send_strategy(value)
    if not strategy:
        return {"ok": False, "message": "استراتژی ارسال معتبر نیست؛ «all_first» یا «stream»."}
    path = send_strategy_settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data: Dict[str, Any] = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        data["send_strategy"] = strategy
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:  # pragma: no cover - disk guard
        return {"ok": False, "message": f"ذخیرهٔ استراتژی ارسال ناموفق بود: {exc}"}
    return {"ok": True, "send_strategy": strategy, "path": str(path)}


def request_send_strategy(request: Any) -> str:
    """The strategy for one request: its stored choice, else the default."""

    entries = getattr(request, "entries", None)
    if isinstance(entries, dict):
        value = normalize_send_strategy(entries.get("send_strategy"))
        if value:
            return value
    return send_strategy_default()

# Supported platforms for the downloader.  Instagram support is **disabled**
# for now (the requested removal): its option is gone from the picker and any
# Instagram link is answered honestly as unsupported.  ``detect_platform`` and
# ``is_instagram_url`` are kept so an Instagram link can still be *recognised*
# and politely refused (never silently mis-handled).
INSTAGRAM_ENABLED = False
PLATFORM_OPTIONS: List[Tuple[str, str]] = [
    ("youtube", "یوتیوب"),
    ("other", "سایر سایت‌ها"),
]
PLATFORM_KEYS = [key for key, _ in PLATFORM_OPTIONS]

_YT_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")
_IG_HOSTS = ("instagram.com", "instagr.am")


def instagram_enabled() -> bool:
    """Whether Instagram downloads are currently enabled (removed for now)."""

    return bool(INSTAGRAM_ENABLED)


def is_youtube_url(url: str) -> bool:
    low = str(url or "").casefold()
    return any(host in low for host in _YT_HOSTS)


def is_instagram_url(url: str) -> bool:
    low = str(url or "").casefold()
    return any(host in low for host in _IG_HOSTS)


def detect_platform(url_or_text: str) -> Optional[str]:
    """Best-effort platform key (``youtube``/``instagram``/``other``)."""

    raw = str(url_or_text or "")
    if is_youtube_url(raw):
        return "youtube"
    if is_instagram_url(raw):
        return "instagram"
    if _URL_RE.search(raw) or _WWW_RE.search(raw):
        return "other"
    low = raw.casefold()
    if "اینستاگرام" in low or "instagram" in low or "اینستا" in low or "insta" in low:
        return "instagram"
    if "یوتیوب" in low or "youtube" in low or "یوتوب" in low:
        return "youtube"
    return None

# ---------------------------------------------------------------------------
# Tool status (honest)
# ---------------------------------------------------------------------------


def ytdlp_version() -> Optional[str]:
    try:
        from yt_dlp.version import __version__  # type: ignore

        return str(__version__)
    except Exception:
        return None


def ytdlp_available() -> bool:
    return ytdlp_version() is not None


def _has_module(name: str) -> bool:
    """Return True when a Python module can be imported (no import side effects)."""

    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):  # pragma: no cover - defensive
        return False


def js_runtime_path() -> Optional[str]:
    """Locate a JavaScript runtime for yt-dlp's EJS/nsig support.

    yt-dlp needs a JS engine (deno/node/bun/quickjs) for full YouTube support;
    node is the one normally present here (it also powers the dashboard build).
    """

    for name in ("deno", "node", "bun", "qjs"):
        found = shutil.which(name)
        if found:
            return found
    return None


def ejs_available() -> bool:
    """True when the ``yt-dlp-ejs`` component is installed locally."""

    return _has_module("yt_dlp_ejs")


def curl_cffi_available() -> bool:
    """True when browser impersonation (``--impersonate``) is available."""

    return _has_module("curl_cffi")


def ffmpeg_path() -> Optional[str]:
    explicit = str(settings.PV_FFMPEG_PATH or "").strip()
    if explicit and Path(explicit).exists():
        return explicit
    found = shutil.which("ffmpeg")
    if found:
        return found
    # Repo-local static build (``tools/ffmpeg*/bin/ffmpeg``) used when the
    # system has no ffmpeg; keeps the downloader self-contained and honest.
    try:
        repo_root = Path(__file__).resolve().parents[3]
        for candidate in sorted((repo_root / "tools").glob("ffmpeg*/bin/ffmpeg.exe")):
            if candidate.is_file():
                return str(candidate)
        for candidate in sorted((repo_root / "tools").glob("**/ffmpeg.exe")):
            if candidate.is_file() and "bin" in candidate.parts:
                return str(candidate)
    except Exception:  # pragma: no cover - path probing guard
        pass
    return None


def ffmpeg_available() -> bool:
    return ffmpeg_path() is not None


def ffprobe_path() -> Optional[str]:
    """Locate an ``ffprobe`` next to the configured/bundled ``ffmpeg``."""

    explicit = str(settings.PV_FFMPEG_PATH or "").strip()
    if explicit:
        candidate = Path(explicit)
        for name in ("ffprobe.exe", "ffprobe"):
            probe = candidate.with_name(name)
            if probe.is_file():
                return str(probe)
    found = shutil.which("ffprobe")
    if found:
        return found
    ffmpeg = ffmpeg_path()
    if ffmpeg:
        for name in ("ffprobe.exe", "ffprobe"):
            probe = Path(ffmpeg).with_name(name)
            if probe.is_file():
                return str(probe)
    return None


def probe_duration(path: str) -> Optional[float]:
    """Return the media duration in seconds (``None`` when it cannot be read)."""

    probe = ffprobe_path()
    if not probe:
        return None
    try:
        proc = subprocess.run(
            [
                probe,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception:  # pragma: no cover - probe guard
        return None
    try:
        value = float((proc.stdout or "").strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def probe_dimensions(path: str) -> Optional[Tuple[int, int]]:
    """Return ``(width, height)`` of the video file (``None`` when unreadable)."""

    probe = ffprobe_path()
    if not probe:
        return None
    try:
        proc = subprocess.run(
            [
                probe,
                "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception:  # pragma: no cover - probe guard
        return None
    parts = [p.strip() for p in (proc.stdout or "").split() if p.strip()]
    try:
        width, height = int(parts[0]), int(parts[1])
    except (IndexError, TypeError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    return width, height


def tool_status() -> Dict[str, Any]:
    return {
        "yt_dlp_available": ytdlp_available(),
        "yt_dlp_version": ytdlp_version(),
        "ffmpeg_available": ffmpeg_available(),
        "ffmpeg_path": ffmpeg_path(),
        "enabled": bool(settings.PV_DOWNLOADER_ENABLED),
        "max_mb": int(settings.PV_DOWNLOAD_MAX_MB or 2048),
        "max_items": int(settings.PV_DOWNLOAD_MAX_ITEMS or 10),
        "max_height": int(settings.PV_DOWNLOAD_MAX_HEIGHT or 1080),
        "concurrency": int(settings.PV_DOWNLOAD_CONCURRENCY or 0),
        "concurrency_unlimited": int(settings.PV_DOWNLOAD_CONCURRENCY or 0) <= 0,
        "send_strategy": send_strategy_default(),
        "send_strategy_options": [dict(key=k, label=v) for k, v in SEND_STRATEGY_OPTIONS],
        "part_max_mb": int(settings.PV_DOWNLOAD_PART_MAX_MB or 20),
        "js_runtime": js_runtime_path(),
        "ejs_available": ejs_available(),
        "curl_cffi_available": curl_cffi_available(),
        "cookies_configured": bool(
            str(settings.PV_DOWNLOAD_COOKIES_FILE or "").strip()
            or str(settings.PV_DOWNLOAD_COOKIES_FROM_BROWSER or "").strip()
        ),
        "cookies_browser": (
            str(settings.PV_DOWNLOAD_COOKIES_FROM_BROWSER or "").strip()
            or detect_cookie_browser()
            or None
        ),
        "cookies_auto_browser": bool(
            getattr(settings, "PV_DOWNLOAD_COOKIES_AUTO_BROWSER", True)
        ),
        "cookies_source": cookies_source(),
        "cookies_file": str(managed_cookies_path()),
        "custom_extractor": bool(getattr(settings, "PV_DOWNLOAD_CUSTOM_EXTRACTOR", True)),
        "channel_browser": channel_browser_enabled(),
        "channel_browser_available": _channel_browser_available(),
        "channel_headless": bool(getattr(settings, "PV_DOWNLOAD_CHANNEL_HEADLESS", True)),
        "channel_scroll_max": int(getattr(settings, "PV_DOWNLOAD_CHANNEL_SCROLL_MAX", 600) or 600),
        "cookies_logged_in": bool(plugins.managed_cookies_verified().get("logged_in")),
        "cookies_auth_keys": plugins.managed_cookies_verified().get("auth_keys") or [],
        "pot_plugin_installed": plugins.pot_plugin_installed(),
        "pot_provider_configured": plugins.pot_provider_configured(),
        "pot_provider_url": plugins.pot_provider_url() or None,
        "pot_provider_script": plugins.pot_provider_script() or None,
        "pot_server": plugins.pot_server_status(),
        "plugins": plugins.plugin_status(),
    }


def download_root() -> Path:
    raw = str(settings.PV_DOWNLOAD_DIR or "data/media/pv_downloads")
    return Path(raw).expanduser().resolve()


def _ensure_root() -> Path:
    root = download_root()
    root.mkdir(parents=True, exist_ok=True)
    return root


# ---------------------------------------------------------------------------
# URL / intent detection
# ---------------------------------------------------------------------------


def extract_url(text: str) -> Optional[str]:
    raw = str(text or "").strip()
    if not raw:
        return None
    match = _URL_RE.search(raw)
    if match:
        return match.group(0).rstrip(".,،؛;)]}")
    match = _WWW_RE.search(raw)
    if match:
        return "https://" + match.group(0).rstrip(".,،؛;)]}")
    return None


def extract_urls(text: str) -> List[str]:
    """Every distinct http(s) URL in ``text`` (used for the multi-link queue)."""

    out: List[str] = []
    for match in _URL_RE.findall(str(text or "")):
        cleaned = match.rstrip(".,،؛;)}]")
        if cleaned and cleaned not in out:
            out.append(cleaned)
    for match in _WWW_RE.findall(str(text or "")):
        cleaned = ("https://" + match).rstrip(".,،؛;)}]")
        if cleaned not in out:
            out.append(cleaned)
    return out


_DOWNLOAD_VERBS = ("دانلود", "داونلود", "download", "بگیر", "بریز")
_DOWNLOAD_NOUNS = (
    "کانال", "channel", "پست", "shorts", "شورت", "ویدیو", "video", "یوتیوب",
    "youtube", "اینستاگرام", "instagram", "لینک", "link", "آپارات", "aparat",
)

# A message that merely *mentions* «دانلود/ویدیو» while asking a question must
# never start the download flow (that is how ordinary chat used to get trapped
# at the kind menu).  A wholesale question mark or any of these standalone
# question words marks the message as a question, not an imperative request.
_QUESTION_MARKS = ("?", "؟")
_QUESTION_WORDS = frozenset({
    "چرا", "چیه", "چیست", "چی", "چطور", "چطوره", "چگونه", "آیا", "کجا",
    "کی", "کِی", "چقدر", "چنده", "میشه", "می‌شه", "میتونم", "می‌تونم",
    "میتوانم", "می‌توانم", "بتونم", "میتونی", "می‌تونی", "نشد", "نشده",
})
# Persian/Arabic letters+digits+ZWNJ, used to tokenise for exact word checks.
_WORD_RE = re.compile(r"[\w\u0600-\u06FF\u200c]+")


def _is_question(text: str) -> bool:
    """True when ``text`` reads as a question rather than an imperative."""

    raw = str(text or "")
    if any(mark in raw for mark in _QUESTION_MARKS):
        return True
    low = raw.casefold()
    tokens = set(_WORD_RE.findall(low))
    return bool(tokens & _QUESTION_WORDS)


def looks_like_download_request(text: str) -> bool:
    """A *command* to download media, not a question that mentions it.

    A real link always counts.  Otherwise the message must carry a download
    verb plus a media noun **and** must not be phrased as a question — so
    «کی دوباره می‌تونم ویدیو بگیرم؟» or «چرا دانلود ویدیو نشد» is ordinary chat.
    """

    if extract_url(text):
        return True
    raw = str(text or "")
    if _is_question(raw):
        return False
    low = raw.casefold()
    has_verb = any(word in low for word in _DOWNLOAD_VERBS)
    has_noun = any(word in low for word in _DOWNLOAD_NOUNS)
    return has_verb and has_noun


# ---------------------------------------------------------------------------
# Explicit text commands (the user asked for command-driven control)
# ---------------------------------------------------------------------------
# «دانلود موضوع "داستان های ترسناک"» (or «موضوع «...» را دانلود کن») starts a
# YouTube topic search immediately.  A bare link starts the link/channel flow.
_TOPIC_CMD_PATTERNS = (
    re.compile(
        r"^\s*(?:دانلود|داونلود|download)\s+(?:موضوع|topic)\s*[:\-]?\s*(?P<q>.+)$",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"^\s*(?:موضوع|topic)\s*[:\-]?\s*(?P<q>.+?)\s*"
        r"(?:رو|را)?\s*(?:دانلود|داونلود|download)(?:\s*کن)?\s*$",
        re.IGNORECASE | re.DOTALL,
    ),
)
_QUOTE_CHARS = "\"'«»\u201c\u201d\u2018\u2019"


def _strip_quotes(value: str) -> str:
    return str(value or "").strip().strip(_QUOTE_CHARS).strip()


def parse_download_command(text: str) -> Optional[Dict[str, Any]]:
    """Parse an explicit download command into ``{"command": ...}`` or ``None``.

    Commands understood:
    * ``دانلود موضوع "..."`` / ``موضوع «...» را دانلود کن`` → ``{"command":
      "topic", "query": "..."}``
    * any message carrying an http(s) link → ``{"command": "link", "url": ...}``
      (a channel link downloads the channel; a video link the video).
    """

    raw = str(text or "").strip()
    if not raw:
        return None
    for pattern in _TOPIC_CMD_PATTERNS:
        match = pattern.match(raw)
        if match:
            query = _strip_quotes(match.group("q"))
            if query:
                return {"command": "topic", "query": query[:300]}
    url = extract_url(raw)
    if url:
        return {"command": "link", "url": url}
    return None


def looks_like_download_wish(text: str) -> bool:
    """A download *wish* that is not a usable command (no link, no topic cmd).

    Used to answer honestly with the command list instead of guessing a topic
    or dead-ending the chat.  Questions are never treated as a wish.
    """

    raw = str(text or "")
    if not raw.strip() or extract_url(raw):
        return False
    if parse_download_command(raw) is not None:
        return False
    if _is_question(raw):
        return False
    low = raw.casefold()
    has_verb = any(word in low for word in _DOWNLOAD_VERBS)
    has_noun = any(word in low for word in _DOWNLOAD_NOUNS)
    return has_verb and has_noun



# ---------------------------------------------------------------------------
# yt-dlp subprocess wrappers
# ---------------------------------------------------------------------------


def _base_cmd() -> List[str]:
    return [sys.executable, "-X", "utf8", "-m", "yt_dlp", "--no-warnings", "--no-color"]


def managed_cookies_path() -> Path:
    """The cookies.txt the dashboard writes when an admin uploads/pastes one.

    Honest: nothing is written unless the admin submits real cookie content;
    the path defaults to ``<PV_DOWNLOAD_DIR>/pv_cookies.txt`` so the fix works
    without editing ``.env``.
    """

    configured = str(settings.PV_DOWNLOAD_COOKIES_FILE or "").strip()
    if configured:
        return Path(configured).expanduser()
    return download_root() / "pv_cookies.txt"


def write_managed_cookies(text: str) -> Dict[str, Any]:
    """Persist a Netscape ``cookies.txt`` uploaded from the dashboard (real file)."""

    content = str(text or "").strip()
    if not content:
        return {"ok": False, "message": "محتوای کوکی خالی است."}
    path = managed_cookies_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if content.endswith("\n") else content + "\n", encoding="utf-8")
    except OSError as exc:  # pragma: no cover - disk guard
        return {"ok": False, "message": f"نوشتن فایل کوکی ناموفق بود: {exc}"}
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
    return {
        "ok": True,
        "path": str(path),
        "lines": content.count("\n") + 1,
        "sha": digest,
        "size": len(content),
    }


def cookies_source() -> Optional[str]:
    """Describe the cookies source actually used (for honest status display)."""

    path = str(settings.PV_DOWNLOAD_COOKIES_FILE or "").strip()
    candidates = [Path(path).expanduser()] if path else []
    candidates.append(managed_cookies_path())
    for resolved in candidates:
        try:
            if resolved.is_file() and resolved.stat().st_size > 0:
                return str(resolved)
        except OSError:
            continue
    browser = str(settings.PV_DOWNLOAD_COOKIES_FROM_BROWSER or "").strip()
    if browser:
        return f"browser:{browser}"
    if bool(getattr(settings, "PV_DOWNLOAD_COOKIES_AUTO_BROWSER", True)):
        auto = detect_cookie_browser()
        if auto:
            return f"browser:{auto}"
    return None


def _cookies_args(*, browser: bool = True) -> List[str]:
    """Cookies are the recommended fix for bot-checks/403s (yt-dlp FAQ).

    ``browser=False`` drops the live-browser read (``--cookies-from-browser``)
    while still honouring a configured ``cookies.txt`` file.  This is used to
    recover from yt-dlp's "Could not copy Chrome cookie database" error, which
    happens on Windows while the browser is running (or with Chrome's app-bound
    cookie encryption): a plain file copy never hits that lock.
    """

    path = str(settings.PV_DOWNLOAD_COOKIES_FILE or "").strip()
    candidates: List[Path] = []
    if path:
        candidates.append(Path(path).expanduser())
    candidates.append(managed_cookies_path())
    for resolved in candidates:
        try:
            if resolved.is_file() and resolved.stat().st_size > 0:
                return ["--cookies", str(resolved)]
        except OSError:
            continue
    if not browser:
        return []
    browser_name = str(settings.PV_DOWNLOAD_COOKIES_FROM_BROWSER or "").strip()
    if browser_name:
        return ["--cookies-from-browser", browser_name]
    if bool(getattr(settings, "PV_DOWNLOAD_COOKIES_AUTO_BROWSER", True)):
        auto = detect_cookie_browser()
        if auto:
            return ["--cookies-from-browser", auto]
    return []


# Installed-browser detection for --cookies-from-browser.  Ordered by how
# likely the user is signed into YouTube there; only names yt-dlp accepts.
_COOKIE_BROWSERS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("chrome", ("Google\\Chrome\\Application\\chrome.exe",)),
    ("edge", ("Microsoft\\Edge\\Application\\msedge.exe",)),
    ("brave", ("BraveSoftware\\Brave-Browser\\Application\\brave.exe",)),
    ("vivaldi", ("Vivaldi\\Application\\vivaldi.exe",)),
    ("opera", ("Opera\\launcher.exe", "Programs\\Opera\\launcher.exe")),
    ("chromium", ("Chromium\\Application\\chrome.exe",)),
)
_COOKIE_BROWSER_WHICH: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("chrome", ("google-chrome", "google-chrome-stable", "chrome")),
    ("edge", ("microsoft-edge", "msedge")),
    ("brave", ("brave-browser", "brave")),
    ("chromium", ("chromium", "chromium-browser")),
    ("firefox", ("firefox",)),
)


def detect_cookie_browser() -> Optional[str]:
    """Best-effort yt-dlp browser key for ``--cookies-from-browser``.

    Looks for an installed Chrome/Edge/Brave/…/Firefox so the downloader can
    read its cookies automatically when the admin has not configured a
    cookies.txt file or a browser name.  Returns ``None`` when nothing is found
    (the caller then simply tries without cookies — never fakes success).
    """

    if os.name == "nt":
        bases = [
            os.getenv("PROGRAMFILES") or r"C:\Program Files",
            os.getenv("PROGRAMFILES(X86)") or r"C:\Program Files (x86)",
            os.getenv("LOCALAPPDATA") or "",
        ]
        for name, rels in _COOKIE_BROWSERS:
            for base in bases:
                if not base:
                    continue
                for rel in rels:
                    try:
                        if Path(os.path.join(base, rel)).is_file():
                            return name
                    except OSError:  # pragma: no cover - defensive
                        continue
    for name, exes in _COOKIE_BROWSER_WHICH:
        for exe in exes:
            if shutil.which(exe):
                return name
    return None


def _common_args(*, sleep: bool = False, cookies_from_browser: bool = True) -> List[str]:
    """Shared yt-dlp workarounds applied to every call (probe and download).

    These address the documented common errors: network retries, a JS runtime
    for nsig/EJS, cookies for "Sign in to confirm you're not a bot"/403,
    impersonation for TLS fingerprinting, and (optionally) a proxy.

    ``cookies_from_browser=False`` keeps a ``cookies.txt`` file but skips the
    live-browser read (see ``_cookies_args``).
    """

    args: List[str] = [
        "--socket-timeout", "30",
        "--retries", str(int(settings.PV_DOWNLOAD_RETRIES or 10)),
        "--fragment-retries", str(int(settings.PV_DOWNLOAD_FRAGMENT_RETRIES or 10)),
        "--file-access-retries", "3",
        "--extractor-retries", "3",
    ]
    runtime = js_runtime_path()
    if runtime:
        args += ["--js-runtimes", f"node:{runtime}" if Path(runtime).name.lower().startswith("node") else runtime]
    remote = str(settings.PV_DOWNLOAD_REMOTE_COMPONENTS or "").strip()
    if remote and not ejs_available():
        args += ["--remote-components", remote]
    ua = str(settings.PV_DOWNLOAD_USER_AGENT or "").strip()
    if ua:
        args += ["--user-agent", ua]
    proxy = str(settings.PV_DOWNLOAD_PROXY or "").strip()
    if proxy:
        args += ["--proxy", proxy]
    impersonate = str(settings.PV_DOWNLOAD_IMPERSONATE or "").strip()
    if impersonate and curl_cffi_available():
        args += ["--impersonate", impersonate]
    if sleep:
        if float(settings.PV_DOWNLOAD_SLEEP_REQUESTS or 0) > 0:
            args += ["--sleep-requests", str(float(settings.PV_DOWNLOAD_SLEEP_REQUESTS))]
        if float(settings.PV_DOWNLOAD_SLEEP_INTERVAL or 0) > 0:
            args += ["--sleep-interval", str(float(settings.PV_DOWNLOAD_SLEEP_INTERVAL))]
    args += _cookies_args(browser=cookies_from_browser)
    return args


async def _run(
    args: List[str],
    *,
    timeout: int,
    sleep: bool = False,
    token: Optional[str] = None,
    cookies_from_browser: bool = True,
) -> Tuple[int, str, str]:
    key = str(token or "").strip()
    if key and key in _CANCELLED_TOKENS:
        return 1, "", "cancelled"
    cmd = _base_cmd() + _common_args(
        sleep=sleep, cookies_from_browser=cookies_from_browser
    ) + list(args)
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except Exception as exc:  # pragma: no cover - spawn guard
        return 1, "", f"اجرای yt-dlp ناموفق بود: {exc}"
    if key:
        _RUNNING_PROCS[key] = proc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=max(10, int(timeout)))
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        return 1, "", "زمان دانلود به پایان رسید."
    except asyncio.CancelledError:
        # The caller's budget/task was cancelled (e.g. the channel-count budget):
        # never leave an orphan yt-dlp process running in the background.
        try:
            proc.kill()
        except Exception:
            pass
        raise
    finally:
        if key:
            _RUNNING_PROCS.pop(key, None)
    if key and key in _CANCELLED_TOKENS:
        return 1, "", "cancelled"
    return (
        int(proc.returncode or 0),
        (out or b"").decode("utf-8", "replace"),
        (err or b"").decode("utf-8", "replace"),
    )


async def _run_with_cookie_fallback(
    args: List[str],
    *,
    timeout: int,
    sleep: bool = False,
    token: Optional[str] = None,
) -> Tuple[int, str, str]:
    """Run yt-dlp; if the browser cookie DB cannot be copied, retry without it.

    yt-dlp's ``--cookies-from-browser`` fails with "Could not copy Chrome cookie
    database" while the browser is running (or with Chrome's app-bound cookie
    encryption).  A configured ``cookies.txt`` is still used; only the live
    browser read is dropped so videos that do not need a login still download.
    """

    code, out, err = await _run(args, timeout=timeout, sleep=sleep, token=token)
    if code != 0 and is_cookie_copy_error((err or out or "").strip()):
        logger.info(
            "Browser cookie DB could not be copied; retrying without --cookies-from-browser"
        )
        code, out, err = await _run(
            args,
            timeout=timeout,
            sleep=sleep,
            token=token,
            cookies_from_browser=False,
        )
    return code, out, err


def _is_playlist_kind(info: Dict[str, Any]) -> bool:
    if info.get("_type") in {"playlist", "multi_video"}:
        return True
    return isinstance(info.get("entries"), list) and not info.get("id")


def _entry_is_short(entry: Dict[str, Any]) -> bool:
    url = str(entry.get("url") or entry.get("webpage_url") or "")
    if "/shorts/" in url:
        return True
    # Shorts are usually vertical/under ~185s; treat very short clips as shorts.
    duration = entry.get("duration")
    try:
        if duration is not None and float(duration) <= 185:
            return True
    except (TypeError, ValueError):
        pass
    return False


def _compact_entry(entry: Dict[str, Any], index: int) -> Optional[Dict[str, Any]]:
    if not isinstance(entry, dict):
        return None
    raw_url = entry.get("webpage_url") or entry.get("url") or ""
    url = str(raw_url)
    if not url.startswith("http"):
        # Flat the playlist/search entries often carry only an id.
        if entry.get("id"):
            url = f"https://www.youtube.com/watch?v={entry.get('id')}"
        else:
            return None
    duration = entry.get("duration")
    try:
        duration = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration = None
    return {
        "index": index,
        "id": str(entry.get("id") or "")[:160] or None,
        "url": url,
        "title": str(entry.get("title") or entry.get("id") or "بدون عنوان")[:300],
        "duration": duration,
        "is_short": _entry_is_short(entry),
        # Popularity metadata (Section 3): a flat search/playlist result exposes
        # view_count (and sometimes like/comment counts); kept so the topic
        # search can sort by views/likes/comments and drop low-view items.
        "channel": str(entry.get("channel") or entry.get("uploader") or "")[:200] or None,
        "view_count": _opt_int(entry.get("view_count")),
        "like_count": _opt_int(entry.get("like_count")),
        "comment_count": _opt_int(entry.get("comment_count")),
        "timestamp": _opt_int(entry.get("timestamp") or entry.get("release_timestamp")),
    }


def _opt_int(value: Any) -> Optional[int]:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


async def probe(url: str, *, limit: Optional[int] = None) -> Dict[str, Any]:
    """Resolve a URL into either one video or a list of entries.

    ``limit`` overrides ``PV_DOWNLOAD_MAX_ITEMS`` for how many playlist entries
    yt-dlp enumerates; the range-first download flow passes the end of the
    requested window so a range like «500 تا 600» can actually be listed.  Pass
    ``limit=0`` to enumerate **every** entry of the channel (used to tell the
    user the real total before they pick a range).
    """

    if not ytdlp_available():
        return {"ok": False, "error": "yt_dlp_unavailable", "message": "ابزار yt-dlp نصب نیست."}
    if limit is None:
        end = int(settings.PV_DOWNLOAD_MAX_ITEMS or 10)
    else:
        end = int(limit)
    args = ["-J", "--flat-playlist"]
    if end > 0:
        args += ["--playlist-end", str(end)]
    args.append(url)
    code, out, err = await _run_with_cookie_fallback(
        args,
        timeout=180 if end == 0 else 90,
    )
    if code != 0 or not out.strip():
        raw = (err or "").strip()
        message = (
            explain_download_error(raw)
            if (is_bot_check_error(raw) or is_forbidden_error(raw) or is_cookie_copy_error(raw))
            else (raw or "استخراج اطلاعات از لینک ناموفق بود.")[-400:]
        )
        return {"ok": False, "error": "probe_failed", "message": message}
    try:
        info = json.loads(out)
    except Exception:
        return {"ok": False, "error": "probe_parse_failed", "message": "پاسخ yt-dlp قابل خواندن نبود."}
    if not isinstance(info, dict):
        return {"ok": False, "error": "probe_parse_failed", "message": "پاسخ yt-dlp نامعتبر بود."}

    extractor = str(info.get("extractor_key") or info.get("extractor") or "")
    if _is_playlist_kind(info):
        raw_entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
        entries: List[Dict[str, Any]] = []
        for i, entry in enumerate(raw_entries, start=1):
            compact = _compact_entry(entry, i)
            if compact:
                entries.append(compact)
        # ``end == 0`` means "no cap" (enumerate the whole channel to report the
        # real total); only a positive ``end`` truncates.  Never re-apply
        # ``PV_DOWNLOAD_MAX_ITEMS`` here, otherwise a full enumeration would be
        # silently cut to 200 and the reported total would be wrong.
        if end > 0:
            entries = entries[:end]
        return {
            "ok": True,
            "kind": "playlist",
            "title": str(info.get("title") or "").strip()[:300] or None,
            "extractor": extractor,
            "entries": entries,
        }
    single = _compact_entry(info, 1)
    if not single:
        return {"ok": False, "error": "no_video", "message": "ویدیویی در این لینک پیدا نشد."}
    return {
        "ok": True,
        "kind": "video",
        "title": single["title"],
        "extractor": extractor,
        "entries": [single],
    }


# ---------------------------------------------------------------------------
# Content kind (shorts vs. long) — channel-tab resolution + filtering
# ---------------------------------------------------------------------------

_CHANNEL_TAB_SUFFIXES = ("/shorts", "/videos", "/streams", "/featured", "/playlists", "/live")


def channel_tab_url(url: str, kind: str) -> str:
    """Return the YouTube channel tab for ``kind`` when the URL is a channel.

    YouTube exposes shorts and long videos on separate tabs
    (``/@handle/shorts`` vs ``/@handle/videos``); a plain channel URL only
    lists long videos.  Single-video, playlist and non-YouTube URLs are
    returned unchanged (filtering still applies afterwards).
    """

    base = str(url or "").strip()
    key = str(kind or "any").strip().casefold()
    if not base or not is_youtube_url(base):
        return base
    low = base.casefold().rstrip("/")
    if "/watch" in low or "/shorts/" in low or "youtu.be/" in low or "list=" in low:
        return base
    for suffix in _CHANNEL_TAB_SUFFIXES:
        if low.endswith(suffix):
            base = base[: -len(suffix)]
            low = low[: -len(suffix)]
            break
    base = base.rstrip("/")
    if key == "short":
        return base + "/shorts"
    if key == "long":
        return base + "/videos"
    return base


def filter_entries_by_kind(entries: List[Dict[str, Any]], kind: str) -> List[Dict[str, Any]]:
    key = str(kind or "any").strip().casefold()
    items = [e for e in (entries or []) if isinstance(e, dict)]
    if key == "short":
        return [e for e in items if e.get("is_short")]
    if key == "long":
        return [e for e in items if not e.get("is_short")]
    return items


def channel_browser_enabled() -> bool:
    """True when the browser channel reader should be tried before yt-dlp."""

    return bool(getattr(settings, "PV_DOWNLOAD_CHANNEL_BROWSER", True))


def search_browser_enabled() -> bool:
    """True when the browser topic search should be tried before yt-dlp."""

    return bool(getattr(settings, "PV_DOWNLOAD_SEARCH_BROWSER", True))


def _looks_like_channel_url(url: str) -> bool:
    """True only for real YouTube channel URLs (never a single video/playlist).

    Prevents opening a browser for a plain video link, which has no channel
    header count and no grid to scroll.
    """

    low = str(url or "").strip().casefold().rstrip("/")
    if not is_youtube_url(low):
        return False
    if "/watch" in low or "/shorts/" in low or "youtu.be/" in low or "list=" in low or "/playlist" in low:
        return False
    return any(token in low for token in ("/@", "/channel/", "/c/", "/user/"))


def _channel_browser_available() -> bool:
    """True when the browser channel reader can actually run (Playwright)."""

    try:
        from app.bot.services import yt_channel

        return yt_channel.available()
    except Exception:  # pragma: no cover - import guard
        return False


async def _browse_channel(target: str, *, key: str, cap: int) -> Optional[Dict[str, Any]]:
    """Best-effort browser read of a YouTube channel; ``None`` on any failure.

    For a full enumeration (``cap <= 0``) only the header **count** is read
    (the entry list still comes from yt-dlp, which pages quickly).  For a
    bounded window (``0 < cap <= PV_DOWNLOAD_CHANNEL_SCROLL_MAX``) the page is
    scrolled to list the posts of that range.  Returns ``None`` so the caller
    silently falls back to yt-dlp whenever the browser cannot read the page.
    """

    if not channel_browser_enabled() or not _looks_like_channel_url(target):
        return None
    try:
        from app.bot.services import yt_channel
    except Exception:  # pragma: no cover - import guard
        return None
    if not yt_channel.available():
        return None
    scroll_max = int(getattr(settings, "PV_DOWNLOAD_CHANNEL_SCROLL_MAX", 600) or 600)
    want_scroll = cap > 0 and cap <= scroll_max
    try:
        return await yt_channel.probe_channel(
            target, kind=key, limit=(cap if want_scroll else 0)
        )
    except Exception as exc:  # noqa: BLE001 - never break probing on a browser error
        logger.debug("channel browser read failed: %s", exc)
        return None


async def channel_post_count(url: str) -> Dict[str, Any]:
    """Best-effort total post count of a YouTube channel.

    The browser header count is used first (it is the single number YouTube
    prints next to the channel name, e.g. «۳٬۰۳۲ ویدیو»); when the browser
    cannot read the page the whole channel is enumerated with yt-dlp
    (``limit=0``) and the entry count is returned.  Returns an honest
    ``{"ok": False}`` when neither source could be read — the caller then keeps
    whatever count it already had.
    """

    base = channel_tab_url(url, "any")
    if not _looks_like_channel_url(base):
        return {"ok": False, "error": "not_channel"}
    if channel_browser_enabled():
        try:
            from app.bot.services import yt_channel

            if yt_channel.available():
                res = await yt_channel.probe_channel(base, kind="any", limit=0)
                if res.get("ok") and res.get("header_count"):
                    return {
                        "ok": True,
                        "count": int(res["header_count"]),
                        "source": "browser",
                    }
        except Exception as exc:  # noqa: BLE001 - never break on a browser error
            logger.debug("channel count browser read failed: %s", exc)
    res = await probe(base, limit=0)
    if res.get("ok"):
        entries = [e for e in (res.get("entries") or []) if isinstance(e, dict)]
        return {"ok": True, "count": len(entries), "source": "ytdlp"}
    return {"ok": False, "error": "count_failed"}


async def channel_kind_counts(url: str) -> Dict[str, Any]:
    """Best-effort per-kind post counts of a YouTube channel.

    Returns ``{"ok": True, "long": <n>, "short": <m>}`` so the bot can tell the
    user how many **long videos** and how many **shorts** the channel has before
    asking which kind they want.  The browser reads the header count of each tab
    (``/videos`` and ``/shorts``) first; when the browser cannot read a tab the
    whole tab is enumerated with yt-dlp (``limit=0``) and the entry count is
    used.  A count that cannot be read stays honest (``0`` only when the tab
    genuinely listed nothing).  Returns ``{"ok": False}`` when neither tab could
    be read at all.
    """

    base = channel_tab_url(url, "any")
    if not _looks_like_channel_url(base):
        return {"ok": False, "error": "not_channel"}
    counts: Dict[str, Optional[int]] = {"long": None, "short": None}
    if channel_browser_enabled():
        try:
            from app.bot.services import yt_channel

            if yt_channel.available():
                for kind in ("long", "short"):
                    target = channel_tab_url(url, kind)
                    try:
                        res = await yt_channel.probe_channel(target, kind=kind, limit=0)
                    except Exception as exc:  # noqa: BLE001 - per-tab guard
                        logger.debug("kind count browser read failed (%s): %s", kind, exc)
                        continue
                    if res.get("ok") and res.get("header_count"):
                        counts[kind] = int(res["header_count"])
        except Exception as exc:  # noqa: BLE001 - never break on a browser error
            logger.debug("channel kind counts browser read failed: %s", exc)
    for kind in ("long", "short"):
        if counts[kind] is None:
            try:
                res = await probe_kind(url, kind=kind, limit=0)
            except Exception as exc:  # noqa: BLE001 - per-tab guard
                logger.debug("kind count ytdlp read failed (%s): %s", kind, exc)
                res = {"ok": False}
            if res.get("ok"):
                counts[kind] = len(
                    [e for e in (res.get("entries") or []) if isinstance(e, dict)]
                )
    if counts["long"] is None and counts["short"] is None:
        return {"ok": False, "error": "count_failed"}
    return {
        "ok": True,
        "long": int(counts["long"] or 0),
        "short": int(counts["short"] or 0),
    }


async def probe_kind(
    url: str, *, kind: str = "any", limit: Optional[int] = None
) -> Dict[str, Any]:
    """Probe ``url`` for the requested content kind and return filtered entries.

    For YouTube channels the matching tab is used (``/shorts`` or ``/videos``)
    so shorts and long videos are listed correctly; entries are then filtered
    by kind (a safety net for other platforms) and capped at ``limit``.
    ``limit=0`` means "no cap" — enumerate and return every matching entry.

    When the browser channel reader is enabled it opens the real channel page to
    read the header post-count and, for a bounded window, to scroll/list the
    range; anything it cannot read falls back to yt-dlp (never faked).
    """

    if limit is None:
        cap = int(settings.PV_DOWNLOAD_MAX_ITEMS or 10)
    else:
        cap = int(limit)
    key = str(kind or "any").strip().casefold()
    if key not in KIND_KEYS:
        key = "any"
    base = channel_tab_url(url, "any")
    target = channel_tab_url(url, key)

    header_count: Optional[int] = None
    browser_entries: Optional[List[Dict[str, Any]]] = None
    browsed = await _browse_channel(target, key=key, cap=cap)
    if isinstance(browsed, dict) and browsed.get("ok"):
        header_count = browsed.get("header_count")
        if cap > 0 and browsed.get("entries"):
            browser_entries = browsed["entries"]

    if browser_entries:
        res: Dict[str, Any] = {
            "ok": True,
            "kind": "playlist",
            "title": None,
            "extractor": "youtube_browser",
            "entries": browser_entries,
        }
    else:
        res = await probe(target, limit=cap)
        if not res.get("ok") and target != base:
            # The requested tab does not exist (e.g. a shorts-only channel asked
            # for long videos); fall back to the base channel so posts are still
            # listed rather than the probe failing outright.
            base_res = await probe(base, limit=cap)
            if base_res.get("ok"):
                res = base_res
    if not res.get("ok"):
        out = dict(res)
        if header_count:
            out["header_count"] = int(header_count)
        return out
    entries = [e for e in (res.get("entries") or []) if isinstance(e, dict)]
    filtered = filter_entries_by_kind(entries, key)
    # If the requested tab returned nothing usable, fall back to the base
    # channel so honest "nothing found" wins over a silent empty result.
    if not filtered and key != "any" and target != base:
        base_res = await probe(base, limit=cap)
        if base_res.get("ok"):
            filtered = filter_entries_by_kind(
                [e for e in (base_res.get("entries") or []) if isinstance(e, dict)], key
            )
            res = {**res, "title": res.get("title") or base_res.get("title")}
    out = dict(res)
    out["entries"] = filtered if cap <= 0 else filtered[:cap]
    out["kind_filter"] = key
    out["capped"] = cap > 0
    # Report a real total: the browser header count wins, otherwise the number
    # of entries the full enumeration returned (limit=0).
    if header_count:
        out["header_count"] = int(header_count)
    elif cap <= 0 and (filtered or entries):
        out["header_count"] = len(filtered or entries)
    return out


# YouTube search-result filters (``sp`` URL parameter).  We build a real
# ``results`` URL so a shorts topic search returns **only** Shorts (the Shorts
# tab) and a long search returns videos, instead of a mixed relevance list.
# Search-filter codes (the ``sp`` parameter of a YouTube results URL).  These
# were verified against live YouTube: the old values mapped to the *duration*
# filters (short/long <4min/>20min clips), not to the Shorts tab, so a «شورت»
# request returned horizontal short videos instead of real Shorts.
_YT_SP_SHORTS = "EgIQCQ%3D%3D"   # Type: Shorts — the real Shorts tab (vertical)
_YT_SP_VIDEOS = "EgIQAQ%3D%3D"   # Type: Video — regular videos (no Shorts)

# Popularity sort keys exposed to the topic-search flow (Section 3).
SEARCH_SORTS = [
    ("views", "👁 بیشترین بازدید"),
    ("likes", "👍 بیشترین لایک"),
    ("comments", "💬 بیشترین کامنت"),
    ("newest", "🆕 جدیدترین"),
    ("relevance", "🎯 مرتبط‌ترین"),
]


def _on_topic(title: str, query: str) -> bool:
    """A cheap on-topic check: does the title share a query word?

    YouTube search returns loosely related items; this drops a title that shares
    no meaningful token with the query (kept only when the query has no usable
    token, so behaviour never regresses to empty).
    """

    tokens = [
        t for t in re.split(r"[\s\u200c\-–—_,.:;!?/\\|()\[\]{}«»\"']+", str(query or ""))
        if len(t) >= 3
    ]
    if not tokens:
        return True
    haystack = str(title or "").casefold()
    return any(t.casefold() in haystack for t in tokens)


def _popularity(entry: Dict[str, Any], sort: str) -> float:
    key = {"views": "view_count", "likes": "like_count", "comments": "comment_count"}.get(sort)
    if key:
        value = entry.get(key)
        if value is None and sort in ("likes", "comments"):
            # Likes/comments are frequently absent from a flat search result;
            # fall back to view_count honestly rather than inventing numbers.
            value = entry.get("view_count")
        try:
            return float(value or 0)
        except (TypeError, ValueError):
            return 0.0
    if sort == "newest":
        try:
            return float(entry.get("timestamp") or 0)
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def _is_vertical_short(entry: Dict[str, Any]) -> bool:
    """True only for a real YouTube Short (a vertical video).

    YouTube Shorts are vertical by definition and always use the
    ``/shorts/<id>`` URL form, so that URL is the reliable signal.  A regular
    (horizontal) video — even a brief one — never carries a ``/shorts/`` URL, so
    this keeps horizontal clips completely out of a «شورت» result.  (A duration
    heuristic cannot be trusted here: plenty of horizontal videos are under three
    minutes.)
    """
    url = str(entry.get("url") or entry.get("webpage_url") or "")
    return "/shorts/" in url


async def _mixed_search_entries(query: str, fetch: int) -> List[Dict[str, Any]]:
    """One mixed (non-tab) search sweep; compacted entries, best-effort.

    Used only to top up a thin Shorts-tab result (the tab extraction can come
    back with very few items); the caller applies the strict short filter to
    these entries itself.
    """

    args = [
        "-J",
        "--flat-playlist",
        "--playlist-end",
        str(max(1, int(fetch))),
        f"ytsearch{max(1, int(fetch))}:{query}",
    ]
    code, out, _err = await _run(args, timeout=90)
    if code != 0 or not out.strip():
        return []
    try:
        info = json.loads(out)
    except Exception:
        return []
    raw = (
        [e for e in (info.get("entries") or []) if isinstance(e, dict)]
        if isinstance(info, dict)
        else []
    )
    compacted: List[Dict[str, Any]] = []
    for i, entry in enumerate(raw, start=1):
        compact = _compact_entry(entry, i)
        if compact:
            compacted.append(compact)
    return compacted


async def search(
    query: str,
    *,
    limit: int = 8,
    kind: Optional[str] = None,
    sort: str = "relevance",
    min_views: Optional[int] = None,
) -> Dict[str, Any]:
    """Search YouTube for the user's topic and return matching entries.

    ``kind`` (``short``/``long``) restricts the search itself to the Shorts tab
    (``sp=EgIYAQ``) or the plain video results, then filters again, so a shorts
    request never returns a long video.  ``sort`` (``views``/``likes``/
    ``comments``/``newest``/``relevance``) re-orders the candidates by the
    popularity metadata YouTube exposes; low-view items are dropped when
    ``min_views`` is set (or when sorting by popularity and enough candidates
    exist).  Off-topic titles are filtered out.  Nothing is invented: a result
    without a view count simply sorts last for popularity.
    """

    if not ytdlp_available():
        return {"ok": False, "error": "yt_dlp_unavailable", "message": "ابزار yt-dlp نصب نیست."}
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "error": "empty_query", "message": "عبارت جستجو خالی است."}
    key = str(kind or "").strip().casefold()
    if key not in ("short", "long"):
        key = ""
    sort_key = str(sort or "relevance").strip().casefold()
    if sort_key not in {s for s, _ in SEARCH_SORTS}:
        sort_key = "relevance"
    want = max(1, min(int(limit or 8), 40))
    # Fetch extra candidates so filtering + popularity sorting still leaves a
    # useful list (never fewer than the requested count when possible).
    fetch = min(120, max(want * 4, 24))

    # Human-like browser search first (the requested flow): open the real
    # YouTube search results for the topic, select the Shorts/Videos tab and
    # scroll-list the requested count, so a «شورت» request returns actual
    # Shorts.  Falls back to the yt-dlp search below whenever the browser
    # cannot help (Playwright missing, bot wall, not signed in, empty result).
    if key and search_browser_enabled():
        try:
            from app.bot.services import yt_search

            bres = await yt_search.search_topic(q, kind=key, limit=want)
            if bres.get("ok") and bres.get("entries"):
                entries = [e for e in bres["entries"] if isinstance(e, dict)]
                # A «شورت» request returns ONLY real vertical Shorts (the
                # /shorts/ URL form) — never a horizontal clip.
                if key == "short":
                    entries = [e for e in entries if _is_vertical_short(e)]
                if entries:
                    on_topic = [e for e in entries if _on_topic(e.get("title") or "", q)]
                    if on_topic:
                        entries = on_topic
                    entries = entries[:want]
                    for i, entry in enumerate(entries, start=1):
                        entry["index"] = i
                    return {
                        "ok": True,
                        "kind": "playlist",
                        "title": f"نتایج جستجو: {q}",
                        "extractor": "youtube_browser",
                        "kind_filter": key or None,
                        "entries": entries,
                    }
        except Exception as exc:  # noqa: BLE001 - never break search on browser error
            logger.debug("topic browser search failed: %s", exc)

    if key == "short":
        target = f"https://www.youtube.com/results?search_query={quote_plus(q)}&sp={_YT_SP_SHORTS}"
    elif key == "long":
        target = f"https://www.youtube.com/results?search_query={quote_plus(q)}&sp={_YT_SP_VIDEOS}"
    else:
        target = f"ytsearch{fetch}:{q}"
    args = ["-J", "--flat-playlist"]
    if key:
        args += ["--playlist-end", str(fetch)]
    args.append(target)
    code, out, err = await _run(
        args,
        timeout=90,
    )
    if code != 0 or not out.strip():
        raw = (err or "").strip()
        message = (
            explain_download_error(raw)
            if (is_bot_check_error(raw) or is_forbidden_error(raw))
            else (raw or "جستجو ناموفق بود.")[-400:]
        )
        return {"ok": False, "error": "search_failed", "message": message}
    try:
        info = json.loads(out)
    except Exception:
        return {"ok": False, "error": "search_parse_failed", "message": "پاسخ جستجو قابل خواندن نبود."}
    raw_entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)] if isinstance(info, dict) else []
    entries: List[Dict[str, Any]] = []
    for i, entry in enumerate(raw_entries, start=1):
        compact = _compact_entry(entry, i)
        if compact:
            entries.append(compact)
    if key == "short":
        # Strict: only real vertical Shorts (the /shorts/ URL form).  A regular
        # horizontal video is never kept here, even if it is brief — the user
        # asked for Shorts specifically, so a duration heuristic is not trusted.
        entries = [e for e in entries if _is_vertical_short(e)]
        # The Shorts tab itself guarantees real vertical Shorts, but yt-dlp's
        # flat extraction of that tab can come back thin (or even empty): top
        # the list up from a mixed sweep, keeping only real vertical Shorts —
        # tab results stay first and no post is duplicated.
        if len(entries) < want:
            extra = await _mixed_search_entries(q, fetch)
            extra = [e for e in extra if _is_vertical_short(e)]
            seen = {str(e.get("id") or e.get("url") or "") for e in entries}
            for e in extra:
                marker = str(e.get("id") or e.get("url") or "")
                if not marker or marker in seen:
                    continue
                seen.add(marker)
                entries.append(e)
    elif key == "long":
        entries = filter_entries_by_kind(entries, "long")
    # On-topic only: drop a title that shares no meaningful word with the query.
    on_topic = [e for e in entries if _on_topic(e.get("title") or "", q)]
    if on_topic:
        entries = on_topic
    # Popularity sort + low-view protection.
    if sort_key in ("views", "likes", "comments", "newest"):
        entries.sort(key=lambda e: _popularity(e, sort_key), reverse=True)
        threshold = min_views
        if threshold is None and sort_key in ("views", "likes", "comments"):
            # Protect against low-view/低-like items only when there are clearly
            # enough better candidates (never empty the list).
            views = [int(e.get("view_count") or 0) for e in entries]
            if len(views) > 4:
                nonzero = sorted(v for v in views if v > 0)
                if len(nonzero) > 4:
                    threshold = nonzero[len(nonzero) // 5]  # ~20th percentile
        if threshold:
            filtered = [e for e in entries if int(e.get("view_count") or 0) >= int(threshold)]
            if filtered:
                entries = filtered
    entries = entries[:want]
    for i, entry in enumerate(entries, start=1):
        entry["index"] = i
    return {
        "ok": True,
        "kind": "playlist",
        "title": f"نتایج جستجو: {q}",
        "extractor": "ytsearch",
        "kind_filter": key or None,
        "sort": sort_key,
        "view_filter": bool(min_views) or sort_key in ("views", "likes", "comments"),
        "entries": entries,
    }


# ---------------------------------------------------------------------------
# Format selection
# ---------------------------------------------------------------------------


_QUALITY_HEIGHTS = {"1080": 1080, "720": 720, "480": 480, "360": 360}

# Eitaa re-compresses an uploaded video, so a file sent at the exact requested
# resolution arrives a tier lower (1080→720, 720→480, …).  To make the user
# *receive* the resolution they picked, Herby downloads one tier **above** the
# target (item 5: one-step compensation).  ``best``/``audio`` are unaffected.
_COMPENSATE_UP = {360: 480, 480: 720, 720: 1080, 1080: 1440}


def quality_compensation_enabled(compensate: Optional[bool] = None) -> bool:
    if compensate is not None:
        return bool(compensate)
    return bool(getattr(settings, "PV_QUALITY_COMPENSATE", True))


def requested_height(quality: str, *, max_height: Optional[int] = None) -> Optional[int]:
    """Return the pixel height the user *wants to receive* for a quality key.

    ``1080``/``720``/``480``/``360`` map to that exact height, clamped to the
    plan ceiling (``max_height``).  ``best``/``audio``/unknown return ``None`` so
    the caller uses the ceiling / audio selector instead.  This is the
    user-facing / delivered target; the *downloaded* height may be one tier
    higher (see :func:`download_height`).
    """

    key = str(quality or "best").strip().lower()
    height = _QUALITY_HEIGHTS.get(key)
    if not height:
        return None
    ceiling = int(max_height or settings.PV_DOWNLOAD_MAX_HEIGHT or 1080)
    return min(int(height), ceiling)


def download_height(
    quality: str,
    *,
    max_height: Optional[int] = None,
    compensate: Optional[bool] = None,
) -> Optional[int]:
    """Return the height to actually *download* for a quality key.

    With compensation on (the default) this is one tier above
    :func:`requested_height` so Eitaa's compression lands on the requested
    resolution.  It never goes below the target and is capped by
    ``PV_DOWNLOAD_COMPENSATE_MAX_HEIGHT`` (default 1080) unless the plan ceiling
    itself is higher.  ``best``/``audio`` return ``None``.
    """

    target = requested_height(quality, max_height=max_height)
    if target is None:
        return None
    if not quality_compensation_enabled(compensate):
        return target
    up = _COMPENSATE_UP.get(int(target), int(target))
    cap = int(getattr(settings, "PV_DOWNLOAD_COMPENSATE_MAX_HEIGHT", 0) or 0)
    if cap <= 0:
        cap = 1080
    ceiling = int(max_height or 0)
    cap = max(cap, ceiling)
    return max(int(target), min(int(up), cap))


def format_selector(
    quality: str,
    *,
    max_height: Optional[int] = None,
    compensate: Optional[bool] = None,
) -> str:
    """Return the yt-dlp ``-f`` selector for a menu quality key.

    The selector targets the **compensated** download height (one tier above the
    requested one, see :func:`download_height`) so the delivered file survives
    Eitaa's compression.  A specific key prefers the **exact** download height
    first and only then the nearest lower one, so the target is honoured whenever
    the video really has it (``best`` keeps the highest available up to the plan
    ceiling).  yt-dlp picks the first selector that matches.
    """

    ceiling = int(max_height or settings.PV_DOWNLOAD_MAX_HEIGHT or 1080)
    target = download_height(quality, max_height=max_height, compensate=compensate)
    has_ffmpeg = ffmpeg_available()
    if target:
        if has_ffmpeg:
            return (
                f"bv*[height={target}][ext=mp4]+ba[ext=m4a]/"
                f"bv*[height={target}]+ba/"
                f"bv*[height<={target}][ext=mp4]+ba[ext=m4a]/"
                f"bv*[height<={target}]+ba/"
                f"b[height<={target}]"
            )
        # Without ffmpeg only progressive single-file formats can be used.
        return (
            f"b[height={target}][ext=mp4]/b[height={target}]/"
            f"b[height<={target}][ext=mp4]/b[height<={target}]"
        )
    if has_ffmpeg:
        return (
            f"bv*[height<={ceiling}][ext=mp4]+ba[ext=m4a]/"
            f"bv*[height<={ceiling}]+ba/b[height<={ceiling}]/b"
        )
    # Without ffmpeg only progressive single-file formats can be used.
    return f"b[height<={ceiling}][ext=mp4]/b[height<={ceiling}]/b"


def _youtube_extractor_arg(player_client: Optional[str]) -> Optional[str]:
    """Build the ``youtube:...`` extractor-args for a fallback attempt."""

    parts: List[str] = []
    client = str(player_client or "").strip()
    if client and client != "default":
        parts.append(f"player_client={client}")
    po_token = str(settings.PV_DOWNLOAD_PO_TOKEN or "").strip()
    if po_token:
        parts.append(f"po_token={po_token}")
    return f"youtube:{';'.join(parts)}" if parts else None


def download_command(
    url: str,
    outtmpl: str,
    *,
    quality: str,
    subtitle_lang: Optional[str] = None,
    player_client: Optional[str] = None,
    extra_format: Optional[str] = None,
    max_height: Optional[int] = None,
) -> List[str]:
    """Build the yt-dlp argv (without the leading interpreter).

    ``player_client``/``extra_format`` are used by the fallback driver when an
    attempt fails with a bot-check/403/format error.  ``max_height`` clamps the
    requested quality to a subscription plan ceiling.
    """

    key = str(quality or "best").strip().lower()
    args: List[str] = ["--no-playlist", "--no-progress"]
    if key == "audio":
        args += ["-x", "--audio-format", "mp3", "-f", "ba/b"]
    else:
        selector = extra_format or format_selector(key, max_height=max_height)
        args += ["-f", selector]
        if ffmpeg_available():
            args += ["--merge-output-format", "mp4"]
    args += ["-o", outtmpl, "--write-info-json"]
    if subtitle_lang in {"fa", "en"}:
        args += ["--write-auto-subs", "--write-subs", "--sub-langs", subtitle_lang]
        # yt-dlp raises a *fatal* ``DownloadError`` when a subtitle request fails
        # (see YoutubeDL._write_subtitles) — YouTube answers auto-*translated*
        # captions with "HTTP Error 429: Too Many Requests" (yt-dlp issue
        # #13831).  ``--ignore-errors`` downgrades that to a warning so the media
        # still downloads; a genuine media error still exits non-zero because
        # yt-dlp sets its download return code on real errors.
        args += ["--ignore-errors"]
        sleep_subs = float(getattr(settings, "PV_DOWNLOAD_SLEEP_SUBTITLES", 0) or 0)
        if sleep_subs > 0:
            # Maintainer-documented workaround for the auto-sub 429: wait before
            # fetching the subtitles (fresh cookies are passed by ``_run``).
            args += ["--sleep-subtitles", str(sleep_subs)]
    ffmpeg = ffmpeg_path()
    if ffmpeg:
        args += ["--ffmpeg-location", ffmpeg]
    if is_youtube_url(url):
        extractor_arg = _youtube_extractor_arg(player_client)
        if extractor_arg:
            args += ["--extractor-args", extractor_arg]
        # bgutil PO-token provider plugin — the documented fix for YouTube's
        # "confirm you're not a bot" wall.  Only added when a provider (HTTP
        # server URL or script path) is actually configured; otherwise the
        # plugin reports "not configured" and nothing is passed.
        for pot_arg in plugins.pot_extractor_args():
            args += ["--extractor-args", pot_arg]
    args.append(url)
    return args


def _download_attempts(
    url: str,
    outtmpl: str,
    *,
    quality: str,
    subtitle_lang: Optional[str] = None,
    max_attempts: int = 6,
    max_height: Optional[int] = None,
) -> List[List[str]]:
    """Ordered yt-dlp argv attempts (first = best/default, then fallbacks).

    Cookies/JS-runtime/impersonation are added by ``_run`` for every attempt;
    here we vary the YouTube player client and, as a last resort, the format
    selector so a PO-token/bot block or an unavailable quality does not fail the
    whole download.
    """

    attempts: List[List[str]] = [
        download_command(
            url, outtmpl, quality=quality, subtitle_lang=subtitle_lang, max_height=max_height
        )
    ]
    if is_youtube_url(url):
        configured = [
            c.strip()
            for c in str(settings.PV_DOWNLOAD_PLAYER_CLIENTS or "").split(",")
            if c.strip()
        ]
        for client in configured:
            if client == "default":
                continue
            attempts.append(
                download_command(
                    url,
                    outtmpl,
                    quality=quality,
                    subtitle_lang=subtitle_lang,
                    player_client=client,
                    max_height=max_height,
                )
            )
        if str(quality or "best").strip().lower() != "audio":
            # Last resort: a progressive single-file fallback that still honours
            # the (compensated) requested resolution — exact height, then nearest
            # lower — instead of silently dropping to 480p.
            target = download_height(quality, max_height=max_height)
            fallback_height = target or int(max_height or settings.PV_DOWNLOAD_MAX_HEIGHT or 1080)
            attempts.append(
                download_command(
                    url,
                    outtmpl,
                    quality=quality,
                    subtitle_lang=subtitle_lang,
                    extra_format=(
                        f"b[height={fallback_height}]/"
                        f"b[height<={fallback_height}]"
                    ),
                )
            )
    # De-duplicate while keeping order.
    seen = set()
    unique: List[List[str]] = []
    for argv in attempts:
        key = " ".join(argv)
        if key in seen:
            continue
        seen.add(key)
        unique.append(argv)
    return unique[: max(1, int(max_attempts))]


_BOT_CHECK_MARKERS = (
    "sign in to confirm",
    "confirm you're not a bot",
    "confirm you’re not a bot",
    "confirm you are not a bot",
    "not a bot",
    "use --cookies",
    "use --cookies-from-browser",
    "login required",
    "please sign in",
    "sign in to continue",
    "you need to sign in",
    "account authentication",
    "cookies are needed",
    "this video is only available for registered users",
    "only available for registered users",
)
_FORBIDDEN_MARKERS = (
    "http error 403",
    "403 forbidden",
    "forbidden",
    "unable to download video data",
    "nsig extraction failed",
    "signature extraction failed",
    "missing a po token",
    "po token",
    "po_token",
    "the uploader has not made this video available",
)
_FORMAT_MARKERS = (
    "requested format is not available",
    "no video formats found",
    "no formats found",
    "requested format not available",
)
_GEO_MARKERS = (
    "not available in your country",
    "geo-restricted",
    "geo restricted",
    "not available from your location",
    "blocked in your country",
)
_AGE_MARKERS = (
    "age-restricted",
    "age restricted",
    "sign in to confirm your age",
    "inappropriate for some users",
)
_UNAVAILABLE_MARKERS = (
    "video unavailable",
    "this video is unavailable",
    "video has been removed",
    "removed by the uploader",
    "private video",
    "this video is private",
    "has been terminated",
    "no longer available",
    "not found",
    "404",
)
# yt-dlp issue #7271: the browser cookie DB is locked (browser running) or
# encrypted with Chrome's app-bound encryption, so the copy fails.
_COOKIE_COPY_MARKERS = (
    "could not copy chrome cookie database",
    "could not copy edge cookie database",
    "could not copy brave cookie database",
    "could not copy opera cookie database",
    "could not copy chromium cookie database",
    "could not copy vivaldi cookie database",
    "could not copy firefox cookie database",
    "could not copy the cookie database",
    "could not copy cookie database",
)
# yt-dlp issue #13831: YouTube rate-limits auto-*translated* subtitle requests
# with "HTTP Error 429: Too Many Requests".  A subtitle-only failure must never
# fail the media download.
_SUBTITLE_MARKERS = (
    "unable to download video subtitles",
    "unable to download subtitles",
    "unable to download automatic captions",
    "unable to download video automatic captions",
    "unable to download closed captions",
)


def _matches(text: str, markers: Tuple[str, ...]) -> bool:
    low = str(text or "").casefold()
    return any(marker in low for marker in markers)


def is_bot_check_error(text: Any) -> bool:
    return _matches(str(text or ""), _BOT_CHECK_MARKERS)


def is_forbidden_error(text: Any) -> bool:
    return _matches(str(text or ""), _FORBIDDEN_MARKERS)


def is_format_error(text: Any) -> bool:
    return _matches(str(text or ""), _FORMAT_MARKERS)


def is_cookie_copy_error(text: Any) -> bool:
    """True for yt-dlp's "Could not copy <browser> cookie database" (issue #7271)."""

    return _matches(str(text or ""), _COOKIE_COPY_MARKERS)


def is_subtitle_error(text: Any) -> bool:
    """True for a subtitle-only download failure (e.g. the auto-sub HTTP 429)."""

    return _matches(str(text or ""), _SUBTITLE_MARKERS)


def is_retryable_download_error(text: Any) -> bool:
    """Errors worth retrying with another player client / format."""

    return (
        is_bot_check_error(text)
        or is_forbidden_error(text)
        or is_format_error(text)
    )


def classify_ytdlp_error(text: Any) -> str:
    raw = str(text or "")
    # Age-restriction ("Sign in to confirm your age") also contains the word
    # "Sign in to confirm", so it must be classified before the bot check.
    if _matches(raw, _AGE_MARKERS):
        return "age_restricted"
    if is_cookie_copy_error(raw):
        return "cookie_copy"
    if is_bot_check_error(raw):
        return "bot_check"
    if is_forbidden_error(raw):
        return "forbidden"
    if is_format_error(raw):
        return "format_unavailable"
    if is_subtitle_error(raw):
        return "subtitle"
    if _matches(raw, _GEO_MARKERS):
        return "geo_restricted"
    if _matches(raw, _UNAVAILABLE_MARKERS):
        return "unavailable"
    return "download_failed"


def explain_download_error(text: Any) -> str:
    """Turn a raw yt-dlp error into an honest, actionable Persian message."""

    raw = str(text or "").strip()
    category = classify_ytdlp_error(raw)
    if category == "bot_check":
        auto = detect_cookie_browser()
        verified = plugins.managed_cookies_verified()
        pot_ok = plugins.pot_plugin_installed()
        pot_cfg = plugins.pot_provider_configured()
        server = plugins.pot_server_status()
        steps: List[str] = []
        if verified.get("logged_in"):
            steps.append("کوکی ذخیره‌شده مربوط به یک اکانت واردشده است ولی یوتیوب باز هم رد کرد؛ چند دقیقه بعد دوباره امتحان کن.")
        else:
            steps.append("۱) از داشبورد کارت «افزونه‌های دانلودر» دکمهٔ «ورود به یوتیوب» را بزن و یک‌بار در پنجرهٔ بازشده وارد اکانت یوتیوب شو تا کوکی‌های ورود ذخیره شوند (قطعی‌ترین راه).")
        if pot_ok and (pot_cfg or server.get("running")):
            steps.append("۲) provider توکن PO فعال است؛ مطمئن شو سرور در حال اجراست و طرف یوتیوب باز هم مقاومت می‌کند (توکن PO دیوار IP را نمی‌شکند، پس کوکی لازم است).")
        elif pot_ok and server.get("built"):
            steps.append("۲) افزونهٔ POT نصب و سرور محلی ساخته شده ولی اجرا نیست؛ در همان کارت دکمهٔ «روشن کردن سرور provider» را بزن.")
        elif pot_ok:
            steps.append("۲) افزونهٔ POT نصب است ولی provider تنظیم/اجرا نشده؛ در همان کارت دکمهٔ «نصب افزونهٔ POT» و سپس «روشن کردن سرور provider» را بزن یا آدرس/اسکریپت bgutil را وارد کن.")
        else:
            steps.append("۲) افزونهٔ POT را از همان کارت نصب کن (bgutil) تا توکن PO ساخته شود.")
        steps.append(
            "۳) یا یک فایل cookies.txt از مرورگرِ واردشده بساز و در کارت «کوکی یوتیوب» بچسبان"
            + (f" (مرورگر پیدا شد: {auto})." if auto else ".")
        )
        return "⚠️ یوتیوب برای این درخواست «ورود/تأیید ربات» را الزامی کرده است. کلاینت‌های جایگزین امتحان شد؛ برای حل کامل: " + " ".join(steps)
    if category == "forbidden":
        return (
            "⚠️ یوتیوب دسترسی را رد کرد (خطای ۴۰۳/توکن PO). با کلاینت‌ها و فرمت‌های "
            "جایگزین هم تلاش شد؛ اگر ادامه داشت کوکی مرورگر یا یک توکن PO را تنظیم کن."
        )
    if category == "cookie_copy":
        return (
            "⚠️ کوکی‌های مرورگر قفل بود و yt-dlp نتوانست پایگاه کوکی را کپی کند "
            "(خطای شناخته‌شدهٔ Chrome، yt-dlp issue #7271). این درخواست بدون "
            "کوکیِ زندهٔ مرورگر هم امتحان شد. راه‌های قطعی: ۱) همهٔ پنجره‌ها و "
            "پروسه‌های مرورگر را کامل ببند و دوباره امتحان کن؛ ۲) یک فایل "
            "cookies.txt (با افزونهٔ مرورگر) بساز و از داشبورد در کارت «کوکی» "
            "بچسبان؛ ۳) یا در مرورگر فایرفاکس به یوتیوب وارد شو."
        )
    if category == "format_unavailable":
        return (
            "⚠️ کیفیت درخواستی برای این ویدیو در دسترس نبود (حتی با فرمت جایگزین). "
            "کیفیت پایین‌تری انتخاب کن یا کوکی‌ها را تنظیم کن."
        )
    if category == "subtitle":
        return (
            "ℹ️ زیرنویس این ویدیو دانلود نشد (یوتیوب برای زیرنویس‌های خودکارِ ترجمه‌شده "
            "محدودیت ۴۲۹ می‌گذارد؛ yt-dlp issue #13831). خودِ ویدیو بدون مشکل دانلود "
            "می‌شود و ادامه می‌دهم؛ فقط متن زیرنویس برای کپشن هوشمند در دسترس نیست."
        )
    if category == "geo_restricted":
        return "⚠️ این محتوا در منطقه/کشور سرور در دسترس نیست (محدودیت جغرافیایی)."
    if category == "age_restricted":
        return "⚠️ این ویدیو محدودیت سنی دارد و بدون کوکی یک اکانت واردشده دانلود نمی‌شود."
    if category == "unavailable":
        return "⚠️ این پست در دسترس نیست (حذف‌شده، خصوصی یا محدود)."
    if _matches(raw, ("ffmpeg", "postprocessing", "merge")):
        return "⚠️ برای ادغام ویدیو و صدا به ffmpeg نیاز است که تنظیم نشده است."
    tail = raw[-280:]
    return f"⚠️ دانلود ناموفق بود: {tail}" if tail else "⚠️ دانلود ناموفق بود."


def _selected_height(folder: Path, source_id: Optional[str]) -> Optional[int]:
    """Return the real height yt-dlp selected for a download, from its info JSON.

    yt-dlp is invoked with ``--write-info-json``; the file records the chosen
    format under ``requested_downloads[0].height`` (falling back to the top-level
    ``height``).  This lets the caller verify the delivered resolution against the
    requested one instead of assuming it.
    """

    pats = [f"*{source_id}*.info.json"] if source_id else []
    pats.append("*.info.json")
    for pat in pats:
        try:
            files = sorted(folder.glob(pat), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            files = []
        for path in files:
            try:
                info = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            if not isinstance(info, dict):
                continue
            downloads = info.get("requested_downloads")
            if isinstance(downloads, list):
                for item in downloads:
                    if isinstance(item, dict):
                        height = _as_int(item.get("height"))
                        if height:
                            return height
            height = _as_int(info.get("height"))
            if height:
                return height
    return None


def _as_int(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _find_downloaded_file(folder: Path, source_id: Optional[str]) -> Optional[Path]:
    candidates = [
        p
        for p in folder.glob("*")
        if p.is_file() and p.suffix.lower() not in {".part", ".json", ".vtt", ".srt", ".ytdl"}
    ]
    if not candidates:
        return None
    if source_id:
        matching = [p for p in candidates if source_id in p.name]
        if matching:
            candidates = matching
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _read_subtitle_text(folder: Path, source_id: Optional[str], lang: str) -> str:
    """Best-effort: return a short subtitle transcript for the caption prompt."""

    pats = [f"*{lang}*.vtt", f"*{lang}*.srt", "*.vtt", "*.srt"]
    for pat in pats:
        try:
            files = sorted(folder.glob(pat), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            files = []
        for path in files:
            if source_id and source_id not in path.name and len(files) > 1:
                continue
            try:
                raw = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            lines = []
            for line in raw.splitlines():
                line = line.strip()
                if not line or "-->" in line or line.upper().startswith("WEBVTT"):
                    continue
                if re.match(r"^\d+$", line):
                    continue
                lines.append(line)
            text = " ".join(lines)
            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"\s+", " ", text).strip()
            if text:
                return text[:4000]
    return ""


async def download_item(
    entry: Dict[str, Any],
    *,
    quality: str,
    caption_lang: Optional[str] = None,
    request_id: str = "",
    max_height: Optional[int] = None,
    token: Optional[str] = None,
) -> Dict[str, Any]:
    """Download one entry to disk and return its metadata (no caption yet)."""

    ytdlp_ok = ytdlp_available()
    url = str(entry.get("url") or "").strip()
    if not url:
        return {"ok": False, "error": "missing_url", "message": "لینک این پست مشخص نیست."}
    custom_ok = bool(getattr(settings, "PV_DOWNLOAD_CUSTOM_EXTRACTOR", True)) and pv_custom.is_supported(url)
    if not ytdlp_ok and not custom_ok:
        return {"ok": False, "error": "yt_dlp_unavailable", "message": "ابزار yt-dlp نصب نیست."}
    key = str(token or "").strip()
    if key and key in _CANCELLED_TOKENS:
        return {"ok": False, "error": "cancelled", "message": "دانلود لغو شد."}
    root = _ensure_root()
    folder = root / (request_id or "tmp")
    folder.mkdir(parents=True, exist_ok=True)
    outtmpl = str(folder / "%(id)s.%(ext)s")
    subtitle_lang = caption_lang if caption_lang in {"fa", "en"} else None
    timeout = int(settings.PV_DOWNLOAD_TIMEOUT_SECONDS or 900)
    attempts = _download_attempts(
        url, outtmpl, quality=quality, subtitle_lang=subtitle_lang, max_height=max_height
    )
    code, out, err = 1, "", ""
    raw_text = ""
    for index, args in enumerate(attempts if ytdlp_ok else []):
        if key and key in _CANCELLED_TOKENS:
            return {"ok": False, "error": "cancelled", "message": "دانلود لغو شد."}
        code, out, err = await _run_with_cookie_fallback(
            args, timeout=timeout, sleep=True, token=key or None
        )
        if code == 0:
            raw_text = ""
            break
        raw_text = (err or out or "").strip()
        if raw_text == "cancelled" or (key and key in _CANCELLED_TOKENS):
            return {"ok": False, "error": "cancelled", "message": "دانلود لغو شد."}
        if is_subtitle_error(raw_text):
            # Subtitle-only failure (YouTube auto-sub 429); another player client
            # would not help, and the media itself is unaffected.
            break
        # Only bot-check/403/format failures are worth another player client.
        if not is_retryable_download_error(raw_text) and not is_rate_limit_error(raw_text):
            break
        if index + 1 < len(attempts):
            logger.info(
                "yt-dlp attempt %s/%s failed (%s); retrying with fallback",
                index + 1,
                len(attempts),
                classify_ytdlp_error(raw_text),
            )
    source_id = str(entry.get("id") or "") or None
    custom_path: Optional[Path] = None
    custom_height: Optional[int] = None
    custom_note = ""
    if (
        code != 0
        and custom_ok
        and (not ytdlp_ok or is_retryable_download_error(raw_text))
    ):
        # Hand-made dependency-light fallback: try a progressive (muxed) direct
        # URL without yt-dlp.  Honest: it only helps the subset of videos that
        # expose a progressive URL; a real bot wall still fails here.
        logger.info("yt-dlp failed (%s); trying the custom extractor fallback", classify_ytdlp_error(raw_text))
        custom_h = download_height(quality, max_height=max_height)
        custom = await pv_custom.try_download(
            url,
            folder,
            quality=str(custom_h) if custom_h else quality,
            max_height=custom_h or max_height,
            token=key or None,
        )
        if custom.get("ok") and custom.get("path"):
            custom_path = Path(str(custom["path"]))
            custom_height = _as_int(custom.get("height"))
            if custom.get("title") and not entry.get("title"):
                entry = {**entry, "title": custom.get("title")}
        else:
            custom_note = str(custom.get("message") or "").strip()
    if code != 0 and custom_path is None and is_subtitle_error(raw_text):
        # A subtitle-only failure must never fail the media download: the video
        # may already be on disk (yt-dlp issue #13831).  ``--ignore-errors`` in
        # ``download_command`` normally keeps the exit code 0 in this case, but
        # keep the guarantee even if yt-dlp's behaviour changes.
        present = _find_downloaded_file(folder, source_id)
        if present is not None:
            logger.info(
                "Subtitle download failed for %s but the media file is present; continuing.",
                url,
            )
            raw_text = ""
            code = 0
    if code != 0 and custom_path is None:
        if is_rate_limit_error(raw_text):
            # Keep the raw provider text so the rate-limit retry scheduler works.
            return {
                "ok": False,
                "error": "rate_limited",
                "message": raw_text[-400:],
                "raw_error": raw_text[-400:],
            }
        message = explain_download_error(raw_text)
        if custom_note:
            message = message + "\n" + custom_note
        return {
            "ok": False,
            "error": classify_ytdlp_error(raw_text),
            "message": message,
            "raw_error": raw_text[-400:],
        }
    path = custom_path or _find_downloaded_file(folder, source_id)
    if path is None:
        return {"ok": False, "error": "file_missing", "message": "فایل دانلودشده روی دیسک پیدا نشد."}
    size = path.stat().st_size
    max_bytes = int(settings.PV_DOWNLOAD_MAX_MB or 2048) * 1024 * 1024
    if size > max_bytes:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return {
            "ok": False,
            "error": "too_large",
            "message": f"حجم فایل ({size // (1024*1024)} مگابایت) از سقف مجاز بیشتر است.",
        }
    mime = _guess_mime(path.suffix.lower())
    actual_height = custom_height or _selected_height(folder, source_id)
    subtitle_text = _read_subtitle_text(folder, source_id, caption_lang or "") if caption_lang in {"fa", "en"} else ""
    return {
        "ok": True,
        "path": str(path),
        "file_name": path.name,
        "mime": mime,
        "size": size,
        "title": str(entry.get("title") or path.stem)[:300],
        "duration": entry.get("duration"),
        "is_short": bool(entry.get("is_short")),
        "height": actual_height,
        "subtitle_text": subtitle_text,
    }


def _guess_mime(suffix: str) -> str:
    return {
        ".mp4": "video/mp4",
        ".mkv": "video/x-matroska",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".opus": "audio/ogg",
        ".ogg": "audio/ogg",
        ".wav": "audio/wav",
    }.get(suffix, "application/octet-stream")


# ---------------------------------------------------------------------------
# Splitting large files into parts (Eitaa single-file upload limit)
# ---------------------------------------------------------------------------

# ffmpeg ``-segment_format`` per source suffix (video containers + audio).
_PART_CONTAINER = {
    ".mp4": "mp4",
    ".m4v": "mp4",
    ".mov": "mp4",
    ".mkv": "matroska",
    ".webm": "webm",
    ".mp3": "mp3",
    ".m4a": "mp4",
    ".aac": "adts",
    ".ogg": "ogg",
    ".opus": "ogg",
    ".wav": "wav",
}


def part_cap_bytes(*, max_mb: Optional[float] = None) -> int:
    """The single-part byte cap (Eitaa rejects a file/video above ~20 MB)."""

    value = max_mb if max_mb is not None else (settings.PV_DOWNLOAD_PART_MAX_MB or 20)
    return max(1, int(float(value) * 1024 * 1024))


def needs_split(size: Any, *, max_mb: Optional[float] = None) -> bool:
    try:
        size_int = int(size or 0)
    except (TypeError, ValueError):
        size_int = 0
    return size_int > part_cap_bytes(max_mb=max_mb)


def compute_segment_seconds(
    duration: Optional[float],
    size: Any,
    *,
    part_mode: str = "auto",
    part_minutes: Optional[float] = None,
    part_mb: Optional[float] = None,
    max_mb: Optional[float] = None,
) -> Optional[float]:
    """Choose an ffmpeg segment length so every part stays under the cap.

    The Eitaa cap is always enforced: a requested minute/MB size that would make
    a part bigger than ``max_mb`` is reduced (8% safety margin for keyframe
    alignment).  Returns ``None`` when the duration is unknown.
    """

    try:
        size_int = max(1, int(size))
    except (TypeError, ValueError):
        return None
    cap_mb = max(0.001, float(max_mb if max_mb is not None else (settings.PV_DOWNLOAD_PART_MAX_MB or 20)))
    n_for_cap = max(1, int(math.ceil(size_int / (cap_mb * 1024 * 1024 * 0.92))))
    seg: Optional[float] = None
    if duration and duration > 0:
        seg = float(duration) / n_for_cap
    mode = str(part_mode or "auto").strip().lower()
    if mode == "minutes" and part_minutes:
        try:
            minutes = float(part_minutes)
        except (TypeError, ValueError):
            minutes = 0.0
        if minutes > 0:
            requested = minutes * 60.0
            seg = requested if seg is None else min(seg, requested)
    elif mode == "mb" and part_mb:
        try:
            mb = float(part_mb)
        except (TypeError, ValueError):
            mb = 0.0
        if mb > 0 and duration and duration > 0:
            requested = float(duration) / max(1, int(math.ceil(size_int / (mb * 1024 * 1024))))
            seg = requested if seg is None else min(seg, requested)
    if seg is None:
        return None
    return max(1.0, seg)


# ---------------------------------------------------------------------------
# Aspect-ratio conversion for shorts (Section 3)
# ---------------------------------------------------------------------------
# A Short is vertical (9:16); some users want the delivered clip re-framed to a
# square or a landscape ratio.  This is a real ffmpeg crop (centred) + a
# scale-to-even re-encode, applied to the downloaded file *before* the size
# split.  ``original`` means no change (the default, so nothing is re-encoded).
RATIO_OPTIONS: List[Tuple[str, str]] = [
    ("original", "🎬 نسبت اصلی (بدون تغییر)"),
    ("9:16", "📱 عمودی ۹:۱۶"),
    ("1:1", "⬛ مربع ۱:۱"),
    ("16:9", "🖥 افقی ۱۶:۹"),
]
RATIO_KEYS = [key for key, _ in RATIO_OPTIONS]
_RATIO_VALUE = {"9:16": 9 / 16, "1:1": 1.0, "16:9": 16 / 9}


async def apply_ratio(src: str, ratio: str) -> Dict[str, Any]:
    """Re-frame a downloaded video to ``ratio`` (centred crop) via ffmpeg.

    ``original``/empty returns the source unchanged.  Returns
    ``{"ok": True, "path": ..., "file_name": ..., "size": ...}`` on success or
    ``{"ok": False, "error": ...}``; a failure never breaks the download (the
    caller keeps the original file).
    """

    key = str(ratio or "original").strip()
    if key in ("", "original"):
        return {"ok": True, "path": src, "unchanged": True}
    value = _RATIO_VALUE.get(key)
    if not value:
        return {"ok": False, "error": "invalid_ratio", "message": "نسبت نامعتبر است."}
    source = Path(str(src or ""))
    if not source.exists():
        return {"ok": False, "error": "missing_file", "message": "فایل مبدأ پیدا نشد."}
    if not ffmpeg_available():
        return {"ok": False, "error": "ffmpeg_unavailable", "message": "ffmpeg در دسترس نیست."}
    out_path = source.with_name(f"{source.stem}-{key.replace(':', 'x')}{source.suffix}")
    vf = (
        f"crop=w='min(iw,ih*{value:.6f})':h='min(ih,iw/{value:.6f})',"
        "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    )
    code, _out, err = await _run_ffmpeg(
        [
            "-y", "-i", str(source),
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "copy",
            str(out_path),
        ],
        timeout=900,
    )
    if code != 0 or not out_path.exists() or out_path.stat().st_size <= 0:
        try:
            if out_path.exists():
                out_path.unlink()
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": False,
            "error": "ratio_failed",
            "message": (err or "تبدیل نسبت ویدیو ناموفق بود.")[-300:],
        }
    return {
        "ok": True,
        "path": str(out_path),
        "file_name": out_path.name,
        "size": out_path.stat().st_size,
        "ratio": key,
    }


async def _run_ffmpeg(args: List[str], *, timeout: int) -> Tuple[int, str, str]:
    exe = ffmpeg_path()
    if not exe:
        return 1, "", "ffmpeg در دسترس نیست."
    try:
        proc = await asyncio.create_subprocess_exec(
            exe,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except Exception as exc:  # pragma: no cover - spawn guard
        return 1, "", f"اجرای ffmpeg ناموفق بود: {exc}"
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=max(10, int(timeout)))
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        return 1, "", "زمان تقسیم فایل به پایان رسید."
    return (
        int(proc.returncode or 0),
        (out or b"").decode("utf-8", "replace"),
        (err or b"").decode("utf-8", "replace"),
    )


def _part_dir(src: Path) -> Path:
    folder = src.parent / f"{src.stem}_parts"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _list_parts(folder: Path, suffix: str) -> List[Path]:
    try:
        files = [p for p in folder.glob(f"*{suffix}") if p.is_file() and p.stat().st_size > 0]
    except OSError:
        return []
    files.sort(key=lambda p: p.name)
    return files


async def _reencode_to_fit(src: Path, out_path: Path, *, cap_bytes: int, seconds: float) -> bool:
    """Re-encode a too-big copied segment so it fits under the cap (fallback)."""

    seconds = max(1.0, float(seconds))
    total_kbps = (cap_bytes * 8.0) / seconds / 1000.0
    video_kbps = max(150, int(total_kbps * 0.85) - 128)
    args = [
        "-hide_banner", "-y", "-i", str(src),
        "-c:v", "libx264", "-preset", "veryfast",
        "-b:v", f"{video_kbps}k", "-maxrate", f"{video_kbps}k", "-bufsize", f"{video_kbps * 2}k",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        str(out_path),
    ]
    code, _out, _err = await _run_ffmpeg(args, timeout=int(settings.PV_DOWNLOAD_TIMEOUT_SECONDS or 900))
    try:
        return code == 0 and out_path.is_file() and out_path.stat().st_size > 0
    except OSError:
        return False


async def split_media(
    path: str,
    *,
    duration: Optional[float] = None,
    part_mode: str = "auto",
    part_minutes: Optional[float] = None,
    part_mb: Optional[float] = None,
    max_mb: Optional[float] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """Split a large file into parts each at or under the Eitaa upload cap.

    Returns ``{"ok": True, "parts": [paths], "split": bool, "mode": ...}`` or an
    honest ``{"ok": False, "error": ..., "message": ...}``.  A lossless
    ``-c copy`` segment is tried first; only a part that still exceeds the cap
    is re-encoded.  A file already under the cap is returned unchanged **unless**
    ``force`` is set — then (the user explicitly chose a part size) it is divided
    into the requested part sizes even below the cap (e.g. ~1 MB short parts).
    """

    src = Path(str(path or ""))
    if not src.is_file():
        return {"ok": False, "error": "file_missing", "message": "فایل برای تقسیم پیدا نشد."}
    cap_bytes = part_cap_bytes(max_mb=max_mb)
    try:
        size = src.stat().st_size
    except OSError:
        return {"ok": False, "error": "file_missing", "message": "فایل برای تقسیم پیدا نشد."}
    if size <= cap_bytes and not force:
        return {"ok": True, "parts": [str(src)], "split": False, "mode": part_mode}
    if not ffmpeg_available():
        return {
            "ok": False,
            "error": "ffmpeg_unavailable",
            "message": "برای تقسیم فایل بزرگ، ffmpeg لازم است که در دسترس نیست.",
        }
    dur = float(duration) if (duration and float(duration) > 0) else probe_duration(str(src))
    seg = compute_segment_seconds(
        dur, size, part_mode=part_mode, part_minutes=part_minutes, part_mb=part_mb, max_mb=max_mb
    )
    if not seg:
        return {"ok": False, "error": "duration_unknown", "message": "مدت فایل مشخص نشد؛ تقسیم ممکن نیست."}
    # A forced split of a file that already fits in a single part is a no-op.
    if size <= cap_bytes and dur and seg >= dur - 0.5:
        return {"ok": True, "parts": [str(src)], "split": False, "mode": part_mode}
    suffix = src.suffix.lower() or ".mp4"
    container = _PART_CONTAINER.get(suffix, "mp4")
    out_dir = _part_dir(src)
    pattern = str(out_dir / f"part_%03d{suffix}")
    args = [
        "-hide_banner", "-y", "-i", str(src),
        "-c", "copy", "-map", "0",
        "-f", "segment", "-segment_time", f"{seg:.3f}",
        "-reset_timestamps", "1", "-segment_format", container,
        pattern,
    ]
    code, out, err = await _run_ffmpeg(args, timeout=int(settings.PV_DOWNLOAD_TIMEOUT_SECONDS or 900))
    parts = _list_parts(out_dir, suffix)
    if code != 0 or not parts:
        return {
            "ok": False,
            "error": "split_failed",
            "message": (err or out or "تقسیم فایل ناموفق بود.")[-400:],
        }
    final: List[str] = []
    for index, part in enumerate(parts, start=1):
        try:
            part_size = part.stat().st_size
        except OSError:
            continue
        if part_size > cap_bytes:
            fixed = out_dir / f"fixed_{index:03d}.mp4"
            if await _reencode_to_fit(part, fixed, cap_bytes=cap_bytes, seconds=seg):
                final.append(str(fixed))
                continue
        final.append(str(part))
    if not final:
        return {"ok": False, "error": "split_failed", "message": "هیچ پارت سالمی ساخته نشد."}
    return {"ok": True, "parts": final, "split": True, "mode": part_mode}


# ---------------------------------------------------------------------------
# Caption generation (local Gemma 4)
# ---------------------------------------------------------------------------


async def generate_caption(
    engine: Any,
    *,
    title: str,
    subtitle_text: str = "",
    language: str = "fa",
    kind: str = "video",
    length: str = "long",
) -> str:
    """Produce a caption for a downloaded post (honest on failure).

    ``length`` is the user's choice: ``short`` -> a very brief one-liner,
    ``long`` (default) -> a richer couple of sentences with emojis.
    """

    if language == "off" or not getattr(engine, "enabled", False):
        return ""
    lang_label = {"fa": "فارسی", "en": "English", "orig": "زبان اصلی محتوا"}.get(language, "فارسی")
    if str(length).strip().lower() == "short":
        length_rule = "کپشن باید بسیار کوتاه و موجز باشد: فقط یک جمله و حداکثر یک یا دو ایموجی."
    else:
        length_rule = "کپشن باید دو جملهٔ جذاب باشد و چند ایموجی مرتبط داشته باشد (مثلاً 🎬🔥✨🎯)."
    prompt = (
        f"یک کپشن جذاب و طبیعی به {lang_label} برای این پست "
        f"({'ویدیوی کوتاه (شورت)' if kind == 'short' else 'ویدیو'}) بنویس. "
        f"{length_rule} "
        "فقط متن کپشن را بنویس، بدون گیومه و بدون توضیح اضافه.\n\n"
        f"عنوان: {str(title or '')[:300]}"
    )
    if subtitle_text:
        prompt += f"\n\nمتن گفتار/زیرنویس (برای درک محتوا):\n{subtitle_text[:2500]}"
    try:
        reply = await engine.chat(
            [
                {"role": "system", "content": "تو کپشن‌نویس حرفه‌ای شبکه‌های اجتماعی هستی."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.5,
            max_tokens=200,
        )
    except Exception as exc:  # pragma: no cover - provider guard
        logger.warning("Caption generation failed: %s", exc)
        return ""
    if getattr(engine, "last_chat_failed", False):
        # The engine could not be reached: never put its error text in the
        # caption.  Degrade gracefully to a caption-less post.
        logger.warning("Caption generation unavailable; sending without a caption")
        return ""
    value = " ".join(str(reply or "").split()).strip().strip("\"'«»“”")
    limit = max(10, int(settings.PRIVATE_CHAT_MAX_CAPTION_CHARS or 1000))
    return value[:limit].strip()


def compose_caption(caption: str, tag: str, gap: int = 2) -> str:
    """Return the final caption with the user's tag placed under it.

    The tag is a free-text panel (hashtags/mentions/signature) the user asked
    to add below the caption; an empty tag leaves the caption unchanged.
    ``gap`` is the number of line breaks the user chose between the caption and
    the tag (2 = one blank line, the default).
    """

    return _join_with_gap(caption, tag, gap)


def _join_with_gap(base: str, extra: str, gap: int = 2) -> str:
    """Join two blocks with the user-chosen number of line breaks before the tag."""

    base = str(base or "").strip()
    extra = str(extra or "").strip()
    if not extra:
        return base
    if not base:
        return extra
    try:
        breaks = max(1, min(8, int(gap)))
    except (TypeError, ValueError):
        breaks = 2
    return f"{base}{chr(10) * breaks}{extra}"


# ---------------------------------------------------------------------------
# Rate-limit detection / retry scheduling
# ---------------------------------------------------------------------------

_ACTIVE_ITEM_STATUSES = ("pending", "downloading", "retrying")

# Markers that mean "try again later" rather than "permanent failure".  They
# cover yt-dlp/HTTP 429 ("Too Many Requests"), keyed providers and Eitaa/MTProto
# FLOOD_WAIT_X signals.
_RATE_LIMIT_MARKERS = (
    "too many request",
    "too many requests",
    "429",
    "rate limit",
    "ratelimit",
    "rate-limit",
    "flood_wait",
    "flood wait",
    "floodwait",
    "flood",
    "محدودیت درخواست",
    "درخواست زیاد",
    "تلاش زیاد",
    "کد ۴۲۹",
)


def is_rate_limit_error(text: Any) -> bool:
    low = str(text or "").casefold()
    if not low:
        return False
    return any(marker in low for marker in _RATE_LIMIT_MARKERS)


def retry_delay_seconds(error_text: str = "") -> int:
    """Seconds to wait before retrying after a provider rate limit.

    Prefers an explicit ``FLOOD_WAIT_X`` value when present, otherwise the
    configured default (5 minutes).
    """

    default = int(settings.PV_DOWNLOAD_RATE_LIMIT_RETRY_SECONDS or 300)
    match = re.search(r"flood_wait[_ ]?(\d+)", str(error_text or ""), re.IGNORECASE)
    if match:
        try:
            return max(30, min(int(match.group(1)), 3600))
        except ValueError:
            pass
    return max(30, default)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except Exception:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _fmt_duration(seconds: Any) -> str:
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    minutes, sec = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{sec:02d}"
    return f"{minutes}:{sec:02d}"


def _item_detail(item: PvDownloadItem) -> Dict[str, Any]:
    return dict(item.result_detail or {}) if isinstance(item.result_detail, dict) else {}


def _retry_due(item: PvDownloadItem) -> bool:
    detail = _item_detail(item)
    after = _parse_iso(detail.get("retry_after"))
    if after is None:
        return True
    return _now() >= after


def _schedule_retry(item: PvDownloadItem, error_text: Any, *, resend: bool = False) -> bool:
    """Mark a rate-limited item for a later retry (bounded). Returns True if scheduled."""

    if not is_rate_limit_error(error_text):
        return False
    detail = _item_detail(item)
    count = int(detail.get("retry_count") or 0)
    if count >= int(settings.PV_DOWNLOAD_MAX_RETRIES or 6):
        return False
    detail["retry_count"] = count + 1
    detail["retry_after"] = (
        _now() + timedelta(seconds=retry_delay_seconds(str(error_text or "")))
    ).isoformat()
    detail["last_rate_limit_error"] = str(error_text or "")[:300]
    if resend:
        # The file already exists on disk; the retry only needs to re-send it.
        detail["need_resend"] = True
    item.result_detail = detail
    item.status = "retrying"
    item.error = str(error_text or "")[:300]
    return True


def _retry_notice(item: PvDownloadItem) -> str:
    detail = _item_detail(item)
    after = _parse_iso(detail.get("retry_after"))
    seconds = 0
    if after is not None:
        seconds = max(0, int((after - _now()).total_seconds()))
    minutes = max(1, round(seconds / 60)) if seconds else max(
        1, round(int(settings.PV_DOWNLOAD_RATE_LIMIT_RETRY_SECONDS or 300) / 60)
    )
    return (
        f"⏳ برای «{item.title or item.source_url or 'پست'}» خطای «Too Many Requests» "
        f"(محدودیت درخواست) دریافت شد. حدود {minutes} دقیقه دیگر خودم دوباره درخواست "
        "دانلود را میفرستم؛ لطفاً صبر کنید. به‌محض رفع محدودیت، فایل برای شما ارسال می‌شود."
    )


async def _finalize_request(db: AsyncSession, request: PvDownloadRequest) -> None:
    items = (
        await db.execute(
            select(PvDownloadItem).where(PvDownloadItem.request_id == request.id)
        )
    ).scalars().all()
    request.total_items = len(items)
    request.done_items = sum(1 for i in items if i.status in {"queued", "sent"})
    request.failed_items = sum(1 for i in items if i.status == "failed")
    active = [i for i in items if i.status in _ACTIVE_ITEM_STATUSES]
    cancelled = sum(1 for i in items if i.status == "cancelled")
    if not items:
        request.status = "failed"
        request.error = request.error or "هیچ پستی برای دانلود انتخاب نشد."
    elif active:
        # Still downloading, or waiting out a rate-limit retry window.
        request.status = "downloading"
    elif request.status == "cancelled":
        # A whole-request cancel (or every remaining item cancelled) stays
        # cancelled even when some items were already sent.
        request.status = "cancelled"
    elif cancelled and cancelled == len(items):
        request.status = "cancelled"
    elif request.failed_items == len(items):
        request.status = "failed"
    else:
        request.status = "queued"
    # Surface the main failure reason at the request level so the dashboard
    # shows *why* a post failed (the user's "write the main reason" request).
    if request.failed_items and request.status in {"failed", "queued"}:
        failed_items = [i for i in items if i.status == "failed"]
        main_reason = next(
            (str(i.error).strip() for i in failed_items if i.error), ""
        ) or "دانلود یک یا چند پست ناموفق بود."
        request.error = main_reason[:300]
    elif request.status == "queued" and not request.failed_items:
        request.error = None



async def _item_is_cancelled(db: AsyncSession, item: PvDownloadItem) -> bool:
    """Re-read only the item's status and report whether it was cancelled.

    Only the ``status`` column is refreshed so pending in-memory fields (path,
    caption, …) that have not been committed yet are never discarded.
    """

    try:
        await db.refresh(item, attribute_names=["status"])
    except Exception:  # pragma: no cover - detached/row guard
        return False
    return str(item.status or "") == "cancelled"


def _item_outbox_ids(item: PvDownloadItem) -> List[str]:
    """All bridge outbox ids queued for this item (single file + parts)."""

    ids: List[str] = []
    if item.outbox_item_id:
        ids.append(str(item.outbox_item_id))
    detail = _item_detail(item)
    parts = detail.get("parts") if isinstance(detail.get("parts"), list) else None
    if parts:
        for part in parts:
            if isinstance(part, dict) and part.get("outbox_id"):
                ids.append(str(part["outbox_id"]))
    return ids


def _remove_outbox_ids(ids: List[str]) -> int:
    """Remove not-yet-sent outbox files for these ids. Returns removed count."""

    wanted = {str(i) for i in (ids or []) if i}
    if not wanted:
        return 0
    removed = 0
    try:
        for entry in bridge_service.read_outbox_items():
            if str(entry.get("id") or "") in wanted:
                bridge_service.remove_outbox_item(entry)
                removed += 1
    except Exception as exc:  # pragma: no cover - filesystem guard
        logger.debug("Outbox cancel cleanup failed: %s", exc)
    return removed


async def cancel_download_item(
    db: AsyncSession, item: PvDownloadItem, *, reason: str = "لغو شد."
) -> Dict[str, Any]:
    """Stop one downloaded/queued item mid-flight (from the chat or dashboard).

    Removes any not-yet-sent bridge outbox files, kills the in-flight yt-dlp
    process when this item is the one currently downloading, and marks the item
    ``cancelled``.  An already-``sent``/``failed``/``cancelled`` item is left
    untouched (nothing to stop).  Delivery is never faked: a cancelled item is
    reported as cancelled, never sent.
    """

    current = str(item.status or "")
    if current in _TERMINAL_ITEM_STATUSES:
        return {
            "ok": False,
            "status": current,
            "message": "این مورد قبلاً تمام شده یا لغو شده است.",
        }
    was_downloading = current == "downloading"
    removed = _remove_outbox_ids(_item_outbox_ids(item))
    item.status = "cancelled"
    item.error = str(reason or "لغو شد.")[:300]
    item.outbox_item_id = None
    detail = _item_detail(item)
    detail["cancelled_at"] = _now().isoformat()
    detail["cancel_removed_outbox"] = removed
    detail["need_resend"] = False
    item.result_detail = detail
    if was_downloading:
        request_cancel_token(item.request_id)
    await db.flush()
    request = await db.get(PvDownloadRequest, item.request_id)
    if request is not None:
        # If the cancelled post was the lead, the next post may now start, so
        # the send chain never stalls on a cancelled post.
        await _advance_send_chain(db, request)
        await _finalize_request(db, request)
        await db.flush()
    return {
        "ok": True,
        "status": "cancelled",
        "removed_outbox": removed,
        "was_downloading": was_downloading,
    }


async def cancel_download_request(
    db: AsyncSession, request: PvDownloadRequest, *, reason: str = "لغو شد."
) -> Dict[str, Any]:
    """Stop every still-active item of a request and cancel the request."""

    request_cancel_token(request.id)
    items = (
        await db.execute(
            select(PvDownloadItem).where(PvDownloadItem.request_id == request.id)
        )
    ).scalars().all()
    cancelled = 0
    for item in items:
        if str(item.status or "") in _TERMINAL_ITEM_STATUSES:
            continue
        removed = _remove_outbox_ids(_item_outbox_ids(item))
        item.status = "cancelled"
        item.error = str(reason or "لغو شد.")[:300]
        item.outbox_item_id = None
        detail = _item_detail(item)
        detail["cancelled_at"] = _now().isoformat()
        detail["cancel_removed_outbox"] = removed
        detail["need_resend"] = False
        item.result_detail = detail
        cancelled += 1
    request.status = "cancelled"
    request.error = str(reason or "لغو شد.")[:300]
    await db.flush()
    return {"ok": True, "status": "cancelled", "cancelled_items": cancelled}


def _requeue_item(item: PvDownloadItem, *, note: str = "") -> None:
    """Reset a failed item so the worker really downloads/sends it again.

    ``sent`` and ``cancelled`` are final and must never be re-opened; only a
    ``failed`` item reaches here.  Retry counters are cleared so a fresh bounded
    rate-limit window can start over.
    """

    item.status = "pending"
    item.error = None
    item.outbox_item_id = None
    detail = _item_detail(item)
    detail["retried_at"] = _now().isoformat()
    detail["need_resend"] = False
    detail["retry_count"] = 0
    detail.pop("retry_after", None)
    if note:
        detail["retry_note"] = str(note)[:200]
    item.result_detail = detail


async def retry_download_item(
    db: AsyncSession, item: PvDownloadItem, *, reason: str = ""
) -> Dict[str, Any]:
    """Re-open one failed item so the worker downloads it again (never faked)."""

    current = str(item.status or "")
    if current != "failed":
        return {
            "ok": False,
            "status": current,
            "message": "فقط موارد «ناموفق» را می‌توان دوباره به صف فرستاد.",
        }
    _requeue_item(item, note=reason)
    request = await db.get(PvDownloadRequest, item.request_id)
    if request is not None:
        request.status = "downloading"
        request.error = None
    await db.flush()
    return {"ok": True, "status": "pending"}


async def retry_download_request(
    db: AsyncSession, request: PvDownloadRequest, *, reason: str = ""
) -> Dict[str, Any]:
    """Re-open every failed item of a request so the worker downloads them again."""

    items = (
        await db.execute(
            select(PvDownloadItem).where(PvDownloadItem.request_id == request.id)
        )
    ).scalars().all()
    requeued = 0
    for item in items:
        if str(item.status or "") == "failed":
            _requeue_item(item, note=reason)
            requeued += 1
    if requeued:
        request.status = "downloading"
        request.error = None
        await db.flush()
    return {
        "ok": bool(requeued),
        "requeued": requeued,
        "message": (
            f"{requeued} مورد ناموفق دوباره به صف دانلود برگشت."
            if requeued
            else "مورد ناموفقی برای تلاش دوباره در این درخواست نیست."
        ),
    }


def _request_destination(request: PvDownloadRequest) -> Optional[Dict[str, Any]]:
    """Return the chosen group/channel destination for this request, if any."""

    entries = request.entries if isinstance(request.entries, dict) else {}
    dest = entries.get("destination")
    if isinstance(dest, dict) and str(dest.get("peer_id") or "").strip():
        return dest
    return None


def _queue_header(item: PvDownloadItem, destination: Optional[Dict[str, Any]]) -> None:
    """Send the short "link + title" header to the delivery target (best effort)."""

    header_text = _item_header(item)
    try:
        if destination:
            bridge_service.enqueue_target_send(int(destination["peer_id"]), header_text)
        else:
            bridge_service.enqueue_private_text(int(item.peer_id), header_text)
    except Exception as exc:  # pragma: no cover - queue guard
        logger.debug("Header enqueue failed: %s", exc)


def _queue_file(
    item: PvDownloadItem,
    caption: str,
    destination: Optional[Dict[str, Any]],
    *,
    path: Optional[str] = None,
    name: Optional[str] = None,
    mime: Optional[str] = None,
) -> Dict[str, Any]:
    media_path = path or item.file_path or ""
    filename = name or item.file_name or ""
    mime_type = mime or item.mime_type or "application/octet-stream"
    if destination:
        return bridge_service.enqueue_target_file(
            target_peer_id=int(destination["peer_id"]),
            media_path=media_path,
            caption=caption,
            filename=filename,
            mime=mime_type,
            download_item_id=item.id,
        )
    return bridge_service.enqueue_private_file(
        item.user_id,
        item.peer_id,
        media_path=media_path,
        caption=caption,
        filename=filename,
        mime=mime_type,
        download_item_id=item.id,
    )


def _part_caption(
    base_caption: str,
    index: int,
    total: int,
    tag: str = "",
    gap: int = 2,
    part_gap: Optional[int] = None,
) -> str:
    """Build a file caption in order: base caption, then «پارت i از N», then tag.

    The user's tag always stays last; the «پارت» note sits between the caption
    and the tag so a split post reads caption → part → tag.  ``gap`` sets the
    number of line breaks before the tag (the user's chosen spacing).

    ``part_gap`` (also a number of line breaks) is the spacing the user chose
    **around the part note** — between the caption and the note, and between the
    note and the tag (a single value keeps the note evenly separated from both).
    When it is ``None`` the tag gap ``gap`` is reused, which keeps the historic
    ``\\n\\n`` behaviour.
    """

    head = str(base_caption or "").strip()
    if total > 1:
        sep = part_gap if part_gap is not None else gap
        sep = max(1, int(sep))
        note = f"📦 پارت {index} از {total}"
        head = f"{head}{chr(10) * sep}{note}" if head else note
        return _join_with_gap(head, tag, sep)
    return _join_with_gap(head, tag, gap)


def _part_records(
    parts: List[Dict[str, Any]],
    base_caption: str,
    tag: str = "",
    gap: int = 2,
    part_gap: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Build a per-part record list (caption in order); queue nothing yet."""

    total = max(len(parts), max((int(p.get("total") or 0) for p in parts), default=0))
    records: List[Dict[str, Any]] = []
    for position, part in enumerate(parts, start=1):
        index = int(part.get("index") or position)
        part_total = int(part.get("total") or total or len(parts))
        stored_caption = str(part.get("caption") or "").strip()
        caption = stored_caption or _part_caption(
            base_caption, index, part_total, tag, gap, part_gap
        )
        records.append(
            {
                "index": index,
                "total": part_total,
                "path": part.get("path"),
                "name": part.get("name"),
                "mime": part.get("mime"),
                "caption": caption,
                "ok": bool(part.get("ok")),
                "queued": False,
                "outbox_id": None,
                "error": None,
            }
        )
    return records


def _queue_one_part(
    item: PvDownloadItem,
    destination: Optional[Dict[str, Any]],
    part: Dict[str, Any],
) -> Dict[str, Any]:
    """Queue a single part record (its caption/path are already resolved)."""

    return _queue_file(
        item,
        str(part.get("caption") or ""),
        destination,
        path=part.get("path"),
        name=part.get("name"),
        mime=part.get("mime"),
    )


def _queue_next_pending_part(
    item: PvDownloadItem,
    destination: Optional[Dict[str, Any]],
    parts: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Queue the first not-yet-confirmed, not-yet-queued part. Returns it.

    This is the heart of chained part sending: exactly one part is queued at a
    time, and the next part is queued only after the previous one is confirmed
    by a real bridge result (see ``reconcile_download_items``).
    """

    for part in parts:
        if not isinstance(part, dict) or part.get("ok") or part.get("outbox_id"):
            continue
        queued = _queue_one_part(item, destination, part)
        part["queued"] = bool(queued.get("queued"))
        part["outbox_id"] = str(queued.get("id")) if queued.get("id") else None
        part["error"] = queued.get("error")
        return part
    return None


def _queue_parts(
    item: PvDownloadItem,
    destination: Optional[Dict[str, Any]],
    parts: List[Dict[str, Any]],
    base_caption: str,
    tag: str = "",
    gap: int = 2,
    part_gap: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Build per-part records and queue **only the first** part now.

    ``parts`` entries carry ``path``/``name``/``mime`` and optional ``index`` /
    ``total`` (kept when re-sending only some parts).  Each part gets its own
    outbox item so the bridge uploads them as separate file messages, and the
    caption is built in order (caption → «پارت i از N» → tag); if a part already
    carries a caption (a re-send) that exact caption is reused.

    Chained sending: only the lowest-index not-yet-confirmed part is written to
    the bridge outbox here.  The next part is queued later, once the previous one
    is confirmed sent with a real ``ok=true`` result, so part N+1 is never
    uploaded before part N is delivered.
    """

    records = _part_records(parts, base_caption, tag, gap, part_gap)
    _queue_next_pending_part(item, destination, records)
    return records


# The sequential send chain is serialised with one process-wide lock so two
# concurrent drivers (the worker loop's reconcile and a dashboard overview) can
# never both confirm the same part/post and queue the next one twice.
_SEND_CHAIN_LOCK = asyncio.Lock()


def _lead_item_of(items: List[PvDownloadItem]) -> Optional[PvDownloadItem]:
    """The first item (by position) that has not reached a terminal state.

    Sequential sending: only this item may upload; every later post (and part)
    waits until it is really sent — or ended (failed/cancelled).
    """

    for item in items:
        if str(item.status or "") not in _TERMINAL_ITEM_STATUSES:
            return item
    return None


def _queue_lead_records(
    item: PvDownloadItem,
    destination: Optional[Dict[str, Any]],
    records: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Queue the lead item's first not-confirmed part (a fresh queue attempt).

    A retrying item's stale outbox ids are cleared first: those outbox items
    already failed (they carry a real result), so the same on-disk file/part is
    queued again instead of being skipped.
    """

    for record in records:
        if not isinstance(record, dict) or record.get("ok"):
            continue
        record["outbox_id"] = None
        record["queued"] = False
    return _queue_next_pending_part(item, destination, records)


async def _advance_send_chain_inner(
    db: AsyncSession, request: PvDownloadRequest
) -> bool:
    """Queue the leading post's first part (sequential sending; lock held).

    Returns True when the lead post's first part/file was written to the bridge
    outbox.  The lead is the first post (by position) that has not reached a
    terminal state; everything after it keeps waiting until it is really sent.
    """

    items = (
        await db.execute(
            select(PvDownloadItem)
            .where(PvDownloadItem.request_id == request.id)
            .order_by(PvDownloadItem.position.asc())
        )
    ).scalars().all()
    lead = _lead_item_of(list(items))
    if lead is None or str(lead.status or "") not in ("downloaded", "retrying"):
        return False
    if str(lead.status) == "retrying" and not _retry_due(lead):
        return False
    detail = _item_detail(lead)
    raw_records = detail.get("parts") if isinstance(detail.get("parts"), list) else None
    # Work on fresh copies of the part dicts: mutating the nested dicts in the
    # list ALREADY stored in ``result_detail`` would compare equal on flush and
    # the queued outbox ids would be silently dropped (same trap reconcile had).
    records = (
        [dict(p) if isinstance(p, dict) else p for p in raw_records]
        if raw_records
        else None
    )
    if not records:
        # Older/persisted items without stored per-part records: rebuild the
        # single-file record from the stored base caption.
        entries = request.entries if isinstance(request.entries, dict) else {}
        try:
            gap = int(entries.get("tag_gap") or 2)
        except (TypeError, ValueError):
            gap = 2
        part_gap_raw = entries.get("part_gap")
        try:
            part_gap = int(part_gap_raw) if part_gap_raw is not None else None
        except (TypeError, ValueError):
            part_gap = None
        records = _part_records(
            [
                {
                    "path": lead.file_path,
                    "name": lead.file_name,
                    "mime": lead.mime_type,
                    "index": 1,
                    "total": 1,
                }
            ],
            str(detail.get("base_caption") or lead.caption or ""),
            tag=str(entries.get("tag") or "").strip(),
            gap=gap,
            part_gap=part_gap,
        )
    if not any(isinstance(p, dict) and not p.get("ok") for p in records):
        return False
    destination = _request_destination(request)
    # The link/title header travels with the lead post, exactly once.
    entries = request.entries if isinstance(request.entries, dict) else {}
    header_enabled = bool(entries.get("header", True))
    plan_code = str(entries.get("plan") or "").strip()
    if plan_code and not subscriptions.pv_features(plan_code).get("header_tag", True):
        header_enabled = False
    if header_enabled and not detail.get("header_queued"):
        _queue_header(lead, destination)
        detail["header_queued"] = True
    nxt = _queue_lead_records(lead, destination, records)
    if nxt is not None and nxt.get("queued"):
        lead.outbox_item_id = str(nxt.get("outbox_id") or "")
        lead.status = "queued"
        lead.error = None
        lead.result_detail = {
            **detail,
            "need_resend": False,
            "parts": records,
            "part_count": len(records),
        }
        await db.commit()
        return True
    first_error = str((nxt or {}).get("error") or "نوشتن صف ارسال پل ناموفق بود.")
    if _schedule_retry(lead, first_error, resend=True):
        lead.outbox_item_id = None
        await db.commit()
        await _notify(db, request, _retry_notice(lead))
        return False
    lead.status = "failed"
    lead.error = first_error[:300]
    await db.commit()
    return False


async def _advance_send_chain(db: AsyncSession, request: PvDownloadRequest) -> bool:
    """Sequential send chain (serialised): queue the lead post's first part."""

    async with _SEND_CHAIN_LOCK:
        return await _advance_send_chain_inner(db, request)


def _parts_payload_from_split(paths: List[str]) -> List[Dict[str, Any]]:
    total = len(paths)
    payload: List[Dict[str, Any]] = []
    for index, raw in enumerate(paths, start=1):
        p = Path(str(raw))
        payload.append(
            {
                "path": str(p),
                "name": p.name,
                "mime": _guess_mime(p.suffix.lower()),
                "index": index,
                "total": total,
            }
        )
    return payload


async def process_download_queue(
    db: AsyncSession,
    *,
    engine: Any = None,
    max_requests: int = 2,
    request_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Process queued download requests (called from the background worker).

    Rate-limited downloads/sends are not failed outright: they are scheduled
    for a later retry (``status="retrying"``) with a bounded delay so a
    "Too Many Requests" window is waited out and the file is delivered after.
    When ``request_ids`` is given only those requests are processed (used by the
    concurrent multi-queue runner so each request runs in its own session).
    """

    if not settings.PV_DOWNLOADER_ENABLED:
        return {"processed": 0, "skipped": "disabled"}
    if request_ids is not None:
        wanted = [str(r) for r in request_ids if str(r)]
        if not wanted:
            return {"processed": 0, "queued": 0, "failed": 0, "retrying": 0}
        request_stmt = (
            select(PvDownloadRequest)
            .where(
                PvDownloadRequest.status == "downloading",
                PvDownloadRequest.id.in_(wanted),
            )
            .order_by(PvDownloadRequest.created_at.asc())
        )
    else:
        request_stmt = (
            select(PvDownloadRequest)
            .where(PvDownloadRequest.status == "downloading")
            .order_by(PvDownloadRequest.created_at.asc())
            .limit(max(1, int(max_requests)))
        )
    requests = (await db.execute(request_stmt)).scalars().all()
    stats = {"processed": 0, "queued": 0, "failed": 0, "retrying": 0}
    for request in requests:
        items = (
            await db.execute(
                select(PvDownloadItem)
                .where(
                    PvDownloadItem.request_id == request.id,
                    PvDownloadItem.status.in_(_ACTIVE_ITEM_STATUSES),
                )
                .order_by(PvDownloadItem.position.asc())
            )
        ).scalars().all()
        if not items:
            await _finalize_request(db, request)
            await db.commit()
            continue
        header_enabled = bool((request.entries or {}).get("header", True))
        plan_code = str((request.entries or {}).get("plan") or "").strip()
        plan_feats = subscriptions.pv_features(plan_code) if plan_code else {}
        if plan_code and not plan_feats.get("header_tag", True):
            header_enabled = False
        caption_style = str(
            (request.entries or {}).get("caption_style")
            or (plan_feats.get("smart_caption") if plan_code else "smart")
            or "smart"
        )
        try:
            max_height = int((request.entries or {}).get("max_height") or 0) or None
        except (TypeError, ValueError):
            max_height = None
        destination = _request_destination(request)
        tag = str((request.entries or {}).get("tag") or "").strip()
        try:
            tag_gap = int((request.entries or {}).get("tag_gap") or 2)
        except (TypeError, ValueError):
            tag_gap = 2
        part_gap_raw = (request.entries or {}).get("part_gap")
        try:
            part_gap = int(part_gap_raw) if part_gap_raw is not None else None
        except (TypeError, ValueError):
            part_gap = None
        if part_gap is not None:
            part_gap = max(1, min(4, part_gap))
        part_mode = str((request.entries or {}).get("part_mode") or "auto")
        part_minutes = (request.entries or {}).get("part_minutes")
        part_mb = (request.entries or {}).get("part_mb")
        # Send strategy (the requested choice): "all_first" waits until every
        # post is downloaded before the first upload; "stream" queues each post
        # for upload the moment its own download finishes.  Split posts always
        # keep "all_first" semantics (the split below already produced every
        # part before the post can enter the send chain).
        strategy = request_send_strategy(request)
        requested_h = requested_height(request.quality or "best", max_height=max_height)
        under_quality: List[Tuple[str, int, int]] = []
        for item in items:
            # A cancel from the chat/dashboard may have arrived since the list
            # was loaded; re-read the row and skip anything already cancelled.
            if await _item_is_cancelled(db, item):
                continue
            # A rate-limited item waits out its window; skip until it is due.
            if item.status == "retrying" and not _retry_due(item):
                continue
            detail = _item_detail(item)
            stored_parts = detail.get("parts") if isinstance(detail.get("parts"), list) else None
            # Download-first (the requested flow): a send-side retry (the file
            # is already on disk) is handled by the sequential send phase below,
            # so it never jumps the queue while other posts still download.
            if bool(detail.get("need_resend")) and (
                bool(item.file_path) or bool(stored_parts)
            ):
                continue
            caption = item.caption or ""
            if not detail.get("need_resend"):
                item.status = "downloading"
                await db.commit()
                entry = {
                    "url": item.source_url,
                    "id": item.source_id,
                    "title": item.title,
                    "duration": item.duration_seconds,
                    "is_short": item.is_short,
                }
                # Fresh cancel window for this item; a cancel during the
                # download kills the process and this item is skipped below.
                clear_cancel_token(request.id)
                result = await download_item(
                    entry,
                    quality=request.quality or "best",
                    caption_lang=request.caption_lang or "fa",
                    request_id=request.id,
                    max_height=max_height,
                    token=request.id,
                )
                clear_cancel_token(request.id)
                if await _item_is_cancelled(db, item):
                    continue
                if not result.get("ok"):
                    detect_text = (
                        result.get("raw_error")
                        or result.get("message")
                        or result.get("error")
                        or ""
                    )
                    friendly = str(
                        result.get("message") or result.get("error") or "دانلود ناموفق بود."
                    )
                    if _schedule_retry(item, detect_text or friendly):
                        stats["retrying"] += 1
                        await db.commit()
                        await _notify(db, request, _retry_notice(item))
                        continue
                    item.status = "failed"
                    item.error = friendly[:300]
                    await db.commit()
                    await _notify(
                        db,
                        request,
                        f"⚠️ دانلود «{item.title or item.source_url}» ناموفق بود.\n{item.error}",
                    )
                    continue
                item.file_path = result.get("path")
                item.file_name = result.get("file_name")
                item.mime_type = result.get("mime")
                item.size_bytes = result.get("size")
                item.title = str(result.get("title") or item.title or "")[:300]
                if result.get("duration") is not None:
                    item.duration_seconds = float(result["duration"])
                # Aspect-ratio conversion for a short (Section 3): a real ffmpeg
                # re-frame, applied before the size split so the split acts on the
                # final framing.  A failure keeps the original file (no dead end).
                ratio = str((request.entries or {}).get("ratio") or "").strip()
                auto_vertical = False
                if (not ratio or ratio == "original") and bool(item.is_short):
                    # Every delivered Short must be vertical: a landscape short
                    # is re-framed to 9:16 (centred crop) by default — only an
                    # explicit square/landscape choice in the form wins.
                    dims = probe_dimensions(item.file_path or "")
                    if dims and dims[0] > dims[1]:
                        ratio = "9:16"
                        auto_vertical = True
                if ratio and ratio != "original":
                    converted = await apply_ratio(item.file_path or "", ratio)
                    if converted.get("ok") and not converted.get("unchanged"):
                        item.file_path = converted.get("path")
                        item.file_name = converted.get("file_name")
                        item.size_bytes = converted.get("size")
                actual_h = _as_int(result.get("height"))
                if requested_h and actual_h and actual_h < requested_h:
                    under_quality.append(
                        (str(item.title or item.source_url or "پست"), requested_h, actual_h)
                    )
                if caption_style == "none":
                    base_caption = ""
                elif caption_style == "simple":
                    base_caption = str(item.title or "").strip()
                else:
                    base_caption = await generate_caption(
                        engine,
                        title=item.title or "",
                        subtitle_text=str(result.get("subtitle_text") or ""),
                        language=request.caption_lang or "fa",
                        kind="short" if item.is_short else "video",
                        length=str((request.entries or {}).get("caption_length") or "long"),
                    )
                tag_text = tag if caption_style != "none" else ""
                # The stored caption keeps the tag, but each file's caption is
                # rebuilt in order: caption, then «پارت i از N», then the tag.
                item.caption = compose_caption(base_caption, tag_text, gap=tag_gap) or None
                # A file above the Eitaa single-file upload cap is split into
                # parts (forced); the user picked the part size in the form.
                parts_payload: List[Dict[str, Any]] = [
                    {
                        "path": item.file_path,
                        "name": item.file_name,
                        "mime": item.mime_type,
                        "index": 1,
                        "total": 1,
                    }
                ]
                # Split when over the cap, or when the user explicitly chose a
                # part size (shorts/under-cap too — e.g. dividing a small short
                # into ~1 MB parts).
                _force_parts = part_mode in ("minutes", "mb")
                if needs_split(item.size_bytes) or _force_parts:
                    split = await split_media(
                        item.file_path or "",
                        duration=item.duration_seconds,
                        part_mode=part_mode,
                        part_minutes=part_minutes,
                        part_mb=part_mb,
                        force=_force_parts,
                    )
                    if not split.get("ok"):
                        item.status = "failed"
                        item.error = str(split.get("message") or "تقسیم فایل ناموفق بود.")[:300]
                        await db.commit()
                        await _notify(
                            db,
                            request,
                            f"⚠️ تقسیم فایل «{item.title or item.source_url}» ناموفق بود: {item.error}",
                        )
                        continue
                    if split.get("split"):
                        parts_payload = _parts_payload_from_split(list(split.get("parts") or []))
                # Token cost (item 6): a short is charged once; a long video is
                # charged per part actually sent.  The cost is deducted only
                # after a real bridge ``ok=true`` (see ``_charge_item_tokens``).
                _kind = "short" if bool(item.is_short) else "long"
                item.token_cost = subscriptions.download_cost(
                    _kind,
                    request.quality or "best",
                    parts=len(parts_payload) or 1,
                    duration=item.duration_seconds,
                    size=item.size_bytes,
                )
                # Per-part records (with their final captions) are built and
                # stored here.  Under "all_first" the sequential send phase
                # queues the first part of the leading post only once ALL posts
                # are downloaded; under "stream" the post is queued right away
                # (see below) while the other posts keep downloading.
                records = _part_records(
                    parts_payload, base_caption, tag=tag_text, gap=tag_gap,
                    part_gap=part_gap,
                )
                item.result_detail = {
                    **_item_detail(item),
                    "need_resend": False,
                    "base_caption": base_caption,
                    "sent_height": actual_h,
                    "requested_height": requested_h,
                    "parts": records,
                    "part_count": len(records),
                    "auto_vertical": auto_vertical,
                }
                item.status = "downloaded"
                item.error = None
                await db.commit()
                # "stream" strategy (the requested choice): queue this post for
                # upload immediately — without waiting for the other posts to
                # finish downloading.  The send chain still uploads strictly one
                # post at a time and keeps positional order; a split post only
                # reaches this point after every one of its parts exists, so
                # multi-part posts always behave like mode 1 ("all parts first").
                if strategy == SEND_STRATEGY_STREAM and await _advance_send_chain(
                    db, request
                ):
                    stats["queued"] += 1
            # A cancel may have arrived since the file landed; a cancelled item
            # is simply skipped (nothing was queued for it).
            if await _item_is_cancelled(db, item):
                continue
        # ---- Sequential send phase ------------------------------------------
        # Uploads are always strictly one post at a time: the next post (or
        # part) is queued only after the previous one was really uploaded (a
        # real bridge ``ok=true`` result) or ended (failed/cancelled).  Under
        # "all_first" the first upload waits until EVERY post is downloaded;
        # under "stream" each post was already queued above the moment its own
        # download finished, so this final pass only advances the chain once.
        def _still_downloading(it: PvDownloadItem) -> bool:
            st = str(it.status or "")
            if st in ("pending", "downloading"):
                return True
            if st == "retrying":
                d = _item_detail(it)
                if not (bool(d.get("need_resend")) and (bool(it.file_path) or bool(d.get("parts")))):
                    return True  # a download-side retry, not yet on disk
            return False

        if not any(_still_downloading(i) for i in items):
            if await _advance_send_chain(db, request):
                stats["queued"] += 1
        await _finalize_request(db, request)
        await db.commit()
        stats["processed"] += 1
        if under_quality:
            lines = [
                "⚠️ کیفیت دقیق درخواستی برای این پست‌ها موجود نبود؛ نزدیک‌ترین کیفیت "
                "کمتر ارسال شد:"
            ]
            for title, want, got in under_quality[:10]:
                lines.append(f"• {title}: {want}p نبود → {got}p")
            if len(under_quality) > 10:
                lines.append(f"… و {len(under_quality) - 10} پست دیگر.")
            await _notify(db, request, "\n".join(lines))
        if request.status == "queued":
            target_note = (
                "به گروه/کانال مقصد" if destination else "به همین پیوی"
            )
            failed = int(request.failed_items or 0)
            total = int(request.total_items or 0)
            if failed:
                reason = str(request.error or "دلیل نامشخص").strip()
                await _notify(
                    db,
                    request,
                    f"⚠️ از {total} پست، {failed} پست دانلود نشد.\n"
                    f"دلیل اصلی: {reason}\n"
                    f"بقیهٔ فایل‌ها در صف ارسال {target_note} قرار گرفتند؛ ارسال هرکدام فقط "
                    "با نتیجهٔ واقعی پل تأیید می‌شود.",
                )
            else:
                await _notify(
                    db,
                    request,
                    f"⬇️ دانلود {total} پست تمام شد و فایل‌ها برای ارسال {target_note} آماده شدند. "
                    "این هنوز «پایان ارسال» نیست؛ به‌محض ثبت نتیجهٔ واقعی پل برای همهٔ فایل‌ها، "
                    "پایان ارسال را اعلام می‌کنم.",
                )
        elif request.status == "failed":
            reason = str(request.error or "").strip()
            extra = f"\nدلیل اصلی خطا: {reason}" if reason else ""
            await _notify(
                db,
                request,
                "⚠️ هیچ‌یک از فایل‌ها دانلود/ارسال نشد." + extra,
            )
    return stats


def _item_header(item: PvDownloadItem) -> str:
    duration = _fmt_duration(item.duration_seconds)
    parts = [f"🎬 {item.title or item.source_url or 'پست'}"]
    if duration:
        parts.append(f"⏱ {duration}")
    if item.source_url:
        parts.append(str(item.source_url))
    if item.caption:
        parts.append(f"✍️ {item.caption}")
    return "\n".join(parts)


async def _notify(db: AsyncSession, request: PvDownloadRequest, text: str) -> None:
    try:
        bridge_service.enqueue_private_text(int(request.peer_id), str(text)[:4000])
    except Exception as exc:  # pragma: no cover - queue guard
        logger.debug("PV download notify failed: %s", exc)


def _fmt_tokens(value: Any) -> str:
    """Format a token amount without a trailing ``.0`` (300, 2.5, 1.25)."""

    try:
        v = float(value)
    except (TypeError, ValueError):
        return "0"
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return f"{v:.2f}".rstrip("0").rstrip(".")


async def _charge_item_tokens(db: AsyncSession, item: PvDownloadItem) -> None:
    """Deduct this item's token cost once, after a real send is confirmed.

    Tokens are only charged when the bridge returned a real ``ok=true`` result,
    so failed/cancelled downloads are free (item 6 decision).  A missing contact
    or an unlimited balance is a safe no-op.
    """

    if bool(getattr(item, "tokens_charged", False)):
        return
    item.tokens_charged = True
    cost = float(getattr(item, "token_cost", 0) or 0)
    if cost <= 0 or not item.contact_id:
        return
    contact = await db.get(PrivateChatContact, item.contact_id)
    if contact is None:
        return
    balance = subscriptions.effective_token_balance(contact)
    if balance is None:
        return
    contact.token_balance = max(0.0, float(balance) - cost)
    contact.token_reset_at = _now()


async def verify_download_completion(
    db: AsyncSession, request: PvDownloadRequest, item: Optional[PvDownloadItem] = None
) -> Dict[str, Any]:
    """Manually verify delivery against the REAL bridge results and report.

    The dashboard «تست تکمیل» action: re-reads the bridge outbox result files for
    the target post(s) (the same real-source reconciliation used everywhere), so
    statuses and token charges are refreshed, then counts how many posts were
    really sent and returns an honest verdict — **complete** (every post sent) or
    **deficient / not-sent** (some posts failed or never arrived).  Nothing is
    faked: a post counts as sent only when the bridge wrote a real ``ok=true``
    result for it.
    """

    # Refresh statuses + token charges from the real bridge result files first.
    await reconcile_download_items(db, commit=True)
    if item is not None:
        targets = [item]
    else:
        targets = list(
            (
                await db.execute(
                    select(PvDownloadItem)
                    .where(PvDownloadItem.request_id == request.id)
                    .order_by(PvDownloadItem.position.asc())
                )
            ).scalars().all()
        )
    total = sent = failed = not_sent = cancelled = 0
    for it in targets:
        total += 1
        st = str(it.status or "")
        if st == "sent":
            sent += 1
        elif st == "failed":
            failed += 1
        elif st == "cancelled":
            cancelled += 1
        else:
            not_sent += 1
    complete = total > 0 and sent == total
    if complete:
        note = f"✅ تکمیل شد: هر {sent} پست با نتیجهٔ واقعی پل ارسال شده است."
    else:
        parts = [f"{sent} از {total} پست ارسال شده"]
        if failed:
            parts.append(f"{failed} ناموفق")
        if not_sent:
            parts.append(f"{not_sent} ارسال‌نشده/در انتظار")
        if cancelled:
            parts.append(f"{cancelled} لغو‌شده")
        note = "⚠️ پست‌ها کسری دارند / ارسال نشده‌اند: " + "، ".join(parts) + "."
    return {
        "complete": complete,
        "total": total,
        "sent": sent,
        "failed": failed,
        "not_sent": not_sent,
        "cancelled": cancelled,
        "note": note,
    }


async def confirm_download_completion(
    db: AsyncSession,
    request: PvDownloadRequest,
    *,
    item: Optional[PvDownloadItem] = None,
    actor: str = "",
) -> Dict[str, Any]:
    """Manually confirm completed sending when automatic verification fails.

    The user asked for a dashboard action that — when «تست تکمیل» cannot find
    the real bridge result (e.g. a deleted result file) — lets the operator
    confirm that the post(s) were actually sent.  Only still-unconfirmed items
    are touched: already ``sent`` or ``cancelled`` items are skipped, and every
    manually confirmed item is flagged in ``result_detail["manual_confirm"]``
    so a manual confirmation is never disguised as an automatic bridge result.
    Tokens are charged once per confirmed item, exactly like a real send.
    """

    if item is not None:
        targets = [item]
    else:
        targets = list(
            (
                await db.execute(
                    select(PvDownloadItem)
                    .where(PvDownloadItem.request_id == request.id)
                    .order_by(PvDownloadItem.position.asc())
                )
            ).scalars().all()
        )
    now = _now()
    confirmed = skipped = 0
    for it in targets:
        st = str(it.status or "")
        if st in {"sent", "cancelled"}:
            skipped += 1
            continue
        detail = dict(it.result_detail or {})
        detail["manual_confirm"] = {
            "by": str(actor or "dashboard"),
            "at": now.isoformat(),
        }
        it.result_detail = detail
        it.status = "sent"
        it.error = None
        it.sent_at = it.sent_at or now
        await _charge_item_tokens(db, it)
        confirmed += 1
    await db.flush()
    if item is None:
        await _finalize_request(db, request)
    verdict = await verify_download_completion(db, request, item=item)
    verdict["confirmed"] = confirmed
    verdict["skipped"] = skipped
    if confirmed:
        verdict["note"] = (
            f"✅ تأیید دستی ثبت شد: {confirmed} پست به‌صورت دستی «ارسال‌شده» علامت خورد."
            + (" " + verdict["note"] if verdict.get("note") else "")
        )
    else:
        verdict["note"] = "موردی برای تأیید دستی نبود؛ همهٔ پست‌ها قبلاً ارسال‌شده یا لغو‌شده‌اند."
    return verdict


async def _remaining_quota_note(db: AsyncSession, request: PvDownloadRequest) -> str:
    """A short Persian line with the user's remaining download tokens (item 6).

    Computed from the real decimal token balance (plan grant or an admin-set
    value), so the number the user is told matches what is enforced next time.
    """

    try:
        contact = None
        if request.contact_id:
            contact = await db.get(PrivateChatContact, request.contact_id)
        if contact is None:
            return ""
        balance = subscriptions.effective_token_balance(contact)
        if balance is None:
            return "♾ هرباکس دانلود شما نامحدود است."
        grant = subscriptions.token_grant(contact)
        if grant and grant > 0:
            return (
                f"🔢 هرباکس دانلود باقی\u200cماندهٔ شما: "
                f"{_fmt_tokens(balance)} از {_fmt_tokens(grant)}"
            )
        return f"🔢 هرباکس دانلود باقی\u200cماندهٔ شما: {_fmt_tokens(balance)}"
    except Exception as exc:  # pragma: no cover - never break the done notice
        logger.debug("Remaining-quota note failed: %s", exc)
        return ""


async def _maybe_notify_done(db: AsyncSession, request: PvDownloadRequest) -> None:
    """Announce «all posts sent» exactly once, only when every item is really sent.

    This is the *only* place that claims the process finished; queued/pending
    items never trigger it, which is the user's "do not send the finish message
    until all requested posts have been sent" requirement.  The user's remaining
    download tokens/videos are appended so they always know their allowance
    after a download finishes.
    """

    meta = dict(request.entries or {})
    if meta.get("done_notified"):
        return
    items = (
        await db.execute(
            select(PvDownloadItem).where(PvDownloadItem.request_id == request.id)
        )
    ).scalars().all()
    if not items:
        return
    cancelled = [i for i in items if str(i.status) == "cancelled"]
    if cancelled:
        # A cancelled item means the request never fully completed the send.
        return
    if not all(str(i.status) == "sent" for i in items):
        return
    meta["done_notified"] = True
    request.entries = meta
    target = _request_destination(request)
    target_note = "به گروه/کانال مقصد" if target else "به همین پیوی"
    text = (
        f"✅ پایان فرایند ارسال: هر {len(items)} پست دانلود و با نتیجهٔ واقعی پل "
        f"{target_note} ارسال شد."
    )
    quota_note = await _remaining_quota_note(db, request)
    if quota_note:
        text += "\n" + quota_note
    await _notify(db, request, text)



async def reconcile_download_items(
    db: AsyncSession, *, user_id: Optional[str] = None, commit: bool = True
) -> int:
    """Apply real bridge outbox result files to queued download items.

    Serialised with the send-chain lock so two concurrent callers (the worker
    loop and a dashboard overview) can never both confirm the same part/post
    and queue the next one twice.
    """

    async with _SEND_CHAIN_LOCK:
        return await _reconcile_download_items_inner(
            db, user_id=user_id, commit=commit
        )


async def _reconcile_download_items_inner(
    db: AsyncSession, *, user_id: Optional[str] = None, commit: bool = True
) -> int:
    """Reconcile body (the caller holds ``_SEND_CHAIN_LOCK``)."""

    stmt = select(PvDownloadItem).where(
        PvDownloadItem.status.in_(("queued", "uploading")),
        PvDownloadItem.outbox_item_id.is_not(None),
    )
    if user_id:
        stmt = stmt.where(PvDownloadItem.user_id == str(user_id))
    items = (await db.execute(stmt)).scalars().all()
    changed = 0
    request_ids = set()
    for item in items:
        detail = _item_detail(item)
        raw_parts = detail.get("parts") if isinstance(detail.get("parts"), list) else None
        # Work on fresh copies of the part dicts so mutating them (as parts are
        # confirmed/queued one-by-one) produces a genuinely different
        # ``result_detail`` value that SQLAlchemy will actually persist — a
        # shallow copy sharing the nested dicts would compare equal and the
        # advance would be silently dropped.
        parts = (
            [dict(p) if isinstance(p, dict) else p for p in raw_parts]
            if raw_parts
            else None
        )
        if parts:
            # Chained part sending: only one part is queued at a time.  A part
            # is confirmed by a real bridge ``ok=true`` result; the next part is
            # queued the moment the previous one is confirmed, so part N+1 is
            # never uploaded before part N is delivered.
            request = await db.get(PvDownloadRequest, item.request_id)
            destination = _request_destination(request) if request is not None else None
            pending = False
            failed_error: Optional[str] = None
            advanced = False
            for part in parts:
                if not isinstance(part, dict) or part.get("ok"):
                    continue
                oid = str(part.get("outbox_id") or "")
                if not oid:
                    # Not queued yet: an earlier part is still awaiting its
                    # result, so wait rather than queue ahead.
                    pending = True
                    break
                result = bridge_service.read_outbox_result(oid)
                if not isinstance(result, dict):
                    pending = True
                    break
                if not result.get("ok"):
                    failed_error = str(
                        result.get("error") or "ارسال یک پارت از پل ناموفق بود."
                    )
                    break
                # This part is confirmed: release it and queue the next one.
                part["ok"] = True
                part["mid"] = result.get("mid")
                part["outbox_id"] = None
                part["queued"] = False
                advanced = True
                nxt = _queue_next_pending_part(item, destination, parts)
                if nxt is not None and not nxt.get("outbox_id"):
                    failed_error = str(
                        nxt.get("error") or "نوشتن صف ارسال پارت بعدی ناموفق بود."
                    )
                elif nxt is not None:
                    pending = True
                break
            item.result_detail = {**detail, "parts": parts}
            if failed_error:
                if _schedule_retry(item, failed_error, resend=True):
                    item.outbox_item_id = None
                else:
                    item.status = "failed"
                    item.error = failed_error[:300]
                request_ids.add(item.request_id)
                changed += 1
                continue
            if pending:
                # Persist the advance (a part got confirmed / the next queued)
                # but the item is not finished yet.
                if advanced:
                    request_ids.add(item.request_id)
                    changed += 1
                continue
            item.status = "sent"
            item.sent_at = _now()
            item.error = None
            item.result_detail = {**_item_detail(item), "need_resend": False}
            await _charge_item_tokens(db, item)
            request_ids.add(item.request_id)
            changed += 1
            continue
        result = bridge_service.read_outbox_result(item.outbox_item_id or "")
        if not isinstance(result, dict):
            continue
        item.result_detail = {
            "mid": result.get("mid"),
            "id": result.get("id"),
            "message_id": result.get("message_id"),
            "ok": bool(result.get("ok")),
            "error": result.get("error"),
            "finished_at": result.get("finished_at"),
        }
        if result.get("ok"):
            item.status = "sent"
            item.sent_at = _now()
            item.error = None
            item.result_detail = {**_item_detail(item), "need_resend": False}
            await _charge_item_tokens(db, item)
        else:
            err = str(result.get("error") or "ارسال فایل از پل ناموفق بود.")
            # A bridge send can be rate-limited too (FLOOD_WAIT).  Re-queue the
            # same on-disk file after a wait instead of failing it outright.
            if _schedule_retry(item, err, resend=True):
                item.outbox_item_id = None
            else:
                item.status = "failed"
                item.error = err[:300]
        request_ids.add(item.request_id)
        changed += 1
    if changed:
        for request_id in request_ids:
            request = await db.get(PvDownloadRequest, request_id)
            if request is not None:
                # The lead post finished (sent/failed): start the next post so
                # uploads stay strictly one-by-one (never queue ahead).
                await _advance_send_chain_inner(db, request)
                await _finalize_request(db, request)
                await _maybe_notify_done(db, request)
        if commit:
            await db.commit()
    return changed


# ---------------------------------------------------------------------------
# Background worker loop
# ---------------------------------------------------------------------------

_WORKER_TASK: Optional[asyncio.Task] = None
_WORKER_STOP = False
# Multi-queue: request ids currently being downloaded, and the running tasks.
_INFLIGHT_REQUESTS: set = set()
_WORKER_TASKS: set = set()


async def _download_request_task(request_id: str, engine: Any) -> None:
    """Download one request's items in its own session (multi-queue worker)."""

    from app.core.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as db:
            await process_download_queue(db, engine=engine, request_ids=[request_id])
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # pragma: no cover - background safety
        logger.warning("PV concurrent download failed for %s: %s", request_id, exc)
    finally:
        _INFLIGHT_REQUESTS.discard(request_id)


async def _spawn_download_tasks(engine: Any) -> int:
    """Start an independent download lane for every waiting request.

    Multi-task: with the default ``PV_DOWNLOAD_CONCURRENCY=0`` every request that
    is waiting gets **its own** worker task (its own DB session, its own
    ``PV_DOWNLOAD_DIR/<request_id>`` folder and its own yt-dlp process), so all
    download requests run in parallel without any fixed 3-slot cap.  A positive
    ``PV_DOWNLOAD_CONCURRENCY`` still imposes a cap.  The worker loop returns
    immediately and new requests are picked up on the next cycle.
    """

    from app.core.database import AsyncSessionLocal

    if not settings.PV_DOWNLOADER_ENABLED:
        return 0
    raw_limit = int(settings.PV_DOWNLOAD_CONCURRENCY or 0)
    limit = raw_limit if raw_limit > 0 else 0  # 0 = unlimited
    if limit > 0:
        slots = limit - len(_INFLIGHT_REQUESTS)
        if slots <= 0:
            return 0
    else:
        slots = 0
    stmt = (
        select(PvDownloadRequest.id)
        .where(PvDownloadRequest.status == "downloading")
        .order_by(PvDownloadRequest.created_at.asc())
    )
    if limit > 0:
        stmt = stmt.limit(max(limit * 4, limit + len(_INFLIGHT_REQUESTS)))
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(stmt)).scalars().all()
    candidates = [str(r) for r in rows if str(r) not in _INFLIGHT_REQUESTS]
    if limit > 0:
        candidates = candidates[:slots]
    for request_id in candidates:
        _INFLIGHT_REQUESTS.add(request_id)
        task = asyncio.ensure_future(_download_request_task(request_id, engine))
        _WORKER_TASKS.add(task)
        task.add_done_callback(_WORKER_TASKS.discard)
    return len(candidates)


async def _worker_loop() -> None:
    global _WORKER_STOP
    from app.bot.services.ai import OllamaEngine
    from app.core.database import AsyncSessionLocal

    engine = OllamaEngine()
    try:
        while not _WORKER_STOP:
            try:
                # Multi-task: every waiting request gets its own independent
                # download lane (own task/session/process, unlimited by default)
                # and the loop returns at once so a slow download never blocks
                # new requests or the outbox.
                await _spawn_download_tasks(engine)
                async with AsyncSessionLocal() as db:
                    await reconcile_download_items(db, commit=True)
                    try:
                        from app.bot.services import private_chat as pv_service

                        stats = await pv_service.process_due_canned_messages(db)
                        # Persist the schedule advance even when no contact was
                        # reachable, so a message is not re-fired every loop.
                        if stats.get("messages"):
                            await db.commit()
                    except Exception as exc:  # pragma: no cover - background safety
                        logger.warning("PV ready-message cycle failed: %s", exc)
                        await db.rollback()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # pragma: no cover - background safety
                logger.warning("PV download worker cycle failed: %s", exc)
            try:
                # Short cadence so a freshly committed request gets its own lane
                # promptly (each lane then runs independently of this loop).
                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                break
    finally:
        for task in list(_WORKER_TASKS):
            task.cancel()
        _WORKER_TASKS.clear()
        _INFLIGHT_REQUESTS.clear()
        try:
            await engine.close()
        except Exception:
            pass


def start_download_worker() -> Optional[asyncio.Task]:
    global _WORKER_TASK, _WORKER_STOP
    if not settings.PV_DOWNLOADER_ENABLED:
        return None
    if _WORKER_TASK is not None and not _WORKER_TASK.done():
        return _WORKER_TASK
    _WORKER_STOP = False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # pragma: no cover
        return None
    _WORKER_TASK = loop.create_task(_worker_loop(), name="herby-pv-downloader")
    return _WORKER_TASK


async def stop_download_worker() -> None:
    global _WORKER_TASK, _WORKER_STOP
    _WORKER_STOP = True
    task = _WORKER_TASK
    _WORKER_TASK = None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    for child in list(_WORKER_TASKS):
        child.cancel()
    _WORKER_TASKS.clear()
    _INFLIGHT_REQUESTS.clear()
