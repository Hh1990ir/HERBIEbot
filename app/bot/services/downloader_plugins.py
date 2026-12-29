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
import socket
import subprocess
import sys
import threading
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
# Local bgutil provider server (the documented "native" HTTP option)
# ---------------------------------------------------------------------------
#
# The plugin (``yt_dlp_plugins``) is only the *client*: to actually get a PO
# token it must reach a running provider.  The plugin's own default is
# ``http://127.0.0.1:4416``, so when HERBY starts the bundled Node server on that
# port the ``bgutil:http`` provider answers automatically with no extra flag.
# The server lives under ``tools/bgutil-pot-provider/server`` (git-ignored) and
# is built with ``npm ci && npx tsc``; nothing here fakes a token.

_pot_server_proc: Optional[subprocess.Popen] = None


def pot_server_dir() -> Path:
    configured = str(getattr(settings, "PV_DOWNLOAD_POT_SERVER_DIR", "") or "").strip()
    if configured:
        return Path(configured).expanduser()
    repo_root = Path(__file__).resolve().parents[3]
    return repo_root / "tools" / "bgutil-pot-provider" / "server"


def pot_server_port() -> int:
    try:
        return int(getattr(settings, "PV_DOWNLOAD_POT_PORT", 4416) or 4416)
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return 4416


def pot_server_entry() -> Path:
    return pot_server_dir() / "build" / "main.js"


def pot_server_built() -> bool:
    try:
        return pot_server_entry().is_file()
    except OSError:  # pragma: no cover - guard
        return False


def pot_server_running(port: Optional[int] = None) -> bool:
    """Cheap TCP probe (no HTTP round-trip) for the local provider."""

    target = int(port or pot_server_port())
    try:
        with socket.create_connection(("127.0.0.1", target), timeout=0.5):
            return True
    except OSError:
        return False


def pot_server_status() -> Dict[str, Any]:
    running = pot_server_running()
    return {
        "dir": str(pot_server_dir()),
        "built": pot_server_built(),
        "running": running,
        "port": pot_server_port(),
        "managed": bool(_pot_server_proc is not None and _pot_server_proc.poll() is None),
        "autostart": bool(getattr(settings, "PV_DOWNLOAD_POT_AUTOSTART", True)),
    }


def _node_executable() -> Optional[str]:
    import os
    import shutil

    found = shutil.which("node") or shutil.which("node.exe")
    if found:
        return found
    # Node is often installed but not on the service process PATH (common on
    # Windows when only the interactive shell has it).  Probe the usual spots.
    candidates: List[str] = []
    if os.name == "nt":
        for base in (
            os.getenv("PROGRAMFILES") or r"C:\Program Files",
            os.getenv("PROGRAMFILES(X86)") or r"C:\Program Files (x86)",
            os.getenv("LOCALAPPDATA") or "",
            os.getenv("APPDATA") or "",
        ):
            if base:
                candidates.append(os.path.join(base, "nodejs", "node.exe"))
                candidates.append(os.path.join(base, "Programs", "nodejs", "node.exe"))
                candidates.append(os.path.join(base, "nvm", "node.exe"))
    else:
        candidates += ["/usr/bin/node", "/usr/local/bin/node"]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


