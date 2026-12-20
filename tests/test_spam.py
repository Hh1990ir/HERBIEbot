"""Unit tests for the spam engine."""

from app.bot.services.spam_engine import SpamEngine


def test_flood_detection():
    engine = SpamEngine()
    engine._message_times.clear()
    engine._recent_texts.clear()
    for _ in range(6):
        res = engine.check_flood("g1", "u1", "hi")
    assert res is not None
    assert res["type"] == "flood"


def test_repeat_detection():
    engine = SpamEngine()
    engine._message_times.clear()
    engine._recent_texts.clear()
    for _ in range(3):
        res = engine.check_flood("g1", "u1", "same message")
    assert res is not None
    assert res["type"] == "repeat"