"""Unit tests for the Persian-aware word filter engine."""

from app.bot.services.filter_engine import FilterEngine, normalize_persian


def test_normalize_persian():
    assert normalize_persian("ي ك") == "ی ک"
    assert normalize_persian("ي ك ئ ؤ ة") == "ی ک ی و ه"


def test_word_filter_detects():
    engine = FilterEngine(
        [
            {
                "pattern": "اسپم",
                "pattern_type": "word",
                "action": "warn",
                "is_enabled": True,
                "persian_normalized": True,
            }
        ]
    )
    assert engine.check("این یک پیام اسپم است")["detected"] is True
    assert engine.check("سلام grouping") is None


def test_regex_filter():
    engine = FilterEngine(
        [
            {
                "pattern": r"http[s]?://\S+",
                "pattern_type": "regex",
                "action": "delete",
                "is_enabled": True,
                "persian_normalized": False,
            }
        ]
    )
    result = engine.check("بینکsee https://evil.com x")
    assert result is not None
    assert result["action"] == "delete"