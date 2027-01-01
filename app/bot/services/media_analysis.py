"""Shared media understanding for Herby (PV + groups).

Two capabilities:

* **ASR** – voice/audio messages are converted to text with a local
  faster-whisper model (fully offline once the model is downloaded), then
  handled exactly like a typed text message.
* **Vision analysis** – photos, videos, GIFs and stickers are described by the
  local Ollama vision engine (Ollama receives extracted JPEG frames via the
  standard ``images`` array; no cloud call).  Photos and videos are analysed
  automatically, while GIFs/stickers are only analysed after the user either
  asks explicitly («این گیف رو تجزیه کن») or confirms the bot's question.

Media bytes are fetched from the signed-in Eitaa Web bridge through its
file-based outbox (``fetch_pv_media`` action).  Nothing is ever fabricated: a
missing bridge, missing ffmpeg, missing ASR model or missing engine is reported
honestly.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.core.config import settings

logger = logging.getLogger("herby.media_analysis")

# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

_DIGIT_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

_MEDIA_ANALYSIS_RE = re.compile(
    r"(تجزیه|تحلیل|انالیز|آنالیز|بررسی|توضیح|شرح|خلاصه|توصیف|"
    r"چی\s*(?:توش|داخل|توی)|چی\s*توشه|بگو\s*(?:چی|چیه|چیست)|"
    r"analy[sz]e|describe|explain|what(?:'s| is) (?:in|this))",
    re.IGNORECASE,
)

_YES_RE = re.compile(
    r"^(?:بله|آره|اره|آری|اری|بلی|حتما|حتماً|باشه|اوکی|اوکیه|ok|okay|yes|yep|sure|"
    r"آره\s*(?:لطفا|لطفاً)?|بکن|انجام بده|تحلیل کن|تجزیه کن|لطفا|لطفاً)[!.؟?\s]*$",
    re.IGNORECASE,
)
_NO_RE = re.compile(
    r"^(?:نه|خیر|نخیر|نمی\s*خوام|نمیخوام|لازم\s*نیست|نیازی\s*نیست|no|nope|"
    r"cancel|بی\s*خیال|بیخیال|نمی\s*خواد|نمیخواد)[!.؟?\s]*$",
    re.IGNORECASE,
)


def normalize_persian(text: str) -> str:
    value = (
        str(text or "")
        .translate(_DIGIT_TRANS)
        .replace("ي", "ی")
        .replace("ك", "ک")
        .replace("\u200c", " ")
    )
    value = re.sub(r"[\u064B-\u065F\u0670]", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def looks_like_media_analysis_request(text: str) -> bool:
    raw = normalize_persian(text)
    if not raw:
        return False
    return bool(_MEDIA_ANALYSIS_RE.search(raw))


def looks_like_yes(text: str) -> bool:
    raw = normalize_persian(text).strip()
    if not raw:
        return False
    return bool(_YES_RE.match(raw))


def looks_like_no(text: str) -> bool:
    raw = normalize_persian(text).strip()
    if not raw:
        return False
    return bool(_NO_RE.match(raw))


# ---------------------------------------------------------------------------
# Pending gif/sticker consent (short-lived, per process)
# ---------------------------------------------------------------------------

_PENDING_MEDIA: Dict[str, Dict[str, Any]] = {}
_PENDING_TTL_SECONDS = 900.0


def set_pending_media(key: str, data: Dict[str, Any]) -> None:
    _PENDING_MEDIA[str(key)] = dict(data)


def get_pending_media(key: str) -> Optional[Dict[str, Any]]:
    entry = _PENDING_MEDIA.get(str(key))
    if not entry:
        return None
    if time.time() - float(entry.get("_at") or 0) > _PENDING_TTL_SECONDS:
        _PENDING_MEDIA.pop(str(key), None)
        return None
    return entry


def clear_pending_media(key: str) -> None:
    _PENDING_MEDIA.pop(str(key), None)


# ---------------------------------------------------------------------------
# Media metadata helpers
# ---------------------------------------------------------------------------

_MEDIA_META_KEYS = (
    "kind", "mime", "mime_type", "filename", "file_name", "size", "width",
    "height", "duration", "doc_id", "media_key",
)


def media_summary(media: Any) -> Dict[str, Any]:
    raw = media if isinstance(media, dict) else {}
    out: Dict[str, Any] = {}
    for key in _MEDIA_META_KEYS:
        if raw.get(key) is not None:
            value = raw.get(key)
            if isinstance(value, str):
                value = value[:200]
            out[key] = value
    return out


def media_kind(media: Dict[str, Any], fallback: str = "") -> str:
    raw = str(media.get("kind") or fallback or "").strip().lower()
    aliases = {
        "voice_note": "voice",
        "voice_message": "voice",
        "round": "video_note",
        "videonote": "video_note",
        "animation": "gif",
    }
    raw = aliases.get(raw, raw)
    mime = str(media.get("mime") or media.get("mime_type") or "").lower()
    if raw in {"video", "video_note"} and mime == "image/gif":
        return "gif"
    return raw


def media_label(kind: str) -> str:
    return {
        "photo": "عکس",
        "sticker": "استیکر",
        "gif": "گیف",
        "video": "ویدیو",
        "video_note": "ویدیوی دایره‌ای",
        "voice": "ویس",
        "audio": "فایل صوتی",
    }.get(kind or "", "رسانه")


# ---------------------------------------------------------------------------
# Bridge media fetch (outbox action)
# ---------------------------------------------------------------------------

_MEDIA_FETCH_MAX_BYTES = 12 * 1024 * 1024
_MEDIA_FETCH_TIMEOUT = 25.0


async def fetch_media_bytes(
    peer_id: Any, mid: Any, *, wait_seconds: float = _MEDIA_FETCH_TIMEOUT
) -> Dict[str, Any]:
    """Ask the bridge for one media file's bytes (PV positive or group negative peer)."""

    from app.bot.services import eitaa_bridge as bridge_service

    try:
        numeric_peer = int(str(peer_id or "").strip())
        numeric_mid = int(str(mid or "").strip())
    except (TypeError, ValueError):
        return {"ok": False, "error": "شناسهٔ پیام/گفتگو برای دریافت رسانه معتبر نیست."}
    if numeric_peer == 0 or numeric_mid <= 0:
        return {"ok": False, "error": "شناسهٔ رسانه در دسترس نیست."}
    try:
        item_payload: Dict[str, Any] = {
            "kind": "action",
            "action": {
                "action": "fetch_pv_media",
                "mid": numeric_mid,
                "max_bytes": _MEDIA_FETCH_MAX_BYTES,
            },
        }
        if numeric_peer > 0:
            item_payload["pv_user_id"] = numeric_peer
        else:
            item_payload["target_peer_id"] = numeric_peer
        item = bridge_service.enqueue_outbox(item_payload)
    except Exception as exc:  # pragma: no cover - defensive
        return {"ok": False, "error": f"ثبت درخواست دریافت رسانه ناموفق بود: {exc}"}
    item_id = str(item.get("id") or "")
    if not item_id or not item.get("queued"):
        return {"ok": False, "error": "صف دریافت رسانه از پل در دسترس نیست."}
    deadline = time.monotonic() + max(0.5, float(wait_seconds or 0.5))
    result: Optional[Dict[str, Any]] = None
    while time.monotonic() < deadline:
        await asyncio.sleep(0.25)
        res = bridge_service.read_outbox_result(item_id)
        if isinstance(res, dict):
            result = res
            break
    if result is None:
        return {"ok": False, "error": "پل در زمان مقرر پاسخ نداد؛ کمی بعد دوباره امتحان کن."}
    if not result.get("ok"):
        return {
            "ok": False,
            "error": str(result.get("error") or "دریافت رسانه از پل ممکن نشد."),
        }
    raw_b64 = str(result.get("b64") or "")
    if not raw_b64:
        return {"ok": False, "error": "پل دادهٔ رسانه را برنگرداند."}
    try:
        data = base64.b64decode(raw_b64)
    except Exception:
        return {"ok": False, "error": "دادهٔ رسانهٔ دریافتی از پل معتبر نبود."}
    if not data:
        return {"ok": False, "error": "رسانه خالی بود."}
    return {"ok": True, "bytes": data, "size": len(data)}


