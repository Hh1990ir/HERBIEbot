"""Admin management handlers (Eitaa Web bridge)."""

from __future__ import annotations

router = None  # events arrive through the webhook/bridge, not long-polling routers


def list_admins_note() -> str:
    return (
        "مدیریت مدیران از طریق حساب ایتای شما در «پل ایتا وب» انجام می‌شود.\n"
        "دستورهای «مدیر کن @user» و «عزل مدیر @user» را در گروه بفرستید یا در داشبورد هربی ثبت کنید."
    )
