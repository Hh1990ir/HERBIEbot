"""Tests for NVIDIA NIM image generation, image commands and bridge photo delivery."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import struct
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all mappers
from app.bot.handlers.natural import HELP_TEXT, parse_natural
from app.bot.services import image_gen
from app.bot.services.image_gen import ImageGenerator, ImageGenerationError, ImageResult
from app.models.base import Base


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'image_test.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


def _png_bytes(width: int = 640, height: int = 480, extra: int = 80) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x02\x00\x00\x00"
        + b"\x00" * 4
        + b"\x00" * extra
    )


def _jpeg_bytes(width: int = 320, height: int = 240, extra: int = 80) -> bytes:
    return (
        b"\xff\xd8"
        + b"\xff\xc0"
        + struct.pack(">H", 17)
        + b"\x08"
        + struct.pack(">HH", height, width)
        + b"\x03"
        + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
        + b"\xff\xd9"
        + b"\x00" * extra
    )


# ---------------------------------------------------------------------------
# Parser + help
# ---------------------------------------------------------------------------


def test_image_command_parser_variants():
    cases = {
        "عکس از یک گربه فضانورد بساز": "یک گربه فضانورد",
        "یه عکس از غروب دریا بساز": "غروب دریا",
        "یک تصویر از جنگل بارانی در سپیده‌دم بساز": "جنگل بارانی در سپیده‌دم",
        "نقاشی یک قلعه قدیمی بکش": "یک قلعه قدیمی",
        "از یک روبات مهربان عکس بساز": "یک روبات مهربان",
        "بساز یه عکس از گربه": "گربه",
        "draw an image of a cat": "a cat",
        "generate a picture of a sunset over the sea": "a sunset over the sea",
        "create an image of a cozy cafe in the rain": "a cozy cafe in the rain",
        "please draw me a dragon": "a dragon",
        "هربی یه عکس از کوه دماوند بساز": "کوه دماوند",
    }
    for text, prompt in cases.items():
        parsed = parse_natural(text)
        assert parsed.intent == "fun_image", text
        assert parsed.text_arg == prompt, (text, parsed.text_arg)

    for text in ("عکس بساز", "یه نقاشی بکش", "generate an image", "draw an image"):
        parsed = parse_natural(text)
        assert parsed.intent == "fun_image" and parsed.text_arg is None, text

    # Ordinary conversation mentioning photos is not an image command.
    for text in ("این عکس قشنگه", "عکس دیروز رو دیدی؟", "عکس پروفایل من چطوره"):
        assert parse_natural(text).intent != "fun_image", text

    assert "ساخت و ارسال تصویر" in HELP_TEXT


# ---------------------------------------------------------------------------
# image_gen helpers
# ---------------------------------------------------------------------------


def test_image_dimensions_parsing():
    assert image_gen.image_dimensions(_png_bytes(640, 480)) == (640, 480)
    assert image_gen.image_dimensions(_jpeg_bytes(320, 240)) == (320, 240)
    assert image_gen.image_dimensions(b"not-an-image") == (1024, 1024)


def test_public_action_hides_base64():
    action = {
        "action": "send_photo",
        "image_b64": "AAAA",
        "mime": "image/jpeg",
        "caption": "سلام",
    }
    public = image_gen.public_action(action)
    assert "image_b64" not in public
    assert public["has_image"] is True
    assert public["action"] == "send_photo"
    assert "image_b64" in action  # original untouched


# ---------------------------------------------------------------------------
# ImageGenerator.generate_image
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def post(self, url, *, content=None, headers=None, timeout=None):
        self.calls.append(
            {"url": url, "content": content, "headers": headers, "timeout": timeout}
        )
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def aclose(self):
        pass


def _enable_image_settings(monkeypatch, **overrides):
    from app.core.config import settings

    values = {
        "IMAGE_GENERATION_ENABLED": True,
        "NVIDIA_IMAGE_ENABLED": True,
        "NVIDIA_API_KEY": "nvapi-test-key",
        "NVIDIA_IMAGE_URL": "https://example.test/v1/genai/flux",
        "NVIDIA_IMAGE_MODEL": "black-forest-labs/flux.2-klein-4b",
        "NVIDIA_IMAGE_TIMEOUT_SECONDS": 5.0,
        "NVIDIA_IMAGE_MAX_PROMPT_CHARS": 800,
    }
    values.update(overrides)
    for key, value in values.items():
        monkeypatch.setattr(settings, key, value)


def test_generate_image_success_sends_only_prompt(monkeypatch):
    _enable_image_settings(monkeypatch)
    raw = _png_bytes(640, 480)
    client = _FakeClient(
        [
            _FakeResponse(
                200,
                {
                    "artifacts": [
                        {
                            "base64": base64.b64encode(raw).decode("ascii"),
                            "finishReason": "SUCCESS",
                        }
                    ]
                },
            )
        ]
    )

    async def scenario():
        gateway = ImageGenerator()
        gateway._client = client
        result = await gateway.generate_image("  a  cat   in space  ")
        return result

    result = asyncio.run(scenario())
    assert isinstance(result, ImageResult)
    assert result.image_bytes == raw
    assert result.mime_type == "image/png"
    assert result.extension == "png"
    assert result.provider == "nvidia"
    assert result.prompt == "a cat in space"
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["url"] == "https://example.test/v1/genai/flux"
    assert call["headers"]["Authorization"] == "Bearer nvapi-test-key"
    body = json.loads(call["content"].decode("utf-8"))
    assert body == {"prompt": "a cat in space"}


def test_generate_image_content_filtered(monkeypatch):
    _enable_image_settings(monkeypatch)
    client = _FakeClient(
        [
            _FakeResponse(
                200,
                {
                    "artifacts": [{"finishReason": "CONTENT_FILTERED"}],
                    "finishReason": "CONTENT_FILTERED",
                },
            )
        ]
    )

    async def scenario():
        gateway = ImageGenerator()
        gateway._client = client
        with pytest.raises(ImageGenerationError) as exc:
            await gateway.generate_image("something unsafe")
        return str(exc.value)

    message = asyncio.run(scenario())
    assert "فیلتر" in message


def test_generate_image_http_422_filter_detail(monkeypatch):
    _enable_image_settings(monkeypatch)
    client = _FakeClient(
        [
            _FakeResponse(
                422,
                {"detail": "Prompt was blocked by content safety policy"},
            )
        ]
    )

    async def scenario():
        gateway = ImageGenerator()
        gateway._client = client
        with pytest.raises(ImageGenerationError) as exc:
            await gateway.generate_image("bad prompt")
        return str(exc.value)

    assert "فیلتر" in asyncio.run(scenario())


def test_generate_image_disabled_without_key(monkeypatch):
    _enable_image_settings(monkeypatch, NVIDIA_API_KEY="")

    async def scenario():
        gateway = ImageGenerator()
        with pytest.raises(ImageGenerationError) as exc:
            await gateway.generate_image("a cat")
        return str(exc.value)

    message = asyncio.run(scenario())
    assert "فعال نیست" in message


def test_generate_image_empty_prompt(monkeypatch):
    _enable_image_settings(monkeypatch)

    async def scenario():
        gateway = ImageGenerator()
        with pytest.raises(ImageGenerationError) as exc:
            await gateway.generate_image("   ")
        return str(exc.value)

    assert "توضیح تصویر" in asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Command + agent helper
# ---------------------------------------------------------------------------


class _FakeImageGateway:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.prompts = []

    async def generate_image(self, prompt):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return self.result


def test_generate_image_for_command_builds_photo_action():
    raw = _jpeg_bytes(512, 384)
    gateway = _FakeImageGateway(
        ImageResult(
            image_bytes=raw,
            mime_type="image/jpeg",
            provider="nvidia",
            model="flux.2-klein-4b",
            prompt="a cat",
            extension="jpg",
        )
    )
    outcome = asyncio.run(
        image_gen.generate_image_for_command(
            "a cat", gateway=gateway, from_reply=True
        )
    )
    assert outcome.ok is True
    action = outcome.action
    assert action["action"] == "send_photo"
    assert action["mime"] == "image/jpeg"
    assert action["filename"].endswith(".jpg")
    assert action["caption_from_reply"] is True
    assert action["width"] == 512 and action["height"] == 384
    assert base64.b64decode(action["image_b64"]) == raw
    assert "تصویر" in outcome.caption
    assert outcome.detail["bytes"] == len(raw)


def test_generate_image_for_command_handles_filter_error():
    gateway = _FakeImageGateway(
        error=ImageGenerationError("🚫 پرامپت توسط فیلتر محتوای NVIDIA رد شد.")
    )
    outcome = asyncio.run(
        image_gen.generate_image_for_command("bad", gateway=gateway)
    )
    assert outcome.ok is False
    assert outcome.action is None
    assert "ناموفق" in outcome.caption and "فیلتر" in outcome.caption


class _FakeChatAndImageGateway:
    """Chat-capable engine that also generates images (Ollama + image service)."""

    def __init__(self, reply: str, result: ImageResult):
        self.reply = reply
        self.result = result
        self.prompts = []
        self.chat_calls = []

    async def chat(self, messages, temperature=0.3, max_tokens=None):
        self.chat_calls.append(messages)
        return self.reply

    async def generate_image(self, prompt):
        self.prompts.append(prompt)
        return self.result


def test_refine_image_prompt_translates_request_to_english():
    gateway = _FakeChatAndImageGateway(
        reply="  \"Prompt: a lone astronaut cat drifting over a neon city, cinematic\" ",
        result=ImageResult(
            image_bytes=_png_bytes(),
            mime_type="image/png",
            provider="nvidia",
            model="flux.2-klein-4b",
            prompt="x",
            extension="png",
        ),
    )
    outcome = asyncio.run(
        image_gen.generate_image_for_command("یه گربه فضانورد بساز", gateway=gateway)
    )
    assert outcome.ok is True
    # The engine understood the Persian request and produced an English prompt.
    assert gateway.chat_calls and gateway.chat_calls[0][0]["role"] == "system"
    assert gateway.prompts == [
        "a lone astronaut cat drifting over a neon city, cinematic"
    ]
    assert outcome.action["prompt"] == gateway.prompts[0]
    assert outcome.detail["original_prompt"] == "یه گربه فضانورد بساز"
    assert outcome.detail["refined"] is True
    # The caption shows the generated *English* prompt (what was rendered) and
    # an AI-written Persian dedication line under it.
    assert "a lone astronaut cat drifting over a neon city, cinematic" in outcome.caption
    assert "💐" in outcome.caption
    assert outcome.detail["dedication"]


def test_refine_image_prompt_falls_back_when_no_chat_engine():
    # A gateway without a ``chat`` method keeps the original prompt untouched.
    gateway = _FakeImageGateway(
        ImageResult(
            image_bytes=_png_bytes(),
            mime_type="image/png",
            provider="nvidia",
            model="flux.2-klein-4b",
            prompt="a cat",
            extension="png",
        )
    )
    outcome = asyncio.run(
        image_gen.generate_image_for_command("a cat", gateway=gateway)
    )
    assert gateway.prompts == ["a cat"]
    assert outcome.detail["refined"] is False
    assert outcome.detail["original_prompt"] == "a cat"


def test_refine_image_prompt_ignores_refusal():
    gateway = _FakeChatAndImageGateway(
        reply="Sorry, I cannot help with that request.",
        result=ImageResult(
            image_bytes=_png_bytes(),
            mime_type="image/png",
            provider="nvidia",
            model="flux.2-klein-4b",
            prompt="x",
            extension="png",
        ),
    )
    outcome = asyncio.run(
        image_gen.generate_image_for_command("cat", gateway=gateway)
    )
    # A refusal must never become the prompt; the original request is used.
    assert gateway.prompts == ["cat"]
    assert outcome.detail["refined"] is False


def test_refine_image_prompt_rejects_non_english_output():
    # An engine "disabled/unavailable" notice (Persian, no Latin letters) must
    # never become the image prompt.
    gateway = _FakeChatAndImageGateway(
        reply="ساخت تصویر در حال حاضر فعال نیست.",
        result=ImageResult(
            image_bytes=_png_bytes(),
            mime_type="image/png",
            provider="nvidia",
            model="flux.2-klein-4b",
            prompt="x",
            extension="png",
        ),
    )
    outcome = asyncio.run(
        image_gen.generate_image_for_command("یک گربه", gateway=gateway)
    )
    assert gateway.prompts == ["یک گربه"]
    assert outcome.detail["refined"] is False


class _FakeSystemAwareGateway:
    """Chat engine that answers the refine vs the dedication prompt differently."""

    def __init__(self, *, refined: str, dedication: str, result: ImageResult):
        self.refined = refined
        self.dedication = dedication
        self.result = result
        self.prompts = []
        self.chat_calls = []

    async def chat(self, messages, temperature=0.3, max_tokens=None):
        self.chat_calls.append(messages)
        system = str(messages[0].get("content") or "")
        if "تقدیم" in system:
            return self.dedication
        return self.refined

    async def generate_image(self, prompt):
        self.prompts.append(prompt)
        return self.result


def _simple_result() -> ImageResult:
    return ImageResult(
        image_bytes=_png_bytes(),
        mime_type="image/png",
        provider="nvidia",
        model="flux.2-klein-4b",
        prompt="x",
        extension="png",
    )


def test_image_caption_includes_english_prompt_and_ai_dedication():
    gateway = _FakeSystemAwareGateway(
        refined="a majestic lion on a savanna at golden hour",
        dedication="این تصویر را با مهر برایت ساختم 🌹",
        result=_simple_result(),
    )
    outcome = asyncio.run(
        image_gen.generate_image_for_command("یک شیر باشکوه بساز", gateway=gateway)
    )
    assert outcome.ok is True
    # The generated English prompt and the AI-written Persian dedication are
    # both under the photo.
    assert "a majestic lion on a savanna at golden hour" in outcome.caption
    assert "این تصویر را با مهر برایت ساختم 🌹" in outcome.caption
    assert outcome.detail["dedication"] == "این تصویر را با مهر برایت ساختم 🌹"


def test_dedication_falls_back_without_chat_engine():
    gateway = _FakeImageGateway(_simple_result())
    outcome = asyncio.run(
        image_gen.generate_image_for_command("a cat", gateway=gateway)
    )
    assert outcome.ok is True
    assert outcome.detail["dedication"]
    assert "💐" in outcome.caption
    # A plain image gateway keeps the prompt unchanged and shows it.
    assert gateway.prompts == ["a cat"]
    assert "a cat" in outcome.caption


def test_caption_can_hide_prompt_and_dedication():
    gateway = _FakeImageGateway(_simple_result())
    outcome = asyncio.run(
        image_gen.generate_image_for_command(
            "a cat",
            gateway=gateway,
            include_prompt=False,
            include_dedication=False,
        )
    )
    assert outcome.ok is True
    assert "پرامپت" not in outcome.caption
    assert "💐" not in outcome.caption
    assert outcome.detail["dedication"] == ""


def test_write_dedication_rejects_engine_disabled_notice():
    gateway = _FakeSystemAwareGateway(
        refined="a cat",
        dedication="ساخت تصویر در حال حاضر فعال نیست.",
        result=_simple_result(),
    )
    dedication = asyncio.run(
        image_gen.write_dedication("a cat in space", gateway=gateway)
    )
    assert "فعال نیست" not in dedication
    assert dedication  # a friendly fallback was used


def test_handle_text_command_dispatches_fun_image_without_group():
    from app.bot.services.herby_commands import handle_text_command

    gateway = _FakeImageGateway(
        ImageResult(
            image_bytes=_png_bytes(),
            mime_type="image/png",
            provider="nvidia",
            model="flux.2-klein-4b",
            prompt="a cat",
            extension="png",
        )
    )

    async def scenario():
        usage = await handle_text_command(None, None, "عکس بساز", gateway)
        assert usage.intent == "fun_image"
        assert usage.actions == []
        assert "چه تصویری" in usage.reply

        result = await handle_text_command(
            None, None, "یه عکس از یک گربه فضانورد بساز", gateway
        )
        assert result.intent == "fun_image"
        assert result.applied is True
        assert gateway.prompts == ["یک گربه فضانورد"]
        assert len(result.actions) == 1
        action = result.actions[0]
        assert action["action"] == "send_photo"
        assert action["caption_from_reply"] is True
        assert result.reply == action["caption"]
        assert "تصویر" in result.reply

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# Bridge: JS helper presence, _send_photo, _run_action, outbox, poll
# ---------------------------------------------------------------------------


def _load_bridge_module(tag: str):
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "eitaa_bridge.py"
    spec = importlib.util.spec_from_file_location(f"herby_bridge_{tag}", script_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_bridge_script_has_photo_helpers():
    mod = _load_bridge_module("photo_helpers")
    assert "bridge.sendPhoto = async" in mod.JS_INSTALL
    assert "name === 'send_photo'" in mod.JS_INSTALL
    assert mod.JS_PHOTO == "(arg) => window.__herbyBridge.sendPhoto(arg)"


def test_bridge_send_photo_strips_markdown_and_records_sent(tmp_path, monkeypatch):
    monkeypatch.setenv("HERBY_SENT_LOG", str(tmp_path / "sent.jsonl"))
    mod = _load_bridge_module("send_photo")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    peer_id = -117850525
    calls = []

    async def fake_js(expr, arg=None):
        calls.append((expr, arg))
        return {"ok": True, "mid": "4295005348", "id": 38052}

    runner.js = fake_js

    async def scenario():
        return await runner._send_photo(
            peer_id,
            "aGVsbG8=",
            caption="🎨 **تصویر هربی**\nپرامپت: گربه",
            mime="image/jpeg",
            filename="herby-image.jpg",
            width=512,
            height=384,
            reply_to_mid=100,
        )

    res = asyncio.run(scenario())
    assert res["ok"] is True and res["id"] == 38052
    assert len(calls) == 1
    expr, arg = calls[0]
    assert expr == mod.JS_PHOTO
    assert arg["peerId"] == peer_id
    assert arg["b64"] == "aGVsbG8="
    assert arg["caption"] == "🎨 تصویر هربی\nپرامپت: گربه"
    assert arg["bold"] is True
    assert arg["width"] == 512 and arg["height"] == 384
    assert arg["replyToMid"] == 100
    log_lines = (tmp_path / "sent.jsonl").read_text(encoding="utf-8").splitlines()
    assert log_lines
    entry = json.loads(log_lines[-1])
    assert entry["message_id"] == 38052
    assert "تصویر هربی" in entry["text_preview"]


def test_bridge_run_action_handles_send_photo(tmp_path, monkeypatch):
    monkeypatch.setenv("HERBY_SENT_LOG", str(tmp_path / "sent.jsonl"))
    mod = _load_bridge_module("run_action_photo")
    runner = mod.BridgeRunner(login_mode=False, headed=False)
    photo_calls = []

    async def fake_photo(peer_id, image_b64, **kwargs):
        photo_calls.append({"peer_id": peer_id, "image_b64": image_b64, **kwargs})
        return {"ok": True, "mid": "4295005348", "id": 38052}

    async def fail_js(expr, arg=None):  # pragma: no cover - should not be called
        raise AssertionError("JS_EXEC must not be used for send_photo")

    runner._send_photo = fake_photo
    runner.js = fail_js

    action = {
        "action": "send_photo",
        "image_b64": "aGVsbG8=",
        "mime": "image/jpeg",
        "caption": "کپشن",
        "filename": "herby.jpg",
        "width": 512,
        "height": 384,
        "reply_to_mid": 77,
    }
    res = asyncio.run(runner._run_action(-117850525, action))
    assert res["ok"] is True
    assert res["action"] == "send_photo"
    assert res["mid"] == "4295005348"
    assert photo_calls == [
        {
            "peer_id": -117850525,
            "image_b64": "aGVsbG8=",
            "caption": "کپشن",
            "mime": "image/jpeg",
            "filename": "herby.jpg",
            "width": 512,
            "height": 384,
            "reply_to_mid": 77,
        }
    ]


def test_bridge_outbox_processes_photo_item(tmp_path, monkeypatch):
    from app.bot.services import eitaa_bridge as bridge_service

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_RESULTS_DIR", str(tmp_path / "results"))
    monkeypatch.setenv("HERBY_SENT_LOG", str(tmp_path / "sent.jsonl"))
    mod = _load_bridge_module("outbox_photo")

    runner = mod.BridgeRunner(login_mode=False, headed=False)
    group_id = "g-photo"
    peer_id = -117850525
    runner.group_map = {
        group_id: {"peer_id": str(peer_id), "title": "گروه عکس", "type": "group"}
    }
    photo_calls = []

    async def fake_photo(p, image_b64, **kwargs):
        photo_calls.append({"peer_id": p, "image_b64": image_b64, **kwargs})
        return {"ok": True, "mid": "4295005349", "id": 38053}

    runner._send_photo = fake_photo
    item = bridge_service.enqueue_photo(
        group_id,
        "aGVsbG8=",
        caption="🎨 **تصویر**",
        mime="image/png",
        filename="herby.png",
        reply_to_mid=55,
        width=640,
        height=480,
    )
    assert item["queued"] is True and item["kind"] == "photo"
    assert item["width"] == 640 and item["height"] == 480

    asyncio.run(runner.process_outbox())
    assert bridge_service.read_outbox_items() == []
    res = bridge_service.read_outbox_result(item["id"])
    assert res["ok"] is True
    assert res["kind"] == "photo"
    assert res["id"] == item["id"]
    assert res["message_id"] == 38053
    assert res["mid"] == "4295005349"
    assert photo_calls == [
        {
            "peer_id": peer_id,
            "image_b64": "aGVsbG8=",
            "caption": "🎨 **تصویر**",
            "mime": "image/png",
            "filename": "herby.png",
            "width": 640,
            "height": 480,
            "reply_to_mid": 55,
        }
    ]
    recent = runner.state["recent"][0]
    assert recent["kind"] == "outbox" and recent["sent"] is True


def test_bridge_poll_group_sends_photo_and_skips_duplicate_caption(tmp_path, monkeypatch):
    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))
    monkeypatch.setenv("HERBY_SENT_LOG", str(tmp_path / "sent.jsonl"))
    mod = _load_bridge_module("poll_photo")

    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.self_id = "229009"
    group_id = "g-poll-photo"
    peer_id = -117850525
    binding = {"peer_id": str(peer_id), "title": "گروه عکس", "type": "group"}
    runner.group_map = {group_id: binding}
    ask_mid = 4295000400
    runner.cursors = {f"{group_id}:{peer_id}": str(ask_mid - 100)}
    message = {
        "mid": str(ask_mid),
        "id": 101,
        "date": 1766200000,
        "from_id": "501",
        "outgoing": False,
        "text": "یه عکس از یک گربه بساز",
        "media": None,
        "reply_to_msg_id": None,
        "reply": None,
        "action": None,
    }

    async def fake_js(expr, arg=None):
        if expr == mod.JS_CHAT:
            return {"title": "گروه عکس", "type": "group"}
        if expr == mod.JS_ADMINS:
            return {"ids": []}
        if expr == mod.JS_POLL:
            return {
                "mids": [str(ask_mid)],
                "messages": [message],
                "users": {"501": {"first_name": "سارا"}},
            }
        return None

    photo_action = {
        "action": "send_photo",
        "image_b64": "aGVsbG8=",
        "mime": "image/jpeg",
        "filename": "herby.jpg",
        "caption": "🎨 تصویر گربه",
        "caption_from_reply": True,
        "width": 512,
        "height": 384,
    }

    async def fake_post(gid, payload):
        return (
            200,
            {
                "intent": "fun_image",
                "reply": "🎨 تصویر گربه",
                "actions": [photo_action],
                "detail": {},
            },
            None,
        )

    action_calls = []
    send_calls = []

    async def fake_action(p, action):
        action_calls.append({"peer_id": p, "action": action})
        return {"ok": True, "action": "send_photo", "mid": "4295000401", "id": 202}

    async def fake_send(p, text, *, reply_to_mid=None, timeout_ms=15000):
        send_calls.append({"peer_id": p, "text": text, "reply_to_mid": reply_to_mid})
        return {"ok": True, "mid": "4295000402", "id": 203}

    runner.js = fake_js
    runner.post_webhook = fake_post
    runner._run_action = fake_action
    runner._send_text = fake_send

    asyncio.run(runner.poll_group(group_id, binding))
    assert len(action_calls) == 1
    assert action_calls[0]["peer_id"] == peer_id
    sent_action = action_calls[0]["action"]
    assert sent_action["action"] == "send_photo"
    # The photo is sent as a real reply to the triggering asker's message.
    assert sent_action["reply_to_mid"] == 101
    # The caption already went out on the photo, so no duplicate text reply.
    assert send_calls == []
    assert runner.cursors[f"{group_id}:{peer_id}"] == str(ask_mid)
    recent = runner.state["recent"][0]
    assert recent["sent"] is True
    assert recent["actions"][0]["action"] == "send_photo"
    assert recent["actions"][0]["ok"] is True
    assert recent["actions"][0]["mid"] == "4295000401"


def test_bridge_poll_group_sends_error_text_when_photo_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("EITAA_BRIDGE_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EITAA_BRIDGE_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("EITAA_BRIDGE_CURSORS_FILE", str(tmp_path / "cursors.json"))
    monkeypatch.setenv("HERBY_SENT_LOG", str(tmp_path / "sent.jsonl"))
    mod = _load_bridge_module("poll_photo_fail")

    runner = mod.BridgeRunner(login_mode=False, headed=False)
    runner.self_id = "229009"
    group_id = "g-poll-photo-fail"
    peer_id = -117850525
    binding = {"peer_id": str(peer_id), "title": "گروه عکس", "type": "group"}
    runner.group_map = {group_id: binding}
    ask_mid = 4295000500
    runner.cursors = {f"{group_id}:{peer_id}": str(ask_mid - 100)}
    message = {
        "mid": str(ask_mid),
        "id": 102,
        "date": 1766200000,
        "from_id": "501",
        "outgoing": False,
        "text": "یه عکس از یک گربه بساز",
        "media": None,
        "reply_to_msg_id": None,
        "reply": None,
        "action": None,
    }

    async def fake_js(expr, arg=None):
        if expr == mod.JS_CHAT:
            return {"title": "گروه عکس", "type": "group"}
        if expr == mod.JS_ADMINS:
            return {"ids": []}
        if expr == mod.JS_POLL:
            return {
                "mids": [str(ask_mid)],
                "messages": [message],
                "users": {"501": {"first_name": "سارا"}},
            }
        return None

    async def fake_post(gid, payload):
        return (
            200,
            {
                "intent": "fun_image",
                "reply": "🎨 تصویر گربه",
                "actions": [
                    {
                        "action": "send_photo",
                        "image_b64": "aGVsbG8=",
                        "caption": "🎨 تصویر گربه",
                        "caption_from_reply": True,
                    }
                ],
                "detail": {},
            },
            None,
        )

    async def fake_action(p, action):
        return {"ok": False, "action": "send_photo", "error": "آپلود ناموفق"}

    send_calls = []

    async def fake_send(p, text, *, reply_to_mid=None, timeout_ms=15000):
        send_calls.append({"peer_id": p, "text": text, "reply_to_mid": reply_to_mid})
        return {"ok": True, "mid": "4295000501", "id": 204}

    runner.js = fake_js
    runner.post_webhook = fake_post
    runner._run_action = fake_action
    runner._send_text = fake_send

    asyncio.run(runner.poll_group(group_id, binding))
    assert len(send_calls) == 1
    assert send_calls[0]["reply_to_mid"] == 102
    assert "ناموفق" in send_calls[0]["text"]
    assert "آپلود ناموفق" in send_calls[0]["text"]


def test_agent_generate_image_tool_returns_photo_action(db_factory, monkeypatch):
    from app.bot.services.herby_agent import _execute_tool

    calls = []
    raw = _png_bytes(512, 384)

    async def fake_generate(prompt, *, caption=None, from_reply=True, gateway=None, **kwargs):
        calls.append(
            {"prompt": prompt, "caption": caption, "from_reply": from_reply}
        )
        return image_gen.ImageCommandResult(
            ok=True,
            caption=caption or "🎨 تصویر ساخته شد",
            action={
                "action": "send_photo",
                "image_b64": base64.b64encode(raw).decode("ascii"),
                "mime": "image/png",
                "filename": "herby.png",
                "caption": caption or "🎨 تصویر ساخته شد",
                "caption_from_reply": from_reply,
            },
            detail={"provider": "nvidia"},
        )

    monkeypatch.setattr(image_gen, "generate_image_for_command", fake_generate)

    async def scenario():
        async with db_factory() as db:
            from tests.test_agent_and_profiles import _make_group

            group, config = await _make_group(db, title="گروه عکس")
            ok = await _execute_tool(
                db,
                group,
                config,
                "generate_image",
                {"prompt": "a cat astronaut", "caption": "گربه فضانورد"},
                allow_management=True,
            )
            empty = await _execute_tool(
                db,
                group,
                config,
                "generate_image",
                {"prompt": "  "},
                allow_management=True,
            )
            return ok, empty

    ok, empty = asyncio.run(scenario())
    assert ok["ok"] is True
    assert ok["actions"][0]["action"] == "send_photo"
    assert ok["actions"][0]["caption_from_reply"] is False
    # The generated image is really stored on disk and its metadata returned.
    assert ok["detail"]["generation_id"]
    assert ok["detail"]["bytes"] == len(raw)
    assert calls == [
        {"prompt": "a cat astronaut", "caption": "گربه فضانورد", "from_reply": False}
    ]
    assert empty["ok"] is False
    assert empty["actions"] == []


def test_group_chat_photo_caption_skips_duplicate_text_queue(tmp_path, monkeypatch):
    """Non-bridge send_to_group must not queue the photo caption twice."""

    from app.bot.services import group_chat

    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("EITAA_BRIDGE_OUTBOX_RESULTS_DIR", str(tmp_path / "results"))

    sent_texts = []

    async def fake_handle(*args, **kwargs):
        from app.bot.services.herby_commands import CommandResult

        return CommandResult(
            reply="🎨 تصویر گربه",
            intent="fun_image",
            applied=True,
            actions=[
                {
                    "action": "send_photo",
                    "image_b64": "aGVsbG8=",
                    "caption": "🎨 تصویر گربه",
                    "caption_from_reply": True,
                }
            ],
            detail={"provider": "nvidia"},
        )

    async def fake_enqueue_send(group_id, text, **kwargs):
        sent_texts.append(text)
        return {"queued": True, "id": "outbox-1"}

    async def fake_load_history(*args, **kwargs):
        return []

    monkeypatch.setattr(group_chat, "handle_text_command", fake_handle)
    monkeypatch.setattr(group_chat.bridge_service, "enqueue_send", fake_enqueue_send)
    monkeypatch.setattr(group_chat, "load_history", fake_load_history)

    from app.schemas.chatbot import ChatbotEventRequest
    from app.models.group import Group

    group = Group(
        id="g-photo-chat",
        telegram_id="@herby_photo_test",
        title="گروه عکس",
        is_active=True,
        bot_is_admin=True,
    )

    class _FakeDB:
        async def commit(self):
            pass

        async def execute(self, *args, **kwargs):
            class _Res:
                def scalar_one_or_none(self):
                    return None

                def scalars(self):
                    class _S:
                        def all(self):
                            return []

                    return _S()

            return _Res()

        def add(self, item):
            pass

        async def flush(self):
            pass

    event = ChatbotEventRequest(
        event="message",
        text="یه عکس از یک گربه بساز",
        user_id="501",
        first_name="سارا",
        is_admin=True,
        send_to_group=True,
        save_stats=False,
    )

    async def scenario():
        return await group_chat.process_group_event(
            _FakeDB(), group, event, object(), source="simulator"
        )

    result = asyncio.run(scenario())
    assert result.handled is True
    assert result.intent == "fun_image"
    assert result.actions[0]["action"] == "send_photo"
    assert "image_b64" not in result.detail["actions"][0]
    assert result.detail["actions"][0]["has_image"] is True
    # Caption goes out on the photo itself, so the text queue stays empty.
    assert sent_texts == []