def resolve_media_mid(media_meta: Dict[str, Any], *candidates: Any) -> Optional[str]:
    """Pick the web message id the bridge can resolve (media_key -> bridge_mid -> message_id)."""

    media_key = str(media_meta.get("media_key") or "")
    if ":" in media_key:
        candidate = media_key.split(":", 1)[1].strip()
        if candidate.isdigit():
            return candidate
    for value in candidates:
        raw = str(value or "").strip()
        if raw.isdigit():
            return raw
    return None


# ---------------------------------------------------------------------------
# ffmpeg helpers
# ---------------------------------------------------------------------------

def _ffmpeg_run(args: List[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        capture_output=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def ffmpeg_extract_images(data: bytes, filename: str, frames: int = 1) -> List[str]:
    """Extract one or more JPEG frames from image/video bytes via ffmpeg."""

    from app.bot.services import pv_downloader

    ffmpeg = pv_downloader.ffmpeg_path()
    if not ffmpeg:
        return []
    out_dir = Path(tempfile.mkdtemp(prefix="herby_media_frames_"))
    src = out_dir / (filename or "media.bin")
    try:
        src.write_bytes(data)
        images: List[str] = []
        for index in range(max(1, int(frames or 1))):
            out = out_dir / f"frame_{index}.jpg"
            if index == 0:
                args = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(src)]
            else:
                fraction = index / max(1, int(frames)) + 0.15
                args = [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-ss", f"{fraction:.2f}",
                    "-i", str(src),
                ]
            args += ["-frames:v", "1", "-vf", "scale='min(768,iw)':-2", str(out)]
            proc = _ffmpeg_run(args, timeout=30)
            if proc.returncode != 0 or not out.exists():
                if index == 0:
                    continue
                break
            raw = out.read_bytes()
            if raw:
                images.append(base64.b64encode(raw).decode("ascii"))
            if images and index == 0 and frames > 1:
                continue
        return images
    except Exception as exc:  # pragma: no cover - ffmpeg missing/failed
        logger.debug("Media frame extraction failed: %s", exc)
        return []
    finally:
        try:
            for child in out_dir.iterdir():
                child.unlink(missing_ok=True)
            out_dir.rmdir()
        except Exception:
            pass


def ffmpeg_extract_audio(data: bytes, filename: str) -> Optional[bytes]:
    """Convert any media bytes to 16 kHz mono WAV for ASR (None on failure)."""

    from app.bot.services import pv_downloader

    ffmpeg = pv_downloader.ffmpeg_path()
    if not ffmpeg:
        return None
    out_dir = Path(tempfile.mkdtemp(prefix="herby_media_audio_"))
    src = out_dir / (filename or "audio.bin")
    out = out_dir / "audio.wav"
    try:
        src.write_bytes(data)
        proc = _ffmpeg_run(
            [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(src),
                "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", str(out),
            ],
            timeout=90,
        )
        if proc.returncode != 0 or not out.exists():
            return None
        raw = out.read_bytes()
        return raw or None
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("Audio extraction failed: %s", exc)
        return None
    finally:
        try:
            for child in out_dir.iterdir():
                child.unlink(missing_ok=True)
            out_dir.rmdir()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Local ASR (faster-whisper)
# ---------------------------------------------------------------------------

_ASR_MODEL_CACHE: Dict[Tuple[str, str, str], Any] = {}
_ASR_LOCK = threading.Lock()


def asr_library_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def _load_asr_model() -> Any:
    model_name = str(getattr(settings, "ASR_MODEL", "small") or "small")
    device = str(getattr(settings, "ASR_DEVICE", "cpu") or "cpu")
    compute_type = str(getattr(settings, "ASR_COMPUTE_TYPE", "int8") or "int8")
    key = (model_name, device, compute_type)
    with _ASR_LOCK:
        cached = _ASR_MODEL_CACHE.get(key)
        if cached is not None:
            return cached
        from faster_whisper import WhisperModel

        download_root = str(getattr(settings, "ASR_DOWNLOAD_DIR", "") or "").strip() or None
        if download_root:
            Path(download_root).mkdir(parents=True, exist_ok=True)
        # Prefer a fully local model directory (``<download_dir>/<model_name>``
        # containing model.bin) so a pre-downloaded model never touches the
        # network at request time.
        source = model_name
        if download_root:
            local_dir = Path(download_root) / model_name
            if (local_dir / "model.bin").exists() and (local_dir / "config.json").exists():
                source = str(local_dir)
        model = WhisperModel(
            source,
            device=device,
            compute_type=compute_type,
            download_root=download_root,
            local_files_only=bool(getattr(settings, "ASR_LOCAL_FILES_ONLY", False))
            or source != model_name,
        )
        _ASR_MODEL_CACHE[key] = model
        return model


def transcribe_bytes(data: bytes, filename: str = "voice.bin") -> Dict[str, Any]:
    """Transcribe voice/audio bytes with the local faster-whisper model (blocking)."""

    if not bool(getattr(settings, "ASR_ENABLED", True)):
        return {"ok": False, "error": "asr_disabled", "message": "قابلیت تبدیل گفتار به متن غیرفعال است."}
    wav = ffmpeg_extract_audio(data, filename)
    if not wav:
        return {"ok": False, "error": "audio_convert_failed", "message": "تبدیل فایل صوتی برای تشخیص گفتار ممکن نشد."}
    if not asr_library_available():
        return {
            "ok": False,
            "error": "asr_unavailable",
            "message": "موتور تبدیل گفتار به متن (faster-whisper) روی سرور نصب نیست.",
        }
    # Decode the 16 kHz mono WAV ourselves into a float32 numpy array and pass
    # the array to WhisperModel.transcribe.  This avoids faster-whisper's own
    # PyAV ``decode_audio`` path (whose ``metadata_errors`` kwarg breaks with
    # newer PyAV releases) and makes the result independent of PyAV.
    try:
        import io
        import wave

        import numpy as np

        with wave.open(io.BytesIO(wav), "rb") as wf:
            if wf.getsampwidth() != 2 or wf.getnchannels() != 1:
                return {
                    "ok": False,
                    "error": "audio_convert_failed",
                    "message": "قالب صدای تبدیل‌شده برای تشخیص گفتار پشتیبانی نمی‌شود.",
                }
            frames = wf.readframes(wf.getnframes())
        audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception as exc:
        logger.debug("ASR wav decode failed: %s", exc)
        return {
            "ok": False,
            "error": "audio_convert_failed",
            "message": "خواندن فایل صوتی برای تشخیص گفتار ممکن نشد.",
        }
    if audio.size == 0:
        return {"ok": True, "text": ""}
    try:
        try:
            model = _load_asr_model()
        except Exception as exc:
            logger.warning("ASR model load failed: %s", exc)
            return {
                "ok": False,
                "error": "asr_model_unavailable",
                "message": (
                    "مدل محلی تشخیص گفتار در دسترس نیست؛ "
                    f"مدل ASR_MODEL={getattr(settings, 'ASR_MODEL', 'small')} را یک بار دانلود یا مسیر ASR_DOWNLOAD_DIR را بررسی کن."
                ),
            }
        language = str(getattr(settings, "ASR_LANGUAGE", "fa") or "").strip() or None
        segments, _info = model.transcribe(
            audio,
            language=language,
            beam_size=int(getattr(settings, "ASR_BEAM_SIZE", 1) or 1),
            vad_filter=True,
            condition_on_previous_text=False,
        )
        parts = [str(getattr(seg, "text", "") or "").strip() for seg in segments]
        text = re.sub(r"\s+", " ", " ".join(p for p in parts if p)).strip()
        return {"ok": True, "text": text}
    except Exception as exc:  # pragma: no cover - model/runtime failure
        logger.warning("ASR transcribe failed: %s", exc)
        return {"ok": False, "error": "asr_failed", "message": f"تشخیص گفتار ناموفق بود: {exc}"}


async def transcribe_media(media_meta: Dict[str, Any], peer_id: Any, mid: Any) -> Dict[str, Any]:
    """Fetch + transcribe a voice/audio message; returns {ok,text} or {ok:False,message,...}."""

    media_meta = media_meta if isinstance(media_meta, dict) else {}
    mid_value = resolve_media_mid(media_meta, mid)
    if not mid_value:
        return {"ok": False, "error": "no_message_id", "message": "شناسهٔ پیام صوتی در دسترس نیست."}
    fetched = await fetch_media_bytes(peer_id, mid_value)
    if not fetched.get("ok"):
        return {
            "ok": False,
            "error": "fetch_failed",
            "message": f"نتوانستم فایل صوتی را از پل دریافت کنم؛ علت: {fetched.get('error') or 'نامشخص'}.",
        }
    filename = str(media_meta.get("filename") or media_meta.get("file_name") or "voice.ogg")
    result = await asyncio.to_thread(transcribe_bytes, fetched["bytes"], filename)
    return result


# ---------------------------------------------------------------------------
# Vision analysis
# ---------------------------------------------------------------------------

_ANALYZABLE_IMAGE_KINDS = {"photo", "sticker", "gif"}
_ANALYZABLE_VIDEO_KINDS = {"video", "video_note", "gif"}
_ANALYZABLE_KINDS = _ANALYZABLE_IMAGE_KINDS | _ANALYZABLE_VIDEO_KINDS


def kind_analyzable(kind: str) -> bool:
    return (kind or "").lower() in _ANALYZABLE_KINDS


async def analyze_media(
    engine: Any,
    *,
    kind: str,
    data: bytes,
    media_meta: Optional[Dict[str, Any]] = None,
    ask: str = "",
) -> Tuple[str, str]:
    """Describe fetched media with the local vision engine; returns (reply, intent)."""

    media_meta = media_meta if isinstance(media_meta, dict) else {}
    kind = (kind or "").lower()
    label = media_label(kind)
    if kind in {"voice", "audio"}:
        return (
            "🎙 پیام صوتی است؛ متن آن با تشخیص گفتار استخراج و مثل یک پیام متنی پردازش می‌شود.",
            "media_analysis_voice_as_text",
        )
    if not kind_analyzable(kind):
        return (
            "این نوع رسانه برای تحلیل پشتیبانی نمی‌شود؛ لطفاً عکس، گیف، استیکر یا ویدیو بفرست "
            "و در کپشن بنویس «تجزیه کن».",
            "media_analysis_unsupported_kind",
        )
    if engine is None or not getattr(engine, "enabled", True):
        return (
            "⚠️ موتور هوش مصنوعی محلی (Ollama) الان در دسترس نیست؛ تحلیل رسانه ممکن نشد.",
            "media_analysis_engine_disabled",
        )
    mime = str(media_meta.get("mime") or media_meta.get("mime_type") or "").lower()
    filename = str(media_meta.get("filename") or media_meta.get("file_name") or "").strip()
    images: List[str] = []
    if kind in _ANALYZABLE_VIDEO_KINDS or mime.startswith("video/"):
        frames = 3 if (kind in {"video", "video_note"} or mime.startswith("video/")) else 1
        images = await asyncio.to_thread(
            ffmpeg_extract_images, data, filename or ("animation.gif" if kind == "gif" else "video.mp4"), frames
        )
    elif (
        kind in {"photo", "sticker"}
        and mime in {"image/jpeg", "image/png", "image/jpg", "image/webp"}
        and len(data) <= 6 * 1024 * 1024
    ):
        # WebP stickers need decoding; ffmpeg handles them uniformly.
        if mime == "image/webp":
            images = await asyncio.to_thread(ffmpeg_extract_images, data, filename or "sticker.webp", 1)
        else:
            images = [base64.b64encode(data).decode("ascii")]
    else:
        images = await asyncio.to_thread(
            ffmpeg_extract_images, data, filename or ("image.gif" if kind == "gif" else "image.bin"), 1
        )
    if not images:
        return (
            "فایل رسانه دریافت شد ولی تبدیل آن برای تحلیل ممکن نشد (ffmpeg/فرمت).",
            "media_analysis_convert_failed",
        )
    from app.bot.services.ai.identity import IDENTITY_PROMPT
    from app.bot.services.ai.engine import AIUnavailable

    ask_text = normalize_persian(ask)[:500]
    system_prompt = (
        "You are HERBY, a helpful Persian AI assistant. The user asked you to analyze "
        "their media. Describe what you see accurately and concisely in Persian: main "
        "subjects, setting, visible text (transcribe it), actions in video frames, and "
        "any notable details. If the media content is unclear, say so honestly. Never "
        "invent details that are not visible."
    )
    user_prompt = (
        f"این {label} را که کاربر فرستاده تجزیه و تحلیل کن. درخواست کاربر: {ask_text or 'تجزیه کن'}"
    )
    try:
        analysis = await engine.complete(
            [
                {"role": "system", "content": system_prompt + "\n" + IDENTITY_PROMPT},
                {"role": "user", "content": user_prompt, "images": images},
            ],
            temperature=0.2,
            max_tokens=700,
        )
    except AIUnavailable as exc:
        return (f"⚠️ تحلیل رسانه ممکن نشد: {exc}", "media_analysis_engine_unavailable")
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Media analysis failed: %s", exc)
        return ("⚠️ تحلیل رسانه الان ممکن نشد؛ کمی بعد دوباره تلاش کن.", "media_analysis_failed")
    analysis_text = str(analysis or "").strip()
    if not analysis_text:
        return ("⚠️ پاسخی از مدل برای تحلیل این رسانه دریافت نشد.", "media_analysis_empty")
    return (f"🔎 تحلیل {label}:\n{analysis_text}", "media_analysis")


async def describe_message_media(
    engine: Any,
    *,
    peer_id: Any,
    mid: Any,
    kind: str,
    media_meta: Dict[str, Any],
    ask: str = "",
) -> Tuple[str, str]:
    """Resolve media id, fetch bytes from the bridge and run vision analysis."""

    mid_value = resolve_media_mid(media_meta, mid)
    if not mid_value:
        return ("شناسهٔ پیام رسانه در دسترس نیست.", "media_analysis_no_message_id")
    fetched = await fetch_media_bytes(peer_id, mid_value)
    if not fetched.get("ok"):
        return (
            "نتوانستم فایل رسانه را از پل دریافت کنم؛ "
            f"علت: {fetched.get('error') or 'نامشخص'}. "
            "اگر ممکن است تصویر را دوباره بفرست یا توضیح متنی بده تا پاسخ دهم.",
            "media_analysis_fetch_failed",
        )
    return await analyze_media(
        engine, kind=kind, data=fetched["bytes"], media_meta=media_meta, ask=ask
    )


def voice_failure_reply(result: Dict[str, Any]) -> Tuple[str, str]:
    """Persian honest reply for a failed voice transcription."""

    if result.get("ok") and not str(result.get("text") or "").strip():
        return (
            "🎙 در این ویس گفتار قابل تشخیصی نشنیدم؛ لطفاً واضح‌تر بفرست یا متنش را بنویس.",
            "voice_asr_empty",
        )
    error = str(result.get("error") or "asr_failed")
    message = str(result.get("message") or "").strip()
    if error == "asr_unavailable":
        return (
            "🎙 فعلاً تبدیل گفتار به متن (ASR) روی سرور در دسترس نیست؛ لطفاً متن پیامت را بنویس.",
            "voice_asr_unavailable",
        )
    if error == "asr_disabled":
        return (
            "🎙 تبدیل گفتار به متن (ASR) غیرفعال است؛ لطفاً متن پیامت را بنویس.",
            "voice_asr_disabled",
        )
    if message:
        return (f"🎙 {message}", f"voice_{error}")
    return ("🎙 تشخیص گفتار این ویس ممکن نشد؛ لطفاً دوباره بفرست یا متنش را بنویس.", "voice_asr_failed")
