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
    """A thin Shorts-tab result is topped up from the mixed sweep (no dupes)."""

    tab_entries = [
        {"id": "s1", "url": "https://www.youtube.com/shorts/s1", "title": "شورت یک",
         "duration": 30, "view_count": 5000},
    ]
    mixed_entries = [
        {"id": "s1", "url": "https://www.youtube.com/shorts/s1", "title": "شورت یک",
         "duration": 30, "view_count": 5000},
        {"id": "s2", "url": "https://youtu.be/s2", "title": "شورت دوم",
         "duration": 45, "view_count": 400},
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
    # Tab results first, then the strict-short top-up; the long video is gone.
    assert ids == ["s1", "s2"]
    assert all(e["is_short"] for e in res["entries"])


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
