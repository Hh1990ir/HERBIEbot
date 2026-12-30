"""Tests for the local Windows diagnostics utility ``HerbyDoctor.exe``.

The executable is a thin, honest front-end for ``app.bot.services.doctor``; these
tests exercise it only in its read-only ``--run --offline`` mode with an isolated
report directory, so they never touch the live ``herby.db``/``data``/``logs`` and
never make a network call.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
EXE = REPO_ROOT / "HerbyDoctor.exe"
SOURCE = REPO_ROOT / "scripts" / "herby_doctor.cs"


def _run(args, *, timeout=180):
    return subprocess.run(
        [str(EXE), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=str(REPO_ROOT),
    )


@pytest.fixture(scope="module")
def doctor_exe():
    if not EXE.exists():
        pytest.skip("HerbyDoctor.exe is not built")
    try:
        probe = _run(["--version"], timeout=20)
    except subprocess.TimeoutExpired:
        pytest.skip("HerbyDoctor.exe is an older build; rebuild it")
    if "HerbyDoctor" not in (probe.stdout or ""):
        pytest.skip("HerbyDoctor.exe does not support --version; rebuild it")
    return EXE


def test_version(doctor_exe):
    result = _run(["--version"])
    assert result.returncode == 0
    assert "HerbyDoctor" in result.stdout


def test_help(doctor_exe):
    result = _run(["--help"])
    assert result.returncode == 0
    assert "--run" in result.stdout


def test_offline_run_writes_report(doctor_exe, tmp_path):
    out = tmp_path / "reports"
    result = _run(["--run", "--offline", "--out", str(out)])
    assert result.returncode == 0, result.stderr
    reports = list((out / "logs").glob("herby_doctor_*.txt"))
    assert reports, "the doctor report file was not written"
    text = reports[0].read_text(encoding="utf-8")
    assert "HERBY Doctor" in text
    jsons = list((out / "logs").glob("herby_doctor_*.json"))
    assert jsons, "the doctor JSON report was not written"


def test_source_contains_markers():
    text = SOURCE.read_text(encoding="utf-8")
    for marker in ("DoctorForm", "--offline", "--tests", "--version", "app.bot.services.doctor"):
        assert marker in text, f"missing marker: {marker}"
