"""Custom command and auto-reply handlers (Eitaa Web bridge)."""

from __future__ import annotations

router = None


def commands_note() -> str:
    return (
        "دستورهای سفارشی و پاسخ‌های خودکار در داشبورد Herby مدیریت می‌شوند.\n"
        "ارسال پاسخ‌ها از طریق حساب ایتای شما و «پل ایتا وب» (صف ارسال) انجام می‌شود."
    )
