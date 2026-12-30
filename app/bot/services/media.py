"""Media generation, safe storage, validation and honest delivery (Part 07).

* Generated images and audio are validated by magic bytes, checksummed
  (SHA-256) and stored under ``MEDIA_DIR`` with unique server-side names.
* Generation status and delivery status are separate: queueing a photo to the
  Eitaa Web bridge is ``pending`` delivery until a bridge result confirms it.
* The Eitaa bridge currently has **no outbound voice/audio action**, so
  generated audio is stored as a real file and explicitly marked
  ``delivery_status='unsupported'`` instead of pretending it was delivered.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.services import image_gen
from app.bot.services.feature_settings import get_feature_settings, update_feature_settings
from app.core.config import settings
from app.core.operations import record_error, record_operation
from app.models.features import AudioGeneration, ImageGeneration
from app.models.group import Group, GroupConfig

logger = logging.getLogger("herby.media")

_PERSIAN_RE = re.compile(r"[\u0600-\u06FF]")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def media_root() -> Path:
    return Path(settings.MEDIA_DIR).expanduser().resolve()


def _safe_subdir(name: str) -> Path:
    folder = media_root() / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _media_settings(config: Optional[GroupConfig]) -> Dict[str, Any]:
    return get_feature_settings(config, "media")


def _day_start(now: Optional[datetime] = None) -> datetime:
    moment = now or _now()
    try:
        zone = ZoneInfo("Asia/Tehran")
    except ZoneInfoNotFoundError:  # pragma: no cover
        zone = timezone.utc
    local = moment.astimezone(zone)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Magic-byte validation + safe storage
# ---------------------------------------------------------------------------


def validate_image_bytes(data: bytes) -> Tuple[str, str]:
    """Return ``(mime, extension)`` only for real image signatures."""

    if not data:
        raise ValueError("فایل تصویر خالی است.")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", "gif"
    raise ValueError("فایل تولیدشده تصویر معتبر نیست (امضای فایل ناشناخته).")


def validate_audio_bytes(data: bytes) -> Tuple[str, str]:
    """Return ``(mime, extension)`` only for real audio signatures."""

    if not data:
        raise ValueError("فایل صوتی خالی است.")
    if data[:3] == b"ID3" or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "audio/mpeg", "mp3"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav", "wav"
    if data[:4] == b"OggS":
        return "audio/ogg", "ogg"
    if data[:4] == b"fLaC":
        return "audio/flac", "flac"
    if data[4:8] == b"ftyp" and data[8:12] in (b"M4A ", b"mp42", b"isom"):
        return "audio/mp4", "m4a"
    raise ValueError("فایل تولیدشده صوت معتبر نیست (امضای فایل ناشناخته).")


def store_bytes(
    data: bytes, *, subdir: str, extension: str, max_bytes: Optional[int] = None
) -> Dict[str, Any]:
    """Persist bytes to a unique file under ``MEDIA_DIR`` and return metadata."""

    if max_bytes is not None and len(data) > int(max_bytes):
        raise ValueError(f"حجم فایل بیش از حد مجاز است ({int(max_bytes)} بایت).")
    folder = _safe_subdir(subdir)
    filename = f"{subdir}-{int(_now().timestamp())}-{uuid4().hex}.{extension}"
    target = folder / filename
    # Guarantee the resolved target stays inside the media root.
    resolved = target.resolve()
    root = media_root()
    if root not in resolved.parents and resolved != root:
        raise ValueError("مسیر ذخیره‌سازی نامعتبر است.")
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(target)
    digest = hashlib.sha256(data).hexdigest()
    return {
        "path": str(resolved),
        "relative_path": f"{subdir}/{filename}",
        "file_name": filename,
        "size": len(data),
        "sha256": digest,
        "extension": extension,
        "created_at": _now().isoformat(),
    }


def _generate_unique_name(data: bytes, ext: str, *, prefix: str) -> str:  # pragma: no cover - compat
    return f"{prefix}-{int(_now().timestamp())}-{uuid4().hex}.{ext}"


# ---------------------------------------------------------------------------
# Image generation
# ---------------------------------------------------------------------------


def _daily_image_count_query(group_id: str, start: datetime):
    return select(func.count()).select_from(ImageGeneration).where(
        ImageGeneration.group_id == group_id,
        ImageGeneration.status == "success",
        ImageGeneration.created_at >= start,
    )


def image_public(row: ImageGeneration, *, include_path: bool = False) -> Dict[str, Any]:
    item = {
        "id": row.id,
        "group_id": row.group_id,
        "user_id": row.user_id,
        "prompt": row.prompt,
        "caption": row.caption,
        "provider": row.provider,
        "model": row.model,
        "status": row.status,
        "error": row.error,
        "mime": row.mime,
        "width": row.width,
        "height": row.height,
        "duration_ms": row.duration_ms,
        "size_bytes": row.file_size,
        "sha256": row.checksum_sha256,
        "file_name": Path(row.file_path).name if row.file_path else None,
        "generation_status": row.status,
        "delivery_status": row.delivery_status,
        "message_id": row.message_id,
        "delivered_at": row.delivered_at.isoformat() if row.delivered_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "meta": dict(row.meta or {}),
    }
    if include_path:
        item["file_path"] = row.file_path
    return item


async def generate_image(
    db: AsyncSession,
    group: Optional[Group],
    config: Optional[GroupConfig],
    prompt: str,
    *,
    gateway: Any = None,
    caption: Optional[str] = None,
    from_reply: bool = True,
    user_id: Optional[str] = None,
    now: Optional[datetime] = None,
    commit: bool = False,
) -> Dict[str, Any]:
    """Generate an image, validate/store it and record separate statuses.

    Returns a dict with ``ok``, ``caption``, ``action``, ``detail`` and
    ``generation_id`` (compatible with ``image_gen.ImageCommandResult``).
    """

    clean = " ".join(str(prompt or "").split()).strip()
    if not clean:
        return {"ok": False, "caption": image_gen.IMAGE_USAGE, "action": None, "detail": {}, "generation_id": None}

    ms = _media_settings(config)
    if not ms.get("image_enabled", True) or not getattr(settings, "IMAGE_GENERATION_ENABLED", True):
        return {
            "ok": False,
            "caption": "🎨 **ساخت تصویر برای این گروه غیرفعال است.**",
            "action": None,
            "detail": {"error": "image_disabled"},
            "generation_id": None,
        }
    max_chars = min(
        int(ms.get("max_prompt_chars") or 800),
        int(getattr(settings, "NVIDIA_IMAGE_MAX_PROMPT_CHARS", 800) or 800),
    )
    if len(clean) > max_chars:
        return {
            "ok": False,
            "caption": f"🎨 پرامپت تصویر طولانی است؛ حداکثر {max_chars} کاراکتر مجاز است.",
            "action": None,
            "detail": {"error": "prompt_too_long", "max_chars": max_chars},
            "generation_id": None,
        }
    moment = now or _now()

    if group is not None:
        daily_limit = int(ms.get("daily_image_limit") or 0)
        if daily_limit > 0:
            used = int(
                (
                    await db.execute(_daily_image_count_query(group.id, _day_start(moment)))
                ).scalar()
                or 0
            )
            if used >= daily_limit:
                return {
                    "ok": False,
                    "caption": f"🎨 سهمیه روزانه ساخت تصویر برای این گروه پر شده است ({daily_limit} تصویر).",
                    "action": None,
                    "detail": {"error": "daily_quota_exceeded", "limit": daily_limit, "used": used},
                    "generation_id": None,
                }
        # Dedup identical prompts for the same group within 10 minutes.
        digest = hashlib.sha256(clean.casefold().encode("utf-8")).hexdigest()[:40]
        recent = (
            await db.execute(
                select(ImageGeneration)
                .where(
                    ImageGeneration.group_id == group.id,
                    ImageGeneration.status == "success",
                    ImageGeneration.checksum_sha256.is_not(None),
                    ImageGeneration.created_at >= moment - timedelta(minutes=10),
                )
                .order_by(ImageGeneration.created_at.desc())
                .limit(30)
            )
        ).scalars().all()
        for row in recent:
            if (row.meta or {}).get("prompt_digest") == digest and row.file_path and Path(row.file_path).exists():
                data = Path(row.file_path).read_bytes()
                action = _photo_action_from_row(row, data, caption=caption, from_reply=from_reply)
                return {
                    "ok": True,
                    "caption": action.get("caption") or row.caption or "",
                    "action": action,
                    "detail": {
                        "provider": row.provider,
                        "model": row.model,
                        "mime": row.mime,
                        "bytes": row.file_size,
                        "width": row.width,
                        "height": row.height,
                        "prompt": row.prompt,
                        "cached": True,
                        "deduplicated": True,
                        "generation_id": row.id,
                        "delivery_status": row.delivery_status,
                    },
                    "generation_id": row.id,
                }

    started = _now()
    outcome = await image_gen.generate_image_for_command(
        clean,
        caption=caption,
        gateway=gateway,
        from_reply=from_reply,
        include_prompt=bool(ms.get("caption_show_prompt", True)),
        include_dedication=bool(ms.get("dedication_enabled", True)),
    )
    duration_ms = int((_now() - started).total_seconds() * 1000)
    if not outcome.ok or not outcome.action:
        if group is not None:
            db.add(
                ImageGeneration(
                    group_id=group.id,
                    user_id=str(user_id) if user_id else None,
                    prompt=clean,
                    caption=outcome.caption,
                    provider=(outcome.detail or {}).get("provider") or "nvidia",
                    model=(outcome.detail or {}).get("model"),
                    status="failed",
                    error=outcome.caption[:500],
                    duration_ms=duration_ms,
                    delivery_status="not_queued",
                    meta={"detail": dict(outcome.detail or {})},
                )
            )
            await record_error(db, source="media.image", message=outcome.caption, group_id=group.id)
            if commit:
                await db.commit()
            else:
                await db.flush()
        return {
            "ok": False,
            "caption": outcome.caption,
            "action": None,
            "detail": dict(outcome.detail or {}),
            "generation_id": None,
        }

    action = dict(outcome.action)
    try:
        raw = base64.b64decode(action.get("image_b64") or "", validate=True)
    except Exception:
        raw = b""
    try:
        mime, ext = validate_image_bytes(raw)
        max_bytes = int(getattr(settings, "IMAGE_MAX_BYTES", 8 * 1024 * 1024))
        stored = store_bytes(raw, subdir="images", extension=ext, max_bytes=max_bytes)
    except ValueError as exc:
        if group is not None:
            db.add(
                ImageGeneration(
                    group_id=group.id,
                    user_id=str(user_id) if user_id else None,
                    prompt=clean,
                    caption=outcome.caption,
                    provider=(outcome.detail or {}).get("provider") or "nvidia",
                    model=(outcome.detail or {}).get("model"),
                    status="failed",
                    error=str(exc)[:500],
                    duration_ms=duration_ms,
                    delivery_status="not_queued",
                    meta={"detail": dict(outcome.detail or {})},
                )
            )
            await record_error(db, source="media.image", message=str(exc), group_id=group.id)
            if commit:
                await db.commit()
            else:
                await db.flush()
        return {
            "ok": False,
            "caption": f"🎨 **تصویر تولیدشده نامعتبر بود.**\n{exc}",
            "action": None,
            "detail": {"error": str(exc)},
            "generation_id": None,
        }

    width, height = image_gen.image_dimensions(raw)
    action["mime"] = mime
    action["filename"] = stored["file_name"]
    action["width"] = width
    action["height"] = height
    digest = hashlib.sha256(clean.casefold().encode("utf-8")).hexdigest()[:40]

    row = ImageGeneration(
        group_id=group.id if group is not None else None,
        user_id=str(user_id) if user_id else None,
        prompt=clean,
        caption=action.get("caption") or outcome.caption,
        provider=action.get("provider") or (outcome.detail or {}).get("provider") or "nvidia",
        model=action.get("model") or (outcome.detail or {}).get("model"),
        status="success",
        mime=mime,
        width=width,
        height=height,
        duration_ms=duration_ms,
        meta={
            "prompt_digest": digest,
            "source": "ai",
            "stored": True,
            "from_reply": bool(from_reply),
        },
        file_path=stored["path"],
        file_size=stored["size"],
        checksum_sha256=stored["sha256"],
        delivery_status="pending",
    )
    db.add(row)
    await db.flush()
    if group is not None:
        await record_operation(
            db,
            action="media.image.generate",
            group_id=group.id,
            user_id=user_id,
            feature="media",
            operation="generate_image",
            provider=row.provider,
            status="success",
            detail={
                "generation_id": row.id,
                "width": width,
                "height": height,
                "size_bytes": stored["size"],
                "sha256": stored["sha256"],
            },
            duration_ms=duration_ms,
        )
    if commit:
        await db.commit()
    else:
        await db.flush()
    detail = dict(outcome.detail or {})
    detail.update(
        {
            "mime": mime,
            "bytes": stored["size"],
            "width": width,
            "height": height,
            "sha256": stored["sha256"],
            "generation_id": row.id,
            "generation_status": row.status,
            "delivery_status": row.delivery_status,
        }
    )
    return {
        "ok": True,
        "caption": action.get("caption") or outcome.caption,
        "action": action,
        "detail": detail,
        "generation_id": row.id,
    }


def _photo_action_from_row(
    row: ImageGeneration, data: bytes, *, caption: Optional[str], from_reply: bool
) -> Dict[str, Any]:
    mime = row.mime or "image/jpeg"
    ext = Path(row.file_path).suffix.lstrip(".") if row.file_path else "jpg"
    return {
        "action": "send_photo",
        "image_b64": base64.b64encode(data).decode("ascii"),
        "mime": mime,
        "filename": Path(row.file_path).name if row.file_path else f"herby-image.{ext}",
        "caption": (str(caption or "").strip() or row.caption or image_gen.build_image_caption(row.prompt)),
        "caption_from_reply": bool(from_reply),
        "prompt": row.prompt,
        "provider": row.provider or "nvidia",
        "model": row.model or "",
        "width": row.width or 0,
        "height": row.height or 0,
        "generation_id": row.id,
    }


async def mark_image_delivery(
    db: AsyncSession,
    generation_id: str,
    *,
    delivered: bool,
    message_id: Optional[str] = None,
    error: Optional[str] = None,
    commit: bool = True,
) -> Optional[ImageGeneration]:
    row = (
        await db.execute(select(ImageGeneration).where(ImageGeneration.id == generation_id))
    ).scalar_one_or_none()
    if row is None:
        return None
    if delivered:
        row.delivery_status = "delivered"
        row.message_id = str(message_id) if message_id is not None else row.message_id
        row.delivered_at = _now()
        row.error = None
    else:
        row.delivery_status = "failed"
        row.error = (error or "delivery_failed")[:500]
    if commit:
        await db.commit()
    else:
        await db.flush()
    return row


# ---------------------------------------------------------------------------
# TTS / audio
# ---------------------------------------------------------------------------


def detect_tts_language(text: str) -> str:
    value = str(text or "")
    persian = len(_PERSIAN_RE.findall(value))
    letters = len(re.findall(r"[A-Za-z\u0600-\u06FF]", value))
    if persian and persian >= max(1, letters * 0.25):
        return "fa"
    if re.search(r"[A-Za-z]", value):
        return "en"
    return "fa"


def _configured_tts_providers() -> List[str]:
    configured: List[str] = []
    if str(settings.GOOGLE_TTS_API_KEY or "").strip():
        configured.append("google")
    if str(settings.ELEVENLABS_API_KEY or "").strip():
        configured.append("elevenlabs")
    if str(settings.OPENAI_API_KEY or "").strip():
        configured.append("openai")
    return configured


def tts_provider_status() -> List[Dict[str, Any]]:
    """Provider availability without ever exposing any key value."""

    configured = set(_configured_tts_providers())
    return [
        {
            "provider": name,
            "configured": name in configured,
            "env": env,
            "supports_persian": True,
            "language_code": lang,
        }
        for name, env, lang in (
            ("openai", "OPENAI_API_KEY", "fa (auto-detect via multilingual voice)"),
            ("elevenlabs", "ELEVENLABS_API_KEY", "fa"),
            ("google", "GOOGLE_TTS_API_KEY", "fa-IR"),
        )
    ]


async def _http_post(
    url: str,
    *,
    json_body: Optional[Dict[str, Any]] = None,
    content: Optional[bytes] = None,
    data: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 30.0,
) -> httpx.Response:
    async with httpx.AsyncClient(timeout=timeout) as client:
        if json_body is not None:
            return await client.post(url, json=json_body, headers=headers)
        return await client.post(url, content=content or b"", data=data, headers=headers)


async def _tts_openai(text: str, *, voice: str, language: str, speed: float) -> Tuple[bytes, str, Dict[str, Any]]:
    key = str(settings.OPENAI_API_KEY or "").strip()
    if not key:
        raise RuntimeError("OPENAI_API_KEY تنظیم نشده است.")
    url = str(settings.OPENAI_TTS_BASE_URL or "https://api.openai.com/v1").rstrip("/") + "/audio/speech"
    body: Dict[str, Any] = {
        "model": settings.OPENAI_TTS_MODEL or "gpt-4o-mini-tts",
        "input": text,
        "voice": voice or settings.TTS_DEFAULT_VOICE or "alloy",
        "response_format": "mp3",
    }
    if speed and abs(float(speed) - 1.0) > 0.01:
        body["speed"] = max(0.25, min(float(speed), 4.0))
    resp = await _http_post(
        url,
        json_body=body,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        },
        timeout=float(settings.TTS_TIMEOUT_SECONDS or 45.0),
    )
    if int(getattr(resp, "status_code", 0) or 0) >= 400:
        raise RuntimeError(f"OpenAI TTS HTTP {resp.status_code}")
    return bytes(resp.content or b""), "audio/mpeg", {
        "model": settings.OPENAI_TTS_MODEL,
        "voice": body["voice"],
        "language": language,
        "speed": speed,
    }


async def _tts_elevenlabs(text: str, *, voice: str, language: str, speed: float) -> Tuple[bytes, str, Dict[str, Any]]:
    key = str(settings.ELEVENLABS_API_KEY or "").strip()
    if not key:
        raise RuntimeError("ELEVENLABS_API_KEY تنظیم نشده است.")
    voice_id = (voice or settings.ELEVENLABS_VOICE_ID or "21m00Tcm4TlvDq8ikWAM").strip()
    base = str(settings.ELEVENLABS_BASE_URL or "https://api.elevenlabs.io/v1").rstrip("/")
    url = f"{base}/text-to-speech/{voice_id}"
    body: Dict[str, Any] = {
        "text": text,
        "model_id": settings.ELEVENLABS_MODEL or "eleven_multilingual_v2",
        "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
    }
    if language in {"fa", "en"}:
        body["language_code"] = "fa" if language == "fa" else "en"
    resp = await _http_post(
        url,
        json_body=body,
        headers={
            "xi-api-key": key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        },
        timeout=float(settings.TTS_TIMEOUT_SECONDS or 45.0),
    )
    if int(getattr(resp, "status_code", 0) or 0) >= 400:
        raise RuntimeError(f"ElevenLabs TTS HTTP {resp.status_code}")
    return bytes(resp.content or b""), "audio/mpeg", {
        "model": settings.ELEVENLABS_MODEL,
        "voice": voice_id,
        "language": language,
        "speed": speed,
    }


async def _tts_google(text: str, *, voice: str, language: str, speed: float) -> Tuple[bytes, str, Dict[str, Any]]:
    key = str(settings.GOOGLE_TTS_API_KEY or "").strip()
    if not key:
        raise RuntimeError("GOOGLE_TTS_API_KEY تنظیم نشده است.")
    language_code = "fa-IR" if language == "fa" else "en-US"
    voice_name = (voice or "").strip() or ("fa-IR-Standard-A" if language == "fa" else "en-US-Standard-A")
    url = f"https://texttospeech.googleapis.com/v1/text:synthesize?key={key}"
    body = {
        "input": {"text": text},
        "voice": {"languageCode": language_code, "name": voice_name},
        "audioConfig": {
            "audioEncoding": "MP3",
            "speakingRate": max(0.25, min(float(speed or 1.0), 4.0)),
        },
    }
    resp = await _http_post(
        url,
        json_body=body,
        headers={"Content-Type": "application/json"},
        timeout=float(settings.TTS_TIMEOUT_SECONDS or 45.0),
    )
    if int(getattr(resp, "status_code", 0) or 0) >= 400:
        raise RuntimeError(f"Google TTS HTTP {resp.status_code}")
    payload = resp.json() if hasattr(resp, "json") else {}
    audio_b64 = str((payload or {}).get("audioContent") or "")
    if not audio_b64:
        raise RuntimeError("پاسخ Google TTS فایل صوتی نداشت.")
    return base64.b64decode(audio_b64), "audio/mpeg", {
        "model": "google-texttospeech-v1",
        "voice": voice_name,
        "language": "fa" if language_code.startswith("fa") else language_code,
        "language_code": language_code,
        "speed": speed,
    }


_TTS_HANDLERS = {
    "openai": _tts_openai,
    "elevenlabs": _tts_elevenlabs,
    "google": _tts_google,
}


def _tts_order(requested: str, language: str, configured: List[str]) -> List[str]:
    wanted = str(requested or "auto").strip().casefold()
    if wanted and wanted != "auto":
        return [wanted] if wanted in _TTS_HANDLERS else []
    if language == "fa":
        priority = ["google", "elevenlabs", "openai"]
    else:
        priority = ["openai", "elevenlabs", "google"]
    return [name for name in priority if name in configured]


async def generate_audio(
    db: AsyncSession,
    group: Optional[Group],
    config: Optional[GroupConfig],
    text: str,
    *,
    provider: Optional[str] = None,
    voice: Optional[str] = None,
    language: Optional[str] = None,
    speed: float = 1.0,
    user_id: Optional[str] = None,
    now: Optional[datetime] = None,
    commit: bool = False,
) -> Dict[str, Any]:
    """Generate real Persian TTS audio via configured providers.

    Never marks delivery unless a real platform outbound path exists; the
    Eitaa bridge has no voice-send action, so delivery is ``unsupported``.
    """

    clean = " ".join(str(text or "").split()).strip()
    ms = _media_settings(config)
    if not getattr(settings, "TTS_ENABLED", True) or not ms.get("tts_enabled", True):
        return {"ok": False, "error": "tts_disabled", "message": "سرویس گفتار برای این گروه غیرفعال است."}
    if not clean:
        return {"ok": False, "error": "empty_text", "message": "متنی برای تبدیل به گفتار بنویس."}
    max_chars = int(getattr(settings, "TTS_MAX_CHARS", 1200) or 1200)
    if len(clean) > max_chars:
        return {
            "ok": False,
            "error": "text_too_long",
            "message": f"متن طولانی است؛ حداکثر {max_chars} کاراکتر مجاز است.",
        }
    moment = now or _now()
    lang = (language or "").strip().casefold() or detect_tts_language(clean)
    requested_voice = (voice or ms.get("default_voice") or settings.TTS_DEFAULT_VOICE or "alloy").strip()
    requested_provider = provider or settings.TTS_PROVIDER or "auto"
    configured = _configured_tts_providers()

    if group is not None:
        daily_limit = int(ms.get("daily_tts_limit") or 0)
        if daily_limit > 0:
            used = int(
                (
                    await db.execute(
                        select(func.count())
                        .select_from(AudioGeneration)
                        .where(
                            AudioGeneration.group_id == group.id,
                            AudioGeneration.status == "success",
                            AudioGeneration.created_at >= _day_start(moment),
                        )
                    )
                ).scalar()
                or 0
            )
            if used >= daily_limit:
                return {
                    "ok": False,
                    "error": "daily_quota_exceeded",
                    "message": f"سهمیه روزانه گفتار برای این گروه پر شده است ({daily_limit}).",
                }

    order = _tts_order(str(requested_provider), lang, configured)
    if not order:
        return {
            "ok": False,
            "error": "no_provider_configured",
            "message": "کلید هیچ سرویس گفتار (Google / ElevenLabs / OpenAI) در محیط تنظیم نشده است.",
            "provider_status": tts_provider_status(),
        }
    if str(requested_provider).casefold() not in {"auto", ""} and str(requested_provider).casefold() not in configured:
        return {
            "ok": False,
            "error": "provider_not_configured",
            "message": f"سرویس «{requested_provider}» کلید یا دسترسی محیطی فعال ندارد.",
            "provider_status": tts_provider_status(),
        }

    started = _now()
    last_error = ""
    for name in order:
        handler = _TTS_HANDLERS.get(name)
        if handler is None:
            continue
        try:
            data, reported_mime, meta_extra = await handler(
                clean, voice=requested_voice, language=lang, speed=float(speed or 1.0)
            )
            mime, ext = validate_audio_bytes(data)
            stored = store_bytes(data, subdir="audio", extension=ext)
            duration_ms = int((_now() - started).total_seconds() * 1000)
            estimated_ms = (
                int(len(data) * 8 / 128000 * 1000) if mime == "audio/mpeg" else None
            )
            row = AudioGeneration(
                group_id=group.id if group is not None else None,
                user_id=str(user_id) if user_id else None,
                text=clean,
                provider=name,
                voice=meta_extra.get("voice") or requested_voice,
                status="success",
                file_name=stored["file_name"],
                mime=mime,
                size_bytes=stored["size"],
                duration_ms=duration_ms,
                meta={
                    **meta_extra,
                    "reported_mime": reported_mime,
                    "estimated_audio_ms": estimated_ms,
                    "estimated": True,
                    "language": lang,
                    "speed": float(speed or 1.0),
                    "sha256": stored["sha256"],
                    "delivery_note": (
                        "Eitaa bridge has no outbound voice/audio send action; "
                        "file is stored and delivery is unsupported (not faked)."
                    ),
                },
                file_path=stored["path"],
                checksum_sha256=stored["sha256"],
                delivery_status="unsupported",
            )
            db.add(row)
            await db.flush()
            if group is not None:
                await record_operation(
                    db,
                    action="media.tts.generate",
                    group_id=group.id,
                    user_id=user_id,
                    feature="media",
                    operation="generate_audio",
                    provider=name,
                    status="success",
                    detail={
                        "audio_id": row.id,
                        "mime": mime,
                        "size_bytes": stored["size"],
                        "language": lang,
                        "voice": row.voice,
                        "delivery_status": "unsupported",
                    },
                    duration_ms=duration_ms,
                )
            if commit:
                await db.commit()
            else:
                await db.flush()
            return {
                "ok": True,
                "audio_id": row.id,
                "provider": name,
                "voice": row.voice,
                "language": lang,
                "mime": mime,
                "file_name": stored["file_name"],
                "size_bytes": stored["size"],
                "sha256": stored["sha256"],
                "generation_status": "success",
                "delivery_status": "unsupported",
                "message": (
                    "فایل صوتی ساخته و ذخیره شد، اما پل ایتا امکان ارسال voice/audio ندارد؛ "
                    "بنابراین ارسال به گروه انجام نشد (این وضعیت صادقانه ثبت شده است)."
                ),
            }
        except Exception as exc:
            last_error = str(exc)
            logger.warning("TTS via %s failed: %s", name, exc)
            continue

    db.add(
        AudioGeneration(
            group_id=group.id if group is not None else None,
            user_id=str(user_id) if user_id else None,
            text=clean,
            provider=str(requested_provider),
            voice=requested_voice,
            status="failed",
            error=last_error[:500],
            delivery_status="not_queued",
            meta={"language": lang, "speed": float(speed or 1.0)},
        )
    )
    if group is not None:
        await record_error(
            db,
            source="media.tts",
            message=last_error or "TTS failed",
            group_id=group.id,
            context={"language": lang, "provider": str(requested_provider)},
        )
    if commit:
        await db.commit()
    else:
        await db.flush()
    return {
        "ok": False,
        "error": "tts_failed",
        "message": "ساخت صوت ناموفق بود. " + (last_error[:200] if last_error else ""),
    }


def audio_public(row: AudioGeneration, *, include_path: bool = False) -> Dict[str, Any]:
    item = {
        "id": row.id,
        "group_id": row.group_id,
        "user_id": row.user_id,
        "text": row.text[:300],
        "provider": row.provider,
        "voice": row.voice,
        "status": row.status,
        "error": row.error,
        "file_name": row.file_name,
        "mime": row.mime,
        "size_bytes": row.size_bytes,
        "duration_ms": row.duration_ms,
        "sha256": row.checksum_sha256,
        "generation_status": row.status,
        "delivery_status": row.delivery_status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "meta": dict(row.meta or {}),
    }
    if include_path:
        item["file_path"] = row.file_path
    return item


async def list_image_generations(
    db: AsyncSession, *, group_id: Optional[str] = None, limit: int = 50
) -> List[ImageGeneration]:
    stmt = select(ImageGeneration)
    if group_id:
        stmt = stmt.where(ImageGeneration.group_id == group_id)
    stmt = stmt.order_by(ImageGeneration.created_at.desc()).limit(max(1, min(limit, 200)))
    return list((await db.execute(stmt)).scalars().all())


async def list_audio_generations(
    db: AsyncSession, *, group_id: Optional[str] = None, limit: int = 50
) -> List[AudioGeneration]:
    stmt = select(AudioGeneration)
    if group_id:
        stmt = stmt.where(AudioGeneration.group_id == group_id)
    stmt = stmt.order_by(AudioGeneration.created_at.desc()).limit(max(1, min(limit, 200)))
    return list((await db.execute(stmt)).scalars().all())


async def update_media_settings(
    db: AsyncSession, group: Group, config: Optional[GroupConfig], updates: Dict[str, Any], *, commit: bool = True
) -> Dict[str, Any]:
    allowed = {
        "image_enabled", "tts_enabled", "max_prompt_chars", "daily_image_limit",
        "daily_tts_limit", "default_voice", "default_language",
        "caption_show_prompt", "dedication_enabled",
    }
    clean = {k: v for k, v in (updates or {}).items() if k in allowed}
    if "max_prompt_chars" in clean:
        clean["max_prompt_chars"] = max(50, min(int(clean["max_prompt_chars"]), 2000))
    if "daily_image_limit" in clean:
        clean["daily_image_limit"] = max(0, int(clean["daily_image_limit"]))
    if "daily_tts_limit" in clean:
        clean["daily_tts_limit"] = max(0, int(clean["daily_tts_limit"]))
    for flag in ("image_enabled", "tts_enabled", "caption_show_prompt", "dedication_enabled"):
        if flag in clean:
            from app.bot.services.feature_settings import parse_bool

            clean[flag] = parse_bool(clean[flag], True)
    result = update_feature_settings(config, "media", clean)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return result


def media_storage_summary() -> Dict[str, Any]:
    """Honest storage snapshot (used by dashboard)."""

    root = media_root()
    result: Dict[str, Any] = {"root_exists": root.exists(), "subdirs": {}}
    for sub in ("images", "audio"):
        folder = root / sub
        files = []
        if folder.exists():
            try:
                files = [p for p in folder.glob("*") if p.is_file()]
            except OSError:
                files = []
        result["subdirs"][sub] = {
            "exists": folder.exists(),
            "files": len(files),
            "bytes": sum(p.stat().st_size for p in files if p.exists()),
        }
    return result
