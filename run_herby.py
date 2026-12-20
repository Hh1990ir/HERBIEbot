"""Herby supervisor / watchdog.

Runs the FastAPI server (uvicorn) as a child process, restarts it when it
crashes, and queues a notification for every active Eitaa group (sent by the
Eitaa Web bridge through the signed-in account) when Herby goes down
unexpectedly.  The FastAPI app itself queues the "started" message on startup
and the "stopping" message on a graceful shutdown.

Usage:
    python run_herby.py                 # run + auto-restart
    python run_herby.py --no-restart    # run once
"""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)

logger = logging.getLogger("herby.watchdog")
logger.setLevel(logging.INFO)
if not logger.handlers:
    _fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    _fh = logging.FileHandler(LOG_DIR / "herby_watchdog.log", encoding="utf-8")
    _fh.setFormatter(_fmt)
    _sh = logging.StreamHandler(sys.stdout)
    _sh.setFormatter(_fmt)
    logger.addHandler(_fh)
    logger.addHandler(_sh)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def _sqlite_path() -> Path | None:
    url = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./herby.db")
    if not url.startswith("sqlite"):
        return None
    raw = url.split("///")[-1]
    path = Path(raw)
    if not path.is_absolute():
        path = (ROOT / path).resolve()
    return path


def _active_groups() -> list[tuple[str, str, str]]:
    """Return ``(group_id, telegram_id, title)`` for every active group."""

    path = _sqlite_path()
    if not path or not path.exists():
        return []
    try:
        con = sqlite3.connect(str(path))
        try:
            rows = con.execute(
                "SELECT id, telegram_id, title FROM groups WHERE is_active = 1"
            ).fetchall()
            return [
                (str(r[0]), str(r[1] or ""), str(r[2] or ""))
                for r in rows
                if r[0]
            ]
        finally:
            con.close()
    except Exception as exc:
        logger.warning("Could not read groups from %s: %s", path, exc)
        return []


def notify_groups(text: str) -> None:
    """Queue a status notification for the Eitaa Web bridge outbox."""

    groups = _active_groups()
    if not groups:
        logger.info("No active groups; skipping down notification.")
        return

    try:
        from app.bot.services.eitaa_bridge import enqueue_send
    except Exception as exc:  # pragma: no cover - the watchdog must keep working
        logger.warning("Outbox helper unavailable; cannot send notification: %s", exc)
        return

    queued = 0
    for group_id, telegram_id, title in groups:
        try:
            item = enqueue_send(group_id, text, chat_id=telegram_id or None)
            if item.get("queued"):
                queued += 1
                logger.info(
                    "Down notification queued for %s (%s)", title, telegram_id
                )
            else:
                logger.warning(
                    "Down notification queue failed for %s (%s): %s",
                    title,
                    telegram_id,
                    item.get("error"),
                )
        except Exception as exc:  # pragma: no cover - filesystem guard
            logger.warning("Down notification error for %s: %s", telegram_id, exc)
    logger.info("Down notification queued for %d/%d groups", queued, len(groups))


DOWN_TEXT = (
    "⚠️ هربی به‌طور غیرمنتظره متوقف شد!\n"
    "در حال راه‌اندازی مجدد هستم؛ لحظاتی دیگر برمی‌گردم."
)


def _maybe_start_bridge() -> None:
    """Optionally start the headless Eitaa Web bridge with the server.

    Only when ``EITAA_BRIDGE_AUTOSTART`` is true.  The bridge exits by itself if
    no Eitaa Web session has been saved yet; the user can always start it from
    the dashboard bridge card instead.
    """

    flag = (os.getenv("EITAA_BRIDGE_AUTOSTART") or "").strip().lower()
    if flag not in {"1", "true", "yes", "on"}:
        return
    try:
        from app.bot.services.eitaa_bridge import spawn_bridge

        result = spawn_bridge(login=False, headed=False)
        logger.info("Eitaa Web bridge autostart: %s", result)
    except Exception as exc:  # pragma: no cover - never break the watchdog
        logger.warning("Could not autostart the Eitaa Web bridge: %s", exc)


def run_once(host: str, port: int) -> int:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        host,
        "--port",
        str(port),
    ]
    logger.info("Starting Herby: %s", " ".join(cmd))
    proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env)
    _maybe_start_bridge()
    started = time.time()
    interrupted = False
    try:
        code = proc.wait()
    except KeyboardInterrupt:
        interrupted = True
        logger.info("Stopping Herby (Ctrl+C)…")
        try:
            code = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                code = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                code = proc.wait()
        if code not in (0, None):
            notify_groups("🔴 هربی متوقف شد. برای روشن کردن دوباره فایل start_herby.bat را اجرا کنید.")
        return 0

    runtime = time.time() - started
    logger.info("Herby exited with code %s after %.1fs", code, runtime)
    if code == 0 and not interrupted:
        return 0
    return code if isinstance(code, int) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Herby watchdog for Eitaa")
    parser.add_argument("--host", default=os.getenv("API_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("API_PORT", "8000")))
    parser.add_argument("--no-restart", action="store_true", help="Do not restart after exit")
    parser.add_argument("--delay", type=float, default=5.0, help="Seconds before restart")
    args = parser.parse_args()

    host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
    last_down_notice = 0.0
    attempts = 0

    while True:
        started = time.time()
        code = run_once(host, args.port)
        runtime = time.time() - started  # noqa: F841

        if args.no_restart:
            if code != 0:
                notify_groups(DOWN_TEXT)
            return code

        if code == 0:
            # Graceful shutdown (Ctrl+C or explicit stop): do not restart.
            logger.info("Herby stopped gracefully. Watchdog exiting.")
            return 0

        if runtime >= 60:
            attempts = 0
        attempts += 1
        now = time.time()
        # Avoid spamming groups during a tight crash loop.
        if runtime >= 15 or (now - last_down_notice) >= 300:
            notify_groups(DOWN_TEXT)
            last_down_notice = now

        delay = min(args.delay * attempts, 60.0)
        logger.info("Restarting Herby in %.1fs (attempt %d)…", delay, attempts)
        try:
            time.sleep(delay)
        except KeyboardInterrupt:
            logger.info("Watchdog stopped by user.")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
