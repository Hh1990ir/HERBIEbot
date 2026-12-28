"""Tests for the local Windows control utility ``HerbyControl.exe``.

They exercise the executable only in its read-only self-test mode
(``--selftest --offline``) against a temporary project root, so they never touch
the live ``herby.db``/``data``/``logs``, never start/stop the server or bridge
and never make network calls.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
EXE = REPO_ROOT / "HerbyControl.exe"
SOURCE = REPO_ROOT / "scripts" / "herby_control.cs"

REQUIRED_KEYS = {
    "version",
    "mode",
    "root",
    "env_file_exists",
    "python_exists",
    "run_herby_exists",
    "logs_writable",
    "api_port",
    "ollama_model",
    "result",
}


def _run(args, *, timeout=90):
    return subprocess.run(
        [str(EXE), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


@pytest.fixture(scope="module")
def control_exe():
    """Return the built exe, skipping when it is missing or an older build.

    An older ``HerbyControl.exe`` does not understand ``--version``/``--offline``
    and would open its window and block, so a short probe with a timeout gates
    the whole module.
    """
    if not EXE.exists():
        pytest.skip("HerbyControl.exe is not built")
    try:
        probe = _run(["--version"], timeout=20)
    except subprocess.TimeoutExpired:
        pytest.skip("HerbyControl.exe is an older build; rebuild it to run these tests")
    if "HerbyControl" not in (probe.stdout or ""):
        pytest.skip("HerbyControl.exe does not support --version; rebuild it")
    return EXE


def _write_fake_root(root: Path) -> None:
    (root / ".venv" / "Scripts").mkdir(parents=True, exist_ok=True)
    (root / "run_herby.py").write_text("# test\n", encoding="utf-8")
    (root / ".venv" / "Scripts" / "python.exe").write_text("x", encoding="utf-8")
    (root / ".env").write_text(
        "API_HOST=0.0.0.0\n"
        "API_PORT=9123\n"
        'OLLAMA_MODEL="x:y"\n'
        "OLLAMA_BASE_URL='http://127.0.0.1:11555'\n"
        "OLLAMA_ENABLED=false\n",
        encoding="utf-8",
    )


def test_version(control_exe):
    result = _run(["--version"])
    assert result.returncode == 0
    assert "HerbyControl" in result.stdout


def test_offline_selftest_reports_env_and_writes_files(control_exe, tmp_path):
    _write_fake_root(tmp_path)
    result = _run(
        ["--selftest", "--offline", "--root", str(tmp_path), "--out", str(tmp_path)]
    )
    assert result.returncode == 0, result.stderr

    txt = (tmp_path / "herby_control_selftest.txt").read_text(encoding="utf-8")
    data = dict(
        line.split("=", 1) for line in txt.splitlines() if "=" in line
    )

    assert REQUIRED_KEYS <= set(data)
    assert data["mode"] == "offline"
    # .env parsing, including quoted values
    assert data["api_port"] == "9123"
    assert data["ollama_model"] == "x:y"
    assert data["ollama_base"] == "http://127.0.0.1:11555"
    assert data["ollama_enabled"] == "False"
    # filesystem facts
    assert data["python_exists"] == "True"
    assert data["run_herby_exists"] == "True"
    assert data["env_file_exists"] == "True"
    assert data["result"] == "offline"
    # offline mode must not perform any network probe
    assert data["server_check"] == "skipped"
    assert data["bridge_check"] == "skipped"
    assert data["ollama_check"] == "skipped"

    js = json.loads((tmp_path / "herby_control_selftest.json").read_text(encoding="utf-8"))
    assert js["api_port"] == "9123"
    assert js["mode"] == "offline"
    assert js["result"] == "offline"


def test_selftest_default_out_dir_is_root_logs(control_exe, tmp_path):
    _write_fake_root(tmp_path)
    result = _run(["--selftest", "--offline", "--root", str(tmp_path)])
    assert result.returncode == 0
    assert (tmp_path / "logs" / "herby_control_selftest.txt").exists()


def test_missing_env_still_reports_cleanly(control_exe, tmp_path):
    # No .env and no venv: the self-test must still complete and report honestly.
    result = _run(
        ["--selftest", "--offline", "--root", str(tmp_path), "--out", str(tmp_path)]
    )
    assert result.returncode == 0
    txt = (tmp_path / "herby_control_selftest.txt").read_text(encoding="utf-8")
    data = dict(line.split("=", 1) for line in txt.splitlines() if "=" in line)
    assert data["env_file_exists"] == "False"
    assert data["python_exists"] == "False"
    assert data["api_port"] == "8000"  # built-in default


def test_source_contains_redesign_markers():
    text = SOURCE.read_text(encoding="utf-8")
    for marker in ("SwitchToggle", "LogConsole", "HeaderBar", "StatusCard", "--offline", "--version"):
        assert marker in text, f"missing marker: {marker}"
