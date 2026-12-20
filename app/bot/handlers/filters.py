"""Word filter handlers (Eitaa platform stub)."""

from __future__ import annotations

router = None


def filters_note() -> str:
    return (
        "فیلتر کلمات فارسی/عربی در داشبورد Herby قابل پیکربندی است.\n"
        "در صورت تشخیص پیامFiltered، Herby در داشبورد هشدار می‌دهد (حذف خودکار dépend به API ایتا)."
    )