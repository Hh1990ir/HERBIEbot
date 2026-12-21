"""Tests for small utility commands: joke, fact, daily quote, weather, math."""

import asyncio

from app.bot.handlers.natural import parse_natural
from app.bot.services import fun


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def test_joke_parser_variants():
    for text in (
        "جوک",
        "یه جوک بگو",
        "یک جوک بگو",
        "برام یه جوک بگو",
        "یه جوک خنده دار بگو",
        "بگو یه جوک",
        "لطیفه بگو",
        "joke",
        "هربی یه جوک بگو",
    ):
        assert parse_natural(text).intent == "fun_joke", text
    # A joke request with extra topic is conversation, not the fixed command.
    assert parse_natural("یه جوک درباره گربه بگو").intent == "unknown"


def test_fact_parser_variants():
    for text in (
        "فکت",
        "فکت بگو",
        "یه فکت بگو",
        "برام یه فکت جالب بگو",
        "دانستنی بگو",
        "fact",
        "facts",
        "هربی یه فکت بگو",
    ):
        assert parse_natural(text).intent == "fun_fact", text


def test_daily_quote_parser_variants():
    for text in (
        "عبارت روزانه",
        "عرض روزانه",
        "عرض روزمره",
        "عبارت روزمره",
        "جمله روز",
        "جمله روزانه",
        "یه عبارت روزانه بگو",
        "عبارت امروز",
        "daily quote",
        "quote of the day",
        "هربی یه جمله روز بگو",
    ):
        assert parse_natural(text).intent == "fun_quote", text
    assert parse_natural("این عبارت چیه").intent == "unknown"


def test_weather_parser_variants():
    p = parse_natural("هوا تهران")
    assert p.intent == "fun_weather" and p.text_arg == "تهران"
    p = parse_natural("هوا تهران چطوره؟")
    assert p.intent == "fun_weather" and p.text_arg == "تهران"
    p = parse_natural("آب و هوای مشهد")
    assert p.intent == "fun_weather" and p.text_arg == "مشهد"
    p = parse_natural("آب و هوا استانبول")
    assert p.intent == "fun_weather" and p.text_arg == "استانبول"
    p = parse_natural("دمای قم")
    assert p.intent == "fun_weather" and p.text_arg == "قم"
    p = parse_natural("weather London")
    assert p.intent == "fun_weather" and p.text_arg == "london"
    p = parse_natural("havaye tehran")
    assert p.intent == "fun_weather" and p.text_arg == "tehran"
    p = parse_natural("hava tehran")
    assert p.intent == "fun_weather" and p.text_arg == "tehran"
    p = parse_natural("ab o havaye shiraz")
    assert p.intent == "fun_weather" and p.text_arg == "shiraz"
    p = parse_natural("امروز هوا تهران چطوره")
    assert p.intent == "fun_weather" and p.text_arg == "تهران"
    p = parse_natural("هوا")
    assert p.intent == "fun_weather" and p.text_arg is None
    # Conversational sentences mentioning weather stay normal chat.
    for text in ("هوا سرد شده", "هوا خیلی سرده", "امروز هوا خیلی خوبه"):
        assert parse_natural(text).intent == "unknown", text


def test_math_parser_variants():
    p = parse_natural("2+2")
    assert p.intent == "fun_math" and p.text_arg == "2+2"
    p = parse_natural("۲+۲ چند میشه؟")
    assert p.intent == "fun_math" and p.text_arg == "2+2"
    p = parse_natural("حساب کن (5+3)*2")
    assert p.intent == "fun_math" and p.text_arg == "(5+3)*2"
    p = parse_natural("جذر 16")
    assert p.intent == "fun_math" and p.text_arg == "جذر 16"
    p = parse_natural("5 ضربدر 6")
    assert p.intent == "fun_math"
    p = parse_natural("5*6=?")
    assert p.intent == "fun_math" and p.text_arg == "5*6"
    p = parse_natural("هربی ۲+۲ چند است")
    assert p.intent == "fun_math" and p.text_arg == "2+2"
    # Dates, times and normal prose are not calculations.
    assert parse_natural("2026-12-21").intent == "unknown"
    assert parse_natural("1402/05/12").intent == "unknown"
    assert parse_natural("12:30").intent == "unknown"
    assert parse_natural("حساب کن سلام").intent == "unknown"


# ---------------------------------------------------------------------------
# Services
# ---------------------------------------------------------------------------


def test_joke_and_fact_never_fail_even_with_empty_lists(monkeypatch):
    monkeypatch.setattr(fun, "JOKES", [])
    first = fun.get_joke()
    second = fun.get_joke()
    assert "جوک" in first and "جوک" in second
    assert first != second

    monkeypatch.setattr(fun, "FACTS", [])
    assert "دانستنی" in fun.get_fact()

    class Boom:
        def __getattr__(self, name):
            raise RuntimeError("boom")

    monkeypatch.setattr(fun, "random", Boom())
    assert "جوک" in fun.get_joke()
    assert "دانستنی" in fun.get_fact()


