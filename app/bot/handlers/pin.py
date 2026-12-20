"""Pin and unpin handlers (Eitaa Web bridge)."""

from __future__ import annotations

router = None


def pin_note() -> str:
    return (
        "پین و آن‌پین کردن پیام از طریق حساب ایتای شما در «پل ایتا وب» انجام می‌شود.\n"
        "در گروه/گفتگو بنویسید «پین» (به‌صورت ریپلای روی همان پیام) تا هربی آن را پین کند."
    )
