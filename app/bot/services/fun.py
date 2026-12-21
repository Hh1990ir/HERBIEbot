"""Small utility commands: jokes, facts, daily quote, Hafez, weather, math,
currency, bourse and news."""

from __future__ import annotations

import ast
import logging
import math
import operator
import random
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.bot.services.formatting import fa_digits, fa_number

logger = logging.getLogger("herby.fun")

_ASCII_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫", "01234567890123456789.")

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    )
}

JOKES: List[str] = [
    "😂 به دکتر گفتم: «هر وقت قهوه می‌خورم چشمم می‌پره.» گفت: «قهوه نخور!» گفتم: «چشم، دیگه نمی‌خورم…» گفت: «پس چشمت دیگه نمی‌پره!» ☕️😄",
    "🤣 یه نفر رفت داروخانه گفت: «قرصی می‌خوام که حافظه‌م رو تقویت کنه.» داروخونه‌چی گفت: «باشه، ولی اول بگو چی می‌خواستی؟» 💊😅",
    "😁 معلم پرسید: «اگر ۱۰ تا پرنده روی سیم باشند و یکی رو بزنیم، چند تا می‌مونه؟» دانش‌آموز گفت: «هیچی! بقیه می‌پرن!» معلم گفت: «نه، یکی می‌مونه… ولی من خوشم اومد از جوابت!» 🐦😄",
    "😆 دو تا دوست داشتن یه راز رو نگه دارن؛ یکی گفت: «تو نگه‌دار!» اون یکی گفت: «باشه، ولی من تا فردا یادم می‌ره!» 🤫😂",
    "🤭 به کامپیوتر گفتم: «چرا این‌قدر کندی؟» گفت: «تقصیر من نیست، تو ۵۰ تا تب باز کردی!» 💻🐢",
    "😄 یه نفر با خودش حرف می‌زد. دوستش گفت: «چی کار می‌کنی؟» گفت: «دارم با خودم مشورت می‌کنم!» گفت: «خب چی شد؟» گفت: «گفتیم فعلاً تصمیمی نگیریم!» 🤔😅",
    "😂 استاد پرسید: «فرق بین خوش‌بینی و بدبینی چیه؟» شاگرد گفت: «خوش‌بین می‌گه این لیوان نصفش پره، بدبین می‌گه نصفش خالیه، مهندس می‌گه ظرفیتش دو برابر لازمه!» 🥛😄",
    "😁 مامان به بچه‌اش گفت: «برو خرید کن، اگه نان تموم شد نون بگیر، اگه نبود شیر بگیر.» بچه برگشت با یک بسته چیپس! گفت: «نان بود، ولی من چیپس دوست دارم!» 🛒😂",
    "🤣 یه ربات از یه ربات دیگه پرسید: «چطوری؟» گفت: «مرسی، فقط یه‌کم هنگ کردم!» ربات اولی گفت: «برو یه چای داغ بخور، حالت جا میاد!» ☕️🤖",
    "😄 راننده‌ای به سرنشین گفت: «چرا کمربندت رو نبستی؟» گفت: «من به آمار تصادف اعتقاد ندارم!» راننده گفت: «پس منم به ترمز اعتقاد ندارم!» 🚗😅",
    "🙂 یه نفر رفت مغازه گفت: «کاغذ A4 دارید؟» فروشنده گفت: «بله، چند تا؟» گفت: «نه بابا، من فقط می‌خواستم بدونم A4 یعنی چی!» 📄😂",
    "😅 به گوشی‌ام گفتم: «باتری‌ات تموم شده، چرا شارژ نمی‌شی؟» گفت: «چون تو همیشه شارژر رو می‌ذاری یه اتاق دیگه!» 🔋🤣",
    "🤣 معلم پرسید: «چرا دیر اومدی؟» گفت: «خواب موندم، ولی خواب دیدم دارم میام مدرسه، پس دیگه لازم نبود بیام!» 😴🏫",
    "😆 یه خروس رفت رستوران، گارسون گفت: «چی میل دارید؟» گفت: «هیچی، فقط اومدم ببینم این‌جا هم صبح‌ها بیدار می‌کنید یا نه!» 🐓😂",
    "😄 دو تا ماهی داشتن با هم حرف می‌زدن؛ یکی گفت: «حالت چطوره؟» گفت: «خوبم، فقط یه‌کم تو آب غرق شدم!» 🐟🤭",
    "🤪 یه بچه به باباش گفت: «بابا، چرا ریاضی سخته؟» بابا گفت: «چون جواب‌هاش رو باید خودت پیدا کنی، مثل پول تو جیب من!» 🧮😂",
]

