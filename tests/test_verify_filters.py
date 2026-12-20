from app.bot.services.filter_engine import FilterEngine, normalize_persian


def test_normalize():
    assert normalize_persian("ي ك") == "ی ک"
    assert normalize_persian("ي ك ئ ؤ ة") == "ی ک ی و ه"


def test_word_filter():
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
    result = engine.check("بينکsee https://evil.com x")
    assert result is not None
    assert result["action"] == "delete"


if __name__ == "__main__":
    test_normalize()
    print("normalize_persian: OK")
    test_word_filter()
    print("word filter: OK")
    test_regex_filter()
    print("regex filter: OK")
    print("All tests passed!")