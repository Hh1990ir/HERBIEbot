"""Translation service (Part 09): detection, providers, line-break preservation.

Providers (all real HTTP APIs; keys come from environment variables only):
OpenAI, Google Cloud Translation, DeepL and LibreTranslate.  Text is split on
line boundaries and translated line-by-line so blank lines, indentation and
line breaks are preserved exactly.  Results are cached in ``service_cache``.
"""

from __future__ import annotations

import hashlib
import html
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services.feature_settings import get_feature_settings, update_feature_settings
from app.bot.services.formatting import fa_digits
from app.core.config import settings
from app.core.operations import record_error, record_operation
from app.models.group import Group, GroupConfig
from app.models.part10 import ServiceCache

logger = logging.getLogger("herby.translate")

TARGET_ALIASES: Dict[str, str] = {
    "fa": "fa", "farsi": "fa", "persian": "fa", "فارسی": "fa", "فارسي": "fa",
    "en": "en", "english": "en", "انگلیسی": "en", "انگليسي": "en",
    "ar": "ar", "arabic": "ar", "عربی": "ar", "عربي": "ar",
    "tr": "tr", "turkish": "tr", "ترکی": "tr", "ترکي": "tr",
    "fr": "fr", "french": "fr", "فرانسه": "fr", "فرانسوی": "fr",
    "de": "de", "german": "de", "آلمانی": "de", "المانی": "de",
    "es": "es", "spanish": "es", "اسپانیایی": "es",
    "ru": "ru", "russian": "ru", "روسی": "ru",
    "zh": "zh", "chinese": "zh", "چینی": "zh",
    "ja": "ja", "japanese": "ja", "ژاپنی": "ja",
    "it": "it", "italian": "it", "ایتالیایی": "it",
    "ko": "ko", "korean": "ko", "کره‌ای": "ko",
    "id": "id", "indonesian": "id", "اندونزیایی": "id",
    "hi": "hi", "hindi": "hi", "هندی": "hi",
}

LANGUAGE_NAMES: Dict[str, str] = {
    "fa": "فارسی", "en": "انگلیسی", "ar": "عربی", "tr": "ترکی",
    "fr": "فرانسوی", "de": "آلمانی", "es": "اسپانیایی", "ru": "روسی",
    "zh": "چینی", "ja": "ژاپنی", "it": "ایتالیایی", "ko": "کره‌ای",
    "id": "اندونزیایی", "hi": "هندی", "auto": "تشخیص خودکار",
}

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?۔؟])\s+")
_PERSIAN_RE = re.compile(r"[\u0600-\u06FF]")
_LATIN_RE = re.compile(r"[A-Za-z]")

MAX_LINES = 80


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


def resolve_target_language(value: Optional[str]) -> Optional[str]:
    token = str(value or "").strip().strip("«»\"'“”`.,،؛;:!؟?").casefold()
    if not token:
        return None
    if token in TARGET_ALIASES:
        return TARGET_ALIASES[token]
    for alias, code in TARGET_ALIASES.items():
        if alias.isascii() and token.startswith(alias):
            return code
    return None


def detect_language(text: str) -> Dict[str, Any]:
    value = str(text or "")
    persian = len(_PERSIAN_RE.findall(value))
    latin = len(_LATIN_RE.findall(value))
    if persian and latin:
        ratio = min(persian, latin) / max(persian, latin)
        if ratio >= 0.20:
            language = "mixed"
        else:
            language = "fa" if persian > latin else "en"
    elif persian:
        language = "fa"
    elif latin:
        language = "en"
    else:
        language = "unknown"
    return {
        "language": language,
        "primary": "fa" if persian >= latin and persian else ("en" if latin else "unknown"),
        "persian_chars": persian,
        "latin_chars": latin,
        "mixed": language == "mixed",
    }


def _provider_configured(name: str) -> bool:
    if name == "openai":
        return bool(str(settings.OPENAI_API_KEY or "").strip())
    if name == "google":
        return bool(str(settings.GOOGLE_TRANSLATE_API_KEY or "").strip())
    if name == "deepl":
        return bool(str(settings.DEEPL_API_KEY or "").strip())
    if name == "libretranslate":
        return bool(str(settings.LIBRETRANSLATE_URL or "").strip())
    return False


