"""Reply keyboard builders."""

from __future__ import annotations

from aiogram.types import ReplyKeyboardMarkup, KeyboardButton


def admin_main_keyboard() -> ReplyKeyboardMarkup:
    buttons = [
        [KeyboardButton(text="/قفل_لینک"), KeyboardButton(text="/باز_لینک")],
        [KeyboardButton(text="/حذف_پیام"), KeyboardButton(text="/پاکسازی")],
        [KeyboardButton(text="/سکوت"), KeyboardButton(text="/رفع_سکوت")],
        [KeyboardButton(text="/بن"), KeyboardButton(text="/رفع_بن")],
        [KeyboardButton(text="/آمار"), KeyboardButton(text="/راهنمای_هربی")],
    ]
    return ReplyKeyboardMarkup(
        keyboard=buttons, resize_keyboard=True, one_time_keyboard=False
    )