_FALLBACK_JOKES: Tuple[str, ...] = (
    "😂 یه جوک همیشه‌سبز: به کامپیوتر گفتم «چرا این‌قدر کندی؟» گفت «تقصیر من نیست، تو ۵۰ تا تب باز کردی!» 💻🐢",
    "😄 به آینه گفتم «امروز قشنگ‌تر شدم؟» گفت «تو که همیشه قشنگی، فقط صبح‌ها هنوز خوابی!» 🪞😂",
    "🤣 یه کتاب به کتاب دیگه گفت: «چرا این‌قدر پرسروصدایی؟» گفت: «آخه نویسنده‌م داره پشت‌سرهم صفحه‌هام رو ورق می‌زنه!» 📖😆",
)
_LAST_JOKE = ""
_LAST_FACT = ""
_FALLBACK_FACTS: Tuple[str, ...] = (
    "🧠 مغز انسان حدود ۲ درصد وزن بدن است، اما نزدیک به ۲۰ درصد انرژی بدن را مصرف می‌کند.",
    "🍯 عسل واقعی با ظرف دربسته هزاران سال سالم می‌ماند؛ هیچ ماده غذایی دیگری این‌طور نیست!",
    "🌍 زمین در هر ثانیه حدود ۳۰ کیلومتر به دور خورشید حرکت می‌کند.",
)

QUOTES: List[Tuple[str, str]] = [
    ("آن‌کس که می‌کوشد، هرچند زمین بخورد، از آن‌که هرگز قدمی برنداشته، جلوتر است.", "سعدی"),
    ("در دلِ سختی‌هاست که آدم‌ها ساخته می‌شوند؛ صبر، روشن‌ترین چراغ راه است.", "حافظ"),
    ("هر روز، فرصت تازه‌ای است برای اینکه نسخهٔ بهتری از خودت بسازی.", "هربی"),
    ("موفقیت یعنی از شکست به شکست رفتن، بدون از دست دادن شور و اشتیاق.", "وینستون چرچیل"),
    ("اگر می‌خواهی سرنوشتت را عوض کنی، اول عادت‌های کوچک روزانه‌ات را عوض کن.", "هربی"),
    ("دیروز را نمی‌توان تغییر داد، اما فردا هنوز کاملاً در دستان توست.", "هربی"),
    ("دانش مثل چراغ است؛ هرچه بیشتر با دیگران قسمت کنی، روشن‌تر می‌شود.", "هربی"),
    ("به جای اینکه منتظر فرصت مناسب بمانی، خودت فرصت را بساز.", "جرج برنارد شاو"),
    ("آرامش، نتیجهٔ پذیرش چیزهایی است که در کنترل تو نیستند و تلاش برای تغییر چیزهایی که در کنترل تو هستند.", "هربی"),
    ("زندگی کوتاه‌تر از آن است که با کینه و دلخوری بگذرد؛ لبخند را جدی بگیر.", "هربی"),
    ("هیچ بادی نمی‌تواند کشتی‌ای را که لنگرگاهش را نمی‌داند به مقصد برساند.", "سنتائو"),
    ("مهم نیست چقدر آهسته می‌روی؛ مهم این است که از حرکت نمی‌ایستی.", "کنفوسیوس"),
    ("بهترین روزهای زندگی‌ات را با یادآوری بدترین روزها هدر نده.", "هربی"),
    ("مهربانی زبانی است که همهٔ مردم دنیا آن را می‌فهمند.", "مارک تواین"),
    ("وقتی شکرگزاری را شروع کنی، می‌بینی چیزهای خوب بیشتری برای شکرگزاری پیدا می‌کنی.", "هربی"),
    ("ترس، دیوار نیست؛ فقط یک سایه است. جلو برو تا از بین برود.", "هربی"),
    ("هر استاد روزی مبتدی بوده، پس از اشتباه کردن نترس.", "هربی"),
    ("برنامه‌ریزی برای فردا، بهترین راه برای احترام گذاشتن به امروز است.", "هربی"),
    ("چیزهای بزرگ از تصمیم‌های کوچک و پیوسته ساخته می‌شوند.", "هربی"),
    ("اگر عبور از آن برایت سخت است، شاید داری به سمت جای درست می‌روی.", "هربی"),
]