def translation_provider_status() -> List[Dict[str, Any]]:
    return [
        {"provider": name, "configured": _provider_configured(name), "env": env}
        for name, env in (
            ("openai", "OPENAI_API_KEY"),
            ("google", "GOOGLE_TRANSLATE_API_KEY"),
            ("deepl", "DEEPL_API_KEY"),
            ("libretranslate", "LIBRETRANSLATE_URL"),
        )
    ]


def _provider_order() -> List[str]:
    wanted = str(settings.TRANSLATION_PROVIDER or "auto").strip().casefold()
    names = ["openai", "google", "deepl", "libretranslate"]
    if wanted and wanted != "auto":
        return [wanted] if wanted in names and _provider_configured(wanted) else []
    return [name for name in names if _provider_configured(name)]


async def _http_post(
    url: str,
    *,
    json_body: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 25.0,
) -> httpx.Response:
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    async with httpx.AsyncClient(timeout=timeout) as client:
        return await client.post(url, json=json_body or {}, headers=request_headers)


async def _translate_openai(text: str, *, source: str, target: str) -> str:
    key = str(settings.OPENAI_API_KEY or "").strip()
    url = str(settings.OPENAI_BASE_URL or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
    source_name = LANGUAGE_NAMES.get(source, source) if source != "auto" else "auto-detected"
    target_name = LANGUAGE_NAMES.get(target, target)
    resp = await _http_post(
        url,
        json_body={
            "model": settings.OPENAI_MODEL or "gpt-4o-mini",
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a precise translator. Translate the user text from "
                        f"{source_name} to {target_name}. Preserve every line break, "
                        "number and proper noun. Output ONLY the translation, no notes."
                    ),
                },
                {"role": "user", "content": text},
            ],
            "temperature": 0.1,
            "max_tokens": min(4000, max(200, len(text) * 4)),
        },
        headers={"Authorization": f"Bearer {key}"},
        timeout=float(settings.TRANSLATION_TIMEOUT_SECONDS or 25.0),
    )
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"OpenAI HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    content = (
        (((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    )
    result = str(content).strip()
    if not result:
        raise RuntimeError("ترجمه OpenAI خالی بود.")
    return result


async def _translate_google(text: str, *, source: str, target: str) -> str:
    key = str(settings.GOOGLE_TRANSLATE_API_KEY or "").strip()
    url = "https://translation.googleapis.com/language/translate/v2"
    body: Dict[str, Any] = {"q": text, "target": target, "format": "text"}
    if source and source != "auto":
        body["source"] = source
    resp = await _http_post(
        url,
        json_body=body,
        headers={"X-Goog-Api-Key": key},
        timeout=float(settings.TRANSLATION_TIMEOUT_SECONDS or 25.0),
    )
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"Google Translate HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    translations = ((data or {}).get("data") or {}).get("translations") or []
    if not translations:
        raise RuntimeError("ترجمه گوگل خالی بود.")
    return html.unescape(str((translations[0] or {}).get("translatedText") or "")).strip()


async def _translate_deepl(text: str, *, source: str, target: str) -> str:
    key = str(settings.DEEPL_API_KEY or "").strip()
    base = str(settings.DEEPL_BASE_URL or "https://api-free.deepl.com/v2").rstrip("/")
    body: Dict[str, Any] = {"text": [text], "target_lang": target.upper()}
    if source and source != "auto":
        body["source_lang"] = source.upper()
    resp = await _http_post(
        f"{base}/translate",
        json_body=body,
        headers={"Authorization": f"DeepL-Auth-Key {key}"},
        timeout=float(settings.TRANSLATION_TIMEOUT_SECONDS or 25.0),
    )
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"DeepL HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    translations = (data or {}).get("translations") or []
    if not translations:
        raise RuntimeError("ترجمه DeepL خالی بود.")
    return str((translations[0] or {}).get("text") or "").strip()


async def _translate_libretranslate(text: str, *, source: str, target: str) -> str:
    base = str(settings.LIBRETRANSLATE_URL or "").strip().rstrip("/")
    resp = await _http_post(
        f"{base}/translate",
        json_body={
            "q": text,
            "source": source if source and source != "auto" else "auto",
            "target": target,
            "format": "text",
        },
        timeout=float(settings.TRANSLATION_TIMEOUT_SECONDS or 25.0),
    )
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"LibreTranslate HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    result = str((data or {}).get("translatedText") or "").strip()
    if not result:
        raise RuntimeError("ترجمه LibreTranslate خالی بود.")
    return result


_TRANSLATE_HANDLERS = {
    "openai": _translate_openai,
    "google": _translate_google,
    "deepl": _translate_deepl,
    "libretranslate": _translate_libretranslate,
}


async def _cache_get_line(
    db: AsyncSession, key: str
) -> Optional[Dict[str, Any]]:
    row = (
        await db.execute(
            select(ServiceCache).where(
                ServiceCache.namespace == "translation", ServiceCache.cache_key == key
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    expires = _as_utc(row.expires_at)
    if expires is not None and expires <= _now():
        return None
    return {"payload": dict(row.payload or {}), "provider": row.provider}


async def _cache_set_line(
    db: AsyncSession, key: str, payload: Dict[str, Any], provider: str
) -> None:
    from datetime import timedelta

    row = (
        await db.execute(
            select(ServiceCache).where(
                ServiceCache.namespace == "translation", ServiceCache.cache_key == key
            )
        )
    ).scalar_one_or_none()
    expires = _now() + timedelta(seconds=max(60, int(settings.PROVIDER_CACHE_TTL_SECONDS)))
    if row is None:
        db.add(
            ServiceCache(
                namespace="translation",
                cache_key=key,
                payload=payload,
                provider=provider,
                expires_at=expires,
                fetched_at=_now(),
            )
        )
    else:
        row.payload = payload
        row.provider = provider
        row.expires_at = expires
        row.fetched_at = _now()
    await db.flush()


def split_lines_preserving(text: str) -> List[str]:
    """Split on ``\\n`` keeping exact line order (``splitlines`` loses trailing)."""

    return str(text or "").split("\n")


def _detect_sentences(text: str) -> int:
    return max(1, len(_SENTENCE_SPLIT.split(text.strip())))


async def translate_text(
    db: AsyncSession,
    group: Optional[Group],
    config: Optional[GroupConfig],
    text: str,
    *,
    target: str = "fa",
    source: Optional[str] = None,
    provider: Optional[str] = None,
    user_id: Optional[str] = None,
    commit: bool = False,
    use_cache: bool = True,
) -> Dict[str, Any]:
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return {"ok": False, "error": "empty_text", "message": "متنی برای ترجمه وجود ندارد."}
    if not settings.TRANSLATION_ENABLED:
        return {"ok": False, "error": "disabled", "message": "ترجمه در حال حاضر غیرفعال است."}
    if group is not None:
        section = get_feature_settings(config, "translation")
        if not section.get("enabled", True):
            return {"ok": False, "error": "section_disabled", "message": "ترجمه برای این گروه غیرفعال است."}
    max_chars = int(settings.TRANSLATION_MAX_CHARS or 1500)
    if len(raw) > max_chars:
        return {
            "ok": False,
            "error": "text_too_long",
            "message": f"متن برای ترجمه طولانی است؛ حداکثر {max_chars} کاراکتر مجاز است.",
        }
    target_code = resolve_target_language(target)
    if not target_code:
        return {
            "ok": False,
            "error": "unsupported_target",
            "message": f"زبان مقصد «{target}» پشتیبانی نمی‌شود.",
            "targets": sorted(set(TARGET_ALIASES.values())),
        }
    detected = detect_language(raw)
    source_code = resolve_target_language(source) if source else None
    if not source_code:
        source_code = "auto" if detected.get("language") in {"unknown", "mixed"} else detected.get("language", "auto")
        if source_code not in LANGUAGE_NAMES:
            source_code = "auto"

    requested = str(provider or settings.TRANSLATION_PROVIDER or "auto").strip().casefold()
    order = _provider_order()
    if requested not in {"auto", ""} and requested not in order:
        return {
            "ok": False,
            "error": "provider_not_configured",
            "message": f"سرویس ترجمه «{requested}» در محیط پیکربندی نشده است.",
            "provider_status": translation_provider_status(),
        }
    if not order:
        return {
            "ok": False,
            "error": "no_provider_configured",
            "message": "هیچ سرویس ترجمه‌ای (OpenAI / Google / DeepL / LibreTranslate) در محیط تنظیم نشده است.",
            "provider_status": translation_provider_status(),
        }

    lines = split_lines_preserving(raw)
    non_blank = [line for line in lines if line.strip()]
    if len(non_blank) > MAX_LINES:
        return {
            "ok": False,
            "error": "too_many_lines",
            "message": f"تعداد خطوط بیش از حد مجاز است (حداکثر {MAX_LINES} خط).",
        }

    translated_lines: List[str] = []
    providers_used: List[str] = []
    cache_hits = 0
    last_error = ""
    for line in lines:
        if not line.strip():
            translated_lines.append(line)
            continue
        cache_key = _hash(source_code, target_code, line)
        if use_cache:
            cached = await _cache_get_line(db, cache_key)
            if cached:
                translated_lines.append(str(cached["payload"].get("translated") or line))
                if cached.get("provider"):
                    providers_used.append(cached["provider"])
                cache_hits += 1
                continue
        translated_line: Optional[str] = None
        used_provider = ""
        for name in order:
            handler = _TRANSLATE_HANDLERS.get(name)
            if handler is None:
                continue
            try:
                translated_line = await handler(line, source=source_code, target=target_code)
                if translated_line is None or not str(translated_line).strip():
                    raise RuntimeError("پاسخ ترجمه خالی بود.")
                used_provider = name
                break
            except Exception as exc:
                last_error = str(exc)
                logger.warning("Translation provider %s failed: %s", name, exc)
                continue
        if translated_line is None:
            if group is not None:
                await record_error(
                    db, source="translation", message=last_error or "translation failed",
                    group_id=group.id, context={"target": target_code, "source": source_code},
                )
                await record_operation(
                    db, action="translation.fail", group_id=group.id, user_id=user_id,
                    feature="translation", operation="translate", status="failed",
                    error_code="provider_failed",
                )
                if commit:
                    await db.commit()
                else:
                    await db.flush()
            return {
                "ok": False,
                "error": "translation_failed",
                "message": "ترجمه ناموفق بود. " + (last_error[:200] if last_error else ""),
                "provider_status": translation_provider_status(),
            }
        translated_lines.append(translated_line)
        providers_used.append(used_provider)
        if use_cache:
            await _cache_set_line(
                db,
                cache_key,
                {"translated": translated_line, "source": source_code, "target": target_code},
                used_provider,
            )

    translated = "\n".join(translated_lines)
    unique_providers = list(dict.fromkeys([p for p in providers_used if p]))
    provider_label = ", ".join(unique_providers) if unique_providers else "cache"
    result = {
        "ok": True,
        "source_text": raw,
        "translated": translated,
        "text": translated,
        "source_language": source_code,
        "source_language_name": LANGUAGE_NAMES.get(source_code, source_code),
        "target_language": target_code,
        "target_language_name": LANGUAGE_NAMES.get(target_code, target_code),
        "detected_language": detected.get("language"),
        "detected": detected,
        "provider": provider_label,
        "providers": unique_providers,
        "lines": len(lines),
        "translated_lines": len(non_blank),
        "cache_hits": cache_hits,
        "line_breaks_preserved": len(split_lines_preserving(translated)) == len(lines),
        "fetched_at": _now().isoformat(),
    }
    if group is not None:
        await record_operation(
            db,
            action="translation.translate",
            group_id=group.id,
            user_id=user_id,
            feature="translation",
            operation="translate",
            provider=provider_label,
            status="success",
            detail={
                "source": source_code,
                "target": target_code,
                "lines": len(lines),
                "cache_hits": cache_hits,
            },
        )
    if commit:
        await db.commit()
    else:
        await db.flush()
    return result


def format_translation_reply(result: Dict[str, Any]) -> str:
    if not result.get("ok"):
        return "🌐 **ترجمه ممکن نشد**\n" + str(result.get("message") or result.get("error") or "")
    target_name = result.get("target_language_name") or result.get("target_language")
    source_name = result.get("source_language_name") or result.get("source_language")
    header = (
        f"🌐 **ترجمه به {target_name}**\n"
        f"🔤 زبان مبدأ: {source_name} | ⚙️ سرویس: {result.get('provider')}"
    )
    if result.get("cache_hits"):
        header += f" | ♻️ کش: {fa_digits(result['cache_hits'])} خط"
    return header + "\n\n" + str(result.get("translated") or "")


async def update_translation_settings(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], updates: Dict[str, Any], *, commit: bool = True
) -> Dict[str, Any]:
    clean = {k: v for k, v in (updates or {}).items() if k in {"enabled", "default_target"}}
    if "default_target" in clean:
        target = resolve_target_language(clean["default_target"])
        if not target:
            raise ValueError("زبان مقصد پشتیبانی نمی‌شود.")
        clean["default_target"] = target
    result = update_feature_settings(config, "translation", clean)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return result
