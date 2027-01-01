"""Sourced entertainment content, authentic Hafez, poetry rules and history.

Content library rows live in ``content_items`` and per-group delivery history
in ``content_usages`` (dedup/cooldown).  Seeded Hafez ghazals are public-domain
texts with edition/source metadata; interpretations are clearly separated and
labelled as non-original.  AI poems are always labelled and never attributed to
a real poet.  The quran verses include surah/ayah references.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services.ai.engine import safe_chat
from app.bot.services.feature_settings import get_feature_settings, update_feature_settings
from app.core.operations import record_error, record_operation
from app.models.group import GroupConfig
from app.models.group import Group
from app.models.part10 import ContentItem, ContentUsage

PUBLIC_DOMAIN_POETS = {
    "حافظ": "حافظ شیرازی (سده ۸ قمری)",
    "سعدی": "سعدی شیرازی (سده ۷ قمری)",
    "مولانا": "مولانا جلال‌الدین رومی (سده ۷ قمری)",
    "فردوسی": "حکیم ابوالقاسم فردوسی (سده ۴ و ۵ قمری)",
    "خیام": "عمر خیام نیشابوری (سده ۵ و ۶ قمری)",
    "عطار": "فریدالدین عطار نیشابوری (سده ۶ و ۷ قمری)",
    "صائب": "صائب تبریزی (سده ۱۱ قمری)",
}
POETRY_STYLES = ["غزل", "رباعی", "مثنوی", "قصیده", "دوبیتی", "شعر نو", "قطعه"]

JOKE_SEEDS: List[Tuple[str, str]] = [
    ("😂 به دکتر گفتم: «هر وقت قهوه می‌خورم چشمم می‌پره.» گفت: «قهوه نخور!» گفتم: «چشم، دیگه نمی‌خورم…» گفت: «پس چشمت دیگه نمی‌پره!» ☕️😄", "مجموعه طنز عمومی (نویسنده نامشخص)"),
    ("🤣 یه نفر رفت داروخانه گفت: «قرصی می‌خوام که حافظه‌م رو تقویت کنه.» داروخونه‌چی گفت: «باشه، ولی اول بگو چی می‌خواستی؟» 💊😅", "مجموعه طنز عمومی (نویسنده نامشخص)"),
    ("😁 معلم پرسید: «اگر ۱۰ تا پرنده روی سیم باشند و یکی رو بزنیم، چند تا می‌مونه؟» شاگرد گفت: «هیچی! بقیه از ترس فرار می‌کنن.» معلم گفت: «جواب علمی صفره، ولی من اخلاقت رو دوست دارم!» 🐦", "لطیفه آموزشی عمومی"),
    ("😄 به دوستم گفتم: «چرا اینقدر آروم رانندگی می‌کنی؟» گفت: «چون تازه گواهینامه گرفتم.» گفتم: «خب سریع‌تر برو!» گفت: «می‌ترسم قبول نشم!» 🚗", "مجموعه طنز عمومی"),
]

FACT_SEEDS: List[Tuple[str, str, str]] = [
    ("☀️ نور خورشید حدود ۸ دقیقه و ۲۰ ثانیه در راه است تا به زمین برسد.", "NASA", "https://science.nasa.gov/sun/"),
    ("🌊 آب در سطح دریا در دمای ۱۰۰ درجه سلسیوس می‌جوشد.", "Encyclopaedia Britannica", "https://www.britannica.com/science/boiling-point"),
    ("🐋 قلب نهنگ آبی بزرگ‌ترین قلب میان جانداران است و در برخی نمونه‌ها به اندازه یک خودروی کوچک توصیف شده است.", "National Geographic", "https://www.nationalgeographic.com/animals/mammals/facts/blue-whale"),
    ("🍯 عسل طبیعی با رطوبت کم و اسیدیته پایین محیطی نامناسب برای رشد باکتری‌ها فراهم می‌کند؛ نمونه‌های کهن در مصر یافت شده‌اند.", "Smithsonian Magazine", "https://www.smithsonianmag.com/"),
    ("🪐 زهره گرم‌ترین سیاره منظومه شمسی است؛ اثر گلخانه‌ای شدید آن را از عطارد هم داغ‌تر می‌کند.", "NASA Science", "https://science.nasa.gov/venus/"),
    ("🧠 مغز انسان حدود ۲ درصد وزن بدن را تشکیل می‌دهد اما در حالت استراحت سهم بزرگی از مصرف انرژی بدن را دارد.", "National Institutes of Health", "https://www.nih.gov/"),
]

QUOTE_SEEDS: List[Tuple[str, str, str]] = [
    ("بنی‌آدم اعضای یکدیگرند که در آفرینش ز یک گوهرند.", "سعدی", "گلستان، باب اول، حکایت ۱۰"),
    ("توانا بود هر که دانا بود.", "فردوسی", "شاهنامه"),
    ("هر که نامخت از گذشت روزگار / نیز ناموزد ز هیچ آموزگار.", "رودکی", "دیوان رودکی"),
    ("درخت دوستی بنشان که کام دل به بار آرد.", "حافظ", "دیوان حافظ، غزل «درخت دوستی بنشان»"),
]

HAFEZ_GHAZALS: List[Dict[str, Any]] = [
    {
        "title": "غزل ۱ — الا یا ایها الساقی",
        "text": (
            "الا یا ایها الساقی ادر کاساً و ناولها\n"
            "که عشق آسان نمود اول ولی افتاد مشکل‌ها\n\n"
            "به بوی نافه‌ای کآخر صبا زان طره بگشاید\n"
            "ز تاب جعد مشکینش چه خون افتاد در دل‌ها\n\n"
            "مرا در منزل جانان چه امن عیش چون هر دم\n"
            "جرس فریاد می‌دارد که بربندید محمل‌ها\n\n"
            "به می سجاده رنگین کن گرت پیر مغان گوید\n"
            "که سالک بی‌خبر نبود ز راه و رسم منزل‌ها\n\n"
            "شب تاریک و بیم موج و گردابی چنین هایل\n"
            "کجا دانند حال ما سبکباران ساحل‌ها\n\n"
            "همه کارم ز خودکامی به بدنامی کشید آخر\n"
            "نهان کی ماند آن رازی کز او سازند محفل‌ها\n\n"
            "حضوری گر همی‌خواهی از او غایب مشو حافظ\n"
            "متی ما تلق من تهوی دع الدنیا و اهملها"
        ),
        "source": "دیوان حافظ؛ تصحیح محمد قزوینی و قاسم غنی",
        "edition": "چاپ عمومی قزوینی–غنی (مالکیت عمومی)",
        "license": "Public Domain",
        "taabir": (
            "«تعبیر (توضیح توضیحی، نه متن اصلی غزل):» این غزل با دعوت به شادی و عشق آغاز می‌شود "
            "و دشواری راه عشق را یادآور می‌شود. حافظ از ناپایداری دنیا، لزوم همراهی با پیر دانا و "
            "پرهیز از غرور می‌گوید و در پایان بر حضور قلبی و رهاکردن دلبستگی‌های دنیوی تأکید می‌کند."
        ),
    },
    {
        "title": "غزل ۳ — اگر آن ترک شیرازی",
        "text": (
            "اگر آن ترک شیرازی به دست آرد دل ما را\n"
            "به خال هندویش بخشم سمرقند و بخارا را\n\n"
            "بده ساقی می باقی که در جنت نخواهی یافت\n"
            "کنار آب رکن‌آباد و گلگشت مصلا را\n\n"
            "فغان کاین لولیان شوخ شیرین‌کار شهرآشوب\n"
            "چنان بردند صبر از دل که ترکان خوان یغما را\n\n"
            "ز عشق ناتمام ما جمال یار مستغنی است\n"
            "به آب و رنگ و خال و خط چه حاجت روی زیبا را\n\n"
            "من از آن حسن روزافزون که یوسف داشت دانستم\n"
            "که عشق از پرده عصمت برون آرد زلیخا را\n\n"
            "اگر دشنام فرمایی و گر نفرین دعا گویم\n"
            "جواب تلخ می‌زیبد لب لعل شکرخا را\n\n"
            "نصیحت گوش کن جانا که از جان دوست‌تر دارند\n"
            "جوانان سعادتمند پند پیر دانا را\n\n"
            "حدیث از مطرب و می گو و راز دهر کمتر جو\n"
            "که کس نگشود و نگشاید به حکمت این معما را\n\n"
            "غزل گفتی و در سفتی بیا و خوش بخوان حافظ\n"
            "که بر نظم تو افشاند فلک عقد ثریا را"
        ),
        "source": "دیوان حافظ؛ تصحیح محمد قزوینی و قاسم غنی",
        "edition": "چاپ عمومی قزوینی–غنی (مالکیت عمومی)",
        "license": "Public Domain",
        "taabir": (
            "«تعبیر (توضیح توضیحی، نه متن اصلی غزل):» شاعر از عشق، زیبایی معشوق و بی‌اعتنایی او "
            "به زرق و برق دنیا می‌گوید. او عشق را نیرویی می‌داند که پرده‌ها را کنار می‌زند، "
            "پند پیران را ارزشمند می‌شمارد و رازهای هستی را فراتر از حکمت بشری می‌بیند."
        ),
    },
]

QURAN_SEEDS: List[Dict[str, str]] = [
    {
        "arabic": "إِنَّ مَعَ الْعُسْرِ یُسْرًا",
        "translation": "به‌راستی که با سختی، آسانی است.",
        "source": "قرآن کریم، سوره الشرح، آیه ۵ (و ۶)",
    },
    {
        "arabic": "أَلَا بِذِکْرِ اللَّهِ تَطْمَئِنُّ الْقُلُوبُ",
        "translation": "آگاه باشید که با یاد خدا دل‌ها آرام می‌گیرد.",
        "source": "قرآن کریم، سوره الرعد، آیه ۲۸",
    },
    {
        "arabic": "وَمَن یَتَوَکَّلْ عَلَى اللَّهِ فَهُوَ حَسْبُهُ",
        "translation": "و هر کس بر خدا توکل کند، او برایش کافی است.",
        "source": "قرآن کریم، سوره الطلاق، آیه ۳",
    },
]


class EntertainmentError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _fingerprint(kind: str, text: str) -> str:
    return hashlib.sha256(f"{kind}:{text}".encode("utf-8")).hexdigest()


async def seed_content(db: AsyncSession, *, commit: bool = False) -> Dict[str, int]:
    """Idempotently seed sourced content rows."""

    existing = set(
        (await db.execute(select(ContentItem.fingerprint).where(ContentItem.fingerprint.is_not(None))))
        .scalars()
        .all()
    )
    added = {"joke": 0, "fact": 0, "quote": 0, "hafez": 0, "quran": 0}

    def _add(**kwargs: Any) -> None:
        kind = kwargs["type"]
        fp = _fingerprint(kind, kwargs["text"])
        if fp in existing:
            return
        existing.add(fp)
        db.add(ContentItem(fingerprint=fp, **kwargs))
        added[kind] = added.get(kind, 0) + 1

    for text, source in JOKE_SEEDS:
        _add(type="joke", topic="general", category="joke", style="joke",
             text=text, source=source, license="عمومی", payload={"seeded": True})
    for text, source, url in FACT_SEEDS:
        _add(type="fact", topic="general", category="fact", style="fact",
             text=text, source=source, license="استناد عمومی",
             payload={"seeded": True, "url": url})
    for text, poet, source in QUOTE_SEEDS:
        _add(type="quote", topic="general", category="quote", style="quote",
             text=text, poet=poet, source=source, license="Public Domain" if poet in PUBLIC_DOMAIN_POETS else "نقل کوتاه با ذکر منبع",
             payload={"seeded": True})
    for ghazal in HAFEZ_GHAZALS:
        _add(type="hafez", topic="general", category="hafez", style="غزل",
             poet="حافظ", text=ghazal["text"], source=ghazal["source"],
             edition=ghazal["edition"], license=ghazal["license"],
             payload={"seeded": True, "title": ghazal["title"], "taabir": ghazal["taabir"]})
    for verse in QURAN_SEEDS:
        text = f"{verse['arabic']}\n{verse['translation']}"
        _add(type="quran", topic="general", category="quran", style="آیه",
             text=text, source=verse["source"], license="متن آیه و ترجمه با ذکر سوره و آیه",
             payload={"seeded": True, "arabic": verse["arabic"], "translation": verse["translation"]})
    if commit:
        await db.commit()
    else:
        await db.flush()
    return added


def _settings(config: Optional[GroupConfig]) -> Dict[str, Any]:
    return get_feature_settings(config, "entertainment")


async def update_entertainment_settings(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], updates: Dict[str, Any], *, commit: bool = True
) -> Dict[str, Any]:
    allowed = {"enabled", "categories", "cooldown_seconds", "dedup_window", "default_poet", "sources"}
    clean = {k: v for k, v in (updates or {}).items() if k in allowed}
    if "categories" in clean and not isinstance(clean["categories"], list):
        clean["categories"] = [str(clean["categories"])]
    if "cooldown_seconds" in clean:
        clean["cooldown_seconds"] = max(0, min(int(clean["cooldown_seconds"]), 86400))
    if "dedup_window" in clean:
        clean["dedup_window"] = max(0, min(int(clean["dedup_window"]), 200))
    result = update_feature_settings(config, "entertainment", clean)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return result


async def _pick_content(
    db: AsyncSession,
    group: Group,
    config: Optional[GroupConfig],
    content_type: str,
    *,
    user_id: Optional[str] = None,
    topic: Optional[str] = None,
    now: Optional[datetime] = None,
) -> ContentItem:
    settings_data = _settings(config)
    if not settings_data.get("enabled", True):
        raise EntertainmentError("بخش سرگرمی برای این گروه غیرفعال است.")
    categories = settings_data.get("categories") or []
    if categories and content_type not in categories and not (
        content_type == "hafez" and "poem" in categories
    ):
        raise EntertainmentError(f"دسته «{content_type}» در تنظیمات این گروه فعال نیست.")
    await seed_content(db, commit=False)
    moment = now or _now()
    items = list(
        (
            await db.execute(
                select(ContentItem).where(
                    ContentItem.type == content_type,
                    ContentItem.active == True,  # noqa: E712
                )
            )
        )
        .scalars()
        .all()
    )
    if topic:
        topic_low = topic.casefold()
        filtered = [
            item for item in items
            if topic_low in (item.topic or "").casefold() or topic_low in (item.category or "").casefold()
            or topic_low in (item.text or "").casefold()
        ]
        if filtered:
            items = filtered
    if not items:
        raise EntertainmentError("محتوای مناسبی برای این دسته پیدا نشد.")

    usages = list(
        (
            await db.execute(
                select(ContentUsage)
                .where(ContentUsage.group_id == group.id, ContentUsage.content_type == content_type)
                .order_by(ContentUsage.used_at.desc())
            )
        )
        .scalars()
        .all()
    )
    last_used: Dict[str, datetime] = {}
    recent_ids: List[str] = []
    for usage in usages:
        moment_used = usage.used_at
        if moment_used and moment_used.tzinfo is None:
            moment_used = moment_used.replace(tzinfo=timezone.utc)
        if usage.content_id not in last_used:
            last_used[usage.content_id] = moment_used
        if len(recent_ids) < int(settings_data.get("dedup_window") or 0):
            recent_ids.append(usage.content_id)
    window = int(settings_data.get("dedup_window") or 0)
    candidates = [item for item in items if item.id not in recent_ids] if window > 0 else list(items)
    if not candidates:
        candidates = list(items)
    cooldown = int(settings_data.get("cooldown_seconds") or 0)
    if cooldown > 0:
        fresh = [
            item for item in candidates
            if item.id not in last_used or (moment - last_used[item.id]).total_seconds() >= cooldown
        ]
        if fresh:
            candidates = fresh
    # Prefer least recently used; then stable hash for deterministic picks.
    candidates.sort(key=lambda item: (last_used.get(item.id) or datetime.min.replace(tzinfo=timezone.utc), item.fingerprint or item.id))
    chosen = candidates[0]
    db.add(
        ContentUsage(
            group_id=group.id,
            content_id=chosen.id,
            content_type=content_type,
            topic=chosen.topic,
            style=chosen.style,
            user_id=str(user_id) if user_id else None,
            used_at=moment,
        )
    )
    await record_operation(
        db,
        action="entertainment.deliver",
        group_id=group.id,
        user_id=user_id,
        feature="entertainment",
        provider="local_library",
        status="success",
        detail={"type": content_type, "content_id": chosen.id},
    )
    return chosen


def _source_line(item: ContentItem) -> str:
    parts = []
    if item.source:
        parts.append(f"📚 منبع: {item.source}")
    if item.edition:
        parts.append(f"📖 نسخه: {item.edition}")
    if item.license:
        parts.append(f"⚖️ مجوز: {item.license}")
    return "\n".join(parts)


async def get_joke(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], *, user_id: Optional[str] = None, now: Optional[datetime] = None
) -> str:
    item = await _pick_content(db, group, config, "joke", user_id=user_id, now=now)
    source = f"\n{_source_line(item)}" if item.source else ""
    return f"😄 **جوک روز:**\n{item.text}{source}"


async def get_fact(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], *, user_id: Optional[str] = None, now: Optional[datetime] = None
) -> str:
    item = await _pick_content(db, group, config, "fact", user_id=user_id, now=now)
    url = (item.payload or {}).get("url")
    source = _source_line(item)
    if url:
        source += f"\n🔗 {url}"
    return f"💡 **دانستنی / فکت:**\n{item.text}\n{source}"


async def get_quote(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], *, user_id: Optional[str] = None, now: Optional[datetime] = None
) -> str:
    item = await _pick_content(db, group, config, "quote", user_id=user_id, now=now)
    by = f"\n✍️ {item.poet}" if item.poet else ""
    return f"🌿 **عبارت روز:**\n«{item.text}»{by}\n{_source_line(item)}"


async def get_hafez(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], *, user_id: Optional[str] = None, now: Optional[datetime] = None
) -> str:
    item = await _pick_content(db, group, config, "hafez", user_id=user_id, now=now)
    payload = item.payload or {}
    title = payload.get("title") or "غزل حافظ"
    taabir = payload.get("taabir") or ""
    lines = [
        f"🌙 **فال حافظ — {title}**",
        f"✍️ {item.poet or 'حافظ'}",
        "",
        item.text,
        "",
        _source_line(item),
    ]
    if taabir:
        taabir_text = taabir.strip()
        if "تعبیر" not in taabir_text:
            taabir_text = f"🔎 **تعبیر (غیر از متن اصلی):**\n{taabir_text}"
        lines.extend(["", taabir_text])
    return "\n".join(lines)


async def get_quran(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], *, user_id: Optional[str] = None, now: Optional[datetime] = None
) -> str:
    item = await _pick_content(db, group, config, "quran", user_id=user_id, now=now)
    payload = item.payload or {}
    return (
        "📖 **آیه قرآن**\n"
        f"﴿ {payload.get('arabic') or item.text} ﴾\n"
        f"📝 ترجمه: {payload.get('translation') or ''}\n"
        f"📚 {item.source}"
    )


def poem_metadata() -> Dict[str, Any]:
    return {
        "styles": POETRY_STYLES,
        "public_domain_poets": list(PUBLIC_DOMAIN_POETS.keys()),
        "copyright_note": (
            "اشعار شاعران معاصر یا دارای حق نشر بدون اجازه بازنشر نمی‌شوند. "
            "شعر تولیدشده با هوش مصنوعی همیشه با برچسب «تولید هوش مصنوعی» ارائه می‌شود و به هیچ شاعر واقعی نسبت داده نمی‌شود."
        ),
    }


async def create_ai_poem(
    db: AsyncSession,
    group: Group,
    config: Optional[GroupConfig],
    gateway: Any,
    *,
    topic: str,
    style: str = "غزل",
    poet: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    settings_data = _settings(config)
    if not settings_data.get("enabled", True):
        raise EntertainmentError("بخش سرعتگرمی غیرفعال است.")
    allowed_poets = {name.casefold(): name for name in PUBLIC_DOMAIN_POETS}
    requested_poet = (poet or "").strip()
    if requested_poet and requested_poet.casefold() not in allowed_poets and requested_poet not in {"هوش مصنوعی", "ai"}:
        raise EntertainmentError(
            "امکان بازنشر یا تقلید مستقیم از اشعار شاعران دارای حق نشر یا شاعران معاصر وجود ندارد. "
            "می‌توانم شعری با سبک موردنظر تولید کنم که با برچسب «تولید هوش مصنوعی» مشخص شود."
        )
    style_clean = style if style in POETRY_STYLES else "غزل"
    subject = " ".join(str(topic or "").split()).strip() or "دلتنگی و امید"
    gateway_name = type(gateway).__name__
    try:
        if gateway is None or not hasattr(gateway, "chat"):
            raise EntertainmentError("سرویس هوش مصنوعی برای تولید شعر در دسترس نیست.")
        system = (
            "تو یک شاعر فارسی‌زبان هستی. یک شعر کوتاه فارسی اصیل با وزن و قافیهٔ روان بنویس. "
            "هرگز شعر را به شاعر واقعی نسبت نده و از نام هیچ شاعر واقعی استفاده نکن. "
            "فقط متن شعر را برگردان."
        )
        prompt = f"سبک: {style_clean}\nموضوع: {subject}\nحداکثر ۸ بیت یا ۴ بند کوتاه."
        # ``safe_chat`` masks any engine failure so a raw Ollama error is never
        # sent to the user as (or inside) the generated poem.
        text = await safe_chat(
            gateway,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            temperature=0.9,
            max_tokens=500,
        )
        clean = " ".join(str(text or "").split()).strip()
        if not clean:
            raise EntertainmentError("خروجی هوش مصنوعی خالی بود.")
    except EntertainmentError:
        raise
    except Exception as exc:
        await record_error(db, source="entertainment.ai_poem", message=str(exc), group_id=group.id)
        raise EntertainmentError("تولید شعر با هوش مصنوعی ناموفق بود.") from exc

    label = (
        "🤖 **شعر تولیدشده توسط هوش مصنوعی**\n"
        "⚠️ این متن اثر هیچ شاعر واقعی نیست و به کسی نسبت داده نمی‌شود.\n"
        f"🎭 سبک: {style_clean} | موضوع: {subject}\n"
        f"⚙️ مدل/درگاه: {gateway_name}\n\n"
        f"{clean}"
    )
    fp = _fingerprint("poem", clean)
    item = ContentItem(
        type="poem",
        topic=subject[:60],
        category="poem",
        style=style_clean,
        poet=None,
        text=clean,
        source=f"AI generated ({gateway_name})",
        license="AI-generated — not attributed to any real poet",
        ai_generated=True,
        fingerprint=fp,
        payload={"topic": subject, "style": style_clean, "labelled": True},
        active=True,
    )
    db.add(item)
    await db.flush()
    db.add(
        ContentUsage(
            group_id=group.id,
            content_id=item.id,
            content_type="poem",
            topic=subject[:60],
            style=style_clean,
            user_id=str(user_id) if user_id else None,
            used_at=_now(),
        )
    )
    await record_operation(
        db,
        action="entertainment.ai_poem",
        group_id=group.id,
        user_id=user_id,
        feature="entertainment",
        provider=gateway_name,
        status="success",
        detail={"style": style_clean, "labelled_ai": True},
    )
    return {"text": label, "poem": clean, "ai_generated": True, "style": style_clean, "poet": None, "content_id": item.id}


async def content_history(
    db: AsyncSession, group_id: str, *, limit: int = 50, content_type: Optional[str] = None
) -> List[Dict[str, Any]]:
    stmt = (
        select(ContentUsage, ContentItem)
        .join(ContentItem, ContentItem.id == ContentUsage.content_id)
        .where(ContentUsage.group_id == group_id)
    )
    if content_type:
        stmt = stmt.where(ContentUsage.content_type == content_type)
    stmt = stmt.order_by(ContentUsage.used_at.desc()).limit(max(1, min(limit, 200)))
    rows = (await db.execute(stmt)).all()
    result = []
    for usage, item in rows:
        result.append(
            {
                "id": usage.id,
                "content_id": item.id,
                "type": usage.content_type,
                "topic": usage.topic,
                "style": usage.style,
                "user_id": usage.user_id,
                "used_at": usage.used_at.isoformat() if usage.used_at else None,
                "source": item.source,
                "ai_generated": bool(item.ai_generated),
                "preview": (item.text or "")[:160],
            }
        )
    return result
