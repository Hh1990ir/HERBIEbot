"""Offline tests for shared media analysis (vision) and local ASR.

No network, no Ollama HTTP call, no real bridge call and no real ASR model:
every external dependency is monkeypatched.  Only pure helpers and the
PV/group wiring are exercised.
"""

from __future__ import annotations

import asyncio
import base64

import pytest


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

            def scalar(self):
                return 0

        return _Res()

    def add(self, item):
        pass

    async def flush(self):
        pass


class _VisionEngine:
    enabled = True

    def __init__(self):
        self.calls = []

    async def complete(self, messages, temperature=0.3, max_tokens=None):
        self.calls.append(messages)
        assert messages[-1].get("images")
        return "تصویر یک گربهٔ نارنجی روی مبل است."


def test_media_helpers_and_consent_words():
    from app.bot.services import media_analysis as ma

    assert ma.media_kind({"kind": "animation"}) == "gif"
    assert ma.media_kind({"kind": "video", "mime": "image/gif"}) == "gif"
    assert ma.media_kind({"kind": "voice_note"}) == "voice"
    assert ma.media_label("sticker") == "استیکر"
    assert ma.looks_like_media_analysis_request("این گیف رو تجزیه کن") is True
    assert ma.looks_like_media_analysis_request("سلام") is False
    assert ma.looks_like_yes("بله") and ma.looks_like_yes("آره لطفاً")
    assert not ma.looks_like_yes("این چیه")
    assert ma.looks_like_no("نه") and ma.looks_like_no("نمی‌خوام")
    assert ma.resolve_media_mid({"media_key": "-100:777"}, 999) == "777"
    assert ma.resolve_media_mid({}, 999) == "999"
    assert ma.resolve_media_mid({}, None) is None


def _fake_wav_bytes():
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 1600)
    return buf.getvalue()


def test_transcribe_bytes_with_mocked_audio_and_model(monkeypatch):
    from app.bot.services import media_analysis as ma

    monkeypatch.setattr(ma, "ffmpeg_extract_audio", lambda data, name: _fake_wav_bytes())
    monkeypatch.setattr(ma, "asr_library_available", lambda: True)

    class _Seg:
        def __init__(self, text):
            self.text = text

    class _Model:
        def transcribe(self, audio, **kwargs):
            assert kwargs.get("language") == "fa"
            assert getattr(audio, "dtype").name == "float32"
            assert len(audio) == 1600
            return iter([_Seg(" سلام "), _Seg("هربی عزیز")]), {}

    monkeypatch.setattr(ma, "_load_asr_model", lambda: _Model())
    result = ma.transcribe_bytes(b"oggbytes", "voice.ogg")
    assert result["ok"] is True
    assert result["text"] == "سلام هربی عزیز"


def test_transcribe_bytes_honest_failures(monkeypatch):
    from app.bot.services import media_analysis as ma

    monkeypatch.setattr(ma, "ffmpeg_extract_audio", lambda data, name: None)
    res = ma.transcribe_bytes(b"bad", "voice.ogg")
    assert res["ok"] is False and res["error"] == "audio_convert_failed"

    monkeypatch.setattr(ma, "ffmpeg_extract_audio", lambda data, name: b"RIFFfake")
    monkeypatch.setattr(ma, "asr_library_available", lambda: False)
    res = ma.transcribe_bytes(b"bad", "voice.ogg")
    assert res["ok"] is False and res["error"] == "asr_unavailable"
    reply, intent = ma.voice_failure_reply(res)
    assert intent == "voice_asr_unavailable" and "ASR" in reply

    reply, intent = ma.voice_failure_reply({"ok": True, "text": ""})
    assert intent == "voice_asr_empty" and reply


def test_analyze_media_photo_and_video_mocked(monkeypatch):
    from app.bot.services import media_analysis as ma

    async def scenario():
        engine = _VisionEngine()
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
        reply, intent = await ma.analyze_media(
            engine, kind="photo", data=png, media_meta={"mime": "image/png"}, ask="تجزیه کن"
        )
        assert intent == "media_analysis" and "گربه" in reply

        seen_frames = {}

        def fake_extract(data, filename, frames=1):
            seen_frames["frames"] = frames
            return [base64.b64encode(b"jpegframe").decode("ascii")]

        monkeypatch.setattr(ma, "ffmpeg_extract_images", fake_extract)
        reply, intent = await ma.analyze_media(
            engine, kind="video", data=b"mp4bytes", media_meta={"mime": "video/mp4"}, ask=""
        )
        assert intent == "media_analysis"
        assert seen_frames["frames"] == 3
        assert len(engine.calls[-1][-1]["images"]) == 1

    asyncio.run(scenario())


def test_convert_web_message_keeps_media_only_group_message():
    from app.bot.services import eitaa_bridge as eb

    raw = {
        "mid": "4294969999",
        "id": 9999,
        "date": 1700000000,
        "from_id": "501",
        "outgoing": False,
        "text": "",
        "media": "photo",
        "media_meta": {
            "kind": "photo",
            "mime": "image/jpeg",
            "size": 12345,
            "media_key": "-100123:4294969999",
        },
    }
    decision = eb.convert_web_message(
        raw,
        self_id="999",
        users={"501": {"first_name": "سارا"}},
    )
    assert decision.kind == "message"
    payload = decision.payloads[0]
    assert payload["text"] == ""
    assert payload["message_type"] == "photo"
    assert payload["media"]["mime"] == "image/jpeg"
    assert payload["media_meta"]["media_key"] == "-100123:4294969999"
    # Truly empty message is still skipped.
    empty = eb.convert_web_message(
        {"mid": "1", "from_id": "501", "text": "", "media": None}, self_id="999"
    )
    assert empty.kind == "skip"


