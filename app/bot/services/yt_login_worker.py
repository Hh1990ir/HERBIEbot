"""Out-of-process worker that runs the Playwright YouTube cookie harvester.

Kept in a separate process on purpose: the harvester's synchronous DevTools
readiness polling (``_cdp_ready``) and browser launch would otherwise block the
app's asyncio event loop for tens of seconds, which on Windows can wedge
uvicorn's accept loop and make the whole dashboard unreachable (the app then
looks "closed").  Running it here keeps the server fully responsive no matter
what the harvester does.

Prints a single JSON result object (``ensure_ascii`` so any stdout encoding
works) to stdout on completion; nothing else is printed there.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import threading
import time


def _start_watchdog(limit_seconds: float) -> None:
    """Force-exit if the harvester wedges, so the process can never hang."""

    def _kill() -> None:
        time.sleep(limit_seconds)
        os._exit(3)

    threading.Thread(target=_kill, daemon=True).start()


def main(argv=None) -> int:
    # The harvest logs (browser launch, CDP readiness) are useful diagnostics;
    # send them to stderr so the parent can surface them on failure.
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    parser = argparse.ArgumentParser(description="HERBY YouTube cookie harvester worker")
    parser.add_argument("--timeout", type=int, default=300, help="Seconds to wait for sign-in")
    parser.add_argument("--poll", type=float, default=3.0, help="Cookie poll interval (seconds)")
    parser.add_argument("--profile-dir", default="", help="Optional browser profile directory")
    args = parser.parse_args(argv)

    # Hard ceiling: sign-in wait plus generous slack for browser/CDP overhead.
    _start_watchdog(max(90.0, float(args.timeout) + 120.0))

    try:
        from app.bot.services.downloader_plugins import harvest_youtube_cookies
    except Exception as exc:  # pragma: no cover - import guard
        print(json.dumps({"ok": False, "error": "import_failed", "message": f"بارگذاری برداشت‌کننده ناموفق بود: {exc}"}, ensure_ascii=True))
        return 1

    from pathlib import Path

    profile_dir = Path(args.profile_dir) if args.profile_dir.strip() else None

    try:
        result = asyncio.run(
            harvest_youtube_cookies(
                profile_dir=profile_dir,
                timeout=args.timeout,
                poll_seconds=args.poll,
            )
        )
    except Exception as exc:  # pragma: no cover - runtime guard
        result = {
            "ok": False,
            "error": "harvest_failed",
            "message": f"برداشت کوکی ناموفق بود: {str(exc)[:200]}",
        }

    if not isinstance(result, dict):
        result = {"ok": False, "message": "نتیجهٔ نامعتبر از برداشت‌کننده."}
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
