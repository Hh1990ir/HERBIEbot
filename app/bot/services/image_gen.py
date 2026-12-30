"""Isolated image-generation service + command helper (NVIDIA NIM FLUX.2 Klein).

Image generation is deliberately separate from Herby's single local chat AI
engine (Ollama + Gemma 4): Ollama does not generate images, so the existing
NVIDIA NIM image endpoint is kept as an isolated *media* service with its own
``NVIDIA_IMAGE_*`` settings.  Nothing in the chat/agent AI stack calls cloud
LLMs; only the explicit image command/tool reaches this service.

The assistant can create an image from a text prompt and hand the group engine
a ``send_photo`` action.  The Eitaa Web bridge uploads the image through the
signed-in account (with a bold native caption), while the dashboard outbox does
the same via its ``photo`` item kind.

A user's request may arrive in any language.  :func:`refine_image_prompt`
optionally uses a *chat-capable local engine* (Ollama + Gemma 4) to rewrite it
into a detailed English prompt for FLUX — it only ever rewords text and never
generates the image itself; with no such engine the prompt is used as-is.

The photo caption (built by :func:`build_image_caption`) shows the generated
**English prompt** so the poster can see exactly what was rendered, followed by
an AI-written short Persian **dedication** line (:func:`write_dedication`,
best-effort).  Both parts are individually toggleable from the dashboard.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import struct
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

import httpx

from app.core.config import settings

logger = logging.getLogger("herby.image")


class ImageGenerationError(RuntimeError):
    """Raised when image generation fails with a user-presentable message."""


@dataclass
class ImageResult:
    image_bytes: bytes
    mime_type: str
    provider: str
    model: str
    prompt: str
    extension: str = "jpg"


def _detect_image_format(data: bytes) -> Tuple[str, str]:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    return "image/jpeg", "jpg"


def image_dimensions(data: bytes) -> Tuple[int, int]:
    """Best-effort width/height for JPEG/PNG/WebP (fallback 1024x1024)."""

    try:
        if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
            width, height = struct.unpack(">II", data[16:24])
            if 0 < width <= 10000 and 0 < height <= 10000:
                return int(width), int(height)
        if data.startswith(b"\xff\xd8"):
            i = 2
            length = len(data)
            while i + 9 < length:
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                seg_len = (data[i + 2] << 8) | data[i + 3]
                if seg_len < 2:
                    break
                if marker in (
                    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
                ):
                    height = (data[i + 5] << 8) | data[i + 6]
                    width = (data[i + 7] << 8) | data[i + 8]
                    if 0 < width <= 10000 and 0 < height <= 10000:
                        return int(width), int(height)
                    break
                i += 2 + seg_len
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
            chunk = data[12:16]
            if chunk == b"VP8X":
                width = 1 + int.from_bytes(data[24:27], "little")
                height = 1 + int.from_bytes(data[27:30], "little")
                if 0 < width <= 10000 and 0 < height <= 10000:
                    return int(width), int(height)
    except Exception:  # pragma: no cover - defensive
        pass
    return 1024, 1024


IMAGE_USAGE = (
    "🎨 **چه تصویری برایت بسازم؟**\n\n"
    "توضیح تصویر را بعد از دستور بنویس؛ مثلاً:\n"
    "• «یه عکس از یک گربه فضانورد بساز»\n"
    "• «تصویر یک جنگل بارانی در سپیده‌دم بساز»\n"
    "• «draw an image of a cozy cafe in the rain»"
)


def public_action(action: Dict[str, Any]) -> Dict[str, Any]:
    """Copy an action for API/UI responses without the heavy base64 image."""

    item = dict(action or {})
    image_b64 = item.pop("image_b64", None)
    if image_b64 is not None:
        item["has_image"] = bool(image_b64)
    return item


def build_image_caption(
    prompt: str,
    *,
    original: Optional[str] = None,
    dedication: Optional[str] = None,
    include_prompt: bool = True,
) -> str:
    """Build the photo caption: header + English prompt + dedication line.

    ``prompt`` is the *English* prompt actually sent to FLUX.  ``original`` is
    the user's own request (kept for reference when it differs).  ``dedication``
    is an optional short AI-written Persian line shown under the prompt.
    """

    lines = ["🎨 **تصویر ساخته‌شده توسط هربی**"]
    english = " ".join(str(prompt or "").split()).strip()
    if include_prompt and english:
        if len(english) > 600:
            english = english[:599].rstrip() + "…"
        lines.append(f"✍️ پرامپت (انگلیسی): {english}")
    dedication_text = " ".join(str(dedication or "").split()).strip()
    if dedication_text:
        if len(dedication_text) > 300:
            dedication_text = dedication_text[:299].rstrip() + "…"
        lines.append(f"💐 {dedication_text}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Any-language prompt understanding (local Ollama, best-effort)
# ---------------------------------------------------------------------------

_PROMPT_REFINE_SYSTEM = (
    "You are an expert prompt engineer for a text-to-image diffusion model (FLUX). "
    "Rewrite the user's request into ONE vivid, concrete ENGLISH image prompt. "
    "Preserve the user's intent and any names/objects exactly; add helpful visual "
    "detail (subject & appearance, art style, colours, lighting, mood, background, "
    "composition, quality). Do not add text, logos or watermarks unless asked. "
    "Reply with ONLY the English prompt — no quotes, no labels, no explanation, "
    "and never in Persian or any other language."
)

_DEDICATION_SYSTEM = (
    "تو یک دستیار فارسی‌زبان هستی. بر اساس توضیح تصویری که همین حالا ساخته شده، "
    "یک «پیام تقدیم» کوتاه، صمیمی و محترمانه به زبان فارسی بنویس. "
    "فقط یک جملهٔ کوتاه (حداکثر حدود ۱۲۰ کاراکتر)، بدون هشتگ، بدون گیومه، "
    "بدون توضیح تصویر و بدون متن اضافه. فقط خودِ جملهٔ تقدیم را بنویس."
)

_DEDICATION_FALLBACKS = (
    "این تصویر را با علاقه برایت ساختم؛ امیدوارم دوستش داشته باشی 🌹",
    "تقدیم به تو؛ باشد که این تصویر لبخند به لبت بیاورد ✨",
    "با مهر برای تو ساختم؛ قشنگ باشد برایت 💫",
)

# A dedication must never be an engine "disabled/unavailable" notice.
# (defined after ``_REFUSAL_MARKERS`` below)


_REFUSAL_MARKERS = (
    "i cannot",
    "i can't",
    "i'm sorry",
    "i am sorry",
    "as an ai",
    "sorry,",
    "نمی‌توانم",
    "نمی توانم",
    "متأسفم",
    "متاسفم",
)

_DEDICATION_REJECT_MARKERS = _REFUSAL_MARKERS + (
    "فعال نیست",
    "غیرفعال",
    "غیر فعال",
    "در دسترس نیست",
    "خطا",
    "error",
    "unavailable",
    "disabled",
)


def _clean_refined(text: str) -> str:
    value = " ".join(str(text or "").split()).strip()
    if not value:
        return ""
    label = re.compile(
        r"^(?:english\s+)?(?:image\s+)?prompt\s*[:：\-]\s*", re.IGNORECASE
    )
    value = label.sub("", value)
    if len(value) >= 2 and value[0] in "\"'«“”" and value[-1] in "\"'»“”":
        value = value[1:-1].strip()
    value = label.sub("", value)
    return value.strip()


async def refine_image_prompt(prompt: str, gateway: Any = None) -> str:
    """Turn a user's request (any language) into a detailed English image prompt.

    Best-effort: when no chat-capable local engine is available, or the model
    fails/refuses, the original prompt is returned unchanged so image generation
    is never blocked.  This is what lets a Persian/Arabic/Turkish/etc. request be
    *understood* and rendered faithfully instead of being passed verbatim.
    """

    clean = " ".join(str(prompt or "").split()).strip()
    if not clean:
        return clean
    chat = getattr(gateway, "chat", None) if gateway is not None else None
    if not callable(chat):
        return clean
    try:
        text = await chat(
            [
                {"role": "system", "content": _PROMPT_REFINE_SYSTEM},
                {"role": "user", "content": clean},
            ],
            temperature=0.4,
            max_tokens=240,
        )
    except Exception as exc:  # pragma: no cover - refinement is best-effort
        logger.debug("Image prompt refinement failed: %s", exc)
        return clean
    refined = _clean_refined(text) if isinstance(text, str) else ""
    if len(refined) < 3:
        return clean
    # We asked for an English prompt; a real answer contains Latin letters. This
    # also rejects a Persian "engine disabled/unavailable" notice so it can never
    # become the image prompt.
    if not re.search(r"[A-Za-z]", refined):
        return clean
    lowered = refined.casefold()
    if any(marker in lowered for marker in _REFUSAL_MARKERS):
        return clean
    max_chars = max(80, int(settings.NVIDIA_IMAGE_MAX_PROMPT_CHARS or 800))
    return refined[:max_chars].rstrip()


def _clean_dedication(text: str) -> str:
    value = " ".join(str(text or "").split()).strip().strip("«»\"'“”`")
    return value


async def write_dedication(prompt: str, gateway: Any = None) -> str:
    """Write a short Persian dedication line for a just-created image.

    Best-effort with the local chat engine (Ollama): on any failure a friendly
    default dedication is returned so the caption still has a dedication line.
    """

    clean = " ".join(str(prompt or "").split()).strip()
    chat = getattr(gateway, "chat", None) if gateway is not None else None
    if callable(chat) and clean:
        try:
            text = await chat(
                [
                    {"role": "system", "content": _DEDICATION_SYSTEM},
                    {"role": "user", "content": clean},
                ],
                temperature=0.8,
                max_tokens=90,
            )
        except Exception as exc:  # pragma: no cover - dedication is best-effort
            logger.debug("Dedication write failed: %s", exc)
            text = ""
        dedication = _clean_dedication(text) if isinstance(text, str) else ""
        # Reject refusals / meta answers / anything that is not Persian.
        lowered = dedication.casefold()
        if (
            len(dedication) >= 3
            and re.search(r"[\u0600-\u06FF]", dedication)
            and not any(marker in lowered for marker in _DEDICATION_REJECT_MARKERS)
        ):
            return dedication[:200].rstrip()
    return _DEDICATION_FALLBACKS[
        sum(ord(ch) for ch in (clean or "herby")) % len(_DEDICATION_FALLBACKS)
    ]

@dataclass
class ImageCommandResult:
    ok: bool
    caption: str
    action: Optional[Dict[str, Any]] = None
    detail: Dict[str, Any] = field(default_factory=dict)


class ImageGenerator:
    """Isolated NVIDIA NIM FLUX.2 Klein image client (media service only)."""

    provider = "nvidia"

    def __init__(self) -> None:
        self._client: Optional[httpx.AsyncClient] = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient()
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def image_enabled(self) -> bool:
        return bool(
            settings.IMAGE_GENERATION_ENABLED
            and settings.NVIDIA_IMAGE_ENABLED
            and str(settings.NVIDIA_API_KEY or "").strip()
            and str(settings.NVIDIA_IMAGE_URL or "").strip()
        )

    async def generate_image(self, prompt: str) -> ImageResult:
        """Generate one image with NVIDIA NIM's FLUX.2 Klein endpoint.

        The endpoint accepts only ``{"prompt": "..."}``; extra fields (like
        ``model`` or ``response_format``) are rejected with HTTP 422.  The
        response contains a base64 JPEG/PNG under ``artifacts[0].base64``.
        """

        clean = " ".join(str(prompt or "").split()).strip()
        if not clean:
            raise ImageGenerationError("برای ساخت تصویر، توضیح تصویر را بنویس. 🎨")
        max_chars = max(80, int(settings.NVIDIA_IMAGE_MAX_PROMPT_CHARS or 800))
        if len(clean) > max_chars:
            clean = clean[:max_chars].rstrip()
        if not self.image_enabled:
            raise ImageGenerationError(
                "ساخت تصویر در حال حاضر فعال نیست. برای فعال شدن، کلید NVIDIA_API_KEY را "
                "در تنظیمات (فایل .env) قرار بده و سرور را دوباره اجرا کن. 🎨"
            )

        client = await self._get_client()
        url = str(settings.NVIDIA_IMAGE_URL).strip()
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "Authorization": f"Bearer {settings.NVIDIA_API_KEY.strip()}",
            "User-Agent": "herby/1.0",
        }
        body = json.dumps({"prompt": clean}, ensure_ascii=False).encode("utf-8")
        timeout = float(settings.NVIDIA_IMAGE_TIMEOUT_SECONDS or 75.0)

        data: Any = None
        for attempt in range(2):
            try:
                resp = await client.post(url, content=body, headers=headers, timeout=timeout)
            except httpx.TimeoutException:
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
                raise ImageGenerationError(
                    "ساخت تصویر بیش از حد طول کشید. لطفاً کمی بعد دوباره تلاش کن. ⏳"
                )
            except httpx.HTTPError as exc:
                logger.warning("Image generation transport error: %s", exc)
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
                raise ImageGenerationError(
                    "ارتباط با سرویس تصویر NVIDIA برقرار نشد. اتصال اینترنت را بررسی کن و "
                    "دوباره تلاش کن. 🌐"
                )
            status = int(getattr(resp, "status_code", 0) or 0)
            if status in (429, 500, 502, 503, 504) and attempt == 0:
                await asyncio.sleep(0.6)
                continue
            if status in (401, 403):
                raise ImageGenerationError(
                    "کلید NVIDIA NIM نامعتبر است یا دسترسی ساخت تصویر ندارد. 🔑"
                )
            if status >= 400:
                detail = ""
                try:
                    payload = resp.json()
                    if isinstance(payload, dict):
                        detail = str(
                            payload.get("detail")
                            or payload.get("error")
                            or payload.get("message")
                            or payload.get("status")
                            or ""
                        )
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")
                detail = detail.strip()
                lowered = detail.casefold()
                if any(
                    token in lowered
                    for token in (
                        "content_filter",
                        "content filtered",
                        "nsfw",
                        "safety",
                        "policy",
                        "blocked",
                        "filtered",
                    )
                ):
                    raise ImageGenerationError(
                        "🚫 پرامپت توسط فیلتر محتوای NVIDIA رد شد. موضوع یا عبارت دیگری را امتحان کن."
                    )
                if status in (400, 422):
                    raise ImageGenerationError(
                        "درخواست ساخت تصویر نامعتبر بود"
                        + (f" ({detail[:160]})" if detail else f" (HTTP {status})")
                        + "."
                    )
                if status == 429:
                    raise ImageGenerationError(
                        "سرویس تصویر NVIDIA شلوغ است. کمی بعد دوباره تلاش کن. ⏳"
                    )
                if status >= 500:
                    raise ImageGenerationError(
                        "سرویس تصویر NVIDIA در حال حاضر پاسخ نداد. کمی بعد دوباره تلاش کن. ⚠️"
                    )
                raise ImageGenerationError(
                    "ساخت تصویر ناموفق بود"
                    + (f": {detail[:160]}" if detail else f" (HTTP {status}).")
                )
            try:
                data = resp.json()
            except Exception as exc:
                logger.warning("Image generation invalid JSON: %s", exc)
                raise ImageGenerationError(
                    "پاسخ سرویس تصویر نامعتبر بود. کمی بعد دوباره تلاش کن. ⚠️"
                )
            break

        if data is None:
            raise ImageGenerationError(
                "سرویس تصویر NVIDIA پاسخی نداد. کمی بعد دوباره تلاش کن. ⚠️"
            )
        return self._parse_image_response(data, prompt=clean)

    def _parse_image_response(self, data: Any, *, prompt: str) -> ImageResult:
        artifacts: list[Any] = []
        if isinstance(data, dict):
            raw_artifacts = data.get("artifacts")
            if isinstance(raw_artifacts, list):
                artifacts = raw_artifacts
            if not artifacts:
                raw_data = data.get("data")
                if isinstance(raw_data, list):
                    artifacts = raw_data

        status_text = ""
        if isinstance(data, dict):
            status_text = " ".join(
                str(data.get(key) or "")
                for key in ("finishReason", "finish_reason", "status", "error", "detail")
            )

        filter_tokens = (
            "content_filtered",
            "content filtered",
            "filtered",
            "nsfw",
            "safety",
            "blocked",
        )
        for artifact in artifacts:
            if not isinstance(artifact, dict):
                continue
            finish = " ".join(
                str(artifact.get(key) or "")
                for key in ("finishReason", "finish_reason", "status")
            )
            combined = f"{status_text} {finish}".casefold()
            b64 = (
                artifact.get("base64")
                or artifact.get("b64_json")
                or artifact.get("image")
                or artifact.get("image_base64")
            )
            if isinstance(b64, str) and b64.strip():
                text = b64.strip()
                if text.startswith("data:") and "," in text:
                    text = text.split(",", 1)[1]
                try:
                    raw = base64.b64decode(text, validate=False)
                except (ValueError, binascii.Error):
                    raise ImageGenerationError(
                        "داده تصویر دریافتی نامعتبر بود. دوباره تلاش کن. ⚠️"
                    )
                if len(raw) < 64:
                    raise ImageGenerationError(
                        "تصویر دریافتی خیلی کوچک یا ناقص بود. دوباره تلاش کن. ⚠️"
                    )
                mime, ext = _detect_image_format(raw)
                return ImageResult(
                    image_bytes=raw,
                    mime_type=mime,
                    provider="nvidia",
                    model=str(settings.NVIDIA_IMAGE_MODEL or "flux.2-klein-4b"),
                    prompt=prompt,
                    extension=ext,
                )
            if any(token in combined for token in filter_tokens):
                raise ImageGenerationError(
                    "🚫 پرامپت توسط فیلتر محتوای NVIDIA رد شد. موضوع یا عبارت دیگری را امتحان کن."
                )

        if any(token in status_text.casefold() for token in filter_tokens):
            raise ImageGenerationError(
                "🚫 پرامپت توسط فیلتر محتوای NVIDIA رد شد. موضوع یا عبارت دیگری را امتحان کن."
            )
        raise ImageGenerationError(
            "سرویس تصویر NVIDIA خروجی معتبری برنگرداند. کمی بعد دوباره تلاش کن. ⚠️"
        )


async def generate_image_for_command(
    prompt: str,
    *,
    caption: Optional[str] = None,
    gateway: Optional[Any] = None,
    from_reply: bool = True,
    include_prompt: bool = True,
    include_dedication: bool = True,
) -> ImageCommandResult:
    """Generate an image and build the bridge action carrying it.

    ``gateway`` may be an :class:`ImageGenerator`; when it is missing or does
    not support image generation a fresh generator is created.  Errors are
    converted into a friendly Persian message instead of being raised.

    ``include_prompt``/``include_dedication`` control the photo caption: the
    generated **English** prompt and an AI-written Persian dedication line.
    """

    clean = " ".join(str(prompt or "").split()).strip()
    if not clean:
        return ImageCommandResult(ok=False, caption=IMAGE_USAGE)

    gw = gateway if callable(getattr(gateway, "generate_image", None)) else None
    owns_gateway = gw is None
    if gw is None:
        gw = ImageGenerator()
    # Understand the request first: a chat-capable local engine (Ollama) turns
    # the user's prompt — Persian, English or any other language — into a
    # detailed English image prompt so the picture really matches what was asked.
    final_prompt = await refine_image_prompt(clean, gateway)
    # A short Persian dedication line written by the local AI (best-effort).
    dedication = ""
    if include_dedication:
        dedication = await write_dedication(final_prompt or clean, gateway)
    if caption is not None and str(caption).strip():
        final_caption = str(caption).strip()
    else:
        final_caption = build_image_caption(
            final_prompt,
            original=clean,
            dedication=dedication,
            include_prompt=include_prompt,
        )
    try:
        result: ImageResult = await gw.generate_image(final_prompt)
    except ImageGenerationError as exc:
        return ImageCommandResult(
            ok=False, caption=f"🎨 **ساخت تصویر ناموفق بود.**\n\n{exc}"
        )
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Image generation failed: %s", exc)
        return ImageCommandResult(
            ok=False,
            caption=(
                "🎨 **ساخت تصویر ناموفق بود.**\n\n"
                "مشکلی در ساخت تصویر پیش آمد؛ کمی بعد دوباره تلاش کن. ⚠️"
            ),
        )
    finally:
        if owns_gateway:
            try:
                await gw.close()
            except Exception:
                pass

    if not result.image_bytes:
        return ImageCommandResult(
            ok=False,
            caption=(
                "🎨 **ساخت تصویر ناموفق بود.**\n\n"
                "سرویس تصویر خروجی خالی برگرداند. کمی بعد دوباره تلاش کن. ⚠️"
            ),
        )

    image_b64 = base64.b64encode(result.image_bytes).decode("ascii")
    mime = result.mime_type or "image/jpeg"
    ext = result.extension or ("png" if mime == "image/png" else "jpg")
    width, height = image_dimensions(result.image_bytes)
    action: Dict[str, Any] = {
        "action": "send_photo",
        "image_b64": image_b64,
        "mime": mime,
        "filename": f"herby-image.{ext}",
        "caption": final_caption,
        "caption_from_reply": bool(from_reply),
        "prompt": final_prompt,
        "provider": result.provider or "nvidia",
        "model": result.model or "",
        "width": width,
        "height": height,
    }
    detail = {
        "provider": result.provider or "nvidia",
        "model": result.model or "",
        "mime": mime,
        "bytes": len(result.image_bytes),
        "width": width,
        "height": height,
        "prompt": final_prompt,
        "original_prompt": clean,
        "refined": final_prompt != clean,
        "dedication": dedication,
    }
    return ImageCommandResult(
        ok=True, caption=final_caption, action=action, detail=detail
    )
