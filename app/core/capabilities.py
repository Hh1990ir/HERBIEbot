"""Honest platform and provider capability registry (Part 10).

Secrets are only reported as configured / missing by environment variable
name; no value is ever returned or logged.
"""

from __future__ import annotations

from typing import Any, Dict, List

from app.core.config import settings

PLATFORM_CAPABILITIES: Dict[str, Dict[str, Any]] = {
    "eitaa": {
        "label": "ایتا (Eitaa)",
        "runtime": "signed-in Eitaa Web bridge + webhook + file outbox",
        "telegram_api": False,
        "text": "supported",
        "reply": "supported (bridge replies to triggering message id)",
        "photo": "queued to bridge (generated images stored safely then queued)",
        "document_file": "unsupported (bridge currently has no outbound file send action)",
        "voice_audio": "generated honestly as real files; outbound voice delivery unsupported unless bridge supports it",
        "actions": [
            "sync_locks", "ban", "unban", "mute", "unmute", "kick", "warn",
            "pin", "unpin", "delete", "purge", "rename", "rules_send",
        ],
        "delivery_truth": "Outbox queueing is not delivery; only bridge result files mark success.",
        "live_verified": False,
    },
    "telegram": {
        "label": "تلگرام (legacy stub)",
        "runtime": "503 stub — not functional in this deployment",
        "telegram_api": False,
        "text": "unsupported",
        "reply": "unsupported",
        "photo": "unsupported",
        "document_file": "unsupported",
        "voice_audio": "unsupported",
        "actions": [],
        "delivery_truth": "Legacy endpoint /api/v1/webhook/telegram returns 503.",
        "live_verified": False,
    },
}


def _configured(*env_names: str, require_all: bool = True) -> bool:
    values = [bool(str(getattr(settings, name, "") or "").strip()) for name in env_names]
    if not values:
        return False
    return all(values) if require_all else any(values)


