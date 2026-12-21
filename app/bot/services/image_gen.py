"""Image-generation command helper (NVIDIA NIM FLUX.2 Klein).

The assistant can create an image from a text prompt and hand the group engine
a ``send_photo`` action.  The Eitaa Web bridge uploads the image through the
signed-in account (with a bold native caption), while the dashboard outbox does
the same via its ``photo`` item kind.
"""

from __future__ import annotations

import base64
import logging
import struct
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

from app.bot.services.ai_provider import AIGateway, ImageGenerationError, ImageResult

logger = logging.getLogger("herby.image")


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


def build_image_caption(prompt: str) -> str:
    clean = " ".join(str(prompt or "").split()).strip()
    if len(clean) > 600:
        clean = clean[:599].rstrip() + "…"
    return f"🎨 **تصویر ساخته‌شده توسط هربی**\n✍️ پرامپت: {clean}"


@dataclass
class ImageCommandResult:
    ok: bool
    caption: str
    action: Optional[Dict[str, Any]] = None
    detail: Dict[str, Any] = field(default_factory=dict)


async def generate_image_for_command(
    prompt: str,
    *,
    caption: Optional[str] = None,
    gateway: Optional[Any] = None,
    from_reply: bool = True,
) -> ImageCommandResult:
    """Generate an image and build the bridge action carrying it.

    ``gateway`` may be the caller's :class:`AIGateway`; when it is missing or
    does not support image generation a fresh gateway is created.  Errors are
    converted into a friendly Persian message instead of being raised.
    """

    clean = " ".join(str(prompt or "").split()).strip()
    if not clean:
        return ImageCommandResult(ok=False, caption=IMAGE_USAGE)
    final_caption = (str(caption or "").strip() or build_image_caption(clean))

    gw = gateway if callable(getattr(gateway, "generate_image", None)) else None
    owns_gateway = gw is None
    if gw is None:
        gw = AIGateway()
    try:
        result: ImageResult = await gw.generate_image(clean)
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
        "prompt": clean,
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
        "prompt": clean,
    }
    return ImageCommandResult(
        ok=True, caption=final_caption, action=action, detail=detail
    )
