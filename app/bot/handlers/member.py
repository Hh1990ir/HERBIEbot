"""Member management handlers (Eitaa Web bridge)."""

from __future__ import annotations

router = None


def member_actions_note() -> str:
    return (
        "بن، رفع بن، سکوت، لغو سکوت، اخراج و مدیریت مدیران از طریق حساب ایتای شما "
        "در «پل ایتا وب» به‌صورت بومی در ایتا اجرا می‌شوند.\n"
        "کافی است دستور را در گروه بنویسید یا روی پیام عضو ریپلای کنید؛ "
        "مثلاً «بن @user» یا «سکوت @user 30» یا «اخراج» (با ریپلای)."
    )
