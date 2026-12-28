"""Real-sourced web services (Part 08): search/research, news and weather.

Every response carries its real source/provider, URL, timestamp and honest
status.  Results are cached in ``service_cache`` with a TTL; expired entries
may be served as clearly labelled ``stale`` when the live provider fails.
No unconfigured provider is faked; errors mention the missing environment key
names only, never secret values.
"""

from __future__ import annotations

import hashlib
import html as html_lib
import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, unquote, urlparse

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services.feature_settings import get_feature_settings, update_feature_settings
from app.bot.services.formatting import fa_digits
from app.core.config import settings
from app.core.operations import record_error, record_operation
from app.models.group import Group, GroupConfig
from app.models.part10 import ServiceCache

logger = logging.getLogger("herby.web")

DEFAULT_NEWS_FEEDS = ["https://www.mehrnews.com/rss"]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _cache_key(*parts: Any) -> str:
    raw = "|".join(str(part) for part in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:64]


async def _http_get(
    url: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 20.0,
) -> httpx.Response:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        return await client.get(url, params=params, headers=headers)


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------


async def cache_get(
    db: AsyncSession, namespace: str, key: str
) -> Optional[Dict[str, Any]]:
    row = (
        await db.execute(
            select(ServiceCache).where(
                ServiceCache.namespace == namespace, ServiceCache.cache_key == key
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    return {
        "payload": dict(row.payload or {}),
        "provider": row.provider,
        "fetched_at": _as_utc(row.fetched_at),
        "expires_at": _as_utc(row.expires_at),
        "fresh": bool(_as_utc(row.expires_at) and _as_utc(row.expires_at) > _now()),
    }


async def cache_set(
    db: AsyncSession,
    namespace: str,
    key: str,
    payload: Dict[str, Any],
    *,
    ttl_seconds: int,
    provider: Optional[str] = None,
    commit: bool = False,
) -> ServiceCache:
    moment = _now()
    expires = moment + timedelta(seconds=max(0, int(ttl_seconds)))
    row = (
        await db.execute(
            select(ServiceCache).where(
                ServiceCache.namespace == namespace, ServiceCache.cache_key == key
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = ServiceCache(
            namespace=namespace,
            cache_key=key,
            payload=payload,
            provider=provider,
            expires_at=expires,
            fetched_at=moment,
        )
        db.add(row)
    else:
        row.payload = payload
        row.provider = provider
        row.expires_at = expires
        row.fetched_at = moment
    if commit:
        await db.commit()
    else:
        await db.flush()
    return row


async def clear_cache(db: AsyncSession, *, namespace: Optional[str] = None, commit: bool = True) -> int:
    stmt = delete(ServiceCache)
    if namespace:
        stmt = stmt.where(ServiceCache.namespace == namespace)
    result = await db.execute(stmt)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return int(result.rowcount or 0)


def _cache_response(
    cached: Dict[str, Any], *, stale: bool, provider: Optional[str] = None
) -> Dict[str, Any]:
    payload = dict(cached.get("payload") or {})
    payload["cached"] = True
    payload["stale"] = stale
    payload["provider"] = provider or cached.get("provider") or payload.get("provider")
    payload["fetched_at"] = (
        cached["fetched_at"].isoformat() if cached.get("fetched_at") else None
    )
    payload["expires_at"] = cached["expires_at"].isoformat() if cached.get("expires_at") else None
    return payload


# ---------------------------------------------------------------------------
# Search / research (Brave, Tavily, Serper)
# ---------------------------------------------------------------------------


def _search_providers() -> List[str]:
    available: List[str] = []
    if str(settings.BRAVE_SEARCH_API_KEY or "").strip():
        available.append("brave")
    if str(settings.TAVILY_API_KEY or "").strip():
        available.append("tavily")
    if str(settings.SERPER_API_KEY or "").strip():
        available.append("serper")
    if bool(getattr(settings, "SEARCH_KEYLESS_ENABLED", True)):
        # Keyless providers keep the chatbot search working out of the box
        # (for example for Marvel questions) without any paid API key.
        available.extend(["duckduckgo", "wikipedia"])
    return available


def search_provider_status() -> List[Dict[str, Any]]:
    configured = set(_search_providers())
    return [
        {"provider": name, "configured": name in configured, "env": env}
        for name, env in (
            ("duckduckgo", None),
            ("wikipedia", None),
            ("brave", "BRAVE_SEARCH_API_KEY"),
            ("tavily", "TAVILY_API_KEY"),
            ("serper", "SERPER_API_KEY"),
        )
    ]


def _search_order() -> List[str]:
    wanted = str(settings.SEARCH_PROVIDER or "auto").strip().casefold()
    available = _search_providers()
    if wanted and wanted != "auto":
        aliases = {
            "ddg": "duckduckgo",
            "wiki": "wikipedia",
            "google": "serper",
        }
        wanted = aliases.get(wanted, wanted)
        return [wanted] if wanted in available else []
    return available


async def _search_brave(query: str, count: int) -> List[Dict[str, Any]]:
    resp = await _http_get(
        str(settings.BRAVE_SEARCH_BASE_URL).rstrip("/") + "/res/v1/web/search",
        params={"q": query, "count": count},
        headers={
            "X-Subscription-Token": str(settings.BRAVE_SEARCH_API_KEY).strip(),
            "Accept": "application/json",
        },
        timeout=float(settings.SEARCH_TIMEOUT_SECONDS or 20.0),
    )
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"Brave HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    results = []
    for item in ((data or {}).get("web") or {}).get("results") or []:
        results.append(
            {
                "title": str(item.get("title") or ""),
                "url": str(item.get("url") or ""),
                "snippet": str(item.get("description") or ""),
                "source": "brave",
                "published": item.get("age") or item.get("page_age"),
            }
        )
    return results[:count]


async def _search_tavily(query: str, count: int) -> List[Dict[str, Any]]:
    resp = await _http_post(
        str(settings.TAVILY_BASE_URL or "https://api.tavily.com").rstrip("/") + "/search",
        json_body={
            "api_key": str(settings.TAVILY_API_KEY).strip(),
            "query": query,
            "max_results": count,
            "include_answer": True,
        },
        timeout=float(settings.SEARCH_TIMEOUT_SECONDS or 20.0),
    )
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"Tavily HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    results = []
    for item in (data or {}).get("results") or []:
        results.append(
            {
                "title": str(item.get("title") or ""),
                "url": str(item.get("url") or ""),
                "snippet": str(item.get("content") or ""),
                "source": "tavily",
                "published": item.get("published_date"),
            }
        )
    if isinstance(data, dict) and data.get("answer"):
        results.insert(
            0,
            {
                "title": "پاسخ خلاصه Tavily",
                "url": "",
                "snippet": str(data.get("answer")),
                "source": "tavily",
                "published": None,
            },
        )
    return results[:count]


async def _search_serper(query: str, count: int) -> List[Dict[str, Any]]:
    resp = await _http_post(
        str(settings.SERPER_BASE_URL or "https://google.serper.dev").rstrip("/") + "/search",
        json_body={"q": query, "num": count},
        headers={
            "X-API-KEY": str(settings.SERPER_API_KEY).strip(),
            "Content-Type": "application/json",
        },
        timeout=float(settings.SEARCH_TIMEOUT_SECONDS or 20.0),
    )
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"Serper HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    results = []
    for item in (data or {}).get("organic") or []:
        results.append(
            {
                "title": str(item.get("title") or ""),
                "url": str(item.get("link") or ""),
                "snippet": str(item.get("snippet") or ""),
                "source": "serper",
                "published": item.get("date"),
            }
        )
    return results[:count]


# Keyless providers (Wikipedia API + DuckDuckGo HTML/Instant Answer) - no API
# key required, so web search works for the group chatbot immediately.


def _strip_html(value: Any) -> str:
    text = str(value or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def _clean_duckduckgo_url(href: str) -> str:
    raw = html_lib.unescape(str(href or "").strip())
    if not raw:
        return ""
    if raw.startswith("//"):
        raw = "https:" + raw
    parsed = urlparse(raw)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg")
        if target:
            return unquote(target[0])
    return raw


class _DuckDuckGoHTMLParser(HTMLParser):
    """Collect result anchors/snippets from DuckDuckGo's HTML endpoint."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: List[Dict[str, Any]] = []
        self._mode: Optional[str] = None
        self._root_tag: Optional[str] = None
        self._depth = 0
        self._buffer: List[str] = []
        self._href = ""

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if self._mode is not None:
            self._depth += 1
            return
        attr_map = {str(key): str(value or "") for key, value in attrs}
        classes = attr_map.get("class", "").split()
        if tag == "a" and "result__a" in classes:
            self._mode = "title"
            self._root_tag = "a"
            self._depth = 1
            self._buffer = []
            self._href = attr_map.get("href", "")
        elif any(name in classes for name in ("result__snippet", "result__snippet__text")) and tag in {
            "a",
            "div",
            "span",
            "p",
        }:
            self._mode = "snippet"
            self._root_tag = tag
            self._depth = 1
            self._buffer = []

    def handle_data(self, data: str) -> None:
        if self._mode is not None:
            self._buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._mode is None:
            return
        self._depth -= 1
        if self._depth > 0:
            return
        text = re.sub(r"\s+", " ", "".join(self._buffer)).strip()
        if self._mode == "title" and tag == "a":
            url = _clean_duckduckgo_url(self._href)
            if text and url:
                self.results.append(
                    {
                        "title": text,
                        "url": url,
                        "snippet": "",
                        "source": "duckduckgo",
                        "published": None,
                    }
                )
        elif self._mode == "snippet" and tag == self._root_tag:
            if text:
                for item in reversed(self.results):
                    if not item.get("snippet"):
                        item["snippet"] = text
                        break
        self._mode = None
        self._root_tag = None
        self._depth = 0
        self._buffer = []
        self._href = ""


def _flatten_ddg_topics(items: Any, out: List[Dict[str, Any]], limit: int) -> None:
    if not isinstance(items, list):
        return
    for item in items:
        if len(out) >= limit:
            return
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("Topics"), list):
            _flatten_ddg_topics(item["Topics"], out, limit)
            continue
        text = _strip_html(item.get("Text"))
        url = str(item.get("FirstURL") or "").strip()
        if not text:
            continue
        title = text.split(" - ", 1)[0].strip()[:160]
        out.append(
            {
                "title": title or text[:160],
                "url": url,
                "snippet": text[:500],
                "source": "duckduckgo",
                "published": None,
            }
        )


async def _search_duckduckgo(query: str, count: int) -> List[Dict[str, Any]]:
    """Keyless DuckDuckGo search: Instant Answer API + HTML results."""

    timeout = float(settings.SEARCH_TIMEOUT_SECONDS or 20.0)
    results: List[Dict[str, Any]] = []
    errors: List[str] = []
    try:
        resp = await _http_get(
            "https://api.duckduckgo.com/",
            params={
                "q": query,
                "format": "json",
                "no_html": 1,
                "skip_disambig": 1,
                "no_redirect": 1,
            },
            timeout=timeout,
        )
        if int(resp.status_code or 0) >= 400:
            errors.append(f"duckduckgo instant answer HTTP {resp.status_code}")
        else:
            data = resp.json() if hasattr(resp, "json") else {}
            data = data if isinstance(data, dict) else {}
            abstract = _strip_html(data.get("AbstractText") or data.get("Answer"))
            abstract_url = str(data.get("AbstractURL") or "").strip()
            if abstract:
                results.append(
                    {
                        "title": _strip_html(data.get("Heading")) or "پاسخ خلاصه DuckDuckGo",
                        "url": abstract_url,
                        "snippet": abstract[:600],
                        "source": "duckduckgo",
                        "published": None,
                    }
                )
            _flatten_ddg_topics(data.get("Results"), results, count)
            _flatten_ddg_topics(data.get("RelatedTopics"), results, count)
    except Exception as exc:
        errors.append(str(exc))

    if len(results) < count:
        try:
            resp = await _http_get(
                "https://html.duckduckgo.com/html/",
                params={"q": query},
                headers={"User-Agent": "Mozilla/5.0 (compatible; HerbyBot/1.0)"},
                timeout=timeout,
            )
            if int(resp.status_code or 0) >= 400:
                errors.append(f"duckduckgo html HTTP {resp.status_code}")
            else:
                parser = _DuckDuckGoHTMLParser()
                parser.feed(str(getattr(resp, "text", "") or ""))
                seen = {item.get("url") for item in results if item.get("url")}
                for item in parser.results:
                    url = item.get("url")
                    if url and url in seen:
                        continue
                    if url:
                        seen.add(url)
                    results.append(item)
                    if len(results) >= count:
                        break
        except Exception as exc:
            errors.append(str(exc))

    if not results and errors:
        raise RuntimeError("؛ ".join(errors)[:300])
    return results[:count]


async def _search_wikipedia(query: str, count: int) -> List[Dict[str, Any]]:
    """Keyless Wikipedia search API (fa for Persian queries, else en)."""

    timeout = float(settings.SEARCH_TIMEOUT_SECONDS or 20.0)
    has_persian = bool(re.search(r"[\u0600-\u06FF]", query))
    languages = ["fa", "en"] if has_persian else ["en"]

    async def _query_lang(lang: str) -> List[Dict[str, Any]]:
        resp = await _http_get(
            f"https://{lang}.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": count,
                "format": "json",
                "utf8": 1,
            },
            headers={"User-Agent": "HerbyBot/1.0 (Eitaa group assistant)"},
            timeout=timeout,
        )
        if int(resp.status_code or 0) >= 400:
            raise RuntimeError(f"Wikipedia HTTP {resp.status_code}")
        data = resp.json() if hasattr(resp, "json") else {}
        rows = ((data or {}).get("query") or {}).get("search") or []
        items: List[Dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            title = str(row.get("title") or "").strip()
            if not title:
                continue
            items.append(
                {
                    "title": title,
                    "url": f"https://{lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}",
                    "snippet": _strip_html(row.get("snippet"))[:500],
                    "source": "wikipedia",
                    "published": row.get("timestamp"),
                }
            )
        return items

    last_error = ""
    for lang in languages:
        try:
            items = await _query_lang(lang)
            if items:
                return items[:count]
        except Exception as exc:
            last_error = str(exc)
            continue
    if last_error:
        raise RuntimeError(last_error[:300])
    return []


async def _http_post(
    url: str,
    *,
    json_body: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 20.0,
) -> httpx.Response:
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        return await client.post(url, json=json_body or {}, headers=request_headers)


_SEARCH_HANDLERS = {
    "brave": _search_brave,
    "tavily": _search_tavily,
    "serper": _search_serper,
    "duckduckgo": _search_duckduckgo,
    "wikipedia": _search_wikipedia,
}


async def search_web(
    db: AsyncSession,
    query: str,
    *,
    group: Optional[Group] = None,
    config: Optional[GroupConfig] = None,
    max_results: Optional[int] = None,
    commit: bool = False,
    use_cache: bool = True,
) -> Dict[str, Any]:
    """Live web search with source citations, timestamps and TTL cache."""

    clean = " ".join(str(query or "").split()).strip()
    if not clean:
        return {"ok": False, "error": "empty_query", "message": "عبارت جستجو را بنویس.", "results": []}
    if not settings.SEARCH_ENABLED:
        return {"ok": False, "error": "disabled", "message": "جستجوی اینترنتی غیرفعال است.", "results": []}
    if group is not None:
        section = get_feature_settings(config, "search")
        if not section.get("enabled", True):
            return {"ok": False, "error": "section_disabled", "message": "جستجو برای این گروه غیرفعال است.", "results": []}
        section_limit = int(section.get("max_results") or settings.SEARCH_MAX_RESULTS)
    else:
        section_limit = int(settings.SEARCH_MAX_RESULTS)
    count = max(1, min(int(max_results or section_limit or 5), int(settings.SEARCH_MAX_RESULTS), 10))

    namespace = f"search:{group.id if group is not None else 'global'}"
    key = _cache_key(clean.casefold(), count)
    if use_cache:
        cached = await cache_get(db, namespace, key)
        if cached and cached.get("fresh"):
            return {**_cache_response(cached, stale=False), "ok": True}

    order = _search_order()
    if not order:
        if use_cache:
            cached = await cache_get(db, namespace, key)
            if cached:
                return {**_cache_response(cached, stale=True), "ok": True}
        return {
            "ok": False,
            "error": "no_provider_configured",
            "message": "هیچ موتور جستجویی فعال نیست؛ کلید Brave / Tavily / Serper تنظیم نشده و جستجوی بدون کلید (ویکی‌پدیا/DuckDuckGo) هم غیرفعال است.",
            "provider_status": search_provider_status(),
            "results": [],
        }
    last_error = ""
    empty_providers: List[str] = []
    for provider in order:
        handler = _SEARCH_HANDLERS.get(provider)
        if handler is None:
            continue
        try:
            results = await handler(clean, count)
            if not results:
                empty_providers.append(provider)
                continue
            payload = {
                "query": clean,
                "provider": provider,
                "results": results,
                "source": f"search:{provider}",
                "fetched_at": _now().isoformat(),
                "urls": [item.get("url") for item in results if item.get("url")],
                "stale": False,
                "cached": False,
                "count": len(results),
            }
            await cache_set(
                db,
                namespace,
                key,
                payload,
                ttl_seconds=int(settings.PROVIDER_CACHE_TTL_SECONDS),
                provider=provider,
            )
            if group is not None:
                await record_operation(
                    db,
                    action="search.query",
                    group_id=group.id,
                    feature="search",
                    operation="search",
                    provider=provider,
                    status="success",
                    detail={"results": len(results), "cached": False},
                )
            if commit:
                await db.commit()
            else:
                await db.flush()
            return {"ok": True, **payload}
        except Exception as exc:
            last_error = str(exc)
            logger.warning("Search provider %s failed: %s", provider, exc)
            continue

    if use_cache:
        cached = await cache_get(db, namespace, key)
        if cached:
            return {
                **_cache_response(cached, stale=True),
                "ok": True,
                "stale": True,
                "warning": "نتیجه تازه دریافت نشد؛ آخرین نتیجه ذخیره‌شده (کهنه) نمایش داده می‌شود.",
            }
    if empty_providers and not last_error:
        return {
            "ok": False,
            "error": "no_results",
            "message": "نتیجه‌ای در وب پیدا نشد.",
            "results": [],
            "provider_status": search_provider_status(),
        }
    if group is not None:
        await record_error(db, source="web.search", message=last_error or "search failed", group_id=group.id)
    return {
        "ok": False,
        "error": "search_failed",
        "message": "جستجو ناموفق بود. " + (last_error[:200] if last_error else ""),
        "results": [],
        "provider_status": search_provider_status(),
    }


def format_search_reply(result: Dict[str, Any], *, limit: int = 5) -> str:
    if not result.get("ok"):
        return "🔎 **جستجو ممکن نشد**\n" + str(result.get("message") or result.get("error") or "")
    items = result.get("results") or []
    header = "🔎 **نتیجه جستجو**"
    if result.get("stale"):
        header += " (نتیجه کهنه از کش)"
    lines = [header, f"🗣 پرسش: {result.get('query', '')}", f"🔗 منبع: {result.get('provider')} | ⏱ {fa_digits(str(result.get('fetched_at') or '')[:19])}"]
    if not items:
        lines.append("نتیجه‌ای پیدا نشد.")
        return "\n".join(lines)
    for idx, item in enumerate(items[:limit], start=1):
        lines.append("")
        lines.append(f"{fa_digits(idx)}. **{item.get('title') or 'بدون عنوان'}**")
        if item.get("snippet"):
            lines.append(f"   {str(item['snippet'])[:280]}")
        if item.get("url"):
            lines.append(f"   🔗 {item['url']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# News (GNews / NewsAPI / RSS incl. Mehr)
# ---------------------------------------------------------------------------


def _rss_feeds() -> List[str]:
    raw = str(settings.NEWS_RSS_FEEDS or "").strip()
    feeds = [part.strip() for part in raw.split(",") if part.strip()]
    if not feeds:
        feeds = list(DEFAULT_NEWS_FEEDS)
    return feeds


def news_provider_status() -> List[Dict[str, Any]]:
    return [
        {"provider": "gnews", "configured": bool(str(settings.GNEWS_API_KEY or "").strip()), "env": "GNEWS_API_KEY"},
        {"provider": "newsapi", "configured": bool(str(settings.NEWS_API_KEY or "").strip()), "env": "NEWS_API_KEY"},
        {"provider": "rss", "configured": bool(_rss_feeds()), "env": "NEWS_RSS_FEEDS", "feeds": _rss_feeds()},
    ]


def _news_order() -> List[str]:
    wanted = str(settings.NEWS_PROVIDER or "auto").strip().casefold()
    if wanted and wanted != "auto":
        if wanted == "rss":
            return ["rss"]
        if wanted == "gnews" and str(settings.GNEWS_API_KEY or "").strip():
            return ["gnews"]
        if wanted == "newsapi" and str(settings.NEWS_API_KEY or "").strip():
            return ["newsapi"]
        return []
    order: List[str] = []
    if str(settings.GNEWS_API_KEY or "").strip():
        order.append("gnews")
    if str(settings.NEWS_API_KEY or "").strip():
        order.append("newsapi")
    order.append("rss")
    return order


async def _news_gnews(query: str, max_items: int) -> List[Dict[str, Any]]:
    params: Dict[str, Any] = {
        "token": str(settings.GNEWS_API_KEY).strip(),
        "lang": "fa",
        "max": max_items,
    }
    if query:
        params["q"] = query
    resp = await _http_get(
        str(settings.GNEWS_BASE_URL or "https://gnews.io/api/v4").rstrip("/") + "/top-headlines",
        params=params,
        timeout=float(settings.NEWS_TIMEOUT_SECONDS or 20.0),
    )
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"GNews HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    return [
        {
            "title": str(item.get("title") or ""),
            "url": str(item.get("url") or ""),
            "snippet": str(item.get("description") or ""),
            "source": str((item.get("source") or {}).get("name") or "gnews"),
            "published": item.get("publishedAt"),
        }
        for item in (data or {}).get("articles") or []
    ][:max_items]


async def _news_newsapi(query: str, max_items: int) -> List[Dict[str, Any]]:
    params: Dict[str, Any] = {
        "apiKey": str(settings.NEWS_API_KEY).strip(),
        "pageSize": max_items,
        "language": "fa",
    }
    path = "/top-headlines" if not query else "/everything"
    if query:
        params["q"] = query
    else:
        params["country"] = "ir"
    resp = await _http_get(
        str(settings.NEWSAPI_BASE_URL or "https://newsapi.org/v2").rstrip("/") + path,
        params=params,
        timeout=float(settings.NEWS_TIMEOUT_SECONDS or 20.0),
    )
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"NewsAPI HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    return [
        {
            "title": str(item.get("title") or ""),
            "url": str(item.get("url") or ""),
            "snippet": str(item.get("description") or ""),
            "source": str((item.get("source") or {}).get("name") or "newsapi"),
            "published": item.get("publishedAt"),
        }
        for item in (data or {}).get("articles") or []
    ][:max_items]


async def _news_rss(query: str, max_items: int) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    errors: List[str] = []
    needle = query.casefold().strip()
    for feed in _rss_feeds():
        try:
            resp = await _http_get(feed, timeout=float(settings.NEWS_TIMEOUT_SECONDS or 20.0))
            if int(resp.status_code or 0) >= 400:
                raise RuntimeError(f"HTTP {resp.status_code}")
            root = ET.fromstring(resp.content)
            feed_title = (root.findtext(".//channel/title") or "RSS").strip()
            for node in root.iter("item"):
                title = (node.findtext("title") or "").strip()
                if not title:
                    continue
                desc = (node.findtext("description") or "").strip()
                link = (node.findtext("link") or "").strip()
                if needle and needle not in title.casefold() and needle not in desc.casefold():
                    continue
                results.append(
                    {
                        "title": title,
                        "url": link,
                        "snippet": desc[:400],
                        "source": feed_title,
                        "published": (node.findtext("pubDate") or "").strip() or None,
                    }
                )
                if len(results) >= max_items:
                    return results
        except Exception as exc:
            errors.append(f"{feed}: {exc}")
            continue
    if not results and errors:
        raise RuntimeError("; ".join(errors)[:300])
    return results[:max_items]


_NEWS_HANDLERS = {"gnews": _news_gnews, "newsapi": _news_newsapi, "rss": _news_rss}


async def get_news_items(
    db: AsyncSession,
    *,
    query: str = "",
    group: Optional[Group] = None,
    config: Optional[GroupConfig] = None,
    max_items: Optional[int] = None,
    commit: bool = False,
    use_cache: bool = True,
) -> Dict[str, Any]:
    clean = " ".join(str(query or "").split()).strip()
    if not settings.NEWS_ENABLED:
        return {"ok": False, "error": "disabled", "message": "اخبار غیرفعال است.", "items": []}
    if group is not None:
        section = get_feature_settings(config, "news")
        if not section.get("enabled", True):
            return {"ok": False, "error": "section_disabled", "message": "اخبار برای این گروه غیرفعال است.", "items": []}
        section_limit = int(section.get("max_items") or settings.NEWS_MAX_ITEMS)
        keywords = section.get("keywords") or []
        if not clean and keywords:
            clean = str(keywords[0])
    else:
        section_limit = int(settings.NEWS_MAX_ITEMS)
    count = max(1, min(int(max_items or section_limit or settings.NEWS_MAX_ITEMS), int(settings.NEWS_MAX_ITEMS), 20))
    namespace = "news"
    key = _cache_key(clean.casefold(), count)
    if use_cache:
        cached = await cache_get(db, namespace, key)
        if cached and cached.get("fresh"):
            return {**_cache_response(cached, stale=False), "ok": True}

    last_error = ""
    for provider in _news_order():
        handler = _NEWS_HANDLERS.get(provider)
        if handler is None:
            continue
        try:
            items = await handler(clean, count)
            if provider != "rss" and clean:
                needle = clean.casefold()
                items = [
                    item for item in items
                    if needle in (item.get("title") or "").casefold()
                    or needle in (item.get("snippet") or "").casefold()
                ] or items
            payload = {
                "provider": provider,
                "query": clean,
                "items": items,
                "count": len(items),
                "urls": [item.get("url") for item in items if item.get("url")],
                "source": f"news:{provider}",
                "fetched_at": _now().isoformat(),
                "stale": False,
                "cached": False,
            }
            await cache_set(
                db, namespace, key, payload,
                ttl_seconds=int(settings.NEWS_CACHE_TTL_SECONDS), provider=provider,
            )
            if group is not None:
                await record_operation(
                    db, action="news.fetch", group_id=group.id, feature="news",
                    operation="news", provider=provider, status="success",
                    detail={"items": len(items), "cached": False},
                )
            if commit:
                await db.commit()
            else:
                await db.flush()
            return {"ok": True, **payload}
        except Exception as exc:
            last_error = str(exc)
            logger.warning("News provider %s failed: %s", provider, exc)
            continue

    if use_cache:
        cached = await cache_get(db, namespace, key)
        if cached:
            return {
                **_cache_response(cached, stale=True),
                "ok": True,
                "stale": True,
                "warning": "دریافت تازه ناموفق بود؛ آخرین اخبار ذخیره‌شده (کهنه) نمایش داده می‌شود.",
            }
    if group is not None:
        await record_error(db, source="web.news", message=last_error or "news failed", group_id=group.id)
    return {
        "ok": False,
        "error": "news_failed",
        "message": "دریافت اخبار ناموفق بود. " + (last_error[:200] if last_error else ""),
        "items": [],
        "provider_status": news_provider_status(),
    }


def format_news_reply(result: Dict[str, Any], *, limit: int = 8) -> str:
    if not result.get("ok"):
        return "📰 **دریافت اخبار ناموفق بود**\n" + str(result.get("message") or result.get("error") or "")
    items = result.get("items") or []
    header = "📰 **آخرین اخبار**"
    if result.get("stale"):
        header += " (کش کهنه)"
    lines = [header, f"🔗 منبع: {result.get('provider')} | ⏱ {fa_digits(str(result.get('fetched_at') or '')[:19])}"]
    if not items:
        lines.append("خبری پیدا نشد.")
        return "\n".join(lines)
    emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
    for idx, item in enumerate(items[:limit]):
        marker = emojis[idx] if idx < len(emojis) else f"{idx + 1}."
        lines.append("")
        lines.append(f"{marker} {item.get('title') or ''}")
        if item.get("source"):
            lines.append(f"   📰 {item.get('source')}")
        if item.get("url"):
            lines.append(f"   🔗 {item.get('url')}")
        if item.get("published"):
            lines.append(f"   🕒 {item.get('published')}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Weather (Open-Meteo / OpenWeatherMap / WeatherAPI)
# ---------------------------------------------------------------------------

WEATHER_CODES: Dict[int, str] = {
    0: "آسمان صاف ☀️", 1: "عمدتاً صاف 🌤️", 2: "نیمه‌ابری ⛅", 3: "ابری ☁️",
    45: "مه‌آلود 🌫️", 48: "مه یخ‌زده 🌫️", 51: "نم‌نم باران 🌦️", 53: "باران خفیف 🌦️",
    55: "باران ملایم 🌧️", 56: "باران یخ‌زده 🌧️", 57: "باران یخ‌زده شدید 🌧️",
    61: "باران سبک 🌧️", 63: "باران 🌧️", 65: "باران شدید 🌧️", 66: "باران یخ‌زده 🌧️",
    67: "باران یخ‌زده شدید 🌧️", 71: "برف سبک ❄️", 73: "برف ❄️", 75: "برف سنگین ❄️",
    77: "دانه‌های برف 🌨️", 80: "رگبار پراکنده 🌦️", 81: "رگبار 🌦️", 82: "رگبار شدید ⛈️",
    85: "رگبار برف 🌨️", 86: "رگبار برف شدید 🌨️", 95: "رعدوبرق ⛈️",
    96: "رعدوبرق با تگرگ ⛈️", 99: "رعدوبرق شدید با تگرگ ⛈️",
}


def weather_provider_status() -> List[Dict[str, Any]]:
    return [
        {"provider": "open-meteo", "configured": True, "env": [], "note": "بدون کلید"},
        {"provider": "openweathermap", "configured": bool(str(settings.OPENWEATHER_API_KEY or "").strip()), "env": "OPENWEATHER_API_KEY"},
        {"provider": "weatherapi", "configured": bool(str(settings.WEATHERAPI_KEY or "").strip()), "env": "WEATHERAPI_KEY"},
    ]


def _weather_order() -> List[str]:
    wanted = str(settings.WEATHER_PROVIDER or "auto").strip().casefold()
    if wanted and wanted != "auto":
        if wanted == "open-meteo":
            return ["open-meteo"]
        if wanted == "openweathermap" and str(settings.OPENWEATHER_API_KEY or "").strip():
            return ["openweathermap"]
        if wanted == "weatherapi" and str(settings.WEATHERAPI_KEY or "").strip():
            return ["weatherapi"]
        return []
    order = ["open-meteo"]
    if str(settings.OPENWEATHER_API_KEY or "").strip():
        order.append("openweathermap")
    if str(settings.WEATHERAPI_KEY or "").strip():
        order.append("weatherapi")
    return order


def _weather_code_label(code: Any) -> str:
    try:
        return WEATHER_CODES.get(int(code), "نامشخص 🌡️")
    except (TypeError, ValueError):
        return "نامشخص 🌡️"


async def _weather_open_meteo(city: str, days: int) -> Dict[str, Any]:
    geocode = None
    for language in ("fa", "en"):
        resp = await _http_get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": city, "count": 1, "language": language, "format": "json"},
            timeout=float(settings.WEATHER_TIMEOUT_SECONDS or 20.0),
        )
        if int(resp.status_code or 0) >= 400:
            raise RuntimeError(f"Open-Meteo geocoding HTTP {resp.status_code}")
        results = (resp.json() if hasattr(resp, "json") else {}).get("results") or []
        if results:
            geocode = results[0]
            break
    if not geocode:
        return {"ok": False, "error": "not_found", "message": f"مکانی با نام «{city}» پیدا نشد."}
    lat, lon = geocode.get("latitude"), geocode.get("longitude")
    place = geocode.get("name") or city
    parts = [str(place)]
    if geocode.get("admin1") and str(geocode.get("admin1")) != str(place):
        parts.append(str(geocode.get("admin1")))
    if geocode.get("country"):
        parts.append(str(geocode.get("country")))
    location = "، ".join(dict.fromkeys(parts))
    forecast_resp = await _http_get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min",
            "timezone": "auto",
            "forecast_days": max(1, min(days + 1, 8)),
        },
        timeout=float(settings.WEATHER_TIMEOUT_SECONDS or 20.0),
    )
    if int(forecast_resp.status_code or 0) >= 400:
        raise RuntimeError(f"Open-Meteo forecast HTTP {forecast_resp.status_code}")
    data = forecast_resp.json() if hasattr(forecast_resp, "json") else {}
    current = data.get("current") or {}
    daily = data.get("daily") or {}
    forecast = []
    times = daily.get("time") or []
    for idx, day in enumerate(times[: max(1, days)]):
        forecast.append(
            {
                "date": day,
                "code": (daily.get("weather_code") or [None] * len(times))[idx],
                "label": _weather_code_label((daily.get("weather_code") or [None] * len(times))[idx]),
                "max": (daily.get("temperature_2m_max") or [None] * len(times))[idx],
                "min": (daily.get("temperature_2m_min") or [None] * len(times))[idx],
            }
        )
    return {
        "ok": True,
        "provider": "open-meteo",
        "location": location,
        "latitude": lat,
        "longitude": lon,
        "current": {
            "temperature": current.get("temperature_2m"),
            "apparent": current.get("apparent_temperature"),
            "humidity": current.get("relative_humidity_2m"),
            "wind": current.get("wind_speed_10m"),
            "code": current.get("weather_code"),
            "label": _weather_code_label(current.get("weather_code")),
        },
        "forecast": forecast,
        "forecast_source": "https://open-meteo.com/",
        "fetched_at": _now().isoformat(),
    }


async def _weather_openweather(city: str, days: int) -> Dict[str, Any]:
    key = str(settings.OPENWEATHER_API_KEY or "").strip()
    resp = await _http_get(
        "https://api.openweathermap.org/data/2.5/forecast",
        params={"q": city, "appid": key, "units": "metric", "lang": "fa", "cnt": max(1, min(days * 8, 40))},
        timeout=float(settings.WEATHER_TIMEOUT_SECONDS or 20.0),
    )
    if int(resp.status_code or 0) == 404:
        return {"ok": False, "error": "not_found", "message": f"مکانی با نام «{city}» پیدا نشد."}
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"OpenWeatherMap HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    entries = data.get("list") or []
    if not entries:
        return {"ok": False, "error": "empty", "message": "داده هواشناسی برنگشت."}
    first = entries[0]
    daily: Dict[str, Dict[str, Any]] = {}
    from datetime import datetime as _dt
    for entry in entries:
        stamp = _dt.fromtimestamp(int(entry.get("dt", 0)), tz=timezone.utc).strftime("%Y-%m-%d")
        temp = ((entry.get("main") or {}).get("temp"))
        row = daily.setdefault(stamp, {"date": stamp, "max": temp, "min": temp, "label": "", "code": None})
        if temp is not None:
            row["max"] = max(row["max"] if row["max"] is not None else temp, temp)
            row["min"] = min(row["min"] if row["min"] is not None else temp, temp)
        if not row["label"]:
            row["label"] = str(((entry.get("weather") or [{}])[0]).get("description") or "")
    forecast = list(daily.values())[: max(1, days)]
    city_name = (data.get("city") or {}).get("name") or city
    return {
        "ok": True,
        "provider": "openweathermap",
        "location": str(city_name),
        "current": {
            "temperature": (first.get("main") or {}).get("temp"),
            "apparent": (first.get("main") or {}).get("feels_like"),
            "humidity": (first.get("main") or {}).get("humidity"),
            "wind": (first.get("wind") or {}).get("speed"),
            "code": ((first.get("weather") or [{}])[0]).get("id"),
            "label": str(((first.get("weather") or [{}])[0]).get("description") or ""),
        },
        "forecast": forecast,
        "forecast_source": "https://openweathermap.org/",
        "fetched_at": _now().isoformat(),
    }


async def _weather_weatherapi(city: str, days: int) -> Dict[str, Any]:
    key = str(settings.WEATHERAPI_KEY or "").strip()
    resp = await _http_get(
        "https://api.weatherapi.com/v1/forecast.json",
        params={"key": key, "q": city, "days": max(1, min(days, 7)), "lang": "fa"},
        timeout=float(settings.WEATHER_TIMEOUT_SECONDS or 20.0),
    )
    if int(resp.status_code or 0) == 400:
        return {"ok": False, "error": "not_found", "message": f"مکانی با نام «{city}» پیدا نشد."}
    if int(resp.status_code or 0) >= 400:
        raise RuntimeError(f"WeatherAPI HTTP {resp.status_code}")
    data = resp.json() if hasattr(resp, "json") else {}
    cur = data.get("current") or {}
    loc = data.get("location") or {}
    forecast = []
    for day in ((data.get("forecast") or {}).get("forecastday") or [])[: max(1, days)]:
        d = day.get("day") or {}
        cond = d.get("condition") or {}
        forecast.append(
            {
                "date": day.get("date"),
                "code": cond.get("code"),
                "label": cond.get("text") or "",
                "max": d.get("maxtemp_c"),
                "min": d.get("mintemp_c"),
            }
        )
    return {
        "ok": True,
        "provider": "weatherapi",
        "location": "، ".join(filter(None, [loc.get("name"), loc.get("region"), loc.get("country")])) or city,
        "current": {
            "temperature": cur.get("temp_c"),
            "apparent": cur.get("feelslike_c"),
            "humidity": cur.get("humidity"),
            "wind": cur.get("wind_kph"),
            "code": (cur.get("condition") or {}).get("code"),
            "label": (cur.get("condition") or {}).get("text") or "",
        },
        "forecast": forecast,
        "forecast_source": "https://www.weatherapi.com/",
        "fetched_at": _now().isoformat(),
    }


_WEATHER_HANDLERS = {
    "open-meteo": _weather_open_meteo,
    "openweathermap": _weather_openweather,
    "weatherapi": _weather_weatherapi,
}


def _weather_cache_ns(group: Optional[Group]) -> str:
    return f"weather:{group.id if group is not None else 'global'}"


async def get_weather_data(
    db: AsyncSession,
    city: str,
    *,
    group: Optional[Group] = None,
    config: Optional[GroupConfig] = None,
    now: Optional[datetime] = None,
    commit: bool = False,
    use_cache: bool = True,
) -> Dict[str, Any]:
    clean = " ".join(str(city or "").split()).strip().strip("«»\"'“”`.,،؛;:!؟?")
    if group is not None:
        section = get_feature_settings(config, "weather")
        if not section.get("enabled", True):
            return {"ok": False, "error": "section_disabled", "message": "هواشناسی برای این گروه غیرفعال است."}
        if not clean:
            clean = str(section.get("default_city") or "تهران").strip()
        days = int(section.get("forecast_days") or settings.WEATHER_FORECAST_DAYS)
    else:
        days = int(settings.WEATHER_FORECAST_DAYS)
    if not clean:
        return {"ok": False, "error": "empty_city", "message": "نام شهر را بنویس؛ مثلاً «هوا تهران»."}
    if len(clean) > 80:
        return {"ok": False, "error": "city_too_long", "message": "نام مکان طولانی است."}
    if not settings.WEATHER_ENABLED:
        return {"ok": False, "error": "disabled", "message": "هواشناسی غیرفعال است."}
    days = max(1, min(days, 7, int(settings.WEATHER_FORECAST_DAYS)))
    namespace = _weather_cache_ns(group)
    key = _cache_key(clean.casefold(), days)
    if use_cache:
        cached = await cache_get(db, namespace, key)
        if cached and cached.get("fresh"):
            return {**_cache_response(cached, stale=False), "ok": True}

    last_error = ""
    not_found_message = ""
    for provider in _weather_order():
        handler = _WEATHER_HANDLERS.get(provider)
        if handler is None:
            continue
        try:
            result = await handler(clean, days)
            if not result.get("ok"):
                if result.get("error") == "not_found":
                    not_found_message = result.get("message") or ""
                    continue
                raise RuntimeError(result.get("message") or "weather provider failed")
            result.update({"cached": False, "stale": False, "source": f"weather:{provider}"})
            await cache_set(
                db, namespace, key, result,
                ttl_seconds=int(settings.WEATHER_CACHE_TTL_SECONDS), provider=provider,
            )
            if group is not None:
                await record_operation(
                    db, action="weather.fetch", group_id=group.id, feature="weather",
                    operation="weather", provider=provider, status="success",
                    detail={"city": clean, "cached": False},
                )
            if commit:
                await db.commit()
            else:
                await db.flush()
            return result
        except Exception as exc:
            last_error = str(exc)
            logger.warning("Weather provider %s failed: %s", provider, exc)
            continue

    if not_found_message and not last_error:
        return {"ok": False, "error": "not_found", "message": not_found_message}
    if use_cache:
        cached = await cache_get(db, namespace, key)
        if cached:
            return {
                **_cache_response(cached, stale=True),
                "ok": True,
                "stale": True,
                "warning": "دریافت تازه ناموفق بود؛ آخرین داده هواشناسی ذخیره‌شده (کهنه) نمایش داده می‌شود.",
            }
    if group is not None:
        await record_error(db, source="web.weather", message=last_error or "weather failed", group_id=group.id)
    return {
        "ok": False,
        "error": "weather_failed",
        "message": "دریافت اطلاعات هوا ناموفق بود. " + (
            not_found_message or last_error[:200] or "اتصال اینترنت را بررسی کن."
        ),
        "provider_status": weather_provider_status(),
    }


def format_weather_reply(data: Dict[str, Any]) -> str:
    if not data.get("ok"):
        return "🌦️ **دریافت هوا ممکن نشد**\n" + str(data.get("message") or data.get("error") or "")
    from app.bot.services.formatting import fa_digits
    from app.bot.services.fun import _fa_short
    cur = data.get("current") or {}
    header = f"🌦️ **هوای {data.get('location') or ''}**"
    if data.get("stale"):
        header += " (داده کهنه از کش)"
    lines = [
        header,
        "",
        f"🌡 دما: {_fa_short(cur.get('temperature'))}°C (احساس {_fa_short(cur.get('apparent'))}°C)",
        f"☁️ وضعیت: {cur.get('label') or _weather_code_label(cur.get('code'))}",
        f"💧 رطوبت: {_fa_short(cur.get('humidity'))}٪ | 💨 باد: {_fa_short(cur.get('wind'))} km/h",
    ]
    forecast = data.get("forecast") or []
    if forecast:
        lines.extend(["", f"🗓 **پیش‌بینی {fa_digits(len(forecast))} روزه:**"])
        for day in forecast:
            lines.append(
                f"• {fa_digits(str(day.get('date') or ''))}: {day.get('label') or _weather_code_label(day.get('code'))} "
                f"({_fa_short(day.get('max'))}° / {_fa_short(day.get('min'))}°)"
            )
    lines.extend(
        [
            "",
            f"🔗 منبع: {data.get('provider')} | ⏱ {fa_digits(str(data.get('fetched_at') or '')[:19])}",
        ]
    )
    return "\n".join(lines)


def update_web_settings(
    config: Optional[GroupConfig],
    section: str,
    updates: Dict[str, Any],
) -> Dict[str, Any]:
    allowed = {
        "search": {"enabled", "max_results"},
        "news": {"enabled", "max_items", "keywords"},
        "weather": {"enabled", "default_city", "forecast_days"},
    }.get(section, set())
    clean = {k: v for k, v in (updates or {}).items() if k in allowed}
    if section == "search" and "max_results" in clean:
        clean["max_results"] = max(1, min(int(clean["max_results"]), 10))
    if section == "news" and "max_items" in clean:
        clean["max_items"] = max(1, min(int(clean["max_items"]), 20))
    if section == "weather" and "forecast_days" in clean:
        clean["forecast_days"] = max(1, min(int(clean["forecast_days"]), 7))
    return update_feature_settings(config, section, clean)
