"""Offline tests for web_search in the agent + Unicode fonts for group titles.

No network, no live Eitaa session, no live provider calls: all HTTP/provider
functions are mocked.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all mappers
from app.bot.handlers.natural import parse_natural
from app.bot.services import web_services
from app.bot.services.ai import CompletionResult
from app.bot.services.ai import tools as ai_tools
from app.bot.services.ai.context import build_agent_system_prompt
from app.bot.services.fonts import apply_font, resolve_font_style, supported_font_names
from app.bot.services.herby_agent import run_agent
from app.bot.services.herby_commands import handle_text_command
from app.core.config import settings
from app.models.base import Base
from app.models.group import Group, GroupConfig


@pytest.fixture
def db_factory(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'search_font_test.db'}")

    async def _setup() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield maker
    finally:
        asyncio.run(engine.dispose())


async def _make_group(db: AsyncSession, title: str = "Marvel Group") -> tuple[Group, GroupConfig]:
    group = Group(
        id=str(uuid.uuid4()),
        telegram_id=f"-100{uuid.uuid4().int % 10**9}",
        title=title,
        type="supergroup",
        bot_is_admin=True,
    )
    db.add(group)
    await db.flush()
    config = GroupConfig(
        group_id=group.id,
        locks={},
        welcome={},
        ai_config={"enabled": True, "memory_notes": []},
    )
    db.add(config)
    await db.commit()
    return group, config


class FakeToolGateway:
    has_providers = True

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def chat_with_tools(self, messages, tools, **kwargs):
        self.calls.append(
            {
                "messages": [dict(m) for m in messages],
                "tools": [t["function"]["name"] for t in tools],
            }
        )
        return self.responses.pop(0)

    async def chat(self, messages, **kwargs):
        return "پاسخ آزمایشی"


# ---------------------------------------------------------------------------
# Fonts
# ---------------------------------------------------------------------------


def test_unicode_fonts_latin_work_and_persian_is_honest():
    bold = apply_font("Marvel 2026", "bold")
    assert bold["ok"] is True
    assert bold["partial"] is False
    assert bold["text"] == "𝐌𝐚𝐫𝐯𝐞𝐥 𝟐𝟎𝟐𝟔"
    assert bold["text"] != "Marvel 2026"

    script = apply_font("Marvel", "اسکریپت")
    assert script["ok"] is True
    assert script["font"] == "script"
    assert script["text"] != "Marvel"

    # Italic has no Unicode digit alphabet: report partial, never fake success.
    italic = apply_font("Marvel 2026", "italic")
    assert italic["ok"] is True
    assert italic["partial"] is True
    assert "2026" in italic["text"]

    # Persian/Arabic glyphs cannot get a joined styled Unicode "font".
    persian = apply_font("مارول", "bold")
    assert persian["ok"] is False
    assert persian["error"] == "font_unsupported_chars"
    assert persian["text"] == "مارول"
    assert "فارسی" in persian["message"]

    mixed = apply_font("Marvel مارول", "bold")
    assert mixed["ok"] is True
    assert mixed["partial"] is True
    assert "مارول" in mixed["text"]

    unknown = apply_font("Marvel", "فونت ناشناخته")
    assert unknown["ok"] is False
    assert unknown["error"] == "unknown_font"
    assert "plain" in supported_font_names()
    assert resolve_font_style("دست‌نویس") == "script"
    assert resolve_font_style("bolder") == "bold"


def test_rename_parser_extracts_font_and_font_only_requests():
    p = parse_natural("اسم گپ رو با فونت بولد بساز")
    assert p.intent == "rename_group"
    assert p.text_arg is None
    assert p.font == "bold"

    p = parse_natural("اسم گروه رو به Marvel Group با فونت بولد تغییر بده")
    assert p.intent == "rename_group"
    assert p.text_arg == "Marvel Group"
    assert p.font == "bold"

    p = parse_natural("اسم گپ رو Marvel با فونت مونو بساز")
    assert p.intent == "rename_group"
    assert p.text_arg == "Marvel"
    assert p.font == "monospace"

    p = parse_natural("esme group ro be Hero ba font bold taghir bede")
    assert p.intent == "rename_group"
    assert p.text_arg == "Hero"
    assert p.font == "bold"

    # Ordinary rename without a font stays unchanged.
    p = parse_natural("اسم گروه رو به Marvel Group تغییر بده")
    assert p.intent == "rename_group"
    assert p.text_arg == "Marvel Group"
    assert p.font is None


def test_rename_command_applies_font_to_group_title(db_factory):
    async def _run():
        async with db_factory() as db:
            group, _ = await _make_group(db, title="Marvel Group")
            gateway = FakeToolGateway([])

            restyled = await handle_text_command(
                db,
                group,
                "اسم گپ رو با فونت بولد بساز",
                gateway,
                context={"is_admin": True},
            )
            assert restyled.intent == "rename_group"
            assert restyled.applied is True
            assert restyled.actions == [{"action": "edit_title", "title": "𝐌𝐚𝐫𝐯𝐞𝐥 𝐆𝐫𝐨𝐮𝐩"}]
            assert restyled.detail["font"] == "bold"
            await db.refresh(group)
            assert group.title == "𝐌𝐚𝐫𝐯𝐞𝐥 𝐆𝐫𝐨𝐮𝐩"

            renamed = await handle_text_command(
                db,
                group,
                "اسم گروه رو به Hero با فونت مونو تغییر بده",
                gateway,
                context={"is_admin": True},
            )
            assert renamed.actions == [{"action": "edit_title", "title": "𝙷𝚎𝚛𝚘"}]
            await db.refresh(group)
            assert group.title == "𝙷𝚎𝚛𝚘"

            # Unknown font must not change the title.
            failed = await handle_text_command(
                db,
                group,
                "اسم گپ رو با فونت فلان بساز",
                gateway,
                context={"is_admin": True},
            )
            assert failed.applied is False
            assert failed.actions == []
            await db.refresh(group)
            assert group.title == "𝙷𝚎𝚛𝚘"

            # Persian title with a Latin-only Unicode font fails honestly.
            group.title = "گروه مارول"
            await db.commit()
            persian = await handle_text_command(
                db,
                group,
                "اسم گپ رو با فونت بولد بساز",
                gateway,
                context={"is_admin": True},
            )
            assert persian.applied is False
            assert "فارسی" in persian.reply
            await db.refresh(group)
            assert group.title == "گروه مارول"

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Web search
# ---------------------------------------------------------------------------


def test_tool_registry_exposes_web_search_and_prompt_guides_chatbot():
    names = [tool["function"]["name"] for tool in ai_tools.TOOL_DEFINITIONS]
    assert "web_search" in names
    assert "rename_group" in names
    rename_tool = next(t for t in ai_tools.TOOL_DEFINITIONS if t["function"]["name"] == "rename_group")
    assert "font" in rename_tool["function"]["parameters"]["properties"]

    group = Group(id="g1", telegram_id="-100", title="Marvel", type="supergroup", bot_is_admin=True)
    prompt = build_agent_system_prompt(group, None)
    assert "web_search" in prompt
    assert "Marvel" in prompt or "مارول" in prompt
    assert "فونت" in prompt


def test_duckduckgo_html_parser_extracts_sources():
    html = """
    <div class="result">
      <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fmarvel">Marvel News</a>
      <a class="result__snippet">Latest Marvel movie release dates and cast.</a>
    </div>
    <div class="result">
      <a class="result__a" href="https://example.org/forum">Marvel Forum</a>
      <div class="result__snippet">Fan discussion forum.</div>
    </div>
    """
    parser = web_services._DuckDuckGoHTMLParser()
    parser.feed(html)
    assert len(parser.results) == 2
    assert parser.results[0]["url"] == "https://example.com/marvel"
    assert parser.results[0]["title"] == "Marvel News"
    assert parser.results[0]["snippet"] == "Latest Marvel movie release dates and cast."
    assert parser.results[1]["source"] == "duckduckgo"


def test_search_web_keyless_provider_orchestration_and_honest_failures(db_factory, monkeypatch):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db, title="Marvel")
            monkeypatch.setattr(settings, "SEARCH_ENABLED", True)
            monkeypatch.setattr(settings, "SEARCH_PROVIDER", "auto")
            monkeypatch.setattr(settings, "SEARCH_KEYLESS_ENABLED", True)
            monkeypatch.setattr(settings, "BRAVE_SEARCH_API_KEY", "")
            monkeypatch.setattr(settings, "TAVILY_API_KEY", "")
            monkeypatch.setattr(settings, "SERPER_API_KEY", "")

            calls = []

            async def fake_ddg(query, count):
                calls.append(("duckduckgo", query, count))
                return [
                    {
                        "title": "Marvel 2026 slate",
                        "url": "https://example.com/marvel-2026",
                        "snippet": "Upcoming MCU films.",
                        "source": "duckduckgo",
                        "published": None,
                    }
                ]

            async def fake_wiki(query, count):
                calls.append(("wikipedia", query, count))
                return []

            monkeypatch.setitem(web_services._SEARCH_HANDLERS, "duckduckgo", fake_ddg)
            monkeypatch.setitem(web_services._SEARCH_HANDLERS, "wikipedia", fake_wiki)

            result = await web_services.search_web(
                db, "Marvel upcoming movies 2026", group=group, config=config, commit=True
            )
            assert result["ok"] is True
            assert result["provider"] == "duckduckgo"
            assert result["urls"] == ["https://example.com/marvel-2026"]
            assert calls and calls[0][0] == "duckduckgo"

            # Second call is served from the cache.
            cached = await web_services.search_web(
                db, "Marvel upcoming movies 2026", group=group, config=config, commit=True
            )
            assert cached["ok"] is True
            assert cached["cached"] is True
            assert len(calls) == 1

            # All providers empty -> honest no_results (never fake success).
            async def empty_provider(query, count):
                return []

            monkeypatch.setitem(web_services._SEARCH_HANDLERS, "duckduckgo", empty_provider)
            monkeypatch.setitem(web_services._SEARCH_HANDLERS, "wikipedia", empty_provider)
            none = await web_services.search_web(
                db, "zzz-no-such-topic-xyz", group=group, config=config, use_cache=False
            )
            assert none["ok"] is False
            assert none["error"] == "no_results"

            # Provider errors are surfaced as search_failed, not success.
            async def failing_provider(query, count):
                raise RuntimeError("HTTP 503 from test provider")

            monkeypatch.setitem(web_services._SEARCH_HANDLERS, "duckduckgo", failing_provider)
            monkeypatch.setitem(web_services._SEARCH_HANDLERS, "wikipedia", failing_provider)
            failed = await web_services.search_web(
                db, "another query", group=group, config=config, use_cache=False
            )
            assert failed["ok"] is False
            assert failed["error"] == "search_failed"
            assert "503" in failed["message"]

            # Group-level search disable is respected.
            from app.bot.services.feature_settings import update_feature_settings

            update_feature_settings(config, "search", {"enabled": False})
            await db.commit()
            disabled = await web_services.search_web(
                db, "Marvel", group=group, config=config, use_cache=False
            )
            assert disabled["ok"] is False
            assert disabled["error"] == "section_disabled"

    asyncio.run(_run())


def test_web_search_tool_and_agent_use_live_search_results(db_factory, monkeypatch):
    async def _run():
        async with db_factory() as db:
            group, config = await _make_group(db, title="Marvel Fans")
            calls = []

            async def fake_search(db, query, *, group=None, config=None, max_results=None, commit=False):
                calls.append(query)
                return {
                    "ok": True,
                    "query": query,
                    "provider": "duckduckgo",
                    "results": [
                        {
                            "title": "Marvel Studios upcoming films",
                            "url": "https://example.com/marvel",
                            "snippet": "New MCU releases and cast.",
                            "source": "duckduckgo",
                        }
                    ],
                    "urls": ["https://example.com/marvel"],
                    "fetched_at": "2026-12-27T10:00:00+00:00",
                    "cached": False,
                    "stale": False,
                }

            monkeypatch.setattr(web_services, "search_web", fake_search)

            outcome = await ai_tools.execute_tool(
                db,
                group,
                config,
                "web_search",
                {"query": "Marvel upcoming movies 2026"},
                allow_management=False,
            )
            assert outcome["ok"] is True
            assert "Marvel Studios upcoming films" in outcome["message"]
            assert "https://example.com/marvel" in outcome["message"]
            assert outcome["detail"]["provider"] == "duckduckgo"
            assert calls == ["Marvel upcoming movies 2026"]

            gateway = FakeToolGateway(
                [
                    CompletionResult(
                        text=None,
                        tool_calls=[
                            {
                                "id": "call_search",
                                "name": "web_search",
                                "arguments": {"query": "Marvel upcoming movies 2026"},
                            }
                        ],
                        provider="ollama",
                        model="gemma4:e4b-it-qat",
                    ),
                    CompletionResult(
                        text="فیلم‌های بعدی مارول طبق منبع: https://example.com/marvel",
                        provider="ollama",
                        model="gemma4:e4b-it-qat",
                    ),
                ]
            )
            result = await run_agent(
                db,
                group,
                config,
                gateway,
                "هربی فیلم‌های جدید مارول رو از اینترنت بگو",
                history=[],
                context={"is_admin": False},
            )
            assert "web_search" in gateway.calls[0]["tools"]
            assert result.applied is True
            assert result.actions == []
            assert "https://example.com/marvel" in result.reply
            assert result.detail["tool_calls"] == ["web_search"]
            tool_message = [
                m for m in gateway.calls[1]["messages"] if m.get("role") == "tool"
            ][-1]
            assert "Marvel Studios upcoming films" in tool_message["content"]
            assert calls == ["Marvel upcoming movies 2026", "Marvel upcoming movies 2026"]

            # Unconfigured/disabled search returns a clear failure message.
            async def unavailable(db, query, **kwargs):
                return {
                    "ok": False,
                    "error": "no_provider_configured",
                    "message": "هیچ موتور جستجویی فعال نیست.",
                    "results": [],
                }

            monkeypatch.setattr(web_services, "search_web", unavailable)
            failed = await ai_tools.execute_tool(
                db,
                group,
                config,
                "web_search",
                {"query": "Marvel"},
                allow_management=False,
            )
            assert failed["ok"] is False
            assert "هیچ موتور جستجویی فعال نیست" in failed["message"]
            assert failed["detail"]["error"] == "no_provider_configured"

            # Empty query is rejected before any provider call.
            empty = await ai_tools.execute_tool(
                db, group, config, "web_search", {"query": "   "}, allow_management=False
            )
            assert empty["ok"] is False
            assert empty["detail"]["error"] == "empty_query"

    asyncio.run(_run())
