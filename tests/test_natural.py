"""Unit tests for the Persian natural-language parser."""

from app.bot.handlers.natural import parse_natural


def test_lock_links_order():
    assert parse_natural("لینک‌ها را قفل کن").intent == "lock_links"


def test_unlock_links():
    assert parse_natural("لینک‌ها را باز کن").intent == "unlock_links"


def test_lock_photos():
    assert parse_natural("عکس فرستادن را ممنوع کن").intent == "lock_photos"


def test_lock_media():
    assert parse_natural("رسانه را قفل کن").intent == "lock_media"


def test_lock_all():
    p = parse_natural("همه را قفل کن")
    assert p.intent == "lock_all"


def test_duration_and_target():
    p = parse_natural("کاربر @ali را یک ساعت سکوت کن")
    assert p.intent == "mute_user"
    assert p.target_user == "@ali"
    assert p.duration_minutes == 60


def test_stats_and_rules():
    assert parse_natural("آمار گروه را بده").intent == "group_stats"
    assert parse_natural("قوانین گروه را بگو").intent == "show_rules"


def test_unknown_is_chat():
    assert parse_natural("سلام هربی حالا چطوری؟").intent == "unknown"


# ---------------------------------------------------------------------------
# Short commands & DIGI ANTI-inspired vocabulary
# ---------------------------------------------------------------------------


def test_short_lock_commands():
    assert parse_natural("قفل گروه").intent == "lock_all"
    assert parse_natural("قفل").intent == "lock_all"
    assert parse_natural("باز").intent == "unlock_all"
    assert parse_natural("باز کردن گروه").intent == "unlock_all"
    assert parse_natural("آمار").intent == "group_stats"


def test_digi_anti_lock_commands():
    p = parse_natural("قفل همگانی")
    assert p.intent == "lock_mention"
    assert p.content_type == "mention"
    assert parse_natural("قفل ویدیومسیج").intent == "lock_video_message"
    assert parse_natural("باز کردن لینک").intent == "unlock_links"
    assert parse_natural("قفل پیام طولانی").intent == "lock_long_message"
    assert parse_natural("قفل دکمه شیشه‌ای").intent == "lock_inline_buttons"


def test_admin_and_special_commands():
    p = parse_natural("افزودن مدیر @ali")
    assert p.intent == "add_admin"
    assert p.target_user == "@ali"
    assert parse_natural("لیست مدیران").intent == "list_admins"
    p = parse_natural("عزل مدیر @ali")
    assert p.intent == "remove_admin"
    assert p.target_user == "@ali"
    assert parse_natural("افزودن ویژه @sara").intent == "add_special"
    assert parse_natural("لیست ویژه").intent == "list_specials"
    assert parse_natural("عزل ویژه @sara").intent == "remove_special"


def test_ban_and_mute_commands():
    p = parse_natural("بن @ali")
    assert p.intent == "ban_user"
    assert p.target_user == "@ali"
    assert parse_natural("لیست بن‌ها").intent == "list_bans"
    assert parse_natural("پاکسازی بن‌ها").intent == "clear_bans"
    p = parse_natural("رفع بن @ali")
    assert p.intent == "unban_user"
    assert p.target_user == "@ali"

    p = parse_natural("سکوت @ali 26")
    assert p.intent == "mute_user"
    assert p.target_user == "@ali"
    assert p.duration_minutes == 26
    assert parse_natural("لغو سکوت @ali").intent == "unmute_user"
    assert parse_natural("لیست سکوت").intent == "list_mutes"
    assert parse_natural("پاکسازی سکوت‌ها").intent == "clear_mutes"


def test_warning_and_purge_commands():
    assert parse_natural("تعداد اخطار 4").amount == 4
    assert parse_natural("تعداد اخطار 4").intent == "set_warn_limit"
    p = parse_natural("اخطار @ali")
    assert p.intent == "warn_user"
    assert p.target_user == "@ali"
    assert parse_natural("کسر اخطار @ali").intent == "unwarn_user"
    p = parse_natural("حذف 100")
    assert p.intent == "purge_messages"
    assert p.amount == 100
    assert parse_natural("پاکسازی لیست‌ها").intent == "clear_lists"


def test_welcome_commands():
    p = parse_natural("خوشامد علی")
    assert p.intent == "welcome_test"
    assert p.text_arg == "علی"
    assert parse_natural("خوشامد روشن").intent == "welcome_on"
    assert parse_natural("خوشامد خاموش").intent == "welcome_off"
    p = parse_natural("متن خوش‌آمد: سلام {FIRST_NAME} عزیز")
    assert p.intent == "set_welcome"
    assert p.text_arg == "سلام {FIRST_NAME} عزیز"
    p = parse_natural("متن خوشامد : سلام {FIRST_NAME}")
    assert p.intent == "set_welcome"
    assert p.text_arg == "سلام {FIRST_NAME}"


def test_filter_and_autoreply_commands():
    p = parse_natural("فیلتر کردن تبلیغات")
    assert p.intent == "add_filter"
    assert p.text_arg == "تبلیغات"
    assert parse_natural("لیست فیلتر").intent == "list_filters"
    p = parse_natural("حذف فیلتر تبلیغات")
    assert p.intent == "remove_filter"
    assert p.text_arg == "تبلیغات"
    assert parse_natural("پاکسازی فیلترها").intent == "clear_filters"

    p = parse_natural("پاسخ سلام = علیکم")
    assert p.intent == "add_autoreply"
    assert p.text_arg == "سلام"
    assert p.text_arg2 == "علیکم"
    p = parse_natural("حذف پاسخ سلام")
    assert p.intent == "remove_autoreply"
    assert p.text_arg == "سلام"
    assert parse_natural("لیست پاسخ‌ها").intent == "list_autoreplies"


def test_fun_and_reputation_commands():
    assert parse_natural("جوک").intent == "fun_joke"
    assert parse_natural("فال حافظ").intent == "fun_hafez"
    assert parse_natural("ارز").intent == "fun_currency"
    assert parse_natural("بورس").intent == "fun_bourse"
    assert parse_natural("اخبار ایران").intent == "fun_news"
    assert parse_natural("لود").intent == "reload"
    p = parse_natural("+ @ali")
    assert p.intent == "rep_plus"
    assert p.target_user == "@ali"
    p = parse_natural("- @ali")
    assert p.intent == "rep_minus"
    assert p.target_user == "@ali"
    assert parse_natural("لیست امتیاز").intent == "rep_top"
