"""Tests for the browser-based YouTube channel reader + its PV integration.

No live browser/network call is made: the Playwright driver is monkeypatched and
only the pure helpers (count parsing, entry mapping, cookie parsing) and the
fallback wiring are exercised.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.bot.services import pv_downloader, yt_channel


# --- pure parsing -----------------------------------------------------------


def test_parse_count_text_variants():
    assert yt_channel.parse_count_text("3,032 videos") == 3032
    assert yt_channel.parse_count_text("3.03K videos") == 3030
    assert yt_channel.parse_count_text("1.2M videos") == 1_200_000
    assert yt_channel.parse_count_text("۳٬۰۳۲ ویدیو") == 3032
    assert yt_channel.parse_count_text("2 هزار ویدیو") == 2000
    assert yt_channel.parse_count_text("۵۰۰ شورت") == 500
    # Not a post count -> honest None (never guesses).
    assert yt_channel.parse_count_text("1,234,567 subscribers") is None
    assert yt_channel.parse_count_text("1.2M views") is None
    assert yt_channel.parse_count_text("No videos") is None
    assert yt_channel.parse_count_text("") is None


def test_rows_to_entries_marks_shorts():
    rows = [
        {"id": "abc12345678", "href": "https://www.youtube.com/shorts/abc12345678", "title": "شورت"},
        {"id": "xyz12345678", "href": "https://www.youtube.com/watch?v=xyz12345678", "title": "ویدیو"},
    ]
    entries = yt_channel._rows_to_entries(rows)
    assert [e["is_short"] for e in entries] == [True, False]
    assert entries[0]["index"] == 1 and entries[1]["index"] == 2
    assert entries[0]["url"].endswith("/shorts/abc12345678")


def test_managed_cookies_parse(tmp_path, monkeypatch):
    cookie_file = tmp_path / "pv_cookies.txt"
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1900000000\tSID\tabc\n"
        "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\txyz\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(pv_downloader, "managed_cookies_path", lambda: cookie_file)
    cookies = yt_channel._managed_cookies()
    names = {c["name"] for c in cookies}
    assert names == {"SID", "LOGIN_INFO"}
    assert any(c["httpOnly"] for c in cookies)


# --- probe_channel guards ---------------------------------------------------


def test_probe_channel_rejects_non_youtube():
    res = asyncio.run(yt_channel.probe_channel("https://vimeo.com/123"))
    assert res["ok"] is False and res["error"] == "not_youtube"


def test_probe_channel_unavailable(monkeypatch):
    monkeypatch.setattr(yt_channel, "available", lambda: False)
    res = asyncio.run(yt_channel.probe_channel("https://www.youtube.com/@x"))
    assert res["ok"] is False and res["error"] == "playwright_unavailable"


# --- pv_downloader.probe_kind integration -----------------------------------


def _entries(n=5, short=True):
    return [
        {
            "index": i,
            "id": f"v{i:04d}",
            "url": ("https://www.youtube.com/shorts/" if short else "https://youtu.be/") + f"v{i:04d}",
            "title": f"پست {i}",
            "duration": None,
            "is_short": short,
        }
        for i in range(1, n + 1)
    ]


def test_probe_kind_count_only_falls_back_to_ytdlp(monkeypatch):
    async def _browse(_target, *, key, cap):
        return {"ok": True, "header_count": 3032, "entries": []}

    async def _probe(_target, *, limit=None):
        return {"ok": True, "kind": "playlist", "title": "کانال", "entries": _entries(4)}

    monkeypatch.setattr(pv_downloader, "_browse_channel", _browse)
    monkeypatch.setattr(pv_downloader, "probe", _probe)

    out = asyncio.run(pv_downloader.probe_kind("https://www.youtube.com/@X/shorts", kind="any", limit=0))
    assert out["ok"] is True
    assert out["header_count"] == 3032
    assert out.get("extractor") != "youtube_browser"
    assert out["capped"] is False


def test_probe_kind_uses_browser_entries_for_window(monkeypatch):
    async def _browse(_target, *, key, cap):
        assert cap == 5
        return {"ok": True, "header_count": 3032, "entries": _entries(5)}

    async def _probe(_target, *, limit=None):  # must not be called
        raise AssertionError("yt-dlp probe should not run when the browser lists the range")

    monkeypatch.setattr(pv_downloader, "_browse_channel", _browse)
    monkeypatch.setattr(pv_downloader, "probe", _probe)

    out = asyncio.run(pv_downloader.probe_kind("https://www.youtube.com/@X/shorts", kind="short", limit=5))
    assert out["extractor"] == "youtube_browser"
    assert len(out["entries"]) == 5 and all(e["is_short"] for e in out["entries"])


def test_probe_kind_browser_failure_falls_back(monkeypatch):
    async def _browse(_target, *, key, cap):
        return None  # browser could not read the page

    async def _probe(_target, *, limit=None):
        return {"ok": True, "kind": "playlist", "title": "کانال", "entries": _entries(3)}

    monkeypatch.setattr(pv_downloader, "_browse_channel", _browse)
    monkeypatch.setattr(pv_downloader, "probe", _probe)

    out = asyncio.run(pv_downloader.probe_kind("https://www.youtube.com/@X", kind="any", limit=3))
    assert out["ok"] is True and len(out["entries"]) == 3
    assert "header_count" not in out


def test_probe_kind_missing_tab_falls_back_to_base(monkeypatch):
    async def _browse(_target, *, key, cap):
        return None  # no browser available

    async def _probe(target, *, limit=None):
        if target.rstrip("/").endswith("/videos"):
            return {"ok": False, "error": "probe_failed", "message": "no videos tab"}
        return {"ok": True, "kind": "playlist", "title": "کانال", "entries": _entries(3, short=False)}

    monkeypatch.setattr(pv_downloader, "_browse_channel", _browse)
    monkeypatch.setattr(pv_downloader, "probe", _probe)

    # A shorts-only channel asked for long videos: the /videos tab fails, so the
    # base channel is enumerated instead of returning an error.
    out = asyncio.run(pv_downloader.probe_kind("https://www.youtube.com/@X", kind="long", limit=0))
    assert out["ok"] is True
    assert len(out["entries"]) == 3
    assert out["header_count"] == 3


def test_channel_post_count_full_enumeration(monkeypatch):
    async def _probe(_target, *, limit=None):
        assert limit == 0  # must enumerate the whole channel
        return {"ok": True, "kind": "playlist", "entries": _entries(5)}

    monkeypatch.setattr(pv_downloader, "channel_browser_enabled", lambda: False)
    monkeypatch.setattr(pv_downloader, "probe", _probe)

    res = asyncio.run(pv_downloader.channel_post_count("https://www.youtube.com/@X"))
    assert res["ok"] is True and res["count"] == 5 and res["source"] == "ytdlp"
    # Non-channel URLs are refused (never launches a browser / enumeration).
    assert asyncio.run(pv_downloader.channel_post_count("https://youtu.be/abc"))["ok"] is False


def test_kind_menu_shows_total_count():
    from app.bot.services import private_chat as pv

    assert "3032" in pv._kind_menu_text(SimpleNamespace(entries={"header_count": 3032}))
    assert "3032" not in pv._kind_menu_text(SimpleNamespace(entries={}))


def test_kind_menu_shows_both_counts():
    from app.bot.services import private_chat as pv

    text = pv._kind_menu_text(
        SimpleNamespace(entries={"long_count": 22, "short_count": 1030})
    )
    assert "22" in text and "1030" in text
    assert "ویدیوی بلند" in text and "شورت" in text
    # A genuine zero is shown honestly (not hidden as "absent").
    zero = pv._kind_menu_text(SimpleNamespace(entries={"long_count": 0, "short_count": 3032}))
    assert "0 ویدیوی بلند" in zero and "3032 شورت" in zero


def test_channel_kind_counts_browser(monkeypatch):
    async def _probe_channel(target, *, kind="any", limit=None):
        if target.endswith("/videos"):
            return {"ok": True, "header_count": 22, "entries": []}
        if target.endswith("/shorts"):
            return {"ok": True, "header_count": 1030, "entries": []}
        return {"ok": True, "header_count": 1052, "entries": []}

    monkeypatch.setattr(pv_downloader, "channel_browser_enabled", lambda: True)
    monkeypatch.setattr(yt_channel, "available", lambda: True)
    monkeypatch.setattr(yt_channel, "probe_channel", _probe_channel)

    res = asyncio.run(
        pv_downloader.channel_kind_counts("https://www.youtube.com/@RabbityOfficial")
    )
    assert res == {"ok": True, "long": 22, "short": 1030}


def test_channel_kind_counts_ytdlp_fallback(monkeypatch):
    async def _probe_kind(url, *, kind="any", limit=None):
        assert limit == 0  # must enumerate each tab fully to count it
        if kind == "long":
            return {"ok": True, "entries": _entries(22, short=False)}
        if kind == "short":
            return {"ok": True, "entries": _entries(1030)}
        return {"ok": True, "entries": []}

    monkeypatch.setattr(pv_downloader, "channel_browser_enabled", lambda: False)
    monkeypatch.setattr(pv_downloader, "probe_kind", _probe_kind)

    res = asyncio.run(
        pv_downloader.channel_kind_counts("https://www.youtube.com/@RabbityOfficial")
    )
    assert res == {"ok": True, "long": 22, "short": 1030}
    # Non-channel URLs are refused (never launches a browser / enumeration).
    assert asyncio.run(pv_downloader.channel_kind_counts("https://youtu.be/abc"))["ok"] is False


def test_probe_limit_zero_not_truncated(monkeypatch):
    import json

    async def _run(args, *, timeout=None):
        entries = [
            {"id": f"v{i:04d}", "url": f"https://youtu.be/v{i:04d}", "title": f"p{i}"}
            for i in range(1, 260)
        ]
        return 0, json.dumps({"_type": "playlist", "entries": entries}), ""

    monkeypatch.setattr(pv_downloader, "ytdlp_available", lambda: True)
    monkeypatch.setattr(pv_downloader, "_run_with_cookie_fallback", _run)

    # limit=0 must return the whole list, never silently cut to PV_DOWNLOAD_MAX_ITEMS.
    full = asyncio.run(pv_downloader.probe("https://www.youtube.com/@X", limit=0))
    assert full["ok"] is True and len(full["entries"]) == 259
    # A positive limit still truncates to that many.
    five = asyncio.run(pv_downloader.probe("https://www.youtube.com/@X", limit=5))
    assert len(five["entries"]) == 5


def test_looks_like_channel_url():
    assert pv_downloader._looks_like_channel_url("https://www.youtube.com/@SinshinTV")
    assert pv_downloader._looks_like_channel_url("https://www.youtube.com/@SinshinTV/shorts")
    assert pv_downloader._looks_like_channel_url("https://www.youtube.com/channel/UCabc123/videos")
    assert not pv_downloader._looks_like_channel_url("https://www.youtube.com/watch?v=abc123")
    assert not pv_downloader._looks_like_channel_url("https://youtu.be/abc123")
    assert not pv_downloader._looks_like_channel_url("https://www.youtube.com/shorts/abc123")
    assert not pv_downloader._looks_like_channel_url("https://vimeo.com/123")


def test_range_menu_shows_header_count():
    from app.bot.services import private_chat as pv

    request = SimpleNamespace(
        entries={
            "entries": _entries(800),
            "enum_all": False,
            "header_count": 3032,
        }
    )
    text = pv._range_menu_text(request)
    assert "3032" in text and "800" in text
    assert "یوتیوب" in text