def provider_registry() -> List[Dict[str, Any]]:
    """Return provider configuration status without exposing any secret."""

    # AI
    entries: List[Dict[str, Any]] = [
        # AI — single local Ollama (Gemma 4) engine; no cloud LLM chain
        {"kind": "ai", "provider": "ollama", "enabled": bool(settings.AI_ENABLED and settings.OLLAMA_ENABLED),
         "configured": bool(str(settings.OLLAMA_BASE_URL or "").strip()),
         "env": ["OLLAMA_BASE_URL", "OLLAMA_MODEL"],
         "model": settings.OLLAMA_MODEL,
         "thinking": bool(settings.OLLAMA_THINK),
         "mode": "local native /api/chat + /api/tags (unified engine)"},
        # Image (isolated media service, not a chat LLM)
        {"kind": "image", "provider": "nvidia", "enabled": bool(settings.IMAGE_GENERATION_ENABLED and settings.NVIDIA_IMAGE_ENABLED),
         "configured": _configured("NVIDIA_API_KEY"), "env": ["NVIDIA_API_KEY"],
         "model": settings.NVIDIA_IMAGE_MODEL},
        # TTS
        {"kind": "tts", "provider": "openai", "enabled": bool(settings.TTS_ENABLED),
         "configured": _configured("OPENAI_API_KEY"), "env": ["OPENAI_API_KEY"],
         "model": settings.OPENAI_TTS_MODEL},
        {"kind": "tts", "provider": "elevenlabs", "enabled": bool(settings.TTS_ENABLED),
         "configured": _configured("ELEVENLABS_API_KEY"), "env": ["ELEVENLABS_API_KEY"]},
        {"kind": "tts", "provider": "google", "enabled": bool(settings.TTS_ENABLED),
         "configured": _configured("GOOGLE_TTS_API_KEY"), "env": ["GOOGLE_TTS_API_KEY"]},
        # Search
        {"kind": "search", "provider": "brave", "enabled": bool(settings.SEARCH_ENABLED),
         "configured": _configured("BRAVE_SEARCH_API_KEY"), "env": ["BRAVE_SEARCH_API_KEY"]},
        {"kind": "search", "provider": "tavily", "enabled": bool(settings.SEARCH_ENABLED),
         "configured": _configured("TAVILY_API_KEY"), "env": ["TAVILY_API_KEY"]},
        {"kind": "search", "provider": "serper", "enabled": bool(settings.SEARCH_ENABLED),
         "configured": _configured("SERPER_API_KEY"), "env": ["SERPER_API_KEY"]},
        # News
        {"kind": "news", "provider": "gnews", "enabled": bool(settings.NEWS_ENABLED),
         "configured": _configured("GNEWS_API_KEY"), "env": ["GNEWS_API_KEY"]},
        {"kind": "news", "provider": "newsapi", "enabled": bool(settings.NEWS_ENABLED),
         "configured": _configured("NEWS_API_KEY"), "env": ["NEWS_API_KEY"]},
        {"kind": "news", "provider": "rss", "enabled": bool(settings.NEWS_ENABLED),
         "configured": bool(settings.NEWS_RSS_FEEDS.strip() or True), "env": ["NEWS_RSS_FEEDS"],
         "note": "Default verified feeds include Mehr News RSS; custom feeds via NEWS_RSS_FEEDS."},
        # Weather
        {"kind": "weather", "provider": "open-meteo", "enabled": bool(settings.WEATHER_ENABLED),
         "configured": True, "env": [], "note": "No API key required."},
        {"kind": "weather", "provider": "openweathermap", "enabled": bool(settings.WEATHER_ENABLED),
         "configured": _configured("OPENWEATHER_API_KEY"), "env": ["OPENWEATHER_API_KEY"]},
        {"kind": "weather", "provider": "weatherapi", "enabled": bool(settings.WEATHER_ENABLED),
         "configured": _configured("WEATHERAPI_KEY"), "env": ["WEATHERAPI_KEY"]},
        # Translation
        {"kind": "translation", "provider": "openai", "enabled": bool(settings.TRANSLATION_ENABLED),
         "configured": _configured("OPENAI_API_KEY"), "env": ["OPENAI_API_KEY"]},
        {"kind": "translation", "provider": "google", "enabled": bool(settings.TRANSLATION_ENABLED),
         "configured": _configured("GOOGLE_TRANSLATE_API_KEY"), "env": ["GOOGLE_TRANSLATE_API_KEY"]},
        {"kind": "translation", "provider": "deepl", "enabled": bool(settings.TRANSLATION_ENABLED),
         "configured": _configured("DEEPL_API_KEY"), "env": ["DEEPL_API_KEY"]},
        {"kind": "translation", "provider": "libretranslate", "enabled": bool(settings.TRANSLATION_ENABLED),
         "configured": _configured("LIBRETRANSLATE_URL"), "env": ["LIBRETRANSLATE_URL"]},
        # Economy
        {"kind": "economy", "provider": "tgju", "enabled": bool(settings.ECONOMY_ENABLED),
         "configured": True, "env": [], "note": "Public ajax endpoint; free-market quotes."},
        {"kind": "economy", "provider": "metals", "enabled": bool(settings.ECONOMY_ENABLED),
         "configured": _configured("METALS_API_KEY"), "env": ["METALS_API_KEY"]},
        {"kind": "economy", "provider": "goldapi", "enabled": bool(settings.ECONOMY_ENABLED),
         "configured": _configured("GOLDAPI_KEY"), "env": ["GOLDAPI_KEY"]},
    ]
    return entries


def provider_status(kind: str) -> List[Dict[str, Any]]:
    return [entry for entry in provider_registry() if entry["kind"] == kind]


def capabilities_snapshot() -> Dict[str, Any]:
    return {
        "platforms": PLATFORM_CAPABILITIES,
        "providers": provider_registry(),
        "scheduler": {"enabled": bool(settings.SCHEDULER_ENABLED)},
        "deployment": {"mode": settings.DEPLOYMENT_MODE, "platform": settings.MESSAGING_PLATFORM},
    }