WEATHER_CODES: Dict[int, str] = {
    0: "آسمان صاف ☀️",
    1: "عمدتاً صاف 🌤️",
    2: "نیمه‌ابری ⛅",
    3: "ابری ☁️",
    45: "مه‌آلود 🌫️",
    48: "مه یخ‌زده 🌫️",
    51: "نم‌نم باران 🌦️",
    53: "باران خفیف 🌦️",
    55: "باران ملایم 🌧️",
    56: "باران یخ‌زده 🌧️",
    57: "باران یخ‌زده شدید 🌧️",
    61: "باران سبک 🌧️",
    63: "باران 🌧️",
    65: "باران شدید 🌧️",
    66: "باران یخ‌زده 🌧️",
    67: "باران یخ‌زده شدید 🌧️",
    71: "برف سبک ❄️",
    73: "برف ❄️",
    75: "برف سنگین ❄️",
    77: "دانه‌های برف 🌨️",
    80: "رگبار پراکنده 🌦️",
    81: "رگبار 🌦️",
    82: "رگبار شدید ⛈️",
    85: "رگبار برف 🌨️",
    86: "رگبار برف شدید 🌨️",
    95: "رعدوبرق ⛈️",
    96: "رعدوبرق با تگرگ ⛈️",
    99: "رعدوبرق شدید با تگرگ ⛈️",
}

HAFEZ_VERSES: List[str] = [
    "الا یا ایها الساقی ادر کاساً و ناولها\nکه عشق آسان نمود اول ولی افتاد مشکل‌ها",
    "اگر آن ترک شیرازی به دست آرد دل ما را\nبه خال هندویش بخشم سمرقند و بخارا را",
    "صبا به لطف بگو آن غزال رعنا را\nکه سر به کوه و بیابان تو داده‌ای ما را",
    "دوش دیدم که ملائک در میخانه زدند\nگل آدم بسرشتند و به پیمانه زدند",
    "یوسف گم‌گشته بازآید به کنعان غم مخور\nکلبهٔ احزان شود روزی گلستان غم مخور",
    "صلاح کار کجا و من خراب کجا\nببین تفاوت ره کز کجاست تا به کجا",
    "در ازل پرتو حسنت ز تجلی دم زد\nعشق پیدا شد و آتش به همه عالم زد",
    "سینه مالامال درد است ای دریغا مرهمی\nدل ز تنهایی به جان آمد خدا را همدمی",
    "زان یار دلنوازم شکریست با شکایت\nگر نکته‌دان عشقی بشنو تو این حکایت",
    "روز هجران و شب فرقت یار آخر شد\nزدم این فال و گذشت اختر و کار آخر شد",
    "سال‌ها دل طلب جام جم از ما می‌کرد\nوان چه خود داشت ز بیگانه تمنا می‌کرد",
    "ما بدین در نه پی حشمت و جاه آمده‌ایم\nاز بد حادثه اینجا به پناه آمده‌ایم",
]


