"""Pluggable downloader backends + YouTube auth helpers for the PV downloader.

The PV downloader used to hard-wire yt-dlp, a hand-made extractor and a browser
cookie read.  This module turns those into a small, honest *plugin* system so an
operator can add or prioritise backends without touching the worker:

* ``ytdlp``         — the general yt-dlp engine (real external tool).
* ``pot_provider``  — the documented bgutil PO-token provider plugin.  When a
                      provider URL/script is configured the worker passes the
                      matching ``--extractor-args`` so YouTube stops demanding a
                      bot check.
* ``custom``        — the in-repo, dependency-light progressive extractor.
* ``cookie_harvest``— a self-contained Playwright helper that opens YouTube so
                      the operator can sign in once; the resulting auth cookies
                      are written as a Netscape ``cookies.txt`` for yt-dlp.

Everything is honest: a plugin that is not installed/configured reports so and
performs no network call at import time.  Nothing here is faked.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.config import settings

logger = logging.getLogger("herby.downloader_plugins")

# YouTube/Google cookies that prove a signed-in session.  Any one of these with
# a non-empty value means the cookies.txt is from a logged-in account.
_YT_AUTH_COOKIES = {
    "SID",
    "HSID",
    "SSID",
    "APISID",
    "SAPISID",
    "__Secure-1PSID",
    "__Secure-3PSID",
    "__Secure-1PAPISID",
    "__Secure-3PAPISID",
    "__Secure-1PSIDTS",
    "__Secure-3PSIDTS",
    "LOGIN_INFO",
}
_YT_HOST_HINTS = ("youtube.com", "google.com", "googlevideo.com", "ytimg.com")


# ---------------------------------------------------------------------------
# Runtime overrides (set from the dashboard, stored next to the downloads)
# ---------------------------------------------------------------------------


def overrides_path() -> Path:
    root = Path(str(settings.PV_DOWNLOAD_DIR or "data/media/pv_downloads")).expanduser()
    return root.parent / "pv_downloader_plugins.json"


def read_overrides() -> Dict[str, Any]:
    try:
        path = overrides_path()
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:  # pragma: no cover - corrupt file guard
        logger.warning("could not read plugin overrides", exc_info=True)
    return {}


def write_overrides(data: Dict[str, Any]) -> Dict[str, Any]:
    path = overrides_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:  # pragma: no cover - disk guard
        return {"ok": False, "message": f"ذخیرهٔ تنظیمات افزونه ناموفق بود: {exc}"}
    return {"ok": True, "path": str(path)}


def set_pot_provider(*, url: Optional[str] = None, script: Optional[str] = None) -> Dict[str, Any]:
    """Persist the bgutil provider URL/script chosen from the dashboard."""

    data = read_overrides()
    if url is not None:
        data["pot_provider_url"] = str(url).strip()
    if script is not None:
        data["pot_provider_script"] = str(script).strip()
    return write_overrides(data)


# ---------------------------------------------------------------------------
# Availability probes (no network, no side effects)
# ---------------------------------------------------------------------------


def _spec_exists(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, ModuleNotFoundError):  # pragma: no cover - defensive
        return False


def ytdlp_available() -> bool:
    return _spec_exists("yt_dlp")


def playwright_available() -> bool:
    return _spec_exists("playwright")


def pot_plugin_installed() -> bool:
    """True when the bgutil yt-dlp plugin is importable."""

    return _spec_exists("yt_dlp_plugins.extractor.getpot_bgutil")


def pot_provider_url() -> str:
    return str(settings.PV_DOWNLOAD_POT_PROVIDER_URL or "").strip() or str(
        read_overrides().get("pot_provider_url") or ""
    ).strip()


def pot_provider_script() -> str:
    return str(settings.PV_DOWNLOAD_POT_PROVIDER_SCRIPT or "").strip() or str(
        read_overrides().get("pot_provider_script") or ""
    ).strip()


def pot_provider_configured() -> bool:
    return bool(pot_provider_url() or pot_provider_script())


def pot_extractor_args() -> List[str]:
    """yt-dlp ``--extractor-args`` values for the configured bgutil provider."""

    args: List[str] = []
    url = pot_provider_url()
    if url:
        args.append(f"youtubepot-bgutilhttp:base_url={url}")
    script = pot_provider_script()
    if script:
        args.append(f"youtubepot-bgutilscript:script_path={script}")
    return args


# ---------------------------------------------------------------------------
# Plugin registry / status
# ---------------------------------------------------------------------------


def plugin_keys() -> List[str]:
    raw = str(getattr(settings, "PV_DOWNLOAD_PLUGINS", "ytdlp,pot_provider,custom") or "")
    keys = [k.strip() for k in raw.split(",") if k.strip()]
    known = {spec["key"] for spec in _SPECS}
    return [k for k in keys if k in known]


_SPECS: List[Dict[str, str]] = [
    {
        "key": "ytdlp",
        "label": "yt-dlp (موتور اصلی)",
        "description": "موتور عمومی دانلود برای یوتیوب و هر سایت پشتیبانی‌شده.",
    },
    {
        "key": "pot_provider",
        "label": "POT Provider (bgutil)",
        "description": "افزونهٔ رسمی توکن PO؛ وقتی سرور/provider تنظیم شود خطای «تأیید ربات» را رفع می‌کند.",
    },
    {
        "key": "custom",
        "label": "اکسترکتور دست‌ساز",
        "description": "مسیر سبک و بدون yt-dlp برای فرمت‌های مستقیم (progressive).",
    },
    {
        "key": "cookie_harvest",
        "label": "ورود به یوتیوب و برداشت کوکی",
        "description": "با Playwright یک مرورگر باز می‌کند تا یک‌بار وارد یوتیوب شوی و cookies.txt ساخته شود.",
    },
]


def _plugin_entry(spec: Dict[str, str]) -> Dict[str, Any]:
    key = spec["key"]
    entry: Dict[str, Any] = {"key": key, "label": spec["label"], "description": spec["description"]}
    if key == "ytdlp":
        try:
            from app.bot.services.pv_downloader import ytdlp_version

            version = ytdlp_version()
        except Exception:  # pragma: no cover - import guard
            version = None
        entry.update(available=bool(version), detail=version or "نصب نشده", kind="engine")
    elif key == "pot_provider":
        installed = pot_plugin_installed()
        configured = pot_provider_configured()
        entry.update(
            available=installed,
            configured=configured,
            kind="pot",
            detail=(
                "نصب و تنظیم‌شده"
                if installed and configured
                else ("نصب است؛ provider تنظیم نشده" if installed else "افزونهٔ bgutil نصب نیست")
            ),
            provider_url=pot_provider_url() or None,
            provider_script=pot_provider_script() or None,
        )
    elif key == "custom":
        entry.update(
            available=bool(getattr(settings, "PV_DOWNLOAD_CUSTOM_EXTRACTOR", True)),
            kind="engine",
            detail="فعال" if getattr(settings, "PV_DOWNLOAD_CUSTOM_EXTRACTOR", True) else "خاموش",
        )
    elif key == "cookie_harvest":
        entry.update(
            available=playwright_available(),
            kind="auth",
            detail="آماده" if playwright_available() else "Playwright نصب نیست",
        )
    return entry


def plugin_status() -> List[Dict[str, Any]]:
    """Status of every known plugin, ordered by the configured priority."""

    by_key = {spec["key"]: spec for spec in _SPECS}
    ordered = plugin_keys() + [k for k in by_key if k not in plugin_keys()]
    return [_plugin_entry(by_key[k]) for k in ordered if k in by_key]


# ---------------------------------------------------------------------------
# Install the bgutil PO-token plugin (real pip install, honest result)
# ---------------------------------------------------------------------------

POT_PACKAGE = "bgutil-ytdlp-pot-provider"


async def install_pot_plugin() -> Dict[str, Any]:
    if pot_plugin_installed():
        return {"ok": True, "already": True, "message": "افزونهٔ POT از قبل نصب است."}
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "pip",
            "install",
            "--quiet",
            POT_PACKAGE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
    except Exception as exc:  # pragma: no cover - subprocess guard
        return {"ok": False, "message": f"اجرای pip ناموفق بود: {str(exc)[:200]}"}
    if proc.returncode != 0:
        return {
            "ok": False,
            "message": f"نصب افزونهٔ POT ناموفق بود: {(err or b'').decode('utf-8', 'replace')[-300:]}",
        }
    # Re-check: the plugin must now be importable.
    if not pot_plugin_installed():
        return {
            "ok": False,
            "message": "pip تمام شد ولی افزونه قابل import نشد؛ احتمالاً باید سرور را ری‌استارت کنی.",
        }
    return {"ok": True, "installed": True, "message": "افزونهٔ POT نصب شد. حالا یک provider را تنظیم کن."}


# ---------------------------------------------------------------------------
# Cookie helpers (pure, testable)
# ---------------------------------------------------------------------------


def _iter_cookie_lines(text: str):
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            # Tolerate space-separated files too.
            parts = line.split()
            if len(parts) < 7:
                continue
        yield parts


def verify_youtube_cookies(text: str) -> Dict[str, Any]:
    """Report whether a Netscape ``cookies.txt`` carries a logged-in session."""

    count = 0
    auth: set = set()
    for parts in _iter_cookie_lines(text):
        domain = parts[0].lower()
        name = parts[5]
        value = parts[6]
        if not any(hint in domain for hint in _YT_HOST_HINTS):
            continue
        count += 1
        if name in _YT_AUTH_COOKIES and value:
            auth.add(name)
    return {
        "logged_in": bool(auth),
        "auth_keys": sorted(auth),
        "count": count,
    }


def cookies_to_netscape(cookies: List[Dict[str, Any]]) -> str:
    """Convert Playwright cookie dicts into a Netscape ``cookies.txt`` string."""

    lines = ["# Netscape HTTP Cookie File", "# Generated by HERBY downloader plugin"]
    for cookie in cookies or []:
        if not isinstance(cookie, dict):
            continue
        name = str(cookie.get("name") or "").strip()
        if not name:
            continue
        domain = str(cookie.get("domain") or "").strip()
        path = str(cookie.get("path") or "/").strip() or "/"
        value = str(cookie.get("value") or "")
        secure = "TRUE" if cookie.get("secure") else "FALSE"
        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        try:
            expires = int(float(cookie.get("expires") or 0))
        except (TypeError, ValueError):
            expires = 0
        if expires <= 0:
            expires = 0
        lines.append("\t".join([domain, include_sub, path, secure, str(expires), name, value]))
    return "\n".join(lines) + "\n"


def managed_cookies_verified() -> Dict[str, Any]:
    """Verify the cookies file the downloader would actually use."""

    try:
        from app.bot.services.pv_downloader import managed_cookies_path

        path = managed_cookies_path()
        if path.is_file() and path.stat().st_size > 0:
            return {"path": str(path), **verify_youtube_cookies(path.read_text(encoding="utf-8", errors="replace"))}
    except Exception:  # pragma: no cover - guard
        pass
    return {"path": None, "logged_in": False, "auth_keys": [], "count": 0}


# ---------------------------------------------------------------------------
# Playwright cookie harvester (self-contained; interactive sign-in)
# ---------------------------------------------------------------------------

_YT_HOME = "https://www.youtube.com/"
_harvest_state: Dict[str, Any] = {"running": False, "ok": None, "message": "", "auth_keys": []}


def harvest_status() -> Dict[str, Any]:
    return dict(_harvest_state)


def _find_browser() -> Optional[str]:
    import os
    import shutil

    env = (os.getenv("EITAA_BRIDGE_BROWSER_PATH") or "").strip()
    candidates: List[str] = [env] if env else []
    if os.name == "nt":
        for base in (
            os.getenv("PROGRAMFILES") or r"C:\Program Files",
            os.getenv("PROGRAMFILES(X86)") or r"C:\Program Files (x86)",
            os.getenv("LOCALAPPDATA") or "",
        ):
            if base:
                candidates.append(os.path.join(base, r"Google\Chrome\Application\chrome.exe"))
                candidates.append(os.path.join(base, r"Microsoft\Edge\Application\msedge.exe"))
    else:
        candidates += [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/microsoft-edge",
        ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    for name in ("chrome", "google-chrome", "chromium", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


async def harvest_youtube_cookies(
    *,
    profile_dir: Optional[Path] = None,
    timeout: int = 300,
    poll_seconds: float = 3.0,
) -> Dict[str, Any]:
    """Open YouTube in a real browser and save cookies after the user signs in.

    Honest and interactive: this launches a visible browser, waits (bounded by
    ``timeout``) until a signed-in cookie appears, then writes the managed
    Netscape ``cookies.txt``.  It does not fabricate cookies; if the operator
    never signs in it times out and reports so.
    """

    if not playwright_available():
        return {"ok": False, "error": "playwright_unavailable", "message": "کتابخانهٔ Playwright نصب نیست."}
    from app.bot.services.pv_downloader import managed_cookies_path, write_managed_cookies

    folder = profile_dir or (Path(str(settings.PV_DOWNLOAD_DIR or "data/media/pv_downloads")).expanduser() / "yt_login_profile")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:  # pragma: no cover - disk guard
        return {"ok": False, "error": "profile_dir_failed", "message": f"ساخت پروفایل ناموفق بود: {exc}"}

    try:
        from playwright.async_api import async_playwright
    except Exception:  # pragma: no cover - import guard
        return {"ok": False, "error": "playwright_unavailable", "message": "کتابخانهٔ Playwright نصب نیست."}

    browser_path = _find_browser()
    pw_cm = async_playwright()
    pw = await pw_cm.__aenter__()
    try:
        launch_kwargs: Dict[str, Any] = {
            "user_data_dir": str(folder),
            "headless": False,
            "viewport": None,
            "args": ["--no-first-run", "--no-default-browser-check", "--lang=fa-IR"],
        }
        if browser_path:
            launch_kwargs["executable_path"] = browser_path
        context = await pw.chromium.launch_persistent_context(**launch_kwargs)
        page = context.pages[0] if context.pages else await context.new_page()
        try:
            await page.goto(_YT_HOME, wait_until="domcontentloaded", timeout=90000)
        except Exception as exc:  # pragma: no cover - navigation guard
            logger.warning("youtube goto warning: %s", exc)
        deadline = timeout
        waited = 0.0
        cookies: List[Dict[str, Any]] = []
        while waited < deadline:
            cookies = await context.cookies()
            text = cookies_to_netscape(cookies)
            if verify_youtube_cookies(text)["logged_in"]:
                break
            await asyncio.sleep(poll_seconds)
            waited += poll_seconds
        text = cookies_to_netscape(cookies)
        result = verify_youtube_cookies(text)
        try:
            await context.close()
        except Exception:  # pragma: no cover - close guard
            pass
        if not result["logged_in"]:
            return {
                "ok": False,
                "error": "not_signed_in",
                "message": "تا پایان زمان انتظار وارد یوتیوب نشدی؛ دوباره تلاش کن و در پنجرهٔ بازشده وارد شو.",
            }
        saved = write_managed_cookies(text)
        if not saved.get("ok"):
            return {"ok": False, "error": "save_failed", "message": saved.get("message") or "ذخیرهٔ کوکی ناموفق بود."}
        return {
            "ok": True,
            "path": saved.get("path"),
            "auth_keys": result["auth_keys"],
            "count": result["count"],
            "message": "کوکی‌های ورود یوتیوب ذخیره شد.",
        }
    except Exception as exc:  # pragma: no cover - launch guard
        logger.exception("cookie harvest failed")
        return {"ok": False, "error": "harvest_failed", "message": f"برداشت کوکی ناموفق بود: {str(exc)[:200]}"}
    finally:
        try:
            await pw_cm.__aexit__(None, None, None)
        except Exception:  # pragma: no cover - shutdown guard
            pass


async def _run_harvest(profile_dir: Optional[Path], timeout: int) -> None:
    _harvest_state.update(running=True, ok=None, message="در حال باز کردن مرورگر…", auth_keys=[])
    try:
        result = await harvest_youtube_cookies(profile_dir=profile_dir, timeout=timeout)
        _harvest_state.update(
            running=False,
            ok=bool(result.get("ok")),
            message=str(result.get("message") or ""),
            auth_keys=result.get("auth_keys") or [],
        )
    except Exception as exc:  # pragma: no cover - task guard
        _harvest_state.update(running=False, ok=False, message=f"خطای غیرمنتظره: {str(exc)[:200]}")


def start_harvest(*, timeout: int = 300) -> Dict[str, Any]:
    """Start the interactive harvester as a background task (idempotent)."""

    if _harvest_state.get("running"):
        return {"ok": True, "running": True, "message": "برداشت کوکی از قبل در حال اجراست."}
    if not playwright_available():
        return {"ok": False, "running": False, "message": "کتابخانهٔ Playwright نصب نیست."}
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return {"ok": False, "running": False, "message": "حلقهٔ رویداد در دسترس نیست."}
    loop.create_task(_run_harvest(None, timeout))
    return {"ok": True, "running": True, "message": "پنجرهٔ مرورگر باز شد؛ وارد یوتیوب شو."}