def test_daily_quote_is_deterministic_and_pretty():
    first = fun.get_daily_quote()
    second = fun.get_daily_quote()
    assert first == second
    assert "عبارت روزانه" in first
    assert "«" in first and "»" in first


def test_math_evaluation_and_safety():
    assert "۴" in fun.get_math("2+2")
    assert "۱۶" in fun.get_math("(5+3)*2")
    assert "۴" in fun.get_math("جذر 16")
    assert "۱۲۰" in fun.get_math("فاکتوریل 5")
    assert "۲.۵" in fun.get_math("10/4")
    assert "۱,۰۲۴" in fun.get_math("2^10")
    assert "۳۰" in fun.get_math("5*6=")
    assert "۶" in fun.get_math("۲×۳")
    assert "۶" in fun.get_math("5 ضربدر 6")
    # Errors are friendly, never raised to the chat loop.
    assert "تقسیم بر صفر" in fun.get_math("1/0")
    assert "عبارت ریاضی" in fun.get_math("2+")
    assert "نتوانستم" in fun.get_math("__import__('os').system('echo hi')")
    assert "نتوانستم" in fun.get_math("2**1000")


def test_weather_formats_forecast_with_mocked_api(monkeypatch):
    class FakeResponse:
        def __init__(self, data):
            self._data = data

        def json(self):
            return self._data

        def raise_for_status(self):
            pass

    async def fake_fetch(url, *, params=None, timeout=8.0):
        if "geocoding" in url:
            return FakeResponse(
                {
                    "results": [
                        {
                            "name": "تهران",
                            "admin1": "استان تهران",
                            "country": "ایران",
                            "latitude": 35.69,
                            "longitude": 51.42,
                        }
                    ]
                }
            )
        return FakeResponse(
            {
                "current": {
                    "temperature_2m": 21.5,
                    "apparent_temperature": 22.0,
                    "relative_humidity_2m": 40,
                    "wind_speed_10m": 8.2,
                    "weather_code": 0,
                },
                "daily": {
                    "time": ["2026-12-21", "2026-12-22", "2026-12-23"],
                    "temperature_2m_max": [24, 25, 26],
                    "temperature_2m_min": [12, 13, 14],
                    "weather_code": [0, 2, 61],
                },
            }
        )

    monkeypatch.setattr(fun, "_fetch", fake_fetch)
    out = asyncio.run(fun.get_weather("تهران"))
    assert "تهران" in out
    assert "دما" in out
    assert "پیش‌بینی ۳ روزه" in out
    assert "آسمان صاف" in out
    assert "باران" in out
    # Empty city asks for a place instead of calling the network.
    assert "کدام شهر" in asyncio.run(fun.get_weather(""))


def test_weather_unknown_place_message(monkeypatch):
    class FakeResponse:
        def json(self):
            return {}

        def raise_for_status(self):
            pass

    async def fake_fetch(url, *, params=None, timeout=8.0):
        return FakeResponse()

    monkeypatch.setattr(fun, "_fetch", fake_fetch)
    out = asyncio.run(fun.get_weather("nowhere-xyz"))
    assert "پیدا نشد" in out


# ---------------------------------------------------------------------------
# Dispatch through handle_text_command without a group / DB
# ---------------------------------------------------------------------------


def test_handle_text_command_dispatches_small_commands():
    from app.bot.services.herby_commands import handle_text_command
    from app.bot.services.ollama_service import OllamaService

    async def fake_weather(city):
        return f"هوا {city}"

    original_weather = fun.get_weather
    fun.get_weather = fake_weather
    try:
        ollama = OllamaService()

        async def scenario():
            joke_res = await handle_text_command(
                None, None, "یه جوک بگو", ollama
            )
            assert joke_res.intent == "fun_joke"
            assert "جوک" in joke_res.reply

            fact_res = await handle_text_command(
                None, None, "یه فکت بگو", ollama
            )
            assert fact_res.intent == "fun_fact"
            assert "دانستنی" in fact_res.reply

            quote_res = await handle_text_command(
                None, None, "عرض روزانه", ollama
            )
            assert quote_res.intent == "fun_quote"
            assert "عبارت روزانه" in quote_res.reply

            weather_res = await handle_text_command(
                None, None, "هوا تهران", ollama
            )
            assert weather_res.intent == "fun_weather"
            assert "هوا تهران" in weather_res.reply

            math_res = await handle_text_command(
                None, None, "۲+۲ چند میشه؟", ollama
            )
            assert math_res.intent == "fun_math"
            assert "۴" in math_res.reply

        asyncio.run(scenario())
    finally:
        fun.get_weather = original_weather