FACTS: List[str] = [
    "🐙 هشت‌پا سه قلب و خون آبی دارد و وقتی می‌ترسد، رنگش را عوض می‌کند تا با محیط هم‌رنگ شود!",
    "🍯 هیچ ماده غذایی فاسدشدنی‌ای مثل عسل وجود ندارد؛ عسل واقعی با ظرف دربسته هزاران سال سالم می‌ماند.",
    "🌕 نور ماه فقط حدود ۱٫۳ ثانیه در راه است تا به زمین برسد، اما نور خورشید حدود ۸ دقیقه و ۲۰ ثانیه طول می‌کشد.",
    "🐝 یک زنبور عسل در طول عمرش فقط حدود یک قاشق چای‌خوری عسل تولید می‌کند؛ برای یک کیلو عسل باید حدود چهار میلیون بار به گل‌ها سر بزند.",
    "💎 الماس و گرافیت (مغز مداد) هر دو فقط از کربن ساخته شده‌اند؛ تفاوتشان فقط در نحوه چیدن اتم‌هاست!",
    "🦈 کوسه‌ها استخوان ندارند؛ اسکلتشان از غضروف است و برخی گونه‌هایشان تا صدها سال عمر می‌کنند.",
    "🌍 زمین در هر ثانیه حدود ۳۰ کیلومتر به دور خورشید حرکت می‌کند؛ یعنی در یک دقیقه حدود ۱۸۰۰ کیلومتر!",
    "🐘 فیل‌ها تنها پستاندارانی هستند که نمی‌توانند بپرند، اما می‌توانند با خرطومشان صدای رعد را از چند کیلومتری حس کنند.",
    "🧠 مغز انسان حدود ۲ درصد وزن بدن است، اما نزدیک به ۲۰ درصد انرژی بدن را مصرف می‌کند.",
    "🌊 بیش از ۸۰ درصد اقیانوس‌ها هنوز کاوش نشده‌اند؛ یعنی نقشه ماه و مریخ از کف اقیانوس‌های خودمان کامل‌تر است!",
    "🍌 موز از نظر گیاه‌شناسی به توت‌ها نزدیک‌تر است تا به میوه‌های معمولی، و کمی رادیواکتیو طبیعی دارد!",
    "🦒 زبان زرافه حدود ۵۰ سانتی‌متر است و آن‌قدر تیره است که کمتر آفتاب‌سوخته می‌شود؛ زرافه‌ها فقط حدود دو ساعت در شبانه‌روز می‌خوابند.",
    "🔭 نور ستارگانی که امشب می‌بینیم ممکن است هزاران سال پیش از آن‌ها خارج شده باشد؛ یعنی داریم به گذشته نگاه می‌کنیم!",
    "🎹 یک پیانوی معمولی حدود ۲۳۰ رشته سیم دارد که مجموع کشش آن‌ها می‌تواند به بیش از ۱۰ تن برسد.",
    "🐧 پنگوئن امپراتور می‌تواند تا بیش از ۵۰۰ متر در آب شیرجه بزند و حدود ۲۰ دقیقه زیر آب بماند.",
    "🍫 شکلات تلخ حاوی ماده‌ای به نام تئوبرومین است که برای برخی حیوانات خانگی مثل سگ و گربه سمی است.",
    "🌵 کاکتوس‌ها در واقع ساقه‌های گوشتی‌شان را برای ذخیره آب بزرگ کرده‌اند و خارهایشان برگ‌های تغییرشکل‌یافته هستند.",
    "🕰️ ساعت‌های مکانیکی قدیمی‌تر از آن‌اند که فکر می‌کنیم؛ نمونه‌های اولیه‌شان بیش از ۷۰۰ سال پیش در اروپا ساخته شدند.",
    "🎵 موسیقی می‌تواند ضربان قلب و حتی سرعت ترشح دوپامین در مغز را تغییر دهد؛ به همین دلیل برخی آهنگ‌ها «حال‌مان را خوب» می‌کنند!",
    "🌱 برخی گیاهان مثل «میموزا پودیکا» هنگام لمس، برگ‌هایشان را جمع می‌کنند؛ نوعی واکنش دفاعی سریع در دنیای گیاهان!",
]


def _pick(items: List[str], fallbacks: Tuple[str, ...], last: str) -> str:
    """Pick a random item, never repeating ``last``, with a hard fallback."""

    try:
        pool = [item for item in items if item and item != last] or [
            item for item in items if item
        ]
        if pool:
            return random.choice(pool)
    except Exception:  # pragma: no cover - defensive
        pass
    try:
        options = [item for item in fallbacks if item and item != last] or list(fallbacks)
        return random.choice(options)
    except Exception:  # pragma: no cover - defensive
        return "😄 یه جوک ساده: چرا کتاب‌ها هیچ‌وقت تنها نیستن؟ چون همیشه یه جلد دارن! 📚"


def get_joke() -> str:
    global _LAST_JOKE
    joke = _pick(JOKES, _FALLBACK_JOKES, _LAST_JOKE)
    _LAST_JOKE = joke
    return f"😄 **جوک امروز:**\n\n{joke}"


def get_fact() -> str:
    global _LAST_FACT
    fact = _pick(FACTS, _FALLBACK_FACTS, _LAST_FACT)
    _LAST_FACT = fact
    return f"🧠 **دانستنی جالب:**\n\n{fact}"


def get_daily_quote() -> str:
    """Return a deterministic quote for the current day."""

    today = datetime.now().date()
    try:
        quote, author = QUOTES[today.toordinal() % len(QUOTES)]
    except Exception:  # pragma: no cover - defensive
        quote, author = (
            "هر روز فرصت تازه‌ای است برای ساختن نسخهٔ بهتری از خودت.",
            "هربی",
        )
    date_text = fa_digits(today.strftime("%Y/%m/%d"))
    return (
        "📜 **عبارت روزانه**\n"
        f"📅 {date_text}\n\n"
        f"«{quote}»\n\n"
        f"✍️ **{author}**\n\n"
        "✨ این عبارت را با دوستانت به اشتراک بگذار تا روزشان زیباتر شود."
    )


