"""Full self-test + diagnostics for HERBY (health + real capability checks).

This module powers ``HerbyDoctor.exe`` / ``python -m app.bot.services.doctor``:
it inspects the local installation and reports an **honest** pass/warn/fail for
each area (environment, database, app server, local Ollama, Eitaa bridge, PV
chat/downloader and the core feature modules) and can optionally run the offline
``pytest`` suite as the "full capability test".

Nothing here is faked: every check reads real files/DB/HTTP and reports the
truth.  The only network calls are a local ``/health`` probe, a local Ollama
``/api/tags`` probe (both safe GETs, both skipped with ``--offline``) and, when
asked, the local ``pytest`` run.  No Eitaa action is ever performed.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

OK = "ok"
WARN = "warn"
FAIL = "fail"
SKIP = "skip"

ICONS = {OK: "✅", WARN: "⚠️", FAIL: "❌", SKIP: "⏭️"}
LABELS = {OK: "سالم", WARN: "هشدار", FAIL: "خطا", SKIP: "رد شد"}

_STATUS_RANK = {OK: 0, SKIP: 1, WARN: 2, FAIL: 3}


def repo_root() -> Path:
    """Return the HERBY repository root (``.../app/bot/services/doctor.py``)."""

    return Path(__file__).resolve().parents[3]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check(name: str, status: str, detail: str, hint: str = "") -> Dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, "hint": hint}


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------


def check_environment(root: Path) -> List[Dict[str, Any]]:
    checks: List[Dict[str, Any]] = []
    py = sys.version.split()[0]
    venv = sys.prefix
    in_venv = venv != getattr(sys, "base_prefix", venv)
    checks.append(
        _check(
            "پایتون",
            OK if sys.version_info >= (3, 11) else WARN,
            f"نسخهٔ {py} در «{venv}»" + ("" if in_venv else " (بدون venv)"),
            "" if in_venv else "بهتر است از .venv پروژه استفاده شود.",
        )
    )
    env_file = root / ".env"
    checks.append(
        _check(
            "فایل .env",
            OK if env_file.exists() else FAIL,
            f"{env_file}" if env_file.exists() else "فایل .env پیدا نشد.",
            "" if env_file.exists() else "از .env.example یک .env بساز.",
        )
    )
    logs = root / "logs"
    writable = False
    try:
        logs.mkdir(parents=True, exist_ok=True)
        probe = logs / ".doctor_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        writable = True
    except OSError:
        writable = False
    checks.append(
        _check(
            "پوشهٔ logs",
            OK if writable else FAIL,
            f"{logs} " + ("قابل نوشتن است." if writable else "قابل نوشتن نیست."),
            "" if writable else "دسترسی نوشتن پوشهٔ logs را بررسی کن.",
        )
    )
    return checks


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


def _sqlite_path(database_url: str) -> Optional[Path]:
    if not database_url or not database_url.startswith("sqlite"):
        return None
    tail = database_url.split("///", 1)[-1]
    if not tail or tail.startswith(":memory:"):
        return None
    return Path(tail)


def _alembic_head(root: Path) -> Optional[str]:
    """Compute the migration head from the alembic version files."""

    versions = root / "alembic" / "versions"
    revisions: Dict[str, Optional[str]] = {}
    if not versions.is_dir():
        return None
    for path in versions.glob("*.py"):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rev = re.search(r"^revision\s*=\s*[\"']([^\"']+)[\"']", text, re.M)
        down = re.search(r"^down_revision\s*=\s*(?:[\"']([^\"']+)[\"']|None)", text, re.M)
        if rev:
            revisions[rev.group(1)] = down.group(1) if down and down.group(1) else None
    if not revisions:
        return None
    downs = {value for value in revisions.values() if value}
    heads = [rev for rev in revisions if rev not in downs]
    return sorted(heads)[-1] if heads else None


def check_database(root: Path) -> List[Dict[str, Any]]:
    from app.core.config import settings

    checks: List[Dict[str, Any]] = []
    db_path = _sqlite_path(str(getattr(settings, "DATABASE_URL", "")))
    if db_path is None:
        checks.append(
            _check("دیتابیس", SKIP, "دیتابیس غیر-SQLite (PostgreSQL)؛ بررسی فایل رد شد.")
        )
        return checks
    if not db_path.exists():
        checks.append(
            _check("دیتابیس", FAIL, f"فایل دیتابیس پیدا نشد: {db_path}", "سرور را یک‌بار اجرا کن تا ساخته شود.")
        )
        return checks
    try:
        con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        checks.append(_check("دیتابیس", FAIL, f"اتصال به دیتابیس ناموفق: {exc}"))
        return checks
    try:
        cur = con.cursor()
        integrity = cur.execute("PRAGMA integrity_check").fetchone()
        integrity_ok = bool(integrity and integrity[0] == "ok")
        checks.append(
            _check(
                "یکپارچگی دیتابیس",
                OK if integrity_ok else FAIL,
                "integrity_check: " + (integrity[0] if integrity else "?"),
                "" if integrity_ok else "از backups/ یک نسخه بازگردان یا با alembic بررسی کن.",
            )
        )
        try:
            fk = cur.execute("PRAGMA foreign_key_check").fetchall()
        except sqlite3.Error:
            fk = []
        checks.append(
            _check("کلیدهای خارجی", OK if not fk else WARN, f"{len(fk)} نقض کلید خارجی")
        )
        revision = None
        try:
            revision = cur.execute("SELECT version_num FROM alembic_version").fetchone()
            revision = revision[0] if revision else None
        except sqlite3.Error:
            revision = None
        head = _alembic_head(root)
        mode = OK
        if revision is None:
            mode = WARN
        elif head and revision != head:
            mode = WARN
        checks.append(
            _check(
                "نسخهٔ مهاجرت (alembic)",
                mode,
                f"فعلی: {revision or '?'} | آخرین: {head or '?'}",
                "" if mode == OK else "اگر لازم است مهاجرت را (با پشتیبان) اعمال کن.",
            )
        )
        tables = cur.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table'"
        ).fetchone()[0]
        checks.append(_check("جدول‌ها", OK, f"{tables} جدول"))
        # Row-count snapshot (informational, honest).
        counts: Dict[str, int] = {}
        for table in (
            "groups",
            "private_chat_contacts",
            "private_chat_messages",
            "pv_download_requests",
            "pv_download_items",
            "processed_events",
        ):
            try:
                counts[table] = cur.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:
                continue
        checks.append(
            _check(
                "شمارش رکوردها",
                OK,
                "، ".join(f"{k}={v}" for k, v in counts.items()) or "—",
            )
        )
        # Duplicate dedup rows are the exact cause of the PV HTTP 500; they are
        # now tolerated, but surfacing them helps spot replayed messages.
        try:
            dups = cur.execute(
                "SELECT count(*) FROM ("
                " SELECT event_key FROM processed_events"
                " GROUP BY event_key HAVING count(*) > 1)"
            ).fetchone()[0]
        except sqlite3.Error:
            dups = 0
        checks.append(
            _check(
                "کلیدهای تکراری رویداد",
                WARN if dups else OK,
                f"{dups} کلید تکراری",
                "دیگر باعث خطای 500 نمی‌شود؛ فقط نشانهٔ تکرار پیام است." if dups else "",
            )
        )
    finally:
        con.close()
    return checks


# ---------------------------------------------------------------------------
# Local HTTP probes
# ---------------------------------------------------------------------------


def _http_get(url: str, timeout: float = 4.0) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 (local)
        raw = resp.read().decode("utf-8", errors="replace")
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def check_server(offline: bool) -> List[Dict[str, Any]]:
    settings_mod = importlib.import_module("app.core.config").settings
    port = int(getattr(settings_mod, "API_PORT", 8000) or 8000)
    if offline:
        return [_check("سرور برنامه", SKIP, "حالت آفلاین")]
    url = f"http://127.0.0.1:{port}/health"
    try:
        data = _http_get(url)
    except Exception as exc:  # noqa: BLE001 - report any failure honestly
        return [
            _check(
                "سرور برنامه",
                FAIL,
                f"{url} پاسخ نداد: {exc}",
                "پنل HerbyControl یا run_herby.py را اجرا کن.",
            )
        ]
    ok = isinstance(data, dict) and data.get("status") == "ok"
    return [
        _check(
            "سرور برنامه",
            OK if ok else WARN,
            f"/health روی پورت {port}: {data}",
        )
    ]


def check_ollama(offline: bool) -> List[Dict[str, Any]]:
    settings_mod = importlib.import_module("app.core.config").settings
    if offline:
        return [_check("Ollama (هوش محلی)", SKIP, "حالت آفلاین")]
    base = str(getattr(settings_mod, "OLLAMA_BASE_URL", "http://localhost:11434")).rstrip("/")
    model = str(getattr(settings_mod, "OLLAMA_MODEL", ""))
    try:
        data = _http_get(f"{base}/api/tags")
    except Exception as exc:  # noqa: BLE001
        return [
            _check(
                "Ollama (هوش محلی)",
                FAIL,
                f"{base} پاسخ نداد: {exc}",
                "Ollama را اجرا کن (ollama serve).",
            )
        ]
    names = []
    if isinstance(data, dict):
        names = [m.get("name") for m in (data.get("models") or []) if isinstance(m, dict)]
    found = any(str(n).split(":")[0] == model.split(":")[0] for n in names)
    return [
        _check(
            "Ollama (هوش محلی)",
            OK if found else WARN,
            f"مدل‌های موجود: {', '.join(str(n) for n in names) or '—'} | انتظار: {model}",
            "" if found else f"مدل {model} را با ollama pull نصب کن.",
        )
    ]


# ---------------------------------------------------------------------------
# Bridge + PV
# ---------------------------------------------------------------------------


def _age_seconds(iso: Any) -> Optional[float]:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds()


def check_bridge() -> List[Dict[str, Any]]:
    checks: List[Dict[str, Any]] = []
    bridge = importlib.import_module("app.bot.services.eitaa_bridge")
    try:
        state = bridge.read_bridge_state()
    except Exception as exc:  # noqa: BLE001
        return [_check("پل ایتا (Bridge)", FAIL, f"خواندن وضعیت ناموفق: {exc}")]
    if not state or not state.get("status"):
        checks.append(
            _check(
                "پل ایتا (Bridge)",
                WARN,
                "وضعیت پل خوانده نشد؛ پل در حال اجرا نیست.",
                "از داشبورد «ساخت/اجرای پل» یا HerbyControl استفاده کن.",
            )
        )
        return checks
    status = str(state.get("status"))
    age = _age_seconds(state.get("updated_at"))
    fresh = age is not None and age < 180
    checks.append(
        _check(
            "وضعیت پل",
            OK if status == "running" and fresh else WARN,
            f"status={status} | mode={state.get('mode')} | "
            f"آخرین به‌روزرسانی: {int(age) if age is not None else '?'} ثانیه پیش",
            "" if fresh else "پل به‌روز نیست؛ شاید بسته یا معلق است.",
        )
    )
    self_info = state.get("self") or {}
    logged = bool(self_info.get("id") or self_info.get("username"))
    checks.append(
        _check(
            "ورود حساب",
            OK if logged else WARN,
            f"self={self_info.get('name') or self_info.get('username') or '—'}",
            "" if logged else "در پنجرهٔ کروم پل، وارد حساب ایتا شو.",
        )
    )
    dialogs = state.get("dialogs") or []
    pv_dialogs = state.get("pv_dialogs") or []
    checks.append(
        _check(
            "گفتگوها",
            OK if pv_dialogs else WARN,
            f"{len(dialogs)} گروه/کانال، {len(pv_dialogs)} پیوی | "
            f"pv_enabled={state.get('pv_enabled')}",
        )
    )
    errors = state.get("errors") or []
    recent_errors = [
        e for e in errors if isinstance(e, dict) and (_age_seconds(e.get("at")) or 1e9) < 900
    ]
    checks.append(
        _check(
            "خطاهای اخیر پل (۱۵ دقیقه)",
            OK if not recent_errors else WARN,
            f"{len(recent_errors)} خطای اخیر" + (f" | نمونه: {recent_errors[-1].get('message')}" if recent_errors else ""),
            "اگر خطای تکراری 500/PEER_ID_INVALID دیدی، پیوی/گروه مشکل‌دار را بررسی کن." if recent_errors else "",
        )
    )
    try:
        backlog = bridge.read_outbox_items()
    except Exception:  # noqa: BLE001
        backlog = []
    checks.append(
        _check(
            "صف ارسال (outbox)",
            OK if len(backlog) < 20 else WARN,
            f"{len(backlog)} مورد در انتظار ارسال",
            "" if len(backlog) < 20 else "پل در حال ارسال است؟ اگر نه، پل را بررسی کن.",
        )
    )
    return checks


def check_private_chat() -> List[Dict[str, Any]]:
    checks: List[Dict[str, Any]] = []
    config_mod = importlib.import_module("app.core.config").settings
    db_path = _sqlite_path(str(getattr(config_mod, "DATABASE_URL", "")))
    if db_path is None or not db_path.exists():
        return [_check("پیوی‌ها", SKIP, "دیتابیس قابل بررسی نیست")]

    def _one(sql: str) -> Any:
        con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        try:
            row = con.execute(sql).fetchone()
            return row[0] if row else None
        except sqlite3.Error:
            return None
        finally:
            con.close()

    enabled = _one("SELECT enabled FROM private_chat_settings LIMIT 1")
    open_access = _one("SELECT open_access FROM private_chat_settings LIMIT 1")
    contacts = _one("SELECT count(*) FROM private_chat_contacts")
    blocked = _one("SELECT count(*) FROM private_chat_contacts WHERE blocked = 1")
    pending_items = _one(
        "SELECT count(*) FROM pv_download_items WHERE status IN ('pending','downloading','retrying')"
    )
    checks.append(
        _check(
            "تنظیمات پیوی",
            OK if enabled else WARN,
            f"enabled={enabled} | open_access={open_access} | کاربران={contacts} | مسدود={blocked}",
            "" if enabled else "برای دریافت پیوی، «پیوی‌ها» را در داشبورد روشن کن.",
        )
    )
    return checks


# ---------------------------------------------------------------------------
# Feature modules + downloader tooling
# ---------------------------------------------------------------------------


def check_features(root: Path) -> List[Dict[str, Any]]:
    checks: List[Dict[str, Any]] = []
    modules = {
        "قفل‌های گروه (locks)": "app.bot.services.locks",
        "قوانین (rules)": "app.bot.services.rules",
        "دستورات/زبان طبیعی": "app.bot.handlers.natural",
        "چت گروه (group_chat)": "app.bot.services.group_chat",
        "پیوی (private_chat)": "app.bot.services.private_chat",
        "دانلودر (pv_downloader)": "app.bot.services.pv_downloader",
        "اشتراک‌ها (subscriptions)": "app.bot.services.subscriptions",
        "بازی‌ها (games)": "app.bot.services.games",
        "ساخت تصویر (image_gen)": "app.bot.services.image_gen",
        "جستجوی وب (web)": "app.bot.services.web_services",
        "پل — سرویس (eitaa_bridge)": "app.bot.services.eitaa_bridge",
    }
    for label, mod in modules.items():
        try:
            importlib.import_module(mod)
            checks.append(_check(label, OK, mod))
        except Exception as exc:  # noqa: BLE001
            checks.append(_check(label, FAIL, f"{mod}: {exc}"))
    # Downloader tooling (optional but surfaced honestly).
    try:
        dl = importlib.import_module("app.bot.services.pv_downloader")
        status = dl.tool_status() if hasattr(dl, "tool_status") else {}
        status = status if isinstance(status, dict) else {}
        ytdlp = bool(status.get("yt_dlp_available"))
        ffmpeg = bool(status.get("ffmpeg_available"))
        version = status.get("yt_dlp_version") or "?"
        checks.append(
            _check(
                "ابزار دانلود (yt-dlp/ffmpeg)",
                OK if ytdlp else WARN,
                f"yt-dlp={'نصب' if ytdlp else 'نیست'} ({version}) | "
                f"ffmpeg={'نصب' if ffmpeg else 'نیست'}",
                "" if ytdlp else "yt-dlp را نصب کن تا دانلود پیوی کار کند.",
            )
        )
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("ابزار دانلود (yt-dlp/ffmpeg)", WARN, f"نامشخص: {exc}"))
    return checks


def run_test_suite(root: Path, timeout: float = 900.0) -> Dict[str, Any]:
    """Run the offline pytest suite and summarise the result honestly."""

    cmd = [sys.executable, "-m", "pytest", "-q", "--tb=no", "-rf"]
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    started = time.time()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return _check("اجرای تست‌ها (pytest)", FAIL, f"بیش از {int(timeout)} ثانیه طول کشید.")
    except Exception as exc:  # noqa: BLE001
        return _check("اجرای تست‌ها (pytest)", FAIL, f"اجرا نشد: {exc}")
    out = (proc.stdout or "") + (proc.stderr or "")
    tail = [ln for ln in out.strip().splitlines() if ln.strip()]
    summary = tail[-1] if tail else "بدون خروجی"
    failed = [ln for ln in tail if ln.startswith("FAILED")]
    status = OK if proc.returncode == 0 else WARN
    detail = f"{summary} ({int(time.time() - started)}s)"
    hint = f"{len(failed)} تست ناموفق" if failed else ""
    return _check("اجرای تست‌ها (pytest)", status, detail, hint)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def run_diagnostics(
    *,
    include_tests: bool = False,
    offline: bool = False,
    root: Optional[Path] = None,
    http_get: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """Run every check and return a structured, JSON-serializable report."""

    global _http_get  # allow callers/tests to inject a fake probe
    if http_get is not None:
        _http_get = http_get  # type: ignore[assignment]

    base = Path(root) if root else repo_root()
    started = _now()
    checks: List[Dict[str, Any]] = []
    checks += check_environment(base)
    checks += check_database(base)
    checks += check_server(offline)
    checks += check_ollama(offline)
    checks += check_bridge()
    checks += check_private_chat()
    checks += check_features(base)
    if include_tests:
        checks.append(run_test_suite(base))

    worst = max((_STATUS_RANK.get(c["status"], 0) for c in checks), default=0)
    overall = {0: OK, 1: OK, 2: WARN, 3: FAIL}[worst]
    counts = {s: sum(1 for c in checks if c["status"] == s) for s in (OK, WARN, FAIL, SKIP)}
    return {
        "ok": overall != FAIL,
        "overall": overall,
        "started_at": started,
        "finished_at": _now(),
        "root": str(base),
        "include_tests": include_tests,
        "offline": offline,
        "counts": counts,
        "checks": checks,
    }


def render_text(report: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append("═" * 60)
    lines.append("🧪 گزارش تست و دیباگ کامل هربی (HERBY Doctor)")
    lines.append("═" * 60)
    lines.append(f"ریشه: {report.get('root')}")
    lines.append(
        f"شروع: {report.get('started_at')} | پایان: {report.get('finished_at')}"
    )
    counts = report.get("counts") or {}
    lines.append(
        "خلاصه: "
        + " ".join(f"{ICONS[s]} {LABELS[s]}={counts.get(s, 0)}" for s in (OK, WARN, FAIL, SKIP))
    )
    lines.append("")
    for chk in report.get("checks") or []:
        icon = ICONS.get(chk.get("status"), "•")
        lines.append(f"{icon} {chk.get('name')}: {chk.get('detail')}")
        if chk.get("hint"):
            lines.append(f"      ↳ {chk['hint']}")
    lines.append("")
    overall = report.get("overall")
    lines.append(
        f"نتیجهٔ کلی: {ICONS.get(overall, '•')} {LABELS.get(overall, overall)}"
    )
    return "\n".join(lines)


def write_report(report: Dict[str, Any], root: Optional[Path] = None) -> Path:
    base = Path(root) if root else repo_root()
    logs = base / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    text_path = logs / f"herby_doctor_{stamp}.txt"
    text_path.write_text(render_text(report), encoding="utf-8")
    json_path = logs / f"herby_doctor_{stamp}.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return text_path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _build_parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="herby-doctor",
        description="تست و دیباگ کامل هربی (سلامت سرور/دیتابیس/Ollama/پل + قابلیت‌ها + تست‌ها).",
    )
    parser.add_argument("--tests", action="store_true", help="اجرای کامل مجموعهٔ تست pytest")
    parser.add_argument("--offline", action="store_true", help="بدون هیچ فراخوانی شبکه‌ای محلی")
    parser.add_argument("--json", action="store_true", help="چاپ گزارش به‌صورت JSON")
    parser.add_argument("--root", default=None, help="ریشهٔ پروژه (پیش‌فرض: همین مخزن)")
    parser.add_argument("--out", default=None, help="پوشهٔ ذخیرهٔ گزارش")
    parser.add_argument("--no-write", action="store_true", help="گزارش روی دیسک ذخیره نشود")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    report = run_diagnostics(
        include_tests=bool(args.tests),
        offline=bool(args.offline),
        root=Path(args.root) if args.root else None,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_text(report))
    if not args.no_write:
        try:
            path = write_report(report, Path(args.out) if args.out else None)
            print(f"\n📄 گزارش ذخیره شد: {path}")
        except OSError as exc:  # pragma: no cover - filesystem errors
            print(f"\n(گزارش ذخیره نشد: {exc})")
    return 0 if report.get("overall") != FAIL else 1


if __name__ == "__main__":  # pragma: no cover - manual/CLI entry
    raise SystemExit(main())
