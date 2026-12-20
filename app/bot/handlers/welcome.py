"""Welcome and goodbye handlers (Eitaa Web bridge)."""

from __future__ import annotations

router = None


def welcome_note() -> str:
    return (
        "پیام خوشامد و خداحافظ از طریق حساب ایتای شما در «پل ایتا وب» و با دکمهٔ "
        "«ارسال تست خوشامد» یا رویدادهای عضویت گروه ارسال می‌شود.\n"
        "متغیرها: USER_ID, USERNAME, FIRST_NAME, LAST_NAME, GROUP_NAME, GROUP_ID, DATE, TIME, MEMBER_COUNT, BOT_NAME"
    )
