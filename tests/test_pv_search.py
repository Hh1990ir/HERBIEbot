"""Offline tests for the PV topic-search fixes (Section 3).

No live yt-dlp/YouTube call is made: ``pv_downloader._run`` is replaced with a
fake that returns a flat-search JSON payload, so the real ``search`` filtering /
sorting / Shorts-tab logic is exercised.  ``apply_ratio`` is tested with a mocked
ffmpeg runner.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.bot.services import pv_downloader


def _patch_run(monkeypatch, entries, *, capture=None):
    async def _run(args, **kwargs):
        if capture is not None:
            capture.append(list(args))
        return 0, json.dumps({"entries": entries}), ""

    monkeypatch.setattr(pv_downloader, "_run", _run)
    monkeypatch.setattr(pv_downloader, "ytdlp_available", lambda: True)
    # These tests exercise the yt-dlp fallback path, so keep the browser topic
    # search out of the way (it is covered by its own test below).
    monkeypatch.setattr(pv_downloader, "search_browser_enabled", lambda: False)


def test_search_shorts_targets_shorts_tab(monkeypatch):
    entries = [
        {"id": f"s{i}", "url": f"https://www.youtube.com/shorts/s{i}", "title": f"گربه بامزه {i}",
         "duration": 30, "view_count": 1000 + i}
        for i in range(1, 6)
    ]
    cap: list = []
    _patch_run(monkeypatch, entries, capture=cap)
    res = asyncio.run(pv_downloader.search("گربه", kind="short", limit=5))
    assert res["ok"]
    # The real Shorts tab chip (Type=Shorts) is used — verified against live
    # YouTube; the old EgIYAQ code was the "short duration" filter instead.
    assert "sp=EgIQCQ" in cap[0][-1]
    assert res["entries"] and all(e["is_short"] for e in res["entries"])


def test_search_shorts_tab_tops_up_from_mixed(monkeypatch):
    """A thin Shorts-tab result is topped up from the mixed sweep (no dupes).

    Only real vertical Shorts (the ``/shorts/`` URL form) are kept — a brief
    regular (``youtu.be``) video is **not** a Short and must be excluded, even
    though it is under three minutes.
    """

    tab_entries = [
        {"id": "s1", "url": "https://www.youtube.com/shorts/s1", "title": "شورت یک",
         "duration": 30, "view_count": 5000},
    ]
    mixed_entries = [
        {"id": "s1", "url": "https://www.youtube.com/shorts/s1", "title": "شورت یک",
         "duration": 30, "view_count": 5000},
        {"id": "s2", "url": "https://www.youtube.com/shorts/s2", "title": "شورت دوم",
         "duration": 45, "view_count": 400},
        # Brief but a regular video (no /shorts/ URL) -> NOT a Short -> excluded.
        {"id": "r1", "url": "https://youtu.be/r1", "title": "کلیپ معمولی کوتاه",
         "duration": 60, "view_count": 900},
        {"id": "l1", "url": "https://youtu.be/l1", "title": "ویدیوی بلند",
         "duration": 700, "view_count": 90000},
    ]
    cap: list = []

    async def _run(args, **kwargs):
        cap.append(list(args))
        if len(cap) == 1:
            return 0, json.dumps({"entries": tab_entries}), ""
        return 0, json.dumps({"entries": mixed_entries}), ""

    monkeypatch.setattr(pv_downloader, "_run", _run)
    monkeypatch.setattr(pv_downloader, "ytdlp_available", lambda: True)
    res = asyncio.run(pv_downloader.search("گربه", kind="short", limit=5))
    assert res["ok"]
    ids = [e["id"] for e in res["entries"]]
    # Tab results first, then the real-Short top-up; the brief regular video and
    # the long video are both excluded (only /shorts/ URLs are real Shorts).
    assert ids == ["s1", "s2"]
    assert all("/shorts/" in str(e.get("url") or "") for e in res["entries"])


def test_search_drops_off_topic(monkeypatch):
    entries = [
        {"id": "a", "url": "https://youtu.be/a", "title": "گربه‌های خیابانی",
         "duration": 600, "view_count": 5000},
        {"id": "b", "url": "https://youtu.be/b", "title": "آموزش پایتون",
         "duration": 600, "view_count": 9000},
    ]
    _patch_run(monkeypatch, entries)
    res = asyncio.run(pv_downloader.search("گربه", limit=5))
    titles = [e["title"] for e in res["entries"]]
    assert "گربه‌های خیابانی" in titles
    assert "آموزش پایتون" not in titles


def test_search_sort_views_orders_and_drops_low(monkeypatch):
    entries = [
        {"id": str(i), "url": f"https://youtu.be/{i}", "title": f"گربه {i}",
         "duration": 600, "view_count": v}
        for i, v in enumerate([3, 10, 50, 200, 900, 5000])
    ]
    _patch_run(monkeypatch, entries)
    res = asyncio.run(pv_downloader.search("گربه", limit=10, sort="views"))
    views = [e["view_count"] for e in res["entries"]]
    assert views == sorted(views, reverse=True)
    # The single very-low-view item is dropped (never empty); the rest survive.
    assert min(views) >= 10


def test_search_min_views_filter(monkeypatch):
    entries = [
        {"id": str(i), "url": f"https://youtu.be/{i}", "title": f"گربه {i}",
         "duration": 600, "view_count": v}
        for i, v in enumerate([20, 100, 300, 5000])
    ]
    _patch_run(monkeypatch, entries)
    res = asyncio.run(pv_downloader.search("گربه", limit=10, sort="views", min_views=300))
    assert res["entries"]
    assert all(int(e["view_count"]) >= 300 for e in res["entries"])


def test_search_newest_sort(monkeypatch):
    entries = [
        {"id": "a", "url": "https://youtu.be/a", "title": "گربه الف",
         "duration": 600, "timestamp": 100},
        {"id": "b", "url": "https://youtu.be/b", "title": "گربه ب",
         "duration": 600, "timestamp": 300},
    ]
    _patch_run(monkeypatch, entries)
    res = asyncio.run(pv_downloader.search("گربه", limit=5, sort="newest"))
    assert [e["id"] for e in res["entries"]] == ["b", "a"]


def test_apply_ratio_original_is_noop(tmp_path):
    src = tmp_path / "v.mp4"
    src.write_bytes(b"x")
    res = asyncio.run(pv_downloader.apply_ratio(str(src), "original"))
    assert res["ok"] and res.get("unchanged")


def test_apply_ratio_runs_ffmpeg(tmp_path, monkeypatch):
    src = tmp_path / "v.mp4"
    src.write_bytes(b"x")

    async def fake_ffmpeg(args, *, timeout):
        out = Path(args[-1])
        out.write_bytes(b"y" * 16)
        return 0, "", ""

    monkeypatch.setattr(pv_downloader, "_run_ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(pv_downloader, "ffmpeg_available", lambda: True)
    res = asyncio.run(pv_downloader.apply_ratio(str(src), "1:1"))
    assert res["ok"] and res["file_name"] == "v-1x1.mp4"
    assert res["size"] == 16


# ---------------------------------------------------------------------------
# Browser topic search (the requested human-like flow) + yt-dlp fallback
# ---------------------------------------------------------------------------


def test_search_prefers_browser_topic_search(monkeypatch):
    """A shorts/long topic search runs through the browser first."""

    from app.bot.services import yt_search

    calls = {"run": 0}

    async def _run(args, **kwargs):
        calls["run"] += 1
        return 0, json.dumps({"entries": []}), ""

    async def fake_search_topic(query, *, kind="any", limit=20, **kwargs):
        assert kind == "short"
        return {
            "ok": True,
            "extractor": "youtube_browser",
            "entries": [
                {"index": 1, "id": "s1", "url": "https://www.youtube.com/shorts/s1",
                 "title": "گربه بامزه", "duration": 20, "is_short": True},
                {"index": 2, "id": "s2", "url": "https://www.youtube.com/shorts/s2",
                 "title": "گربه خسیس", "duration": 30, "is_short": True},
            ],
        }

    monkeypatch.setattr(pv_downloader, "_run", _run)
    monkeypatch.setattr(pv_downloader, "ytdlp_available", lambda: True)
    monkeypatch.setattr(pv_downloader, "search_browser_enabled", lambda: True)
    monkeypatch.setattr(yt_search, "search_topic", fake_search_topic)
    res = asyncio.run(pv_downloader.search("گربه", kind="short", limit=5))
    assert res["ok"]
    assert res["extractor"] == "youtube_browser"
    assert [e["id"] for e in res["entries"]] == ["s1", "s2"]
    assert calls["run"] == 0  # yt-dlp was not needed


def test_search_falls_back_to_ytdlp_when_browser_empty(monkeypatch):
    """When the browser finds nothing, the yt-dlp search is used instead."""

    from app.bot.services import yt_search

    entries = [
        {"id": "s1", "url": "https://www.youtube.com/shorts/s1", "title": "گربه بامزه",
         "duration": 25, "view_count": 100},
    ]
    cap: list = []

    async def _run(args, **kwargs):
        cap.append(list(args))
        return 0, json.dumps({"entries": entries}), ""

    async def empty_browser(query, *, kind="any", limit=20, **kwargs):
        return {"ok": True, "entries": []}

    monkeypatch.setattr(pv_downloader, "_run", _run)
    monkeypatch.setattr(pv_downloader, "ytdlp_available", lambda: True)
    monkeypatch.setattr(pv_downloader, "search_browser_enabled", lambda: True)
    monkeypatch.setattr(yt_search, "search_topic", empty_browser)
    res = asyncio.run(pv_downloader.search("گربه", kind="short", limit=5))
    assert res["ok"]
    assert res.get("extractor") != "youtube_browser"  # fell back to yt-dlp
    assert res["entries"] and all(e["is_short"] for e in res["entries"])
    assert cap  # yt-dlp was actually called


# ---------------------------------------------------------------------------
# Part-splitting for shorts / under-cap files (the requested capability)
# ---------------------------------------------------------------------------


def test_split_media_under_cap_not_forced_is_unchanged(tmp_path):
    """A file under the cap is left alone unless a split is forced."""

    src = tmp_path / "short.mp4"
    src.write_bytes(b"x" * 1024)
    res = asyncio.run(
        pv_downloader.split_media(str(src), duration=10.0, part_mode="auto")
    )
    assert res["ok"] and res["split"] is False
    assert res["parts"] == [str(src)]


def test_split_media_force_divides_under_cap_file(tmp_path, monkeypatch):
    """A forced split divides an under-cap file into the chosen part sizes."""

    src = tmp_path / "short.mp4"
    src.write_bytes(b"x" * (2 * 1024 * 1024))  # 2 MB, under the 20 MB cap

    async def fake_ffmpeg(args, *, timeout):
        out = Path(args[-1])
        out.parent.mkdir(parents=True, exist_ok=True)
        (out.parent / "part_001.mp4").write_bytes(b"y" * 16)
        (out.parent / "part_002.mp4").write_bytes(b"y" * 16)
        return 0, "", ""

    monkeypatch.setattr(pv_downloader, "_run_ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(pv_downloader, "ffmpeg_available", lambda: True)
    res = asyncio.run(
        pv_downloader.split_media(
            str(src), duration=4.0, part_mode="mb", part_mb=1, force=True
        )
    )
    assert res["ok"] and res["split"] is True
    assert len(res["parts"]) == 2


def test_split_media_force_but_fits_one_part_is_unchanged(tmp_path, monkeypatch):
    """Forcing a split on a file that already fits one part is a no-op."""

    src = tmp_path / "tiny.mp4"
    src.write_bytes(b"x" * 1024)

    async def fake_ffmpeg(args, *, timeout):  # pragma: no cover - must not run
        raise AssertionError("ffmpeg should not run for a single-part result")

    monkeypatch.setattr(pv_downloader, "_run_ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(pv_downloader, "ffmpeg_available", lambda: True)
    # part_mb (1 MB) >= file size (~1 KB) -> the whole file is one part.
    res = asyncio.run(
        pv_downloader.split_media(
            str(src), duration=10.0, part_mode="mb", part_mb=1, force=True
        )
    )
    assert res["ok"] and res["split"] is False
    assert res["parts"] == [str(src)]