def _fa_short(value: Any) -> str:
    """Format a small number (temperature, wind, ...) with Persian digits."""

    try:
        num = float(value)
    except (TypeError, ValueError):
        return fa_digits(str(value))
    text = f"{num:.1f}".rstrip("0").rstrip(".")
    if text in {"-0", ""}:
        text = "0"
    return fa_digits(text).replace("-", "−")


def _weather_label(code: Any) -> str:
    try:
        return WEATHER_CODES.get(int(code), "نامشخص 🌡️")
    except (TypeError, ValueError):
        return "نامشخص 🌡️"


async def get_weather(city: str) -> str:
    """Look up current weather and a 3-day forecast for any place name."""

    query = re.sub(r"\s+", " ", (city or "").strip()).strip("«»\"'“”`.,،؛;:!؟?")
    if not query:
        return (
            "🌦️ **برای کدام شهر یا کشور؟**\n\n"
            "اسم مکان را بعد از «هوا» بنویس؛ مثلاً:\n"
            "• «هوا تهران»\n"
            "• «آب و هوای استانبول»\n"
            "• «هوای ژاپن»\n"
            "• «weather London» 🌍"
        )
    if len(query) > 80:
        return "🌦️ اسم مکان خیلی طولانی است؛ یک نام کوتاه‌تر بفرست. 📍"

    geocode = None
    try:
        for language in ("fa", "en"):
            resp = await _fetch(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={
                    "name": query,
                    "count": 1,
                    "language": language,
                    "format": "json",
                },
                timeout=10.0,
            )
            results = resp.json().get("results") or []
            if results:
                geocode = results[0]
                break
    except Exception as exc:  # pragma: no cover - network guard
        logger.warning("Weather geocoding failed: %s", exc)
        return (
            "⚠️ **دریافت اطلاعات هوا ممکن نشد.**\n"
            "اتصال اینترنت را بررسی کن و کمی بعد دوباره تلاش کن. 🌐"
        )

    if not geocode:
        return (
            f"❌ **مکانی با نام «{query}» پیدا نشد.**\n"
            "املای نام شهر یا کشور را بررسی کن؛ مثلاً «هوا تهران» یا «آب و هوای Paris». 🌍"
        )

    lat = geocode.get("latitude")
    lon = geocode.get("longitude")
    place_name = geocode.get("name") or query
    admin = geocode.get("admin1")
    country = geocode.get("country")
    location_parts = [place_name]
    if admin and str(admin).strip() and str(admin) != str(place_name):
        location_parts.append(str(admin).strip())
    if country and str(country).strip():
        location_parts.append(str(country).strip())
    location = "، ".join(dict.fromkeys(location_parts))

    try:
        forecast_resp = await _fetch(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": (
                    "temperature_2m,relative_humidity_2m,"
                    "apparent_temperature,weather_code,wind_speed_10m"
                ),
                "daily": "temperature_2m_max,temperature_2m_min,weather_code",
                "timezone": "auto",
                "forecast_days": 3,
            },
            timeout=10.0,
        )
        data = forecast_resp.json()
    except Exception as exc:  # pragma: no cover - network guard
        logger.warning("Weather forecast failed: %s", exc)
        return (
            "⚠️ **دریافت پیش‌بینی هوا ممکن نشد.**\n"
            "کمی بعد دوباره تلاش کن. 🌐"
        )

    current = data.get("current") or {}
    lines = [f"🌦️ **وضعیت هوا — {location}**", ""]
    if current:
        temp = _fa_short(current.get("temperature_2m"))
        feels = _fa_short(current.get("apparent_temperature"))
        humidity = _fa_short(current.get("relative_humidity_2m"))
        wind = _fa_short(current.get("wind_speed_10m"))
        condition = _weather_label(current.get("weather_code"))
        lines.extend(
            [
                f"🌡️ **دما:** {temp} درجه سلسیوس (احساس {feels} درجه)",
                f"💧 **رطوبت:** {humidity}٪",
                f"💨 **باد:** {wind} کیلومتر بر ساعت",
                f"☁️ **وضعیت:** {condition}",
            ]
        )

    daily = data.get("daily") or {}
    times = daily.get("time") or []
    highs = daily.get("temperature_2m_max") or []
    lows = daily.get("temperature_2m_min") or []
    codes = daily.get("weather_code") or []
    if times:
        day_labels = ("امروز", "فردا", "پس‌فردا")
        rows: List[str] = []
        for idx, day in enumerate(times[:3]):
            label = day_labels[idx] if idx < len(day_labels) else "روز بعد"
            date_label = fa_digits(str(day).replace("-", "/"))
            high = _fa_short(highs[idx]) if idx < len(highs) else "—"
            low = _fa_short(lows[idx]) if idx < len(lows) else "—"
            code = _weather_label(codes[idx]) if idx < len(codes) else "—"
            rows.append(
                f"• **{label}** ({date_label}): {low} تا {high} درجه — {code}"
            )
        if rows:
            lines.extend(["", "📅 **پیش‌بینی ۳ روزه:**", *rows])

    lines.extend(["", "🔗 منبع: open-meteo.com"])
    return "\n".join(lines)


