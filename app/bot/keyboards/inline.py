"""Inline keyboard builders for the bot."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def group_settings_keyboard(group_id: str) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton(
                text="قفل‌های گروه",
                callback_data=f"locks:{group_id}",
            ),
            InlineKeyboardButton(
                text="فیلتر کلمات",
                callback_data=f"filters:{group_id}",
            ),
        ],
        [
            InlineKeyboardButton(
                text="خوشامد / خداحافظ",
                callback_data=f"welcome:{group_id}",
            ),
            InlineKeyboardButton(
                text="دستورهای سفارشی",
                callback_data=f"commands:{group_id}",
            ),
        ],
        [
            InlineKeyboardButton(
                text="آمار گروه",
                callback_data=f"stats:{group_id}",
            ),
            InlineKeyboardButton(
                text="لاگ مدیریت",
                callback_data=f"modlog:{group_id}",
            ),
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def confirm_keyboard(action: str, target: str) -> InlineKeyboardMarkup:
    buttons = [
        [
            InlineKeyboardButton(
                text="تایید",
                callback_data=f"confirm:{action}:{target}",
            ),
            InlineKeyboardButton(
                text="لغو",
                callback_data=f"cancel:{action}:{target}",
            ),
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)