async def start_pot_server(*, wait_seconds: float = 12.0) -> Dict[str, Any]:
    """Start the bundled bgutil provider server on ``PV_DOWNLOAD_POT_PORT``.

    Honest: reports exactly what happened; a server already answering on the
    port is reported as running rather than started again.
    """

    global _pot_server_proc

    if pot_server_running():
        return {"ok": True, "running": True, "already": True, "message": "سرور provider در حال اجراست."}
    if not pot_server_built():
        return {
            "ok": False,
            "running": False,
            "message": "سرور provider ساخته نشده؛ ابتدا npm ci و npx tsc را در پوشهٔ آن اجرا کن.",
            "dir": str(pot_server_dir()),
        }
    node = _node_executable()
    if not node:
        return {"ok": False, "running": False, "message": "Node.js روی PATH پیدا نشد."}
    try:
        _pot_server_proc = subprocess.Popen(
            [node, str(pot_server_entry()), "--port", str(pot_server_port())],
            cwd=str(pot_server_dir()),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:  # pragma: no cover - spawn guard
        return {"ok": False, "running": False, "message": f"اجرای سرور provider ناموفق بود: {str(exc)[:200]}"}
    # Give it a moment to bind the port.
    waited = 0.0
    while waited < wait_seconds:
        if pot_server_running():
            return {"ok": True, "running": True, "message": "سرور provider اجرا شد."}
        await asyncio.sleep(0.5)
        waited += 0.5
    return {"ok": False, "running": False, "message": "سرور اجرا شد ولی پورت پاسخ نداد؛ لاگ را بررسی کن."}


def stop_pot_server() -> Dict[str, Any]:
    global _pot_server_proc

    proc = _pot_server_proc
    _pot_server_proc = None
    if proc is None or proc.poll() is not None:
        return {"ok": True, "running": pot_server_running(), "message": "سرور مدیریت‌شدهٔ provider اجرا نبود."}
    try:
        proc.terminate()
    except Exception:  # pragma: no cover - kill guard
        pass
    return {"ok": True, "running": False, "message": "سرور provider متوقف شد."}


async def ensure_pot_server() -> Dict[str, Any]:
    """Autostart hook used by the app lifespan (no-op when disabled)."""

    if not bool(getattr(settings, "PV_DOWNLOAD_POT_AUTOSTART", True)):
        return {"ok": True, "running": pot_server_running(), "skipped": True}
    return await start_pot_server()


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
    {
        "key": "channel_browser",
        "label": "خواندن صفحهٔ کانال با مرورگر",
        "description": "صفحهٔ واقعی کانال یوتیوب را باز می‌کند، تعداد پست را از هدر می‌خواند و برای بازهٔ انتخابی اسکرول می‌کند (fallback به yt-dlp).",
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
        server = pot_server_status()
        configured = pot_provider_configured()
        ready = installed and (configured or server["running"])
        entry.update(
            available=installed,
            configured=configured or server["running"],
            kind="pot",
            detail=(
                "نصب؛ سرور محلی در حال اجراست"
                if installed and server["running"]
                else (
                    "نصب و به provider خارجی وصل است"
                    if installed and configured
                    else ("نصب است؛ provider اجرا نیست" if installed else "افزونهٔ bgutil نصب نیست")
                )
            ),
            provider_url=pot_provider_url() or None,
            provider_script=pot_provider_script() or None,
            server=server,
            ready=ready,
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
    elif key == "channel_browser":
        enabled = bool(getattr(settings, "PV_DOWNLOAD_CHANNEL_BROWSER", True))
        ready = enabled and playwright_available()
        entry.update(
            available=playwright_available(),
            configured=enabled,
            kind="reader",
            detail=(
                "فعال (صفحهٔ واقعی کانال خوانده می‌شود)"
                if ready
                else (
                    "خاموش؛ فقط yt-dlp"
                    if not enabled
                    else "Playwright نصب نیست"
                )
            ),
            ready=ready,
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
_LOGIN_URL = (
    "https://accounts.google.com/ServiceLogin"
    "?service=youtube&continue=https%3A%2F%2Fwww.youtube.com%2F"
)
_harvest_state: Dict[str, Any] = {"running": False, "ok": None, "message": "", "auth_keys": []}
_harvest_proc: Optional[subprocess.Popen] = None
_harvest_lock = threading.Lock()


def _project_root() -> Path:
    # downloader_plugins.py -> services -> bot -> app -> <root>
    return Path(__file__).resolve().parents[3]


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


def _pick_debug_port() -> int:
    import random

    for _ in range(12):
        port = random.randint(9100, 9899)
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                continue  # busy; try another
        except OSError:
            return port
    return 9222


def _cdp_ready(port: int, timeout: float) -> bool:
    import urllib.request

    deadline = timeout
    waited = 0.0
    while waited < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        import time as _time

        _time.sleep(0.5)
        waited += 0.5
    return False


def _port_file(folder: Path) -> Path:
    # Sits next to (not inside) the profile dir so it survives profile resets.
    return Path(folder).parent / "yt_login_port.txt"


def _existing_harvest_port(folder: Path) -> Optional[int]:
    """Return the CDP port of an already-open harvest browser, if any."""

    path = _port_file(folder)
    try:
        port = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if port and _cdp_ready(port, timeout=1.0):
        return port
    return None


def _remember_harvest_port(folder: Path, port: int) -> None:
    try:
        _port_file(folder).write_text(str(port), encoding="utf-8")
    except OSError:  # pragma: no cover - disk guard
        pass


def _harvest_profile_dir(profile_dir: Optional[Path] = None) -> Path:
    """Return the *absolute* harvest browser profile directory.

    Chrome silently exits when handed a relative ``--user-data-dir`` (no window,
    no debug port), so the path must be absolutised before it is used.
    """

    base = profile_dir or (
        Path(str(settings.PV_DOWNLOAD_DIR or "data/media/pv_downloads")).expanduser()
        / "yt_login_profile"
    )
    try:
        return Path(base).expanduser().resolve()
    except OSError:  # pragma: no cover - path guard
        return Path(base).expanduser().absolute()


async def _harvest_real_browser(
    *,
    folder: Path,
    timeout: int,
    poll_seconds: float,
) -> Optional[Dict[str, Any]]:
    """Launch the *real* system browser (normal window, no automation flags).

    Google/Gmail refuse to sign in inside sandboxed/automation-controlled
    webviews, so this opens a genuine Chrome/Edge window and reads the cookies
    back over the DevTools protocol (a plain, non-flagged browser is allowed to
    sign in).  Returns ``None`` when no usable browser is present so the caller
    can fall back to the Playwright context.
    """

    browser_path = _find_browser()
    if not browser_path:
        return None
    try:
        from playwright.async_api import async_playwright
    except Exception:  # pragma: no cover - import guard
        return None

    from app.bot.services.pv_downloader import write_managed_cookies

    # Reuse a harvest browser that is already open (its port is cached next to
    # the profile).  Re-launching with the same ``--user-data-dir`` would only
    # hand off to the running instance and exit, leaving no debug port.
    port = _existing_harvest_port(folder)
    if port is not None:
        logger.info("real-browser harvest: reusing open browser on port %s", port)
    else:
        port = _pick_debug_port()
        args = [
            browser_path,
            f"--user-data-dir={folder}",
            f"--remote-debugging-port={port}",
            "--no-first-run",
            "--no-default-browser-check",
            "--start-maximized",
            _LOGIN_URL,
        ]
        try:
            proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            logger.info("real-browser harvest: launched %s pid=%s port=%s", browser_path, proc.pid, port)
        except Exception as exc:  # pragma: no cover - spawn guard
            logger.warning("real-browser launch failed: %s", exc)
            return None

        _remember_harvest_port(folder, port)
        if not _cdp_ready(port, timeout=30.0):
            handed_off = proc.poll() is not None
            logger.warning(
                "real-browser harvest: CDP port %s not ready (handed_off=%s)", port, handed_off
            )
            if handed_off:
                return {
                    "ok": False,
                    "error": "browser_busy",
                    "message": (
                        "یک پنجرهٔ ورود یوتیوب از قبل باز است. همان پنجره را پیدا کن و در آن وارد شو، "
                        "یا همهٔ پنجره‌های آن را ببند و دوباره «ورود به یوتیوب» را بزن."
                    ),
                }
            return {
                "ok": False,
                "error": "cdp_unavailable",
                "message": "مرورگر باز شد ولی اتصال دیباگ برقرار نشد؛ دوباره تلاش کن.",
            }

    pw_cm = async_playwright()
    pw = await pw_cm.__aenter__()
    try:
        try:
            browser = await asyncio.wait_for(
                pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}"), timeout=20.0
            )
        except Exception as exc:  # noqa: BLE001 - connect guard
            logger.warning("real-browser harvest: CDP connect to %s failed: %s", port, exc)
            return {
                "ok": False,
                "error": "cdp_connect_failed",
                "message": "اتصال به مرورگر برقرار نشد؛ دوباره تلاش کن.",
            }
        contexts = browser.contexts
        context = contexts[0] if contexts else await browser.new_context()
        waited = 0.0
        cookies: List[Dict[str, Any]] = []
        while waited < timeout:
            try:
                cookies = await context.cookies()
            except Exception:  # pragma: no cover - transient CDP guard
                cookies = []
            if verify_youtube_cookies(cookies_to_netscape(cookies))["logged_in"]:
                break
            await asyncio.sleep(poll_seconds)
            waited += poll_seconds
        text = cookies_to_netscape(cookies)
        result = verify_youtube_cookies(text)
        # For a connect_over_cdp browser, close() only disconnects (the real
        # window stays open so the operator keeps their session).
        try:
            await browser.close()
        except Exception:  # pragma: no cover - disconnect guard
            pass
        if not result["logged_in"]:
            return {
                "ok": False,
                "error": "not_signed_in",
                "message": "تا پایان زمان انتظار وارد نشدی؛ در همان پنجرهٔ بازشده وارد شو و دوباره تلاش کن.",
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
    finally:
        try:
            await pw_cm.__aexit__(None, None, None)
        except Exception:  # pragma: no cover - shutdown guard
            pass


async def harvest_youtube_cookies(
    *,
    profile_dir: Optional[Path] = None,
    timeout: int = 300,
    poll_seconds: float = 3.0,
) -> Dict[str, Any]:
    """Open YouTube in a real browser and save cookies after the user signs in.

    Honest and interactive: this launches a genuine system browser window (not a
    sandboxed webview), waits (bounded by ``timeout``) until a signed-in cookie
    appears, then writes the managed Netscape ``cookies.txt``.  It does not
    fabricate cookies; if the operator never signs in it times out and reports
    so.  A Playwright persistent context is used only as a fallback when no
    system browser is available.
    """

    if not playwright_available():
        return {"ok": False, "error": "playwright_unavailable", "message": "کتابخانهٔ Playwright نصب نیست."}
    from app.bot.services.pv_downloader import managed_cookies_path, write_managed_cookies

    folder = _harvest_profile_dir(profile_dir)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:  # pragma: no cover - disk guard
        return {"ok": False, "error": "profile_dir_failed", "message": f"ساخت پروفایل ناموفق بود: {exc}"}

    # Preferred path: a real, non-automation browser window (Google allows it).
    try:
        real = await _harvest_real_browser(folder=folder, timeout=timeout, poll_seconds=poll_seconds)
        if real is not None:
            return real
    except Exception as exc:  # pragma: no cover - guard
        logger.warning("real-browser harvest failed, falling back: %s", exc)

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
            await page.goto(_LOGIN_URL, wait_until="domcontentloaded", timeout=90000)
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


def _parse_worker_result(text: str) -> Dict[str, Any]:
    """Return the last JSON object printed by the harvest worker."""

    for line in reversed((text or "").strip().splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return {}


def _read_text(path: Optional[Path]) -> str:
    try:
        if path and Path(path).exists():
            return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:  # pragma: no cover - read guard
        pass
    return ""


def _harvest_supervise(
    proc: subprocess.Popen,
    timeout: int,
    out_path: Optional[Path] = None,
    err_path: Optional[Path] = None,
) -> None:
    """Wait for the out-of-process harvester and publish its result.

    A hard deadline guarantees the harvest state can never wedge on ``running``
    forever (e.g. a browser that stays alive keeps inherited handles open); on
    expiry the worker is killed and the operator is told to retry.  Worker
    output is captured to files (not pipes) for the same reason.
    """

    global _harvest_proc

    try:
        proc.wait(timeout=max(60.0, float(timeout) + 60.0))
        result = _parse_worker_result(_read_text(out_path))
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=10.0)
        except Exception:  # pragma: no cover - kill guard
            pass
        result = {
            "ok": False,
            "message": "برداشت کوکی بیش از حد طول کشید و متوقف شد؛ دوباره «ورود به یوتیوب» را بزن.",
        }
    except Exception:  # pragma: no cover - wait guard
        result = {}
    if not result:
        err = _read_text(err_path).strip().splitlines()[-1:] or [""]
        result = {
            "ok": False,
            "message": "کارگر برداشت کوکی بدون نتیجه پایان یافت.",
            "detail": err[0][-200:],
        }
    _harvest_state.update(
        running=False,
        ok=bool(result.get("ok")),
        message=str(
            result.get("message")
            or ("کوکی‌های ورود یوتیوب ذخیره شد." if result.get("ok") else "برداشت کوکی ناموفق بود.")
        ),
        auth_keys=result.get("auth_keys") or [],
    )
    with _harvest_lock:
        if _harvest_proc is proc:
            _harvest_proc = None


def harvest_running() -> bool:
    with _harvest_lock:
        proc = _harvest_proc
    return proc is not None and proc.poll() is None


def stop_harvest() -> None:
    """Terminate a running harvester (used on app shutdown)."""

    global _harvest_proc

    with _harvest_lock:
        proc = _harvest_proc
        _harvest_proc = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except Exception:  # pragma: no cover - kill guard
            pass


def start_harvest(*, timeout: int = 300) -> Dict[str, Any]:
    """Start the interactive harvester as an isolated worker *process*.

    The harvester is deliberately run out-of-process: its synchronous checks
    (DevTools readiness polling, browser launch) would otherwise block the
    asyncio event loop driving the dashboard for tens of seconds, which on
    Windows can wedge uvicorn's accept loop and make the whole app unreachable.
    A separate process keeps the server responsive no matter what the harvester
    does.  Idempotent: a second call while one is running is a no-op.
    """

    global _harvest_proc

    if harvest_running():
        return {"ok": True, "running": True, "message": "برداشت کوکی از قبل در حال اجراست."}
    if not playwright_available():
        return {"ok": False, "running": False, "message": "کتابخانهٔ Playwright نصب نیست."}

    cmd = [
        sys.executable,
        "-m",
        "app.bot.services.yt_login_worker",
        "--timeout",
        str(int(timeout)),
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    log_dir = _project_root() / "logs"
    out_path = log_dir / "harvest_worker.out"
    err_path = log_dir / "harvest_worker.err"
    stdout = stderr = subprocess.DEVNULL
    opened: List[Any] = []
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        stdout = open(out_path, "w", encoding="utf-8", errors="replace")
        stderr = open(err_path, "w", encoding="utf-8", errors="replace")
        opened = [stdout, stderr]
    except OSError:  # pragma: no cover - log guard
        stdout = stderr = subprocess.DEVNULL
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(_project_root()),
            stdout=stdout,
            stderr=stderr,
            creationflags=creationflags,
        )
    except Exception as exc:  # pragma: no cover - spawn guard
        for handle in opened:
            try:
                handle.close()
            except OSError:
                pass
        return {
            "ok": False,
            "running": False,
            "message": f"اجرای کارگر ورود یوتیوب ناموفق بود: {str(exc)[:200]}",
        }
    finally:
        for handle in opened:
            try:
                handle.close()
            except OSError:
                pass

    with _harvest_lock:
        _harvest_proc = proc
    _harvest_state.update(
        running=True,
        ok=None,
        message="پنجرهٔ مرورگر باز شد؛ وارد یوتیوب شو.",
        auth_keys=[],
    )
    threading.Thread(
        target=_harvest_supervise,
        args=(proc, int(timeout), out_path, err_path),
        daemon=True,
    ).start()
    return {"ok": True, "running": True, "message": "پنجرهٔ مرورگر باز شد؛ وارد یوتیوب شو."}