class MathError(ValueError):
    """Raised when a math expression is invalid or unsafe."""


_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_MATH_FUNCS = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "log": math.log,
    "ln": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "exp": math.exp,
    "factorial": math.factorial,
}
_MATH_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def _normalize_math_expression(expression: str) -> str:
    text = (expression or "").translate(_ASCII_DIGITS)
    text = text.replace("×", "*").replace("✕", "*").replace("·", "*")
    text = text.replace("÷", "/").replace("∕", "/").replace(":", "/")
    text = text.replace("−", "-").replace("–", "-").replace("—", "-")
    text = text.replace("٪", "%").replace("^", "**")
    text = re.sub(r"(?<=\d),(?=\d)", "", text)  # 1,000 -> 1000
    replacements = [
        (r"به\s*علاوه|بعلاوه", "+"),
        (r"ضرب\s*در|ضربدر", "*"),
        (r"تقسیم\s*بر|تقسیم", "/"),
        (r"منهای|منها", "-"),
        (r"ریشه\s*دوم|ریشه", "sqrt"),
        (r"جذر", "sqrt"),
        (r"فاکتوریل", "factorial"),
        (r"سینوس", "sin"),
        (r"کسینوس", "cos"),
        (r"تانژانت", "tan"),
        (r"لگاریتم", "log"),
        (r"قدر\s*مطلق", "abs"),
        (r"مساوی", ""),
        (r"π", "pi"),
        (r"√\s*(\d+(?:\.\d+)?|\([^()]*\))", r"sqrt(\1)"),
    ]
    for pattern, repl in replacements:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)
    # Allow "sqrt 16" / "sin 30" style function calls.
    text = re.sub(
        r"\b(sqrt|abs|round|floor|ceil|sin|cos|tan|asin|acos|atan|log|ln|log10|log2|exp|factorial)\s+"
        r"(\d+(?:\.\d+)?|\([^()]*\))",
        r"\1(\2)",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"(\d+(?:\.\d+)?)\s*!", r"factorial(\1)", text)
    return text.strip()


