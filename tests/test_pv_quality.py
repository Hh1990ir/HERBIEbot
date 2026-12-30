"""Quality-exactness tests for the PV downloader (no network, no DB)."""

import json

from app.bot.services import pv_custom
from app.bot.services import pv_downloader


def _fmt(height: int) -> dict:
    return {
        "url": f"http://example.test/{height}",
        "mimeType": "video/mp4",
        "audioQuality": "AUDIO_QUALITY_MEDIUM",
        "height": height,
    }


def test_requested_height_maps_and_clamps():
    assert pv_downloader.requested_height("720", max_height=1080) == 720
    assert pv_downloader.requested_height("1080", max_height=1080) == 1080
    assert pv_downloader.requested_height("1080", max_height=480) == 480
    assert pv_downloader.requested_height("best", max_height=1080) is None
    assert pv_downloader.requested_height("audio", max_height=1080) is None


def test_format_selector_prefers_exact_then_nearest():
    sel = pv_downloader.format_selector("1080", max_height=1080)
    # The exact height is requested first; nearest-lower is the fallback.
    assert "height=1080" in sel
    assert "height<=1080" in sel

    # Default: one-step compensation (720 -> download 1080) so Eitaa's
    # re-compression lands on the requested 720.
    sel720 = pv_downloader.format_selector("720", max_height=1080)
    assert "height=1080" in sel720

    # With compensation off the exact requested height is used.
    exact = pv_downloader.format_selector("720", max_height=1080, compensate=False)
    assert "height=720" in exact
    assert "height=1080" not in exact

    # "best" keeps the ceiling behaviour and never pins an exact height.
    best = pv_downloader.format_selector("best", max_height=1080)
    assert "height=1080" not in best
    assert "height<=1080" in best


def test_download_attempts_fallback_keeps_requested_quality():
    attempts = pv_downloader._download_attempts(
        "https://youtu.be/abc", "o.%(ext)s", quality="720", max_height=1080
    )
    joined = [" ".join(argv) for argv in attempts]
    # Every attempt honours the compensated target 1080 (exact or nearest-lower);
    # none drops below it.
    assert all(("height=1080" in j or "height<=1080" in j) for j in joined)
    assert not any("height<=480" in j for j in joined)
    assert any("height=1080" in j for j in joined)


def test_pick_progressive_honours_requested_quality():
    player = {"streamingData": {"formats": [_fmt(1080), _fmt(720), _fmt(360)]}}
    assert pv_custom.pick_progressive_format(player, quality="720", max_height=1080)["height"] == 720
    assert pv_custom.pick_progressive_format(player, quality="360", max_height=1080)["height"] == 360
    assert pv_custom.pick_progressive_format(player, quality="best", max_height=1080)["height"] == 1080

    # If the video only has a higher progressive format, the exact request
    # honestly returns nothing instead of silently upscaling.
    only_1080 = {"streamingData": {"formats": [_fmt(1080)]}}
    assert pv_custom.pick_progressive_format(only_1080, quality="720", max_height=1080) is None


def test_selected_height_reads_info_json(tmp_path):
    folder = tmp_path / "dl"
    folder.mkdir()
    (folder / "abc.info.json").write_text(
        json.dumps({"requested_downloads": [{"height": 720}]}), encoding="utf-8"
    )
    assert pv_downloader._selected_height(folder, "abc") == 720

    folder2 = tmp_path / "dl2"
    folder2.mkdir()
    (folder2 / "x.info.json").write_text(json.dumps({"height": 480}), encoding="utf-8")
    assert pv_downloader._selected_height(folder2, None) == 480

    assert pv_downloader._selected_height(tmp_path, "missing") is None