def _make_group():
    from app.models.group import Group

    return Group(
        id="g-media-test",
        telegram_id="-100123",
        title="گروه رسانه",
        is_active=True,
        bot_is_admin=True,
    )


def test_group_photo_auto_analyzed(monkeypatch):
    from app.bot.services import group_chat, media_analysis
    from app.schemas.chatbot import ChatbotEventRequest

    async def fake_fetch(peer_id, mid, wait_seconds=15.0):
        assert int(peer_id) < 0
        assert str(mid) == "4294969999"
        return {"ok": True, "bytes": b"\x89PNG\r\n\x1a\n" + b"0" * 32, "size": 40}

    monkeypatch.setattr(media_analysis, "fetch_media_bytes", fake_fetch)
    engine = _VisionEngine()
    event = ChatbotEventRequest(
        event="message",
        text="",
        message_id=9999,
        message_type="photo",
        user_id="501",
        first_name="سارا",
        send_to_group=False,
        save_stats=False,
        bridge=True,
        media={"kind": "photo", "mime": "image/png", "media_key": "-100123:4294969999"},
        media_meta={"kind": "photo", "mime": "image/png", "media_key": "-100123:4294969999"},
    )

    async def scenario():
        return await group_chat.process_group_event(
            _FakeDB(), _make_group(), event, engine, source="webhook"
        )

    result = asyncio.run(scenario())
    assert result.handled is True
    assert result.intent == "media_analysis"
    assert "گربه" in (result.reply or "")
    assert result.detail.get("media_analysis") is True
    assert engine.calls


def test_group_gif_asks_consent_then_analyzes_on_yes(monkeypatch):
    from app.bot.services import group_chat, media_analysis
    from app.schemas.chatbot import ChatbotEventRequest

    async def fake_fetch(peer_id, mid, wait_seconds=15.0):
        return {"ok": True, "bytes": b"GIF89a" + b"0" * 20, "size": 26}

    monkeypatch.setattr(media_analysis, "fetch_media_bytes", fake_fetch)
    monkeypatch.setattr(
        media_analysis, "ffmpeg_extract_images", lambda data, name, frames=1: ["ZmFrZQ=="]
    )
    media_analysis.clear_pending_media("group:g-media-test:501")
    engine = _VisionEngine()
    group = _make_group()

    gif_event = ChatbotEventRequest(
        event="message",
        text="هربی",
        message_id=7001,
        message_type="sticker",
        user_id="501",
        first_name="سارا",
        send_to_group=False,
        save_stats=False,
        bridge=True,
        media={"kind": "sticker", "mime": "image/webp", "media_key": "-100123:7001"},
        media_meta={"kind": "sticker", "mime": "image/webp", "media_key": "-100123:7001"},
    )

    async def scenario():
        first = await group_chat.process_group_event(
            _FakeDB(), group, gif_event, engine, source="webhook"
        )
        assert first.intent == "media_analysis_confirm"
        assert "بله" in (first.reply or "")
        yes_event = ChatbotEventRequest(
            event="message",
            text="بله",
            message_id=7002,
            message_type="text",
            user_id="501",
            first_name="سارا",
            send_to_group=False,
            save_stats=False,
            bridge=True,
        )
        second = await group_chat.process_group_event(
            _FakeDB(), group, yes_event, engine, source="webhook"
        )
        return first, second

    first, second = asyncio.run(scenario())
    assert second.intent == "media_analysis"
    assert "گربه" in (second.reply or "")
    assert media_analysis.get_pending_media("group:g-media-test:501") is None


def test_group_voice_transcribed_and_treated_as_text(monkeypatch):
    from app.bot.services import group_chat, media_analysis
    from app.bot.services.herby_commands import CommandResult
    from app.schemas.chatbot import ChatbotEventRequest

    async def fake_transcribe(media_meta, peer_id, mid):
        assert media_meta.get("kind") == "voice"
        return {"ok": True, "text": "سلام هربی حال شما چطوره"}

    seen = {}

    async def fake_handle(db, group, prompt, ollama, **kwargs):
        seen["prompt"] = prompt
        return CommandResult(reply="سلام! خوبم ممنون.", intent="chat", detail={})

    async def fake_history(*args, **kwargs):
        return []

    monkeypatch.setattr(media_analysis, "transcribe_media", fake_transcribe)
    monkeypatch.setattr(group_chat, "handle_text_command", fake_handle)
    monkeypatch.setattr(group_chat, "load_history", fake_history)

    event = ChatbotEventRequest(
        event="message",
        text="",
        message_id=9001,
        message_type="voice",
        user_id="501",
        first_name="سارا",
        send_to_group=False,
        save_stats=False,
        bridge=True,
        media={"kind": "voice", "mime": "audio/ogg", "media_key": "-100123:9001"},
        media_meta={"kind": "voice", "mime": "audio/ogg", "media_key": "-100123:9001"},
    )

    async def scenario():
        return await group_chat.process_group_event(
            _FakeDB(), _make_group(), event, object(), source="webhook"
        )

    result = asyncio.run(scenario())
    assert result.reply == "سلام! خوبم ممنون."
    assert seen["prompt"] == "سلام هربی حال شما چطوره"
