"""Economy service (Part 09): currency, gold, coins and bourse.

Sources are labelled honestly:
* ``tgju`` — free-market (بازار آزاد) quotes from tgju.org ajax endpoint.
* ``metals`` — global metals (metals-api.com), USD per troy ounce.
* ``goldapi`` — global gold (goldapi.io), USD per troy ounce.

Official vs free-market quotes are never mixed silently.  Every payload has
provider, source URL, unit, fetch timestamp, last successful fetch, staleness
and TTL cache via ``service_cache``.  Failures fall back to clearly-labelled
stale cached data or an honest error.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services.feature_settings import get_feature_settings, update_feature_settings
from app.bot.services.formatting import fa_digits, fa_number
from app.core.config import settings
from app.core.operations import record_error, record_operation
from app.models.group import Group, GroupConfig
from app.models.part10 import ServiceCache

logger = logging.getLogger("herby.economy")

CATEGORY_ALIASES = {
    "currency": "currency", "ارز": "currency", "اسعار": "currency",
    "gold": "gold", "طلا": "gold", "طلای": "gold",
    "coin": "coin", "سکه": "coin", "سکه‌ها": "coin",
    "bourse": "bourse", "بورس": "bourse", "شاخص": "bourse",
    "all": "all", "همه": "all",
}

# (tgju key, Persian label, unit, category)
_TGJU_ROWS = [
    ("price_dollar_rl", "💵 دلار آمریکا", "تومان", "currency"),
    ("price_eur", "💶 یورو", "تومان", "currency"),
    ("price_gbp", "💷 پوند انگلیس", "تومان", "currency"),
    ("price_aed", "🇦🇪 درهم امارات", "تومان", "currency"),
    ("price_try", "🇹🇷 لیر ترکیه", "تومان", "currency"),
    ("price_gold", "🥇 طلای ۱۸ عیار (گرم)", "تومان", "gold"),
    ("price_mithqal", "🪙 مثقال طلا", "تومان", "gold"),
    ("price_coin_imami", "🪙 سکه امامی", "تومان", "coin"),
    ("price_coin_bahar", "🪙 سکه بهار آزادی", "تومان", "coin"),
    ("bourse", "📈 شاخص کل بورس تهران", "واحد", "bourse"),
]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _hash(*parts: Any) -> str:
    raw = "|".join(str(part) for part in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:64]


def normalize_category(value: Optional[str]) -> str:
    token = str(value or "all").strip().casefold()
    return CATEGORY_ALIASES.get(token, CATEGORY_ALIASES.get(str(value or "").strip(), "all"))


def economy_provider_status() -> List[Dict[str, Any]]:
    return [
        {"provider": "tgju", "configured": True, "env": [], "market": "بازار آزاد (ایران)", "source": "tgju.org"},
        {"provider": "metals", "configured": bool(str(settings.METALS_API_KEY or "").strip()), "env": "METALS_API_KEY", "market": "بازار جهانی", "source": "metals-api.com"},
        {"provider": "goldapi", "configured": bool(str(settings.GOLDAPI_KEY or "").strip()), "env": "GOLDAPI_KEY", "market": "بازار جهانی", "source": "goldapi.io"},
    ]


def _provider_configured(name: str) -> bool:
    if name == "tgju":
        return True
    if name == "metals":
        return bool(str(settings.METALS_API_KEY or "").strip())
    if name == "goldapi":
        return bool(str(settings.GOLDAPI_KEY or "").strip())
    return False


def _provider_order() -> List[str]:
    wanted = str(settings.ECONOMY_PROVIDER or "auto").strip().casefold()
    names = ["tgju", "metals", "goldapi"]
    if wanted and wanted != "auto":
        return [wanted] if wanted in names and _provider_configured(wanted) else []
    order = ["tgju"]
    if _provider_configured("metals"):
        order.append("metals")
    if _provider_configured("goldapi"):
        order.append("goldapi")
    return order


async def _http_get(
    url: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 20.0,
) -> httpx.Response:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        return await client.get(url, params=params, headers=headers)


def _parse_price(raw: Any) -> Optional[float]:
    text = str(raw if raw is not None else "").replace(",", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _format_price(value: Any, unit: str) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value if value is not None else "—")
    if unit == "تومان":
        return f"{fa_number(number)} تومان"
    if unit == "USD/oz":
        return f"{fa_number(round(number, 2))} دلار/اونس"
    return fa_number(number)


async def _fetch_tgju(category: str) -> Dict[str, Any]:
    resp = await _http_get(
        str(settings.TGJU_BASE_URL or "https://call1.tgju.org/ajax.json"),
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
        },
        timeout=float(settings.ECONOMY_TIMEOUT_SECONDS or 20.0),
    )
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"tgju HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    current = (data or {}).get("current") if isinstance(data, dict) else {}
    if not isinstance(current, dict):
        current = {}
    rates: List[Dict[str, Any]] = []
    for key, label, unit, row_category in _TGJU_ROWS:
        if category not in {"all", row_category}:
            continue
        item = current.get(key)
        if not isinstance(item, dict):
            continue
        value = _parse_price(item.get("p"))
        if value is None:
            continue
        rated_at = str(item.get("t") or "").strip() or None
        rates.append(
            {
                "key": key,
                "label": label,
                "value": value,
                "value_text": _format_price(value, unit),
                "unit": unit,
                "category": row_category,
                "market": "بازار آزاد",
                "source": "tgju.org",
                "provider": "tgju",
                "updated_at": rated_at,
                "official": False,
                "changed": item.get("pd") or item.get("d"),
            }
        )
    if not rates:
        raise RuntimeError("نرخی از tgju دریافت نشد.")
    return {
        "provider": "tgju",
        "market": "بازار آزاد (ایران)",
        "source_url": "https://www.tgju.org/",
        "rates": rates,
        "category": category,
        "fetched_at": _now().isoformat(),
    }


async def _fetch_metals(category: str) -> Dict[str, Any]:
    key = str(settings.METALS_API_KEY or "").strip()
    base = str(settings.METALS_BASE_URL or "https://metals-api.com/api").rstrip("/")
    resp = await _http_get(
        f"{base}/latest",
        params={"access_key": key, "base": "USD", "symbols": "XAU,XAG,XPT,XPD"},
        timeout=float(settings.ECONOMY_TIMEOUT_SECONDS or 20.0),
    )
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"metals-api HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    rates_raw = (data or {}).get("rates") or {}
    if not isinstance(rates_raw, dict) or not rates_raw:
        raise RuntimeError("نرخی از metals-api دریافت نشد.")
    labels = {
        "XAU": ("🥇 طلای جهانی (اونس)", "gold"),
        "XAG": ("🥈 نقره جهانی (اونس)", "gold"),
        "XPT": ("⚪️ پلاتین جهانی (اونس)", "gold"),
        "XPD": ("⚫️ پالادیوم جهانی (اونس)", "gold"),
    }
    rates: List[Dict[str, Any]] = []
    for symbol, (label, row_category) in labels.items():
        if category not in {"all", row_category}:
            continue
        per_unit = rates_raw.get(symbol)
        if per_unit in (None, 0):
            continue
        try:
            usd_per_oz = 1.0 / float(per_unit)
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        rates.append(
            {
                "key": f"metals_{symbol}",
                "label": label,
                "symbol": symbol,
                "value": round(usd_per_oz, 2),
                "value_text": _format_price(usd_per_oz, "USD/oz"),
                "unit": "USD/oz",
                "category": row_category,
                "market": "بازار جهانی",
                "source": "metals-api.com",
                "provider": "metals",
                "updated_at": (data or {}).get("timestamp"),
                "official": False,
            }
        )
    if not rates:
        raise RuntimeError("نرخی برای دسته انتخاب‌شده در metals-api نبود.")
    return {
        "provider": "metals",
        "market": "بازار جهانی",
        "source_url": "https://metals-api.com/",
        "rates": rates,
        "category": category,
        "fetched_at": _now().isoformat(),
    }


async def _fetch_goldapi(category: str) -> Dict[str, Any]:
    key = str(settings.GOLDAPI_KEY or "").strip()
    base = str(settings.GOLDAPI_BASE_URL or "https://www.goldapi.io/api").rstrip("/")
    symbols = ["XAU", "XAG"] if category in {"all", "gold"} else []
    if not symbols:
        raise RuntimeError("goldapi فقط برای طلا و نقره جهانی است.")
    rates: List[Dict[str, Any]] = []
    for symbol in symbols:
        resp = await _http_get(
            f"{base}/{symbol}/USD",
            headers={"x-access-token": key, "Content-Type": "application/json"},
            timeout=float(settings.ECONOMY_TIMEOUT_SECONDS or 20.0),
        )
        if int(resp.status_code or 0) >= 400:
            raise RuntimeError(f"goldapi {symbol} HTTP {resp.status_code}")
        data = resp.json() if hasattr(resp, "json") else {}
        price = (data or {}).get("price")
        if price is None:
            continue
        label = "🥇 طلای جهانی (اونس)" if symbol == "XAU" else "🥈 نقره جهانی (اونس)"
        rates.append(
            {
                "key": f"goldapi_{symbol}",
                "label": label,
                "symbol": symbol,
                "value": float(price),
                "value_text": _format_price(price, "USD/oz"),
                "unit": "USD/oz",
                "category": "gold",
                "market": "بازار جهانی",
                "source": "goldapi.io",
                "provider": "goldapi",
                "updated_at": (data or {}).get("timestamp"),
                "official": False,
            }
        )
    if not rates:
        raise RuntimeError("نرخی از goldapi دریافت نشد.")
    return {
        "provider": "goldapi",
        "market": "بازار جهانی",
        "source_url": "https://www.goldapi.io/",
        "rates": rates,
        "category": category,
        "fetched_at": _now().isoformat(),
    }


_ECONOMY_HANDLERS = {"tgju": _fetch_tgju, "metals": _fetch_metals, "goldapi": _fetch_goldapi}


async def _cache_get(db: AsyncSession, key: str) -> Optional[Dict[str, Any]]:
    row = (
        await db.execute(
            select(ServiceCache).where(
                ServiceCache.namespace == "economy", ServiceCache.cache_key == key
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    expires = _as_utc(row.expires_at)
    return {
        "payload": dict(row.payload or {}),
        "provider": row.provider,
        "fetched_at": _as_utc(row.fetched_at),
        "expires_at": expires,
        "fresh": bool(expires and expires > _now()),
    }


async def _cache_set(
    db: AsyncSession, key: str, payload: Dict[str, Any], provider: str
) -> None:
    moment = _now()
    expires = moment + timedelta(seconds=max(0, int(settings.ECONOMY_CACHE_TTL_SECONDS or 180)))
    row = (
        await db.execute(
            select(ServiceCache).where(
                ServiceCache.namespace == "economy", ServiceCache.cache_key == key
            )
        )
    ).scalar_one_or_none()
    if row is None:
        db.add(
            ServiceCache(
                namespace="economy",
                cache_key=key,
                payload=payload,
                provider=provider,
                expires_at=expires,
                fetched_at=moment,
            )
        )
    else:
        row.payload = payload
        row.provider = provider
        row.expires_at = expires
        row.fetched_at = moment
    await db.flush()


async def get_economy_rates(
    db: AsyncSession,
    *,
    category: str = "all",
    provider: Optional[str] = None,
    group: Optional[Group] = None,
    config: Optional[GroupConfig] = None,
    commit: bool = False,
    use_cache: bool = True,
) -> Dict[str, Any]:
    cat = normalize_category(category)
    if not settings.ECONOMY_ENABLED:
        return {"ok": False, "error": "disabled", "message": "بخش اقتصادی غیرفعال است.", "rates": []}
    if group is not None:
        section = get_feature_settings(config, "economy")
        if not section.get("enabled", True):
            return {"ok": False, "error": "section_disabled", "message": "اطلاعات اقتصادی برای این گروه غیرفعال است.", "rates": []}
        allowed_categories = section.get("categories") or []
        if allowed_categories and cat != "all" and cat not in allowed_categories:
            return {
                "ok": False,
                "error": "category_disabled",
                "message": f"دسته «{cat}» در تنظیمات اقتصادی این گروه فعال نیست.",
                "rates": [],
            }

    requested = str(provider or settings.ECONOMY_PROVIDER or "auto").strip().casefold()
    order = _provider_order()
    if requested not in {"auto", ""}:
        if requested not in order:
            return {
                "ok": False,
                "error": "provider_not_configured",
                "message": f"سرویس اقتصادی «{requested}» در محیط پیکربندی نشده است.",
                "provider_status": economy_provider_status(),
                "rates": [],
            }
        order = [requested]
    if not order:
        return {
            "ok": False,
            "error": "no_provider_configured",
            "message": "هیچ سرویس اقتصادی در محیط پیکربندی نشده است.",
            "provider_status": economy_provider_status(),
            "rates": [],
        }

    key = _hash(cat, ",".join(order))
    cached = await _cache_get(db, key) if use_cache else None
    if cached and cached.get("fresh") and use_cache:
        payload = dict(cached["payload"])
        payload.update(
            {
                "ok": True,
                "cached": True,
                "stale": False,
                "fetched_at": cached["fetched_at"].isoformat() if cached["fetched_at"] else payload.get("fetched_at"),
            }
        )
        return payload

    last_error = ""
    for name in order:
        handler = _ECONOMY_HANDLERS.get(name)
        if handler is None:
            continue
        try:
            payload = await handler(cat)
            last_success = cached["payload"].get("last_success") if cached else None
            payload.update(
                {
                    "ok": True,
                    "cached": False,
                    "stale": False,
                    "last_success": last_success or _now().isoformat(),
                    "fetched_at": payload.get("fetched_at") or _now().isoformat(),
                    "provider_status": economy_provider_status(),
                }
            )
            await _cache_set(db, key, payload, name)
            if group is not None:
                await record_operation(
                    db,
                    action="economy.fetch",
                    group_id=group.id,
                    feature="economy",
                    operation="rates",
                    provider=name,
                    status="success",
                    detail={"category": cat, "rates": len(payload.get("rates") or [])},
                )
            if commit:
                await db.commit()
            else:
                await db.flush()
            return payload
        except Exception as exc:
            last_error = str(exc)
            logger.warning("Economy provider %s failed: %s", name, exc)
            continue

    if cached:
        payload = dict(cached["payload"])
        payload.update(
            {
                "ok": True,
                "cached": True,
                "stale": True,
                "warning": "دریافت نرخ تازه ناموفق بود؛ آخرین نرخ ذخیره‌شده (کهنه) نمایش داده می‌شود.",
                "last_success": cached["payload"].get("last_success") or cached["payload"].get("fetched_at"),
                "fetched_at": cached["fetched_at"].isoformat() if cached["fetched_at"] else cached["payload"].get("fetched_at"),
                "provider_status": economy_provider_status(),
            }
        )
        return payload
    if group is not None:
        await record_error(db, source="economy", message=last_error or "economy failed", group_id=group.id)
    return {
        "ok": False,
        "error": "economy_failed",
        "message": "دریافت نرخ‌ها ناموفق بود. " + (last_error[:200] if last_error else ""),
        "rates": [],
        "provider_status": economy_provider_status(),
    }


def format_economy_reply(data: Dict[str, Any], *, title: Optional[str] = None) -> str:
    if not data.get("ok"):
        return "💱 **دریافت نرخ‌ها ممکن نشد**\n" + str(data.get("message") or data.get("error") or "")
    rates = data.get("rates") or []
    header = f"💱 **{title or 'نرخ ارز، طلا و سکه'}**"
    if data.get("stale"):
        header += " (داده کهنه از کش)"
    lines = [
        header,
        f"🏷 بازار: {data.get('market')} | 🔗 منبع: {data.get('source_url') or data.get('provider')}",
        f"⏱ زمان دریافت: {fa_digits(str(data.get('fetched_at') or '')[:19])}",
        "",
        "| 💰 مورد | قیمت |",
        "| --- | --- |",
    ]
    for rate in rates:
        updated = f" — 🕒 {fa_digits(str(rate.get('updated_at')))}" if rate.get("updated_at") else ""
        lines.append(f"| {rate.get('label')} | {rate.get('value_text')}{updated} |")
    lines.extend(
        [
            "",
            f"⚙️ سرویس: {data.get('provider')} | 🔄 آخرین موفق: {fa_digits(str(data.get('last_success') or '')[:19])}",
            "ℹ️ برچسب بازار (آزاد/جهانی) و واحد هر نرخ صادقانه نمایش داده می‌شود؛ نرخ‌ها ممکن است لحظه‌ای تغییر کنند.",
        ]
    )
    return "\n".join(lines)


async def update_economy_settings(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], updates: Dict[str, Any], *, commit: bool = True
) -> Dict[str, Any]:
    clean = {k: v for k, v in (updates or {}).items() if k in {"enabled", "categories"}}
    if "categories" in clean and not isinstance(clean["categories"], list):
        clean["categories"] = [str(clean["categories"])]
    result = update_feature_settings(config, "economy", clean)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return result
