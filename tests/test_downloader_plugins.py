"""Offline tests for the downloader plugin system (YouTube auth/POT provider).

No browser, network or pip install runs here: the Playwright harvester and the
pip installer are exercised only through mocked availability probes, and every
file path is the isolated temp ``PV_DOWNLOAD_DIR`` set up by ``conftest``.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


def _login(client: TestClient) -> None:
    resp = client.post(
        "/dashboard/login", data={"secret": "test-secret"}, follow_redirects=False
    )
    assert resp.status_code == 303


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_verify_youtube_cookies_detects_login():
    from app.bot.services import downloader_plugins as dp

    signed_in = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabcdef\n"
        ".youtube.com\tTRUE\t/\tTRUE\t0\tHSID\tghijkl\n"
        ".youtube.com\tTRUE\t/\tFALSE\t0\tPREF\tf6=400\n"
    )
    result = dp.verify_youtube_cookies(signed_in)
    assert result["logged_in"] is True
    assert "SID" in result["auth_keys"]
    assert result["count"] == 3

    guest = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tFALSE\t0\tPREF\tf6=400\n"
        ".youtube.com\tTRUE\t/\tFALSE\t0\tCONSENT\tYES+\n"
    )
    guest_result = dp.verify_youtube_cookies(guest)
    assert guest_result["logged_in"] is False
    assert guest_result["auth_keys"] == []

    assert dp.verify_youtube_cookies("")["logged_in"] is False


def test_cookies_to_netscape_roundtrip():
    from app.bot.services import downloader_plugins as dp

    cookies = [
        {"name": "SID", "value": "v1", "domain": ".youtube.com", "path": "/", "secure": True, "expires": 0},
        {"name": "PREF", "value": "f6=400", "domain": ".youtube.com", "path": "/", "secure": False, "expires": 1700000000},
        {"name": "", "value": "ignored", "domain": ".youtube.com", "path": "/"},
    ]
    text = dp.cookies_to_netscape(cookies)
    assert text.startswith("# Netscape HTTP Cookie File")
    assert ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tv1" in text
    assert ".youtube.com\tTRUE\t/\tFALSE\t1700000000\tPREF\tf6=400" in text
    assert "ignored" not in text
    assert dp.verify_youtube_cookies(text)["logged_in"] is True


def test_pot_extractor_args_and_download_command(monkeypatch):
    from app.bot.services import downloader_plugins as dp
    from app.bot.services import pv_downloader

    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_URL", "", raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_SCRIPT", "", raising=False)
    dp.write_overrides({})  # clear any override from another test
    assert dp.pot_extractor_args() == []
    assert dp.pot_provider_configured() is False

    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_URL", "http://127.0.0.1:4416", raising=False)
    args = dp.pot_extractor_args()
    assert args == ["youtubepot-bgutilhttp:base_url=http://127.0.0.1:4416"]

    argv = pv_downloader.download_command(
        "https://www.youtube.com/watch?v=abc", "out.%(ext)s", quality="best"
    )
    assert "youtubepot-bgutilhttp:base_url=http://127.0.0.1:4416" in argv
    # A non-YouTube URL never carries the YouTube POT extractor arg.
    other = pv_downloader.download_command(
        "https://vimeo.com/123", "out.%(ext)s", quality="best"
    )
    assert not any("youtubepot-bgutil" in a for a in other)

    # Script provider is threaded through too.
    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_URL", "", raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_SCRIPT", r"C:\srv\generate_once.js", raising=False)
    assert dp.pot_extractor_args() == [r"youtubepot-bgutilscript:script_path=C:\srv\generate_once.js"]
    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_SCRIPT", "", raising=False)


def test_pot_provider_override_roundtrip(monkeypatch):
    from app.bot.services import downloader_plugins as dp

    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_URL", "", raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_SCRIPT", "", raising=False)
    assert dp.set_pot_provider(url="http://host:4416", script="")["ok"] is True
    assert dp.pot_provider_url() == "http://host:4416"
    assert dp.overrides_path().is_file()
    # Env wins over the override when both are present.
    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_URL", "http://env:1", raising=False)
    assert dp.pot_provider_url() == "http://env:1"
    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_URL", "", raising=False)
    assert dp.set_pot_provider(url="", script="")["ok"] is True
    assert dp.pot_provider_url() == ""


def test_plugin_status_shape(monkeypatch):
    from app.bot.services import downloader_plugins as dp

    keys = [p["key"] for p in dp.plugin_status()]
    assert keys[0] == "ytdlp"  # configured priority order
    assert "pot_provider" in keys and "custom" in keys
    pot = [p for p in dp.plugin_status() if p["key"] == "pot_provider"][0]
    assert "available" in pot and "configured" in pot


def test_start_harvest_without_playwright(monkeypatch):
    from app.bot.services import downloader_plugins as dp

    monkeypatch.setattr(dp, "playwright_available", lambda: False)
    result = dp.start_harvest()
    assert result["ok"] is False
    assert result["running"] is False


def test_install_pot_plugin_already_installed(monkeypatch):
    import asyncio

    from app.bot.services import downloader_plugins as dp

    monkeypatch.setattr(dp, "pot_plugin_installed", lambda: True)
    result = asyncio.run(dp.install_pot_plugin())
    assert result["ok"] is True
    assert result.get("already") is True


# ---------------------------------------------------------------------------
# Dashboard API
# ---------------------------------------------------------------------------


def test_plugins_api_roundtrip(monkeypatch):
    from app.bot.services import downloader_plugins as dp

    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_URL", "", raising=False)
    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_PROVIDER_SCRIPT", "", raising=False)
    dp.write_overrides({})

    with TestClient(app) as client:
        _login(client)
        listed = client.get("/api/private/plugins")
        assert listed.status_code == 200, listed.text
        body = listed.json()
        keys = [p["key"] for p in body["plugins"]]
        assert "ytdlp" in keys and "pot_provider" in keys
        assert "harvest" in body and "cookies" in body
        assert "pot_server" in body

        saved = client.post(
            "/api/private/plugins/pot-provider",
            json={"url": "http://127.0.0.1:4416", "script": ""},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["provider_url"] == "http://127.0.0.1:4416"

        # Read-only harvest status endpoint must never open a browser.
        status = client.get("/api/private/cookies/harvest")
        assert status.status_code == 200
        assert status.json()["ok"] is True

        # Cookies status now reports whether the stored cookies are logged in.
        cookies = client.get("/api/private/cookies").json()
        assert "logged_in" in cookies

    # Clean up the override so other tests start from a clean slate.
    dp.write_overrides({})


# ---------------------------------------------------------------------------
# Local bgutil provider server (pure, no real Node process)
# ---------------------------------------------------------------------------


def test_pot_server_status_and_start_without_build(tmp_path, monkeypatch):
    import asyncio

    from app.bot.services import downloader_plugins as dp

    monkeypatch.setattr(dp, "pot_server_dir", lambda: tmp_path / "no-server")
    monkeypatch.setattr(dp, "pot_server_running", lambda port=None: False)
    # No build/main.js in a fresh dir -> honest "not built".
    dp.stop_pot_server()  # make sure nothing managed lingers
    status = dp.pot_server_status()
    assert status["built"] is False
    assert status["running"] is False
    result = asyncio.run(dp.start_pot_server(wait_seconds=1.0))
    assert result["ok"] is False
    assert "ساخته نشده" in result["message"]


def test_ensure_pot_server_respects_autostart(monkeypatch):
    import asyncio

    from app.bot.services import downloader_plugins as dp

    monkeypatch.setattr(settings, "PV_DOWNLOAD_POT_AUTOSTART", False, raising=False)
    result = asyncio.run(dp.ensure_pot_server())
    assert result["ok"] is True
    assert result.get("skipped") is True


def test_pot_debug_port_and_cdp_probe(monkeypatch):
    from app.bot.services import downloader_plugins as dp

    port = dp._pick_debug_port()
    assert isinstance(port, int) and 1024 < port < 65536
    # A port with nothing listening is reported not-ready quickly.
    assert dp._cdp_ready(1, timeout=0.4) is False
    browser = dp._find_browser()
    assert browser is None or isinstance(browser, str)


def test_pot_server_api_roundtrip(tmp_path, monkeypatch):
    from app.bot.services import downloader_plugins as dp

    monkeypatch.setattr(dp, "pot_server_dir", lambda: tmp_path / "no-server")
    monkeypatch.setattr(dp, "pot_server_running", lambda port=None: False)

    with TestClient(app) as client:
        _login(client)
        started = client.post("/api/private/plugins/pot-server/start")
        assert started.status_code == 200, started.text
        body = started.json()
        assert body["ok"] is False  # nothing built in the temp dir
        assert "server" in body and body["server"]["built"] is False

        stopped = client.post("/api/private/plugins/pot-server/stop")
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["server"]["running"] is False