def _eval_math_node(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_math_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise MathError("عبارت باید فقط شامل عدد باشد.")
        return node.value
    if isinstance(node, ast.Name):
        key = node.id.casefold()
        if key in _MATH_CONSTS:
            return _MATH_CONSTS[key]
        raise MathError(f"عبارت ناشناخته: {node.id}")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_math_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_math_node(node.left)
        right = _eval_math_node(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(right) > 1000:
                raise MathError("توان خیلی بزرگ است.")
            if abs(left) > 1e18 and abs(right) > 10:
                raise MathError("نتیجه خیلی بزرگ می‌شود.")
        if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
            raise MathError("تقسیم بر صفر ممکن نیست.")
        result = _BIN_OPS[type(node.op)](left, right)
        if isinstance(result, complex) or (isinstance(result, float) and not math.isfinite(result)):
            raise MathError("نتیجه معتبر نیست.")
        if abs(result) > 1e100:
            raise MathError("نتیجه خیلی بزرگ می‌شود.")
        return result
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        name = node.func.id.casefold()
        func = _MATH_FUNCS.get(name)
        if func is None or node.keywords:
            raise MathError(f"تابع پشتیبانی‌نشده: {node.func.id}")
        args = [_eval_math_node(arg) for arg in node.args]
        if not args:
            raise MathError("تابع ورودی ندارد.")
        if name == "factorial":
            if len(args) != 1 or not float(args[0]).is_integer() or args[0] < 0 or args[0] > 170:
                raise MathError("فاکتوریل فقط برای عدد صحیح بین ۰ تا ۱۷۰ ممکن است.")
            return math.factorial(int(args[0]))
        if name == "round" and len(args) == 2:
            return round(args[0], int(args[1]))
        if len(args) != 1:
            raise MathError("تعداد ورودی تابع درست نیست.")
        if name == "sqrt" and args[0] < 0:
            raise MathError("جذر عدد منفی در اعداد حقیقی تعریف نشده است.")
        if name in {"log", "ln", "log10", "log2"} and args[0] <= 0:
            raise MathError("لگاریتم فقط برای عدد مثبت تعریف شده است.")
        return func(args[0])
    raise MathError("عبارت ریاضی معتبر نیست.")


def _format_math_result(value: Any) -> str:
    if isinstance(value, bool):
        raise MathError("نتیجه معتبر نیست.")
    if isinstance(value, int):
        return fa_number(value) if abs(value) < 10**18 else fa_digits(str(value))
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 10**15:
            return fa_number(int(value))
        if abs(value) >= 1e15 or (value != 0 and abs(value) < 1e-6):
            return fa_digits(f"{value:.6g}")
        rounded = round(value, 6)
        if rounded.is_integer():
            return fa_number(int(rounded))
        text = f"{rounded:.6f}".rstrip("0").rstrip(".")
        minus = text.startswith("-")
        if minus:
            text = text[1:]
        whole, _, frac = text.partition(".")
        whole_fmt = f"{int(whole):,}" if whole else "0"
        result = whole_fmt + ("." + frac if frac else "")
        return ("−" if minus else "") + fa_digits(result)
    return fa_digits(str(value))


def evaluate_math(expression: str) -> str:
    """Safely evaluate an arithmetic expression (AST based, no ``eval``)."""

    original = re.sub(r"[\s=]+$", "", (expression or "").strip())
    if not original:
        raise MathError("عبارت خالی است.")
    if len(original) > 160:
        raise MathError("عبارت خیلی طولانی است.")
    text = _normalize_math_expression(original)
    if not text:
        raise MathError("عبارت خالی است.")
    if not re.fullmatch(r"[0-9A-Za-z_+\-*/%^().,\s]+", text):
        raise MathError("کاراکترهای غیرمجاز در عبارت وجود دارد.")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise MathError("ساختار عبارت ریاضی درست نیست.") from exc
    try:
        value = _eval_math_node(tree)
    except MathError:
        raise
    except ZeroDivisionError as exc:
        raise MathError("تقسیم بر صفر ممکن نیست.") from exc
    except (ValueError, OverflowError, TypeError) as exc:
        raise MathError("این محاسبه ممکن نیست.") from exc
    return _format_math_result(value)


def get_math(expression: str) -> str:
    original = (expression or "").strip()
    try:
        result = evaluate_math(original)
    except MathError as exc:
        return (
            "🧮 **نتوانستم این عبارت را حساب کنم.**\n"
            f"دلیل: {exc}\n\n"
            "مثال‌های درست: «۲+۲»، «۱۲×۳»، «(۵+۳)*۲»، «جذر ۱۶» یا «فاکتوریل ۵». 🙏"
        )
    display = fa_digits(_normalize_math_expression(original.strip().rstrip("=").strip()))
    display = display.replace("**", "^").replace("*", "×").replace("/", "÷")
    for ascii_name, fa_name in (
        ("sqrt(", "جذر("),
        ("factorial(", "فاکتوریل("),
        ("sin(", "سینوس("),
        ("cos(", "کسینوس("),
        ("tan(", "تانژانت("),
        ("log(", "لگاریتم("),
    ):
        display = display.replace(ascii_name, fa_name)
    return f"🧮 **نتیجه محاسبه:**\n\n{display} = **{result}**"


def get_hafez() -> str:
    verse = random.choice(HAFEZ_VERSES)
    return (
        "📜 **فال حافظ** 🕊️\n\n"
        f"{verse}\n\n"
        "✨ **تعبیر:** دل را به فال نیک بسپار؛ صبر و امید، کلید گشایش کارهاست. 🌸"
    )


async def _fetch(
    url: str, *, params: Optional[Dict[str, Any]] = None, timeout: float = 8.0
) -> httpx.Response:
    async with httpx.AsyncClient(
        timeout=timeout, follow_redirects=True, headers=_HEADERS
    ) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        return resp


async def _tgju_current() -> Dict[str, dict]:
    resp = await _fetch("https://call1.tgju.org/ajax.json")
    data = resp.json()
    current = data.get("current")
    return current if isinstance(current, dict) else {}


def _price_text(item: dict) -> str:
    raw = str(item.get("p", "") or "").replace(",", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return str(item.get("p") or "—")
    return fa_number(value)


async def get_currency() -> str:
    labels: List[Tuple[str, str, str]] = [
        ("price_dollar_rl", "💵 دلار آمریکا", "تومان"),
        ("price_eur", "💶 یورو", "تومان"),
        ("price_gbp", "💷 پوند انگلیس", "تومان"),
        ("price_aed", "🇦🇪 درهم امارات", "تومان"),
        ("price_try", "🇹🇷 لیر ترکیه", "تومان"),
        ("price_gold", "🥇 طلای ۱۸ عیار (گرم)", "تومان"),
        ("price_mithqal", "🪙 مثقال طلا", "تومان"),
        ("price_coin_imami", "🪙 سکه امامی", "تومان"),
        ("price_coin_bahar", "🪙 سکه بهار آزادی", "تومان"),
    ]
    try:
        current = await _tgju_current()
    except Exception as exc:  # pragma: no cover - network guard
        logger.warning("Currency fetch failed: %s", exc)
        return (
            "⚠️ **دریافت نرخ ارز و طلا ممکن نشد.**\n"
            "اتصال اینترنت را بررسی کن و دوباره «ارز» را بفرست. 🌐"
        )

    rows: List[str] = [
        "💱 **نرخ ارز و طلا (بازار آزاد)**",
        "",
        "| 💰 مورد | قیمت |",
        "| --- | --- |",
    ]
    found = 0
    for key, label, unit in labels:
        item = current.get(key)
        if not isinstance(item, dict):
            continue
        rows.append(f"| {label} | {_price_text(item)} {unit} |")
        found += 1
    if not found:
        return "⚠️ **نرخی از منبع دریافت نشد.** کمی بعد دوباره تلاش کن. 🌐"
    rows.append("")
    rows.append("🔗 منبع: tgju.org — ⏱️ نرخ‌ها ممکن است لحظه‌ای تغییر کنند.")
    return "\n".join(rows)


async def get_bourse() -> str:
    try:
        current = await _tgju_current()
    except Exception as exc:  # pragma: no cover - network guard
        logger.warning("Bourse fetch failed: %s", exc)
        return (
            "⚠️ **دریافت شاخص بورس ممکن نشد.**\n"
            "اتصال اینترنت را بررسی کن و دوباره «بورس» را بفرست. 🌐"
        )

    item = current.get("bourse")
    if not isinstance(item, dict):
        return "⚠️ **شاخص بورس در منبع پیدا نشد.** کمی بعد دوباره تلاش کن. 📉"
    raw = str(item.get("p", "") or "").replace(",", "")
    try:
        value_text = fa_number(float(raw))
    except ValueError:
        value_text = fa_digits(raw or "—")
    time_text = fa_digits(item.get("t") or "—")
    return (
        "📈 **شاخص بورس تهران**\n\n"
        "| 📌 شاخص | مقدار |\n"
        "| --- | --- |\n"
        f"| 📊 شاخص کل | {value_text} |\n"
        f"| 🕒 تاریخ | {time_text} |\n\n"
        "🔗 منبع: tgju.org"
    )


async def get_news() -> str:
    try:
        resp = await _fetch("https://www.mehrnews.com/rss")
        root = ET.fromstring(resp.content)
    except Exception as exc:  # pragma: no cover - network guard
        logger.warning("News fetch failed: %s", exc)
        return (
            "⚠️ **دریافت اخبار ممکن نشد.**\n"
            "اتصال اینترنت را بررسی کن و دوباره «اخبار» را بفرست. 🌐"
        )

    titles: List[str] = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        if title:
            titles.append(title)
        if len(titles) >= 5:
            break
    if not titles:
        return "📰 **خبر تازه‌ای در منبع پیدا نشد.** کمی بعد دوباره سر بزن. 🌐"
    number_emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]
    lines = ["📰 **آخرین اخبار ایران (خبرگزاری مهر)**", ""]
    for idx, title in enumerate(titles):
        lines.append(f"{number_emojis[idx]} {title}")
    lines.extend(["", "🔗 منبع: mehrnews.com"])
    return "\n".join(lines)
